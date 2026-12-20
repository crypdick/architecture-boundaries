"""Reviewed debt: exact exceptions that may only shrink."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from . import schema
from .boundaries import describe
from .diagnostics import ConfigError, Diagnostic

if TYPE_CHECKING:
    from pathlib import Path

    from .boundaries import Violation
    from .policy import Policy

# importer, importer role, target role, rule, import kind
ViolationKey = tuple[str, str, str, str, str]

_VIOLATION_FIELDS = {"importer", "importer_role", "target_role", "rule", "kind", "count", "imports", "reason"}
_INBOUND_FIELDS = {"path", "count", "reason"}
_API_EXPORT_FIELDS = {"module", "count", "reason"}


@dataclass(frozen=True)
class Baseline:
    path: Path
    violations: dict[ViolationKey, Counter[str]] = field(default_factory=dict)
    """Recorded imports per key, as a multiset: one entry per occurrence in source."""
    inbound_importers: dict[str, int] = field(default_factory=dict)
    """Recorded importer count for each over-budget root module, by repository-relative path."""
    package_lines: dict[str, int] = field(default_factory=dict)
    """Ceiling on code lines for each over-budget package, by package root."""
    api_exports: dict[str, int] = field(default_factory=dict)
    """Recorded exported-name count for each over-budget public module, by module name."""


def load_baseline(path: Path) -> Baseline:
    """Parse the baseline; a missing file means no recorded debt."""
    baseline = Baseline(path)
    if not path.exists():
        return baseline
    raw = schema.table(
        schema.load_toml(path),
        "baseline",
        {"version", "violations", "root_module_inbound_imports", "api_exports", "package_lines"},
        {"version"},
    )
    schema.version(raw, "baseline")
    for index, entry in enumerate(schema.tables(raw.get("violations", []), "violations")):
        key, imports = _violation(entry, f"violations[{index}]")
        if key in baseline.violations:
            raise ConfigError(f"duplicate baseline entry {key!r}")
        baseline.violations[key] = imports
    for index, entry in enumerate(
        schema.tables(raw.get("root_module_inbound_imports", []), "root_module_inbound_imports")
    ):
        where = f"root_module_inbound_imports[{index}]"
        item = schema.table(entry, where, _INBOUND_FIELDS)
        schema.reason(item["reason"], f"{where}.reason")
        module_path = schema.repo_path(item["path"], f"{where}.path")
        if module_path in baseline.inbound_importers:
            raise ConfigError(f"duplicate root-module inbound-import entry {module_path!r}")
        baseline.inbound_importers[module_path] = schema.positive_int(item["count"], f"{where}.count")
    for index, entry in enumerate(schema.tables(raw.get("api_exports", []), "api_exports")):
        where = f"api_exports[{index}]"
        item = schema.table(entry, where, _API_EXPORT_FIELDS)
        schema.reason(item["reason"], f"{where}.reason")
        module = schema.module_name(item["module"], f"{where}.module")
        if module in baseline.api_exports:
            raise ConfigError(f"duplicate api-export entry {module!r}")
        baseline.api_exports[module] = schema.positive_int(item["count"], f"{where}.count")
    for index, entry in enumerate(schema.tables(raw.get("package_lines", []), "package_lines")):
        where = f"package_lines[{index}]"
        item = schema.table(entry, where, {"package", "lines", "reason"})
        schema.reason(item["reason"], f"{where}.reason")
        package = schema.module_name(item["package"], f"{where}.package")
        if package in baseline.package_lines:
            raise ConfigError(f"duplicate package-lines entry {package!r}")
        baseline.package_lines[package] = schema.positive_int(item["lines"], f"{where}.lines")
    return baseline


def _violation(entry: object, where: str) -> tuple[ViolationKey, Counter[str]]:
    item = schema.table(entry, where, _VIOLATION_FIELDS)
    schema.reason(item["reason"], f"{where}.reason")
    imports = item["imports"]
    # Repeats are meaningful, so this list is not deduplicated like other string lists.
    if not isinstance(imports, list) or len(imports) != schema.positive_int(item["count"], f"{where}.count"):
        raise ConfigError(f"{where}.count must equal the number of listed imports")
    key = (
        schema.module_name(item["importer"], f"{where}.importer"),
        schema.module_name(item["importer_role"], f"{where}.importer_role"),
        schema.module_name(item["target_role"], f"{where}.target_role"),
        schema.choice(item["rule"], f"{where}.rule", ("visibility", "direction", "composition")),
        schema.choice(
            item["kind"], f"{where}.kind", ("runtime-import", "type-checking-import", "attribute-access")
        ),
    )
    return key, Counter(schema.module_name(name, f"{where}.imports") for name in imports)


def unrecorded_violations(
    violations: list[Violation], baseline: Baseline, policy: Policy
) -> list[Diagnostic]:
    """Report violations the baseline does not cover, and recorded debt that no longer exists."""

    def stale(message: str) -> Diagnostic:
        return Diagnostic(baseline.path.as_posix(), 0, "architecture-baseline-stale", message)

    found: defaultdict[ViolationKey, list[Violation]] = defaultdict(list)
    for violation in violations:
        dependency = violation.dependency
        key: ViolationKey = (
            dependency.importer,
            dependency.source.role,
            dependency.target.role,
            violation.rule,
            dependency.kind,
        )
        found[key].append(violation)

    diagnostics: list[Diagnostic] = []
    for key, group in found.items():
        remaining = Counter(baseline.violations.get(key, ()))
        for violation in group:
            if remaining[violation.dependency.imported]:
                remaining[violation.dependency.imported] -= 1
            else:
                diagnostics.append(describe(violation, policy))
        gone = sum(remaining.values())
        if gone:
            diagnostics.append(
                stale(f"{key!r} has {gone} recorded import(s) no longer in source; shrink the entry")
            )
    diagnostics.extend(
        stale(f"{key!r} no longer matches source; remove it")
        for key in baseline.violations.keys() - found.keys()
    )
    return diagnostics
