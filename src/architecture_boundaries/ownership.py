"""Assign every discovered module to exactly one declared package."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, replace
from functools import cached_property
from typing import TYPE_CHECKING

from .diagnostics import Diagnostic
from .policy import DeclaredPackage

if TYPE_CHECKING:
    from .discovery import SourceModule
    from .patterns import Assignment
    from .policy import Policy


@dataclass(frozen=True)
class Package:
    """A declared package, resolved against the source tree."""

    name: str
    root: str
    role: str
    """The declared role; an internal package has the role of its anchor."""
    public_module: str | None
    """``<root>.api`` for a multi-module package, the root for a single module, ``None`` when private."""
    include_descendants: bool
    assignment: Assignment | None
    enclosing: Package | None = None
    """The package an internal package is nested in; ``None`` for a global package."""

    @cached_property
    def chain(self) -> tuple[Package, ...]:
        """This package, then each package enclosing it, ending at its anchor: the first global one."""
        return (self, *(self.enclosing.chain if self.enclosing else ()))


@dataclass(frozen=True)
class Ownership:
    packages: tuple[Package, ...]
    owners: dict[str, Package]
    """Owning package of each owned module. Complete once resolution reports no findings."""
    internal_edges: frozenset[tuple[str, str]]
    """Allowed dependencies between sibling internal packages, as pairs of package roots."""


def resolve_ownership(policy: Policy, modules: dict[str, SourceModule]) -> tuple[Ownership, list[Diagnostic]]:
    def finding(message: str) -> Diagnostic:
        return Diagnostic(policy.path.as_posix(), 0, "architecture-policy", message)

    declared, messages = _declared_packages(policy, modules)
    by_root = {package.root: package for package in declared}
    owner_roots = {name: root for name in modules if (root := _owner(name, by_root)) is not None}
    size = Counter(owner_roots.values())

    resolved: dict[str, Package] = {}
    # Outermost first: an enclosing package's root is a prefix of the roots nested in it.
    for entry in sorted(declared, key=lambda entry: len(entry.root)):
        public = None
        if entry.public:
            public = f"{entry.root}.api" if size[entry.root] > 1 else entry.root
        parent = resolved.get(_owner(entry.root, by_root, below=True) or "")
        enclosing = parent if entry.role is None else None
        assignment = entry.assignment or (enclosing.assignment if enclosing else None)
        if parent and parent.assignment and (not assignment or assignment.domain != parent.assignment.domain):
            messages.append(
                f"package {entry.name!r} is nested in domain {parent.assignment.domain!r} and must stay in that domain"
            )
        if entry.role is None:
            if enclosing is None:
                messages.append(
                    f"internal package {entry.name!r} has no role and no enclosing package; "
                    "nest it inside a declared package that owns its descendants, or give it a role"
                )
            # One internal package per file would be a free way past the package line budget.
            if entry.root in modules and not modules[entry.root].is_package:
                messages.append(
                    f"internal package {entry.name!r} must be a directory with __init__.py, "
                    f"not the single file {entry.root!r}"
                )
        role = entry.role or (enclosing.role if enclosing else "")
        resolved.setdefault(
            entry.root,
            Package(entry.name, entry.root, role, public, entry.include_descendants, assignment, enclosing),
        )
    packages = [resolved[entry.root] for entry in declared]
    owners = {name: resolved[root] for name, root in owner_roots.items()}

    for package in packages:
        public = package.public_module
        if package.root not in modules:
            messages.append(f"package {package.name!r} has unknown root module {package.root!r}")
        elif public is not None and public not in modules:
            messages.append(
                f"public multi-module package {package.name!r} has no facade module {public!r}; "
                "add it, or set public = false"
            )
        elif public is not None and owners[public] != package:
            messages.append(f"public module {public!r} is owned by another package")
    messages.extend(
        f"stale exact module reference {name!r}"
        for name in sorted(policy.composition_roots | policy.standalone_modules | policy.dynamic_loading)
        if name not in modules
    )
    # A root's imports escape the gates; other packages importing it would carry them out.
    messages.extend(
        f"composition root {name!r} is a declared public module; it cannot be both"
        for name in sorted(policy.composition_roots)
        if any(name == package.public_module for package in packages)
    )

    edges, edge_errors = _internal_edges(declared, resolved)
    diagnostics = [finding(message) for message in messages + edge_errors]
    diagnostics.extend(
        Diagnostic(
            module.path.as_posix(),
            0,
            "architecture-policy",
            f"first-party module {module.name!r} is unclassified; assign one package",
        )
        for module in modules.values()
        if module.name not in owners
    )
    return Ownership(tuple(packages), owners, edges), diagnostics


def _internal_edges(
    declared: list[DeclaredPackage], resolved: dict[str, Package]
) -> tuple[frozenset[tuple[str, str]], list[str]]:
    """Resolve package names only after ownership has established which packages are siblings."""
    by_name = {package.name: package for package in resolved.values()}
    edges = set()
    errors = []
    for entry in declared:
        for name in sorted(entry.allowed):
            target = by_name.get(name)
            if name == entry.name:
                errors.append(f"internal package {entry.name!r} must not allow itself")
            elif target is None:
                errors.append(f"internal package {entry.name!r} allows unknown package {name!r}")
            elif target.enclosing is None or target.enclosing != resolved[entry.root].enclosing:
                errors.append(f"internal package {entry.name!r} allows {name!r}, which is not a sibling")
            else:
                edges.add((entry.root, target.root))
    return frozenset(edges), errors


def _declared_packages(
    policy: Policy, modules: dict[str, SourceModule]
) -> tuple[list[DeclaredPackage], list[str]]:
    packages = list(policy.packages)
    messages = []
    for family in policy.package_families:
        children = sorted(
            module.name
            for module in modules.values()
            if module.is_package and module.name.rpartition(".")[0] == family.prefix
        )
        if not children:
            messages.append(f"package family {family.name!r} matches no first-party packages")
        packages.extend(
            DeclaredPackage(
                name=f"{family.name}:{child.rpartition('.')[2]}",
                root=child,
                role=family.role,
                public=family.public,
                assignment=replace(family.assignment, root=child) if family.assignment else None,
            )
            for child in children
        )
    for label, values in (("name", [p.name for p in packages]), ("root", [p.root for p in packages])):
        messages.extend(
            f"duplicate package {label} {value!r}" for value, count in Counter(values).items() if count > 1
        )
    return packages, messages


def _owner(module: str, by_root: dict[str, DeclaredPackage], *, below: bool = False) -> str | None:
    """Return the deepest package root that owns ``module``.

    ``below`` skips a package rooted at ``module`` itself, giving the owner the
    module would have if that package were not declared.
    """
    candidate = module.rpartition(".")[0] if below else module
    while candidate:
        package = by_root.get(candidate)
        if package is not None and (candidate == module or package.include_descendants):
            return candidate
        candidate = candidate.rpartition(".")[0]
    return None
