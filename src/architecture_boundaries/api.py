"""Public API and CLI for the architecture boundary checker."""

from __future__ import annotations

import argparse
from dataclasses import replace
from pathlib import Path

from .baseline import load_baseline, unrecorded_violations
from .boundaries import ancestor_imports, collect_dependencies, find_violations, stale_composition_roots
from .budgets import check_inbound_budgets
from .cycles import check_package_graph, policy_cycles
from .diagnostics import ConfigError, Diagnostic
from .discovery import check_aliases, check_unchecked, check_unchecked_imports, discover_modules
from .facades import check_api_widths, check_contracts, check_star_imports, read_facades
from .imports import scan_imports
from .ownership import resolve_ownership
from .patterns import check_patterns
from .policy import load_policy
from .ratchet import check_ratchet
from .sizes import check_package_sizes
from .standalone import check_import_limits

__all__ = ["ConfigError", "Diagnostic", "check_architecture", "main"]


def check_architecture(
    root: Path, policy_path: Path, baseline_path: Path, base: str | None = None
) -> list[Diagnostic]:
    """Return every finding for the repository at ``root``, sorted, with repository-relative paths.

    ``base`` is the Git ref the checkout will land on; ``None`` means ``origin/main``, else ``main``.

    Raises:
        ConfigError: The policy or baseline is malformed, the sources cannot be listed,
            or Git history cannot supply the commits the ratchet compares against.
        OSError: A required file cannot be read.
    """
    root = root.resolve()
    policy = load_policy(root, policy_path)
    modules = discover_modules(policy)
    ownership, diagnostics = resolve_ownership(policy, modules)
    diagnostics.extend(policy_cycles(policy))
    # Import checks assume every module has an owner, so policy findings are reported alone.
    if not diagnostics:
        baseline = load_baseline(baseline_path)
        imports, diagnostics = scan_imports(modules)
        diagnostics.extend(check_ratchet(root, policy_path, baseline_path, base, modules, ownership))
        diagnostics.extend(check_unchecked_imports(policy, modules, imports))
        diagnostics.extend(check_import_limits(policy, modules, imports))
        dependencies, unresolved = collect_dependencies(modules, imports, ownership)
        diagnostics.extend(unresolved)
        diagnostics.extend(check_package_graph(policy, ownership, dependencies))
        diagnostics.extend(check_patterns(policy, ownership, dependencies))
        diagnostics.extend(ancestor_imports(dependencies))
        diagnostics.extend(unrecorded_violations(find_violations(dependencies, policy), baseline, policy))
        diagnostics.extend(check_inbound_budgets(policy, modules, dependencies, baseline))
        diagnostics.extend(check_star_imports(modules, imports))
        exports, facade_findings = read_facades(modules, ownership, imports)
        diagnostics.extend(facade_findings)
        contract_findings, contract_exempt = check_contracts(policy, modules, ownership, imports, exports)
        diagnostics.extend(contract_findings)
        diagnostics.extend(stale_composition_roots(policy, imports, dependencies, contract_exempt))
        diagnostics.extend(check_api_widths(policy, modules, exports, baseline))
        diagnostics.extend(check_package_sizes(policy, modules, ownership, baseline))
    diagnostics.extend(check_unchecked(policy, modules))
    diagnostics.extend(check_aliases(policy, modules))
    return sorted({_relative_to(root, diagnostic) for diagnostic in diagnostics})


def _relative_to(root: Path, diagnostic: Diagnostic) -> Diagnostic:
    path = Path(diagnostic.path)
    return (
        replace(diagnostic, path=path.relative_to(root).as_posix())
        if path.is_relative_to(root)
        else diagnostic
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="architecture-boundaries", description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="repository to check")
    parser.add_argument("--policy", default="architecture.toml", help="policy path, relative to --root")
    parser.add_argument(
        "--baseline", default="architecture-baseline.toml", help="baseline path, relative to --root"
    )
    parser.add_argument(
        "--base",
        metavar="REF",
        help="Git ref this checkout will land on; default origin/main, else main",
    )
    args = parser.parse_args(argv)
    root = args.root.resolve()
    try:
        diagnostics = check_architecture(root, root / args.policy, root / args.baseline, args.base)
    except (ConfigError, OSError) as exc:
        print(f"architecture configuration error: {exc}")
        return 2
    for diagnostic in diagnostics:
        print(diagnostic.render())
    if diagnostics:
        print(f"\nFound {len(diagnostics)} architecture policy problem(s).")
        return 1
    return 0
