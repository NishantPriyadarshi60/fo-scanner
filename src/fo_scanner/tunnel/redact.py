"""Logging filter: last line of defence — replaces known secret strings in any log record."""

from __future__ import annotations

import logging
from typing import Iterable


class RedactFilter(logging.Filter):
    def __init__(self, secrets: Iterable[str] = ()) -> None:
        super().__init__()
        self._secrets: set[str] = {s for s in secrets if s}

    def add(self, secret: str) -> None:
        if secret:
            self._secrets.add(secret)

    def filter(self, record: logging.LogRecord) -> bool:
        if not self._secrets:
            return True
        try:
            msg = record.getMessage()
        except Exception:
            msg = str(record.msg)
        changed = False
        for s in sorted(self._secrets, key=len, reverse=True):
            if s in msg:
                msg = msg.replace(s, "[REDACTED]")
                changed = True
        if record.exc_info or record.exc_text:
            # Render + scrub the traceback ourselves, then drop the raw exc_info.
            fmt = logging.Formatter()
            text = record.exc_text or fmt.formatException(record.exc_info)  # type: ignore[arg-type]
            for s in self._secrets:
                text = text.replace(s, "[REDACTED]")
            record.exc_text = text
            record.exc_info = None
        if changed:
            record.msg, record.args = msg, ()
        return True
