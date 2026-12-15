"""Tiny pure-Python OLS (standardized features, intercept, small ridge for stability)."""

from __future__ import annotations

import math
from typing import Sequence


def _solve(a: list[list[float]], b: list[float]) -> list[float]:
    n = len(b)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(m[r][c]))
        if abs(m[p][c]) < 1e-12:
            continue
        m[c], m[p] = m[p], m[c]
        piv = m[c][c]
        for r in range(n):
            if r != c and m[r][c]:
                f = m[r][c] / piv
                rc, rr = m[c], m[r]
                for j in range(c, n + 1):
                    rr[j] -= f * rc[j]
    return [m[i][n] / m[i][i] if abs(m[i][i]) > 1e-12 else 0.0 for i in range(n)]


class OLS:
    def __init__(self, ridge: float = 1e-6):
        self.ridge = ridge
        self.mu: list[float] = []
        self.sd: list[float] = []
        self.coef: list[float] = []

    def fit(self, X: Sequence[Sequence[float]], y: Sequence[float]) -> "OLS":
        n, p = len(X), len(X[0]) if X else 0
        self.mu = [sum(r[j] for r in X) / n for j in range(p)]
        self.sd = []
        for j in range(p):
            v = sum((r[j] - self.mu[j]) ** 2 for r in X) / n
            self.sd.append(math.sqrt(v) if v > 1e-18 else 1.0)
        Z = [[1.0] + [(r[j] - self.mu[j]) / self.sd[j] for j in range(p)] for r in X]
        k = p + 1
        xtx = [[0.0] * k for _ in range(k)]
        xty = [0.0] * k
        for z, t in zip(Z, y):
            for i in range(k):
                zi = z[i]
                xty[i] += zi * t
                row = xtx[i]
                for j in range(i, k):
                    row[j] += zi * z[j]
        for i in range(k):
            for j in range(i):
                xtx[i][j] = xtx[j][i]
            if i:
                xtx[i][i] += self.ridge * n
        self.coef = _solve(xtx, xty)
        return self

    def predict(self, X: Sequence[Sequence[float]]) -> list[float]:
        p = len(self.mu)
        out = []
        for r in X:
            v = self.coef[0]
            for j in range(p):
                v += self.coef[j + 1] * (r[j] - self.mu[j]) / self.sd[j]
            out.append(v)
        return out


def corr(a: Sequence[float], b: Sequence[float]) -> float | None:
    n = len(a)
    if n < 3:
        return None
    ma, mb = sum(a) / n, sum(b) / n
    va = sum((x - ma) ** 2 for x in a)
    vb = sum((x - mb) ** 2 for x in b)
    if va <= 0 or vb <= 0:
        return None
    return sum((x - ma) * (y - mb) for x, y in zip(a, b)) / math.sqrt(va * vb)


def percentile(xs: Sequence[float], q: float) -> float:
    s = sorted(xs)
    if not s:
        return float("nan")
    pos = (len(s) - 1) * q
    lo, hi = int(math.floor(pos)), int(math.ceil(pos))
    return s[lo] + (s[hi] - s[lo]) * (pos - lo)
