"""The architecture policy a repository declares in ``architecture.toml``."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from . import schema
from .diagnostics import ConfigError
from .patterns import ASSIGNMENT_FIELDS, read_assignment, read_domains, read_patterns
from .sizes import CEILING_STEP

if TYPE_CHECKING:
    from pathlib import Path

    from .patterns import Assignment, Domain, Patterns

_DEFAULT_GUIDANCE = "Depend on the declared inward contract or assemble at an exact composition root."
_REQUIRED = {"version", "source_roots", "roles", "packages", "api_max_exports"}
_OPTIONAL = {
    "package_families",
    "domains",
    "patterns",
    "composition_roots",
    "default_violation_guidance",
    "root_module_max_inbound_importers",
    "package_max_lines",
    "file_overrides",
    "standalone_modules",
    "dynamic_loading",
    "external_exports",
    "stdlib_only",
    "unchecked",
}


@dataclass(frozen=True)
class SourceRoot:
    path: Path
    module: str
    """Dotted prefix of every module under ``path``; empty for a flat root."""
    exclude: tuple[str, ...]


@dataclass(frozen=True)
class Role:
    name: str
    allowed: frozenset[str]
    violation_guidance: str
    """Remediation shown to an importer that may not depend on this role."""


@dataclass(frozen=True)
class DeclaredPackage:
    """A package as the policy states it; ownership resolves it against the source tree."""

    name: str
    root: str
    role: str | None
    """``None`` for an internal package, which takes the role of the package enclosing it."""
    public: bool
    assignment: Assignment | None
    include_descendants: bool = True
    allowed: frozenset[str] = frozenset()
    """Sibling package names; only internal packages declare this list."""


@dataclass(frozen=True)
class PackageFamily:
    """Every direct child package of ``prefix`` becomes its own package."""

    name: str
    prefix: str
    role: str
    public: bool
    assignment: Assignment | None


@dataclass(frozen=True)
class Policy:
    root: Path
    path: Path
    source_roots: tuple[SourceRoot, ...]
    roles: dict[str, Role]
    patterns: Patterns
    domains: dict[str, Domain]
    packages: tuple[DeclaredPackage, ...]
    package_families: tuple[PackageFamily, ...]
    composition_roots: frozenset[str]
    default_violation_guidance: str
    inbound_importer_limit: int | None
    unbounded_inbound_paths: frozenset[str]
    api_export_limit: int
    package_line_limit: int | None
    standalone_modules: frozenset[str]
    dynamic_loading: frozenset[str]
    external_exports: frozenset[str]
    stdlib_only: bool
    unchecked: tuple[str, ...]
    """Paths and ``/**`` subtrees whose Python files are deliberately left unscanned."""


def load_policy(root: Path, path: Path) -> Policy:
    raw = schema.table(schema.load_toml(path), "policy", _REQUIRED | _OPTIONAL, _REQUIRED)
    schema.version(raw, "policy")
    roles = _roles(raw["roles"])
    patterns = read_patterns(raw.get("patterns", {}), set(roles))
    domains = read_domains(raw.get("domains", {}), patterns)
    limit = raw.get("root_module_max_inbound_importers")
    if limit is not None:
        schema.positive_int(limit, "root_module_max_inbound_importers")
    unbounded = _unbounded_inbound_paths(raw.get("file_overrides", {}))
    if unbounded and limit is None:
        raise ConfigError("file_overrides require root_module_max_inbound_importers")
    line_limit = raw.get("package_max_lines")
    if line_limit is not None:
        schema.positive_int(line_limit, "package_max_lines")
        if line_limit < CEILING_STEP:
            # Below one step, a package just over the limit would get its first ceiling for free.
            raise ConfigError(f"package_max_lines must be at least {CEILING_STEP}")
    return Policy(
        root=root,
        path=path,
        source_roots=_source_roots(raw["source_roots"], root),
        roles=roles,
        patterns=patterns,
        domains=domains,
        packages=tuple(
            _package(entry, f"packages[{index}]", roles, domains, patterns)
            for index, entry in enumerate(schema.tables(raw["packages"], "packages"))
        ),
        package_families=tuple(
            _family(entry, f"package_families[{index}]", roles, domains, patterns)
            for index, entry in enumerate(schema.tables(raw.get("package_families", []), "package_families"))
        ),
        composition_roots=frozenset(
            schema.module_names(raw.get("composition_roots", []), "composition_roots")
        ),
        default_violation_guidance=schema.text(
            raw.get("default_violation_guidance", _DEFAULT_GUIDANCE), "default_violation_guidance"
        ),
        inbound_importer_limit=limit,
        unbounded_inbound_paths=unbounded,
        api_export_limit=schema.positive_int(raw["api_max_exports"], "api_max_exports"),
        package_line_limit=line_limit,
        standalone_modules=frozenset(
            schema.module_names(raw.get("standalone_modules", []), "standalone_modules")
        ),
        dynamic_loading=_reasoned_names(raw, "dynamic_loading"),
        external_exports=_reasoned_names(raw, "external_exports"),
        stdlib_only=schema.boolean(raw.get("stdlib_only", False), "stdlib_only"),
        unchecked=_unchecked(raw.get("unchecked", {})),
    )


def _source_roots(value: object, root: Path) -> tuple[SourceRoot, ...]:
    entries = schema.tables(value, "source_roots")
    if not entries:
        raise ConfigError("source_roots must not be empty")
    source_roots = []
    for index, entry in enumerate(entries):
        where = f"source_roots[{index}]"
        item = schema.table(entry, where, {"path", "module", "exclude"}, {"path", "module"})
        exclude = schema.strings(item.get("exclude", []), f"{where}.exclude")
        for pattern in exclude:
            schema.repo_path(pattern.removesuffix("/**"), f"{where}.exclude")
        source_roots.append(
            SourceRoot(
                path=root / schema.repo_path(item["path"], f"{where}.path"),
                module=item["module"] and schema.module_name(item["module"], f"{where}.module"),
                exclude=tuple(exclude),
            )
        )
    return tuple(source_roots)


def _roles(value: object) -> dict[str, Role]:
    entries = schema.mapping(value, "roles")
    if not entries:
        raise ConfigError("roles must not be empty")
    roles = {}
    for name, entry in entries.items():
        where = f"roles.{name}"
        schema.module_name(name, "role name")
        item = schema.table(
            entry, where, {"allowed_dependencies", "violation_guidance"}, {"allowed_dependencies"}
        )
        allowed = schema.dependencies(item, entries, where, name, "role")
        guidance = schema.text(item.get("violation_guidance", ""), f"{where}.violation_guidance")
        roles[name] = Role(name, allowed, guidance)
    return roles


def _known_role(item: dict[str, Any], where: str, roles: dict[str, Role]) -> str:
    role = schema.text(item["role"], f"{where}.role")
    if role not in roles:
        raise ConfigError(f"{where} has unknown role {role!r}")
    return role


def _reject_public_modules(entry: object, where: str) -> None:
    if isinstance(entry, dict) and "public_modules" in entry:
        raise ConfigError(
            f"{where}.public_modules is no longer a field; set public = true to expose the package's "
            "one public module, or public = false for a private package"
        )


def _package(
    entry: object, where: str, roles: dict[str, Role], domains: dict[str, Domain], patterns: Patterns
) -> DeclaredPackage:
    _reject_public_modules(entry, where)
    required = {"name", "root", "public"}
    item = schema.mapping(entry, where)
    if "role" not in item:
        required.add("allowed_dependencies")
    schema.table(item, where, required | {"role", "include_descendants"} | ASSIGNMENT_FIELDS, required)
    root = schema.module_name(item["root"], f"{where}.root")
    return DeclaredPackage(
        name=schema.module_name(item["name"], f"{where}.name"),
        root=root,
        assignment=read_assignment(item, where, root, domains, patterns),
        role=_known_role(item, where, roles) if "role" in item else None,
        public=schema.boolean(item["public"], f"{where}.public"),
        include_descendants=schema.boolean(
            item.get("include_descendants", True), f"{where}.include_descendants"
        ),
        allowed=frozenset(
            schema.module_names(item.get("allowed_dependencies", []), f"{where}.allowed_dependencies")
        ),
    )


def _family(
    entry: object, where: str, roles: dict[str, Role], domains: dict[str, Domain], patterns: Patterns
) -> PackageFamily:
    _reject_public_modules(entry, where)
    required = {"name", "root_pattern", "role", "public"}
    item = schema.table(entry, where, required | ASSIGNMENT_FIELDS, required)
    pattern = schema.text(item["root_pattern"], f"{where}.root_pattern")
    # One level only: a recursive wildcard would promote implementation subpackages to peers.
    if not pattern.endswith(".*"):
        raise ConfigError(f"{where}.root_pattern must end in a one-level '.*'")
    prefix = schema.module_name(pattern.removesuffix(".*"), f"{where}.root_pattern")
    return PackageFamily(
        name=schema.module_name(item["name"], f"{where}.name"),
        prefix=prefix,
        assignment=read_assignment(item, where, prefix, domains, patterns),
        role=_known_role(item, where, roles),
        public=schema.boolean(item["public"], f"{where}.public"),
    )


def _unbounded_inbound_paths(value: object) -> frozenset[str]:
    paths = set()
    for path, entry in schema.mapping(value, "file_overrides").items():
        where = f"file_overrides.{path!r}"
        item = schema.table(entry, where, {"allow_unbounded_inbound_imports", "reason"})
        if item["allow_unbounded_inbound_imports"] is not True:
            raise ConfigError(f"{where}.allow_unbounded_inbound_imports must be true")
        schema.reason(item["reason"], f"{where}.reason")
        paths.add(schema.repo_path(path, "file_overrides key"))
    return frozenset(paths)


def _reasoned_names(raw: dict[str, Any], field: str) -> frozenset[str]:
    entries = schema.mapping(raw.get(field, {}), field)
    for name, reason in entries.items():
        schema.reason(reason, f"{field}.{name}")
        schema.module_name(name, f"{field} key")
        if field == "external_exports" and "." not in name:
            raise ConfigError(f"external_exports key must include the module and export name, got {name!r}")
    return frozenset(entries)


def _unchecked(value: object) -> tuple[str, ...]:
    patterns = []
    for pattern, reason in schema.mapping(value, "unchecked").items():
        schema.reason(reason, f"unchecked.{pattern!r}")
        schema.repo_path(pattern.removesuffix("/**"), "unchecked key")
        patterns.append(pattern)
    return tuple(patterns)
