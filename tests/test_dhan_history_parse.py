from datetime import datetime, timedelta

import pytest

from fo_scanner.market_calendar import IST
from fo_scanner.probes.rolling_option import to_rolling_payload
from fo_scanner.providers.dhan_history import (
    HistoryParseError,
    MinuteBar,
    RollingOptionBar,
    load_futures_bars,
    load_rolling_dataset,
    parse_intraday_bars,
    parse_rolling_option,
    parse_strike_label,
    save_futures_bars,
    save_rolling_dataset,
)

TS = int(datetime(2026, 12, 4, 9, 15, tzinfo=IST).timestamp())


def test_intraday_body_and_envelope():
    body = {"open": [1, 2], "high": [1, 2], "low": [1, 2], "close": [1.5, 2.5], "volume": [10, 20],
            "timestamp": [TS, TS + 60], "open_interest": [0, 75]}
    for payload in (body, {"status": "success", "remarks": "", "data": body}):
        pr = parse_intraday_bars(payload)
        assert len(pr.bars) == 2 and pr.bars[0].ts == datetime(2026, 12, 4, 9, 15, tzinfo=IST)
        assert pr.bars[1].oi == 75 and "oi" in pr.fields_present


def test_intraday_without_oi_and_mismatched_lengths():
    pr = parse_intraday_bars({"close": [1.0, 2.0], "timestamp": [TS, TS + 60], "volume": [1]})
    assert all(b.oi is None for b in pr.bars) and "oi" not in pr.fields_present
    assert pr.bars[1].volume is None and pr.warnings
    assert parse_intraday_bars({}).bars == []
    with pytest.raises(HistoryParseError):
        parse_intraday_bars({"close": [1.0]})
    with pytest.raises(HistoryParseError):
        parse_intraday_bars([1, 2])


def test_rolling_parse_documented_shape():
    payload = {"status": "success", "remarks": "", "data": {"data": {
        "ce": {"open": [142.5, 140.1], "high": [145, 141.8], "low": [139.6, 138.9], "close": [140.2, 139.4],
               "volume": [1854000, 1126500], "iv": [13.8, 13.7], "oi": [6234500, 6301250],
               "spot": [25812.4, 25806.9], "strike": [25800.0, 25800.0], "timestamp": [TS, TS + 60]},
        "pe": None}}}
    pr = parse_rolling_option(payload, label="atm")
    assert len(pr.bars) == 2 and {b.option_type for b in pr.bars} == {"CE"}
    b = pr.bars[0]
    assert (b.label, b.strike, b.spot, b.iv, b.oi) == ("ATM", 25800.0, 25812.4, 13.8, 6234500)
    assert set(pr.fields_present) == {"open", "high", "low", "close", "volume", "iv", "oi", "spot", "strike"}


def test_rolling_missing_fields_nulls_and_bad_shapes():
    pr = parse_rolling_option({"data": {"ce": None, "pe": {"close": [1.0, None], "timestamp": [TS, TS + 60]}}})
    assert [b.close for b in pr.bars] == [1.0, None] and all(b.oi is None for b in pr.bars)
    assert parse_rolling_option({"data": None}).bars == []
    with pytest.raises(HistoryParseError):
        parse_rolling_option({"data": {"ce": [1, 2]}})
    with pytest.raises(ValueError):
        parse_rolling_option({"data": {}}, label="OTM")


@pytest.mark.parametrize("label,off", [("ATM", 0), ("ATM+3", 3), ("atm-10", -10)])
def test_strike_labels(label, off):
    assert parse_strike_label(label) == off


def test_save_load_round_trip(tmp_path):
    t0 = datetime(2026, 11, 3, 9, 15, tzinfo=IST)
    ob = [RollingOptionBar(t0 + timedelta(minutes=i), "ATM", "CE", 25800.0, 25790.0, 1, 2, 0.5, 1.5, 10, 100 + i, 12.0)
          for i in range(3)]
    fb = [MinuteBar(t0, 1, 2, 0.5, 1.5, 10, None)]
    for name in ("ds.json", "ds.json.gz"):
        p = save_rolling_dataset(tmp_path / name, ob, {"source": "t"}, fb)
        ob2, fb2, meta = load_rolling_dataset(p)
        assert ob2 == ob and fb2 == fb
        assert meta["stage"] == "A-dev" and meta["price_source"] == "close" and meta["has_bid_ask"] is False
    p = save_futures_bars(tmp_path / "f.json", fb, {"x": 1})
    assert load_futures_bars(p) == (fb, {"x": 1})
    with pytest.raises(HistoryParseError):
        load_futures_bars(tmp_path / "ds.json")


def test_payload_inverse_round_trip():
    t0 = datetime(2026, 11, 3, 9, 15, tzinfo=IST)
    ob = [RollingOptionBar(t0, "ATM+1", s, 25850.0, 25800.0, 1.0, 2.0, 0.5, 1.5, 10.0, 99.0, 11.0) for s in ("CE", "PE")]
    assert parse_rolling_option(to_rolling_payload(ob), label="ATM+1").bars == ob
