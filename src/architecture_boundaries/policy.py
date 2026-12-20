"""The architecture policy a repository declares in ``architecture.toml``."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from . import schema
from .diagnostics import ConfigError
from .sizes import CEILING_STEP

if TYPE_CHECKING:
    from pathlib import Path

_DEFAULT_GUIDANCE = "Depend on the declared inward contract or assemble at an exact composition root."
_REQUIRED = {"version", "source_roots", "roles", "packages", "api_max_exports"}
_OPTIONAL = {
    "package_families",
    "composition_roots",
    "default_violation_guidance",
    "root_module_max_inbound_importers",
    "package_max_lines",
    "file_overrides",
    "standalone_modules",
    "dynamic_loading",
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
class Package:
    name: str
    root: str
    role: str
    public_modules: frozenset[str]
    include_descendants: bool = True


@dataclass(frozen=True)
class PackageFamily:
    """Every direct child package of ``prefix`` becomes its own package."""

    name: str
    prefix: str
    role: str
    public_templates: tuple[str, ...]


@dataclass(frozen=True)
class Policy:
    root: Path
    path: Path
    source_roots: tuple[SourceRoot, ...]
    roles: dict[str, Role]
    packages: tuple[Package, ...]
    package_families: tuple[PackageFamily, ...]
    composition_roots: frozenset[str]
    default_violation_guidance: str
    inbound_importer_limit: int | None
    unbounded_inbound_paths: frozenset[str]
    api_export_limit: int
    package_line_limit: int | None
    standalone_modules: frozenset[str]
    dynamic_loading: frozenset[str]
    stdlib_only: bool
    unchecked: tuple[str, ...]
    """Paths and ``/**`` subtrees whose Python files are deliberately left unscanned."""


def load_policy(root: Path, path: Path) -> Policy:
    raw = schema.table(schema.load_toml(path), "policy", _REQUIRED | _OPTIONAL, _REQUIRED)
    schema.version(raw, "policy")
    roles = _roles(raw["roles"])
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
        packages=tuple(
            _package(entry, f"packages[{index}]", roles)
            for index, entry in enumerate(schema.tables(raw["packages"], "packages"))
        ),
        package_families=tuple(
            _family(entry, f"package_families[{index}]", roles)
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
        dynamic_loading=_dynamic_loading(raw.get("dynamic_loading", {})),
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
        allowed = frozenset(schema.strings(item["allowed_dependencies"], f"{where}.allowed_dependencies"))
        # Peers of one role stay strangers: a self-allowing role would open its whole layer.
        if name in allowed:
            raise ConfigError(f"{where} must not allow itself")
        unknown = allowed - entries.keys()
        if unknown:
            raise ConfigError(f"{where} allows unknown role(s): {', '.join(sorted(unknown))}")
        guidance = schema.text(item.get("violation_guidance", ""), f"{where}.violation_guidance")
        roles[name] = Role(name, allowed, guidance)
    return roles


def _known_role(item: dict[str, Any], where: str, roles: dict[str, Role]) -> str:
    role = schema.text(item["role"], f"{where}.role")
    if role not in roles:
        raise ConfigError(f"{where} has unknown role {role!r}")
    return role


def _package(entry: object, where: str, roles: dict[str, Role]) -> Package:
    required = {"name", "root", "role", "public_modules"}
    item = schema.table(entry, where, required | {"include_descendants"}, required)
    root = schema.module_name(item["root"], f"{where}.root")
    public = schema.module_names(item["public_modules"], f"{where}.public_modules")
    outside = [name for name in public if name != root and not name.startswith(f"{root}.")]
    if outside:
        raise ConfigError(f"{where} exposes {outside[0]!r} outside its root {root!r}")
    return Package(
        name=schema.module_name(item["name"], f"{where}.name"),
        root=root,
        role=_known_role(item, where, roles),
        public_modules=frozenset(public),
        include_descendants=schema.boolean(
            item.get("include_descendants", True), f"{where}.include_descendants"
        ),
    )


def _family(entry: object, where: str, roles: dict[str, Role]) -> PackageFamily:
    item = schema.table(entry, where, {"name", "root_pattern", "role", "public_modules"})
    pattern = schema.text(item["root_pattern"], f"{where}.root_pattern")
    # One level only: a recursive wildcard would promote implementation subpackages to peers.
    if not pattern.endswith(".*"):
        raise ConfigError(f"{where}.root_pattern must end in a one-level '.*'")
    prefix = schema.module_name(pattern.removesuffix(".*"), f"{where}.root_pattern")
    templates = schema.strings(item["public_modules"], f"{where}.public_modules")
    for template in templates:
        schema.module_name(template.replace("{root}", prefix), f"{where}.public_modules")
    return PackageFamily(
        name=schema.module_name(item["name"], f"{where}.name"),
        prefix=prefix,
        role=_known_role(item, where, roles),
        public_templates=tuple(templates),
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


def _dynamic_loading(value: object) -> frozenset[str]:
    modules = set()
    for name, reason in schema.mapping(value, "dynamic_loading").items():
        schema.reason(reason, f"dynamic_loading.{name}")
        modules.add(schema.module_name(name, "dynamic_loading key"))
    return frozenset(modules)


def _unchecked(value: object) -> tuple[str, ...]:
    patterns = []
    for pattern, reason in schema.mapping(value, "unchecked").items():
        schema.reason(reason, f"unchecked.{pattern!r}")
        schema.repo_path(pattern.removesuffix("/**"), "unchecked key")
        patterns.append(pattern)
    return tuple(patterns)
