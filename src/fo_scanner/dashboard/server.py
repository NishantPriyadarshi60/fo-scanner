"""Local dashboard server: stdlib http.server + static HTML/CSS/JS.

Usage:
  python -m fo_scanner.dashboard --demo              # synthetic data, no DB
  python -m fo_scanner.dashboard                     # read-only Postgres via Settings
  python -m fo_scanner.dashboard --host 127.0.0.1 --port 8765

Only GET/HEAD are served. In Postgres mode every query runs in a READ ONLY
transaction; the server never applies migrations and never reads `.env` itself
(connection details come from the existing `Settings` loader).
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse

from fo_scanner.insights.service import InsightsError, InsightsService
from fo_scanner.personal.diary import DiaryError, day_recap, personal_report

log = logging.getLogger("fo_scanner.dashboard")

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765


def _clean(obj: Any) -> Any:
    """JSON-safe: NaN/inf → null (browsers reject NaN in JSON)."""
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {k: _clean(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_clean(v) for v in obj]
    return obj


def load_index_html() -> bytes:
    return resources.files("fo_scanner.dashboard").joinpath("static/index.html").read_bytes()


def _is_db_error(exc: BaseException) -> bool:
    try:
        from sqlalchemy.exc import DBAPIError, OperationalError
    except Exception:  # pragma: no cover
        return False
    return isinstance(exc, (OperationalError, DBAPIError))


def _db_error_message(exc: BaseException) -> str:
    """User-facing reason. Connection failures name the tunnel, not the exception class."""
    text = str(exc).lower()
    if any(
        needle in text
        for needle in (
            "connection refused",
            "could not connect",
            "timeout expired",
            "connection timed out",
            "connection reset",
            "server closed the connection",
        )
    ):
        return (
            "Database unreachable. Start the SSH tunnel to Postgres, then click Refresh."
        )
    return "Database query failed."


def make_handler(service: InsightsService) -> type[BaseHTTPRequestHandler]:
    index = load_index_html()
    lock = threading.Lock() if service.source.mode == "demo" else None

    def q(params: dict, name: str) -> str | None:
        vals = params.get(name)
        return vals[0] if vals else None

    def _personal(params: dict) -> Any:
        try:
            return personal_report(view=q(params, "view"), anchor=q(params, "anchor"))
        except DiaryError as exc:
            raise InsightsError(str(exc)) from None

    def _personal_day(params: dict) -> Any:
        try:
            return day_recap(day=q(params, "date"))
        except DiaryError as exc:
            raise InsightsError(str(exc)) from None

    routes: dict[str, Callable[[dict], Any]] = {
        "/api/health": lambda p: {"ok": True, "mode": service.source.mode, "read_only": True},
        "/api/meta": lambda p: service.meta(),
        "/api/buildup": lambda p: service.buildup(q(p, "underlying"), q(p, "expiry"), q(p, "window"), q(p, "band")),
        "/api/oi": lambda p: service.oi_structure(q(p, "underlying"), q(p, "expiry"), q(p, "window")),
        "/api/straddle": lambda p: service.straddle(q(p, "underlying"), q(p, "expiry"), q(p, "window")),
        "/api/basis-qc": lambda p: service.basis_qc(q(p, "underlying"), q(p, "expiry"), q(p, "window")),
        "/api/dashboard": lambda p: service.dashboard(q(p, "underlying"), q(p, "expiry"), q(p, "window"), q(p, "band")),
        "/api/gex-orderflow": lambda p: service.gex_orderflow(q(p, "underlying"), q(p, "expiry"), q(p, "band")),
        "/api/personal": _personal,
        "/api/personal/day": _personal_day,
    }

    class Handler(BaseHTTPRequestHandler):
        server_version = "fo-scanner-dashboard/0.1"

        def log_message(self, fmt: str, *args) -> None:  # quieter default logging
            log.info("%s %s", self.address_string(), fmt % args)

        def _send(self, status: int, body: bytes, ctype: str, head: bool = False) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            if not head:
                self.wfile.write(body)

        def _json(self, status: int, payload: Any, head: bool = False) -> None:
            body = json.dumps(_clean(payload), separators=(",", ":"), default=str).encode("utf-8")
            self._send(status, body, "application/json; charset=utf-8", head)

        def _handle(self, head: bool) -> None:
            url = urlparse(self.path)
            path = url.path.rstrip("/") or "/"
            if path in ("/", "/index.html"):
                self._send(200, index, "text/html; charset=utf-8", head)
                return
            route = routes.get(path)
            if route is None:
                self._json(404, {"error": "not_found", "path": path}, head)
                return
            params = parse_qs(url.query)
            try:
                if lock is not None:
                    with lock:
                        payload = route(params)
                else:
                    payload = route(params)
            except InsightsError as exc:
                self._json(400, {"error": "bad_request", "message": str(exc)}, head)
                return
            except Exception as exc:  # noqa: BLE001
                if _is_db_error(exc):
                    log.warning("Database unavailable: %s", type(exc).__name__)
                    self._json(
                        503,
                        {"error": "database_unavailable", "message": _db_error_message(exc)},
                        head,
                    )
                else:
                    log.exception("Unhandled error on %s", path)
                    self._json(500, {"error": "internal_error", "message": type(exc).__name__}, head)
                return
            self._json(200, payload, head)

        def do_GET(self) -> None:  # noqa: N802
            self._handle(head=False)

        def do_HEAD(self) -> None:  # noqa: N802
            self._handle(head=True)

        def _reject(self) -> None:
            self.send_response(HTTPStatus.METHOD_NOT_ALLOWED)
            self.send_header("Allow", "GET, HEAD")
            self.send_header("Content-Length", "0")
            self.end_headers()

        do_POST = do_PUT = do_PATCH = do_DELETE = _reject  # read-only dashboard

    return Handler


def build_service(demo: bool) -> InsightsService:
    if demo:
        from fo_scanner.insights.demo_source import DemoChainSource

        return InsightsService(DemoChainSource())
    from fo_scanner.insights.postgres_source import PostgresChainSource

    return InsightsService(PostgresChainSource())


def make_server(service: InsightsService, host: str = DEFAULT_HOST, port: int = DEFAULT_PORT) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer((host, port), make_handler(service))
    server.daemon_threads = True
    return server


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="F&O scanner local dashboard (read-only)")
    parser.add_argument("--host", default=DEFAULT_HOST, help=f"bind address (default {DEFAULT_HOST})")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"port (default {DEFAULT_PORT})")
    parser.add_argument("--demo", action="store_true", help="serve synthetic demo data; no Postgres needed")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    service = build_service(args.demo)
    server = make_server(service, args.host, args.port)
    host, port = server.server_address[:2]
    mode = "DEMO data" if args.demo else "Postgres (read-only)"
    print(f"F&O dashboard [{mode}] on http://{host}:{port}/  (Ctrl+C to stop)", flush=True)
    if args.host not in ("127.0.0.1", "localhost", "::1"):
        print("Warning: bound to a non-loopback address; anyone on your network can view it.", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
