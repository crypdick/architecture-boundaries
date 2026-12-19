"""Cap each package's code lines, with ceilings that only ever go down."""

from __future__ import annotations

import os
import subprocess
import tomllib
from collections import Counter
from typing import TYPE_CHECKING, Any

from .diagnostics import ConfigError, Diagnostic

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
    # The ratchet runs even with the budget unset, or deleting the field would escape it.
    diagnostics = _ratchet_findings(policy, baseline)
    if limit is None:
        if baseline.package_lines:
            message = "package_lines entries require package_max_lines in the policy"
            diagnostics.append(Diagnostic(baseline_path, 0, "architecture-policy", message))
        return diagnostics

    lines: Counter[str] = Counter()
    for name, module in modules.items():
        lines[ownership.owners[name].root] += _code_lines(module.path)
    over = {root: count for root, count in lines.items() if count > limit}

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
    return diagnostics


def _code_lines(path: Path) -> int:
    """Count lines that are neither blank nor only a comment. Docstrings count."""
    text = path.read_text(encoding="utf-8", errors="replace")
    return sum(1 for line in text.splitlines() if (stripped := line.strip()) and not stripped.startswith("#"))


def _ratchet_findings(policy: Policy, baseline: Baseline) -> list[Diagnostic]:
    """Reject a budget looser than any committed one.

    Without this, growing past a ceiling is fixed by editing the ceiling. The
    total of all ceilings is held, not each one, so renaming or splitting an
    oversized package stays possible: its debt moves with the code.
    """
    limit = policy.package_line_limit
    if limit is not None and not (
        policy.path.is_relative_to(policy.root) and baseline.path.is_relative_to(policy.root)
    ):
        raise ConfigError("package_max_lines needs the policy and baseline inside the repository")
    total = sum(baseline.package_lines.values())
    diagnostics: list[Diagnostic] = []
    for ref in _RATCHET_REFS:
        committed_limit = _positive_int(
            _committed_toml(policy.root, policy.path, ref).get("package_max_lines")
        )
        if committed_limit is None:
            # The budget was not in force at this ref, so there is nothing to hold to.
            continue
        if limit is None or limit > committed_limit:
            now = "is now unset" if limit is None else f"rose to {limit}"
            message = f"package_max_lines was {committed_limit} at {ref} and {now}; the limit only goes down"
            diagnostics.append(Diagnostic(policy.path.as_posix(), 0, "architecture-ratchet", message))
            continue
        committed = {
            entry["package"]: lines
            for entry in _tables(_committed_toml(policy.root, baseline.path, ref).get("package_lines"))
            if isinstance(entry.get("package"), str) and (lines := _positive_int(entry.get("lines")))
        }
        # A lowered limit newly covers packages that were legal before, each no larger than the old limit.
        newly_covered = sum(
            ceiling
            for root, ceiling in baseline.package_lines.items()
            if root not in committed and limit < committed_limit and ceiling <= committed_limit
        )
        allowed = sum(committed.values()) + newly_covered
        if total > allowed:
            message = (
                f"package-line ceilings total {total}, above the {allowed} allowed by {ref}; "
                "ceilings may move between packages but their total only goes down"
            )
            diagnostics.append(Diagnostic(baseline.path.as_posix(), 0, "architecture-ratchet", message))
    return diagnostics


def _committed_toml(root: Path, path: Path, ref: str) -> dict[str, Any]:
    """Return a file's parsed content at a Git ref, or nothing if it is absent or unreadable there."""
    if not path.is_relative_to(root):
        return {}
    # A hook's inherited GIT_* variables must not redirect the lookup to the invoking repository.
    env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    result = subprocess.run(  # noqa: S603 -- fixed Git read with no shell
        # The ./ prefix resolves from the checked root, which may sit below the repository top.
        ["git", "show", f"{ref}:./{path.relative_to(root).as_posix()}"],  # noqa: S607 -- Git is required on PATH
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
