"""Findings and configuration errors shared by every check."""

from __future__ import annotations

from dataclasses import dataclass


class ConfigError(ValueError):
    """The policy or baseline file cannot be used as written."""


@dataclass(frozen=True, order=True)
class Diagnostic:
    """One finding. ``line`` is 0 when the finding concerns a whole file."""

    path: str
    line: int
    code: str
    message: str

    def render(self) -> str:
        location = f"{self.path}:{self.line}" if self.line else self.path
        return f"{location}: {self.code}: {self.message}"
