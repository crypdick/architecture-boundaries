"""Find the Python modules the policy governs, as Git sees them."""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .diagnostics import ConfigError, Diagnostic

if TYPE_CHECKING:
    from pathlib import Path

    from .policy import Policy


@dataclass(frozen=True)
class SourceModule:
    name: str
    path: Path
    is_package: bool


def discover_modules(policy: Policy) -> dict[str, SourceModule]:
    """Map dotted names to the tracked and non-ignored sources under each source root."""
    files = _python_files(policy.root)
    modules: dict[str, SourceModule] = {}
    for source_root in policy.source_roots:
        if not source_root.path.is_dir():
            raise ConfigError(f"source root is not a directory: {source_root.path}")
        found = False
        for path in files:
            if not path.is_relative_to(source_root.path):
                continue
            relative = path.relative_to(source_root.path)
            if any(_matches(relative.as_posix(), pattern) for pattern in source_root.exclude):
                continue
            if path.resolve() != path:
                raise ConfigError(f"symlinked Python source: {path}")
            is_package = path.name == "__init__.py"
            parts = relative.parent.parts if is_package else relative.with_suffix("").parts
            name = ".".join(part for part in (source_root.module, *parts) if part)
            if name in modules:
                raise ConfigError(f"duplicate first-party module {name!r}")
            modules[name] = SourceModule(name, path, is_package)
            found = True
        if not found:
            raise ConfigError(f"source root discovers no Python modules: {source_root.path}")
    return modules


def check_unchecked(policy: Policy, modules: dict[str, SourceModule]) -> list[Diagnostic]:
    """Require every Python file Git lists to be a scanned module or a declared ``unchecked`` path.

    A source root's ``exclude`` only keeps a file out of that root; a file no root
    scans still needs an ``unchecked`` entry, so nothing is left out silently.
    """
    scanned = {module.path for module in modules.values()}
    used: set[str] = set()
    diagnostics: list[Diagnostic] = []
    for path in _python_files(policy.root):
        if path in scanned:
            continue
        relative = path.relative_to(policy.root).as_posix()
        matching = {pattern for pattern in policy.unchecked if _matches(relative, pattern)}
        used |= matching
        if not matching:
            message = (
                "Python file is outside every source root and has no unchecked entry "
                "-- move it under a source root, or list it in unchecked with a reason"
            )
            diagnostics.append(Diagnostic(path.as_posix(), 0, "architecture-unchecked", message))
    diagnostics.extend(
        Diagnostic(
            policy.path.as_posix(),
            0,
            "architecture-policy",
            f"unchecked entry {pattern!r} matches no unscanned Python file; remove it",
        )
        for pattern in policy.unchecked
        if pattern not in used
    )
    return diagnostics


def _python_files(root: Path) -> list[Path]:
    # A hook's inherited GIT_* variables must not redirect the scan to the invoking repository.
    env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    result = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z", "--", "*.py"],  # noqa: S607 -- Git is required on PATH
        cwd=root,
        env=env,
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode:
        raise ConfigError(f"cannot list sources in {root}: {result.stderr.strip()}")
    # A tracked file deleted from the working tree is still listed.
    return sorted({root / name for name in result.stdout.split("\0") if name and (root / name).exists()})


def _matches(relative_path: str, pattern: str) -> bool:
    exact = pattern.removesuffix("/**")
    return relative_path == exact or (pattern.endswith("/**") and relative_path.startswith(f"{exact}/"))
