"""Keep every surface explicit: no star imports, and ``__all__`` as each public module's whole contract."""

from __future__ import annotations

import ast
from typing import TYPE_CHECKING

from .diagnostics import Diagnostic
from .imports import RecordFields, importable_names

if TYPE_CHECKING:
    from collections.abc import Iterator

    from .baseline import Baseline
    from .discovery import SourceModule
    from .imports import Binding, Exposure, ModuleImports
    from .ownership import Ownership
    from .policy import Policy

Exports = dict[str, dict[str, int] | None]
"""Export names and source lines by public module; ``None`` when its ``__all__`` cannot be trusted."""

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


def read_facades(
    modules: dict[str, SourceModule], ownership: Ownership, imports: dict[str, ModuleImports]
) -> tuple[Exports, list[Diagnostic]]:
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
            problems = _unreal_exports(imports[name].bindings, module, names, importable)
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
    consumed: set[str] = set()
    for importer, found in imports.items():
        for use in found.symbol_uses:
            declared = exports.get(use.module)
            if declared is None or ownership.owners[importer] == ownership.owners[use.module]:
                continue
            if use.name in declared:
                consumed.add(f"{use.module}.{use.name}")
                continue
            if use.name in _OPEN_DUNDERS:
                continue
            # Wiring may reach private collaborators, but not widen another domain's contract.
            target = ownership.owners[use.module].assignment
            source = ownership.owners[importer].assignment
            if importer in policy.composition_roots and (
                target is None or (source is not None and source.domain == target.domain)
            ):
                exempt.add(importer)
                continue
            message = (
                f"{importer!r} takes {use.name!r} from {use.module!r}, which does not list it in __all__ "
                "-- use an exported name, or add this one to __all__ if it belongs in the contract"
            )
            diagnostics.append(
                Diagnostic(modules[importer].path.as_posix(), use.line, "architecture-api-contract", message)
            )
    diagnostics.extend(_module_values(modules, ownership, imports, exports))
    if policy.domains:
        diagnostics.extend(_foreign_exports(modules, ownership, imports, exports))
    diagnostics.extend(_unused_exports(policy, modules, exports, consumed))
    return diagnostics, exempt


def _module_values(
    modules: dict[str, SourceModule],
    ownership: Ownership,
    imports: dict[str, ModuleImports],
    exports: Exports,
) -> list[Diagnostic]:
    """A whole module carries every name in it, even those not in the contract."""
    diagnostics = []
    for importer, found in imports.items():
        for line, held in found.module_values:
            target = ownership.owners.get(held)
            if importer not in exports and (
                not target or target.assignment == ownership.owners[importer].assignment
            ):
                continue
            value = f"the namespace {held}" if held.endswith("()") else f"the module {held!r}"
            message = (
                f"{importer!r} uses {value} as a value "
                "-- public modules and imports across layer units must read attributes, never pass, store, or return modules"
            )
            diagnostics.append(
                Diagnostic(modules[importer].path.as_posix(), line, "architecture-api-module", message)
            )
    return diagnostics


def _foreign_exports(
    modules: dict[str, SourceModule],
    ownership: Ownership,
    imports: dict[str, ModuleImports],
    exports: Exports,
) -> list[Diagnostic]:
    diagnostics = []
    for public, names in exports.items():
        for name, line in (names or {}).items():
            if origin := _foreign_origin(public, name, ownership, imports):
                message = (
                    f"{public!r} exposes {origin!r} through {name!r} across layer units "
                    "-- export local operations, not another unit's bindings"
                )
                diagnostics.append(
                    Diagnostic(modules[public].path.as_posix(), line, "architecture-api-origin", message)
                )
    return diagnostics


def _record(symbol: str, imports: dict[str, ModuleImports]) -> bool:
    seen = set()
    while symbol not in seen:
        seen.add(symbol)
        module, _, name = symbol.rpartition(".")
        if module not in imports or not (binding := imports[module].bindings.get(name)):
            return False
        if not binding.alias:
            return binding.record
        symbol = binding.alias
    return False


def _exposures(
    references: tuple[Exposure, ...], imports: dict[str, ModuleImports]
) -> Iterator[tuple[str, str]]:
    for reference in references:
        if isinstance(reference, RecordFields):
            if _record(reference.constructor, imports):
                yield from _exposures(reference.values, imports)
        else:
            yield reference


def _foreign_origin(
    public: str, name: str, ownership: Ownership, imports: dict[str, ModuleImports]
) -> str | None:
    """Direct aliases expose any binding. Embedded references expose known operations."""
    source = ownership.owners[public].assignment
    pending = [(f"{public}.{name}", "alias")]
    seen = set()
    while pending:
        symbol, kind = pending.pop()
        if (symbol, kind) in seen:
            continue
        seen.add((symbol, kind))
        module, _, attribute = symbol.rpartition(".")
        if module not in imports:
            # Class members are not modules. Follow facade aliases back to a
            # declared method, without treating data constants as capabilities.
            parent, _, owner = module.rpartition(".")
            if kind != "call" and parent in imports and (cls := imports[parent].bindings.get(owner)):
                if cls.alias:
                    pending.append((f"{cls.alias}.{attribute}", kind))
                elif attribute in cls.methods:
                    pending.append((module, "reference"))
            continue
        binding = imports[module].bindings.get(attribute)
        target = ownership.owners[module].assignment
        if source != target:
            if kind == "alias" or (kind == "reference" and binding and binding.definition):
                return symbol
            # A known class from a hidden unit is not a result contract.
            # Ordinary operation calls, and public data constructors, remain legal.
            if (
                kind in {"call", "base"}
                and binding
                and binding.definition == "class"
                and source
                and source.contract
                and target
                and not target.contract
            ):
                return symbol
        if binding:
            if binding.alias:
                pending.append((binding.alias, kind))
            if kind != "call":
                pending.extend(_exposures(binding.references, imports))
    return None


def _unused_exports(
    policy: Policy, modules: dict[str, SourceModule], exports: Exports, consumed: set[str]
) -> list[Diagnostic]:
    """Every export needs a cross-package use or a still necessary external consumer grant."""
    diagnostics = []
    for module, names in exports.items():
        if names is None:
            continue
        for name, line in names.items():
            key = f"{module}.{name}"
            if key not in consumed and key not in policy.external_exports:
                message = (
                    f"{key!r} has no consumer in another scanned package; remove it from __all__ "
                    "or document its external consumer in external_exports"
                )
                diagnostics.append(
                    Diagnostic(modules[module].path.as_posix(), line, "architecture-unused-export", message)
                )
    for key in policy.external_exports:
        module, _, name = key.rpartition(".")
        # An unreadable __all__ cannot prove an exception stale.
        names = exports.get(module, {})
        if names is None:
            continue
        if name not in names:
            reason = "is not an export of a public module"
        elif key in consumed:
            reason = "has a consumer in another scanned package"
        else:
            continue
        message = f"external_exports entry {key!r} {reason}; remove it"
        diagnostics.append(Diagnostic(policy.path.as_posix(), 0, "architecture-stale", message))
    return diagnostics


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


def _declared_exports(tree: ast.Module) -> tuple[dict[str, int] | None, list[tuple[int, str]]]:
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
    literals = _string_literals(definition.value)
    if literals is None:
        problems.append((definition.lineno, "__all__ must be a literal list or tuple of string names"))
    elif len(dict(literals)) != len(literals):
        problems.append((definition.lineno, "__all__ lists a name more than once"))
    if literals is None or problems:
        return None, sorted(set(problems))
    return dict(literals), []


def _unreal_exports(
    bound: dict[str, Binding], module: SourceModule, names: dict[str, int], importable: set[str]
) -> list[tuple[int, str]]:
    """Reject exported names that nothing binds, and names that hand callers a whole scanned module."""
    problems = []
    for name, line in names.items():
        submodule = f"{module.name}.{name}"
        # A package's submodule replaces any same-named attribute once it is imported.
        target = bound[name].alias if name in bound else None
        if module.is_package and submodule in importable:
            target = submodule
        if target in importable:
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


def _string_literals(value: ast.expr | None) -> list[tuple[str, int]] | None:
    if not isinstance(value, ast.List | ast.Tuple):
        return None
    names = [
        (element.value, element.lineno)
        for element in value.elts
        if isinstance(element, ast.Constant) and isinstance(element.value, str)
    ]
    return names if len(names) == len(value.elts) else None


def _is_all(node: ast.AST) -> bool:
    return isinstance(node, ast.Name) and node.id == "__all__"
