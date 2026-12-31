"""Parse untrusted TOML values, naming the offending field in every error."""

from __future__ import annotations

import tomllib
from importlib import metadata
from pathlib import Path
from typing import Any

from .diagnostics import ConfigError


def load_toml(path: Path) -> dict[str, Any]:
    try:
        with path.open("rb") as handle:
            return tomllib.load(handle)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{path.name} is not valid TOML: {exc}") from exc


def table(value: object, where: str, allowed: set[str], required: set[str] | None = None) -> dict[str, Any]:
    """Return a table whose keys are all allowed; ``required`` defaults to every allowed key."""
    if not isinstance(value, dict):
        raise ConfigError(f"{where} must be a table")
    unknown = set(value) - allowed
    if unknown:
        raise ConfigError(f"{where} has unknown field(s): {', '.join(sorted(unknown))}")
    missing = (allowed if required is None else required) - set(value)
    if missing:
        raise ConfigError(f"{where} is missing field(s): {', '.join(sorted(missing))}")
    return value


def mapping(value: object, where: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ConfigError(f"{where} must be a table")
    return value


def tables(value: object, where: str) -> list[Any]:
    if not isinstance(value, list):
        raise ConfigError(f"{where} must be an array of tables")
    return value


def version(raw: dict[str, Any], where: str) -> None:
    """Require the file to name the running tool's major version.

    The number marks which release's rules the recorded debt was reviewed under,
    so a new major cannot silently reinterpret an old policy.
    """
    try:
        release = metadata.version("architecture-boundaries")
    except metadata.PackageNotFoundError as exc:
        raise ConfigError("architecture-boundaries must be installed to know its own version") from exc
    major = int(release.split(".")[0])
    if type(raw["version"]) is not int or raw["version"] != major:
        raise ConfigError(
            f"{where} version must be integer {major}, the major version of architecture-boundaries "
            f"{release}; review the release notes, then set it"
        )


def boolean(value: object, where: str) -> bool:
    if type(value) is not bool:
        raise ConfigError(f"{where} must be a boolean")
    return value


def positive_int(value: object, where: str) -> int:
    if type(value) is not int or value < 1:
        raise ConfigError(f"{where} must be a positive integer")
    return value


def text(value: object, where: str) -> str:
    if not isinstance(value, str):
        raise ConfigError(f"{where} must be a string")
    return value.strip()


def reason(value: object, where: str) -> str:
    stripped = text(value, where)
    if not stripped:
        raise ConfigError(f"{where} must be a nonempty string")
    return stripped


def choice(value: object, where: str, options: tuple[str, ...]) -> str:
    if not isinstance(value, str) or value not in options:
        raise ConfigError(f"{where} must be one of: {', '.join(options)}")
    return value


def strings(value: object, where: str) -> list[str]:
    if not isinstance(value, list) or any(not isinstance(item, str) or not item for item in value):
        raise ConfigError(f"{where} must be a list of nonempty strings")
    if len(set(value)) != len(value):
        raise ConfigError(f"{where} has duplicate entries")
    return value


def dependencies(
    item: dict[str, Any], entries: dict[str, Any], where: str, name: str, kind: str
) -> frozenset[str]:
    """Validate directed edges against the declared nodes of one graph."""
    allowed = frozenset(strings(item.get("allowed_dependencies", []), f"{where}.allowed_dependencies"))
    if name in allowed:
        raise ConfigError(f"{where} must not allow itself")
    if unknown := allowed - entries.keys():
        raise ConfigError(f"{where} allows unknown {kind}(s): {', '.join(sorted(unknown))}")
    return allowed


def module_name(value: object, where: str) -> str:
    if not isinstance(value, str) or not all(part.isidentifier() for part in value.split(".")):
        raise ConfigError(f"{where} must be an exact dotted module name, got {value!r}")
    return value


def module_names(value: object, where: str) -> list[str]:
    return [module_name(name, where) for name in strings(value, where)]


def repo_path(value: object, where: str) -> str:
    """Return an exact repository-relative POSIX path: no globs, no escapes."""
    if (
        not isinstance(value, str)
        or not value
        or Path(value).is_absolute()
        or ".." in Path(value).parts
        or Path(value).as_posix() != value
        or any(char in value for char in "*?[]\\")
    ):
        raise ConfigError(f"{where} must be an exact repository-relative path, got {value!r}")
    return value
