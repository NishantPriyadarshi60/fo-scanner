"""DhanHQ v2 Dual-Stream WebSocket Client (Full Market Feed + 20-Depth) + Replay/Synthetic Adapters.

Binary layouts verified directly against installed dhanhq==2.3.0
(dhanhq/marketfeed.py and dhanhq/fulldepth.py).
"""

from __future__ import annotations

import asyncio
import csv
import json
import logging
import math
import random
import signal
import struct
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Iterable

import websockets

from fo_scanner.market_calendar import IST, as_ist, market_session_open, now_ist
from fo_scanner.orderflow.models import (
    DepthLevel,
    DepthSnapshot,
    FuturesContract,
    FuturesTick,
)

log = logging.getLogger(__name__)

MARKET_FEED_WSS = "wss://api-feed.dhan.co"
TWENTY_DEPTH_WSS = "wss://depth-api-feed.dhan.co/twentydepth"

# Request codes (dhanhq 2.3.0)
REQ_DISCONNECT = 12
REQ_FULL_PACKET = 21
REQ_TWENTY_DEPTH = 23

# Response codes (dhanhq 2.3.0)
RESP_TICKER = 2
RESP_QUOTE = 4
RESP_OI = 5
RESP_PREV_CLOSE = 6
RESP_STATUS = 7
RESP_FULL = 8
RESP_DEPTH_BID = 41
RESP_DISCONNECT = 50
RESP_DEPTH_ASK = 51

DISCONNECT_REASONS: dict[int, str] = {
    805: "Max active websocket connections exceeded",
    806: "Subscribe to Data APIs to continue",
    807: "Access Token is expired",
    808: "Invalid Client ID",
    809: "Authentication Failed",
}

FULL_PACKET_FMT = "<BHBIfHIfIIIIIIffff100s"
FULL_PACKET_SIZE = struct.calcsize(FULL_PACKET_FMT)  # 162 bytes
DEPTH5_LEVEL_FMT = "<IIHHff"
DEPTH5_LEVEL_SIZE = struct.calcsize(DEPTH5_LEVEL_FMT)  # 20 bytes

QUOTE_PACKET_FMT = "<BHBIfHIfIIIffff"
QUOTE_PACKET_SIZE = struct.calcsize(QUOTE_PACKET_FMT)  # 50 bytes

TICKER_PACKET_FMT = "<BHBIfI"
TICKER_PACKET_SIZE = struct.calcsize(TICKER_PACKET_FMT)  # 16 bytes

OI_PACKET_FMT = "<BHBII"
OI_PACKET_SIZE = struct.calcsize(OI_PACKET_FMT)  # 12 bytes

DISCONNECT_FMT = "<BHBIH"
DISCONNECT_SIZE = struct.calcsize(DISCONNECT_FMT)  # 10 bytes

DEPTH20_HEADER_FMT = "<hBBiI"
DEPTH20_HEADER_SIZE = struct.calcsize(DEPTH20_HEADER_FMT)  # 12 bytes
DEPTH20_LEVEL_FMT = "<dII"
DEPTH20_LEVEL_SIZE = struct.calcsize(DEPTH20_LEVEL_FMT)  # 16 bytes


class DhanDisconnectError(RuntimeError):
    """Raised when DhanHQ sends a binary server disconnection packet (code 50)."""

    def __init__(self, code: int) -> None:
        self.code = code
        reason = DISCONNECT_REASONS.get(code, f"Unknown disconnect code {code}")
        super().__init__(f"DhanHQ server disconnect ({code}): {reason}")


def build_market_feed_url(client_id: str, access_token: str) -> str:
    return f"{MARKET_FEED_WSS}?version=2&token={access_token}&clientId={client_id}&authType=2"


def build_twenty_depth_url(client_id: str, access_token: str) -> str:
    return f"{TWENTY_DEPTH_WSS}?token={access_token}&clientId={client_id}&authType=2"


def build_market_feed_subscription(contract: FuturesContract) -> dict[str, Any]:
    return {
        "RequestCode": REQ_FULL_PACKET,
        "InstrumentCount": 1,
        "InstrumentList": [
            {
                "ExchangeSegment": contract.exchange_segment,
                "SecurityId": str(contract.security_id),
            }
        ],
    }


def build_twenty_depth_subscription(contract: FuturesContract) -> dict[str, Any]:
    return {
        "RequestCode": REQ_TWENTY_DEPTH,
        "InstrumentCount": 1,
        "InstrumentList": [
            {
                "ExchangeSegment": contract.exchange_segment,
                "SecurityId": str(contract.security_id),
            }
        ],
    }


def decode_market_feed_packet(
    data: bytes,
    *,
    symbol: str,
    received_at: datetime | None = None,
) -> FuturesTick | dict[str, Any] | None:
    """Decode a DhanHQ v2 binary MarketFeed packet into a FuturesTick (or control dict)."""
    if not data:
        return None
    ts = received_at or now_ist()
    code = data[0]

    if code == RESP_FULL:
        if len(data) < FULL_PACKET_SIZE:
            raise ValueError(f"Truncated Full packet: {len(data)} < {FULL_PACKET_SIZE}")
        unpacked = struct.unpack(FULL_PACKET_FMT, data[:FULL_PACKET_SIZE])
        sec_id = str(unpacked[3])
        depth_blob = unpacked[18]
        depth_5: list[tuple[DepthLevel, DepthLevel]] = []
        for i in range(5):
            start = i * DEPTH5_LEVEL_SIZE
            bq, aq, bo, ao, bp, ap = struct.unpack(
                DEPTH5_LEVEL_FMT, depth_blob[start : start + DEPTH5_LEVEL_SIZE]
            )
            depth_5.append(
                (
                    DepthLevel(price=round(float(bp), 2), quantity=int(bq), orders=int(bo)),
                    DepthLevel(price=round(float(ap), 2), quantity=int(aq), orders=int(ao)),
                )
            )
        best_bid = depth_5[0][0].price if depth_5 and depth_5[0][0].price > 0 else None
        best_ask = depth_5[0][1].price if depth_5 and depth_5[0][1].price > 0 else None
        return FuturesTick(
            symbol=symbol,
            security_id=sec_id,
            ts=ts,
            ltp=round(float(unpacked[4]), 2),
            ltq=int(unpacked[5]),
            ltt_epoch=int(unpacked[6]),
            avg_price=round(float(unpacked[7]), 2),
            volume=int(unpacked[8]),
            total_sell_qty=int(unpacked[9]),
            total_buy_qty=int(unpacked[10]),
            oi=int(unpacked[11]),
            open=round(float(unpacked[14]), 2),
            close=round(float(unpacked[15]), 2),
            high=round(float(unpacked[16]), 2),
            low=round(float(unpacked[17]), 2),
            best_bid=best_bid,
            best_ask=best_ask,
            depth_5=tuple(depth_5),
        )

    if code == RESP_QUOTE:
        if len(data) < QUOTE_PACKET_SIZE:
            raise ValueError(f"Truncated Quote packet: {len(data)} < {QUOTE_PACKET_SIZE}")
        unpacked = struct.unpack(QUOTE_PACKET_FMT, data[:QUOTE_PACKET_SIZE])
        return FuturesTick(
            symbol=symbol,
            security_id=str(unpacked[3]),
            ts=ts,
            ltp=round(float(unpacked[4]), 2),
            ltq=int(unpacked[5]),
            ltt_epoch=int(unpacked[6]),
            avg_price=round(float(unpacked[7]), 2),
            volume=int(unpacked[8]),
            total_sell_qty=int(unpacked[9]),
            total_buy_qty=int(unpacked[10]),
            open=round(float(unpacked[11]), 2),
            close=round(float(unpacked[12]), 2),
            high=round(float(unpacked[13]), 2),
            low=round(float(unpacked[14]), 2),
        )

    if code == RESP_TICKER:
        if len(data) < TICKER_PACKET_SIZE:
            raise ValueError(f"Truncated Ticker packet: {len(data)} < {TICKER_PACKET_SIZE}")
        unpacked = struct.unpack(TICKER_PACKET_FMT, data[:TICKER_PACKET_SIZE])
        return FuturesTick(
            symbol=symbol,
            security_id=str(unpacked[3]),
            ts=ts,
            ltp=round(float(unpacked[4]), 2),
            ltt_epoch=int(unpacked[5]),
        )

    if code == RESP_OI:
        if len(data) < OI_PACKET_SIZE:
            raise ValueError(f"Truncated OI packet: {len(data)} < {OI_PACKET_SIZE}")
        unpacked = struct.unpack(OI_PACKET_FMT, data[:OI_PACKET_SIZE])
        return {"type": "OI", "security_id": str(unpacked[3]), "oi": int(unpacked[4])}

    if code == RESP_DISCONNECT:
        if len(data) >= DISCONNECT_SIZE:
            unpacked = struct.unpack(DISCONNECT_FMT, data[:DISCONNECT_SIZE])
            raise DhanDisconnectError(int(unpacked[4]))
        raise DhanDisconnectError(0)

    return {"type": "OTHER", "code": code}


@dataclass(frozen=True)
class DepthSideMessage:
    """One decoded side (Bid=41 or Ask=51) from a 20-depth binary WebSocket frame."""

    side: str  # "BID" or "ASK"
    exchange_segment: int
    security_id: str
    levels: tuple[DepthLevel, ...]
    ts: datetime


def decode_twenty_depth_frame(
    data: bytes,
    *,
    received_at: datetime | None = None,
) -> list[DepthSideMessage]:
    """Decode one WebSocket frame from wss://depth-api-feed.dhan.co/twentydepth.

    A single frame frequently packs both the Bid (code 41) and Ask (code 51) messages
    back-to-back. Each message has a 12-byte header (<hBBiI) followed by up to 20
    16-byte levels (<dII: float64 price, uint32 qty, uint32 orders).
    """
    ts = received_at or now_ist()
    offset = 0
    out: list[DepthSideMessage] = []

    while offset + DEPTH20_HEADER_SIZE <= len(data):
        msg_len, msg_code, exch_seg, sec_id, _extra = struct.unpack(
            DEPTH20_HEADER_FMT, data[offset : offset + DEPTH20_HEADER_SIZE]
        )
        if msg_len <= DEPTH20_HEADER_SIZE or offset + msg_len > len(data):
            break

        msg_bytes = data[offset : offset + msg_len]
        offset += msg_len

        if msg_code == RESP_DISCONNECT:
            err_code = struct.unpack("<H", msg_bytes[8:10])[0] if len(msg_bytes) >= 10 else 0
            raise DhanDisconnectError(int(err_code))

        if msg_code not in (RESP_DEPTH_BID, RESP_DEPTH_ASK):
            continue

        body = msg_bytes[DEPTH20_HEADER_SIZE:]
        levels: list[DepthLevel] = []
        max_levels = min(20, len(body) // DEPTH20_LEVEL_SIZE)
        for i in range(max_levels):
            start = i * DEPTH20_LEVEL_SIZE
            price, qty, orders = struct.unpack(
                DEPTH20_LEVEL_FMT, body[start : start + DEPTH20_LEVEL_SIZE]
            )
            levels.append(DepthLevel(price=round(float(price), 2), quantity=int(qty), orders=int(orders)))

        out.append(
            DepthSideMessage(
                side="BID" if msg_code == RESP_DEPTH_BID else "ASK",
                exchange_segment=int(exch_seg),
                security_id=str(sec_id),
                levels=tuple(levels),
                ts=ts,
            )
        )

    return out


class DepthFrameAssembler:
    """Combines separate Bid (41) and Ask (51) 20-depth messages into DepthSnapshots."""

    def __init__(self, symbol: str) -> None:
        self.symbol = symbol
        self._bids: dict[str, DepthSideMessage] = {}
        self._asks: dict[str, DepthSideMessage] = {}

    def feed(self, frame: bytes, *, received_at: datetime | None = None) -> list[DepthSnapshot]:
        snapshots: list[DepthSnapshot] = []
        for msg in decode_twenty_depth_frame(frame, received_at=received_at):
            if msg.side == "BID":
                self._bids[msg.security_id] = msg
            else:
                self._asks[msg.security_id] = msg

            bid_msg = self._bids.get(msg.security_id)
            ask_msg = self._asks.get(msg.security_id)
            if bid_msg is not None and ask_msg is not None:
                snapshots.append(
                    DepthSnapshot(
                        symbol=self.symbol,
                        security_id=msg.security_id,
                        ts=msg.ts,
                        bids=bid_msg.levels,
                        asks=ask_msg.levels,
                        depth_levels=max(len(bid_msg.levels), len(ask_msg.levels)),
                    )
                )
                del self._bids[msg.security_id]
                del self._asks[msg.security_id]
        return snapshots


# --------------------------------------------------------------------------- Binary encoders (for tests)
def encode_full_packet(
    *,
    security_id: int,
    ltp: float,
    ltq: int,
    ltt_epoch: int,
    avg_price: float,
    volume: int,
    total_sell_qty: int = 0,
    total_buy_qty: int = 0,
    oi: int = 0,
    oi_day_high: int = 0,
    oi_day_low: int = 0,
    open_price: float = 0.0,
    close_price: float = 0.0,
    high_price: float = 0.0,
    low_price: float = 0.0,
    depth_5: list[tuple[DepthLevel, DepthLevel]] | None = None,
    exchange_segment: int = 2,
) -> bytes:
    """Build a valid 162-byte DhanHQ v2 Full Packet (code 8) for unit tests."""
    levels = list(depth_5 or [])
    while len(levels) < 5:
        levels.append((DepthLevel(0.0, 0, 0), DepthLevel(0.0, 0, 0)))
    depth_blob = b"".join(
        struct.pack(
            DEPTH5_LEVEL_FMT,
            b.quantity,
            a.quantity,
            b.orders,
            a.orders,
            b.price,
            a.price,
        )
        for b, a in levels[:5]
    )
    return struct.pack(
        FULL_PACKET_FMT,
        RESP_FULL,
        FULL_PACKET_SIZE,
        exchange_segment,
        security_id,
        ltp,
        ltq,
        ltt_epoch,
        avg_price,
        volume,
        total_sell_qty,
        total_buy_qty,
        oi,
        oi_day_high,
        oi_day_low,
        open_price,
        close_price,
        high_price,
        low_price,
        depth_blob,
    )


def encode_twenty_depth_side(
    *,
    security_id: int,
    is_bid: bool,
    levels: list[DepthLevel],
    exchange_segment: int = 2,
) -> bytes:
    """Build a valid DhanHQ 20-depth binary side packet (Bid=41 or Ask=51) for unit tests."""
    padded = list(levels[:20])
    while len(padded) < 20:
        padded.append(DepthLevel(0.0, 0, 0))
    body = b"".join(
        struct.pack(DEPTH20_LEVEL_FMT, lvl.price, lvl.quantity, lvl.orders)
        for lvl in padded
    )
    msg_len = DEPTH20_HEADER_SIZE + len(body)  # 332 bytes
    msg_code = RESP_DEPTH_BID if is_bid else RESP_DEPTH_ASK
    header = struct.pack(
        DEPTH20_HEADER_FMT, msg_len, msg_code, exchange_segment, security_id, len(padded)
    )
    return header + body


# --------------------------------------------------------------------------- Live Dual-Stream Client
@dataclass
class StreamHealth:
    market_feed_connected: bool = False
    depth_feed_connected: bool = False
    ticks_received: int = 0
    depth_updates_received: int = 0
    last_tick_monotonic: float = 0.0
    last_depth_monotonic: float = 0.0
    reconnects: int = 0


class DhanOrderflowStreamer:
    """Dual-stream async WebSocket collector for DhanHQ Full Market Feed + 20-Depth."""

    def __init__(
        self,
        *,
        client_id: str,
        access_token: str,
        contract: FuturesContract,
        on_tick: Callable[[FuturesTick], Awaitable[None] | None],
        on_depth: Callable[[DepthSnapshot], Awaitable[None] | None],
        ignore_market_hours: bool = False,
        stale_timeout_sec: float = 45.0,
        max_backoff_sec: float = 60.0,
    ) -> None:
        self._client_id = client_id
        self._access_token = access_token
        self.contract = contract
        self._on_tick = on_tick
        self._on_depth = on_depth
        self.ignore_market_hours = ignore_market_hours
        self.stale_timeout_sec = stale_timeout_sec
        self.max_backoff_sec = max_backoff_sec

        self.health = StreamHealth()
        self._stop_event = asyncio.Event()
        self._assembler = DepthFrameAssembler(contract.symbol)

    def stop(self) -> None:
        self._stop_event.set()

    async def _invoke(self, fn: Callable[[Any], Awaitable[None] | None], arg: Any) -> None:
        res = fn(arg)
        if asyncio.iscoroutine(res):
            await res

    async def _wait_for_market_open(self) -> bool:
        while not self._stop_event.is_set():
            if self.ignore_market_hours or market_session_open():
                return True
            log.info("Market closed (IST); waiting 30s before connecting WebSockets...")
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=30.0)
            except asyncio.TimeoutError:
                continue
        return False

    async def _run_market_feed(self) -> None:
        backoff = 1.0
        url = build_market_feed_url(self._client_id, self._access_token)
        sub_msg = json.dumps(build_market_feed_subscription(self.contract))

        while not self._stop_event.is_set():
            if not await self._wait_for_market_open():
                break
            try:
                async with websockets.connect(url, ping_interval=20, ping_timeout=20) as ws:
                    await ws.send(sub_msg)
                    self.health.market_feed_connected = True
                    self.health.last_tick_monotonic = time.monotonic()
                    backoff = 1.0
                    log.info(
                        "Connected DhanHQ Full Market Feed for %s (sec_id=%s)",
                        self.contract.symbol,
                        self.contract.security_id,
                    )
                    while not self._stop_event.is_set():
                        if not self.ignore_market_hours and not market_session_open():
                            log.info("Market closed; disconnecting Full Market Feed.")
                            break
                        try:
                            raw = await asyncio.wait_for(ws.recv(), timeout=self.stale_timeout_sec)
                        except asyncio.TimeoutError:
                            log.warning(
                                "Full Market Feed stale for %.0fs; reconnecting.",
                                self.stale_timeout_sec,
                            )
                            break
                        if isinstance(raw, bytes):
                            parsed = decode_market_feed_packet(raw, symbol=self.contract.symbol)
                            if isinstance(parsed, FuturesTick):
                                self.health.ticks_received += 1
                                self.health.last_tick_monotonic = time.monotonic()
                                await self._invoke(self._on_tick, parsed)
                    try:
                        await ws.send(json.dumps({"RequestCode": REQ_DISCONNECT}))
                    except Exception:
                        pass
            except DhanDisconnectError as exc:
                log.error("Full Market Feed fatal/server disconnect: %s", exc)
                if exc.code in {807, 808, 809}:
                    self.stop()
                    break
            except Exception as exc:
                log.warning("Full Market Feed error (%s); reconnecting in %.1fs", exc, backoff)
            finally:
                self.health.market_feed_connected = False

            if self._stop_event.is_set():
                break
            self.health.reconnects += 1
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=backoff)
            except asyncio.TimeoutError:
                pass
            backoff = min(self.max_backoff_sec, backoff * 2.0)

    async def _run_twenty_depth(self) -> None:
        backoff = 1.0
        url = build_twenty_depth_url(self._client_id, self._access_token)
        sub_msg = json.dumps(build_twenty_depth_subscription(self.contract))

        while not self._stop_event.is_set():
            if not await self._wait_for_market_open():
                break
            try:
                async with websockets.connect(url, ping_interval=20, ping_timeout=20) as ws:
                    await ws.send(sub_msg)
                    self.health.depth_feed_connected = True
                    self.health.last_depth_monotonic = time.monotonic()
                    backoff = 1.0
                    log.info(
                        "Connected DhanHQ 20-Depth Feed for %s (sec_id=%s)",
                        self.contract.symbol,
                        self.contract.security_id,
                    )
                    while not self._stop_event.is_set():
                        if not self.ignore_market_hours and not market_session_open():
                            log.info("Market closed; disconnecting 20-Depth Feed.")
                            break
                        try:
                            raw = await asyncio.wait_for(ws.recv(), timeout=self.stale_timeout_sec)
                        except asyncio.TimeoutError:
                            log.warning(
                                "20-Depth Feed stale for %.0fs; reconnecting.",
                                self.stale_timeout_sec,
                            )
                            break
                        if isinstance(raw, bytes):
                            snaps = self._assembler.feed(raw)
                            for snap in snaps:
                                self.health.depth_updates_received += 1
                                self.health.last_depth_monotonic = time.monotonic()
                                await self._invoke(self._on_depth, snap)
                    try:
                        await ws.send(json.dumps({"RequestCode": REQ_DISCONNECT}))
                    except Exception:
                        pass
            except DhanDisconnectError as exc:
                log.error("20-Depth Feed server disconnect: %s", exc)
                if exc.code in {807, 808, 809}:
                    self.stop()
                    break
            except Exception as exc:
                log.warning("20-Depth Feed error (%s); reconnecting in %.1fs", exc, backoff)
            finally:
                self.health.depth_feed_connected = False

            if self._stop_event.is_set():
                break
            self.health.reconnects += 1
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=backoff)
            except asyncio.TimeoutError:
                pass
            backoff = min(self.max_backoff_sec, backoff * 2.0)

    async def run(self, *, install_signal_handlers: bool = True) -> None:
        """Run both Full Market Feed and 20-Depth streams concurrently until stopped."""
        loop = asyncio.get_running_loop()
        if install_signal_handlers:
            for sig in (signal.SIGINT, signal.SIGTERM):
                try:
                    loop.add_signal_handler(sig, self.stop)
                except NotImplementedError:
                    pass

        tasks = [
            asyncio.create_task(self._run_market_feed(), name="dhan-market-feed"),
            asyncio.create_task(self._run_twenty_depth(), name="dhan-twenty-depth"),
        ]
        try:
            await asyncio.gather(*tasks)
        finally:
            for t in tasks:
                if not t.done():
                    t.cancel()


# --------------------------------------------------------------------------- Offline Replay & Synthetic Adapters
def _make_book(
    symbol: str,
    security_id: str,
    ts: datetime,
    mid: float,
    *,
    base_qty: int = 325,
    bid_wall: tuple[float, int] | None = None,
    ask_wall: tuple[float, int] | None = None,
) -> DepthSnapshot:
    best_bid = round(mid - 0.5, 2)
    best_ask = round(mid + 0.5, 2)
    bids: list[DepthLevel] = []
    asks: list[DepthLevel] = []
    for i in range(20):
        bp = round(best_bid - i * 0.5, 2)
        ap = round(best_ask + i * 0.5, 2)
        bq = base_qty + (i % 3) * 65
        aq = base_qty + ((i + 1) % 3) * 65
        if bid_wall is not None and abs(bp - bid_wall[0]) <= 0.25:
            bq = bid_wall[1]
        if ask_wall is not None and abs(ap - ask_wall[0]) <= 0.25:
            aq = ask_wall[1]
        bids.append(DepthLevel(price=bp, quantity=bq, orders=max(1, bq // 130)))
        asks.append(DepthLevel(price=ap, quantity=aq, orders=max(1, aq // 130)))
    return DepthSnapshot(
        symbol=symbol,
        security_id=security_id,
        ts=ts,
        bids=tuple(bids),
        asks=tuple(asks),
        depth_levels=20,
    )


class ReplayFeedAdapter:
    """Replays a 1-minute futures CSV (ts,open,high,low,close,volume,oi) as ticks + 20-depth."""

    def __init__(
        self,
        csv_path: str | Path,
        *,
        contract: FuturesContract,
        max_bars: int | None = None,
        ticks_per_bar: int = 4,
    ) -> None:
        self.csv_path = Path(csv_path)
        self.contract = contract
        self.max_bars = max_bars
        self.ticks_per_bar = max(4, ticks_per_bar)

    def stream(self) -> Iterable[FuturesTick | DepthSnapshot]:
        cum_vol = 0
        prev_day = None
        bars_seen = 0

        with self.csv_path.open(newline="", encoding="utf-8-sig") as fh:
            for row in csv.DictReader(fh):
                if self.max_bars is not None and bars_seen >= self.max_bars:
                    break
                ts = as_ist(datetime.fromisoformat(row["ts"]))
                if prev_day is not None and ts.date() != prev_day:
                    cum_vol = 0
                prev_day = ts.date()

                o = float(row["open"])
                h = float(row["high"])
                l = float(row["low"])
                c = float(row["close"])
                vol = max(0, int(round(float(row["volume"]))))
                oi_raw = row.get("oi")
                oi = int(round(float(oi_raw))) if oi_raw not in (None, "") else None

                # Synthesize OHLC path (open -> high -> low -> close or open -> low -> high -> close)
                path = [o, h, l, c] if c < o else [o, l, h, c]
                per_tick_vol = max(65, vol // len(path)) if vol > 0 else 0
                rem = vol

                for idx, px in enumerate(path):
                    t_ts = ts + timedelta(seconds=idx * 15)
                    q = rem if idx == len(path) - 1 else min(rem, per_tick_vol)
                    rem = max(0, rem - q)
                    cum_vol += q
                    is_up = c >= o if idx == len(path) - 1 else (px >= path[max(0, idx - 1)])
                    best_bid = round(px - 0.5, 2) if is_up else round(px, 2)
                    best_ask = round(px, 2) if is_up else round(px + 0.5, 2)

                    if idx == 0:
                        yield _make_book(
                            self.contract.symbol,
                            self.contract.security_id,
                            t_ts,
                            px,
                        )

                    yield FuturesTick(
                        symbol=self.contract.symbol,
                        security_id=self.contract.security_id,
                        ts=t_ts,
                        ltp=round(px, 2),
                        ltq=q,
                        volume=cum_vol,
                        oi=oi,
                        best_bid=best_bid,
                        best_ask=best_ask,
                    )

                bars_seen += 1


class SyntheticDemoFeed:
    """Deterministic, event-rich synthetic NIFTY Futures feed for offline E2E verification."""

    def __init__(
        self,
        *,
        contract: FuturesContract,
        minutes: int = 25,
        start_price: float = 25800.0,
        start_oi: int = 12_500_000,
        seed: int = 42,
    ) -> None:
        self.contract = contract
        self.minutes = max(18, minutes)
        self.start_price = start_price
        self.start_oi = start_oi
        self.seed = seed

    def stream(self) -> Iterable[FuturesTick | DepthSnapshot]:
        rng = random.Random(self.seed)
        base_ts = datetime(2026, 12, 18, 9, 15, 0, tzinfo=IST)
        price = self.start_price
        oi = self.start_oi
        cum_vol = 0

        for m in range(self.minutes):
            bar_start = base_ts + timedelta(minutes=m)
            # Strong bullish expansion in minutes 15..22 to trigger STRONG_BUILDUP_15M
            drift = 3.5 if 15 <= m <= 22 else rng.uniform(-1.5, 1.8)
            oi_step = 9_500 if 15 <= m <= 22 else int(rng.uniform(-4_000, 6_000))

            # Minute 3: Liquidity wall appears on ASK then gets pulled (spoof) with zero trade
            if m == 3:
                wall_px = round(price + 2.0, 2)
                yield _make_book(
                    self.contract.symbol,
                    self.contract.security_id,
                    bar_start + timedelta(seconds=2),
                    price,
                    ask_wall=(wall_px, 3250),
                )
                yield _make_book(
                    self.contract.symbol,
                    self.contract.security_id,
                    bar_start + timedelta(seconds=7),
                    price,
                    ask_wall=(wall_px, 325),
                )

            # Minute 6: Bullish absorption on BID zone (aggressive sells >= 1300 absorbed by resting bid wall)
            if m == 6:
                bid_px = round(price - 0.5, 2)
                yield _make_book(
                    self.contract.symbol,
                    self.contract.security_id,
                    bar_start + timedelta(seconds=1),
                    price,
                    bid_wall=(bid_px, 3900),
                )
                for s in (5, 10, 15):
                    qty = 520  # 3 * 520 = 1560 >= 1300
                    cum_vol += qty
                    yield FuturesTick(
                        symbol=self.contract.symbol,
                        security_id=self.contract.security_id,
                        ts=bar_start + timedelta(seconds=s),
                        ltp=bid_px,
                        ltq=qty,
                        volume=cum_vol,
                        oi=oi,
                        best_bid=bid_px,
                        best_ask=round(bid_px + 1.0, 2),
                    )
                yield _make_book(
                    self.contract.symbol,
                    self.contract.security_id,
                    bar_start + timedelta(seconds=18),
                    price,
                    bid_wall=(bid_px, 4100),  # replenished!
                )

            # Standard intra-minute ticks (6 ticks per minute)
            for k in range(6):
                t_ts = bar_start + timedelta(seconds=20 + k * 6)
                step = drift / 6.0 + rng.uniform(-0.8, 0.8)
                price = round(price + step, 2)
                oi = max(1_000_000, oi + oi_step // 6)
                is_big = (m in (4, 16) and k == 2)
                qty = 975 if is_big else rng.choice([65, 130, 195, 260, 325])
                cum_vol += qty
                is_buy = step >= 0
                best_bid = round(price - 0.5, 2) if is_buy else price
                best_ask = price if is_buy else round(price + 0.5, 2)

                if k == 0:
                    yield _make_book(
                        self.contract.symbol,
                        self.contract.security_id,
                        t_ts,
                        price,
                    )

                yield FuturesTick(
                    symbol=self.contract.symbol,
                    security_id=self.contract.security_id,
                    ts=t_ts,
                    ltp=price,
                    ltq=qty,
                    volume=cum_vol,
                    oi=oi,
                    best_bid=best_bid,
                    best_ask=best_ask,
                )
