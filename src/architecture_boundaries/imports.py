"""Read each module's imports from its syntax tree, without executing it."""

from __future__ import annotations

import ast
import importlib.util
import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from .diagnostics import Diagnostic

if TYPE_CHECKING:
    from collections.abc import Iterator

    from .discovery import SourceModule


@dataclass(frozen=True)
class RecordFields:
    """Only a known record constructor exposes its arguments, not an arbitrary call."""

    constructor: str
    values: tuple[Exposure, ...]


Exposure = tuple[str, Literal["reference", "call", "base"]] | RecordFields
ImportKind = Literal["runtime-import", "type-checking-import", "attribute-access"]

_LITERAL_LOADERS = frozenset(
    {"__import__", "builtins.__import__", "importlib.import_module", "pkgutil.resolve_name"}
)
_LOADERS = _LITERAL_LOADERS | {
    "importlib.util.spec_from_file_location",
    "importlib.machinery.SourceFileLoader",
    "importlib.machinery.SourcelessFileLoader",
    "importlib.machinery.ExtensionFileLoader",
}
# Each hands back a namespace holding every name its owner never exported, or a way to load one.
_REFLECTION = frozenset({"__dict__", "__globals__", "__builtins__", "__loader__", "__spec__"})
# Each decides what an import name loads, so changing one gives first-party code a second name.
IMPORT_PATHS = frozenset({"sys.path", "sys.meta_path", "sys.path_hooks"})
# Called bare, each returns a namespace that holds whatever modules the scope imported.
_NAMESPACES = frozenset({"globals", "locals", "vars"})


@dataclass(frozen=True)
class Statement:
    """An import statement as written; relative targets keep their leading dots."""

    line: int
    target: str
    star: bool = False


@dataclass(frozen=True)
class LoaderCall:
    line: int
    loader: str
    known: bool
    """Whether the call spells its target as an absolute string literal the gates can check."""


@dataclass(frozen=True)
class FirstPartyImport:
    """An absolute first-party target reached by an import statement, a literal loader call, or an
    attribute chain into a module the file never imports.
    """

    line: int
    target: str
    kind: ImportKind


@dataclass(frozen=True, order=True)
class SymbolUse:
    """A name taken from a scanned module, by ``from`` import or by attribute access."""

    line: int
    module: str
    name: str


@dataclass(frozen=True)
class ModuleImports:
    statements: tuple[Statement, ...]
    loader_calls: tuple[LoaderCall, ...]
    first_party: tuple[FirstPartyImport, ...]
    symbol_uses: tuple[SymbolUse, ...]
    module_values: tuple[tuple[int, str], ...]
    """Line and module of each scanned module used as a value, not as the base of an attribute."""
    bindings: dict[str, Binding]


@dataclass(frozen=True)
class Binding:
    """Origin of an alias and references exposed by a literal or local definition."""

    alias: str | None = None
    definition: Literal["class", "function"] | None = None
    record: bool = False
    methods: frozenset[str] = frozenset()
    references: tuple[Exposure, ...] = ()


def scan_imports(modules: dict[str, SourceModule]) -> tuple[dict[str, ModuleImports], list[Diagnostic]]:
    importable = frozenset(importable_names(modules))
    first_party_roots = frozenset(name.partition(".")[0] for name in modules)
    scanned: dict[str, ModuleImports] = {}
    diagnostics: list[Diagnostic] = []
    for module in modules.values():
        try:
            tree = ast.parse(module.path.read_text(encoding="utf-8"), filename=str(module.path))
        except (SyntaxError, ValueError) as exc:
            diagnostics.append(Diagnostic(module.path.as_posix(), 0, "architecture-parse", str(exc)))
            continue
        visitor = _ImportVisitor(module, modules, importable, first_party_roots, _bindings(tree, module))
        visitor.visit(tree)
        diagnostics.extend(
            Diagnostic(
                module.path.as_posix(),
                line,
                "architecture-reflection",
                f"{attribute} on an imported first-party name reads past every declared surface "
                "-- use the names the owning module exports",
            )
            for line, attribute in sorted(visitor.reflections)
        )
        # An import anywhere in the file covers every attribute use of its target, so
        # repeated uses of an imported module never inflate baseline counts.
        imported = {item.target for item in visitor.first_party}
        reached = [
            FirstPartyImport(line, target, "attribute-access")
            for line, target in sorted(visitor.reached)
            if target not in imported
        ]
        scanned[module.name] = ModuleImports(
            tuple(visitor.statements),
            tuple(visitor.loader_calls),
            (*visitor.first_party, *reached),
            tuple(sorted(SymbolUse(*use) for use in visitor.symbol_uses)),
            tuple(sorted(visitor.module_values)),
            _top_level_bindings(tree, module),
        )
    return scanned, diagnostics


def importable_names(names: dict[str, SourceModule]) -> set[str]:
    """Add every dotted parent, so namespace packages without ``__init__.py`` are importable."""
    importable: set[str] = set()
    for name in names:
        parts = name.split(".")
        importable.update(".".join(parts[:end]) for end in range(1, len(parts) + 1))
    return importable


def absolute_base(node: ast.ImportFrom, module: SourceModule) -> str | None:
    if node.level == 0:
        return node.module
    package = module.name if module.is_package else module.name.rpartition(".")[0]
    try:
        return importlib.util.resolve_name("." * node.level + (node.module or ""), package)
    except ImportError:
        return None


def _reference(node: ast.expr | None, bound: dict[str, Binding], module: SourceModule) -> str | None:
    if isinstance(node, ast.Name):
        binding = bound.get(node.id)
        return (binding.alias if binding else None) or f"{module.name}.{node.id}"
    if isinstance(node, ast.Attribute) and (base := _reference(node.value, bound, module)):
        return f"{base}.{node.attr}"
    if isinstance(node, ast.Call):
        loader = _reference(node.func, bound, module)
        if isinstance(node.func, ast.Name) and node.func.id == "__import__":
            loader = "__import__"
        if loader in _LITERAL_LOADERS and (target := _literal_target(loader, node)):
            return target.partition(".")[0] if loader.endswith("__import__") else target.replace(":", ".")
    return None


def _references(
    value: ast.expr,
    bound: dict[str, Binding],
    module: SourceModule,
    shadowed: frozenset[str] = frozenset(),
) -> Iterator[Exposure]:
    """Track literal references separately from calls that might construct an instance."""
    if isinstance(value, ast.Name) and value.id in shadowed:
        yield from bound.get(value.id, Binding()).references
    elif isinstance(value, ast.IfExp):
        yield from _references(value.body, bound, module, shadowed)
        yield from _references(value.orelse, bound, module, shadowed)
    elif isinstance(value, ast.Tuple | ast.List | ast.Set):
        for item in value.elts:
            yield from _references(item, bound, module, shadowed)
    elif isinstance(value, ast.Dict):
        for entry in (*value.keys, *value.values):
            if entry:
                yield from _references(entry, bound, module, shadowed)
    elif isinstance(value, ast.Starred):
        yield from _references(value.value, bound, module, shadowed)
    elif (
        isinstance(value, ast.Call)
        and isinstance(value.func, ast.Name)
        and value.func.id in {"staticmethod", "classmethod"}
        and value.func.id not in bound
        and len(value.args) == 1
    ):
        yield from _references(value.args[0], bound, module, shadowed)
    elif (
        isinstance(value, ast.Attribute)
        and isinstance(value.value, ast.Call)
        and _reference(value.value, bound, module) is None
        and (owner := _reference(value.value.func, bound, module))
        and not any(isinstance(node, ast.Name) and node.id in shadowed for node in ast.walk(value.value.func))
    ):
        yield f"{owner}.{value.attr}", "reference"
    elif (ref := _reference(value, bound, module)) and not any(
        isinstance(node, ast.Name) and node.id in shadowed for node in ast.walk(value)
    ):
        yield ref, "reference"
    elif (
        isinstance(value, ast.Call)
        and (constructor := _reference(value.func, bound, module))
        and not any(isinstance(node, ast.Name) and node.id in shadowed for node in ast.walk(value.func))
    ):
        yield constructor, "call"
        yield from _fields(value, constructor, bound, module, shadowed)


def _fields(
    value: ast.Call,
    constructor: str,
    bound: dict[str, Binding],
    module: SourceModule,
    shadowed: frozenset[str],
) -> Iterator[Exposure]:
    args = [*value.args, *(keyword.value for keyword in value.keywords)]
    fields = tuple(ref for arg in args for ref in _references(arg, bound, module, shadowed))
    if constructor in {"types.SimpleNamespace", "functools.partial", "builtins.dict"} or (
        isinstance(value.func, ast.Name) and value.func.id == "dict" and "dict" not in bound
    ):
        yield from fields
    elif fields:
        yield RecordFields(constructor, fields)


def _assign(target: ast.expr, value: ast.expr, bound: dict[str, Binding], module: SourceModule) -> None:
    if isinstance(target, ast.Name):
        alias = _reference(value, bound, module)
        references = () if alias else tuple(_references(value, bound, module))
        bound[target.id] = Binding(alias, references=references)
    elif isinstance(target, ast.Tuple | ast.List):
        if (
            isinstance(value, ast.Tuple | ast.List)
            and len(target.elts) == len(value.elts)
            and not any(isinstance(entry, ast.Starred) for entry in (*target.elts, *value.elts))
        ):
            for left, right in zip(target.elts, value.elts, strict=True):
                _assign(left, right, bound, module)
        else:
            for node in ast.walk(target):
                if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                    bound[node.id] = Binding()


def _instance_fields(
    method: ast.FunctionDef | ast.AsyncFunctionDef, bound: dict[str, Binding], module: SourceModule
) -> Iterator[Exposure]:
    """A public attribute hands every caller the value assigned to the instance."""
    positional = method.args.posonlyargs + method.args.args
    if not positional:
        return
    args = frozenset(arg.arg for arg in ast.walk(method.args) if isinstance(arg, ast.arg))
    bound = {k: v for k, v in bound.items() if k not in args}
    for statement in method.body:
        if not isinstance(statement, ast.Assign | ast.AnnAssign) or statement.value is None:
            continue
        targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target]
        if any(
            isinstance(target, ast.Attribute)
            and not target.attr.startswith("_")
            and isinstance(target.value, ast.Name)
            and target.value.id == positional[0].arg
            for target in targets
        ):
            yield from _references(statement.value, bound, module, args)


def _exposed(
    definition: ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef,
    bound: dict[str, Binding],
    module: SourceModule,
) -> Iterator[Exposure]:
    if isinstance(definition, ast.ClassDef):
        for base in definition.bases:
            # Type arguments do not supply inherited operations.
            if name := _reference(base.value if isinstance(base, ast.Subscript) else base, bound, module):
                yield name, "base"
        namespace = bound.copy()
        for member in definition.body:
            if isinstance(member, ast.ImportFrom):
                package = absolute_base(member, module)
                for item in member.names:
                    local = item.asname or item.name
                    symbol = f"{package}.{item.name}"
                    namespace[local] = Binding(symbol)
                    if not local.startswith("_"):
                        yield symbol, "reference"
            elif isinstance(member, ast.Assign | ast.AnnAssign) and member.value is not None:
                yield from _references(member.value, namespace, module)
            elif isinstance(member, ast.FunctionDef | ast.AsyncFunctionDef):
                yield from _exposed(member, bound, module)
                if member.name == "__init__":
                    yield from _instance_fields(member, bound, module)
        return
    args = frozenset(arg.arg for arg in ast.walk(definition.args) if isinstance(arg, ast.arg))
    yield from _returned(definition.body, {k: v for k, v in bound.items() if k not in args}, module, args)


def _returned(
    body: list[ast.stmt], scope: dict[str, Binding], module: SourceModule, local: frozenset[str]
) -> Iterator[Exposure]:
    """Follow straight-line aliases and inspect returns inside control flow, not nested definitions."""
    for statement in body:
        if isinstance(statement, ast.Return):
            if statement.value:
                yield from _references(statement.value, scope, module, local)
            break
        if isinstance(statement, ast.Assign | ast.AnnAssign) and statement.value is not None:
            targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target]
            names = [target.id for target in targets if isinstance(target, ast.Name)]
            if names:
                refs = tuple(dict.fromkeys(_references(statement.value, scope, module, local)))
                for name in names:
                    scope[name] = Binding(references=refs)
                local = local.union(names)
        elif isinstance(statement, ast.ImportFrom):
            base = absolute_base(statement, module)
            for item in statement.names:
                name = item.asname or item.name
                scope[name] = Binding(f"{base}.{item.name}")
                local = local.difference({name})
        else:
            for block in _blocks(statement):
                yield from _returned(block, scope.copy(), module, local)


def _blocks(statement: ast.stmt) -> Iterator[list[ast.stmt]]:
    """Each suite gets its own copy of the straight-line bindings."""
    if isinstance(statement, ast.If | ast.For | ast.AsyncFor | ast.While | ast.Try | ast.TryStar):
        yield statement.body
        yield statement.orelse
        if isinstance(statement, ast.Try | ast.TryStar):
            yield statement.finalbody
            for handler in statement.handlers:
                yield handler.body
    elif isinstance(statement, ast.With | ast.AsyncWith):
        yield statement.body
    elif isinstance(statement, ast.Match):
        for case in statement.cases:
            yield case.body


def _public_record(node: ast.ClassDef, bound: dict[str, Binding], module: SourceModule) -> bool:
    """A dataclass with only private dependencies is not a public record."""
    return any(
        _reference(d.func if isinstance(d, ast.Call) else d, bound, module) == "dataclasses.dataclass"
        for d in node.decorator_list
    ) and (
        bool(node.bases)
        or any(
            isinstance(field, ast.AnnAssign)
            and isinstance(field.target, ast.Name)
            and not field.target.id.startswith("_")
            for field in node.body
        )
    )


def _top_level_bindings(tree: ast.Module, module: SourceModule) -> dict[str, Binding]:
    """Keep the direct origin of a facade symbol, including hops through a private module."""
    bound: dict[str, Binding] = {}

    for statement in tree.body:
        if isinstance(statement, ast.Import):
            for alias in statement.names:
                top = alias.name.partition(".")[0]
                bound[alias.asname or top] = Binding(alias.name if alias.asname else top)
        elif isinstance(statement, ast.ImportFrom):
            base = absolute_base(statement, module)
            for alias in statement.names:
                bound[alias.asname or alias.name] = Binding(f"{base}.{alias.name}")
        elif isinstance(statement, ast.Assign | ast.AnnAssign) and statement.value is not None:
            targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target]
            for target in targets:
                _assign(target, statement.value, bound, module)
        elif sys.version_info >= (3, 12) and isinstance(statement, ast.TypeAlias):
            bound[statement.name.id] = Binding()
        elif isinstance(statement, ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            bound[statement.name] = Binding(
                definition="class" if isinstance(statement, ast.ClassDef) else "function",
                record=isinstance(statement, ast.ClassDef) and _public_record(statement, bound, module),
                methods=frozenset(
                    member.name
                    for member in statement.body
                    if isinstance(statement, ast.ClassDef)
                    and isinstance(member, ast.FunctionDef | ast.AsyncFunctionDef)
                ),
                references=tuple(_exposed(statement, bound, module)),
            )
    return bound


def _bindings(tree: ast.AST, module: SourceModule) -> dict[str, set[str]]:
    """Map each local name to the absolute dotted names any import in the file binds it to.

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
            base = absolute_base(node, module)
            if base is None:
                continue
            for alias in node.names:
                bindings.setdefault(alias.asname or alias.name, set()).add(f"{base}.{alias.name}")
    return bindings


def _dotted_names(node: ast.expr, bindings: dict[str, set[str]], *, bound_only: bool = False) -> set[str]:
    """Resolve a name or attribute chain; an unbound root stands for itself unless ``bound_only``."""
    if isinstance(node, ast.Name):
        return bindings.get(node.id, set() if bound_only else {node.id})
    if isinstance(node, ast.Attribute):
        return {f"{name}.{node.attr}" for name in _dotted_names(node.value, bindings, bound_only=bound_only)}
    return set()


def _text(node: ast.expr | None) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _argument(call: ast.Call, position: int, keyword: str) -> ast.expr | None:
    if len(call.args) > position:
        return call.args[position]
    return next((item.value for item in call.keywords if item.arg == keyword), None)


def _literal_target(loader: str, call: ast.Call) -> str | None:
    """Return the absolute target a loader call spells out in string literals, if it does."""
    unpacked = any(isinstance(item, ast.Starred) for item in call.args) or any(
        item.arg is None for item in call.keywords
    )
    name = _text(_argument(call, 0, "name"))
    if loader not in _LITERAL_LOADERS or unpacked or not name:
        return None
    if loader == "importlib.import_module":
        if not name.startswith("."):
            return name
        package = _text(_argument(call, 1, "package"))
        try:
            return importlib.util.resolve_name(name, package) if package else None
        except ImportError:
            return None
    # Any further argument changes what loads: a fromlist imports submodules, a level makes the name relative.
    return name if len(call.args) + len(call.keywords) == 1 and not name.startswith(".") else None


def _is_type_checking(test: ast.expr) -> bool:
    return (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (
        isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"
    )


class _ImportVisitor(ast.NodeVisitor):
    def __init__(
        self,
        module: SourceModule,
        modules: dict[str, SourceModule],
        importable: frozenset[str],
        first_party_roots: frozenset[str],
        bindings: dict[str, set[str]],
    ) -> None:
        self._module = module
        self._modules = modules
        self._importable = importable
        self._first_party_roots = first_party_roots
        self._bindings = bindings
        self._kind: ImportKind = "runtime-import"
        self.statements: list[Statement] = []
        self.loader_calls: list[LoaderCall] = []
        self.first_party: list[FirstPartyImport] = []
        self.reached: set[tuple[int, str]] = set()
        """Line and module of each attribute chain that lands in a scanned module."""
        self.symbol_uses: set[tuple[int, str, str]] = set()
        """Line, module, and name of each symbol taken from a scanned module."""
        self.reflections: set[tuple[int, str]] = set()
        """Line and attribute of each namespace read through an imported first-party name."""
        self.module_values: set[tuple[int, str]] = set()
        """Line and dotted module name or namespace call used as a value."""
        self._in_class_body = False
        self._attribute_bases: dict[int, str] = {}
        """Attribute chain read from each call result, keyed by identity of the call."""

    def _add(self, target: str, line: int) -> None:
        if target.partition(".")[0] in self._first_party_roots:
            self.first_party.append(FirstPartyImport(line, target, self._kind))

    def _longest_module(self, name: str, line: int) -> str | None:
        """Return the longest scanned module ``name`` spells, recording the symbol taken from it."""
        parts = name.split(".")
        prefixes = (".".join(parts[:end]) for end in range(len(parts), 0, -1))
        module = next((prefix for prefix in prefixes if prefix in self._modules), None)
        if module is not None:
            depth = module.count(".") + 1
            if len(parts) > depth:
                self.symbol_uses.add((line, module, parts[depth]))
        return module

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

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        outer, self._in_class_body = self._in_class_body, True
        self.generic_visit(node)
        self._in_class_body = outer

    def _visit_function(self, node: ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda) -> None:
        outer, self._in_class_body = self._in_class_body, False
        self.generic_visit(node)
        self._in_class_body = outer

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._visit_function(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._visit_function(node)

    def visit_Lambda(self, node: ast.Lambda) -> None:
        self._visit_function(node)

    def _note_bound(self, line: int, name: str) -> None:
        # An import in a class body stores what it binds as an attribute of the class.
        if self._in_class_body and name in self._importable:
            self.module_values.add((line, name))

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            self.statements.append(Statement(node.lineno, alias.name))
            self._add(alias.name, node.lineno)
            self._note_bound(node.lineno, alias.name if alias.asname else alias.name.partition(".")[0])

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        star = any(alias.name == "*" for alias in node.names)
        self.statements.append(Statement(node.lineno, "." * node.level + (node.module or ""), star))
        base = absolute_base(node, self._module)
        if base is None:
            return
        # A name that is itself a module is a dependency on that module; anything
        # else is a symbol, which depends on the module it is imported from.
        targets = set()
        for alias in node.names:
            submodule = f"{base}.{alias.name}"
            self._note_bound(node.lineno, submodule)
            if alias.name in _REFLECTION and base.partition(".")[0] in self._first_party_roots:
                self.reflections.add((node.lineno, alias.name))
            if alias.name != "*" and submodule in self._importable:
                targets.add(submodule)
                continue
            targets.add(base)
            if alias.name != "*":
                self.symbol_uses.add((node.lineno, base, alias.name))
        for target in sorted(targets):
            self._add(target, node.lineno)

    def _note_value(self, node: ast.expr, *, base: bool) -> None:
        """Record a mention of the import path, and a scanned module unless it is an attribute ``base``."""
        bound = _dotted_names(node, self._bindings, bound_only=True)
        # Any use counts: an alias or a callee can change the path as well as a method call here.
        # A module that imports sys also exposes it, so os.sys.path is the same list.
        self.loader_calls.extend(
            LoaderCall(node.lineno, path, known=False)
            for path in sorted(IMPORT_PATHS)
            if path in _dotted_names(node, self._bindings) or any(name.endswith(f".{path}") for name in bound)
        )
        if not base:
            self.module_values.update((node.lineno, name) for name in bound & self._importable)

    def visit_Name(self, node: ast.Name) -> None:
        # Reached only for a name that is not the root of an attribute chain.
        self._note_value(node, base=not isinstance(node.ctx, ast.Load))

    def visit_Attribute(self, node: ast.Attribute) -> None:
        self._note_value(node, base=False)
        # Python exposes each imported submodule as an attribute of its parent, so a
        # chain from an imported name can read a module this file never imports.
        for name in _dotted_names(node, self._bindings, bound_only=True):
            module = self._longest_module(name, node.lineno)
            if module is not None:
                self.reached.add((node.lineno, module))
        # Only the whole chain names the module reached; its inner links name parents.
        attributes = []
        root: ast.expr = node
        while isinstance(root, ast.Attribute):
            attributes.append(root.attr)
            root = root.value
            self._note_value(root, base=True)
        if isinstance(root, ast.Name) and any(
            target.partition(".")[0] in self._first_party_roots for target in self._bindings.get(root.id, ())
        ):
            self.reflections.update((node.lineno, attribute) for attribute in set(attributes) & _REFLECTION)
        if isinstance(root, ast.Call):
            self._attribute_bases[id(root)] = ".".join(reversed(attributes))
        if not isinstance(root, ast.Name):
            self.visit(root)

    def visit_Call(self, node: ast.Call) -> None:
        if not node.args:
            self.module_values.update(
                (node.lineno, f"{name}()")
                for name in _dotted_names(node.func, self._bindings)
                if name.removeprefix("builtins.") in _NAMESPACES
            )
        for loader in sorted(_dotted_names(node.func, self._bindings) & _LOADERS):
            target = _literal_target(loader, node)
            self.loader_calls.append(LoaderCall(node.lineno, loader, target is not None))
            if target is None:
                continue
            # A literal loader call is a module value like an imported name is.
            returned = target.replace(":", ".")
            if chain := self._attribute_bases.get(id(node)):
                # Unlike import_module, a one-argument __import__ returns the top-level package.
                base = returned.partition(".")[0] if loader.endswith("__import__") else returned
                reached = self._longest_module(f"{base}.{chain}", node.lineno)
                if reached is not None:
                    self.reached.add((node.lineno, reached))
            elif returned in self._importable:
                self.module_values.add((node.lineno, returned))
            if loader == "pkgutil.resolve_name":
                # Both "pkg.mod:attr" and "pkg.mod.attr" import the longest module the name spells,
                # but the part before a colon must itself be a module.
                module = self._longest_module(target.replace(":", "."), node.lineno)
                written, colon, _ = target.partition(":")
                if module is not None and (not colon or len(module) >= len(written)):
                    target = module
                else:
                    target = written
            self._add(target, node.lineno)
        self.generic_visit(node)
