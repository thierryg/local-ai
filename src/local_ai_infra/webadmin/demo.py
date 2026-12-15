# ruff: noqa: PLC0415 - cryptography and the certificate modules load only for the demo page
"""In-memory demonstration services (``local-ai web serve --dev`` and unit tests).

They implement the ports of :mod:`local_ai_infra.webadmin.services` with plausible,
clearly fake data, so the console can be developed and reviewed without GPUs, runtimes or
root. Nothing here touches the host.
"""

from __future__ import annotations

import builtins
import hashlib
import json
import math
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from local_ai_infra.core.errors import UsageError
from local_ai_infra.webadmin.clients_view import ClientsAdapter
from local_ai_infra.webadmin.security_view import sbom_row
from local_ai_infra.webadmin.services import RUNTIME_ACTIONS, Services

if TYPE_CHECKING:
    from local_ai_infra.core.transaction import Transaction
    from local_ai_infra.webadmin.jobs import JobHandle

GIB = 1024**3


def demo_inventory(*, gpu_driver: str = "620.10", with_gpu: bool = True) -> dict[str, Any]:
    """Inventory dict shaped like ``hardware.Inventory.to_dict()`` (subset)."""
    accelerators: list[dict[str, Any]] = [
        {
            "kind": "cpu",
            "vendor": "Demo",
            "model": "Demo CPU 32-core",
            "usable_for_inference": True,
        },
    ]
    if with_gpu:
        accelerators.append(
            {
                "kind": "gpu",
                "vendor": "nvidia",
                "model": "Demo GPU 48GB",
                "pci_address": "0000:01:00.0",
                "driver": "nvidia",
                "driver_version": gpu_driver,
                "memory_bytes": 48 * GIB,
                "compute_capability": "8.9",
                "cuda_version": "13.5",
                "usable_for_inference": True,
            }
        )
    return {
        "collected_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "platform": {
            "hostname": "demo-host",
            "vendor": "Demo Systems",
            "product": "DS-1000",
            "bios_version": "1.2.3",
            "uefi": True,
            "secure_boot": "disabled",
        },
        "os": {
            "pretty_name": "Debian GNU/Linux 13 (trixie)",
            "kernel": {"release": "6.12.0"},
            "init": "systemd",
        },
        "cpu": {
            "arch": "x86_64",
            "vendor": "Demo",
            "model": "Demo CPU 32-core",
            "sockets": 1,
            "physical_cores": 32,
            "threads": 64,
            "flags": ["avx2", "avx512f"],
        },
        "memory": {
            "total_bytes": 256 * GIB,
            "available_bytes": 200 * GIB,
            "swap_total_bytes": 8 * GIB,
            "cgroup_version": "2",
        },
        "accelerators": accelerators,
        "storage": {
            "model_store": "/var/lib/local-ai/models",
            "model_store_free_bytes": 820 * GIB,
            "model_store_total_bytes": 2000 * GIB,
            "block_devices": [
                {"name": "nvme0n1", "size_bytes": 2000 * GIB, "nvme": True, "model": "Demo NVMe"}
            ],
        },
        "network": {
            "interfaces": [
                {
                    "name": "eth0",
                    "operstate": "up",
                    "speed_mbps": 10000,
                    "addresses": ["192.0.2.10/24"],
                }
            ]
        },
        "software": {
            "python_version": "3.12.11",
            "kernel": "6.12.0",
            "libc": "glibc",
            "systemd": True,
        },
        "config": {"config_file": "/etc/local-ai/config.yaml", "runtimes": ["llama.cpp"]},
    }


def demo_readiness() -> dict[str, Any]:
    return {
        "ok": True,
        "verdict": "ready_with_warnings",
        "checks": [
            {
                "id": "kernel",
                "title": "Kernel",
                "status": "pass",
                "detail": "6.12.0",
                "remediation": None,
            },
            {
                "id": "gpu.0.driver",
                "title": "GPU driver",
                "status": "pass",
                "detail": "620.10",
                "remediation": None,
            },
            {
                "id": "disk.free",
                "title": "Free disk",
                "status": "warn",
                "detail": "820 GiB free",
                "remediation": "keep 20% free for downloads",
            },
        ],
        "recommendation": {
            "runtime": "llama.cpp",
            "alternatives": ["vllm"],
            "llama_cpp_backend": "cuda",
            "device": "GPU 0",
            "memory_budget_bytes": 42 * GIB,
            "max_params_b": 60.0,
            "model_class": "up to ~60B at Q4_K_M",
            "offload_class": None,
            "context_hint": "32k",
            "concurrency_hint": 4,
            "rationale": "demo",
            "notes": [],
            "disclaimer": "Estimates only, not guarantees (demo).",
        },
    }


@dataclass
class DemoSystem:
    with_gpu: bool = True
    gpu_driver: str = "620.10"
    calls: int = 0

    def collect(self) -> dict[str, Any]:
        self.calls += 1
        inv = demo_inventory(gpu_driver=self.gpu_driver, with_gpu=self.with_gpu)
        return {
            "inventory": inv,
            "readiness": demo_readiness(),
            "collected_at": inv["collected_at"],
        }


class DemoMetrics:
    def __init__(self) -> None:
        self._t0 = time.time()

    def snapshot(self) -> dict[str, Any]:
        t = time.time() - self._t0
        wave = (math.sin(t / 20.0) + 1) / 2
        return {
            "time": time.time(),
            "source": "demo",
            "notes": ["demo data: no real host metrics"],
            "cpu": {"percent": 15 + 30 * wave, "cores": 64, "load": [3.1, 2.8, 2.5]},
            "memory": {"total": 256 * GIB, "used": int((90 + 20 * wave) * GIB), "percent": 39.0},
            "swap": {"total": 8 * GIB, "used": 0, "percent": 0.0},
            "disks": [{"mount": "/", "total": 2000 * GIB, "used": 1180 * GIB, "percent": 59.0}],
            "net": {
                "rx_bytes": 10**10,
                "tx_bytes": 4 * 10**9,
                "rx_rate": 1.2e6 * wave,
                "tx_rate": 3.4e5 * wave,
            },
            "gpus": [
                {
                    "index": 0,
                    "vendor": "nvidia",
                    "name": "Demo GPU 48GB",
                    "uuid": "GPU-demo-0",
                    "util": 70 * wave,
                    "mem_total": 48 * GIB,
                    "mem_used": 41 * GIB,
                    "temp": 55 + 15 * wave,
                    "power": 180 + 100 * wave,
                    "power_limit": 300.0,
                },
            ],
            "probes": [
                {
                    "model": "qwen3-8b-q4",
                    "runtime": "llama.cpp",
                    "ttft_ms": 182.0,
                    "tokens_per_s": 96.5,
                    "ok": True,
                    "time": time.time() - 120,
                },
            ],
            "alerts": [{"severity": "warning", "summary": "Disk / above 55% (demo alert)"}],
        }

    def gpu_processes(self) -> list[dict[str, Any]]:
        return [
            {
                "gpu": 0,
                "pid": 4242,
                "name": "llama-server",
                "cmdline": "llama-server --port 9931",
                "vram_used": 41 * GIB,
                "runtime": "llama.cpp",
                "model": "qwen3-8b-q4",
            },
        ]


@dataclass
class DemoModels:
    models: list[dict[str, Any]] = field(
        default_factory=lambda: [
            {
                "id": "qwen3-8b-q4",
                "repo": "Qwen/Qwen3-8B-GGUF",
                "revision": "a" * 40,
                "size_bytes": 5 * GIB,
                "license": "apache-2.0",
                "runtime": "llama.cpp",
                "alias": "qwen3-8b",
                "format": "gguf Q4_K_M",
                "files": [],
            },
            {
                "id": "mistral-small-q4",
                "repo": "mistralai/Mistral-Small-GGUF",
                "revision": "b" * 40,
                "size_bytes": 14 * GIB,
                "license": "apache-2.0",
                "runtime": "llama.cpp",
                "alias": "mistral-small",
                "format": "gguf Q4_K_M",
                "files": [],
            },
        ]
    )
    catalog_rows: list[dict[str, Any]] = field(
        default_factory=lambda: [
            {
                "id": "qwen3-32b-q4",
                "name": "Qwen3 32B",
                "category": "llm",
                "parameters": 32.8e9,
                "context_length": 131072,
                "license": "apache-2.0",
                "size_bytes": 20 * GIB,
                "fit": {"verdict": "fits", "detail": "~22 GiB VRAM at 32k context"},
            },
            {
                "id": "llama-4-scout",
                "name": "Llama 4 Scout",
                "category": "llm",
                "parameters": 109e9,
                "context_length": 1048576,
                "license": "llama4",
                "size_bytes": 60 * GIB,
                "fit": {"verdict": "partial", "detail": "needs CPU offload"},
            },
        ]
    )
    step_delay: float = 0.2

    def installed(self) -> list[dict[str, Any]]:
        return [dict(m) for m in self.models]

    def catalog(self, query: str = "") -> list[dict[str, Any]]:
        q = query.lower().strip()
        return [r for r in self.catalog_rows if not q or q in f"{r['id']} {r['name']}".lower()]

    def install(self, model_id: str, job: JobHandle) -> None:
        row = next((r for r in self.catalog_rows if r["id"] == model_id), None)
        if row is None:
            raise UsageError(f"unknown catalog id: {model_id}")
        for step in range(1, 6):
            job.check()
            time.sleep(self.step_delay)
            job.progress(step * 20, f"downloading shard {step}/5")
        self.models.append(
            {
                "id": model_id,
                "repo": row["name"],
                "revision": "c" * 40,
                "size_bytes": row["size_bytes"],
                "license": row["license"],
                "runtime": "llama.cpp",
                "alias": model_id,
                "format": "gguf",
                "files": [],
            }
        )

    def remove(self, model_id: str, job: JobHandle) -> None:
        before = len(self.models)
        self.models = [m for m in self.models if m["id"] != model_id]
        if len(self.models) == before:
            raise UsageError(f"model not installed: {model_id}")
        job.log(f"removed {model_id}")

    def verify(self, model_id: str, job: JobHandle) -> None:
        job.progress(100, f"{model_id}: 3 file(s) verified (demo)")

    def refresh_catalog(self, job: JobHandle) -> None:
        job.log("catalog refreshed (demo)")


@dataclass
class DemoRuntimes:
    served: dict[str, str | None] = field(
        default_factory=lambda: {"llama.cpp": "qwen3-8b-q4", "vllm": None, "ollama": None}
    )
    state: dict[str, str] = field(
        default_factory=lambda: {"llama.cpp": "active", "vllm": "inactive", "ollama": "inactive"}
    )
    unhealthy_models: set[str] = field(default_factory=set)
    actions: list[tuple[str, str]] = field(default_factory=list)

    def list(self) -> list[dict[str, Any]]:
        ports = {"llama.cpp": 9931, "vllm": 8000, "ollama": 11434}
        return [
            {
                "name": name,
                "enabled": name == "llama.cpp",
                "port": ports[name],
                "unit": f"local-ai-{name.replace('.', '-')}.service",
                "managed_by": "demo",
                "available": True,
                "state": self.state[name],
                "healthy": self.health(name) if self.state[name] == "active" else None,
                "version": "b9999" if name == "llama.cpp" else None,
                "served_model": self.served[name],
                "detail": "",
            }
            for name in self.served
        ]

    def _check(self, name: str) -> None:
        if name not in self.served:
            raise UsageError(f"unknown runtime: {name!r}")

    def action(self, tx: Transaction, name: str, action: str) -> str:
        self._check(name)
        if action not in RUNTIME_ACTIONS:
            raise UsageError(f"unsupported action: {action!r}")
        previous = self.state[name]
        self.state[name] = "inactive" if action == "stop" else "active"
        self.actions.append((name, action))
        tx.on_rollback(f"restore {name} state", lambda: self.state.__setitem__(name, previous))
        return f"demo {action} {name}"

    def health(self, name: str) -> bool:
        return (
            self.state.get(name) == "active" and self.served.get(name) not in self.unhealthy_models
        )

    def logs(self, name: str, lines: int = 200) -> builtins.list[str]:
        self._check(name)
        return [f"2026-12-15T10:00:{i:02d}+00:00 demo {name}[4242]: line {i}" for i in range(20)]

    def served_model(self, name: str) -> str | None:
        return self.served.get(name)

    def set_served_model(self, tx: Transaction, name: str, model_id: str) -> None:
        self._check(name)
        previous = self.served[name]
        self.served[name] = model_id
        tx.on_rollback(
            f"restore served model of {name}", lambda: self.served.__setitem__(name, previous)
        )


class DemoUsage:
    def usage(self) -> dict[str, Any]:
        return {
            "rows": [
                {
                    "runtime": "llama.cpp",
                    "model": "qwen3-8b-q4",
                    "prompt_tokens": 1.2e6,
                    "generated_tokens": 3.4e5,
                    "requests": 1520.0,
                    "running": 1.0,
                },
            ],
            "notes": ["demo data"],
            "source": "demo",
        }


class DemoLogs:
    def list_logs(self) -> list[dict[str, Any]]:
        return [{"name": "install-20261215T090000Z.log", "size": 2048, "mtime": time.time()}]

    def read_log(self, name: str, lines: int = 400) -> list[str]:
        if name != "install-20261215T090000Z.log":
            raise UsageError(f"no such log: {name}")
        return ["2026-12-15T09:00:00Z [ OK ] demo line", "token=***REDACTED***"]

    def journal(self, limit: int = 50) -> list[dict[str, Any]]:
        return [
            {
                "op_id": "20261215T090000Z-abc123",
                "name": "install",
                "status": "committed",
                "time": "2026-12-15T09:00:00Z",
                "steps": 12,
            }
        ]


def demo_services() -> Services:
    return Services(
        system=DemoSystem(),
        metrics=DemoMetrics(),
        models=DemoModels(),
        runtimes=DemoRuntimes(),
        usage=DemoUsage(),
        logs=DemoLogs(),
        clients=ClientsAdapter(None),
        security=DemoSecurity(),
    )


def demo_scan_report(created_at: str | None = None) -> dict[str, Any]:
    """Shape of ``security.ScanReport.to_dict()`` (subset) with official sources."""
    created = created_at or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    return {
        "status": "warn",
        "created_at": created,
        "totals": {"critical": 0, "high": 1, "medium": 1, "low": 0, "unknown": 0},
        "sources_age": 3600,
        "sources": {
            "cve.org": {
                "name": "CVE.org (CVE List V5)",
                "url": "https://www.cve.org/",
                "fetched_at": created,
            },
            "nvd": {"name": "NVD", "url": "https://nvd.nist.gov/", "fetched_at": created},
            "cisa-kev": {
                "name": "CISA KEV",
                "url": "https://www.cisa.gov/known-exploited-vulnerabilities-catalog",
                "fetched_at": created,
            },
            "osv": {
                "name": "OSV.dev (aggregator)",
                "url": "https://osv.dev/",
                "fetched_at": created,
                "official": False,
            },
        },
        "findings": [
            {
                "component": "demo-lib",
                "version": "1.2.0",
                "id": "CVE-2026-0001",
                "aliases": ["GHSA-demo-demo-demo"],
                "severity": "high",
                "score": 8.1,
                "fixed_version": "1.2.1",
                "advice": "upgrade demo-lib",
                "kev": True,
                "cna": "GitHub_M",
                "last_modified": "2026-12-01T00:00:00Z",
                "fetched_at": created,
                "sources": [
                    {"name": "CVE.org", "url": "https://www.cve.org/CVERecord?id=CVE-2026-0001"},
                    {"name": "NVD", "url": "https://nvd.nist.gov/vuln/detail/CVE-2026-0001"},
                ],
            },
            {
                "component": "demo-tool",
                "version": "0.9",
                "id": "GHSA-abcd-efgh-ijkl",
                "severity": "medium",
                "fixed_version": "1.0",
                "advice": "upgrade",
                "sources": [
                    {
                        "name": "GitHub advisory",
                        "url": "https://github.com/advisories/GHSA-abcd-efgh-ijkl",
                    }
                ],
            },
            {
                "component": "demo-other",
                "version": "2.0",
                "id": "PYSEC-2026-9",
                "severity": "low",
                "confirmed": False,
                "source_kind": "third-party",
            },
        ],
    }


@dataclass
class DemoSecurity:
    """Fake ``local_ai_infra.security`` adapter (demo mode and tests)."""

    directory: Path | None = None
    report: dict[str, Any] | None = None
    sboms: list[dict[str, Any]] = field(default_factory=list)
    suppressed: list[dict[str, Any]] = field(default_factory=list)

    def _dir(self) -> Path:
        if self.directory is None:
            self.directory = Path(tempfile.mkdtemp(prefix="lai-demo-sbom-"))
        return self.directory

    def latest(self) -> dict[str, Any]:
        if self.report is None:
            return {}
        return {
            "report": self.report,
            "models": demo_model_reports(),
            "suppressions": self.suppressed,
        }

    def scan(self, job: JobHandle, *, offline: bool) -> dict[str, Any]:
        job.progress(50, "demo scan")
        self.report = demo_scan_report()
        job.set_result(status=self.report["status"], totals=self.report["totals"])
        return {"report": self.report}

    def generate_sbom(self, job: JobHandle, *, fmt: str, include_os: bool) -> dict[str, Any]:
        if fmt not in ("cyclonedx", "spdx"):
            raise UsageError(f"unknown SBOM format: {fmt!r}")
        doc = (
            {"bomFormat": "CycloneDX", "specVersion": "1.6", "components": []}
            if fmt == "cyclonedx"
            else {"spdxVersion": "SPDX-2.3", "packages": []}
        )
        data = json.dumps(doc).encode()
        digest = hashlib.sha256(data).hexdigest()
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        path = self._dir() / f"sbom-{stamp}-{digest[:8]}.{fmt}.json"
        path.write_bytes(data)
        row = sbom_row(
            {
                "path": str(path),
                "format": fmt,
                "component_count": 42 if include_os else 12,
                "created_at": stamp,
                "sha256": digest,
            }
        )
        self.sboms.insert(0, row)
        job.set_result(id=row["id"])
        return row

    def list_sboms(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self.sboms if Path(r["path"]).exists()]

    def find_sbom(self, sbom: str) -> dict[str, Any]:
        row = next((r for r in self.list_sboms() if r["id"] == sbom), None)
        if row is None:
            raise UsageError(f"no such SBOM: {sbom}")
        return row

    def delete_sbom(self, tx: Transaction, sbom: str) -> dict[str, Any]:
        row = self.find_sbom(sbom)
        Path(row["path"]).unlink()
        return row

    def suppressions(self) -> list[dict[str, Any]]:
        return list(self.suppressed)

    def add_suppression(
        self,
        tx: Transaction,
        *,
        vuln_id: str,
        component: str,
        justification: str,
        expires: str,
        actor: str,
    ) -> None:
        self.suppressed.append(
            {
                "vuln_id": vuln_id,
                "component": component,
                "justification": justification,
                "expires": expires,
                "actor": actor,
            }
        )


def demo_model_reports() -> list[dict[str, Any]]:
    return [
        {
            "model": "qwen3-8b-q4",
            "format": "gguf",
            "format_risk": "low (no code execution)",
            "hf_scan": "clean",
            "remote_code": False,
            "runtime_parser_cves": 0,
            "integrity": "sha256 verified",
            "license": "apache-2.0",
        },
    ]


# -- TLS certificates ---------------------------------------------------------------------------
def demo_certificate(
    name: str,
    *,
    issuer_cn: str = "YE1",
    issuer_org: str = "Let's Encrypt",
    lifetime_days: float = 90.0,
    used_days: float = 30.0,
) -> bytes:
    """A clearly fake leaf "issued" by an issuer named like a Let's Encrypt intermediate."""
    import datetime as dt

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    issuer = x509.Name(
        [
            x509.NameAttribute(NameOID.COUNTRY_NAME, "US"),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, issuer_org),
            x509.NameAttribute(NameOID.COMMON_NAME, issuer_cn),
        ]
    )
    start = dt.datetime.now(dt.UTC) - dt.timedelta(days=used_days)
    cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)]))
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(start)
        .not_valid_after(start + dt.timedelta(days=lifetime_days))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), critical=False)
        .sign(key, hashes.SHA256())  # self-signed by a key named like LE: demo only
    )
    return cert.public_bytes(serialization.Encoding.PEM)


class DemoCerts:
    """Certificates page in dev mode: a Let's Encrypt-like certificate, simulated renewal."""

    def __init__(self, settings: Any, *, step_delay: float = 0.3) -> None:
        from local_ai_infra.settings.web import WebSettings

        self.settings = (
            settings
            if settings.tls_mode == "letsencrypt"
            else WebSettings(
                tls_mode="letsencrypt",
                domain="ai.example.org",
                acme_email="ops@example.org",
                internal_port=settings.internal_port,
            )
        )
        self.step_delay = step_delay
        self._pem = {
            "console": demo_certificate("ai.example.org", used_days=30),
            "api": demo_certificate("ai.example.org", issuer_cn="YR1", used_days=45),
        }
        self._report: Any = None

    def report(self, *, force: bool = False) -> Any:
        from local_ai_infra.webadmin import certstatus

        if self._report is not None and not force:
            return self._report
        now = time.time()
        sites = []
        for name, label, port in (
            ("console", "Web console", self.settings.public_port),
            ("api", "API front", 8443),
        ):
            details = certstatus.parse_certificate(self._pem[name])
            served = certstatus.Served(
                details=details,
                chain_length=2,
                chain=[details.subject, details.issuer],
                trusted=True,
            )
            site = certstatus.Site(name, label, port, "ai.example.org")
            sites.append(certstatus.evaluate(site, self.settings, served, None, now=now))
        self._report = certstatus.CertReport(sites, now, "letsencrypt")
        return self._report

    def peek(self) -> Any:
        return self._report

    def renew(self, job: JobHandle, actor: str, site: str, *, force: bool) -> None:
        job.log(f"(demo) {actor} requested {'forced ' if force else ''}renewal of {site}")
        for step in (
            "back up the stored certificate" if force else "certificate is due: restart Caddy",
            "restart local-ai-caddy.service",
            "waiting for Caddy to serve the new certificate",
        ):
            job.check()
            job.log(f"(demo) {step}")
            time.sleep(self.step_delay)
        self._pem[site] = demo_certificate("ai.example.org", used_days=0)
        self.report(force=True)
        job.log("(demo) new certificate served")

    def upload(self, job: JobHandle, actor: str, cert_pem: bytes, key_pem: bytes) -> None:
        raise UsageError("the demo runs in letsencrypt mode: uploads apply to tls_mode=provided")

    def validate_upload(self, cert_pem: bytes, key_pem: bytes) -> dict[str, Any]:
        raise UsageError("the demo runs in letsencrypt mode: uploads apply to tls_mode=provided")

    def preflight(self) -> list[str]:
        return ["(demo) ai.example.org resolves to 203.0.113.10, not to an address of this host"]
