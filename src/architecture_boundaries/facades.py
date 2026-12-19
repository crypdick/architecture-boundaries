"""Keep every surface explicit: no star imports, and ``__all__`` as each facade's whole contract."""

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

Exports = dict[str, frozenset[str] | None]
"""Declared names of each ``<package>.api`` facade; ``None`` when its ``__all__`` cannot be trusted."""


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


def read_facades(modules: dict[str, SourceModule], ownership: Ownership) -> tuple[Exports, list[Diagnostic]]:
    """Read ``__all__`` from every ``<package>.api``, reporting any that is not one literal list."""
    exports: Exports = {}
    diagnostics: list[Diagnostic] = []
    for package in ownership.packages:
        name = f"{package.root}.api"
        if name not in package.public_modules:
            continue
        path = modules[name].path
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (SyntaxError, ValueError):
            # The import scan already reported the parse failure.
            exports[name] = None
            continue
        names, problems = _declared_exports(tree)
        exports[name] = names
        diagnostics.extend(
            Diagnostic(path.as_posix(), line, "architecture-api-all", message) for line, message in problems
        )
    return exports, diagnostics


def check_contracts(
    policy: Policy,
    modules: dict[str, SourceModule],
    ownership: Ownership,
    imports: dict[str, ModuleImports],
    exports: Exports,
) -> list[Diagnostic]:
    """Reject another package taking a name its facade does not list in ``__all__``."""
    diagnostics: list[Diagnostic] = []
    for importer, found in imports.items():
        if importer in policy.composition_roots:
            continue
        for use in found.symbol_uses:
            declared = exports.get(use.module)
            if (
                declared is None
                or use.name in declared
                or (use.name.startswith("__") and use.name.endswith("__"))
                or ownership.owners[importer] == ownership.owners[use.module]
            ):
                continue
            message = (
                f"{importer!r} takes {use.name!r} from {use.module!r}, which does not list it in __all__ "
                "-- use an exported name, or add this one to __all__ if it belongs in the contract"
            )
            diagnostics.append(
                Diagnostic(modules[importer].path.as_posix(), use.line, "architecture-api-contract", message)
            )
    return diagnostics


def check_api_widths(
    policy: Policy, modules: dict[str, SourceModule], exports: Exports, baseline: Baseline
) -> list[Diagnostic]:
    """Hold the length of each facade's ``__all__`` to the budget or its recorded debt."""
    limit = policy.api_export_limit
    baseline_path = baseline.path.as_posix()
    if limit is None:
        if not baseline.api_exports:
            return []
        message = "api_exports entries require api_max_exports in the policy"
        return [Diagnostic(baseline_path, 0, "architecture-policy", message)]

    diagnostics: list[Diagnostic] = []
    counts = {name: len(names) for name, names in exports.items() if names is not None}
    over = {name: count for name, count in counts.items() if count > limit}
    for name, count in over.items():
        recorded = baseline.api_exports.get(name)
        if recorded is None or count > recorded:
            message = f"api module {name!r} exports {count} names; limit is {limit}"
            diagnostics.append(
                Diagnostic(modules[name].path.as_posix(), 0, "architecture-api-width", message)
            )
        elif count < recorded:
            message = (
                f"api-export entry {name!r} records {recorded} names "
                f"but source now exports {count}; shrink the entry"
            )
            diagnostics.append(Diagnostic(baseline_path, 0, "architecture-baseline-stale", message))
    # A facade whose exports cannot be counted is not proof that its entry is stale.
    uncountable = exports.keys() - counts.keys()
    for name in baseline.api_exports.keys() - over.keys() - uncountable:
        message = f"api-export entry {name!r} no longer exceeds the {limit}-name limit; remove it"
        diagnostics.append(Diagnostic(baseline_path, 0, "architecture-baseline-stale", message))
    return diagnostics


def _declared_exports(tree: ast.Module) -> tuple[frozenset[str] | None, list[tuple[int, str]]]:
    """Return the facade's exported names, or the reasons its ``__all__`` cannot be trusted.

    The one accepted form is a single top-level assignment of a list or tuple of
    distinct string literals. Any other mention of ``__all__`` could change the
    surface without changing that list, so it is rejected.
    """
    definitions = [
        statement
        for statement in tree.body
        if (
            isinstance(statement, ast.Assign)
            and len(statement.targets) == 1
            and _is_all(statement.targets[0])
        )
        or (isinstance(statement, ast.AnnAssign) and _is_all(statement.target))
    ]
    if not definitions:
        return None, [(0, "api module must define __all__ as a literal list of the names it exports")]
    definition = definitions[0]
    target = definition.targets[0] if isinstance(definition, ast.Assign) else definition.target
    problems = [
        (node.lineno, "__all__ must be assigned once and never modified or read")
        for node in ast.walk(tree)
        if isinstance(node, ast.Name) and _is_all(node) and node is not target
    ]
    names = _string_literals(definition.value)
    if names is None:
        problems.append((definition.lineno, "__all__ must be a literal list or tuple of string names"))
    elif len(set(names)) != len(names):
        problems.append((definition.lineno, "__all__ lists a name more than once"))
    if names is None or problems:
        return None, sorted(set(problems))
    return frozenset(names), []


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
