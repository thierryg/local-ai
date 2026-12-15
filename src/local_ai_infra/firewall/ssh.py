"""Anti-lockout facts: SSH port(s) and the source addresses of the current SSH sessions.

Everything is read-only:

* ports: ``sshd -T`` (effective configuration; needs root to read host keys), else
  ``Port``/``ListenAddress`` of ``/etc/ssh/sshd_config`` and its ``Include`` drop-ins, plus
  ``ListenStream=`` of a socket-activated ``ssh.socket`` (Ubuntu ≥ 22.10), plus the local port
  of the current session; fallback 22;
* sessions: ``SSH_CONNECTION`` of this process or of an ancestor (``sudo`` resets the
  environment, the login shell still has it), and every peer of an established TCP connection
  to an SSH port (``ss -Htn state established``), so other administrators keep access too.
"""

from __future__ import annotations

import glob
import os
import re
from dataclasses import dataclass, field
from ipaddress import ip_address
from pathlib import Path

from local_ai_infra.core.context import AppContext
from local_ai_infra.hardware.hostfs import ProbeEnv

DEFAULT_SSH_PORT = 22
_MAX_ANCESTORS = 32


@dataclass(frozen=True)
class SshFacts:
    ports: tuple[int, ...]
    port_sources: tuple[str, ...]
    """Where the ports come from (``sshd -T``, a file, fallback...)."""
    sessions: tuple[str, ...]
    """Source addresses of current SSH sessions (never loopback)."""
    current: str | None = None
    """``SSH_CONNECTION`` of the operator running this command (``ip port ip port``)."""
    notes: tuple[str, ...] = field(default=())


def _normalize(address: str) -> str | None:
    text = address.strip().strip("[]")
    text = text.split("%", 1)[0]
    try:
        ip = ip_address(text)
    except ValueError:
        return None
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        ip = mapped
    if ip.is_loopback:
        return None
    return str(ip)


def _split_hostport(value: str) -> tuple[str, int | None]:
    value = value.strip()
    if value.startswith("["):
        host, _, rest = value[1:].partition("]")
        port = rest[1:] if rest.startswith(":") else ""
        return host, int(port) if port.isdigit() else None
    if value.count(":") == 1:
        host, _, port = value.partition(":")
        return host, int(port) if port.isdigit() else None
    return value, None


def _config_ports(env: ProbeEnv, path: str, seen: set[str], depth: int = 0) -> list[int]:
    if depth > 8 or path in seen:
        return []
    seen.add(path)
    text = env.read(path)
    if text is None:
        return []
    ports: list[int] = []
    in_match = False
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        key, _, value = line.partition(" ")
        if "=" in key:
            key, _, value = line.partition("=")
        key = key.strip().lower()
        value = value.strip().strip('"')
        if key == "match":
            in_match = True  # Port/ListenAddress are not allowed inside Match blocks
            continue
        if key == "include":
            for pattern in value.split():
                absolute = pattern if pattern.startswith("/") else f"/etc/ssh/{pattern}"
                for match in sorted(glob.glob(str(env.path(absolute)))):
                    ports += _config_ports(env, env.host_absolute(Path(match)), seen, depth + 1)
            continue
        if in_match:
            continue
        if key == "port" and value.isdigit():
            ports.append(int(value))
        elif key == "listenaddress":
            _host, port = _split_hostport(value.split()[0])
            if port is not None:
                ports.append(port)
    return ports


def _socket_ports(env: ProbeEnv) -> list[int]:
    ports: list[int] = []
    files = ["/etc/systemd/system/ssh.socket", "/usr/lib/systemd/system/ssh.socket",
             "/lib/systemd/system/ssh.socket"]  # fmt: skip
    files += [
        env.host_absolute(Path(p))
        for d in ("/etc/systemd/system/ssh.socket.d", "/run/systemd/generator/ssh.socket.d")
        for p in sorted(glob.glob(str(env.path(d) / "*.conf")))
    ]
    for name in files:
        for line in (env.read(name) or "").splitlines():
            match = re.match(r"^\s*ListenStream\s*=\s*(\S+)", line)
            if not match:
                continue
            value = match.group(1)
            port = value if value.isdigit() else _split_hostport(value)[1]
            if port is not None:
                ports.append(int(port))
    return ports


def _sshd_t(env: ProbeEnv) -> list[int]:
    res = env.run(["sshd", "-T"])
    if res is None or not res.ok:
        return []
    ports = [int(m) for m in re.findall(r"^port\s+(\d+)\s*$", res.stdout, re.MULTILINE)]
    for value in re.findall(r"^listenaddress\s+(\S+)\s*$", res.stdout, re.MULTILINE):
        port = _split_hostport(value)[1]
        if port is not None:
            ports.append(port)
    return ports


def current_ssh_connection(ctx: AppContext) -> str | None:
    """``SSH_CONNECTION`` of this process, else of the closest ancestor that has it."""
    env = ctx.cmd.base_env
    value = env.get("SSH_CONNECTION")
    if value:
        return value.strip()
    probe = ProbeEnv.from_context(ctx)
    pid = os.getpid()
    for _ in range(_MAX_ANCESTORS):
        status = probe.read(f"/proc/{pid}/status") or ""
        match = re.search(r"^PPid:\s*(\d+)", status, re.MULTILINE)
        if not match:
            return None
        pid = int(match.group(1))
        if pid <= 1:
            return None
        raw = probe.read_bytes(f"/proc/{pid}/environ")
        if not raw:
            continue
        for item in raw.split(b"\0"):
            if item.startswith(b"SSH_CONNECTION="):
                return item.split(b"=", 1)[1].decode("utf-8", "replace").strip()
    return None


def _established_peers(env: ProbeEnv, ports: set[int]) -> list[str]:
    res = env.run(["ss", "-Htn", "state", "established"])
    if res is None or not res.ok:
        return []
    peers: list[str] = []
    for line in res.stdout.splitlines():
        cols = line.split()
        if len(cols) < 4:
            continue
        local, peer = cols[-2], cols[-1]
        _host, sep, port = local.rpartition(":")
        if not sep or not port.isdigit() or int(port) not in ports:
            continue
        address = _normalize(peer.rpartition(":")[0])
        if address and address not in peers:
            peers.append(address)
    return peers


def detect_ssh(ctx: AppContext, configured_ports: tuple[int, ...] = ()) -> SshFacts:
    env = ProbeEnv.from_context(ctx)
    notes: list[str] = []
    current = current_ssh_connection(ctx)
    current_port: int | None = None
    current_source: str | None = None
    if current:
        parts = current.split()
        if len(parts) == 4 and parts[3].isdigit():
            current_port = int(parts[3])
            current_source = _normalize(parts[0])
    if configured_ports:
        ports = list(configured_ports)
        origin = ["firewall.ssh_ports"]
    else:
        ports = _sshd_t(env)
        origin = ["sshd -T"] if ports else []
        if not ports:
            ports = _config_ports(env, "/etc/ssh/sshd_config", set())
            if ports:
                origin.append("/etc/ssh/sshd_config (+ Include)")
        socket = _socket_ports(env)
        if socket:
            ports += socket
            origin.append("ssh.socket ListenStream")
    if current_port is not None and current_port not in ports:
        ports.append(current_port)
        origin.append("current SSH session")
        if configured_ports:
            notes.append(
                f"current SSH session uses port {current_port}, absent from firewall.ssh_ports: "
                "kept open"
            )
    if not ports:
        ports = [DEFAULT_SSH_PORT]
        origin = ["fallback 22 (sshd configuration not readable)"]
    unique = tuple(dict.fromkeys(ports))
    sessions = _established_peers(env, set(unique))
    if current_source and current_source not in sessions:
        sessions.insert(0, current_source)
    return SshFacts(unique, tuple(origin), tuple(sessions), current, tuple(notes))


__all__ = ["DEFAULT_SSH_PORT", "SshFacts", "current_ssh_connection", "detect_ssh"]
