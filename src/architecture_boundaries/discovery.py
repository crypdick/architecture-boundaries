"""Find the Python modules the policy governs, as Git sees them."""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .diagnostics import ConfigError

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
            if _excluded(relative.as_posix(), source_root.exclude):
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


def _excluded(relative_path: str, patterns: tuple[str, ...]) -> bool:
    for pattern in patterns:
        exact = pattern.removesuffix("/**")
        if relative_path == exact or (pattern.endswith("/**") and relative_path.startswith(f"{exact}/")):
            return True
    return False
