import json
import threading
import urllib.error
import urllib.request

import pytest

from fo_scanner.dashboard.server import _clean, make_server
from fo_scanner.insights.demo_source import DemoChainSource
from fo_scanner.insights.service import InsightsService


@pytest.fixture(scope="module")
def base_url():
    server = make_server(InsightsService(DemoChainSource()), "127.0.0.1", 0)
    th = threading.Thread(target=server.serve_forever, daemon=True)
    th.start()
    host, port = server.server_address[:2]
    yield f"http://{host}:{port}"
    server.shutdown()
    server.server_close()


def get(url, method="GET"):
    req = urllib.request.Request(url, method=method)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, r.headers, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read()


Q = "underlying=NIFTY&expiry=2026-12-15&window=30m"


def test_personal_endpoint_is_local_excel(base_url):
    s, _, b = get(base_url + "/api/personal?view=monthly&anchor=2026-12-17")
    data = json.loads(b)
    assert s == 200
    assert data["stored_in_database"] is False
    assert data["source"] == "local_excel"
    assert data["path"] == "data/personal/trader_diary.xlsx"
    s, _, b = get(base_url + "/api/personal?view=signals")
    assert s == 400


def test_index(base_url):
    status, headers, body = get(base_url + "/")
    assert status == 200 and headers["Content-Type"].startswith("text/html")
    assert b"Recorder data check" in body and b"NOT a trading signal" in body


def test_health_and_meta(base_url):
    s, _, b = get(base_url + "/api/health")
    assert s == 200 and json.loads(b) == {"ok": True, "mode": "demo", "read_only": True}
    s, _, b = get(base_url + "/api/meta")
    meta = json.loads(b)
    assert meta["mode"] == "demo"
    names = {u["underlying"] for u in meta["underlyings"]}
    assert names == {"NIFTY", "BANKNIFTY"}


@pytest.mark.parametrize("path", ["/api/buildup", "/api/oi", "/api/straddle", "/api/basis-qc", "/api/dashboard"])
def test_json_endpoints(base_url, path):
    s, h, b = get(f"{base_url}{path}?{Q}")
    assert s == 200 and h["Content-Type"].startswith("application/json")
    assert h["Cache-Control"] == "no-store"
    data = json.loads(b)  # strict JSON (no NaN)
    assert "NaN" not in b.decode()
    if path == "/api/dashboard":
        assert set(data) == {"buildup", "oi", "straddle", "basis_qc"}
    else:
        assert data["has_data"] is True and data["window"]["window"] == "30m"


def test_demo_content_is_realistic(base_url):
    d = json.loads(get(f"{base_url}/api/dashboard?{Q}&band=5")[2])
    b = d["buildup"]
    assert len({r["strike"] for r in b["rows"]}) == 11
    assert sum(b["counts"]["total"].values()) == 102
    assert len(d["oi"]["walls"]["CE"]) == 3 and len(d["oi"]["walls"]["PE"]) == 3
    assert 0.3 < d["oi"]["pcr_full"] < 3
    latest = d["straddle"]["summary"]["latest"]
    assert latest["straddle"] > 0 and latest["band_lower"] < latest["anchor"] < latest["band_upper"]
    assert d["basis_qc"]["status"] in {"ok", "warn", "alert"}


def test_demo_basis_glitch_detected(base_url):
    d = json.loads(get(f"{base_url}/api/basis-qc?underlying=NIFTY&expiry=2026-12-15&window=session")[2])
    assert d["stats"]["anomalies"] >= 1
    assert d["status"] in {"warn", "alert"}


def test_partial_window_flag_in_demo():
    svc = InsightsService(DemoChainSource(minutes=20))
    out = svc.buildup("NIFTY", "2026-12-15", "60m")
    assert out["window"]["partial"] is True and out["window"]["elapsed_minutes"] == 20.0


def test_errors(base_url):
    s, _, b = get(base_url + "/api/buildup?underlying=NIFTY&expiry=2026-12-15&window=7m")
    assert s == 400 and json.loads(b)["error"] == "bad_request"
    s, _, b = get(base_url + "/api/buildup?underlying=NIFTY")
    assert s == 400
    s, _, _ = get(base_url + "/api/nope")
    assert s == 404
    s, h, _ = get(base_url + "/api/meta", method="POST")
    assert s == 405 and h["Allow"] == "GET, HEAD"
    s, _, _ = get(base_url + "/api/meta", method="DELETE")
    assert s == 405


def test_unknown_series_is_empty_not_error(base_url):
    s, _, b = get(base_url + "/api/dashboard?underlying=SENSEX&expiry=2026-12-15&window=15m")
    assert s == 200 and json.loads(b)["buildup"]["has_data"] is False


def test_db_errors_map_to_503():
    from sqlalchemy.exc import OperationalError

    class Broken(DemoChainSource):
        mode = "postgres"

        def session_snapshots(self, u, e):
            raise OperationalError("SELECT 1", {}, Exception("down"))

    server = make_server(InsightsService(Broken()), "127.0.0.1", 0)
    th = threading.Thread(target=server.serve_forever, daemon=True)
    th.start()
    try:
        host, port = server.server_address[:2]
        s, _, b = get(f"http://{host}:{port}/api/buildup?{Q}")
        assert s == 503 and json.loads(b)["error"] == "database_unavailable"
        assert json.loads(b)["message"] == "Database query failed."
    finally:
        server.shutdown()
        server.server_close()


def test_db_connection_refused_names_the_tunnel():
    from sqlalchemy.exc import OperationalError

    class Broken(DemoChainSource):
        mode = "postgres"

        def session_snapshots(self, u, e):
            raise OperationalError(
                "SELECT 1",
                {},
                Exception('connection to server at "127.0.0.1", port 15432 failed: Connection refused'),
            )

    server = make_server(InsightsService(Broken()), "127.0.0.1", 0)
    th = threading.Thread(target=server.serve_forever, daemon=True)
    th.start()
    try:
        host, port = server.server_address[:2]
        s, _, b = get(f"http://{host}:{port}/api/buildup?{Q}")
        body = json.loads(b)
        assert s == 503 and body["error"] == "database_unavailable"
        assert "SSH tunnel" in body["message"]
    finally:
        server.shutdown()
        server.server_close()


def test_clean_nan():
    assert _clean({"a": float("nan"), "b": [float("inf"), 1.0]}) == {"a": None, "b": [None, 1.0]}
