import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PY = sys.executable


def run(*args, cwd):
    p = subprocess.run([PY, *map(str, args)], cwd=cwd, capture_output=True, text=True, timeout=300)
    assert p.returncode == 0, p.stderr
    return p.stdout


def test_cli_demo_end_to_end(tmp_path):
    out = run(ROOT / "scripts/probe_futures_1m.py", "--demo", "--save-out", tmp_path / "fut.json",
              "--json-out", tmp_path / "fut_rep.json", cwd=tmp_path)
    assert "OI populated" in out and "Alignment:" in out
    rep = json.loads((tmp_path / "fut_rep.json").read_text())
    assert rep["alignment"]["coverage_pct"] == 100.0 and rep["bars"] > 1800

    out = run(ROOT / "scripts/probe_rolling_option.py", "--demo", "--band", "2", "--demo-days", "2",
              "--save-out", tmp_path / "roll.json.gz", "--json-out", tmp_path / "roll_rep.json", cwd=tmp_path)
    assert "saved Stage A input" in out
    rr = json.loads((tmp_path / "roll_rep.json").read_text())
    assert rr["fields_missing_entirely"] == [] and rr["oi_stickiness_contract_pct"] > 50

    # --from-json also accepts the normalized (gzipped) Stage A file
    out = run(ROOT / "scripts/probe_rolling_option.py", "--from-json", tmp_path / "roll.json.gz", cwd=tmp_path)
    assert f"bars={rr['bars']}" in out

    out = run(ROOT / "scripts/run_stage_a_ablation.py", "--input", tmp_path / "roll.json.gz",
              "--windows", "5", "--horizons", "5", "--min-train-days", "1", "--test-block-days", "1",
              "--placebo", "5", "--bootstrap", "50", "--json-out", tmp_path / "sa.json",
              "--md-out", tmp_path / "sa.md", cwd=tmp_path)
    assert "Stage A OI ablation report" in out
    sa = json.loads((tmp_path / "sa.json").read_text())
    assert sa["data"]["stage"] == "A-dev" and sa["data"]["has_bid_ask"] is False
    assert (tmp_path / "sa.md").read_text().startswith("# Stage A OI ablation report")


def test_cli_ablation_demo_flag(tmp_path):
    out = run(ROOT / "scripts/run_stage_a_ablation.py", "--demo", "--demo-days", "8", "--windows", "15",
              "--horizons", "15", "--min-train-days", "5", "--test-block-days", "3", "--placebo", "5",
              "--bootstrap", "50", "--json-out", tmp_path / "r.json", cwd=tmp_path)
    assert "Verdict" in out
    assert json.loads((tmp_path / "r.json").read_text())["runs"][0]["info"]["window"] == 15


def test_cli_from_json_raw_responses(tmp_path):
    from fo_scanner.ablation.demo import demo_history
    from fo_scanner.probes.futures_1m import to_payload
    from fo_scanner.probes.rolling_option import to_rolling_payload

    ob, fb, _ = demo_history(1, band=1, minutes_per_day=30)
    raw = [{"label": lab, "response": {"status": "success", "remarks": "", "data": to_rolling_payload(
        [b for b in ob if b.label == lab])}} for lab in ("ATM-1", "ATM", "ATM+1")]
    (tmp_path / "raw.json").write_text(json.dumps(raw))
    out = run(ROOT / "scripts/probe_rolling_option.py", "--from-json", tmp_path / "raw.json", cwd=tmp_path)
    assert "bars=180" in out
    (tmp_path / "fut_raw.json").write_text(json.dumps({"status": "success", "remarks": "", "data": to_payload(fb)}))
    out = run(ROOT / "scripts/probe_futures_1m.py", "--from-json", tmp_path / "fut_raw.json", cwd=tmp_path)
    assert "bars=30" in out


def test_cli_live_mode_requires_dates(tmp_path):
    p = subprocess.run([PY, str(ROOT / "scripts/probe_rolling_option.py")], cwd=tmp_path, capture_output=True, text=True)
    assert p.returncode == 2 and "--from" in p.stderr
