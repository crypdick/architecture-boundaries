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
from .sizes import CEILING_STEP, ceiling_for

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

_DEFAULT_BASES = ("origin/main", "main")
_HUMAN = "only a human committing with --no-verify may loosen it"
_GRANT_TABLES = ("file_overrides", "dynamic_loading", "unchecked")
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


def check_ratchet(root: Path, policy_path: Path, baseline_path: Path, base: str | None) -> list[Diagnostic]:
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
        # Adopting the tool, or a new major version of it, is the one event that may re-record debt.
        if then.policy.get("version") != now.policy["version"]:
            continue
        diagnostics.extend(
            Diagnostic(policy_path.as_posix(), 0, "architecture-ratchet", f"{message}; {_HUMAN}")
            for message in (*_loosened_grants(then, now), *_loosened_budgets(then, now))
        )
        diagnostics.extend(
            Diagnostic(baseline_path.as_posix(), 0, "architecture-ratchet", f"{message}; {_HUMAN}")
            for message in (
                *_grown_violations(then, now),
                *_grown_counts(then, now),
                *_grown_package_lines(then, now),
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
        # A role created since the commit had no dependencies there to compare with.
        if where.startswith("roles.") and where not in before:
            continue
        for name in sorted(names - before.get(where, set())):
            yield f"{where} gained {name!r}, which it did not hold at {then.label}"


def _grants(policy: dict[str, Any]) -> dict[str, set[str]]:
    """Map each place the policy hands out an exemption or a permission to the names it holds."""
    grants = {"composition_roots": set(_strings(policy.get("composition_roots")))}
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
    return grants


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


def _grown_package_lines(then: _State, now: _State) -> Iterator[str]:
    """Hold the total of all ceilings, not each one.

    Renaming or splitting an oversized package stays possible: its debt moves
    with the code. Each ceiling is rounded up to a step, so a split may add one
    step for each entry it adds.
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
    added = max(0, len(ceilings) - len(newly_covered) - len(before))
    allowed = sum(before.values()) + sum(newly_covered) + added * CEILING_STEP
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
