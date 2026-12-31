"""Declared and actual dependency graphs for roles and packages."""

from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING

from .diagnostics import Diagnostic

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping

    from .boundaries import Dependency
    from .ownership import Ownership
    from .policy import Policy


def policy_cycles(policy: Policy) -> list[Diagnostic]:
    """Check each kind of allowed edge in its own namespace."""
    roles = {name: role.allowed for name, role in policy.roles.items()}
    internal = {entry.name: entry.allowed for entry in policy.packages if entry.role is None}
    domains = {name: domain.allowed for name, domain in policy.domains.items()}
    graphs = [("", roles), ("internal package ", internal), ("domain ", domains)]
    for pattern, layers in policy.patterns.items():
        graphs.append(
            (f"pattern {pattern!r} layer ", {name: layer.allowed for name, layer in layers.items()})
        )
    return [
        Diagnostic(
            policy.path.as_posix(),
            0,
            "architecture-cycle",
            f"{label}allowed dependency graph contains {' -> '.join(cycle)}",
        )
        for label, graph in graphs
        for cycle in _cycles(graph)
    ]


def check_package_graph(
    policy: Policy, ownership: Ownership, dependencies: list[Dependency]
) -> list[Diagnostic]:
    """Reject cycles and enforce the exact declared edges between sibling internal packages.

    Each import is lifted to the level where its two ends part: between the two
    anchors, or between the two children of the deepest package holding both.
    Every package sits at one level, so one graph holds them all.
    """
    graph: defaultdict[str, set[str]] = defaultdict(set)
    diagnostics = []
    for dependency in dependencies:
        # Walking from the anchors stops without an edge when one owner contains the other.
        for source, target in zip(
            reversed(dependency.source.chain), reversed(dependency.target.chain), strict=False
        ):
            if source == target:
                continue
            graph[source.root].add(target.root)
            if source.enclosing is not None and (source.root, target.root) not in ownership.internal_edges:
                message = (
                    f"{dependency.importer!r} imports {dependency.imported!r} via {dependency.kind}, "
                    f"but internal package {source.name!r} does not allow sibling {target.name!r}; "
                    "use a declared dependency or move the shared contract into a sibling"
                )
                diagnostics.append(
                    Diagnostic(dependency.path, dependency.line, "architecture-internal-dependency", message)
                )
            break
    for source_root, target_root in ownership.internal_edges:
        if target_root not in graph[source_root]:
            message = (
                f"internal package {source_root!r} does not import sibling {target_root!r}; "
                "remove it from allowed_dependencies"
            )
            diagnostics.append(Diagnostic(policy.path.as_posix(), 0, "architecture-stale", message))
    diagnostics.extend(
        Diagnostic(policy.path.as_posix(), 0, "architecture-package-cycle", " -> ".join(cycle))
        for cycle in _cycles(graph)
    )
    return diagnostics


def _cycles(graph: Mapping[str, Collection[str]]) -> list[list[str]]:
    """Return one closed path per back edge found by a deterministic depth-first walk."""
    path: list[str] = []
    done: set[str] = set()
    cycles: list[list[str]] = []

    def visit(node: str) -> None:
        if node in path:
            cycles.append([*path[path.index(node) :], node])
            return
        if node in done:
            return
        path.append(node)
        for target in sorted(graph.get(node, ())):
            visit(target)
        path.pop()
        done.add(node)

    for node in sorted(graph):
        visit(node)
    return cycles
