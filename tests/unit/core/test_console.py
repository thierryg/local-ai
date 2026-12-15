from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from local_ai_infra.core.console import REDACTED, Console, Verbosity, color_enabled, redact


@pytest.mark.parametrize(
    "secret",
    [
        "Authorization: Bearer abcdefghijklmnop",
        "hf_" + "a" * 30,
        "sk-" + "b" * 24,
        "lai_" + "c" * 30,
        "api_key=supersecretvalue",
        "password: hunter2hunter2",
    ],
)
def test_redact(secret: str) -> None:
    out = redact(f"value {secret} end")
    assert REDACTED in out
    assert "hunter2hunter2" not in out
    assert "supersecretvalue" not in out


def test_no_color_env(monkeypatch: pytest.MonkeyPatch) -> None:
    class Tty(io.StringIO):
        def isatty(self) -> bool:
            return True

    monkeypatch.delenv("FORCE_COLOR", raising=False)
    monkeypatch.delenv("TERM", raising=False)
    monkeypatch.delenv("NO_COLOR", raising=False)
    assert color_enabled(Tty())
    monkeypatch.setenv("NO_COLOR", "1")
    assert not color_enabled(Tty())
    monkeypatch.delenv("NO_COLOR")
    assert not color_enabled(io.StringIO())  # not a TTY
    assert not color_enabled(Tty(), no_color_flag=True)


def test_markers_are_textual(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NO_COLOR", "1")
    stream = io.StringIO()
    console = Console(stream=stream)
    console.ok("done")
    console.warn("careful")
    console.fail("broken", hint="fix it")
    text = stream.getvalue()
    assert "[ OK ] done" in text
    assert "[WARN] careful" in text
    assert "[FAIL] broken" in text
    assert "hint: fix it" in text
    assert "\x1b[" not in text


def test_quiet_keeps_warnings() -> None:
    stream = io.StringIO()
    console = Console(verbosity=Verbosity.QUIET, stream=stream)
    console.ok("hidden")
    console.warn("shown")
    assert "hidden" not in stream.getvalue()
    assert "shown" in stream.getvalue()


def test_json_result_goes_to_stdout_only() -> None:
    err, out = io.StringIO(), io.StringIO()
    console = Console(json_mode=True, stream=err, out=out)
    console.table("t", ["a"], [["x"]])
    console.result({"token": "Bearer abcdefghijkl", "n": 1})
    data = json.loads(out.getvalue())
    assert data["n"] == 1
    assert "abcdefghijkl" not in out.getvalue()
    assert err.getvalue() == ""


def test_markup_in_data_is_escaped() -> None:
    stream = io.StringIO()
    Console(stream=stream).info("model [bold]x[/bold]")
    assert "[bold]x[/bold]" in stream.getvalue()


def test_operation_log(tmp_path: Path) -> None:
    console = Console(verbosity=Verbosity.QUIET, stream=io.StringIO())
    log = tmp_path / "logs" / "install.log"
    console.attach_log(str(log))
    console.ok("step token=abcdefgh123")
    console.debug("details")
    console.detach_log()
    text = log.read_text()
    assert "[ OK ] step token=" + REDACTED in text
    assert "[DBUG] details" in text
    assert (log.stat().st_mode & 0o777) == 0o640
