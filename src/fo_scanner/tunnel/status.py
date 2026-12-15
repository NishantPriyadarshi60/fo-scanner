"""Small status file (no secrets): data/tunnel_status.json, written atomically."""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path

from fo_scanner.market_calendar import now_ist


class StatusFile:
    def __init__(self, path: Path | None) -> None:
        self.path = path

    def write(self, payload: dict) -> None:
        if self.path is None:
            return
        doc = {**payload, "pid": os.getpid(), "updated_at": now_ist().isoformat()}
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(self.path.suffix + ".tmp")
            tmp.write_text(json.dumps(doc, indent=2, default=str), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError:
            pass  # status is best-effort; never break the tunnel
