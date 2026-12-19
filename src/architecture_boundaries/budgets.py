"""Size budgets: importers of each root-level module, and names each ``api`` facade exports."""

from __future__ import annotations

import ast
from collections import defaultdict
from typing import TYPE_CHECKING

from .diagnostics import Diagnostic

if TYPE_CHECKING:
    from .baseline import Baseline
    from .boundaries import Dependency
    from .discovery import SourceModule
    from .ownership import Ownership
    from .policy import Policy


def check_inbound_budgets(
    policy: Policy,
    modules: dict[str, SourceModule],
    dependencies: list[Dependency],
    baseline: Baseline,
) -> list[Diagnostic]:
    limit = policy.inbound_importer_limit
    baseline_path = baseline.path.as_posix()
    if limit is None:
        if not baseline.inbound_importers:
            return []
        message = (
            "root_module_inbound_imports entries require root_module_max_inbound_importers in the policy"
        )
        return [Diagnostic(baseline_path, 0, "architecture-policy", message)]

    # Root modules are the non-package files directly inside a source root.
    source_root_paths = {source_root.path for source_root in policy.source_roots}
    root_modules = {
        module.name: module.path.relative_to(policy.root).as_posix()
        for module in modules.values()
        if not module.is_package and module.path.parent in source_root_paths
    }
    importers: defaultdict[str, set[str]] = defaultdict(set)
    for dependency in dependencies:
        if dependency.imported in root_modules:
            importers[root_modules[dependency.imported]].add(dependency.importer)
    over = {
        path: len(found)
        for path, found in importers.items()
        if len(found) > limit and path not in policy.unbounded_inbound_paths
    }

    diagnostics = [
        Diagnostic(
            policy.path.as_posix(),
            0,
            "architecture-policy",
            f"file override {path!r} must name an importable root-level module",
        )
        for path in sorted(policy.unbounded_inbound_paths - set(root_modules.values()))
    ]
    for path, count in over.items():
        recorded = baseline.inbound_importers.get(path)
        if recorded is None or count > recorded:
            message = f"root module has {count} direct inbound importers; limit is {limit}"
            diagnostics.append(Diagnostic(path, 0, "architecture-root-module-inbound-importers", message))
        elif count < recorded:
            message = (
                f"root-module inbound-import entry {path!r} records {recorded} importers "
                f"but source now has {count}; shrink the entry"
            )
            diagnostics.append(Diagnostic(baseline_path, 0, "architecture-baseline-stale", message))
    for path in baseline.inbound_importers.keys() - over.keys():
        message = f"root-module inbound-import entry {path!r} no longer exceeds the {limit}-importer limit; remove it"
        diagnostics.append(Diagnostic(baseline_path, 0, "architecture-baseline-stale", message))
    return diagnostics


def check_api_widths(
    policy: Policy,
    modules: dict[str, SourceModule],
    ownership: Ownership,
    baseline: Baseline,
) -> list[Diagnostic]:
    limit = policy.api_export_limit
    baseline_path = baseline.path.as_posix()
    if limit is None:
        if not baseline.api_exports:
            return []
        message = "api_exports entries require api_max_exports in the policy"
        return [Diagnostic(baseline_path, 0, "architecture-policy", message)]

    diagnostics: list[Diagnostic] = []
    over: dict[str, int] = {}
    # A module that cannot be counted is neither over budget nor proof that its entry is stale.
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
        count = _declared_exports(tree.body)
        if count is None:
            names, star_lines = _bound_names(tree.body)
            count = len(names)
            if star_lines:
                uncountable.add(name)
                message = (
                    "star import makes the api export count unknowable; "
                    "import names explicitly or declare a literal __all__"
                )
                diagnostics.extend(
                    Diagnostic(path, line, "architecture-api-width", message) for line in star_lines
                )
                continue
        if count <= limit:
            continue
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
    for name in baseline.api_exports.keys() - over.keys() - uncountable:
        message = f"api-export entry {name!r} no longer exceeds the {limit}-name limit; remove it"
        diagnostics.append(Diagnostic(baseline_path, 0, "architecture-baseline-stale", message))
    return diagnostics


def _declared_exports(body: list[ast.stmt]) -> int | None:
    """Return the length of a literal ``__all__`` that is bound exactly once at top level."""
    lengths: list[int | None] = []
    for statement in body:
        match statement:
            case (
                ast.Assign(targets=[ast.Name(id="__all__")], value=value)
                | ast.AnnAssign(target=ast.Name(id="__all__"), value=value)
            ):
                lengths.append(_string_sequence_length(value))
            case ast.AugAssign(target=ast.Name(id="__all__")):
                lengths.append(None)
            case _:
                pass
    return lengths[0] if len(lengths) == 1 else None


def _string_sequence_length(value: ast.expr | None) -> int | None:
    if isinstance(value, ast.List | ast.Tuple) and all(
        isinstance(element, ast.Constant) and isinstance(element.value, str) for element in value.elts
    ):
        return len(value.elts)
    return None


def _bound_names(body: list[ast.stmt]) -> tuple[set[str], list[int]]:
    """Return the public names top-level statements bind, and the lines of star imports."""
    names: set[str] = set()
    star_lines: list[int] = []
    for statement in body:
        match statement:
            case ast.Import(names=aliases):
                names.update(alias.asname or alias.name.partition(".")[0] for alias in aliases)
            case ast.ImportFrom(module="__future__", level=0):
                pass
            case ast.ImportFrom(names=aliases):
                if any(alias.name == "*" for alias in aliases):
                    star_lines.append(statement.lineno)
                else:
                    names.update(alias.asname or alias.name for alias in aliases)
            case ast.FunctionDef(name=name) | ast.AsyncFunctionDef(name=name) | ast.ClassDef(name=name):
                names.add(name)
            case ast.Assign(targets=targets):
                names.update(target.id for target in targets if isinstance(target, ast.Name))
            case ast.AnnAssign(target=ast.Name(id=name), value=ast.expr()):
                names.add(name)
            case _:
                pass
    return {name for name in names if not name.startswith("_")}, star_lines
