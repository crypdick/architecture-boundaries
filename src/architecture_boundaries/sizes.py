"""Cap each package's code lines, with a recorded ceiling for each oversized package.

The ceiling is not chosen: it is the package's line count rounded up to a multiple
of ``CEILING_STEP``. A hand-picked ceiling ends up at the exact count, which leaves
no room for a bug fix; a fixed step leaves some and still follows the package down.
"""

from __future__ import annotations

import ast
from collections import Counter
from typing import TYPE_CHECKING

from .diagnostics import Diagnostic

if TYPE_CHECKING:
    from pathlib import Path

    from .baseline import Baseline
    from .discovery import SourceModule
    from .ownership import Ownership
    from .policy import Policy

CEILING_STEP = 500


def ceiling_for(count: int) -> int:
    """Return the one ceiling a package of ``count`` code lines may record."""
    return -(-count // CEILING_STEP) * CEILING_STEP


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

    lines = package_lines(modules, ownership)
    over = {root: count for root, count in lines.items() if count > limit}

    for root, count in sorted(over.items()):
        ceiling = baseline.package_lines.get(root)
        if ceiling is None or count > ceiling:
            allowed = f"limit is {limit}" if ceiling is None else f"its recorded ceiling is {ceiling}"
            message = (
                f"package {root!r} has {count} code lines; {allowed} -- move a cohesive part into "
                "its own package behind its own api"
            )
            diagnostics.append(
                Diagnostic(modules[root].path.as_posix(), 0, "architecture-package-size", message)
            )
        elif ceiling != ceiling_for(count):
            message = (
                f"package-lines entry {root!r} is {ceiling} for {count} code lines; set it to "
                f"{ceiling_for(count)}, the count rounded up to a multiple of {CEILING_STEP}"
            )
            diagnostics.append(Diagnostic(baseline_path, 0, "architecture-baseline-stale", message))
    for root in sorted(baseline.package_lines.keys() - over.keys()):
        message = f"package-lines entry {root!r} no longer exceeds the {limit}-line limit; remove it"
        diagnostics.append(Diagnostic(baseline_path, 0, "architecture-baseline-stale", message))
    return diagnostics


def package_lines(modules: dict[str, SourceModule], ownership: Ownership) -> Counter[str]:
    """Count the code lines each package owns, by package root."""
    lines: Counter[str] = Counter()
    for name, module in modules.items():
        lines[ownership.owners[name].root] += _code_lines(module.path)
    return lines


def _code_lines(path: Path) -> int:
    """Count lines that are neither blank nor only a comment, once for each statement on them.

    Docstrings count. Statements joined on one line count separately, or a
    package could shrink by joining them.
    """
    text = path.read_text(encoding="utf-8", errors="replace")
    lines = sum(
        1 for line in text.splitlines() if (stripped := line.strip()) and not stripped.startswith("#")
    )
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        # The import scan reports the file; its size is not the finding.
        return lines
    starts = Counter(node.lineno for node in ast.walk(tree) if isinstance(node, ast.stmt))
    return lines + sum(count - 1 for count in starts.values())
