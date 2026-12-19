"""The two gates every cross-package import must pass: visibility and direction."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from .diagnostics import Diagnostic

if TYPE_CHECKING:
    from .discovery import SourceModule
    from .imports import ImportKind, ModuleImports
    from .ownership import Ownership
    from .policy import Package, Policy

Rule = Literal["visibility", "direction"]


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


def find_violations(dependencies: list[Dependency], policy: Policy) -> list[Violation]:
    violations: list[Violation] = []
    for dependency in dependencies:
        if dependency.importer in policy.composition_roots or dependency.source == dependency.target:
            continue
        if dependency.imported not in dependency.target.public_modules:
            violations.append(Violation(dependency, "visibility"))
        if dependency.target.role not in policy.roles[dependency.source.role].allowed:
            violations.append(Violation(dependency, "direction"))
    return violations


def describe(violation: Violation, policy: Policy) -> Diagnostic:
    dependency = violation.dependency
    source, target = dependency.source, dependency.target
    if violation.rule == "visibility":
        public = ", ".join(sorted(target.public_modules)) or "(none)"
        message = (
            f"{dependency.importer!r} ({source.root}) imports private module {dependency.imported!r} "
            f"from package {target.root!r} via {dependency.kind}; declared public modules: {public}. "
            f"To fix: import the package's declared facade. For a multi-module package, expose names "
            f"through {target.root}.api instead of making an implementation module public."
        )
    else:
        allowed = ", ".join(sorted(policy.roles[source.role].allowed)) or "(none)"
        guidance = policy.roles[target.role].violation_guidance or policy.default_violation_guidance
        message = (
            f"{dependency.importer!r} ({source.role}) imports {dependency.imported!r} ({target.role}) "
            f"via {dependency.kind}; allowed roles: {allowed}. To fix: {guidance}"
        )
    return Diagnostic(dependency.path, dependency.line, f"architecture-{violation.rule}", message)
