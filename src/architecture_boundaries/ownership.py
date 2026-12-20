"""Assign every discovered module to exactly one declared package."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .diagnostics import Diagnostic
from .policy import Package

if TYPE_CHECKING:
    from .discovery import SourceModule
    from .policy import Policy


@dataclass(frozen=True)
class Ownership:
    packages: tuple[Package, ...]
    owners: dict[str, Package]
    """Owning package of each owned module. Complete once resolution reports no findings."""


def resolve_ownership(policy: Policy, modules: dict[str, SourceModule]) -> tuple[Ownership, list[Diagnostic]]:
    def finding(message: str) -> Diagnostic:
        return Diagnostic(policy.path.as_posix(), 0, "architecture-policy", message)

    packages, messages = _declared_packages(policy, modules)
    by_root = {package.root: package for package in packages}
    owners = {name: owner for name in modules if (owner := _owner(name, by_root)) is not None}

    for package in packages:
        if package.root not in modules:
            messages.append(f"package {package.name!r} has unknown root module {package.root!r}")
        for public in sorted(package.public_modules):
            if public not in modules:
                messages.append(f"package {package.name!r} exposes unknown module {public!r}")
            elif owners.get(public) != package:
                messages.append(f"public module {public!r} is owned by another package")
    messages.extend(
        f"stale exact module reference {name!r}"
        for name in sorted(policy.composition_roots | policy.standalone_modules | policy.dynamic_loading)
        if name not in modules
    )
    messages.extend(_facade_findings(packages, owners))
    # A root's imports escape the gates; other packages importing it would carry them out.
    messages.extend(
        f"composition root {name!r} is a declared public module; it cannot be both"
        for name in sorted(policy.composition_roots)
        if any(name in package.public_modules for package in packages)
    )

    diagnostics = [finding(message) for message in messages]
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
    return Ownership(tuple(packages), owners), diagnostics


def _declared_packages(policy: Policy, modules: dict[str, SourceModule]) -> tuple[list[Package], list[str]]:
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
            Package(
                name=f"{family.name}:{child.rpartition('.')[2]}",
                root=child,
                role=family.role,
                public_modules=frozenset(
                    template.replace("{root}", child) for template in family.public_templates
                ),
            )
            for child in children
        )
    for label, values in (("name", [p.name for p in packages]), ("root", [p.root for p in packages])):
        messages.extend(
            f"duplicate package {label} {value!r}" for value, count in Counter(values).items() if count > 1
        )
    return packages, messages


def _owner(module: str, by_root: dict[str, Package]) -> Package | None:
    """Return the package with the deepest root that owns ``module``."""
    candidate = module
    while candidate:
        package = by_root.get(candidate)
        if package is not None and (candidate == module or package.include_descendants):
            return package
        candidate = candidate.rpartition(".")[0]
    return None


def _facade_findings(packages: list[Package], owners: dict[str, Package]) -> list[str]:
    """Require the one conventional facade for every public multi-module package."""
    size = Counter(package.root for package in owners.values())
    return [
        f"multi-module package {package.root!r} must expose exactly {package.root}.api; "
        f"declared public modules: {', '.join(sorted(package.public_modules))}"
        for package in packages
        if size[package.root] > 1
        and package.public_modules
        and package.public_modules != {f"{package.root}.api"}
    ]
