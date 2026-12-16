"""Firewall policy computed from the settings: what is allowed, restricted and blocked.

Every port comes from the configuration (``settings``, ``web.yaml``, ``api-front.yaml``,
``config/monitoring-versions.toml``): nothing is hardcoded twice. Only ports that local-ai
*owns* are blocked: a component that is not installed may leave its default port to another
service of the host (3000, 5000, 8000 are common), so it is not touched.

Rules (docs/administration/firewall.md §2):

* inbound SSH: always allowed (``keep_ssh``), current sessions explicitly kept;
* web console / web chat / API front TLS ports: allowed only from
  ``firewall.allowed_sources`` when the component is exposed; dropped from every other
  non-loopback source;
* ``web.http_port`` (80): open to any source only in ``letsencrypt`` mode (ACME HTTP-01 is
  validated from several undisclosed vantage points, so it cannot be source-restricted);
* every other local-ai port: dropped from non-loopback sources (defense in depth: services
  already bind 127.0.0.1, decision D-02);
* ICMPv6 neighbor discovery, router advertisements, MLD and packet-too-big are never dropped
  (RFC 4890 §4.4.1); ICMP/ICMPv6 echo follows ``allow_ping``.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from ipaddress import ip_network
from typing import Any, Literal

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import ConfigError
from local_ai_infra.firewall.ssh import SshFacts
from local_ai_infra.settings.firewall import FirewallSettings

Action = Literal["allow", "restrict", "block"]
WILDCARDS = ("0.0.0.0/0", "::/0")

# Monitoring catalog keys -> (settings predicate name, label). Ports come from the catalog.
_STACK = (
    ("prometheus", "Prometheus", "full"),
    ("alertmanager", "Alertmanager", "full"),
    ("grafana", "Grafana", "full"),
    ("loki", "Loki", "logs"),
    ("alloy", "Grafana Alloy", "logs"),
)


@dataclass(frozen=True)
class PortRule:
    port: int
    service: str
    """Short id, also used in backend object names (``local-ai-<service>``)."""
    label: str
    action: Action
    sources: tuple[str, ...] = ()
    """``restrict``: the only sources allowed; ``allow``: empty = any source."""
    rate_limit: bool = False
    proto: str = "tcp"
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Policy:
    ssh_ports: tuple[int, ...]
    ssh_sources: tuple[str, ...]
    """Empty = SSH from any source."""
    session_sources: tuple[str, ...]
    keep_ssh: bool
    ssh_rate_limit: bool
    rules: tuple[PortRule, ...]
    allow_ping: bool
    log_drops: bool
    log_rate_per_minute: int
    rate_per_minute: int
    egress: str
    egress_destinations: tuple[str, ...]
    warnings: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()
    current_ssh: str | None = None

    @property
    def blocked(self) -> tuple[PortRule, ...]:
        return tuple(r for r in self.rules if r.action == "block")

    @property
    def exposed(self) -> tuple[PortRule, ...]:
        return tuple(r for r in self.rules if r.action in ("allow", "restrict"))

    def rows(self) -> list[tuple[str, str, str, str, str]]:
        """(Port, Service, Action, Sources, Reason) for the reviewable table."""
        rows: list[tuple[str, str, str, str, str]] = []
        if self.keep_ssh:
            ports = ",".join(str(p) for p in self.ssh_ports)
            sources = ", ".join(self.ssh_sources) or "any"
            limit = " (new connections rate-limited per source)" if self.ssh_rate_limit else ""
            rows.append((f"{ports}/tcp", "SSH", "allow" + limit, sources, "anti-lockout"))
            if self.session_sources:
                rows.append(
                    (
                        f"{ports}/tcp",
                        "SSH (current sessions)",
                        "allow, no limit",
                        ", ".join(self.session_sources),
                        "keeps the sessions in use reachable",
                    )
                )
        for rule in self.rules:
            sources = "non-loopback" if rule.action == "block" else ", ".join(rule.sources) or "any"
            action = {"allow": "allow", "restrict": "allow only", "block": "drop"}[rule.action]
            if rule.rate_limit:
                action += f" (limit {self.rate_per_minute}/min/source)"
            rows.append((f"{rule.port}/{rule.proto}", rule.label, action, sources, rule.reason))
        rows.append(
            (
                "icmp/icmpv6",
                "ICMP",
                "allow" if self.allow_ping else "allow (echo dropped)",
                "any",
                "ICMPv6 ND/RA/MLD/PMTU always allowed (RFC 4890)",
            )
        )
        if self.log_drops:
            rows.append(
                (
                    "-",
                    "drop logging",
                    f"{self.log_rate_per_minute}/min",
                    "-",
                    'prefix "local-ai-drop"',
                )
            )
        if self.egress == "restricted":
            dests = ", ".join(self.egress_destinations) or "any"
            rows.append(("out", "egress", "DNS, NTP, HTTP(S) only", dests, "advanced, risky"))
        return rows

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["rules"] = [r.to_dict() for r in self.rules]
        return data


@dataclass
class _Ports:
    owned: dict[int, tuple[str, str]] = field(default_factory=dict)

    def add(self, port: int, service: str, label: str) -> None:
        self.owned.setdefault(port, (service, label))


def _web(ctx: AppContext) -> Any:
    from local_ai_infra.settings.web import load_web_settings  # noqa: PLC0415

    section: Any = getattr(ctx.settings, "web", None)
    return load_web_settings(ctx.paths.etc, section.model_dump() if section else None)


def _front(ctx: AppContext) -> Any:
    from local_ai_infra.apifront.config import load_api_front_settings  # noqa: PLC0415

    section: Any = getattr(ctx.settings, "api_front", None)
    return load_api_front_settings(ctx.paths.etc, section.model_dump() if section else None)


def web_installed(ctx: AppContext) -> bool:
    """The console is installed when its Caddy unit or ``web.yaml`` exists."""
    return (ctx.paths.systemd_units / "local-ai-caddy.service").exists() or (
        ctx.paths.etc / "web.yaml"
    ).exists()


def _unit(ctx: AppContext, name: str) -> bool:
    return (ctx.paths.systemd_units / name).exists()


def _chat(ctx: AppContext, chat: Any = None) -> Any:
    """The web chat settings when the chat is enabled (``chat:`` of config.yaml), else ``None``.

    ``chat`` (the installer's answers, not written yet) wins over the configuration."""
    section: Any = chat if chat is not None else getattr(ctx.settings, "chat", None)
    return section if section is not None and getattr(section, "enabled", False) else None


def owned_ports(
    ctx: AppContext, *, web_present: bool | None = None, web: Any = None, chat: Any = None
) -> dict[int, tuple[str, str]]:
    """Ports local-ai listens on (or may listen on): ``{port: (service id, label)}``."""
    settings = ctx.settings
    ports = _Ports()
    runtimes = settings.runtimes
    for key, label in (("llama_cpp", "llama.cpp"), ("vllm", "vLLM"), ("ollama", "Ollama")):
        cfg = getattr(runtimes, key)
        if cfg.enabled:
            ports.add(cfg.port, f"runtime-{key.replace('_', '')}", f"{label} runtime")
    front = _front(ctx)
    if front.enabled:
        ports.add(front.internal_port, "api-internal", "API front (internal)")
    present = web_installed(ctx) if web_present is None else web_present
    if present:
        web = web or _web(ctx)
        ports.add(web.internal_port, "web-internal", "web console application")
    chat_cfg = _chat(ctx, chat)
    if chat_cfg is not None:
        # Loopback ports of the chat: never opened, only dropped from the network.
        ports.add(chat_cfg.internal_port, "chat-internal", "web chat service (login, UI)")
        if chat_cfg.frontend != "builtin":
            label = f"chat front end ({chat_cfg.frontend})"
            ports.add(chat_cfg.frontend_port, "chat-frontend", label)
        if chat_cfg.frontend == "librechat":  # MongoDB on frontend_port + 1 (loopback)
            ports.add(chat_cfg.frontend_port + 1, "chat-mongodb", "LibreChat MongoDB")
    mon = settings.monitoring
    if mon.enabled and mon.stack != "none":
        from local_ai_infra.monitoring.stack.catalog import load_catalog  # noqa: PLC0415

        catalog = load_catalog()
        ports.add(mon.agent_port, "agent", "local-ai metrics agent")
        if mon.node_exporter:
            ports.add(catalog["node_exporter"].port, "node-exporter", "node_exporter")
        if mon.smartctl_exporter:
            ports.add(catalog["smartctl_exporter"].port, "smartctl-exporter", "smartctl_exporter")
        full = mon.stack == "prometheus-grafana"
        logs = full and mon.logs == "loki-alloy"
        for key, label, need in _STACK:
            if (need == "full" and full) or (need == "logs" and logs):
                ports.add(catalog[key].port, key, label)
        gpu = mon.gpu_exporter
        if gpu == "dcgm" or (gpu == "auto" and _unit(ctx, "local-ai-dcgm-exporter.service")):
            ports.add(catalog["dcgm_exporter"].port, "dcgm-exporter", "DCGM exporter")
        if gpu == "amd" or (gpu == "auto" and _unit(ctx, "local-ai-amd-metrics-exporter.service")):
            ports.add(
                catalog["amd_device_metrics_exporter"].port, "amd-exporter", "AMD metrics exporter"
            )
    for port in settings_for(ctx).extra_blocked_ports:
        ports.add(port, f"extra-{port}", "llama.cpp rpc-server" if port == 50052 else "extra")
    return ports.owned


def settings_for(ctx: AppContext) -> FirewallSettings:
    """``firewall:`` of config.yaml (once registered) merged with ``firewall.yaml``."""
    import yaml  # noqa: PLC0415
    from pydantic import ValidationError  # noqa: PLC0415

    section: Any = getattr(ctx.settings, "firewall", None)
    data: dict[str, Any] = section.model_dump() if section is not None else {}
    path = ctx.paths.etc / "firewall.yaml"
    if path.exists():
        try:
            loaded = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except (OSError, yaml.YAMLError) as exc:
            raise ConfigError(f"{path}: unreadable: {exc}") from exc
        if not isinstance(loaded, dict):
            raise ConfigError(f"{path}: top level must be a mapping")
        part = loaded.get("firewall", loaded)
        if not isinstance(part, dict):
            raise ConfigError(f"{path}: 'firewall' must be a mapping")
        data.update(part)
    try:
        return FirewallSettings.model_validate(data)
    except ValidationError as exc:
        problems = "; ".join(
            f"firewall.{'.'.join(str(p) for p in err['loc']) or '-'}: {err['msg']}"
            for err in exc.errors()
        )
        raise ConfigError(
            f"invalid firewall configuration: {problems}", hint=f"fix {path}"
        ) from exc


def _wants(mode: str, auto: bool) -> bool:
    return mode == "yes" or (mode == "auto" and auto)


def build_policy(
    ctx: AppContext,
    fw: FirewallSettings,
    ssh: SshFacts,
    *,
    web_present: bool | None = None,
    web_settings: Any = None,
    chat_settings: Any = None,
    sources_override: tuple[str, ...] | None = None,
) -> Policy:
    """Compute the policy.

    ``web_present``/``web_settings`` let the installer plan before the console exists (its
    answers, e.g. ``--web-port``, are not written to ``web.yaml`` yet); ``chat_settings``
    likewise carries the installer's chat answers (``--chat``, ``--chat-port``)."""
    warnings: list[str] = []
    notes: list[str] = list(ssh.notes)
    sources = tuple(sources_override) if sources_override is not None else fw.allowed_sources
    for cidr in sources:
        if cidr in WILDCARDS:
            warnings.append(
                f"firewall.allowed_sources contains {cidr}: the TLS ports are exposed to the "
                "whole Internet (token and login are then the only protection)"
            )
    for cidr in fw.ssh_sources:
        ip_network(cidr)  # validated by the settings; kept for overrides
    if web_settings is not None:
        web_present = True
    owned = owned_ports(ctx, web_present=web_present, web=web_settings, chat=chat_settings)
    present = web_installed(ctx) if web_present is None else web_present
    rules: list[PortRule] = []
    exposed_ports: set[int] = set()

    def expose(port: int, service: str, label: str, wanted: bool, why: str) -> None:
        if port in ssh.ports:
            raise ConfigError(f"{label} port {port} collides with the SSH port")
        if not wanted:
            owned.setdefault(port, (service, label))
            return
        if not sources:
            warnings.append(
                f"{label} ({port}/tcp) not exposed: firewall.allowed_sources is empty "
                "(fail-closed; reach it through an SSH tunnel, or list the client networks)"
            )
            owned.setdefault(port, (service, label))
            return
        exposed_ports.add(port)
        rules.append(
            PortRule(port, service, label, "restrict", sources, fw.rate_limit_exposed, reason=why)
        )

    server = ctx.settings.server
    web = (web_settings or _web(ctx)) if present else None
    if web is not None:
        expose(
            web.public_port,
            "web",
            "web console (TLS)",
            _wants(fw.expose_web, web.enabled),
            "web console exposed",
        )
        if web.tls_mode == "letsencrypt" and fw.acme_http:
            if web.http_port in ssh.ports:
                raise ConfigError(f"web.http_port {web.http_port} collides with the SSH port")
            exposed_ports.add(web.http_port)
            rules.append(
                PortRule(
                    web.http_port,
                    "acme",
                    "ACME HTTP-01 (Caddy)",
                    "allow",
                    (),
                    reason="Let's Encrypt validates from undisclosed addresses; open while "
                    "tls_mode=letsencrypt (renewals are scheduled by Caddy)",
                )
            )
        else:
            # Caddy owns http_port (redirects): not useful from the network.
            owned.setdefault(web.http_port, ("http", "HTTP redirect (Caddy)"))
    if (chat := _chat(ctx, chat_settings)) is not None and web is not None:
        # Published by the console's Caddy (same TLS names); only the public port is exposed.
        expose(
            chat.public_port,
            "chat",
            "web chat (TLS)",
            _wants(fw.expose_chat, True),
            "web chat exposed (firewall.expose_chat)",
        )
    front = _front(ctx)
    if front.enabled and (present or server.allow_lan):
        expose(
            server.api_port,
            "api",
            "API front (TLS)",
            _wants(fw.expose_api, server.allow_lan),
            "server.allow_lan / firewall.expose_api",
        )
    for port in sorted(owned):
        if port in exposed_ports:
            continue
        if port in ssh.ports:
            notes.append(f"port {port} is an SSH port: never blocked")
            continue
        service, label = owned[port]
        rules.append(PortRule(port, service, label, "block", reason="loopback only (D-02)"))
    if not fw.keep_ssh:
        warnings.append("firewall.keep_ssh is false: SSH is left to the existing rules")
    if fw.egress == "restricted":
        warnings.append(
            "egress restriction enabled: model downloads, package updates and CVE feeds need "
            "DNS + HTTPS; anything else outbound is dropped (advanced, risky)"
        )
    return Policy(
        ssh_ports=ssh.ports,
        ssh_sources=fw.ssh_sources,
        session_sources=ssh.sessions,
        keep_ssh=fw.keep_ssh,
        ssh_rate_limit=fw.ssh_rate_limit,
        rules=tuple(rules),
        allow_ping=fw.allow_ping,
        log_drops=fw.log_drops,
        log_rate_per_minute=fw.log_rate_per_minute,
        rate_per_minute=fw.rate_per_minute,
        egress=fw.egress,
        egress_destinations=fw.egress_destinations,
        warnings=tuple(warnings),
        notes=tuple(notes),
        current_ssh=ssh.current,
    )


def split_families(cidrs: tuple[str, ...]) -> tuple[list[str], list[str]]:
    v4 = [c for c in cidrs if ip_network(c).version == 4]
    v6 = [c for c in cidrs if ip_network(c).version == 6]
    return v4, v6


__all__ = [
    "Policy",
    "PortRule",
    "build_policy",
    "owned_ports",
    "settings_for",
    "split_families",
    "web_installed",
]
