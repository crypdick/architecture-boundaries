"""Reusable layer graphs and the domain boundaries that apply them."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from . import schema
from .diagnostics import ConfigError, Diagnostic

if TYPE_CHECKING:
    from .boundaries import Dependency
    from .ownership import Ownership
    from .policy import Policy


@dataclass(frozen=True)
class Layer:
    allowed: frozenset[str]
    roles: frozenset[str]
    """Roles a package in this layer may import outside the classified domains."""


@dataclass(frozen=True)
class Domain:
    pattern: str
    allowed: frozenset[str]
    contracts: frozenset[tuple[str, str]]
    """Direct grants from a local layer to a contract's declaring package root."""


@dataclass(frozen=True)
class Assignment:
    root: str
    """The package that declares this assignment. Its unmarked internals share its layer."""
    domain: str
    layer: str
    contract: bool


Patterns = dict[str, dict[str, Layer]]
ASSIGNMENT_FIELDS = {"domain", "layer", "contract"}


def read_patterns(value: object, roles: set[str]) -> Patterns:
    patterns = {}
    for name, pattern in schema.mapping(value, "patterns").items():
        schema.module_name(name, "pattern name")
        where = f"patterns.{name}"
        item = schema.table(pattern, where, {"layers"})
        layers = schema.mapping(item["layers"], f"{where}.layers")
        if not layers:
            raise ConfigError(f"{where}.layers must not be empty")
        parsed = {}
        for key, raw in layers.items():
            schema.module_name(key, "layer name")
            label = f"{where}.layers.{key}"
            layer = schema.table(
                raw, label, {"allowed_dependencies", "allowed_roles"}, {"allowed_dependencies"}
            )
            external = frozenset(schema.strings(layer.get("allowed_roles", []), f"{label}.allowed_roles"))
            if unknown := external - roles:
                raise ConfigError(f"{label} allows unknown role(s): {', '.join(sorted(unknown))}")
            parsed[key] = Layer(schema.dependencies(layer, layers, label, key, "layer"), external)
        patterns[name] = parsed
    return patterns


def read_domains(value: object, patterns: Patterns) -> dict[str, Domain]:
    entries = schema.mapping(value, "domains")
    domains = {}
    for name, entry in entries.items():
        schema.module_name(name, "domain name")
        where = f"domains.{name}"
        item = schema.table(
            entry, where, {"pattern", "allowed_dependencies", "allowed_contracts"}, {"pattern"}
        )
        pattern = schema.module_name(item["pattern"], f"{where}.pattern")
        if pattern not in patterns:
            raise ConfigError(f"{where} has unknown pattern {pattern!r}")
        grants = schema.mapping(item.get("allowed_contracts", {}), f"{where}.allowed_contracts")
        if unknown := grants.keys() - patterns[pattern].keys():
            raise ConfigError(f"{where}.allowed_contracts has unknown layer(s): {', '.join(sorted(unknown))}")
        contracts = frozenset(
            (layer, root)
            for layer, roots in grants.items()
            for root in schema.module_names(roots, f"{where}.allowed_contracts.{layer}")
        )
        domains[name] = Domain(pattern, schema.dependencies(item, entries, where, name, "domain"), contracts)
    return domains


def read_assignment(
    item: dict[str, Any], where: str, root: str, domains: dict[str, Domain], patterns: Patterns
) -> Assignment | None:
    if ASSIGNMENT_FIELDS.isdisjoint(item):
        return None
    if not {"domain", "layer"} <= item.keys():
        raise ConfigError(f"{where} must declare domain and layer together")
    domain = schema.module_name(item["domain"], f"{where}.domain")
    layer = schema.module_name(item["layer"], f"{where}.layer")
    if domain not in domains:
        raise ConfigError(f"{where} has unknown domain {domain!r}")
    if layer not in patterns[domains[domain].pattern]:
        raise ConfigError(f"{where} has unknown layer {layer!r} in domain {domain!r}")
    contract = schema.boolean(item.get("contract", False), f"{where}.contract")
    if contract and not item["public"]:
        raise ConfigError(f"{where} contract requires a public package")
    return Assignment(root, domain, layer, contract)


def check_patterns(policy: Policy, ownership: Ownership, dependencies: list[Dependency]) -> list[Diagnostic]:
    """Pattern restrictions are additional to role, visibility and sibling rules, without exemptions."""
    targets = {
        package.root: assignment.domain
        for package in ownership.packages
        if (assignment := package.assignment) and assignment.contract and assignment.root == package.root
    }
    diagnostics = [
        Diagnostic(
            policy.path.as_posix(),
            0,
            "architecture-policy",
            f"domains.{name}.allowed_contracts.{layer}: {root!r} must declare a contract in an allowed domain",
        )
        for name, domain in policy.domains.items()
        for layer, root in domain.contracts
        if targets.get(root) not in domain.allowed
    ]
    for edge in dependencies:
        if edge.source.assignment == edge.target.assignment:
            continue
        if reason := _forbidden(policy, edge):
            message = f"{edge.importer!r} imports {edge.imported!r} via {edge.kind}, but {reason}"
            diagnostics.append(Diagnostic(edge.path, edge.line, "architecture-pattern", message))
    return diagnostics


def _forbidden(policy: Policy, edge: Dependency) -> str | None:
    source, target = edge.source.assignment, edge.target.assignment
    if source is not None and (target is None or source.domain == target.domain):
        domain = policy.domains[source.domain]
        layer = policy.patterns[domain.pattern][source.layer]
        if target is None:
            if edge.target.role not in layer.roles:
                return f"layer {source.layer!r} in domain {source.domain!r} does not allow external role {edge.target.role!r}"
        elif target.layer not in layer.allowed:
            return f"layer {source.layer!r} in domain {source.domain!r} does not allow layer {target.layer!r}"
        return None
    if source and target:
        domain = policy.domains[source.domain]
        if target.domain not in domain.allowed:
            return f"domain {source.domain!r} does not allow domain {target.domain!r}"
        if (source.layer, target.root) not in domain.contracts:
            return (
                f"layer {source.layer!r} in domain {source.domain!r} does not allow contract {target.root!r}"
            )
    return _contract_error(edge, target) if target else None


def _contract_error(edge: Dependency, target: Assignment) -> str | None:
    if not target.contract or target.root != edge.target.root or edge.imported != edge.target.public_module:
        return f"only a public contract of domain {target.domain!r} may be imported from outside it"
    return None
