"""Descriptive chain facts: PCR and full-expiry OI walls (no direction/confidence)."""

from __future__ import annotations

from dataclasses import dataclass

from fo_scanner.providers.dhan_adapter import ChainLeg


@dataclass(frozen=True)
class OiWall:
    side: str  # CE | PE
    rank: int
    strike: float
    oi: int


@dataclass(frozen=True)
class ChainFacts:
    pcr_full: float | None
    call_oi_total: int
    put_oi_total: int
    top_call_walls: tuple[OiWall, ...]
    top_put_walls: tuple[OiWall, ...]


def compute_chain_facts(legs: tuple[ChainLeg, ...] | list[ChainLeg], *, top_n: int = 3) -> ChainFacts:
    call_by_strike: dict[float, int] = {}
    put_by_strike: dict[float, int] = {}
    call_total = 0
    put_total = 0

    for leg in legs:
        if leg.oi is None:
            continue
        if leg.option_type == "CE":
            call_by_strike[leg.strike] = call_by_strike.get(leg.strike, 0) + leg.oi
            call_total += leg.oi
        elif leg.option_type == "PE":
            put_by_strike[leg.strike] = put_by_strike.get(leg.strike, 0) + leg.oi
            put_total += leg.oi

    pcr = (put_total / call_total) if call_total > 0 else None

    top_ce = sorted(call_by_strike.items(), key=lambda x: x[1], reverse=True)[:top_n]
    top_pe = sorted(put_by_strike.items(), key=lambda x: x[1], reverse=True)[:top_n]

    return ChainFacts(
        pcr_full=pcr,
        call_oi_total=call_total,
        put_oi_total=put_total,
        top_call_walls=tuple(
            OiWall(side="CE", rank=i + 1, strike=k, oi=v) for i, (k, v) in enumerate(top_ce)
        ),
        top_put_walls=tuple(
            OiWall(side="PE", rank=i + 1, strike=k, oi=v) for i, (k, v) in enumerate(top_pe)
        ),
    )
