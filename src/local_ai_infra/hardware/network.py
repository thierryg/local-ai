"""Network probe: interfaces (``/sys/class/net``), addresses (psutil) and default routes."""

from __future__ import annotations

import ipaddress
import socket

import psutil

from local_ai_infra.hardware.hostfs import ProbeEnv
from local_ai_infra.hardware.model import NetInterface, NetworkInfo

NET = "/sys/class/net"


def _addresses() -> dict[str, list[str]]:
    result: dict[str, list[str]] = {}
    for name, addrs in psutil.net_if_addrs().items():
        for addr in addrs:
            if addr.family in (socket.AF_INET, socket.AF_INET6):
                result.setdefault(name, []).append(addr.address.split("%")[0])
    return result


def _default_v4(env: ProbeEnv) -> str | None:
    text = env.read("/proc/net/route")
    best: tuple[int, str] | None = None
    for line in (text or "").splitlines()[1:]:
        cols = line.split()
        if len(cols) < 8 or cols[1] != "00000000" or cols[7] != "00000000":
            continue
        try:
            gateway = str(ipaddress.IPv4Address(int(cols[2], 16).to_bytes(4, "little")))
            metric = int(cols[6])
        except ValueError:
            continue
        if best is None or metric < best[0]:
            best = (metric, f"{cols[0]} via {gateway}")
    return best[1] if best else None


def _default_v6(env: ProbeEnv) -> str | None:
    text = env.read("/proc/net/ipv6_route")
    for line in (text or "").splitlines():
        cols = line.split()
        if len(cols) == 10 and cols[0] == "0" * 32 and cols[1] == "00" and cols[9] != "lo":
            try:
                gateway = str(ipaddress.IPv6Address(bytes.fromhex(cols[4])))
            except ValueError:
                continue
            return f"{cols[9]} via {gateway}"
    return None


def probe_network(env: ProbeEnv) -> NetworkInfo:
    unknown: dict[str, str] = {}
    addresses: dict[str, list[str]] = {}
    if env.live:
        try:
            addresses = _addresses()
        except OSError as exc:
            unknown["addresses"] = f"psutil.net_if_addrs failed: {exc}"
    else:
        unknown["addresses"] = "not collected for a relocated root (LOCAL_AI_ROOT)"
    interfaces: list[NetInterface] = []
    for name in env.listdir(NET):
        base = f"{NET}/{name}"
        speed = env.read_int(f"{base}/speed")
        interfaces.append(
            NetInterface(
                name=name,
                operstate=env.read_str(f"{base}/operstate"),
                mtu=env.read_int(f"{base}/mtu"),
                speed_mbps=speed if speed is not None and speed > 0 else None,
                driver=env.link_name(f"{base}/device/driver"),
                virtual=not env.exists(f"{base}/device"),
                addresses=tuple(addresses.get(name, ())),
            )
        )
    if not interfaces:
        unknown["interfaces"] = f"{NET} not readable"
    v4 = _default_v4(env)
    if v4 is None:
        unknown["default_route_ipv4"] = "no IPv4 default route in /proc/net/route"
    return NetworkInfo(
        interfaces=tuple(interfaces),
        default_route_ipv4=v4,
        default_route_ipv6=_default_v6(env),
        unknown=unknown,
    )
