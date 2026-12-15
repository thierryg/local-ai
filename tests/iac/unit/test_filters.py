"""Unit tests of the localai.infra filter plugin (pure functions, no Ansible run)."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

PLUGIN = (
    Path(__file__).resolve().parents[3]
    / "ansible/collections/ansible_collections/localai/infra/plugins/filter/localai.py"
)
spec = importlib.util.spec_from_file_location("localai_filters", PLUGIN)
assert spec is not None
assert spec.loader is not None
f = importlib.util.module_from_spec(spec)
spec.loader.exec_module(f)


def test_cli_json_plain() -> None:
    assert f.cli_json('{"ok": true, "op_id": "x"}') == {"ok": True, "op_id": "x"}


def test_cli_json_with_noise_before() -> None:
    out = "some warning\n" + json.dumps({"ok": True}, indent=2)
    assert f.cli_json(out) == {"ok": True}


@pytest.mark.parametrize("text", ["", None, "not json", "42"])
def test_cli_json_never_raises(text: str | None) -> None:
    result = f.cli_json(text)
    assert isinstance(result, dict)
    assert result["ok"] is False
    assert "parse_error" in result


def test_install_changes() -> None:
    report = {"plan": [{"action": "unchanged"}, {"action": "write"}, {"action": "write+start"}]}
    assert [p["action"] for p in f.install_changes(report)] == ["write", "write+start"]
    assert f.install_changes(None) == []


SS = """LISTEN 0 4096 127.0.0.1:9931 0.0.0.0:*
LISTEN 0 4096 0.0.0.0:9443 0.0.0.0:*
LISTEN 0 4096 [::1]:3000 [::]:*
LISTEN 0 4096 [::]:8090 [::]:*
LISTEN 0 4096 *:22 *:*
LISTEN 0 4096 127.0.0.53%lo:53 0.0.0.0:*
garbage
"""


def test_ss_listeners() -> None:
    got = {(x["address"], x["port"], x["loopback"]) for x in f.ss_listeners(SS)}
    assert got == {
        ("127.0.0.1", 9931, True),
        ("0.0.0.0", 9443, False),  # noqa: S104 - test data, nothing binds
        ("::1", 3000, True),
        ("::", 8090, False),
        ("*", 22, False),
        ("127.0.0.53", 53, True),
    }


def test_exposure_violations() -> None:
    listeners = f.ss_listeners(SS)
    bad = f.exposure_violations(listeners, [9931, 3000, 8090])
    assert [b["port"] for b in bad] == [8090]


def test_check_summary_verdicts() -> None:
    assert f.check_summary([{"status": "pass"}])["verdict"] == "PASSED"
    assert f.check_summary([{"status": "warn"}])["verdict"] == "PASSED_WITH_WARNINGS"
    assert f.check_summary([{"status": "warn"}], True)["verdict"] == "FAILED"
    assert f.check_summary([{"status": "typo"}])["verdict"] == "FAILED"
    counts = f.check_summary([{"status": "skip"}, {"status": "info"}])["counts"]
    assert counts["skip"] == 1
    assert counts["info"] == 1


def test_mount_for_longest_prefix() -> None:
    mounts = [{"mount": "/"}, {"mount": "/var"}, {"mount": "/var/lib"}, {"mount": "/variable"}]
    assert f.mount_for(mounts, "/var/lib/local-ai")["mount"] == "/var/lib"
    assert f.mount_for(mounts, "/var")["mount"] == "/var"
    assert f.mount_for(mounts, "/opt")["mount"] == "/"
    assert f.mount_for([], "/opt") == {}


def test_runtime_endpoint() -> None:
    ep = f.runtime_endpoint(
        [{"host": "0.0.0.0", "port": 9931}, "llama_cpp"],  # noqa: S104 - test data
        {"llama_cpp": "/health"},
    )
    assert ep == {"name": "llama_cpp", "base": "http://127.0.0.1:9931", "health": "/health"}
    ep6 = f.runtime_endpoint([{"host": "::1", "port": 8000}, "vllm"], {})
    assert ep6["base"] == "http://[::1]:8000"


def test_http_check() -> None:
    ok = {
        "item": {"name": "x"},
        "status": 401,
        "invocation": {"module_args": {"status_code": [401, 403]}},
    }
    assert f.http_check(ok, "api")["status"] == "pass"
    ko = {"item": {"name": "x"}, "status": -1, "msg": "refused"}
    assert f.http_check(ko, "api")["status"] == "fail"
    assert f.http_check({"skipped": True}, "api")["status"] == "skip"


def test_missing_headers() -> None:
    resp = {"strict_transport_security": "max-age=31536000", "x_frame_options": "SAMEORIGIN"}
    expected = {
        "strict_transport_security": "max-age=",
        "x_frame_options": "DENY",
        "referrer_policy": "",
    }
    assert f.missing_headers(resp, expected) == ["x_frame_options", "referrer_policy"]


def test_new_operations() -> None:
    before = [{"op_id": "a", "actions": 3}]
    after = [*before, {"op_id": "b", "actions": 0}, {"op_id": "c", "actions": 2}]
    assert [e["op_id"] for e in f.new_operations(after, before)] == ["c"]


def test_prune() -> None:
    data = {
        "a": None,
        "b": {"c": None},
        "d": {"e": 1, "f": None},
        "g": [{"h": None, "i": 2}],
        "j": False,
    }
    assert f.prune(data) == {"d": {"e": 1}, "g": [{"i": 2}], "j": False}


def test_filter_module_exports_everything() -> None:
    names = set(f.FilterModule().filters())
    assert names == {
        "cli_json",
        "install_changes",
        "ss_listeners",
        "exposure_violations",
        "check_summary",
        "prune",
        "mount_for",
        "runtime_endpoint",
        "http_check",
        "missing_headers",
        "new_operations",
    }
