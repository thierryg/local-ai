"""Clients section: matrix, detail pages, downloads, token flow, backend check (fakes)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest
from fastapi.testclient import TestClient

from local_ai_infra.core.errors import UsageError
from local_ai_infra.webadmin.app import WebState, embed_token
from local_ai_infra.webadmin.clients_view import safe_markdown
from local_ai_infra.webadmin.jobs import JobHandle

from .conftest import audit_lines, csrf_of

SUPPORT_NATIVE = {
    "openai-chat": "native",
    "openai-responses": "not-supported",
    "anthropic-messages": "not-supported",
}
NOT_SUPPORTED = {k: "not-supported" for k in SUPPORT_NATIVE}


@dataclass
class FakeClients:
    """ClientsPort fake: one CLI agent with a settings file, one hosted assistant."""

    checks: list[tuple[str, str, str, str]] = field(default_factory=list)

    def list(self) -> list[dict[str, Any]]:
        return [
            {
                "name": "fake-cli",
                "display_name": "Fake CLI",
                "category": "cli",
                "support": SUPPORT_NATIVE,
                "supported": True,
                "required_api": "openai-chat",
                "support_level": "native",
                "version_checked": "1.0",
                "explain": "",
            },
            {
                "name": "chatgpt",
                "display_name": "ChatGPT",
                "category": "hosted",
                "support": NOT_SUPPORTED,
                "supported": False,
                "required_api": None,
                "support_level": "not-supported",
                "version_checked": None,
                "explain": "ChatGPT runs in OpenAI's cloud and cannot call a private server.",
            },
        ]

    def detail(self, name: str, base_url: str, model: str) -> dict[str, Any]:
        row = next((r for r in self.list() if r["name"] == name), None)
        if row is None:
            raise UsageError(f"unknown client {name}")
        files = (
            []
            if not row["supported"]
            else [
                {k: v for k, v in f.items() if k != "content"}
                for f in self.files(name, base_url, model, "/home/u/.config/local-ai/token")
            ]
        )
        row.update(
            steps=["Install: `pip install fake` <script>alert(1)</script>"],
            env={"OPENAI_BASE_URL": base_url + "/v1"} if row["supported"] else {},
            token_env=["OPENAI_API_KEY"],
            limitations=["**no** vision"],
            unverified=[],
            sources=["https://example.org/docs"],
            install=[],
            files=files,
            files_reason=None if files else row["explain"],
            wrapper=None,
            license="MIT",
        )
        return row

    def files(self, name: str, base_url: str, model: str, token_path: str) -> list[dict]:
        if name != "fake-cli":
            return []
        content = (
            f'base_url = "{base_url}/v1"\nmodel = "{model}"\napi_key_cmd = "$(cat {token_path})"\n'
        )
        return [
            {
                "index": 0,
                "name": "config.toml",
                "relpath": ".config/fake/config.toml",
                "target": "~/.config/fake/config.toml",
                "mode": "600",
                "description": "client settings",
                "format": "toml",
                "content": content,
            }
        ]

    def check_backend(
        self, name: str, base_url: str, token: str, model: str, job: JobHandle, *, verify: bool
    ) -> dict[str, Any]:
        self.checks.append((name, base_url, token, model))
        outcome = {
            "client": name,
            "compatibility": "compatible",
            "notes": [],
            "disclaimer": "API conformance only - not a client validation",
            "checks": [{"name": "chat", "status": "pass", "detail": "ok"}],
        }
        job.set_result(**outcome)
        return outcome


@pytest.fixture
def fake_clients(web_state: WebState) -> FakeClients:
    fake = FakeClients()
    web_state.services.clients = fake  # type: ignore[assignment]
    return fake


def create_token(client: TestClient, name: str = "fake-cli") -> tuple[str, str]:
    page = client.get(f"/admin/clients/{name}")
    response = client.post(
        f"/admin/clients/{name}/token", data={"csrf_token": csrf_of(page.text), "label": "laptop"}
    )
    assert response.status_code == 200, response.text
    secret = response.text.split('id="secret">', 1)[1].split("<", 1)[0]
    return secret, csrf_of(response.text)


def test_matrix_groups_and_levels(admin_client: TestClient, fake_clients: FakeClients) -> None:
    html = admin_client.get("/admin/clients").text
    assert "CLI agents" in html
    assert "Hosted assistants" in html
    assert "Fake CLI" in html
    assert "ChatGPT" in html
    assert "Native" in html
    assert "Not supported" in html
    assert 'aria-hidden="true"' in html  # icon + text, not color only


def test_hosted_not_supported_renders_no_file(
    admin_client: TestClient, fake_clients: FakeClients
) -> None:
    html = admin_client.get("/admin/clients/chatgpt").text
    assert "No settings file can be generated" in html
    assert "cannot call a private server" in html
    assert "/files/" not in html
    assert "Create a token for this client" not in html
    assert admin_client.get("/admin/clients/chatgpt/files/0").status_code == 404


def test_detail_escapes_markdown_and_shows_endpoints(
    admin_client: TestClient, fake_clients: FakeClients
) -> None:
    html = admin_client.get("/admin/clients/fake-cli").text
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in html
    assert "<code>pip install fake</code>" in html
    assert "OpenAI base URL" in html
    assert "/v1" in html
    assert "Download (token file reference)" in html
    assert admin_client.get("/admin/clients/unknown-client").status_code == 404


def test_safe_markdown_never_emits_raw_html() -> None:
    out = str(safe_markdown("<img src=x onerror=alert(1)> [x](javascript:alert(1)) **b**"))
    assert "<img" not in out
    assert "javascript:" not in out.rsplit("href", maxsplit=1)[-1][:20]
    assert "<strong>b</strong>" in out


def test_token_flow_reference_and_embedded_downloads(
    admin_client: TestClient, web_state: WebState, fake_clients: FakeClients
) -> None:
    secret, csrf = create_token(admin_client)
    record = web_state.tokens.match(secret, "inference")
    assert record is not None
    assert record.client == "fake-cli laptop"
    assert secret not in web_state.tokens.path.read_text()

    reference = admin_client.get("/admin/clients/fake-cli/files/0")
    assert reference.status_code == 200
    assert "attachment" in reference.headers["content-disposition"]
    assert secret not in reference.text
    assert "$(cat " in reference.text

    no_checkbox = admin_client.post(
        "/admin/clients/fake-cli/files/0", data={"csrf_token": csrf, "token": secret}
    )
    assert no_checkbox.status_code == 400
    no_csrf = admin_client.post(
        "/admin/clients/fake-cli/files/0", data={"embed": "1", "token": secret}
    )
    assert no_csrf.status_code == 403

    embedded = admin_client.post(
        "/admin/clients/fake-cli/files/0",
        data={"csrf_token": csrf, "token": secret, "embed": "1"},
    )
    assert embedded.status_code == 200
    assert secret in embedded.text
    assert "$(cat " not in embedded.text
    token_file = admin_client.post(
        "/admin/clients/fake-cli/files/token",
        data={"csrf_token": csrf, "token": secret, "embed": "1"},
    )
    assert token_file.text.strip() == secret

    downloads = [e for e in audit_lines(web_state) if e["action"] == "client.download"]
    assert [e["details"].get("embed") for e in downloads] == [False, True, True]
    assert secret not in web_state.audit.path.read_text()


def test_embedding_a_foreign_token_is_refused(
    admin_client: TestClient, web_state: WebState, fake_clients: FakeClients
) -> None:
    with web_state.ctx.transaction("t") as tx:
        _, other = web_state.tokens.create(tx, "aider", "inference", "test")
    csrf = csrf_of(admin_client.get("/admin/clients/fake-cli").text)
    response = admin_client.post(
        "/admin/clients/fake-cli/files/0", data={"csrf_token": csrf, "token": other, "embed": "1"}
    )
    assert response.status_code == 403
    assert any(
        e["action"] == "client.download" and e["result"] == "denied" for e in audit_lines(web_state)
    )


def test_backend_check_job_uses_temporary_token(
    admin_client: TestClient, web_state: WebState, fake_clients: FakeClients
) -> None:
    csrf = csrf_of(admin_client.get("/admin/clients/fake-cli").text)
    response = admin_client.post(
        "/admin/clients/fake-cli/check",
        data={"csrf_token": csrf, "confirmed": "1"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    job_id = response.headers["location"].rsplit("/", 1)[-1]
    job = web_state.jobs.wait(job_id, 10)
    assert job is not None
    assert job.status == "succeeded"
    ((name, _url, token, model),) = fake_clients.checks
    assert name == "fake-cli"
    assert model
    assert web_state.tokens.match(token, "inference") is None  # revoked afterwards
    page = admin_client.get(f"/admin/jobs/{job_id}").text
    assert "API conformance only — not a client validation" in page
    assert "compatible" in page


def test_embed_token_replaces_references() -> None:
    path = "/home/u/.config/local-ai/token"
    content = f'key = "$(cat {path})"\nother = "{{file:{path}}}"\n'
    out = embed_token(content, path, "lai_secret")
    assert "lai_secret" in out
    assert "$(cat" not in out
    assert "{file:" not in out


def test_real_clients_module_renders(admin_client: TestClient) -> None:
    """The demo services use the real clients module: every client page renders."""
    html = admin_client.get("/admin/clients").text
    names = {part.split('"', 1)[0] for part in html.split('href="/admin/clients/')[1:]}
    assert "claude-code" in names
    assert "chatgpt" in names
    for name in sorted(names):
        response = admin_client.get(f"/admin/clients/{name}")
        assert response.status_code == 200, name
