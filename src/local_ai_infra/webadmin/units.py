"""systemd units and polkit rule of the web console.

The reference copies in ``systemd/local-ai-web.service`` and
``systemd/local-ai-caddy.service`` are the output of :func:`web_unit` and
:func:`caddy_unit` with default values; a unit test keeps them in sync.

Hardening follows ai-security.md §7.5 with two documented exceptions for the console:
no ``IPAddressDeny`` (model downloads started from the console need egress until the models
subsystem ships its own downloader unit) and ``DeviceAllow`` for the NVIDIA control
devices (NVML telemetry). Check with ``systemd-analyze security local-ai-web.service``.
"""

from __future__ import annotations

WEB_UNIT = "local-ai-web.service"
CADDY_UNIT = "local-ai-caddy.service"
CADDY_USER = "local-ai-caddy"
CADDY_STATE_DIR = "/var/lib/local-ai-caddy"
POLKIT_RULE = "/etc/polkit-1/rules.d/50-local-ai-web.rules"
CERT_CHECK_UNIT = "local-ai-cert-check.service"
CERT_CHECK_TIMER = "local-ai-cert-check.timer"
CERT_RENEW_UNIT = "local-ai-cert-renew.service"
CERT_STATE_DIR = "/var/lib/local-ai-cert"

_COMMON_HARDENING = """\
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectKernelLogs=yes
ProtectControlGroups=yes
ProtectClock=yes
ProtectHostname=yes
RestrictNamespaces=yes
RestrictSUIDSGID=yes
RestrictRealtime=yes
LockPersonality=yes
SystemCallArchitectures=native
SystemCallFilter=@system-service
SystemCallFilter=~@mount @swap @reboot @raw-io @debug @obsolete @cpu-emulation
RemoveIPC=yes
UMask=0077
"""


def web_unit(
    *,
    exec_start: str = "/opt/local-ai/venv/bin/python -m local_ai_infra.cli.main web serve",
    user: str = "local-ai",
    group: str = "local-ai",
) -> str:
    return f"""\
# Managed by local-ai-infra ("local-ai web setup"). Do not edit; see
# docs/administration/web-console.md. Loopback only: published by {CADDY_UNIT}.
[Unit]
Description=local-ai web administration console
After=network-online.target
Wants=network-online.target
Before={CADDY_UNIT}

[Service]
Type=exec
User={user}
Group={group}
# Read runtime logs with journalctl.
SupplementaryGroups=systemd-journal
ExecStart={exec_start}
Restart=on-failure
RestartSec=5s
TimeoutStopSec=20s
Environment=PYTHONDONTWRITEBYTECODE=1
Environment=HF_HUB_DISABLE_TELEMETRY=1
{_COMMON_HARDENING}ReadWritePaths=/etc/local-ai /var/lib/local-ai /var/log/local-ai \
  /var/backups/local-ai /var/cache/local-ai
PrivateDevices=no
DevicePolicy=closed
# NVML (GPU telemetry). Absent devices are ignored.
DeviceAllow=/dev/nvidiactl rw
DeviceAllow=char-nvidia-frontend rw
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6 AF_NETLINK
CapabilityBoundingSet=
AmbientCapabilities=
MemoryMax=2G
TasksMax=256
LimitNOFILE=4096

[Install]
WantedBy=multi-user.target
"""


def caddy_unit(
    *,
    caddy: str = "/opt/local-ai/caddy/2.11.9/caddy",
    caddyfile: str = "/etc/local-ai/caddy/Caddyfile",
) -> str:
    return f"""\
# Managed by local-ai-infra ("local-ai web setup"). Do not edit; see
# docs/administration/web-console.md. TLS front of the console (decision D-02).
[Unit]
Description=local-ai TLS front (Caddy)
After=network-online.target {WEB_UNIT}
Wants=network-online.target

[Service]
Type=notify
User={CADDY_USER}
Group={CADDY_USER}
StateDirectory=local-ai-caddy
StateDirectoryMode=0700
Environment=XDG_DATA_HOME={CADDY_STATE_DIR}
Environment=XDG_CONFIG_HOME={CADDY_STATE_DIR}/config
ExecStart={caddy} run --config {caddyfile} --adapter caddyfile
Restart=on-failure
RestartSec=5s
TimeoutStopSec=10s
LimitNOFILE=1048576
# Bind ports below 1024 (80 for ACME HTTP-01 and redirects) without root.
AmbientCapabilities=CAP_NET_BIND_SERVICE
CapabilityBoundingSet=CAP_NET_BIND_SERVICE
{_COMMON_HARDENING}PrivateDevices=yes
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6 AF_NETLINK
MemoryMax=1G
TasksMax=512

[Install]
WantedBy=multi-user.target
"""


_CERT_HARDENING = """\
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
PrivateDevices=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectKernelLogs=yes
ProtectControlGroups=yes
ProtectClock=yes
ProtectHostname=yes
RestrictNamespaces=yes
RestrictSUIDSGID=yes
RestrictRealtime=yes
LockPersonality=yes
SystemCallArchitectures=native
SystemCallFilter=@system-service
SystemCallFilter=~@mount @swap @reboot @raw-io @debug @obsolete @cpu-emulation
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6
# Read Caddy's 0700 storage, restore file ownership after a rollback.
CapabilityBoundingSet=CAP_CHOWN CAP_DAC_OVERRIDE CAP_DAC_READ_SEARCH CAP_FOWNER
StateDirectory=local-ai-cert
StateDirectoryMode=0755
UMask=0022
"""


def _cert_unit(description: str, exec_start: str, extra_rw: str) -> str:
    return f"""\
# Managed by local-ai-infra ("local-ai web setup"). Do not edit; see
# docs/administration/web-console.md (Certificates). Caddy remains the only ACME client.
[Unit]
Description={description}
After=network-online.target {CADDY_UNIT}
Wants=network-online.target

[Service]
Type=oneshot
User=root
ExecStart={exec_start}
TimeoutStartSec=15min
Environment=PYTHONDONTWRITEBYTECODE=1
{_CERT_HARDENING}ReadWritePaths={CERT_STATE_DIR} /var/lib/local-ai /var/log/local-ai{extra_rw}
"""


def cert_check_unit(*, python: str = "/opt/local-ai/venv/bin/python") -> str:
    """Periodic check: status file for the console and the metrics agent, and a Caddy
    restart when renewal is overdue (``web.cert_auto_renew``)."""
    return _cert_unit(
        "local-ai TLS certificate check",
        f"{python} -m local_ai_infra.cli.main --json web cert check --auto-renew",
        # -/etc/local-ai/public: re-export of the internal CA after a rotation (services.localca).
        f" {CADDY_STATE_DIR} /var/backups/local-ai -/etc/local-ai/public",
    )


def cert_renew_unit(*, python: str = "/opt/local-ai/venv/bin/python") -> str:
    """Runs the pending console request (renew / upload), started by the console."""
    return _cert_unit(
        "local-ai TLS certificate renewal (console request)",
        f"{python} -m local_ai_infra.cli.main --json web cert apply-request",
        f" {CADDY_STATE_DIR} /var/backups/local-ai /etc/local-ai/caddy/tls",
    )


def cert_check_timer() -> str:
    return f"""\
# Managed by local-ai-infra ("local-ai web setup"). Do not edit.
[Unit]
Description=local-ai TLS certificate check (twice a day)

[Timer]
OnCalendar=*-*-* 00,12:00:00
RandomizedDelaySec=1h
Persistent=true
Unit={CERT_CHECK_UNIT}

[Install]
WantedBy=timers.target
"""


def polkit_rule(user: str = "local-ai") -> str:
    """Allow the console user to start/stop/restart runtime units, nothing else."""
    return f"""\
// Managed by local-ai-infra ("local-ai web setup").
// Lets the web console (user "{user}") start, stop and restart the local-ai runtime
// units (and the distribution's ollama.service) only. It cannot touch any other
// unit, nor the console and Caddy units. This includes {CERT_RENEW_UNIT}: the
// root oneshot that runs a validated certificate request written by the console.
polkit.addRule(function(action, subject) {{
    if (action.id !== "org.freedesktop.systemd1.manage-units" || subject.user !== "{user}") {{
        return polkit.Result.NOT_HANDLED;
    }}
    var unit = action.lookup("unit") || "";
    var verb = action.lookup("verb") || "";
    if ((/^local-ai-[a-z0-9.-]+\\.service$/.test(unit) || unit === "ollama.service") &&
            unit !== "{WEB_UNIT}" && unit !== "{CADDY_UNIT}" &&
            (verb === "start" || verb === "stop" || verb === "restart")) {{
        return polkit.Result.YES;
    }}
    return polkit.Result.NOT_HANDLED;
}});
"""
