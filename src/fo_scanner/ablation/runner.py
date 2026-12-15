"""Walk-forward OOS comparison of M0..M3, day-block bootstrap CI, placebo (OI shuffled across days).

"Beats M0" (pre-registered in docs/OI_ABLATION_TEST.md) = walk-forward OOS MSE lower than
M0 **and** day-block bootstrap 95% CI of the gain excludes zero **and** beats placebo.
Placebo p-values are Bonferroni-adjusted across every (model × window × horizon) test run.
"""

from __future__ import annotations

import random
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from typing import Sequence

from fo_scanner.ablation.features import M0_FEATURES, M1_FEATURES, M2_FEATURES, Sample
from fo_scanner.ablation.stats import OLS, corr, percentile


@dataclass(frozen=True)
class AblationConfig:
    min_train_days: int = 10
    test_block_days: int = 5
    bootstrap: int = 1000
    placebo: int = 300  # enough that 1/(P+1) × Bonferroni can fall below alpha
    alpha: float = 0.05
    min_oos_samples: int = 30
    seed: int = 11


def model_specs(futures_oi: bool) -> dict[str, tuple[str, ...] | None]:
    return {
        "M0": M0_FEATURES,
        "M1": M0_FEATURES + M1_FEATURES if futures_oi else None,
        "M2": M0_FEATURES + M2_FEATURES,
        "M3": M0_FEATURES + M1_FEATURES + M2_FEATURES if futures_oi else None,
    }


def _folds(days: Sequence[date], cfg: AblationConfig) -> list[tuple[list[date], list[date]]]:
    out = []
    i = cfg.min_train_days
    while i < len(days):
        out.append((list(days[:i]), list(days[i: i + cfg.test_block_days])))
        i += cfg.test_block_days
    return out


def _walk_forward(rows: Sequence[Sample], feats: tuple[str, ...], X: list[list[float]] | None,
                  folds) -> dict[int, float]:
    """Return {row index: OOS prediction}."""
    if X is None:
        X = [[r.x[f] for f in feats] for r in rows]
    idx_by_day: dict[date, list[int]] = defaultdict(list)
    for i, r in enumerate(rows):
        idx_by_day[r.day].append(i)
    preds: dict[int, float] = {}
    for train_days, test_days in folds:
        tr = [i for d in train_days for i in idx_by_day.get(d, [])]
        te = [i for d in test_days for i in idx_by_day.get(d, [])]
        if len(tr) < len(feats) + 5 or not te:
            continue
        m = OLS().fit([X[i] for i in tr], [rows[i].y for i in tr])
        for i, p in zip(te, m.predict([X[i] for i in te])):
            preds[i] = p
    return preds


def _day_gain(rows, base: dict[int, float], alt: dict[int, float]) -> dict[date, tuple[float, int]]:
    acc: dict[date, list[float]] = defaultdict(lambda: [0.0, 0])
    for i, p0 in base.items():
        if i not in alt:
            continue
        y = rows[i].y
        acc[rows[i].day][0] += (y - p0) ** 2 - (y - alt[i]) ** 2
        acc[rows[i].day][1] += 1
    return {d: (v[0], v[1]) for d, v in acc.items()}


def _mse(rows, preds) -> float | None:
    if not preds:
        return None
    return sum((rows[i].y - p) ** 2 for i, p in preds.items()) / len(preds)


def _placebo_matrix(rows: Sequence[Sample], feats: tuple[str, ...], oi_feats: set[str], rng: random.Random) -> list[list[float]]:
    days = sorted({r.day for r in rows})
    perm = days[:]
    for _ in range(10):
        rng.shuffle(perm)
        if len(days) < 2 or all(a != b for a, b in zip(days, perm)):
            break
    mapping = dict(zip(days, perm))
    by_day_min: dict[date, dict[int, Sample]] = defaultdict(dict)
    for r in rows:
        by_day_min[r.day][r.minute] = r
    X = []
    for r in rows:
        donor_day = by_day_min[mapping[r.day]]
        donor = donor_day.get(r.minute)
        if donor is None:
            donor = donor_day[min(donor_day, key=lambda m: abs(m - r.minute))]
        X.append([donor.x[f] if f in oi_feats else r.x[f] for f in feats])
    return X


def run_ablation(rows: Sequence[Sample], *, futures_oi: bool, cfg: AblationConfig = AblationConfig(),
                 n_tests_total: int = 1) -> dict:
    rng = random.Random(cfg.seed)
    days = sorted({r.day for r in rows})
    specs = model_specs(futures_oi)
    result: dict = {
        "n_samples": len(rows),
        "n_days": len(days),
        "models": {},
        "folds": 0,
    }
    if len(days) < cfg.min_train_days + 1:
        result["status"] = "INSUFFICIENT_DATA"
        result["reason"] = f"need ≥{cfg.min_train_days + 1} days for walk-forward, have {len(days)}"
        for name, feats in specs.items():
            result["models"][name] = {"status": "INSUFFICIENT_DATA" if feats else "NOT_RUN",
                                      "features": list(feats or [])}
        return result
    folds = _folds(days, cfg)
    result["folds"] = len(folds)
    base = _walk_forward(rows, specs["M0"], None, folds)
    mse0 = _mse(rows, base)
    oos_days = sorted({rows[i].day for i in base})
    result["oos_samples"] = len(base)
    result["oos_days"] = len(oos_days)
    m0_ic = corr([base[i] for i in base], [rows[i].y for i in base]) if base else None
    result["models"]["M0"] = {"status": "BASELINE", "features": list(specs["M0"]), "oos_mse": mse0,
                              "oos_ic": m0_ic}
    oi_all = set(M1_FEATURES) | set(M2_FEATURES)
    for name in ("M1", "M2", "M3"):
        feats = specs[name]
        if feats is None:
            result["models"][name] = {"status": "NOT_RUN", "features": [],
                                      "reason": "no futures OI in input (M1/M3 need futures ΔOI%)"}
            continue
        alt = _walk_forward(rows, feats, None, folds)
        gains = _day_gain(rows, base, alt)
        n = sum(c for _, c in gains.values())
        if n < cfg.min_oos_samples:
            result["models"][name] = {"status": "INSUFFICIENT_DATA", "features": list(feats),
                                      "reason": f"only {n} OOS samples (need {cfg.min_oos_samples})"}
            continue
        gain = sum(g for g, _ in gains.values()) / n
        gd = list(gains.items())
        boots = []
        for _ in range(cfg.bootstrap):
            pick = [gd[rng.randrange(len(gd))] for _ in gd]
            cnt = sum(c for _, (g, c) in pick)
            boots.append(sum(g for _, (g, c) in pick) / cnt if cnt else 0.0)
        lo, hi = percentile(boots, 0.025), percentile(boots, 0.975)
        placebo_gains = []
        for _ in range(cfg.placebo):
            Xp = _placebo_matrix(rows, feats, oi_all, rng)
            pp = _walk_forward(rows, feats, Xp, folds)
            pg = _day_gain(rows, base, pp)
            pn = sum(c for _, c in pg.values())
            placebo_gains.append(sum(g for g, _ in pg.values()) / pn if pn else 0.0)
        p_raw = (1 + sum(1 for g in placebo_gains if g >= gain)) / (len(placebo_gains) + 1)
        p_adj = min(1.0, p_raw * max(1, n_tests_total))
        alt_mse = _mse(rows, alt)
        checks = {
            "oos_mse_lower_than_m0": gain > 0,
            "bootstrap_ci_excludes_zero": lo > 0,
            "beats_placebo_adjusted": p_adj < cfg.alpha,
        }
        status = "PASS_A" if all(checks.values()) else "FAIL_A"
        result["models"][name] = {
            "status": status,
            "placebo_min_attainable_p_bonferroni": min(1.0, max(1, n_tests_total) / (len(placebo_gains) + 1)),
            "features": list(feats),
            "oos_mse": alt_mse,
            "oos_ic": corr([alt[i] for i in alt], [rows[i].y for i in alt]),
            "mse_gain_vs_m0": gain,
            "relative_mse_gain_pct": (gain / mse0 * 100.0) if mse0 else None,
            "bootstrap_ci95": [lo, hi],
            "placebo_runs": len(placebo_gains),
            "placebo_gain_median": percentile(placebo_gains, 0.5) if placebo_gains else None,
            "placebo_gain_p95": percentile(placebo_gains, 0.95) if placebo_gains else None,
            "placebo_p_raw": p_raw,
            "placebo_p_bonferroni": p_adj,
            "checks": checks,
        }
    result["status"] = "OK"
    return result
