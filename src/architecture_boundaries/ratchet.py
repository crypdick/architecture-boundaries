"""Hold the policy and the baseline to what Git history already committed.

A current-tree check alone is satisfied by editing the files that define it. Each
commit that carries the same policy ``version`` as the working tree is binding:
the working tree may be tighter than it, never looser.
"""

from __future__ import annotations

import os
import subprocess
import tomllib
from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from . import schema
from .diagnostics import ConfigError, Diagnostic
from .sizes import CEILING_STEP, ceiling_for, package_lines

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from .discovery import SourceModule
    from .ownership import Ownership, Package

_DEFAULT_BASES = ("origin/main", "main")
_HUMAN = "only a human committing with --no-verify may loosen it"
_GRANT_TABLES = ("file_overrides", "dynamic_loading", "external_exports", "unchecked")
_BUDGETS = ("root_module_max_inbound_importers", "api_max_exports", "package_max_lines")
_VIOLATION_KEY = ("importer", "importer_role", "target_role", "rule", "kind")
# baseline table, the field naming each entry, the policy budget the entries answer to
_COUNTED = (
    ("root_module_inbound_imports", "path", "root_module_max_inbound_importers"),
    ("api_exports", "module", "api_max_exports"),
)


@dataclass(frozen=True)
class _State:
    """The policy and baseline as raw TOML, in the working tree or at one commit."""

    label: str
    """How a finding names the commit."""
    policy: dict[str, Any]
    baseline: dict[str, Any]


def check_ratchet(  # noqa: PLR0913 -- the files, the base, and the tree the policy now describes
    root: Path,
    policy_path: Path,
    baseline_path: Path,
    base: str | None,
    modules: dict[str, SourceModule],
    ownership: Ownership,
) -> list[Diagnostic]:
    """Report every way the policy or baseline is looser than a binding commit.

    Raises:
        ConfigError: A file lies outside ``root``, or history has commits but no usable base.
    """
    policy_file = _inside(root, policy_path)
    baseline_file = _inside(root, baseline_path)
    head = _commit(root, "HEAD")
    if head is None:
        # No commit yet, so nothing has been agreed to.
        return []
    base_name, merge_base = _merge_base(root, base)
    commits = {head: "HEAD"}
    commits.setdefault(merge_base, f"the merge-base with {base_name}")

    now = _State(
        "", schema.load_toml(policy_path), schema.load_toml(baseline_path) if baseline_path.exists() else {}
    )
    diagnostics: list[Diagnostic] = []
    for commit, label in commits.items():
        then = _State(label, _committed(root, commit, policy_file), _committed(root, commit, baseline_file))
        if _removed(root, commit, policy_file):
            # Deleting the policy in one commit and restoring it looser in the next would unbind it.
            message = f"{policy_path.name} is absent at {label}, but an earlier commit held it; {_HUMAN}"
            diagnostics.append(Diagnostic(policy_path.as_posix(), 0, "architecture-ratchet", message))
            continue
        # Adopting the tool, or a new major version of it, is the one event that may re-record debt.
        if then.policy.get("version") != now.policy["version"]:
            continue
        diagnostics.extend(
            Diagnostic(policy_path.as_posix(), 0, "architecture-ratchet", f"{message}; {_HUMAN}")
            for message in (
                *_loosened_grants(then, now),
                *_loosened_budgets(then, now),
                *_loosened_structure(then, now, modules, ownership),
            )
        )
        diagnostics.extend(
            Diagnostic(baseline_path.as_posix(), 0, "architecture-ratchet", f"{message}; {_HUMAN}")
            for message in (
                *_grown_violations(then, now),
                *_grown_counts(then, now),
                *_grown_package_lines(then, now, modules, ownership),
            )
        )
    return diagnostics


def _inside(root: Path, path: Path) -> str:
    resolved = path.resolve()
    if not resolved.is_relative_to(root):
        raise ConfigError(f"{path.name} must be inside the repository to be held to its history")
    return resolved.relative_to(root).as_posix()


def _merge_base(root: Path, base: str | None) -> tuple[str, str]:
    """Return the base ref's name and the commit where ``HEAD`` forked from it.

    The fork point, not the base tip: a branch answers for what it changed, not
    for what the base tightened after the branch left it.
    """
    candidates = _DEFAULT_BASES if base is None else (base,)
    found = next((name for name in candidates if _commit(root, name)), None)
    if found is None:
        raise ConfigError(
            f"cannot find base ref {' or '.join(candidates)} to hold the policy to; "
            "pass --base REF, or fetch that branch with full history (fetch-depth: 0 in GitHub Actions)"
        )
    merge_base = _git(root, "merge-base", "HEAD", f"{found}^{{commit}}")
    if merge_base is None:
        raise ConfigError(
            f"HEAD and {found} share no commit in this clone; fetch full history "
            "(git fetch --unshallow, or fetch-depth: 0 in GitHub Actions) or pass --base REF"
        )
    return found, merge_base.decode().strip()


def _commit(root: Path, ref: str) -> str | None:
    # A leading dash would be read as an option.
    if ref.startswith("-"):
        return None
    found = _git(root, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
    return found.decode().strip() if found else None


def _committed(root: Path, commit: str, relative_path: str) -> dict[str, Any]:
    """Return a file's content at a commit, or nothing if it is absent or unreadable there.

    History is never validated: a file that old releases accepted, or that a
    human forced in, must not make every later commit fail.
    """
    # The ./ prefix resolves from the checked root, which may sit below the repository top.
    content = _git(root, "show", f"{commit}:./{relative_path}")
    if content is None:
        return {}
    try:
        return tomllib.loads(content.decode())
    except (tomllib.TOMLDecodeError, UnicodeDecodeError):
        return {}


def _removed(root: Path, commit: str, relative_path: str) -> bool:
    """Return whether a file is missing at a commit that has it somewhere in its history."""
    if _git(root, "cat-file", "-e", f"{commit}:./{relative_path}") is not None:
        return False
    return bool(_git(root, "log", "-1", "--format=%H", commit, "--", relative_path))


def _git(root: Path, *arguments: str) -> bytes | None:
    # A hook's inherited GIT_* variables must not redirect the lookup to the invoking repository.
    env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    result = subprocess.run(  # noqa: S603 -- fixed Git reads with no shell
        ["git", *arguments],  # noqa: S607 -- Git is required on PATH
        cwd=root,
        env=env,
        check=False,
        capture_output=True,
    )
    return None if result.returncode else result.stdout


def _loosened_grants(then: _State, now: _State) -> Iterator[str]:
    before = _grants(then.policy)
    for where, names in _grants(now.policy).items():
        # A new role, domain or layer had no permissions there to compare with.
        if where.startswith(("roles.", "domains.", "patterns.")) and where not in before:
            continue
        for name in sorted(names - before.get(where, set())):
            yield f"{where} gained {name!r}, which it did not hold at {then.label}"


def _grants(policy: dict[str, Any]) -> dict[str, set[str]]:
    """Map each place the policy hands out an exemption or a permission to the names it holds."""
    grants = {"composition_roots": set(_strings(policy.get("composition_roots")))}
    # A role for each package would undo the rule that same-role peers are strangers.
    grants["roles"] = set(_table(policy.get("roles")))
    for table in _GRANT_TABLES:
        grants[table] = set(_strings(list(_table(policy.get(table)))))
    # Joined to the root's path, so restating a root deeper or shallower keeps its excludes comparable.
    grants["source_roots exclude"] = {
        f"{source_root['path']}/{pattern}"
        for source_root in _tables(policy.get("source_roots"))
        if isinstance(source_root.get("path"), str)
        for pattern in _strings(source_root.get("exclude"))
    }
    for name, role in _table(policy.get("roles")).items():
        grants[f"roles.{name}.allowed_dependencies"] = set(_strings(_table(role).get("allowed_dependencies")))
    for name, domain in _table(policy.get("domains")).items():
        grants[f"domains.{name!r}.pattern"] = set(_strings([_table(domain).get("pattern")]))
        grants[f"domains.{name!r}.allowed_dependencies"] = set(
            _strings(_table(domain).get("allowed_dependencies"))
        )
        # One set per domain, including empty sets: a new layer key must not escape the ratchet.
        grants[f"domains.{name!r}.allowed_contracts"] = {
            f"{layer} -> {root}"
            for layer, roots in _table(_table(domain).get("allowed_contracts")).items()
            for root in _strings(roots)
        }
    for name, pattern in _table(policy.get("patterns")).items():
        for key, layer in _table(_table(pattern).get("layers")).items():
            for field in ("allowed_dependencies", "allowed_roles"):
                grants[f"patterns.{name!r}.layers.{key!r}.{field}"] = set(_strings(_table(layer).get(field)))
    return grants


def _loosened_structure(
    then: _State, now: _State, modules: dict[str, SourceModule], ownership: Ownership
) -> Iterator[str]:
    """Hold what the policy says the code is: its roots, its packages, and their roles.

    The gates only compare packages, so redrawing the packages removes a finding
    as surely as an exemption does.
    """
    scanned = set(_source_roots(now.policy))
    for canonical, stated in sorted(_source_roots(then.policy).items()):
        if canonical not in scanned:
            yield f"source_roots scanned {stated} at {then.label} and no longer does"
    if then.policy.get("stdlib_only") is True and now.policy.get("stdlib_only") is not True:
        yield f"stdlib_only was on at {then.label} and is now off"
    standalone = set(_strings(now.policy.get("standalone_modules")))
    for name in sorted(set(_strings(then.policy.get("standalone_modules"))) - standalone):
        if name in modules:
            yield f"standalone_modules lost {name!r}, which it held at {then.label}"

    yield from _redrawn_packages(then, modules, ownership)


def _redrawn_packages(then: _State, modules: dict[str, SourceModule], ownership: Ownership) -> Iterator[str]:
    """Hold each package the commit declared: still declared, same role, same place, no wider."""
    declared = {package.root: package for package in ownership.packages}
    before = _packages(then.policy, modules)
    # A new extraction can import or be imported by a sibling. Hold every existing pair
    # by root, not by the editable package names used in allowed_dependencies.
    for source, target in sorted(ownership.internal_edges - _committed_edges(then.policy)):
        if source in before and target in before:
            yield f"internal package {source!r} gained dependency {target!r} since {then.label}"
    for root, entry in sorted(before.items()):
        # A package may go when its code goes.
        if root not in modules:
            continue
        package = declared.get(root)
        if package is None:
            yield (
                f"package root {root!r} was declared at {then.label} and is not now, "
                "so another package would absorb its modules"
            )
            continue
        yield from _reassigned(package, before, then.label)
        role = entry.get("role")
        # Inside one global package's tree no role gate applies, so dropping a role loosens too.
        if package.enclosing is None and package.role != role:
            was = "was internal" if role is None else f"had role {role!r}"
            yield f"package {root!r} {was} at {then.label} and now has role {package.role!r}"
        elif package.enclosing is not None and role is not None:
            yield f"package {root!r} had role {role!r} at {then.label} and is now internal"
        elif package.enclosing is not None and package.enclosing.root != _enclosing(root, before):
            # Its role and who may import it both come from where it is nested.
            yield (
                f"internal package {root!r} was nested in {_enclosing(root, before)!r} at {then.label} "
                f"and is now nested in {package.enclosing.root!r}"
            )
        if package.public_module and entry.get("public") is not True:
            yield f"package {root!r} was private at {then.label} and now exposes a public module"
        if package.include_descendants != (entry.get("include_descendants") is not False):
            change = "now owns" if package.include_descendants else "no longer owns"
            yield f"package {root!r} {change} its descendants, unlike at {then.label}"


def _reassigned(package: Package, before: dict[str, dict[str, Any]], label: str) -> Iterator[str]:
    """Hold the layer unit, including an assignment inherited by an unmarked internal."""
    root = package.root
    entry = before[root]
    while "domain" not in entry and "role" not in entry:
        parent = _enclosing(root, before)
        if parent is None:
            return
        root, entry = parent, before[parent]
    domain, layer = entry.get("domain"), entry.get("layer")
    if not isinstance(domain, str) or not isinstance(layer, str):
        return
    current = package.assignment
    if current is None or (current.root, current.domain, current.layer) != (root, domain, layer):
        yield f"package {package.root!r} no longer belongs to {root!r} in domain {domain!r}, layer {layer!r} as at {label}"
    elif root == package.root and current.contract and entry.get("contract") is not True:
        yield f"package {root!r} was not a domain contract at {label}"


def _committed_edges(policy: dict[str, Any]) -> set[tuple[str, str]]:
    """Resolve each grant using the names that were in force at that commit."""
    entries = _tables(policy.get("packages"))
    roots = {
        entry["name"]: entry["root"]
        for entry in entries
        if isinstance(entry.get("name"), str) and isinstance(entry.get("root"), str)
    }
    return {
        (entry["root"], roots[target])
        for entry in entries
        if isinstance(entry.get("root"), str)
        for target in _strings(entry.get("allowed_dependencies"))
        if target in roots
    }


def _enclosing(root: str, packages: dict[str, dict[str, Any]]) -> str | None:
    """Return the root of the nearest package above ``root`` that owned its descendants."""
    candidate = root.rpartition(".")[0]
    while candidate:
        if candidate in packages and packages[candidate].get("include_descendants") is not False:
            return candidate
        candidate = candidate.rpartition(".")[0]
    return None


def _source_roots(policy: dict[str, Any]) -> dict[tuple[str, str], str]:
    """Map each source root, reduced to the directory its module names start from, to how it was stated.

    ``src/app`` as ``app`` and ``src`` as a flat root give the files the same
    names, so restating one as the other is not a change.
    """
    roots = {}
    for entry in _tables(policy.get("source_roots")):
        path, module = entry.get("path"), entry.get("module")
        if not isinstance(path, str) or not isinstance(module, str):
            continue
        directories = [part for part in path.split("/") if part not in ("", ".")]
        names = [part for part in module.split(".") if part]
        while directories and names and directories[-1] == names[-1]:
            directories.pop()
            names.pop()
        roots["/".join(directories), ".".join(names)] = f"{path!r} as module {module!r}"
    return roots


def _packages(policy: dict[str, Any], modules: dict[str, SourceModule]) -> dict[str, dict[str, Any]]:
    """Map each package root to the policy entry that declared it.

    A family is expanded over today's tree: what matters is which of today's
    packages the committed policy would have declared.
    """
    packages: dict[str, dict[str, Any]] = {}
    for entry in _tables(policy.get("packages")):
        if isinstance(root := entry.get("root"), str):
            packages[root] = entry
    for family in _tables(policy.get("package_families")):
        pattern = family.get("root_pattern")
        if not isinstance(pattern, str) or not pattern.endswith(".*"):
            continue
        prefix = pattern.removesuffix(".*")
        for module in modules.values():
            if module.is_package and module.name.rpartition(".")[0] == prefix:
                packages.setdefault(module.name, family)
    return packages


def _loosened_budgets(then: _State, now: _State) -> Iterator[str]:
    for budget in _BUDGETS:
        before = _positive_int(then.policy.get(budget))
        after = _positive_int(now.policy.get(budget))
        if before is not None and (after is None or after > before):
            change = "is now unset" if after is None else f"rose to {after}"
            yield f"{budget} was {before} at {then.label} and {change}"


def _tightened_limit(then: _State, now: _State, budget: str) -> tuple[int, int] | None:
    """Return a budget's committed and current limit when both are set and it did not rise.

    A budget that was off at the commit recorded no debt to hold to, and a raised
    or removed one is already reported.
    """
    before = _positive_int(then.policy.get(budget))
    after = _positive_int(now.policy.get(budget))
    return None if before is None or after is None or after > before else (before, after)


def _grown_violations(then: _State, now: _State) -> Iterator[str]:
    before = _violations(then.baseline)
    for key, imports in sorted(_violations(now.baseline).items()):
        recorded = before.get(key)
        if recorded is None:
            yield f"violations entry {key!r} is new since {then.label}, with {imports.total()} import(s)"
            continue
        gained = sorted((imports - recorded).elements())
        if gained:
            yield (
                f"violations entry {key!r} recorded {recorded.total()} import(s) at {then.label} "
                f"and now records {imports.total()}, gaining {', '.join(gained)}"
            )


def _violations(baseline: dict[str, Any]) -> dict[tuple[str, ...], Counter[str]]:
    found: dict[tuple[str, ...], Counter[str]] = {}
    for entry in _tables(baseline.get("violations")):
        key = tuple(_strings([entry.get(field) for field in _VIOLATION_KEY]))
        if len(key) == len(_VIOLATION_KEY):
            found.setdefault(key, Counter()).update(_strings(entry.get("imports")))
    return found


def _grown_counts(then: _State, now: _State) -> Iterator[str]:
    for table, name_field, budget in _COUNTED:
        limits = _tightened_limit(then, now, budget)
        if limits is None:
            continue
        limit_before, limit_after = limits
        before = _counts(then.baseline, table, name_field, "count")
        for name, count in sorted(_counts(now.baseline, table, name_field, "count").items()):
            recorded = before.get(name)
            if recorded is None:
                # A lowered limit newly covers modules that were legal before, each within the old limit.
                if not (limit_after < limit_before and count <= limit_before):
                    yield f"{table} entry {name!r} is new since {then.label}, with count {count}"
            elif count > recorded:
                yield f"{table} entry {name!r} was {recorded} at {then.label} and rose to {count}"


def _grown_package_lines(
    then: _State, now: _State, modules: dict[str, SourceModule], ownership: Ownership
) -> Iterator[str]:
    """Hold the total of all ceilings, not each one.

    Renaming or splitting an oversized package stays possible: its debt moves
    with the code. Each ceiling is rounded up to a step, so a split may add one
    step for each entry it adds. A package that shrank under the limit passes on
    only the room it gave up, not the lines it still holds.
    """
    limits = _tightened_limit(then, now, "package_max_lines")
    if limits is None:
        return
    limit_before, limit_after = limits
    before = _counts(then.baseline, "package_lines", "package", "lines")
    ceilings = _counts(now.baseline, "package_lines", "package", "lines")
    # A lowered limit newly covers packages that were legal before, each no larger than the old limit.
    newly_covered = [
        ceiling
        for package, ceiling in ceilings.items()
        if package not in before and limit_after < limit_before and ceiling <= ceiling_for(limit_before)
    ]
    shrunk = [package for package in before if package not in ceilings and package in modules]
    kept = package_lines(modules, ownership) if shrunk else {}
    # Signed, so merging the parts back gives the step up again.
    added = len(ceilings) - len(newly_covered) - len(before)
    allowed = (
        sum(before.values())
        - sum(kept[package] for package in shrunk)
        + sum(newly_covered)
        + added * CEILING_STEP
    )
    total = sum(ceilings.values())
    if total > allowed:
        yield (
            f"package-line ceilings total {total}, above the {allowed} allowed by {then.label}; "
            "ceilings may move between packages but their total only goes down"
        )


def _counts(baseline: dict[str, Any], table: str, name_field: str, count_field: str) -> dict[str, int]:
    return {
        entry[name_field]: count
        for entry in _tables(baseline.get(table))
        if isinstance(entry.get(name_field), str) and (count := _positive_int(entry.get(count_field)))
    }


def _positive_int(value: object) -> int | None:
    return value if type(value) is int and value > 0 else None


def _strings(value: object) -> list[str]:
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []


def _table(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _tables(value: object) -> list[dict[str, Any]]:
    return [entry for entry in value if isinstance(entry, dict)] if isinstance(value, list) else []
