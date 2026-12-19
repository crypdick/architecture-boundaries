"""Keep every surface explicit: no star imports, one literal ``__all__`` per facade, bounded width."""

from __future__ import annotations

import ast
from typing import TYPE_CHECKING

from .diagnostics import Diagnostic

if TYPE_CHECKING:
    from .baseline import Baseline
    from .discovery import SourceModule
    from .imports import ModuleImports
    from .ownership import Ownership
    from .policy import Policy


def check_star_imports(
    modules: dict[str, SourceModule], imports: dict[str, ModuleImports]
) -> list[Diagnostic]:
    return [
        Diagnostic(
            modules[name].path.as_posix(),
            statement.line,
            "architecture-star-import",
            f"star import from {statement.target!r} hides which names this module depends on "
            "-- import each name explicitly",
        )
        for name, found in imports.items()
        for statement in found.statements
        if statement.star
    ]


def check_facades(
    policy: Policy,
    modules: dict[str, SourceModule],
    ownership: Ownership,
    baseline: Baseline,
) -> list[Diagnostic]:
    """Require a literal ``__all__`` in every ``<package>.api`` and hold its length to the budget."""
    limit = policy.api_export_limit
    baseline_path = baseline.path.as_posix()
    diagnostics: list[Diagnostic] = []
    if limit is None and baseline.api_exports:
        message = "api_exports entries require api_max_exports in the policy"
        diagnostics.append(Diagnostic(baseline_path, 0, "architecture-policy", message))

    over: dict[str, int] = {}
    # A facade whose exports cannot be counted is neither over budget nor proof that its entry is stale.
    uncountable: set[str] = set()
    for package in ownership.packages:
        name = f"{package.root}.api"
        if name not in package.public_modules:
            continue
        path = modules[name].path.as_posix()
        try:
            tree = ast.parse(modules[name].path.read_text(encoding="utf-8"))
        except (SyntaxError, ValueError):
            # The import scan already reported the parse failure.
            uncountable.add(name)
            continue
        count, problems = _declared_exports(tree)
        diagnostics.extend(
            Diagnostic(path, line, "architecture-api-all", message) for line, message in problems
        )
        if count is None:
            uncountable.add(name)
        elif limit is not None and count > limit:
            over[name] = count
            recorded = baseline.api_exports.get(name)
            if recorded is None or count > recorded:
                message = f"api module {name!r} exports {count} names; limit is {limit}"
                diagnostics.append(Diagnostic(path, 0, "architecture-api-width", message))
            elif count < recorded:
                message = (
                    f"api-export entry {name!r} records {recorded} names "
                    f"but source now exports {count}; shrink the entry"
                )
                diagnostics.append(Diagnostic(baseline_path, 0, "architecture-baseline-stale", message))
    if limit is not None:
        for name in baseline.api_exports.keys() - over.keys() - uncountable:
            message = f"api-export entry {name!r} no longer exceeds the {limit}-name limit; remove it"
            diagnostics.append(Diagnostic(baseline_path, 0, "architecture-baseline-stale", message))
    return diagnostics


def _declared_exports(tree: ast.Module) -> tuple[int | None, list[tuple[int, str]]]:
    """Return the facade's export count, or the reasons its ``__all__`` cannot be trusted.

    The one accepted form is a single top-level assignment of a list or tuple of
    distinct string literals. Any other mention of ``__all__`` could change the
    surface without changing that list, so it is rejected.
    """
    definitions = [
        statement
        for statement in tree.body
        if (
            isinstance(statement, ast.Assign)
            and _is_all(statement.targets[0])
            and len(statement.targets) == 1
        )
        or (isinstance(statement, ast.AnnAssign) and _is_all(statement.target))
    ]
    if not definitions:
        return None, [(0, "api module must define __all__ as a literal list of the names it exports")]
    definition = definitions[0]
    problems = [
        (node.lineno, "__all__ must be assigned once and never modified or read")
        for node in ast.walk(tree)
        if isinstance(node, ast.Name) and _is_all(node) and node is not _target(definition)
    ]
    names = _string_literals(definition.value)
    if names is None:
        problems.append((definition.lineno, "__all__ must be a literal list or tuple of string names"))
    elif len(set(names)) != len(names):
        problems.append((definition.lineno, "__all__ lists a name more than once"))
    if names is None or problems:
        return None, sorted(set(problems))
    return len(names), []


def _string_literals(value: ast.expr | None) -> list[str] | None:
    if not isinstance(value, ast.List | ast.Tuple):
        return None
    names = [
        element.value
        for element in value.elts
        if isinstance(element, ast.Constant) and isinstance(element.value, str)
    ]
    return names if len(names) == len(value.elts) else None


def _is_all(node: ast.AST) -> bool:
    return isinstance(node, ast.Name) and node.id == "__all__"


def _target(definition: ast.Assign | ast.AnnAssign) -> ast.expr:
    return definition.targets[0] if isinstance(definition, ast.Assign) else definition.target
