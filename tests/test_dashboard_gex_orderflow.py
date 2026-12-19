"""Tests for default-expiry bug fix and /api/gex-orderflow dashboard endpoint."""

from __future__ import annotations

import json
import threading
import urllib.request
from datetime import date, datetime
from pathlib import Path

from fo_scanner.dashboard.server import make_server
from fo_scanner.insights.demo_source import DemoChainSource
from fo_scanner.insights.models import Target
from fo_scanner.insights.postgres_source import order_targets_active_first
from fo_scanner.insights.service import InsightsService
from fo_scanner.market_calendar import IST


def _http_get(url: str) -> tuple[int, dict, bytes]:
    with urllib.request.urlopen(url, timeout=5) as resp:
        return resp.status, dict(resp.headers), resp.read()


def test_default_expiry_bug_fix_puts_nearest_active_expiry_first():
    t = datetime(2026, 12, 18, 12, 0, tzinfo=IST)
    targets = [
        Target("NIFTY", date(2026, 12, 8), t, 100),
        Target("NIFTY", date(2026, 12, 15), t, 300),  # expired
        Target("NIFTY", date(2026, 12, 22), t, 250),  # nearest active
        Target("NIFTY", date(2026, 12, 29), t, 180),  # next active
    ]
    ordered = order_targets_active_first(targets, today=date(2026, 12, 18))
    assert [x.expiry for x in ordered] == [
        date(2026, 12, 22),
        date(2026, 12, 29),
        date(2026, 12, 15),
        date(2026, 12, 8),
    ]


def test_dashboard_gex_orderflow_endpoint_offline_and_live_mock(tmp_path: Path):
    # 1. Demo source with offline orderflow (graceful empty state, never crashes)
    svc = InsightsService(DemoChainSource(), orderflow_status_path=tmp_path / "missing_status.json")
    server = make_server(svc, host="127.0.0.1", port=0)
    th = threading.Thread(target=server.serve_forever, daemon=True)
    th.start()
    try:
        host, port = server.server_address[:2]
        status, _, body = _http_get(f"http://{host}:{port}/api/gex-orderflow?underlying=NIFTY")
        assert status == 200
        payload = json.loads(body)
        assert payload["underlying"] == "NIFTY"
        assert payload["gex"] is not None
        assert payload["gex"]["gex_regime"] in {"ABOVE_FLIP", "BELOW_FLIP"}
        assert len(payload["gex"]["strikes"]) > 0
        assert payload["orderflow"]["online"] is False
        assert payload["signals"] == []

        # Also verify / serves upgraded HTML with GEX & Orderflow tab
        st_html, _, html = _http_get(f"http://{host}:{port}/")
        assert st_html == 200
        assert b"GEX &amp; Orderflow" in html
        assert b"/api/gex-orderflow" in html
    finally:
        server.shutdown()
        server.server_close()

    # 2. Source with live orderflow bars + absorption event -> triggers live TradeIndication
    class _LiveOrderflowDemo(DemoChainSource):
        def latest_orderflow_state(self, underlying: str = "NIFTY"):
            # Pick a price right near Put Gamma Wall so PUT_WALL_ABSORPTION_BOUNCE fires
            t_exp = [t for t in order_targets_active_first(self.targets()) if t.underlying == "NIFTY"][0].expiry
            snaps = self.session_snapshots("NIFTY", t_exp)
            latest = snaps[-1]
            from fo_scanner.orderflow.gex_engine import compute_gex_profile

            g = compute_gex_profile(
                self.legs(latest.id),
                spot=latest.underlying_ltp or 25800.0,
                expiry=t_exp,
                as_of=latest.received_at,
            )
            wall = g.put_gamma_wall or g.spot
            now_iso = latest.received_at.isoformat()
            return {
                "bars": [
                    {
                        "symbol": "NIFTY-Dec2026-FUT",
                        "security_id": "53001",
                        "bar_ts": now_iso,
                        "open": wall,
                        "high": wall + 5.0,
                        "low": wall - 2.0,
                        "close": wall + 3.0,
                        "volume": 1950,
                        "buy_vol": 1300,
                        "sell_vol": 650,
                        "bar_delta": 650,
                        "session_cvd": 2600,
                        "max_delta": 700,
                        "min_delta": -50,
                        "oi_open": 12_000_000,
                        "oi_close": 11_980_000,
                        "oi_delta": -20_000,
                        "tick_count": 30,
                        "poc": wall,
                        "vah": wall + 20.0,
                        "val": wall - 20.0,
                        "buildup_regime": "LONG_UNWINDING",
                        "buildup_is_strong": False,
                        "buildup_dp": -12.0,
                        "buildup_doi": -20_000,
                        "footprint": {},
                        "imbalances": [],
                    }
                ],
                "events": [
                    {
                        "event_uid": "abs-live-1",
                        "symbol": "NIFTY-Dec2026-FUT",
                        "security_id": "53001",
                        "event_ts": now_iso,
                        "event_type": "ABSORPTION",
                        "side": "BUY",
                        "price": wall,
                        "qty": 1950,
                        "strength": 1.5,
                        "details": {},
                    }
                ],
                "latest_depth": {"walls": [{"side": "BID", "price": wall, "qty": 3250, "ratio": 5.0}]},
                "signals": [],
            }

    svc2 = InsightsService(_LiveOrderflowDemo(), orderflow_status_path=tmp_path / "missing_status.json")
    server2 = make_server(svc2, host="127.0.0.1", port=0)
    th2 = threading.Thread(target=server2.serve_forever, daemon=True)
    th2.start()
    try:
        host, port = server2.server_address[:2]
        status, _, body = _http_get(f"http://{host}:{port}/api/gex-orderflow?underlying=NIFTY")
        assert status == 200
        payload = json.loads(body)
        assert payload["orderflow"]["online"] is True
        assert len(payload["signals"]) >= 1
        assert payload["signals"][0]["setup_type"] == "PUT_WALL_ABSORPTION_BOUNCE"
        assert payload["signals"][0]["direction"] == "LONG"
    finally:
        server2.shutdown()
        server2.server_close()
