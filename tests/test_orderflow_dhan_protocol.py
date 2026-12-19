"""Tests for contract resolution and DhanHQ 2.3.0 binary WebSocket protocol decoding."""

from __future__ import annotations

import struct
from datetime import date, datetime
from pathlib import Path

import pytest
from dhanhq.fulldepth import FullDepth
from dhanhq.marketfeed import MarketFeed

from fo_scanner.market_calendar import IST
from fo_scanner.orderflow.contract_resolver import (
    resolve_from_scrip_master_csv,
    resolve_front_month_nifty_futures,
)
from fo_scanner.orderflow.dhan_stream import (
    DepthFrameAssembler,
    DhanDisconnectError,
    build_market_feed_subscription,
    build_twenty_depth_subscription,
    decode_market_feed_packet,
    decode_twenty_depth_frame,
    encode_full_packet,
    encode_twenty_depth_side,
)
from fo_scanner.orderflow.models import DepthLevel, FuturesContract, FuturesTick


class _DummyContext:
    def get_client_id(self) -> str:
        return "1100000001"

    def get_access_token(self) -> str:
        return "dummy-token"


def _write_sample_scrip_csv(path: Path) -> None:
    path.write_text(
        """SEM_EXM_EXCH_ID,SEM_INSTRUMENT_NAME,UNDERLYING_SYMBOL,SEM_TRADING_SYMBOL,SEM_SMST_SECURITY_ID,SEM_EXPIRY_DATE,SEM_LOT_UNITS
NSE,FUTIDX,NIFTY,NIFTY-Nov2026-FUT,52001,2026-11-26,65
NSE,FUTIDX,NIFTY,NIFTY-Dec2026-FUT,53001,2026-12-31,65
NSE,FUTIDX,NIFTY,NIFTY-Jan2027-FUT,54001,2027-01-28,65
NSE,FUTIDX,BANKNIFTY,BANKNIFTY-Dec2026-FUT,55001,2026-12-31,30
""",
        encoding="utf-8",
    )


def test_contract_resolver_picks_front_month_and_rolls_over(tmp_path: Path):
    csv_path = tmp_path / "scrip.csv"
    _write_sample_scrip_csv(csv_path)

    # On Dec 18, 2026 -> Dec expiry is front month
    c1 = resolve_from_scrip_master_csv(
        csv_path, as_of=datetime(2026, 12, 18, 10, 0, tzinfo=IST)
    )
    assert c1.security_id == "53001"
    assert c1.symbol == "NIFTY-Dec2026-FUT"
    assert c1.expiry == date(2026, 12, 31)
    assert c1.lot_size == 65
    assert c1.exchange_segment == "NSE_FNO"

    # On Dec 31, 2026 at 15:35 IST (after 15:30 expiry cutoff) -> rolls over to Jan 2027
    c2 = resolve_from_scrip_master_csv(
        csv_path, as_of=datetime(2026, 12, 31, 15, 35, tzinfo=IST)
    )
    assert c2.security_id == "54001"
    assert c2.symbol == "NIFTY-Jan2027-FUT"
    assert c2.expiry == date(2027, 1, 28)


def test_contract_resolver_explicit_override():
    c = resolve_front_month_nifty_futures(
        security_id_override="99999",
        symbol_override="NIFTY-Dec2026-FUT",
    )
    assert c.security_id == "99999"
    assert c.symbol == "NIFTY-Dec2026-FUT"
    assert c.lot_size == 65


def test_full_packet_matches_dhanhq_2_3_0_sdk():
    depth_5 = [
        (DepthLevel(25800.0, 650, 5), DepthLevel(25800.5, 520, 4)),
        (DepthLevel(25799.5, 390, 3), DepthLevel(25801.0, 780, 6)),
        (DepthLevel(25799.0, 260, 2), DepthLevel(25801.5, 325, 2)),
        (DepthLevel(25798.5, 195, 1), DepthLevel(25802.0, 195, 1)),
        (DepthLevel(25798.0, 130, 1), DepthLevel(25802.5, 130, 1)),
    ]
    raw = encode_full_packet(
        security_id=53001,
        ltp=25800.5,
        ltq=130,
        ltt_epoch=1766031900,
        avg_price=25795.25,
        volume=125450,
        total_sell_qty=45000,
        total_buy_qty=52000,
        oi=12_500_000,
        open_price=25750.0,
        close_price=25720.0,
        high_price=25820.0,
        low_price=25740.0,
        depth_5=depth_5,
    )
    assert len(raw) == 162

    # Cross-check against installed dhanhq==2.3.0 MarketFeed.process_data
    mf = MarketFeed(_DummyContext(), [(MarketFeed.NSE_FNO, "53001", MarketFeed.Full)], version="v2")
    sdk_parsed = mf.process_data(raw)
    mf.loop.close()

    ours = decode_market_feed_packet(raw, symbol="NIFTY-Dec2026-FUT")
    assert isinstance(ours, FuturesTick)
    assert ours.security_id == str(sdk_parsed["security_id"]) == "53001"
    assert ours.ltp == float(sdk_parsed["LTP"]) == 25800.5
    assert ours.ltq == sdk_parsed["LTQ"] == 130
    assert ours.volume == sdk_parsed["volume"] == 125450
    assert ours.oi == sdk_parsed["OI"] == 12_500_000
    assert ours.best_bid == float(sdk_parsed["depth"][0]["bid_price"]) == 25800.0
    assert ours.best_ask == float(sdk_parsed["depth"][0]["ask_price"]) == 25800.5
    assert len(ours.depth_5) == 5


def test_twenty_depth_matches_dhanhq_2_3_0_sdk():
    bids = [DepthLevel(25800.0 - i * 0.5, 325 + i * 65, 2 + i) for i in range(20)]
    asks = [DepthLevel(25800.5 + i * 0.5, 260 + i * 65, 1 + i) for i in range(20)]

    bid_pkt = encode_twenty_depth_side(security_id=53001, is_bid=True, levels=bids)
    ask_pkt = encode_twenty_depth_side(security_id=53001, is_bid=False, levels=asks)
    assert len(bid_pkt) == 332
    assert len(ask_pkt) == 332

    combined_frame = bid_pkt + ask_pkt

    # Cross-check against installed dhanhq==2.3.0 FullDepth.process_20_depth_data
    fd = FullDepth(_DummyContext(), [(FullDepth.NSE_FNO, "53001")], depth_level=20)
    sdk_bid = fd.process_data(combined_frame)
    sdk_ask = fd.process_data(sdk_bid["remaining_data"])
    fd.loop.close()

    assert sdk_bid["type"] == "Bid"
    assert sdk_ask["type"] == "Ask"
    assert len(sdk_bid["depth"]) == 20
    assert len(sdk_ask["depth"]) == 20

    sides = decode_twenty_depth_frame(combined_frame)
    assert len(sides) == 2
    assert sides[0].side == "BID"
    assert sides[1].side == "ASK"
    assert sides[0].levels[0].price == sdk_bid["depth"][0]["price"] == 25800.0
    assert sides[1].levels[0].price == sdk_ask["depth"][0]["price"] == 25800.5

    assembler = DepthFrameAssembler("NIFTY-Dec2026-FUT")
    snaps = assembler.feed(combined_frame)
    assert len(snaps) == 1
    snap = snaps[0]
    assert snap.best_bid == 25800.0
    assert snap.best_ask == 25800.5
    assert snap.spread == 0.5
    assert len(snap.bids) == 20
    assert len(snap.asks) == 20


def test_server_disconnect_packet_raises():
    pkt = struct.pack("<BHBIH", 50, 10, 2, 53001, 807)
    with pytest.raises(DhanDisconnectError) as exc_info:
        decode_market_feed_packet(pkt, symbol="NIFTY-Dec2026-FUT")
    assert exc_info.value.code == 807


def test_subscription_payload_schemas():
    contract = FuturesContract(security_id="53001", symbol="NIFTY-Dec2026-FUT")
    mf_sub = build_market_feed_subscription(contract)
    fd_sub = build_twenty_depth_subscription(contract)
    assert mf_sub["RequestCode"] == 21
    assert mf_sub["InstrumentList"] == [{"ExchangeSegment": "NSE_FNO", "SecurityId": "53001"}]
    assert fd_sub["RequestCode"] == 23
    assert fd_sub["InstrumentList"] == [{"ExchangeSegment": "NSE_FNO", "SecurityId": "53001"}]
