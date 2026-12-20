"""Keep every surface explicit: no star imports, and ``__all__`` as each public module's whole contract."""

from __future__ import annotations

import ast
import sys
from typing import TYPE_CHECKING

from .diagnostics import Diagnostic
from .imports import absolute_base, importable_names

if TYPE_CHECKING:
    from .baseline import Baseline
    from .discovery import SourceModule
    from .imports import ModuleImports
    from .ownership import Ownership
    from .policy import Policy

Exports = dict[str, frozenset[str] | None]
"""Declared names of each public module; ``None`` when its ``__all__`` cannot be trusted."""

# Module metadata any importer may read without it being part of the contract.
_OPEN_DUNDERS = frozenset({"__name__", "__doc__", "__file__", "__all__", "__version__"})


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
    """Read ``__all__`` from every public module, reporting any that is not one literal list of real names."""
    importable = importable_names(modules)
    exports: Exports = {}
    diagnostics: list[Diagnostic] = []
    for name in sorted({package.public_module for package in ownership.packages if package.public_module}):
        module = modules[name]
        try:
            tree = ast.parse(module.path.read_text(encoding="utf-8"))
        except (SyntaxError, ValueError):
            # The import scan already reported the parse failure.
            exports[name] = None
            continue
        names, problems = _declared_exports(tree)
        exports[name] = names
        if names is not None:
            problems = _unreal_exports(tree, module, names, importable)
        diagnostics.extend(
            Diagnostic(module.path.as_posix(), line, "architecture-api-all", message)
            for line, message in problems
        )
    return exports, diagnostics


def check_contracts(
    policy: Policy,
    modules: dict[str, SourceModule],
    ownership: Ownership,
    imports: dict[str, ModuleImports],
    exports: Exports,
) -> tuple[list[Diagnostic], set[str]]:
    """Reject another package taking a name a public module does not list in ``__all__``.

    Also return the composition roots that do so, which is one use of their exemption.
    """
    diagnostics: list[Diagnostic] = []
    exempt: set[str] = set()
    for importer, found in imports.items():
        for use in found.symbol_uses:
            declared = exports.get(use.module)
            if (
                declared is None
                or use.name in declared
                or use.name in _OPEN_DUNDERS
                or ownership.owners[importer] == ownership.owners[use.module]
            ):
                continue
            if importer in policy.composition_roots:
                exempt.add(importer)
                continue
            message = (
                f"{importer!r} takes {use.name!r} from {use.module!r}, which does not list it in __all__ "
                "-- use an exported name, or add this one to __all__ if it belongs in the contract"
            )
            diagnostics.append(
                Diagnostic(modules[importer].path.as_posix(), use.line, "architecture-api-contract", message)
            )
    # One module held by an exported class, container, or function would carry every name in it.
    for public in exports.keys() & imports.keys():
        for line, held in imports[public].module_values:
            message = (
                f"public module {public!r} uses the module {held!r} as a value "
                "-- a public module may only read attributes of a module, never pass, store, or return it"
            )
            diagnostics.append(
                Diagnostic(modules[public].path.as_posix(), line, "architecture-api-module", message)
            )
    return diagnostics, exempt


def check_api_widths(
    policy: Policy, modules: dict[str, SourceModule], exports: Exports, baseline: Baseline
) -> list[Diagnostic]:
    """Hold the length of each public module's ``__all__`` to the budget or its recorded debt."""
    limit = policy.api_export_limit
    baseline_path = baseline.path.as_posix()
    diagnostics: list[Diagnostic] = []
    counts = {name: len(names) for name, names in exports.items() if names is not None}
    over = {name: count for name, count in counts.items() if count > limit}
    for name, count in over.items():
        recorded = baseline.api_exports.get(name)
        if recorded is None or count > recorded:
            message = f"public module {name!r} exports {count} names; limit is {limit}"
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
        return None, [(0, "public module must define __all__ as a literal list of the names it exports")]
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


def _unreal_exports(
    tree: ast.Module, module: SourceModule, names: frozenset[str], importable: set[str]
) -> list[tuple[int, str]]:
    """Reject exported names that nothing binds, and names that hand callers a whole scanned module."""
    line = next(node.lineno for node in ast.walk(tree) if isinstance(node, ast.Name) and _is_all(node))
    bound = _top_level_bindings(tree, module, importable)
    problems = []
    for name in sorted(names):
        submodule = f"{module.name}.{name}"
        # A package's submodule replaces any same-named attribute once it is imported.
        target = submodule if module.is_package and submodule in importable else bound.get(name)
        if target is not None:
            message = (
                f"__all__ lists {name!r}, which is the module {target!r} "
                "-- export the names callers need, not the module that holds them"
            )
        elif name not in bound:
            message = (
                f"__all__ lists {name!r}, which no top-level statement binds "
                "-- export only names this module imports, defines, or assigns at top level"
            )
        else:
            continue
        problems.append((line, message))
    return problems


def _top_level_bindings(
    tree: ast.Module, module: SourceModule, importable: set[str]
) -> dict[str, str | None]:
    """Map each name a top-level statement binds to the scanned module it denotes, if any."""
    bound: dict[str, str | None] = {}

    def scanned(name: str | None) -> str | None:
        return name if name in importable else None

    def denoted(value: ast.expr | None) -> str | None:
        if isinstance(value, ast.Name):
            return bound.get(value.id)
        if isinstance(value, ast.Attribute) and (parent := denoted(value.value)):
            return scanned(f"{parent}.{value.attr}")
        return None

    for statement in tree.body:
        if isinstance(statement, ast.Import):
            for alias in statement.names:
                top = alias.name.partition(".")[0]
                bound[alias.asname or top] = scanned(alias.name if alias.asname else top)
        elif isinstance(statement, ast.ImportFrom):
            base = absolute_base(statement, module)
            for alias in statement.names:
                bound[alias.asname or alias.name] = scanned(base and f"{base}.{alias.name}")
        elif isinstance(statement, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            bound[statement.name] = None
        elif sys.version_info >= (3, 12) and isinstance(statement, ast.TypeAlias):
            bound[statement.name.id] = None
        elif isinstance(statement, ast.Assign | ast.AnnAssign) and statement.value is not None:
            targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target]
            for target in targets:
                # Only a plain alias keeps the module; unpacking binds whatever the value holds.
                target_module = denoted(statement.value) if isinstance(target, ast.Name) else None
                bound.update(
                    {node.id: target_module for node in ast.walk(target) if isinstance(node, ast.Name)}
                )
    return bound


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
