"""Access log of the API front: JSON Lines in ``/var/log/local-ai/api-access.log``.

One line per request: who (token id and client label), what (endpoint, model, upstream),
outcome (status, latency, time to first byte) and token counts. Never request or response
bodies, never headers, never secrets (ai-security.md §7.8: audit trail separate from debug
logs, no prompt contents).
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from local_ai_infra.core.console import redact

log = logging.getLogger("local_ai.apifront")


@dataclass
class AccessRecord:
    request_id: str
    client: str
    token_id: str
    method: str
    endpoint: str
    model: str | None
    upstream: str | None
    status: int
    latency_s: float
    ttft_s: float | None = None
    stream: bool = False
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    ip: str | None = None
    outcome: str = "ok"
    """``ok``, ``client_closed``, ``upstream_error``, ``rejected``."""


class AccessLog:
    def __init__(self, path: Path | None) -> None:
        self.path = path
        self._lock = threading.Lock()
        self._warned = False

    def write(self, record: AccessRecord) -> None:
        if self.path is None:
            return
        entry = {"time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), **asdict(record)}
        entry["latency_s"] = round(record.latency_s, 4)
        if record.ttft_s is not None:
            entry["ttft_s"] = round(record.ttft_s, 4)
        line = redact(json.dumps(entry, sort_keys=True)) + "\n"
        try:
            with self._lock:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o640)
                with os.fdopen(fd, "a", encoding="utf-8") as handle:
                    handle.write(line)
        except OSError as exc:
            if not self._warned:  # never fail a request because of the access log
                log.warning("access log %s not writable: %s", self.path, exc)
                self._warned = True
