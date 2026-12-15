"""End-to-end Stage A: rebuild snapshots → samples per (window, horizon) → ablation → report."""

from __future__ import annotations

from collections import Counter
from dataclasses import asdict
from typing import Sequence

from fo_scanner.ablation.dataset import STAGE_TAG, rebuild_snapshots
from fo_scanner.ablation.features import build_samples
from fo_scanner.ablation.report import build_report
from fo_scanner.ablation.runner import AblationConfig, run_ablation
from fo_scanner.providers.dhan_history import MinuteBar, RollingOptionBar


def run_stage_a(
    option_bars: Sequence[RollingOptionBar],
    futures_bars: Sequence[MinuteBar] = (),
    *,
    meta: dict | None = None,
    windows: Sequence[int] = (5, 15),
    horizons: Sequence[int] = (5, 15),
    band: int = 5,
    cfg: AblationConfig = AblationConfig(),
    regime: dict[str, str] | None = None,
) -> dict:
    meta = dict(meta or {})
    days, rb = rebuild_snapshots(option_bars, futures_bars)
    prepared = []
    futures_oi = False
    for w in windows:
        for h in horizons:
            rows, fs, info = build_samples(days, window=w, horizon=h, band=band)
            if regime:
                rows = [r for r in rows if all(r.regime.get(k) == v for k, v in regime.items())]
            futures_oi = futures_oi or info["futures_oi_available"]
            prepared.append((w, h, rows, fs, info))
    n_tests = sum(
        (1 if not f else 3) for *_, f in [(0, 0, 0, 0, i["futures_oi_available"]) for *_, i in prepared]
    )
    runs = []
    for w, h, rows, fs, info in prepared:
        res = run_ablation(rows, futures_oi=info["futures_oi_available"], cfg=cfg, n_tests_total=n_tests)
        regimes = Counter(f"{r.regime['expiry_weekday']}/{r.regime['settlement']}" for r in rows)
        runs.append({"info": info, "feature_stats": fs.as_dict(), "regimes": dict(regimes), "result": res})
    data_info = {
        **STAGE_TAG,
        **{k: meta.get(k) for k in ("stage", "price_source", "has_bid_ask") if meta.get(k) is not None},
        "source": meta.get("source", "input"),
        "option_bars": len(option_bars),
        "futures_bars": len(futures_bars),
        "days": rb.days,
        "rebuild": rb.as_dict(),
        "meta": meta,
    }
    config = {"windows": list(windows), "horizons": list(horizons), "band": band, "regime_filter": regime,
              **asdict(cfg)}
    return build_report(runs=runs, data_info=data_info, config=config)
