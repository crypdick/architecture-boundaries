"""Cycles in the declared role graph and in actual package dependencies."""

from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING

from .diagnostics import Diagnostic

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping

    from .boundaries import Dependency
    from .policy import Policy


def role_cycles(policy: Policy) -> list[Diagnostic]:
    """Reject cycles in the declared role graph; the policy loader already rejects self-allowing roles."""
    graph = {name: role.allowed for name, role in policy.roles.items()}
    return [
        Diagnostic(
            policy.path.as_posix(),
            0,
            "architecture-cycle",
            f"allowed dependency graph contains {' -> '.join(cycle)}",
        )
        for cycle in _cycles(graph)
    ]


def package_cycles(policy: Policy, dependencies: list[Dependency]) -> list[Diagnostic]:
    """Reject cycles among global packages and among the packages nested directly in any one package.

    Each import is lifted to the level where its two ends part: between the two
    anchors, or between the two children of the deepest package holding both.
    Every package sits at one level, so one graph holds them all.
    """
    graph: defaultdict[str, set[str]] = defaultdict(set)
    for dependency in dependencies:
        # Outermost first, so the two chains agree up to the deepest package holding both ends.
        source, target = dependency.source.chain[::-1], dependency.target.chain[::-1]
        shared = next(
            (index for index, pair in enumerate(zip(source, target, strict=False)) if pair[0] != pair[1]),
            min(len(source), len(target)),
        )
        # One end holding the other is no edge: a package may import what is nested in it,
        # and the reverse is an ancestor import.
        if shared < len(source) and shared < len(target):
            graph[source[shared].root].add(target[shared].root)
    return [
        Diagnostic(policy.path.as_posix(), 0, "architecture-package-cycle", " -> ".join(cycle))
        for cycle in _cycles(graph)
    ]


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
