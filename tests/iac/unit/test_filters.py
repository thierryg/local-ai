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


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ([{"username": "bob"}, {"username": "alice"}], ["alice", "bob"]),
        ({"users": [{"username": "alice", "disabled": True}]}, ["alice"]),
        ({"users": {"carol": {}, "alice": {}}}, ["alice", "carol"]),
        (["dave", "dave"], ["dave"]),
        ({"ok": False, "parse_error": "stdout is not JSON"}, []),
        ({"users": None}, []),
        ([{"display_name": "no username"}, 3], []),
    ],
)
def test_chat_names_users(value: object, expected: list[str]) -> None:
    assert f.chat_names(value) == expected


def test_chat_names_groups() -> None:
    out = {"groups": [{"name": "staff", "mfa_required": True}, {"name": "interns"}]}
    assert f.chat_names(out, "groups", "name") == ["interns", "staff"]
    assert f.chat_names({"users": []}, "groups", "name") == []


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
        "chat_names",
        "secret_values",
        "secret_violations",
        "iac_patterns",
        "sso_assignments",
        "alert_set_args",
        "adapter_plan",
        "adapter_errors",
        "adapter_add_args",
    }


def test_secret_values_flattens_lists() -> None:
    out = f.secret_values(
        {"localai_smtp_password": "a", "localai_hf_token": ""},
        {
            "localai_chat_users": [{"username": "u1", "password": "b"}, {"username": "u2"}],
            "localai_admins": [{"username": "bob", "password": ""}],
        },
    )
    assert out == {"localai_smtp_password": "a", "localai_chat_users[u1].password": "b"}


def test_secret_violations() -> None:
    secrets = {"x": "from-vault", "y": "plain", "z": "inline"}
    assert f.secret_violations(secrets, ["from-vault", "inline", ""]) == ["y"]
    assert f.secret_violations({}, []) == []


def test_iac_patterns() -> None:
    doc = {"runtimes": {"llama_cpp": {"a": 1}, "default": "x"}, "chat": {"enabled": False}}
    assert f.iac_patterns(doc, "config.yaml") == [
        "config.yaml:chat.enabled",
        "config.yaml:runtimes.default",
        "config.yaml:runtimes.llama_cpp",
    ]
    assert f.iac_patterns({"presets": {"qwen2.5-7b": {"t": 1}}}, "ai-policy.yaml") == [
        "ai-policy.yaml:presets.qwen2\\.5-7b"
    ]
    assert f.iac_patterns({}, "api-front.yaml") == []


def test_sso_assignments_only_changed_declared_keys() -> None:
    current = {
        "enabled": False,
        "issuer": "",
        "scopes": ["openid", "email", "profile"],
        "group_mapping": {},
        "sync": {"adapter": "none", "realm": ""},
        "allow_local_login": True,
    }
    desired = {
        "enabled": True,
        "issuer": "https://idp.example/realms/acme",
        "scopes": ["openid", "email", "profile"],
        "group_mapping": {"ai-users": ["chat-users"]},
        "sync": {"adapter": "keycloak", "realm": ""},
    }
    assert f.sso_assignments(desired, current) == [
        "enabled=true",
        'group_mapping={"ai-users": ["chat-users"]}',
        'issuer="https://idp.example/realms/acme"',
        'sync.adapter="keycloak"',
    ]
    assert f.sso_assignments(current, current) == []
    assert f.sso_assignments({}, current) == []
    assert f.sso_assignments({"display_name": "Acme"}, None) == ['display_name="Acme"']


def test_alert_set_args() -> None:
    current = {
        "recipients": ["soc@example.org"],
        "cve": {
            "enabled": None,
            "min_severity": "high",
            "digest": True,
            "max_per_day": 6,
            "include_model_findings": True,
        },
    }
    same = {
        "enabled": None,
        "min_severity": "high",
        "digest": True,
        "max_per_day": 6,
        "include_models": True,
        "recipients": ["SOC@example.org"],
    }
    assert f.alert_set_args(same, current) == []
    assert f.alert_set_args({**same, "recipients": None}, current) == []
    changed = {
        **same,
        "enabled": False,
        "min_severity": "critical",
        "digest": False,
        "max_per_day": 2,
        "include_models": False,
        "recipients": ["a@example.org", "b@example.org"],
    }
    assert f.alert_set_args(changed, current) == [
        "--enabled=off",
        "--min-severity=critical",
        "--per-finding",
        "--max-per-day=2",
        "--no-models",
        "--clear-recipients",
        "--recipient=a@example.org",
        "--recipient=b@example.org",
    ]
    assert f.alert_set_args({"enabled": True}, current) == ["--enabled=on"]


def test_iac_patterns_component_entries() -> None:
    doc = {
        "components": {
            "pins": {"llama_cpp": {"version": "1"}, "caddy": {"version": "2"}},
            "model_revisions": {"qwen3-8b-gguf": "a" * 40},
        }
    }
    assert f.iac_patterns(doc, "config.yaml", 3) == [
        "config.yaml:components.model_revisions.qwen3-8b-gguf",
        "config.yaml:components.pins.caddy",
        "config.yaml:components.pins.llama_cpp",
    ]


# -- LoRA adapters (role models, localai_lora_adapters) --------------------------------------
_SHA = "a" * 40


def _row(**kw: object) -> dict[str, object]:
    row: dict[str, object] = {
        "name": "sql", "base": "qwen3-8b", "format": "gguf", "source": f"hf:org/sql@{_SHA}",
        "scale": 1.0, "expose_as": None, "allowed_users": [], "allowed_groups": [],
        "attached": True,
    }  # fmt: skip
    row.update(kw)
    return row


def _item(**kw: object) -> dict[str, object]:
    item: dict[str, object] = {"name": "sql", "base_model": "qwen3-8b", "format": "gguf",
                               "source": f"hf:org/sql@{_SHA}"}  # fmt: skip
    item.update(kw)
    return item


def test_adapter_plan_add_update_noop_remove() -> None:
    assert f.adapter_plan([_item()], {"adapters": []})["add"] == [_item()]
    same = f.adapter_plan([_item()], {"adapters": [_row()]})
    assert same == {"add": [], "update": [], "remove": [], "conflicts": []}
    scaled = f.adapter_plan([_item(scale=0.5)], {"adapters": [_row()]})
    assert scaled["update"] == [_item(scale=0.5)]
    detached = f.adapter_plan([_item(attached=False)], {"adapters": [_row()]})
    assert len(detached["update"]) == 1
    groups = f.adapter_plan([_item(allowed_groups=["b", "a"])],
                            {"adapters": [_row(allowed_groups=["a", "b"])]})  # fmt: skip
    assert groups["update"] == []
    extra = {"adapters": [_row(), _row(name="old")]}
    assert f.adapter_plan([_item()], extra)["remove"] == []
    assert f.adapter_plan([_item()], extra, True)["remove"] == ["old"]


def test_adapter_plan_conflicts() -> None:
    other = f.adapter_plan([_item(source=f"hf:org/sql@{'b' * 40}")], {"adapters": [_row()]})
    assert other["conflicts"]
    assert not other["update"]
    base = f.adapter_plan([_item(base_model="other")], {"adapters": [_row()]})
    assert "remove it first" in base["conflicts"][0]
    local = f.adapter_plan([_item(source="/var/lib/local-ai/import/sql.gguf")],
                           {"adapters": [_row(source="local")]})  # fmt: skip
    assert local["conflicts"] == []


def test_adapter_add_args() -> None:
    args = f.adapter_add_args(_item(scale=0.5, license="apache-2.0", allowed_groups=["data"],
                                    attached=False))  # fmt: skip
    assert args[:4] == ["models", "adapters", "add", "sql"]
    assert args[args.index("--scale") + 1] == "0.5"
    assert args[args.index("--allow-group") + 1] == "data"
    assert args[-1] == "--no-attach"
    assert "--attach" in f.adapter_add_args(_item())


@pytest.mark.parametrize(
    ("item", "message"),
    [
        (_item(source="hf:org/sql@main"), "40-hex"),
        (_item(source="hf:org/sql@0123abc"), "40-hex"),
        (_item(source="hf:org/sql"), "40-hex"),
        (_item(source="relative/x.gguf", license="mit"), "absolute"),
        (_item(source="/var/lib/local-ai/import/../x.gguf", license="mit"), "absolute"),
        (_item(source="/var/lib/local-ai/import/x.gguf"), "license"),
        (_item(format="lora"), "format"),
        (_item(scale=9), "scale"),
        (_item(name="../x"), "invalid name"),
    ],
)
def test_adapter_errors(item: dict[str, object], message: str) -> None:
    errors = f.adapter_errors([item])
    assert errors
    assert message in errors[0], errors


def test_adapter_errors_valid_and_duplicates() -> None:
    assert f.adapter_errors([_item(), _item(name="b", source="/srv/b.gguf", license="mit")]) == []
    assert "twice" in f.adapter_errors([_item(), _item()])[0]
