"""Find the Python modules the policy governs, as Git sees them."""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .diagnostics import ConfigError, Diagnostic

if TYPE_CHECKING:
    from pathlib import Path

    from .imports import ModuleImports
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


def check_unchecked_imports(
    policy: Policy, modules: dict[str, SourceModule], imports: dict[str, ModuleImports]
) -> list[Diagnostic]:
    """Reject a scanned module importing code that ``unchecked`` leaves unread.

    Unchecked files are neither parsed nor counted, so an import of one would
    carry anything past every rule. The name is read from the repository top.
    """
    diagnostics: list[Diagnostic] = []
    for name, found in imports.items():
        for statement in found.statements:
            path = statement.target.replace(".", "/")
            if any(_matches(path, pattern) or f"{path}.py" == pattern for pattern in policy.unchecked):
                message = (
                    f"{statement.target!r} is unchecked code -- scanned modules may not import it; "
                    "move it under a source root"
                )
                diagnostics.append(
                    Diagnostic(
                        modules[name].path.as_posix(), statement.line, "architecture-unchecked", message
                    )
                )
    return diagnostics


def check_aliases(policy: Policy, modules: dict[str, SourceModule]) -> list[Diagnostic]:
    """Reject a symlink to scanned code, which would give that code a second import name."""
    scanned = {module.path for module in modules.values()}
    diagnostics: list[Diagnostic] = []
    for path in _listed(policy.root):
        if not path.is_symlink():
            continue
        target = path.resolve()
        if target in scanned or any(module.is_relative_to(target) for module in scanned):
            message = "symlink to scanned code gives it a second import name -- remove it"
            diagnostics.append(Diagnostic(path.as_posix(), 0, "architecture-unchecked", message))
    return diagnostics


def _python_files(root: Path) -> list[Path]:
    return _listed(root, "*.py")


def _listed(root: Path, *pathspec: str) -> list[Path]:
    # A hook's inherited GIT_* variables must not redirect the scan to the invoking repository.
    env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    result = subprocess.run(  # noqa: S603 -- fixed Git read with no shell
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z", "--", *pathspec],  # noqa: S607 -- Git is required on PATH
        cwd=root,
        env=env,
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode:
        raise ConfigError(f"cannot list sources in {root}: {result.stderr.strip()}")
    # A tracked file deleted from the working tree is still listed. A dangling symlink is kept.
    paths = {root / name for name in result.stdout.split("\0") if name}
    return sorted(path for path in paths if path.exists() or path.is_symlink())


def _matches(relative_path: str, pattern: str) -> bool:
    exact = pattern.removesuffix("/**")
    return relative_path == exact or (pattern.endswith("/**") and relative_path.startswith(f"{exact}/"))
