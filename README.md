# architecture-boundaries

A commit gate that keeps coding agents from tangling a Python codebase.

## Objectives

Agents write code faster than anyone reviews its structure. Left alone, they import
whatever is nearest, and a codebase becomes one mass that can only be changed as a
whole. This tool exists to prevent that, with two goals:

1. **Force packages to talk through small, declared APIs.** No reaching into another
   package's internals, by any route.
2. **Keep every package replaceable.** A package should be something you can delete
   and rewrite behind its API without touching the rest of the repository.

Constraint is the point. Where a rule could be an option, it is a rule. Where code
could be exempted line by line, it cannot. The checker prefers rejecting unusual
code to guessing what it does: an agent that hits a finding should restructure the
code, not find a spelling the checker misses.

## How it works

Every module has one owning package and every package has one role, declared in
`architecture.toml`. Every cross-package import must pass two independent gates: the
target is the package's public module, and the dependency direction is allowed.
Roles govern imports between global packages. A package too large for one API
is partitioned into internal packages, each behind its own API and hidden from
the rest of the repository. These packages declare dependencies on their siblings.
[Layer patterns](#layer-patterns) can further restrict those imports across
many domains without prescribing a directory layout. Budgets cap how wide
each API and how large each package may grow.

Requires Python 3.11+ and Git. No third-party runtime dependencies.

## Use it

Add the hook to `prek.toml`, pinned to a release tag:

```toml
[[repos]]
repo = "https://github.com/crypdick/architecture-boundaries"
rev = "v10.3.0"
hooks = [{id = "architecture-boundaries"}]
```

The hook runs whole-tree on every commit; it ignores filenames. Run it directly with:

```bash
uvx --from "git+https://github.com/crypdick/architecture-boundaries@v10.3.0" architecture-boundaries
```

`--root` selects the repository and defaults to the current directory. `--policy`
and `--baseline` take paths relative to `--root`, must stay inside it, and default
to `architecture.toml` and `architecture-baseline.toml`. `--base` names the Git ref
the checkout will land on and defaults to `origin/main`, or `main` when that does
not exist. Exit codes: 0 pass, 1 violations, 2 invalid configuration.

The checker compares against Git history, so CI needs it: a shallow clone that
cannot reach the base ref exits 2. In GitHub Actions, check out with
`fetch-depth: 0`.

Start from [examples/architecture.toml](examples/architecture.toml). Fix
classification errors first, then record reviewed debt in a baseline. No command
generates a baseline: every exception is written and justified by hand.

### Layer patterns

Keep `version = 10` and add a pattern when several domains should follow the
same import rules. Choose your own names. No directory names or layers are
built in. In 10.2, cross-domain imports need an exact grant per importing
layer. A 10.1 domain dependency alone no longer authorizes an import.

For example, two domains share a rule: an endpoint may call a service, but only
the service may import an unassigned storage adapter. In this excerpt, `app.core`
already owns both packages and its role permits imports from the `storage` role.

```toml
[patterns.request.layers.endpoint]
allowed_dependencies = ["service"]

[patterns.request.layers.service]
allowed_dependencies = []
allowed_roles = ["storage"]

[domains.orders]
pattern = "request"
allowed_dependencies = ["inventory"]
allowed_contracts = {service = ["app.core.stock"]}

[domains.inventory]
pattern = "request"

[[packages]]
name = "orders_http"
root = "app.core.orders_http"
public = true
allowed_dependencies = ["place_order"]
domain = "orders"
layer = "endpoint"

[[packages]]
name = "place_order"
root = "app.core.place_order"
public = true
allowed_dependencies = ["stock"]
domain = "orders"
layer = "service"

[[packages]]
name = "stock"
root = "app.core.stock"
public = true
allowed_dependencies = []
domain = "inventory"
layer = "service"
contract = true
```

`orders_http` can import `place_order.api`: both the sibling grant and the layer
rule allow it. Importing the storage adapter directly fails with
`architecture-pattern` even if the role allows it. Only the orders service
can take names from `app.core.stock.api`. Giving the endpoint a sibling grant
to stock would still leave that import forbidden.

### Upgrading from v9

Set `version = 10` in the policy and any baseline. Add `allowed_dependencies`
to every package without a role, including private ones. Start with `[]`. Review
each `architecture-internal-dependency` finding: move misplaced dependencies
or name the sibling whose API the importing branch needs. For example:

```toml
[[packages]]
name = "inbox"
root = "app.core.inbox"
public = true
allowed_dependencies = ["storage"]

[[packages]]
name = "storage"
root = "app.core.storage"
public = true
allowed_dependencies = []
```

If `app.core.inbox` contains another internal package, an import from there
to `app.core.storage.api` uses the same `inbox` → `storage` grant. The enclosing
`app.core` package itself can import either child's API without a grant.

#### Also upgrading from v8

Run the checker and review each
`architecture-unused-export` finding. Remove names that only the owning package
needs from `__all__`; the implementation can stay. For consumers outside the scan,
name the exact export and explain who uses it in the policy:

```toml
[external_exports]
"app.core.api.run" = "Console script entry point in pyproject.toml."
```

There is no unused-export baseline. The [ratchet](#ratchet) holds these grants
after adoption, so review them alongside the version change.

### Agent skill

The optional [split-packages skill](plugin/skills/split-packages/SKILL.md) helps
agents choose cohesive boundaries, untangle imports, and ratchet down package
budgets. Installing it does not install or upgrade the checker or its Git hook.

In Codex:

```sh
codex plugin marketplace add crypdick/architecture-boundaries
codex plugin add architecture-boundaries@architecture-boundaries
```

In Claude Code:

```text
/plugin marketplace add crypdick/architecture-boundaries
/plugin install architecture-boundaries@architecture-boundaries
```

Then ask your agent to use `architecture-boundaries:split-packages` to recommend
a cut or carry out an approved split. It uses the checker version pinned by the
repository you are refactoring.

## Opinions

These are rules, not options.

- **Every module is owned.** An unclassified module fails the check.
- **Every Python file is accounted for.** A file Git lists is either scanned under
  a source root or named in `unchecked` with a reason. Nothing is skipped silently.
- **One facade.** A public multi-module package exposes exactly `<package>.api`. A
  public single-module package exposes its root. Nobody picks the module.
- **Public modules declare their surface.** Every declared public module, facade
  or single-module root, assigns `__all__` exactly once, at top level, to a literal
  list or tuple of distinct strings. Extending, recomputing, or reading it
  elsewhere in the module fails.
- **Exported names are real, and are not modules.** A top-level statement of the
  public module must bind each name in `__all__`: an import, `def`, `class`, or
  assignment. A name bound to a scanned module or package fails, because one such
  name would hand callers every name in that file.
- **A public module never holds a module.** In a declared public module, a scanned
  module may appear only as the base of an attribute access, `module.name`.
  Storing, passing, or returning one fails, so no exported container, class, or
  function can carry a whole file out under one name.
- **`__all__` is the contract.** Another package may take only names a public
  module lists in `__all__`, whether by `from pkg.api import name` or by attribute
  access. Of the dunder names, only `__name__`, `__doc__`, `__file__`, `__all__`,
  and `__version__` are open. The owning package is exempt.
  Composition roots are exempt unless entering another domain's contract.
- **Every export has a consumer.** Another scanned package must take the name
  by `from` import or attribute access. Aliases, re-exports, type-only imports,
  internal packages and composition roots count. Importing the module alone
  does not. Neither do uses within the owning package or files in `unchecked`.
  A public module with no exports may declare `__all__ = []`.
- **No namespace reflection.** `__dict__`, `__globals__`, `__builtins__`,
  `__loader__`, or `__spec__` anywhere in an attribute chain rooted at an imported
  first-party name, or imported by name from a first-party module, fails in every
  scanned module, including the owning package and composition roots.
- **Public modules stay narrow.** `__all__` may hold at most `api_max_exports`
  names. The limit is required, and no package gets its own.
- **Packages stay small.** With `package_max_lines` set, a package may hold at most
  that many code lines. An oversized package gets a recorded ceiling.
- **Nobody picks a ceiling.** It is the package's line count rounded up to the
  next multiple of 500. A hand-picked ceiling ends up at the exact count, where a
  three-line bug fix fails the check.
- **No star imports.** `from x import *` fails in every scanned module, whatever
  it imports from.
- **Same-role peers are strangers.** Global packages of one role may not import each
  other. A role cannot list itself in `allowed_dependencies`; peers that must
  share code move it into a role both may depend on.
- **Big packages nest.** A package declared without a role is internal to the
  package its root sits in, its enclosing package, and takes the role of its
  anchor: the nearest enclosing package that has a role. Its public module may be
  imported by its enclosing package and by packages nested in that package at any
  depth, and by nobody else. So a package sees one level down: not what its
  internal packages nest in turn.
- **Roles gate only between anchors.** Role restrictions, including the
  same-role rule, apply when importer and target have different anchors.
- **Siblings declare their dependencies.** Under one anchor, an import between
  branches needs an explicit grant at the first point where the branches
  diverge. The grant is directed, not transitive. Unused grants and cycles in
  the declared graph fail. No baseline or composition root bypasses this rule.
- **Patterns only narrow permissions.** A pattern violation cannot be baselined.
  Composition roots and type-only imports follow the same pattern rules.
- **Nothing imports upward.** A package may not import any module of a package it
  is nested in, facade included. Shared code moves into a sibling internal
  package. No baseline records one, and composition roots are not exempt.
- **Internal packages are directories.** A single file cannot be one.
- **`TYPE_CHECKING` imports count.** Both gates apply; the kind only labels the finding.
- **Attribute access is an import.** `import app.core.api` then `app.core.internal.x`
  depends on `app.core.internal`: both gates apply, as kind `attribute-access`.
- **Roles form a DAG.** Cycles in the role graph fail.
- **Packages form a DAG.** Actual import cycles between packages fail, including
  type-checking and composition-root edges. No baseline records one. An import
  counts where its two ends part: between their anchors, or between the two
  packages nested directly in the deepest package holding both. So an internal
  package's imports are also those of every package it is nested in.
- **Composition roots are exact, private, and used.** Only they bypass visibility,
  role restrictions and the `__all__` contract. A root cannot be a public
  module. Only another root may import one, even inside its own package, so
  exempt imports cannot be passed back out. A root whose imports would all pass
  without the exemption fails as stale.
- **Unreadable loader targets need registration.** A recognized loader call whose
  target is not an absolute string literal fails unless its module is listed in
  `dynamic_loading`. A literal target is an import like any other.
- **The import path is left alone.** Any use of `sys.path`, `sys.meta_path`, or
  `sys.path_hooks` in a scanned module fails unless the module is listed in
  `dynamic_loading`: a changed path gives first-party code a second import name
  that no gate checks.
- **Debt shrinks.** Baseline entries are exact, carry a reason, and fail when stale.
- **Nothing loosens.** The policy and the baseline may not grant more than Git
  history already holds. Editing them is not a way past a finding.
- **The map is held too.** Source roots, declared packages, each package's role,
  and the set of roles are fixed by history. Redrawing the packages removes a
  finding as surely as an exemption does, so it is not allowed either.
- **One name for scanned code.** A symlink to scanned code fails, and so does a
  scanned module importing a file listed in `unchecked`.
- **History is required.** With commits but no reachable base ref, the check fails
  rather than skip the comparison.
- **No line suppressions.** Exceptions live in the policy or the baseline.

## Policy schema

Unknown fields, malformed types, duplicate list entries, and stale declarations fail.

- `version`: integer equal to the checker's major version, `10` for release 10.x.
  Any other value fails. Upgrading to a new major means reviewing its release
  notes and setting the number by hand; see [Ratchet](#ratchet).
- `source_roots`: nonempty array of `{path, module, exclude?}`. Paths are exact
  repository-relative directories. `module` is a dotted prefix, or `""` for a flat
  root. Each root must discover at least one source. `exclude` holds exact relative
  paths or subtrees ending `/**`, not general globs. Git supplies tracked and
  non-ignored untracked Python files, so ignored build output is not scanned.
  Symlinked source is rejected. `exclude` only keeps a file out of its own root: a
  file another root discovers is scanned there, and a file no root discovers needs
  an `unchecked` entry.
- `unchecked`: optional table of Python files left unscanned. Keys are exact
  repository-relative paths or subtrees ending `/**`; values are nonempty reasons.
  Every `.py` file Git lists, tracked or untracked and not ignored, must be a
  module some source root discovers or match an entry. Each entry must match at
  least one file that no source root scans, or it is stale.
- `roles`: nonempty table. Each role has `allowed_dependencies`, an exact list of
  other role names, and optional `violation_guidance` shown when another role
  wrongly imports it. A role may not list itself.
- `packages`: array of `{name, root, public, role?, allowed_dependencies?, include_descendants?}`.
  Roots are unique exact modules. The deepest root owns a module's descendants
  unless `include_descendants = false`. `public` is a boolean: `true` exposes the
  one public module, which must exist and belong to the package, and `false`
  makes the package private. Omitting `role` declares an internal package. Its
  root must be a directory with `__init__.py`, and its enclosing package is the
  package that would own that root were the internal package not declared;
  having none fails. The enclosing package may itself be internal.
  A package must declare exactly one of `role` (global) or `allowed_dependencies`
  (internal). The latter is an exact list of other internal package **names**
  sharing the same immediate enclosing package. Do not list roots, role names,
  parents or children. Use `[]` for no sibling dependencies.
- `package_families`: optional array of `{name, root_pattern, role, public}`.
  The only wildcard is a one-level `namespace.*`, expanding real package
  directories. Empty families fail. A family's packages always have a role.
- `patterns.<name>.layers.<layer>`: each pattern defines a nonempty set of layers.
  Each layer requires `allowed_dependencies` (other layers in that pattern)
  and may list `allowed_roles` (roles of targets outside all domains, default
  `[]`). Layer graphs must be acyclic. A domain need not use every layer.
- `domains.<name>`: names a `pattern` and optionally lists other domains in
  `allowed_dependencies` (default `[]`). The domain graph must be acyclic.
  `allowed_contracts` maps a layer in this domain to a list of exact package
  **roots** in those dependencies. Each root must declare its own contract.
  Omitted layers get no grants. Name family members individually. Changing
  a package name cannot redirect a grant.
- Both `packages` and `package_families` accept `domain` and `layer` together.
  A public package with both may set `contract = true` (default false).
  Each explicit assignment starts a separate unit, one per family member.
  Nested internal packages inherit the enclosing unit unless they declare
  their own. Nested packages cannot change domains; a nested package with
  its own role must declare its assignment if its parent has one.

  | Import | Additional requirement |
  |---|---|
  | Within one unit, or neither package in a domain | None |
  | Distinct units of one domain | Direct layer edge. Same-layer peers cannot import each other. |
  | Domain to unassigned package | Target role in the importing layer's `allowed_roles` |
  | Between domains | Direct domain edge, importing layer's exact grant and target's public contract |
  | Unassigned package into a domain | Target's public contract |

  A contract exposes only the declaring package's public module and exported
  names, not its descendants. It does not make an internal package global.
  A facade cannot re-export a first-party binding across layer units, including
  through an unassigned intermediary. Define the operation locally or import
  the value directly from its owner. Private callers cannot pass a contract
  module itself as a value to get around its export list.
- `composition_roots`: optional exact module list. These modules bypass visibility,
  role restrictions and ordinary `__all__` checks, but not patterns, domain
  contracts, sibling grants, ownership, budgets, package
  cycles, upward imports, or the reflection rule. None may be a public module, only
  another root may import one, and each must make at least one import that needs
  the exemption.
- `default_violation_guidance`: optional remediation text for direction findings.
- `root_module_max_inbound_importers`: optional positive integer. Limits distinct
  importing modules for each non-package `.py` directly inside a source root.
  Omitting it disables the budget.
- `file_overrides`: optional table keyed by exact repository-relative path. Each
  entry holds `allow_unbounded_inbound_imports = true` and a nonempty `reason`.
  Overrides need the budget enabled and never relax outbound rules.
- `api_max_exports`: required positive integer. Limits the length of `__all__` in
  every declared public module.
- `external_exports`: optional table mapping each fully qualified export name
  to a nonempty reason identifying its unscanned consumer, such as a plugin
  loader or downstream library. Quote the dotted key. No wildcards. An entry
  fails if the name is no longer exported or another scanned package takes it.
  These names still count toward `api_max_exports`.
- `package_max_lines`: optional integer, at least 500. Limits the code lines in the
  modules each package owns; a nested package with its own declaration counts
  separately. A code line is any line that is neither blank nor only a comment, so
  docstrings count. A line holding several statements counts once for each, so
  joining statements with `;` saves nothing. Omitting the field disables the budget.
- `standalone_modules`: optional exact module list. These may import only the
  standard library: no first-party siblings, no third-party packages.
- `stdlib_only`: optional boolean, default false. Every scanned module may import
  only the standard library or first-party modules.
- `dynamic_loading`: optional module-to-reason table. Permits a module's loader
  calls whose target is not an absolute string literal, its uses of the import path,
  and, under the standalone and stdlib-only constraints, its loader calls of any
  kind. An entry for a module with none of these fails.

## Baseline

Each rule is recorded separately; one import breaking two rules needs two
entries. `rule` is `visibility`, `direction`, or `composition`, the last for a
module that is not a composition root importing one. `imports` is an exact
multiset: repeat a target for repeated occurrences. New targets, growth, and
stale or reduced entries fail. Changing either role invalidates the entry. An
internal package is recorded under its anchor's role.

```toml
version = 10 # the checker's major version, as in the policy

[[violations]]
importer = "app.adapter.api"
importer_role = "adapter"
target_role = "core"
rule = "visibility" # or "direction", "composition"
kind = "runtime-import" # or "type-checking-import", "attribute-access"
count = 1
imports = ["app.core.implementation"]
reason = "Move this caller to the core facade with its package migration."

[[root_module_inbound_imports]]
path = "src/app/shared.py"
count = 12
reason = "Move shared consumers into their owning packages."

[[api_exports]]
module = "app.core.api"
count = 64
reason = "Split the scheduling names into their own package."

[[package_lines]]
package = "app.core"
lines = 6500
reason = "Extract the scheduler into its own package."
```

Importer and export entries record the exact current count of one over-budget
module. Growth fails; a lower count or a module back under its limit makes the
entry stale.

A `package_lines` entry is a ceiling, not an exact count, because line counts move
with every commit. Its value is fixed: the package's code lines rounded up to the
next multiple of 500, so a package of 6,200 lines records 6,500. That leaves room
for small changes and none for choosing a tighter or looser number. Growth past the
ceiling fails. A package that shrinks past a multiple of 500 makes the entry stale
until it is lowered to match, and one back under the limit makes it stale until it
is removed.

A missing baseline file means zero allowed debt.

## Ratchet

A check of the current tree alone is satisfied by editing the files that define
it. So the checker also reads `architecture.toml` and the baseline at two commits,
`HEAD` and the merge-base of `HEAD` and `--base`, and fails with
`architecture-ratchet` if the working tree is looser than either. The merge-base
is used, not the base tip, so a branch never fails for what the base tightened
after the branch forked. Relative to each commit:

- No source root may disappear or name its modules differently. Restating a root
  one level up or down, such as `src/app` as `app` and `src` as a flat root, is
  not a change.
- A package declared at the commit stays declared while its root module exists,
  keeps its role, stays private if it was private, and keeps `include_descendants`
  as it was. Packages in a `package_families` entry are held the same way.
- A package with a role may not become internal, and an internal package may not
  gain a role or change the package it is nested in. Inside one global package no
  role gate applies, so nesting an existing package loosens as surely as widening
  it does. New internal packages are carved, not converted.
- `roles` may not gain a role.
- `stdlib_only` may not be turned off, and `standalone_modules` may not lose a
  module that still exists.
- `composition_roots` may not gain a module.
- `file_overrides`, `dynamic_loading`, `external_exports`, and `unchecked` may not gain a key.
- No source root may gain an `exclude` pattern.
- `api_max_exports` may not rise. `root_module_max_inbound_importers` and
  `package_max_lines` may not rise or be removed.
- A role that existed at the commit may not gain an `allowed_dependencies` entry.
- Existing domains keep their pattern. Domain and layer dependency lists and
  layer role grants may only shrink. The same holds for each domain's set
  of (layer, contract root) pairs. Packages can adopt a pattern, but once
  assigned, each root keeps its unit, domain and layer, including inherited
  assignments. A non-contract in a domain cannot become a contract.
- Two existing internal packages may not gain a directed dependency between
  them. Each policy resolves its own names to package roots before comparison,
  so renaming a package cannot redirect a grant. A new package may declare
  dependencies on existing siblings and be named by them: extracting shared
  code needs both directions of change. Once both roots exist, their grants
  can only shrink.
- A `violations` entry may not gain an import, and no entry may appear.
- A `root_module_inbound_imports` or `api_exports` count may not rise, and no
  entry may appear.
- `package_lines` ceilings may not add up to more than they did. The total is
  held, not each ceiling, so renaming or splitting an oversized package passes:
  its debt moves with the code. Each part of a split rounds up on its own, so the
  total may rise by 500 for each entry the baseline gains, and must fall by 500
  for each it loses, so merging the parts back gains nothing. A package that
  shrinks under the limit passes on its ceiling less the lines it still holds, so
  trimming one package to the limit frees nothing for another.

Tightening is free: remove entries, lower counts, lower budgets. An optional budget
that was unset at the commit may be switched on with the debt it finds. A lowered budget
may add entries for what it newly covers, each no higher than the old limit.

Anything else that needs a new exception is a human decision: only a human
committing with `--no-verify` may loosen the policy or the baseline. That includes
a refactor that moves recorded debt to another key, such as renaming a module that
has a `violations` entry or changing a package's role.

New packages are free: carving a package out of another, or adding one with its
code, needs no permission. Deleting a package's code frees its declaration. New
roles are not free: a role for each package would undo the same-role rule, and a
package that needs partitioning nests internal packages instead.

A commit binds only when its policy carries the same `version` as the working
tree. A repository with no commits, a commit from before the policy first existed,
and a commit under another major version are not compared. A commit that deleted
the policy is not such a commit: once history holds the policy, a commit without
it fails the check, so the policy cannot be removed and restored looser. Adopting the checker, or a new major
version of it, is therefore one visible commit in which debt may be recorded
again; every commit after it is held.

If `HEAD` exists and the base ref does not, or the two share no commit in a
shallow clone, the check exits 2. Pass `--base`, or fetch full history.

## Limits

The checker parses source with `ast` and never executes it. It follows static,
relative, and re-exported imports, `TYPE_CHECKING` blocks, and loader calls with
string-literal targets, including aliases: `__import__(name)` with no other
argument, `importlib.import_module(name)`, a relative `import_module` whose
package is also a literal, and `pkgutil.resolve_name` in either its `pkg.mod:attr`
or dotted form. The file loaders in `importlib.util` and `importlib.machinery`
are recognized but never have a readable target. Import bindings are collected
across the whole file regardless of scope.

An attribute chain rooted at an import-bound name counts as a dependency on the
longest scanned module it spells, unless an import in the same file already
targets that module. Each such module counts once per access line. Because scope
is ignored, a local variable that rebinds an imported name is still treated as
the import.

It doesn't see `sys.modules[...]` lookups, `getattr` or `vars` on a module, modules
reached through an alias assigned from an import, loaders it does not recognize
(`importlib.__import__`, `runpy`, `exec`), a loader passed around rather than
called, subprocesses, or data-file access. The reflection rule matches its five
attributes only, on chains rooted at an imported first-party name: not on a call
result, a local alias, or `__closure__`, `__code__`, and `__wrapped__`.

The `__all__` contract covers `from` imports and attribute chains on a public
module, and only the first name after the module: what a caller reaches through an
exported object is not followed. An exported name must be bound by a top-level
statement, so a name bound only inside `if`, `try`, or a function fails. Names
added through a module `__getattr__` are not seen. The consumer check uses
these same static references, including attributes on literal loader calls.
It does not prove an imported name is ever used at runtime.

A module value is an import-bound name, an attribute chain from one, or a literal
loader call, used as anything but the base of an attribute access; an import in a
class body that binds a module; or a bare call of `globals()`, `locals()`, or
`vars()`, whose result holds every module its scope imported. Public modules cannot
hold any such value. Private modules cannot hold a scanned module from a
different layer unit (including crossing into or out of a domain). The
namespace-call restriction applies only to public modules.

The origin check follows top-level imports, simple aliases and literal loaders
through private helpers. A known foreign class or function cannot be exposed
as a reference to one of its declared methods, in a literal
list, tuple, set or dictionary, as a class attribute, as a public
instance field assigned directly in `__init__`, or by returning that reference.
Return checks follow simple local assignments, conditional expressions and
individual control-flow branches, not binding changes across branches. They
also check values passed to `dict`, `types.SimpleNamespace`, `functools.partial`
and scanned dataclasses with public fields or base classes. Ordinary calls
can consume callbacks without exposing them. At those same sites a contract cannot
expose a direct construction of a class from another assigned, non-contract
unit or inherit from such a class, including through a generic base. Calling operations and constructing public result types remain legal.
The checker does not infer arbitrary data flow, mutations or factory results. Test
the authority of injected objects and returned data separately.

Files listed in `unchecked` are not parsed at all. A scanned module importing one
is caught only when the import spells its path from the repository top. A
registered `dynamic_loading` module may load anything.

The checker reads the working tree, not the index. Run it from a hook runner that
stashes unstaged changes, as prek and pre-commit do, or a commit can record a
policy the check never read.

The import path is matched by name, through any import alias and through another
module's `sys` attribute, as in `os.sys.path`. The checker doesn't see
`getattr(sys, "path")`, `vars(sys)["path"]`, `sys.__dict__["path"]`, `sys` under a
local alias, `site.addsitedir`, a `.pth` file, or `PYTHONPATH`, each of which also
gives first-party code another import name.

A package carved out of another may declare any existing role, which changes
which roles its modules may import; the ratchet does not hold it.

Nothing tells a sensible partition from a mechanical one. Moving `part.py` to
`part/__init__.py` keeps its import name and makes it a directory, so one internal
package per file passes the line budget wherever the files form no cycle, declare
their dependencies and `__all__`, and import nothing from the package they are nested in.

## Develop

```bash
uv sync
uv run python -m unittest
uvx prek run --all-files
```

Tests run the installed CLI against temporary Git repositories. Release by
bumping `version` in `pyproject.toml` and pushing a matching `vX.Y.Z` tag. A major
release also sets `version` in `architecture.toml`, `examples/architecture.toml`,
and the examples in this file to the new major.
