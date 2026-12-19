"""Read each module's imports from its syntax tree, without executing it."""

from __future__ import annotations

import ast
import importlib.util
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from .diagnostics import Diagnostic

if TYPE_CHECKING:
    from .discovery import SourceModule

ImportKind = Literal["runtime-import", "type-checking-import"]

_LITERAL_LOADERS = frozenset({"__import__", "builtins.__import__", "importlib.import_module"})
_LOADERS = _LITERAL_LOADERS | {
    "importlib.util.spec_from_file_location",
    "importlib.machinery.SourceFileLoader",
    "importlib.machinery.SourcelessFileLoader",
    "importlib.machinery.ExtensionFileLoader",
}


@dataclass(frozen=True)
class Statement:
    """An import statement as written; relative targets keep their leading dots."""

    line: int
    target: str


@dataclass(frozen=True)
class LoaderCall:
    line: int
    loader: str


@dataclass(frozen=True)
class FirstPartyImport:
    """An absolute first-party target reached statically or through a literal loader call."""

    line: int
    target: str
    kind: ImportKind


@dataclass(frozen=True)
class ModuleImports:
    statements: tuple[Statement, ...]
    loader_calls: tuple[LoaderCall, ...]
    first_party: tuple[FirstPartyImport, ...]


def scan_imports(modules: dict[str, SourceModule]) -> tuple[dict[str, ModuleImports], list[Diagnostic]]:
    importable = frozenset(_with_parents(modules))
    first_party_roots = frozenset(name.partition(".")[0] for name in modules)
    scanned: dict[str, ModuleImports] = {}
    diagnostics: list[Diagnostic] = []
    for module in modules.values():
        try:
            tree = ast.parse(module.path.read_text(encoding="utf-8"), filename=str(module.path))
        except (SyntaxError, ValueError) as exc:
            diagnostics.append(Diagnostic(module.path.as_posix(), 0, "architecture-parse", str(exc)))
            continue
        visitor = _ImportVisitor(module, importable, first_party_roots, _bindings(tree))
        visitor.visit(tree)
        scanned[module.name] = ModuleImports(
            tuple(visitor.statements), tuple(visitor.loader_calls), tuple(visitor.first_party)
        )
    return scanned, diagnostics


def _with_parents(names: dict[str, SourceModule]) -> set[str]:
    """Add every dotted parent, so namespace packages without ``__init__.py`` are importable."""
    importable: set[str] = set()
    for name in names:
        parts = name.split(".")
        importable.update(".".join(parts[:end]) for end in range(1, len(parts) + 1))
    return importable


def _bindings(tree: ast.AST) -> dict[str, set[str]]:
    """Map each local name to the dotted names any import in the file binds it to.

    Statement order, scope, and rebinding are ignored: a loader stays recognized
    however it was imported or aliased.
    """
    bindings: dict[str, set[str]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.partition(".")[0]
                bindings.setdefault(alias.asname or top, set()).add(alias.name if alias.asname else top)
        elif isinstance(node, ast.ImportFrom):
            module = "." * node.level + (node.module or "")
            for alias in node.names:
                bindings.setdefault(alias.asname or alias.name, set()).add(f"{module}.{alias.name}")
    return bindings


def _dotted_names(node: ast.expr, bindings: dict[str, set[str]]) -> set[str]:
    if isinstance(node, ast.Name):
        return bindings.get(node.id, {node.id})
    if isinstance(node, ast.Attribute):
        return {f"{name}.{node.attr}" for name in _dotted_names(node.value, bindings)}
    return set()


def _is_type_checking(test: ast.expr) -> bool:
    return (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (
        isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"
    )


class _ImportVisitor(ast.NodeVisitor):
    def __init__(
        self,
        module: SourceModule,
        importable: frozenset[str],
        first_party_roots: frozenset[str],
        bindings: dict[str, set[str]],
    ) -> None:
        self._module = module
        self._importable = importable
        self._first_party_roots = first_party_roots
        self._bindings = bindings
        self._kind: ImportKind = "runtime-import"
        self.statements: list[Statement] = []
        self.loader_calls: list[LoaderCall] = []
        self.first_party: list[FirstPartyImport] = []

    def _add(self, target: str, line: int) -> None:
        if target.partition(".")[0] in self._first_party_roots:
            self.first_party.append(FirstPartyImport(line, target, self._kind))

    def visit_If(self, node: ast.If) -> None:
        if not _is_type_checking(node.test):
            self.generic_visit(node)
            return
        outer = self._kind
        self._kind = "type-checking-import"
        for statement in node.body:
            self.visit(statement)
        self._kind = outer
        for statement in node.orelse:
            self.visit(statement)

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            self.statements.append(Statement(node.lineno, alias.name))
            self._add(alias.name, node.lineno)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        self.statements.append(Statement(node.lineno, "." * node.level + (node.module or "")))
        base = self._absolute_base(node)
        if base is None:
            return
        # A name that is itself a module is a dependency on that module; anything
        # else is a symbol, which depends on the module it is imported from.
        targets = set()
        for alias in node.names:
            submodule = f"{base}.{alias.name}"
            targets.add(submodule if alias.name != "*" and submodule in self._importable else base)
        for target in sorted(targets):
            self._add(target, node.lineno)

    def _absolute_base(self, node: ast.ImportFrom) -> str | None:
        if node.level == 0:
            return node.module
        package = self._module.name if self._module.is_package else self._module.name.rpartition(".")[0]
        try:
            return importlib.util.resolve_name("." * node.level + (node.module or ""), package)
        except ImportError:
            return None

    def visit_Call(self, node: ast.Call) -> None:
        loaders = _dotted_names(node.func, self._bindings) & _LOADERS
        self.loader_calls.extend(LoaderCall(node.lineno, loader) for loader in sorted(loaders))
        if loaders & _LITERAL_LOADERS:
            name = (
                node.args[0] if node.args else next((k.value for k in node.keywords if k.arg == "name"), None)
            )
            if isinstance(name, ast.Constant) and isinstance(name.value, str):
                self._add(name.value, node.lineno)
        self.generic_visit(node)
