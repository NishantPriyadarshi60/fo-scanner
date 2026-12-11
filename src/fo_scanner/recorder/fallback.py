"""Local fallback while Postgres / the SSH tunnel is unreachable.

Full chain payloads exceed Excel's 32,767-character cell limit, so each queued
snapshot is stored as a JSON file (complete replay source) and mirrored into
an Excel workbook for inspection. When the database is reachable again, queued
snapshots are inserted and the local files are cleared.
"""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import asdict
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable

from openpyxl import Workbook
from sqlalchemy.exc import DBAPIError, InterfaceError, OperationalError

from fo_scanner.config import ROOT
from fo_scanner.market_calendar import now_ist
from fo_scanner.providers.dhan_adapter import (
    BANKNIFTY,
    NIFTY,
    ChainLeg,
    OptionChainSnapshot,
    UnderlyingSpec,
)

log = logging.getLogger(__name__)

FALLBACK_DIR = ROOT / "data" / "fallback"
QUEUE_DIR = FALLBACK_DIR / "queue"
EXCEL_PATH = FALLBACK_DIR / "pending_snapshots.xlsx"
LOG_PATH = ROOT / "logs" / "db_fallback.log"

_UNDERLYINGS = {NIFTY.key: NIFTY, BANKNIFTY.key: BANKNIFTY}


def is_db_unavailable(exc: BaseException) -> bool:
    """True when the failure is a lost database / tunnel connection."""
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, (OperationalError, InterfaceError)):
            return True
        if isinstance(current, DBAPIError) and getattr(current, "connection_invalidated", False):
            return True
        text = str(current).lower()
        if any(
            needle in text
            for needle in (
                "connection refused",
                "could not connect",
                "connection timed out",
                "server closed the connection",
                "connection reset",
                "ssl connection has been closed",
                "the database system is",
            )
        ):
            return True
        current = current.__cause__ or current.__context__
    return False


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value)


def snapshot_to_record(snap: OptionChainSnapshot) -> dict[str, Any]:
    return {
        "fallback_id": uuid.uuid4().hex,
        "queued_at": _iso(datetime.now(timezone.utc)),
        "underlying": snap.underlying.key,
        "expiry": snap.expiry.isoformat(),
        "underlying_ltp": snap.underlying_ltp,
        "received_at": _iso(snap.received_at),
        "price_obs_at": _iso(snap.price_obs_at),
        "oi_obs_at": _iso(snap.oi_obs_at),
        "greeks_obs_at": _iso(snap.greeks_obs_at),
        "raw": snap.raw,
        "legs": [asdict(leg) for leg in snap.legs],
    }


def record_to_snapshot(record: dict[str, Any]) -> OptionChainSnapshot:
    key = record["underlying"]
    underlying = _UNDERLYINGS.get(key)
    if underlying is None:
        underlying = UnderlyingSpec(key, 0, "IDX_I")
    legs = tuple(ChainLeg(**leg) for leg in record["legs"])
    received = _parse_dt(record["received_at"])
    if received is None:
        received = datetime.now(timezone.utc)
    return OptionChainSnapshot(
        underlying=underlying,
        expiry=date.fromisoformat(record["expiry"]),
        underlying_ltp=record.get("underlying_ltp"),
        legs=legs,
        raw=record.get("raw") or {},
        received_at=received,
        price_obs_at=_parse_dt(record.get("price_obs_at")),
        oi_obs_at=_parse_dt(record.get("oi_obs_at")),
        greeks_obs_at=_parse_dt(record.get("greeks_obs_at")),
    )


class LocalFallback:
    def __init__(
        self,
        *,
        fallback_dir: Path | None = None,
        log_path: Path | None = None,
    ) -> None:
        self.fallback_dir = fallback_dir or FALLBACK_DIR
        self.queue_dir = self.fallback_dir / "queue"
        self.excel_path = self.fallback_dir / "pending_snapshots.xlsx"
        self.log_path = log_path or LOG_PATH
        self._outage_open = False
        self._outage_started: datetime | None = None
        self._queued_in_outage = 0

    def pending_count(self) -> int:
        if not self.queue_dir.exists():
            return 0
        return len(list(self.queue_dir.glob("*.json")))

    def _append_log(self, message: str) -> None:
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        stamp = now_ist().strftime("%Y-%m-%d %H:%M:%S %Z")
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(f"{stamp}  {message}\n")
        log.warning("%s", message)

    def _mark_outage_start(self) -> None:
        if self._outage_open:
            return
        self._outage_open = True
        self._outage_started = now_ist()
        self._queued_in_outage = 0
        self._append_log(
            f"DB DOWN from {self._outage_started.strftime('%Y-%m-%d %H:%M:%S %Z')} "
            "— saving snapshots to local Excel fallback"
        )

    def queue_snapshot(self, snap: OptionChainSnapshot) -> Path:
        self._mark_outage_start()
        self.queue_dir.mkdir(parents=True, exist_ok=True)
        record = snapshot_to_record(snap)
        path = self.queue_dir / f"{record['queued_at'].replace(':', '')}_{record['fallback_id']}.json"
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(record), encoding="utf-8")
        tmp.replace(path)
        self._queued_in_outage += 1
        self._rewrite_excel()
        log.warning(
            "Queued snapshot locally %s %s legs=%s file=%s",
            snap.underlying.key,
            snap.expiry,
            len(snap.legs),
            path.name,
        )
        return path

    def _load_records(self) -> list[tuple[Path, dict[str, Any]]]:
        if not self.queue_dir.exists():
            return []
        out: list[tuple[Path, dict[str, Any]]] = []
        for path in sorted(self.queue_dir.glob("*.json")):
            try:
                out.append((path, json.loads(path.read_text(encoding="utf-8"))))
            except Exception:
                log.exception("Could not read fallback file %s", path.name)
        return out

    def _rewrite_excel(self) -> None:
        records = self._load_records()
        self.fallback_dir.mkdir(parents=True, exist_ok=True)
        if not records:
            if self.excel_path.exists():
                self.excel_path.unlink()
            return
        wb = Workbook()
        snaps = wb.active
        snaps.title = "snapshots"
        snaps.append(
            [
                "fallback_id",
                "queued_at",
                "underlying",
                "expiry",
                "underlying_ltp",
                "received_at",
                "leg_count",
            ]
        )
        legs = wb.create_sheet("legs")
        legs.append(
            [
                "fallback_id",
                "strike",
                "option_type",
                "security_id",
                "last_price",
                "bid",
                "ask",
                "volume",
                "oi",
                "previous_oi",
                "oi_change",
                "iv",
            ]
        )
        for _path, rec in records:
            snaps.append(
                [
                    rec.get("fallback_id"),
                    rec.get("queued_at"),
                    rec.get("underlying"),
                    rec.get("expiry"),
                    rec.get("underlying_ltp"),
                    rec.get("received_at"),
                    len(rec.get("legs") or []),
                ]
            )
            for leg in rec.get("legs") or []:
                legs.append(
                    [
                        rec.get("fallback_id"),
                        leg.get("strike"),
                        leg.get("option_type"),
                        leg.get("security_id"),
                        leg.get("last_price"),
                        leg.get("bid"),
                        leg.get("ask"),
                        leg.get("volume"),
                        leg.get("oi"),
                        leg.get("previous_oi"),
                        leg.get("oi_change"),
                        leg.get("iv"),
                    ]
                )
        tmp = self.excel_path.with_suffix(".xlsx.tmp")
        wb.save(tmp)
        tmp.replace(self.excel_path)

    def flush(
        self,
        insert_fn: Callable[[OptionChainSnapshot], int],
        already_stored: Callable[[OptionChainSnapshot], bool] | None = None,
    ) -> int:
        """Insert queued snapshots. Returns how many were transferred."""
        records = self._load_records()
        if not records:
            if self._outage_open:
                self._close_outage(transferred=0)
            return 0
        transferred = 0
        for path, rec in records:
            snap = record_to_snapshot(rec)
            try:
                if already_stored is not None and already_stored(snap):
                    path.unlink(missing_ok=True)
                    transferred += 1
                    continue
                insert_fn(snap)
            except Exception as exc:
                if is_db_unavailable(exc):
                    log.warning("Fallback flush paused — database still unavailable")
                    self._rewrite_excel()
                    return transferred
                log.exception("Fallback flush failed for %s", path.name)
                self._rewrite_excel()
                return transferred
            path.unlink(missing_ok=True)
            transferred += 1
        self._rewrite_excel()
        if self.pending_count() == 0:
            self._close_outage(transferred=transferred)
        return transferred

    def _close_outage(self, *, transferred: int) -> None:
        ended = now_ist()
        started = self._outage_started
        window = ""
        if started is not None:
            window = (
                f" from {started.strftime('%Y-%m-%d %H:%M:%S %Z')}"
                f" to {ended.strftime('%Y-%m-%d %H:%M:%S %Z')}"
            )
        self._append_log(
            f"DB UP{window} — transferred {transferred} queued snapshot(s) to database "
            "and cleared local Excel fallback"
        )
        self._outage_open = False
        self._outage_started = None
        self._queued_in_outage = 0
        if self.excel_path.exists() and self.pending_count() == 0:
            self.excel_path.unlink()
