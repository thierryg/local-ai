"""Exception hierarchy and process exit codes.

Every failure the tool can report maps to one :class:`ExitCode`, so automation (Ansible,
CI, shell scripts) can branch on the return code without parsing text. Exit codes are part
of the public interface: never renumber an existing member.
"""

from __future__ import annotations

from enum import IntEnum


class ExitCode(IntEnum):
    """Process exit codes of the ``local-ai`` command."""

    OK = 0
    """The command succeeded."""
    FAILURE = 1
    """Unclassified failure (a bug or an unexpected environment)."""
    USAGE = 2
    """Invalid arguments or options (also used by Typer/Click)."""
    UNSUPPORTED = 3
    """Distribution, hardware or runtime not supported for the requested action."""
    PRECHECK = 4
    """A pre-flight check failed; nothing was changed."""
    CONFIG = 5
    """Invalid or conflicting configuration; nothing was changed."""
    APPLY = 6
    """A change failed and was rolled back successfully."""
    ROLLBACK = 7
    """A change failed AND its rollback failed: manual intervention required."""
    VERIFY = 8
    """Changes were applied but post-checks failed."""
    NETWORK = 9
    """A network operation (download, API call) failed."""
    INTEGRITY = 10
    """A checksum, digest or signature did not match."""
    RESOURCES = 11
    """Insufficient disk, RAM or VRAM for the requested action."""
    PERMISSION = 12
    """Root privileges or file permissions are missing."""
    CONFLICT = 13
    """An existing installation, configuration or port conflicts with the request."""
    DEGRADED = 14
    """A check completed but reported warnings (doctor, healthcheck)."""
    ABORTED = 15
    """The operator declined a confirmation."""
    INTERRUPTED = 130
    """SIGINT/SIGTERM received; in-flight changes were rolled back."""


class LocalAIError(Exception):
    """Base class of every error raised on purpose by local-ai-infra.

    ``hint`` is an operator-facing remediation, printed after the message.
    """

    exit_code: ExitCode = ExitCode.FAILURE

    def __init__(self, message: str, *, hint: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.hint = hint


class UsageError(LocalAIError):
    exit_code = ExitCode.USAGE


class UnsupportedError(LocalAIError):
    exit_code = ExitCode.UNSUPPORTED


class PrecheckError(LocalAIError):
    exit_code = ExitCode.PRECHECK


class ConfigError(LocalAIError):
    exit_code = ExitCode.CONFIG


class ApplyError(LocalAIError):
    exit_code = ExitCode.APPLY


class RollbackError(LocalAIError):
    exit_code = ExitCode.ROLLBACK


class VerificationError(LocalAIError):
    exit_code = ExitCode.VERIFY


class NetworkError(LocalAIError):
    exit_code = ExitCode.NETWORK


class IntegrityError(LocalAIError):
    exit_code = ExitCode.INTEGRITY


class ResourceError(LocalAIError):
    exit_code = ExitCode.RESOURCES


class PermissionDeniedError(LocalAIError):
    exit_code = ExitCode.PERMISSION


class ConflictError(LocalAIError):
    exit_code = ExitCode.CONFLICT


class AbortedError(LocalAIError):
    exit_code = ExitCode.ABORTED


class CommandError(LocalAIError):
    """An external command exited with a non-zero status."""

    exit_code = ExitCode.APPLY

    def __init__(
        self,
        argv: list[str],
        returncode: int,
        stderr: str = "",
        *,
        hint: str | None = None,
    ) -> None:
        shown = " ".join(argv)
        tail = stderr.strip().splitlines()[-5:]
        detail = ("\n  " + "\n  ".join(tail)) if tail else ""
        super().__init__(f"command failed (exit {returncode}): {shown}{detail}", hint=hint)
        self.argv = argv
        self.returncode = returncode
        self.stderr = stderr


class InterruptedOperation(LocalAIError):
    """Raised when SIGINT or SIGTERM arrives during an operation."""

    exit_code = ExitCode.INTERRUPTED
