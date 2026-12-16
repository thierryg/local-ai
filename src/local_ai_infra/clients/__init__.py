"""Client integrations: adapters (Strategy + registry), backend probe, configuration service.

Stable API for other front-ends (web console)::

    from local_ai_infra.clients import list_clients, get_client, Endpoint

    endpoint = Endpoint.from_url("https://127.0.0.1:8443", max_context_tokens=32768)
    for client in list_clients():
        client.name, client.display_name, client.category, client.homepage
        client.support            # Mapping[Api, SupportLevel]: level per protocol
        client.support_level      # SupportLevel for client.required_api
        client.required_api       # Api
        client.mcp_support        # SupportLevel | None: tools via MCP (not the model)
        client.setup_steps(endpoint, model)           # list[str], Markdown, pure
        client.render(endpoint, model, token_ref)     # list[GeneratedFile], pure, may be []
        client.no_settings_reason()                   # why render() is empty
        client.env(endpoint, model)                   # dict[str, str], no secret
        client.limitations, client.unverified, client.sources   # Sequence[str]
        client.smoke_argv(prompt, model=None)         # list[str] | None
        client.terminal_cli, client.install_methods   # what `clients install` can do
        client.trust_env(TrustRef(ca_file, bundle))   # CA variables for its TLS runtime

``render`` and ``setup_steps`` perform no I/O; ``GeneratedFile.content`` never contains a
token value (only the token file path or an environment variable name), so each file can be
offered as a download. See docs/clients/README.md for the procedure and honesty rules, and
docs/users/cli-quickstart.md for the end-user workflow (login, install, setup).
"""

from __future__ import annotations

from local_ai_infra.clients.base import (
    CATEGORIES,
    Api,
    ClientAdapter,
    Endpoint,
    GeneratedFile,
    Scope,
    SupportLevel,
    TokenRef,
    TrustRef,
)
from local_ai_infra.clients.probe import BackendCapabilities, BackendProbe, Compatibility
from local_ai_infra.clients.registry import all_adapters, get_adapter

list_clients = all_adapters
get_client = get_adapter

__all__ = [
    "CATEGORIES",
    "Api",
    "BackendCapabilities",
    "BackendProbe",
    "ClientAdapter",
    "Compatibility",
    "Endpoint",
    "GeneratedFile",
    "Scope",
    "SupportLevel",
    "TokenRef",
    "TrustRef",
    "all_adapters",
    "get_adapter",
    "get_client",
    "list_clients",
]
