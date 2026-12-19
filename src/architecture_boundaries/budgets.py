"""Cap how many modules may import each root-level module directly."""

from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING

from .diagnostics import Diagnostic

if TYPE_CHECKING:
    from .baseline import Baseline
    from .boundaries import Dependency
    from .discovery import SourceModule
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
