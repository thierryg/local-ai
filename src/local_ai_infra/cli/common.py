"""Helpers shared by command modules: context access and error translation."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any, TypeVar

import typer

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import ExitCode, InterruptedOperation, LocalAIError

F = TypeVar("F", bound=Callable[..., Any])


def get_ctx(ctx: typer.Context) -> AppContext:
    """Return the AppContext created by the root callback."""
    obj = ctx.find_root().obj
    if not isinstance(obj, AppContext):  # pragma: no cover - programming error
        raise TypeError("AppContext missing: root callback not executed")
    return obj


@contextmanager
def handle_errors(app_ctx: AppContext) -> Iterator[None]:
    """Translate exceptions into an operator message and a documented exit code."""
    try:
        yield
    except LocalAIError as exc:
        app_ctx.console.fail(exc.message, hint=exc.hint)
        app_ctx.console.result({"ok": False, "error": exc.message, "exit_code": int(exc.exit_code)})
        raise typer.Exit(int(exc.exit_code)) from exc
    except KeyboardInterrupt as exc:
        app_ctx.console.fail("interrupted")
        raise typer.Exit(int(InterruptedOperation.exit_code)) from exc


def exit_with(code: ExitCode) -> None:
    if code is not ExitCode.OK:
        raise typer.Exit(int(code))
