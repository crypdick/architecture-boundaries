"""Cap each package's code lines, with a recorded ceiling for each oversized package."""

from __future__ import annotations

from collections import Counter
from typing import TYPE_CHECKING

from .diagnostics import Diagnostic

if TYPE_CHECKING:
    from pathlib import Path

    from .baseline import Baseline
    from .discovery import SourceModule
    from .ownership import Ownership
    from .policy import Policy


def check_package_sizes(
    policy: Policy,
    modules: dict[str, SourceModule],
    ownership: Ownership,
    baseline: Baseline,
) -> list[Diagnostic]:
    limit = policy.package_line_limit
    baseline_path = baseline.path.as_posix()
    diagnostics: list[Diagnostic] = []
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
