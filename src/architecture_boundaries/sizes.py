"""Cap each package's code lines, with ceilings that only ever go down."""

from __future__ import annotations

import os
import subprocess
import tomllib
from collections import Counter
from typing import TYPE_CHECKING, Any

from .diagnostics import Diagnostic

if TYPE_CHECKING:
    from pathlib import Path

    from .baseline import Baseline
    from .discovery import SourceModule
    from .ownership import Ownership
    from .policy import Policy

# The commit being amended and the branch it will land on both constrain this checkout.
_RATCHET_REFS = ("HEAD", "main", "origin/main")


def check_package_sizes(
    policy: Policy,
    modules: dict[str, SourceModule],
    ownership: Ownership,
    baseline: Baseline,
) -> list[Diagnostic]:
    limit = policy.package_line_limit
    baseline_path = baseline.path.as_posix()
    if limit is None:
        if not baseline.package_lines:
            return []
        message = "package_lines entries require package_max_lines in the policy"
        return [Diagnostic(baseline_path, 0, "architecture-policy", message)]

    lines: Counter[str] = Counter()
    for name, module in modules.items():
        lines[ownership.owners[name].root] += _code_lines(module.path)
    over = {root: count for root, count in lines.items() if count > limit}

    diagnostics: list[Diagnostic] = []
    for root, count in sorted(over.items()):
        ceiling = baseline.package_lines.get(root)
        if ceiling is not None and count <= ceiling:
            continue
        allowed = f"limit is {limit}" if ceiling is None else f"its recorded ceiling is {ceiling}"
        message = (
            f"package {root!r} has {count} code lines; {allowed} -- move a cohesive part into "
            "its own package behind its own api"
        )
        diagnostics.append(Diagnostic(modules[root].path.as_posix(), 0, "architecture-package-size", message))
    for root in sorted(baseline.package_lines.keys() - over.keys()):
        message = f"package-lines entry {root!r} no longer exceeds the {limit}-line limit; remove it"
        diagnostics.append(Diagnostic(baseline_path, 0, "architecture-baseline-stale", message))
    diagnostics.extend(_ratchet_findings(policy, baseline, limit))
    return diagnostics


def _code_lines(path: Path) -> int:
    """Count lines that are neither blank nor only a comment. Docstrings count."""
    text = path.read_text(encoding="utf-8", errors="replace")
    return sum(1 for line in text.splitlines() if (stripped := line.strip()) and not stripped.startswith("#"))


def _ratchet_findings(policy: Policy, baseline: Baseline, limit: int) -> list[Diagnostic]:
    """Reject a limit or ceiling looser than any committed one.

    Without this, growing past a ceiling is fixed by editing the ceiling.
    """
    diagnostics: list[Diagnostic] = []
    for ref in _RATCHET_REFS:
        committed_policy = _committed_toml(policy.root, policy.path, ref)
        committed_limit = _positive_int(committed_policy.get("package_max_lines"))
        if committed_limit is None:
            # The budget was not in force at this ref, so there is nothing to hold to.
            continue
        if limit > committed_limit:
            message = (
                f"package_max_lines rose from {committed_limit} at {ref} to {limit}; the limit only goes down"
            )
            diagnostics.append(Diagnostic(policy.path.as_posix(), 0, "architecture-ratchet", message))
        committed = {
            entry["package"]: lines
            for entry in _tables(_committed_toml(policy.root, baseline.path, ref).get("package_lines"))
            if isinstance(entry.get("package"), str) and (lines := _positive_int(entry.get("lines")))
        }
        for root, ceiling in sorted(baseline.package_lines.items()):
            was = committed.get(root)
            if was is not None and ceiling > was:
                message = f"ceiling for {root!r} rose from {was} at {ref} to {ceiling}; ceilings only go down"
            elif was is None and limit == committed_limit:
                # A new entry is legitimate only when a lowered limit newly covers the package.
                message = (
                    f"new ceiling for {root!r}, which had none at {ref} under the same limit; "
                    "a package may not grow past the limit"
                )
            else:
                continue
            diagnostics.append(Diagnostic(baseline.path.as_posix(), 0, "architecture-ratchet", message))
    return diagnostics


def _committed_toml(root: Path, path: Path, ref: str) -> dict[str, Any]:
    """Return a file's parsed content at a Git ref, or nothing if it is absent or unreadable there."""
    if not path.is_relative_to(root):
        return {}
    # A hook's inherited GIT_* variables must not redirect the lookup to the invoking repository.
    env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    result = subprocess.run(  # noqa: S603 -- fixed Git read with no shell
        ["git", "show", f"{ref}:{path.relative_to(root).as_posix()}"],  # noqa: S607 -- Git is required on PATH
        cwd=root,
        env=env,
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode:
        return {}
    try:
        return tomllib.loads(result.stdout)
    except tomllib.TOMLDecodeError:
        return {}


def _positive_int(value: object) -> int | None:
    return value if type(value) is int and value > 0 else None


def _tables(value: object) -> list[dict[str, Any]]:
    return [entry for entry in value if isinstance(entry, dict)] if isinstance(value, list) else []
