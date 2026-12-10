from fo_scanner.analytics.chain_facts import compute_chain_facts
from fo_scanner.providers.dhan_adapter import ChainLeg


def _leg(strike: float, opt: str, oi: int) -> ChainLeg:
    return ChainLeg(
        strike=strike,
        option_type=opt,
        security_id=1,
        last_price=10.0,
        bid=9.0,
        ask=11.0,
        bid_qty=1,
        ask_qty=1,
        volume=0,
        oi=oi,
        previous_oi=None,
        oi_change=None,
        previous_close_price=None,
        average_price=None,
        iv=None,
        delta=None,
        gamma=None,
        theta=None,
        vega=None,
    )


def test_pcr_and_full_chain_walls():
    legs = [
        _leg(100, "CE", 100),
        _leg(110, "CE", 500),  # top CE wall
        _leg(120, "CE", 200),
        _leg(100, "PE", 800),  # top PE wall
        _leg(90, "PE", 300),
        _leg(80, "PE", 100),
    ]
    facts = compute_chain_facts(legs, top_n=2)
    assert facts.call_oi_total == 800
    assert facts.put_oi_total == 1200
    assert facts.pcr_full == 1.5
    assert facts.top_call_walls[0].strike == 110
    assert facts.top_put_walls[0].strike == 100
