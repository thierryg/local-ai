"""TLS certificate metrics, from the status file of ``local-ai-cert-check.service``.

The check service (root, twice a day and after every console renewal) writes
``/var/lib/local-ai-cert/status.json``; the agent only reads it at scrape time, like a
node_exporter textfile collector, so a scrape never performs a TLS handshake. Staleness is
visible through ``local_ai_tls_cert_check_timestamp_seconds`` (alert TLSCertCheckFailed).
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from local_ai_infra.monitoring.prometheus import MetricFamily

DEFAULT_STATUS_FILE = Path("/var/lib/local-ai-cert/status.json")
LEVEL_VALUES = {"OK": 0, "WARNING": 1, "CRITICAL": 2, "UNKNOWN": 3}


def read_status(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def tls_families(status: Mapping[str, Any] | None) -> list[MetricFamily]:
    not_after = MetricFamily(
        "local_ai_tls_cert_not_after_seconds",
        "gauge",
        "Expiry (UNIX time) of the certificate served by Caddy on each site",
    )
    success = MetricFamily(
        "local_ai_tls_cert_check_success",
        "gauge",
        "1 if the last certificate check could read the served certificate, else 0",
    )
    checked = MetricFamily(
        "local_ai_tls_cert_check_timestamp_seconds",
        "gauge",
        "UNIX time of the last certificate check",
    )
    level = MetricFamily(
        "local_ai_tls_cert_status",
        "gauge",
        "Certificate status: 0 OK, 1 WARNING, 2 CRITICAL, 3 UNKNOWN",
    )
    overdue = MetricFamily(
        "local_ai_tls_cert_renewal_overdue",
        "gauge",
        "1 if Caddy should already have renewed the certificate, else 0",
    )
    families = [not_after, success, checked, level, overdue]
    if not status:
        return families
    stamp = float(status.get("checked_at") or 0)
    for site in status.get("sites") or []:
        if not isinstance(site, Mapping):
            continue
        info = site.get("site") or {}
        labels = {"site": str(info.get("name", "")), "domain": str(info.get("server_name", ""))}
        served = site.get("served") or {}
        details = served.get("details") if isinstance(served, Mapping) else None
        ok = isinstance(details, Mapping) and not served.get("error")
        success.add(labels, 1 if ok else 0)
        checked.add(labels, stamp)
        level.add(labels, LEVEL_VALUES.get(str(site.get("level")), 3))
        renewal = site.get("renewal") or {}
        overdue.add(labels, 1 if isinstance(renewal, Mapping) and renewal.get("overdue") else 0)
        if ok and isinstance(details, Mapping):
            try:
                expiry = datetime.fromisoformat(str(details["not_after"])).timestamp()
            except (KeyError, ValueError):
                continue
            issuer = str(details.get("issuer_label") or details.get("issuer_cn") or "")
            not_after.add(labels | {"issuer": issuer}, expiry)
    return families
