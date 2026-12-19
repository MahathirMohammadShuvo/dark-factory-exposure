"""Types shared by the HTTP shell and the domain."""
from __future__ import annotations

from dataclasses import dataclass


class ApiError(Exception):
    """A refusal: HTTP status, error code and message for the error envelope."""

    def __init__(self, status: int, code: str, message: str = ""):
        super().__init__(message or code)
        self.status = status
        self.code = code
        self.message = message or code


@dataclass(frozen=True)
class Caller:
    """Who is calling: role is "feed", "scanner", "ops" or "team"; team_id only for a team."""

    role: str
    team_id: str | None = None

    @property
    def scope(self) -> str:
        """Idempotency keys are scoped to the caller, not the token (spec §12)."""
        return f"team:{self.team_id}" if self.role == "team" else self.role
