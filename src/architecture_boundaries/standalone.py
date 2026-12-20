"""Third-party and dynamic-loading limits: ``stdlib_only`` and ``standalone_modules``."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

from .diagnostics import Diagnostic
from .imports import IMPORT_PATHS

if TYPE_CHECKING:
    from .discovery import SourceModule
    from .imports import ModuleImports
    from .policy import Policy

_STDLIB = sys.stdlib_module_names


def check_import_limits(
    policy: Policy,
    modules: dict[str, SourceModule],
    imports: dict[str, ModuleImports],
) -> list[Diagnostic]:
    first_party = {name.partition(".")[0] for name in modules}
    # A standalone script runs with its own directory first on sys.path, so any
    # local file name can shadow the stdlib module it appears to import.
    shadowing = first_party | {module.path.stem for module in modules.values()}
    diagnostics: list[Diagnostic] = []
    for name, found in imports.items():
        path = modules[name].path.as_posix()
        standalone = name in policy.standalone_modules
        for statement in found.statements:
            top = statement.target.partition(".")[0]
            if standalone:
                # A relative import has an empty top-level name, so it is rejected too.
                allowed = top in _STDLIB and top not in shadowing
            elif policy.stdlib_only:
                allowed = statement.target.startswith(".") or top in _STDLIB or top in first_party
            else:
                allowed = True
            if not allowed:
                message = (
                    f"{statement.target!r} is not an independent stdlib import -- keep scripts standalone; "
                    "test public entry points through the CLI or approved loader"
                )
                diagnostics.append(Diagnostic(path, statement.line, "architecture-script", message))

        # A target the gates cannot read needs registration everywhere; the stdlib
        # constraints also cover what a readable target loads.
        strict = standalone or policy.stdlib_only
        unregistered = [call for call in found.loader_calls if strict or not call.known]
        if name in policy.dynamic_loading:
            if not unregistered:
                message = "module makes no loader call that needs it -- remove its dynamic_loading exception"
                diagnostics.append(Diagnostic(path, 0, "architecture-stale", message))
            continue
        for call in unregistered:
            message = (
                f"{call.loader} can give first-party code a second import name the gates do not check "
                "-- leave the import path alone; only modules registered in dynamic_loading may touch it"
                if call.loader in IMPORT_PATHS
                else f"{call.loader} loads code -- use static stdlib imports; "
                "only registered test harnesses may load scripts"
                if strict
                else f"{call.loader} is called with a target the checker cannot read -- use a static import "
                "or one absolute string literal; only modules registered in dynamic_loading may compute targets"
            )
            diagnostics.append(Diagnostic(path, call.line, "architecture-dynamic", message))
    return diagnostics
