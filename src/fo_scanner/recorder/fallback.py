"""Local fallback while Postgres / the SSH tunnel is unreachable.

Full chain payloads exceed Excel's 32,767-character cell limit, so each queued
snapshot is stored as a JSON file (complete replay source). A CSV summary is
appended for inspection; the Excel workbook is rebuilt only periodically.
When the database is reachable again, queued snapshots are inserted and the
local files are cleared.
"""

from __future__ import annotations

import csv
import json
import logging
import os
import uuid
from dataclasses import asdict, replace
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

# Replay a bounded batch each cycle so a long outage cannot stall live fetches.
FLUSH_LIMIT = 8
# Outside market hours there is no live fetch to protect — drain faster.
# Each insert still takes seconds over the SSH tunnel; workbook rebuild is skipped.
OFF_HOURS_FLUSH_LIMIT = 100
# Rebuild the inspection workbook every N queued snapshots, not on every write.
EXCEL_REBUILD_EVERY = 25
EXCEL_MAX_LEG_ROWS = 100_000

_UNDERLYINGS = {NIFTY.key: NIFTY, BANKNIFTY.key: BANKNIFTY}

# SQLSTATE class 08 is connection failure. 57P01/57P02/57P03 are shutdowns.
_CONNECTION_SQLSTATES = {
    "08000",
    "08001",
    "08003",
    "08004",
    "08006",
    "08007",
    "08P01",
    "57P01",
    "57P02",
    "57P03",
}
_CONNECTION_NEEDLES = (
    "connection refused",
    "could not connect",
    "connection timed out",
    "server closed the connection",
    "connection reset",
    "could not receive data",
    "software caused connection abort",
    "ssl connection has been closed",
    "the database system is",
    "connection already closed",
    "terminating connection",
    "could not translate host name",
    "name or service not known",
    "network is unreachable",
    "no route to host",
)
_NOT_OUTAGE_NEEDLES = (
    "statement timeout",
    "canceling statement",
    "query canceled",
    "query cancelled",
    "disk full",
    "no space left",
    "could not extend",
)


def _pgcode(exc: BaseException) -> str | None:
    orig = getattr(exc, "orig", None)
    code = getattr(orig, "pgcode", None) or getattr(exc, "pgcode", None)
    if code:
        return str(code)
    return None


def is_db_unavailable(exc: BaseException) -> bool:
    """True when the failure is a lost database / tunnel connection.

    Statement timeouts and a full disk are database errors, but they are not
    an outage: the snapshot was not stored because the write itself failed.
    """
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        text = str(current).lower()
        if any(needle in text for needle in _NOT_OUTAGE_NEEDLES):
            return False
        code = _pgcode(current)
        if code in {"57014", "53100", "53200"}:
            return False
        if code in _CONNECTION_SQLSTATES:
            return True
        if isinstance(current, DBAPIError) and getattr(current, "connection_invalidated", False):
            return True
        if any(needle in text for needle in _CONNECTION_NEEDLES):
            return True
        if isinstance(current, InterfaceError) and code is None:
            # Driver interface errors are connection-level unless a SQLSTATE says otherwise.
            if not any(needle in text for needle in _NOT_OUTAGE_NEEDLES):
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


def _write_atomic(path: Path, text: str) -> None:
    """Write text, fsync the file, then rename so a crash cannot leave a partial file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    try:
        with tmp.open("w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        tmp.replace(path)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def snapshot_to_record(snap: OptionChainSnapshot, fallback_id: str | None = None) -> dict[str, Any]:
    fid = fallback_id or getattr(snap, "fallback_id", None) or uuid.uuid4().hex
    return {
        "fallback_id": fid,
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
    fallback_id = record.get("fallback_id")
    if not fallback_id:
        raise ValueError("fallback record is missing fallback_id")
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
        fallback_id=str(fallback_id),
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
        self.failed_dir = self.fallback_dir / "failed"
        self.excel_path = self.fallback_dir / "pending_snapshots.xlsx"
        self.csv_path = self.fallback_dir / "pending_snapshots.csv"
        self.state_path = self.fallback_dir / "outage_state.json"
        self.log_path = log_path or LOG_PATH
        self._outage_open = False
        self._outage_started: datetime | None = None
        self._queued_in_outage = 0
        self._queues_since_excel = 0
        self._restore_outage_state()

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

    def _state_payload(self) -> dict[str, Any]:
        return {
            "outage_open": self._outage_open,
            "outage_started": _iso(self._outage_started),
            "queued_in_outage": self._queued_in_outage,
        }

    def _save_outage_state(self) -> None:
        try:
            _write_atomic(self.state_path, json.dumps(self._state_payload()))
        except Exception:
            log.exception("Could not persist fallback outage state")

    def _restore_outage_state(self) -> None:
        """Remember an open outage across a recorder restart."""
        if self.state_path.exists():
            try:
                data = json.loads(self.state_path.read_text(encoding="utf-8"))
            except Exception:
                log.exception("Could not read fallback outage state")
                data = {}
            if data.get("outage_open"):
                self._outage_open = True
                self._outage_started = _parse_dt(data.get("outage_started"))
                self._queued_in_outage = int(data.get("queued_in_outage") or 0)
                return
        if self.pending_count() > 0:
            self._outage_open = True
            oldest = min(self.queue_dir.glob("*.json"), key=lambda p: p.stat().st_mtime)
            self._outage_started = datetime.fromtimestamp(oldest.stat().st_mtime, tz=timezone.utc)
            self._queued_in_outage = self.pending_count()

    def _mark_outage_start(self) -> None:
        if self._outage_open:
            return
        self._outage_open = True
        self._outage_started = now_ist()
        self._queued_in_outage = 0
        self._save_outage_state()
        self._append_log(
            f"DB DOWN from {self._outage_started.strftime('%Y-%m-%d %H:%M:%S %Z')} "
            "— saving snapshots to local fallback"
        )

    def queue_snapshot(self, snap: OptionChainSnapshot) -> Path:
        self._mark_outage_start()
        self.queue_dir.mkdir(parents=True, exist_ok=True)
        record = snapshot_to_record(snap)
        queued_at = record["queued_at"] or ""
        path = self.queue_dir / f"{queued_at.replace(':', '')}_{record['fallback_id']}.json"
        _write_atomic(path, json.dumps(record))
        self._queued_in_outage += 1
        self._save_outage_state()
        self._append_csv(record)
        self._queues_since_excel += 1
        if self._queues_since_excel == 1 or self._queues_since_excel >= EXCEL_REBUILD_EVERY:
            self._rewrite_excel()
            self._queues_since_excel = 1 if self._queues_since_excel >= EXCEL_REBUILD_EVERY else self._queues_since_excel
        log.warning(
            "Queued snapshot locally %s %s legs=%s file=%s",
            snap.underlying.key,
            snap.expiry,
            len(snap.legs),
            path.name,
        )
        return path

    def _append_csv(self, record: dict[str, Any]) -> None:
        try:
            self.fallback_dir.mkdir(parents=True, exist_ok=True)
            new_file = not self.csv_path.exists()
            with self.csv_path.open("a", encoding="utf-8", newline="") as fh:
                writer = csv.writer(fh)
                if new_file:
                    writer.writerow(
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
                writer.writerow(
                    [
                        record.get("fallback_id"),
                        record.get("queued_at"),
                        record.get("underlying"),
                        record.get("expiry"),
                        record.get("underlying_ltp"),
                        record.get("received_at"),
                        len(record.get("legs") or []),
                    ]
                )
                fh.flush()
                os.fsync(fh.fileno())
        except Exception:
            log.exception("Could not append fallback CSV summary")

    def _quarantine(self, path: Path, reason: str) -> None:
        self.failed_dir.mkdir(parents=True, exist_ok=True)
        dest = self.failed_dir / path.name
        if dest.exists():
            dest = self.failed_dir / f"{path.stem}_{uuid.uuid4().hex[:8]}{path.suffix}"
        try:
            path.replace(dest)
        except Exception:
            log.exception("Could not move fallback file %s to failed/", path.name)
            return
        self._append_log(f"Moved fallback file {path.name} to failed/ ({reason})")

    def _load_records(
        self, *, limit: int | None = None
    ) -> list[tuple[Path, dict[str, Any]]]:
        """Load queue files. If limit is set, stop after that many readable records."""
        if not self.queue_dir.exists():
            return []
        out: list[tuple[Path, dict[str, Any]]] = []
        for path in sorted(self.queue_dir.glob("*.json")):
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(payload, dict):
                    raise ValueError("fallback JSON is not an object")
                out.append((path, payload))
                if limit is not None and len(out) >= limit:
                    break
            except Exception as exc:
                log.exception("Could not read fallback file %s", path.name)
                self._quarantine(path, f"unreadable JSON: {type(exc).__name__}")
        return out

    def _rewrite_excel(self) -> None:
        """Rebuild the inspection workbook. Failures must not undo a saved JSON queue file."""
        tmp = self.excel_path.with_suffix(".xlsx.tmp")
        try:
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
            leg_rows = 0
            legs_capped = False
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
                if legs_capped:
                    continue
                for leg in rec.get("legs") or []:
                    if leg_rows >= EXCEL_MAX_LEG_ROWS:
                        legs_capped = True
                        break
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
                    leg_rows += 1
            wb.save(tmp)
            tmp.replace(self.excel_path)
        except Exception:
            log.warning(
                "Could not refresh fallback Excel workbook (JSON queue is intact)",
                exc_info=True,
            )
            try:
                tmp.unlink(missing_ok=True)
            except Exception:
                log.exception("Could not remove leftover fallback Excel temp file")

    def _rewrite_csv_from_queue(self) -> None:
        try:
            records = self._load_records()
            if not records:
                if self.csv_path.exists():
                    self.csv_path.unlink()
                return
            lines: list[list[Any]] = [
                [
                    "fallback_id",
                    "queued_at",
                    "underlying",
                    "expiry",
                    "underlying_ltp",
                    "received_at",
                    "leg_count",
                ]
            ]
            for _path, rec in records:
                lines.append(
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
            tmp = self.csv_path.with_suffix(".csv.tmp")
            with tmp.open("w", encoding="utf-8", newline="") as fh:
                csv.writer(fh).writerows(lines)
                fh.flush()
                os.fsync(fh.fileno())
            tmp.replace(self.csv_path)
        except Exception:
            log.exception("Could not refresh fallback CSV summary")

    def flush(
        self,
        insert_fn: Callable[[OptionChainSnapshot], int],
        already_stored: Callable[[OptionChainSnapshot], bool] | None = None,
        *,
        limit: int = FLUSH_LIMIT,
        refresh_workbook: bool = True,
    ) -> int:
        """Insert queued snapshots. Returns how many were transferred.

        Set refresh_workbook=False during large off-hours drains: rebuilding the
        Excel/CSV inspection views re-reads the whole queue and dominates runtime.
        Workbook views are refreshed when the queue is cleared.
        """
        records = self._load_records(limit=limit)
        if not records:
            if self._outage_open and self.pending_count() == 0:
                self._close_outage(transferred=0)
            return 0
        transferred = 0
        for path, rec in records:
            try:
                snap = record_to_snapshot(rec)
            except Exception as exc:
                self._quarantine(path, f"invalid record: {type(exc).__name__}")
                continue
            try:
                if already_stored is not None and already_stored(snap):
                    path.unlink(missing_ok=True)
                    transferred += 1
                    continue
                insert_fn(snap)
            except Exception as exc:
                if is_db_unavailable(exc):
                    log.warning("Fallback flush paused — database still unavailable")
                    if refresh_workbook:
                        self._rewrite_excel()
                        self._rewrite_csv_from_queue()
                    return transferred
                log.exception("Fallback flush failed for %s", path.name)
                self._quarantine(path, f"replay error: {type(exc).__name__}")
                continue
            path.unlink(missing_ok=True)
            transferred += 1
        remaining = self.pending_count()
        if remaining == 0:
            if self._outage_open:
                self._close_outage(transferred=transferred)
            elif refresh_workbook:
                self._rewrite_excel()
                self._rewrite_csv_from_queue()
        elif refresh_workbook:
            self._rewrite_excel()
            self._rewrite_csv_from_queue()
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
            "and cleared local fallback"
        )
        self._outage_open = False
        self._outage_started = None
        self._queued_in_outage = 0
        self.state_path.unlink(missing_ok=True)
        if self.pending_count() == 0:
            if self.excel_path.exists():
                try:
                    self.excel_path.unlink()
                except Exception:
                    log.warning("Could not remove fallback Excel workbook", exc_info=True)
            if self.csv_path.exists():
                try:
                    self.csv_path.unlink()
                except Exception:
                    log.warning("Could not remove fallback CSV summary", exc_info=True)


# Keep replace imported usage explicit for callers that stamp an id onto a snapshot.
def with_fallback_id(snap: OptionChainSnapshot, fallback_id: str) -> OptionChainSnapshot:
    return replace(snap, fallback_id=fallback_id)
