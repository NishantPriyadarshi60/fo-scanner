"""Honest Stage A report: JSON + Markdown. No probabilities, no direction words."""

from __future__ import annotations

import json
from pathlib import Path

DISCLAIMER = (
    "Stage A information test on expired-options history (premiums = bar close, no bid/ask). "
    "Not a trading signal; no win probabilities. A PASS_A only allows a feature into Stage B "
    "(costs on our own recordings with bid/ask); a FAIL_A keeps OI descriptive."
)


def overall_verdict(runs: list[dict]) -> str:
    statuses = [m["status"] for r in runs for k, m in r["result"]["models"].items() if k != "M0"]
    if any(s == "PASS_A" for s in statuses):
        return "SOME_FEATURES_PASS_A (candidates for Stage B only)"
    if statuses and all(s in ("INSUFFICIENT_DATA", "NOT_RUN") for s in statuses):
        return "INSUFFICIENT_DATA"
    return "NO_FEATURE_PASSES_A (OI stays descriptive)"


def build_report(*, runs: list[dict], data_info: dict, config: dict) -> dict:
    return {
        "report": "stage_a_oi_ablation",
        "spec": "docs/OI_ABLATION_TEST.md",
        "disclaimer": DISCLAIMER,
        "data": data_info,
        "config": config,
        "n_tests": sum(1 for r in runs for k, m in r["result"]["models"].items()
                       if k != "M0" and m["status"] in ("PASS_A", "FAIL_A")),
        "runs": runs,
        "verdict": overall_verdict(runs),
    }


def _f(x, nd=4):
    if x is None:
        return "—"
    if isinstance(x, float):
        return f"{x:.{nd}g}"
    return str(x)


def to_markdown(rep: dict) -> str:
    d = rep["data"]
    lines = [
        "# Stage A OI ablation report",
        "",
        f"> {rep['disclaimer']}",
        "",
        f"- Data: {d.get('source')} · stage `{d.get('stage')}` · price source `{d.get('price_source')}` · bid/ask: {d.get('has_bid_ask')}",
        f"- Option bars: {d.get('option_bars')} · days: {d.get('days')} · futures bars: {d.get('futures_bars')}",
        f"- Label source: {rep['runs'][0]['info']['label_source'] if rep['runs'] else '—'}",
        f"- Tests counted for Bonferroni: {rep['n_tests']}",
        f"- **Verdict: {rep['verdict']}**",
        "",
    ]
    for r in rep["runs"]:
        res, info = r["result"], r["info"]
        lines += [
            f"## Window {info['window']}m · horizon {info['horizon']}m",
            "",
            f"Samples {res['n_samples']} over {res['n_days']} days · OOS samples {res.get('oos_samples', '—')} "
            f"({res.get('oos_days', '—')} days, {res.get('folds', 0)} folds) · status {res['status']}",
            f"Regimes: {json.dumps(r.get('regimes', {}))}",
            "",
            "| Model | Status | OOS MSE (bps²) | MSE gain vs M0 | 95% day-block CI | Placebo p (adj) | OOS IC |",
            "|---|---|---|---|---|---|---|",
        ]
        for name, m in res["models"].items():
            ci = m.get("bootstrap_ci95")
            lines.append(
                f"| {name} | {m['status']} | {_f(m.get('oos_mse'))} | {_f(m.get('mse_gain_vs_m0'))} | "
                f"{'[' + _f(ci[0]) + ', ' + _f(ci[1]) + ']' if ci else '—'} | {_f(m.get('placebo_p_bonferroni'))} | {_f(m.get('oos_ic'))} |"
            )
        lines.append("")
    lines += [
        "Pass rule (pre-registered): OOS MSE below M0 **and** bootstrap CI excludes zero **and** beats placebo "
        "(OI features shuffled across days) after Bonferroni.",
        "",
    ]
    return "\n".join(lines)


def write_report(rep: dict, json_path: str | Path | None, md_path: str | Path | None) -> None:
    if json_path:
        p = Path(json_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(rep, indent=2, default=str), encoding="utf-8")
    if md_path:
        p = Path(md_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(to_markdown(rep), encoding="utf-8")
