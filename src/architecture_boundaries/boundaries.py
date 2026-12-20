"""The gates on first-party imports: visibility and direction across packages, composition everywhere."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from .diagnostics import Diagnostic

if TYPE_CHECKING:
    from .discovery import SourceModule
    from .imports import ImportKind, ModuleImports
    from .ownership import Ownership, Package
    from .policy import Policy

Rule = Literal["visibility", "direction", "composition"]


@dataclass(frozen=True)
class Dependency:
    """One first-party import, with the packages on both ends."""

    importer: str
    imported: str
    kind: ImportKind
    path: str
    line: int
    source: Package
    target: Package


@dataclass(frozen=True)
class Violation:
    dependency: Dependency
    rule: Rule


def collect_dependencies(
    modules: dict[str, SourceModule],
    imports: dict[str, ModuleImports],
    ownership: Ownership,
) -> tuple[list[Dependency], list[Diagnostic]]:
    dependencies: list[Dependency] = []
    diagnostics: list[Diagnostic] = []
    for importer, found in imports.items():
        path = modules[importer].path.as_posix()
        for item in found.first_party:
            if item.target not in modules:
                diagnostics.append(
                    Diagnostic(
                        path,
                        item.line,
                        "architecture-import",
                        f"first-party import {item.target!r} resolves to no scanned module",
                    )
                )
                continue
            dependencies.append(
                Dependency(
                    importer=importer,
                    imported=item.target,
                    kind=item.kind,
                    path=path,
                    line=item.line,
                    source=ownership.owners[importer],
                    target=ownership.owners[item.target],
                )
            )
    return dependencies, diagnostics


def ancestor_imports(dependencies: list[Dependency]) -> list[Diagnostic]:
    """Report a nested package importing a package that contains it; no baseline records one."""
    return [
        Diagnostic(
            dependency.path,
            dependency.line,
            "architecture-ancestor-import",
            f"{dependency.importer!r} ({dependency.source.root}) imports {dependency.imported!r} from "
            f"{dependency.target.root!r}, a package it is nested in, via {dependency.kind}. To fix: "
            "move what both need into a sibling internal package and import that package's api.",
        )
        for dependency in dependencies
        if dependency.source != dependency.target and dependency.target in dependency.source.chain
    ]


def find_violations(dependencies: list[Dependency], policy: Policy) -> list[Violation]:
    return [
        Violation(dependency, rule)
        for dependency in dependencies
        if dependency.importer not in policy.composition_roots
        for rule in _broken_rules(dependency, policy)
    ]


def stale_composition_roots(
    policy: Policy,
    imports: dict[str, ModuleImports],
    dependencies: list[Dependency],
    contract_exempt: set[str],
) -> list[Diagnostic]:
    """Report composition roots that would pass every rule as ordinary modules.

    ``contract_exempt`` names the roots taking a name some ``__all__`` does not list.
    """
    exempt = contract_exempt | {
        dependency.importer for dependency in dependencies if _broken_rules(dependency, policy)
    }
    return [
        Diagnostic(
            policy.path.as_posix(),
            0,
            "architecture-policy",
            f"composition root {root!r} uses no exemption; remove it from composition_roots",
        )
        # A root that failed to parse has no imports to judge.
        for root in sorted((policy.composition_roots & imports.keys()) - exempt)
    ]


def _broken_rules(dependency: Dependency, policy: Policy) -> list[Rule]:
    """Return the rules this import breaks unless its importer is a composition root."""
    rules: list[Rule] = []
    if dependency.source != dependency.target:
        source, target = dependency.source, dependency.target
        if dependency.imported != target.public_module or not _in_scope(source, target):
            rules.append("visibility")
        # Inside one global package's tree the lifted package graph orders the packages, not roles.
        if source.chain[-1] != target.chain[-1] and target.role not in policy.roles[source.role].allowed:
            rules.append("direction")
    # Exempt imports must not leak back out, so this holds inside a package too.
    if dependency.imported in policy.composition_roots:
        rules.append("composition")
    return rules


def _in_scope(source: Package, target: Package) -> bool:
    """Return whether ``target`` is global, or internal to a package ``source`` is or is nested in."""
    return target.enclosing is None or target.enclosing in source.chain


def describe(violation: Violation, policy: Policy) -> Diagnostic:
    dependency = violation.dependency
    source, target = dependency.source, dependency.target
    if violation.rule == "visibility":
        if dependency.imported == target.public_module and target.enclosing is not None:
            message = (
                f"{dependency.importer!r} ({source.root}) imports {dependency.imported!r} via "
                f"{dependency.kind}, but package {target.root!r} is internal to "
                f"{target.enclosing.root!r}: only that package and packages nested in it may import "
                f"it. To fix: take what is needed from a package visible here, re-exported through "
                f"its public module."
            )
        else:
            message = (
                f"{dependency.importer!r} ({source.root}) imports private module {dependency.imported!r} "
                f"from package {target.root!r} via {dependency.kind}; public module: "
                f"{target.public_module or '(none)'}. To fix: import the package's public module. "
                f"For a multi-module package, expose names through {target.root}.api."
            )
    elif violation.rule == "composition":
        message = (
            f"{dependency.importer!r} imports composition root {dependency.imported!r} via "
            f"{dependency.kind}; only another composition root may import one. To fix: move what "
            "is shared out of the root and behind a package's public module."
        )
    else:
        allowed = ", ".join(sorted(policy.roles[source.role].allowed)) or "(none)"
        guidance = policy.roles[target.role].violation_guidance or policy.default_violation_guidance
        message = (
            f"{dependency.importer!r} ({source.role}) imports {dependency.imported!r} ({target.role}) "
            f"via {dependency.kind}; allowed roles: {allowed}. To fix: {guidance}"
        )
    return Diagnostic(dependency.path, dependency.line, f"architecture-{violation.rule}", message)
