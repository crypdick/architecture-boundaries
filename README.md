# architecture-boundaries

Checks first-party Python imports against a positive policy in `architecture.toml`.
Every module has one owning package, every package has one role, and every
cross-package import must pass two independent gates: the target is a declared
public module, and the importer's role may depend on the target's role.

Requires Python 3.11+ and Git. No third-party runtime dependencies.

## Use it

Add the hook to `prek.toml`, pinned to a release tag:

```toml
[[repos]]
repo = "https://github.com/crypdick/architecture-boundaries"
rev = "v3.0.0"
hooks = [{id = "architecture-boundaries"}]
```

The hook runs whole-tree on every commit; it ignores filenames. Run it directly with:

```bash
uvx --from "git+https://github.com/crypdick/architecture-boundaries@v3.0.0" architecture-boundaries
```

`--root` selects the repository and defaults to the current directory. `--policy`
and `--baseline` take paths relative to `--root` and default to `architecture.toml`
and `architecture-baseline.toml`. Exit codes: 0 pass, 1 violations, 2 invalid
configuration.

Start from [examples/architecture.toml](examples/architecture.toml). Fix
classification errors first, then record reviewed debt in a baseline. No command
generates a baseline: every exception is written and justified by hand.

## Opinions

These are rules, not options.

- **Every module is owned.** An unclassified module fails the check.
- **One facade.** A multi-module package with any public surface exposes exactly
  `<package>.api`. Single-module packages expose their root. An empty list means
  private-only.
- **Facades declare their surface.** Every `<package>.api` assigns `__all__` exactly
  once, at top level, to a literal list or tuple of distinct strings. Extending,
  recomputing, or reading it elsewhere in the module fails.
- **Facades stay narrow.** With `api_max_exports` set, `__all__` may hold at most
  that many names. No package gets its own limit.
- **No star imports.** `from x import *` fails in every scanned module, whatever
  it imports from.
- **Same-role peers are strangers.** Cross-package imports between packages of
  one role need that role listed in its own `allowed_dependencies`.
- **`TYPE_CHECKING` imports count.** Both gates apply; the kind only labels the finding.
- **Attribute access is an import.** `import app.core.api` then `app.core.internal.x`
  depends on `app.core.internal`: both gates apply, as kind `attribute-access`.
- **Roles form a DAG.** Cycles between distinct roles fail.
- **Composition roots are exact modules.** Only they bypass the two gates.
- **Debt shrinks.** Baseline entries are exact, carry a reason, and fail when stale.
- **No line suppressions.** Exceptions live in the policy or the baseline.

## Policy schema (version 2)

Unknown fields, malformed types, duplicate list entries, and stale declarations fail.

- `version`: integer `2`.
- `source_roots`: nonempty array of `{path, module, exclude?}`. Paths are exact
  repository-relative directories. `module` is a dotted prefix, or `""` for a flat
  root. Each root must discover at least one source. `exclude` holds exact relative
  paths or subtrees ending `/**`, not general globs. Git supplies tracked and
  non-ignored untracked Python files, so ignored build output is not scanned.
  Symlinked source is rejected.
- `roles`: nonempty table. Each role has `allowed_dependencies`, an exact list of
  role names, and optional `violation_guidance` shown when another role wrongly
  imports it.
- `packages`: array of `{name, root, role, public_modules, include_descendants?}`.
  Roots are unique exact modules. The deepest root owns a module's descendants
  unless `include_descendants = false`. Public modules must exist and belong to
  the package.
- `package_families`: optional array of `{name, root_pattern, role, public_modules}`.
  The only wildcard is a one-level `namespace.*`, expanding real package
  directories. Public templates may use `{root}`. Empty families fail.
- `composition_roots`: optional exact module list. These modules bypass visibility
  and direction, but not ownership, budgets, or package-cycle checks.
- `check_package_cycles`: optional boolean, default false. Rejects actual import
  cycles between packages, including type-checking and composition-root edges.
- `default_violation_guidance`: optional remediation text for direction findings.
- `root_module_max_inbound_importers`: optional positive integer. Limits distinct
  importing modules for each non-package `.py` directly inside a source root.
  Omitting it disables the budget.
- `file_overrides`: optional table keyed by exact repository-relative path. Each
  entry holds `allow_unbounded_inbound_imports = true` and a nonempty `reason`.
  Overrides need the budget enabled and never relax outbound rules.
- `api_max_exports`: optional positive integer. Limits the length of `__all__` in
  each package's public `<root>.api` module; a single-module package exposing its
  own root is not counted. Omitting the field disables the budget, not the
  `__all__` requirement.
- `standalone_modules`: optional exact module list. These may import only the
  standard library: no first-party siblings, no third-party packages.
- `stdlib_only`: optional boolean, default false. Every scanned module may import
  only the standard library or first-party modules.
- `dynamic_loading`: optional module-to-reason table. Permits recognized loader
  calls under the standalone and stdlib-only constraints. Unused entries fail.

## Baseline

Each gate is recorded separately; one import breaking both gates needs two
entries. `imports` is an exact multiset: repeat a target for repeated occurrences.
New targets, growth, and stale or reduced entries fail. Changing either role
invalidates the entry.

```toml
version = 2

[[violations]]
importer = "app.adapter.api"
importer_role = "adapter"
target_role = "core"
rule = "visibility" # or "direction"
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
```

Budget entries record the exact current count of one over-budget module. Growth
fails; a lower count or a module back under its limit makes the entry stale.

A missing baseline file means zero allowed debt. Review policy and baseline edits
in code review: a current-tree check cannot stop someone from widening both in
one commit.

## Limits

The checker parses source with `ast` and never executes it. It follows static,
relative, and re-exported imports, `TYPE_CHECKING` blocks, and string-literal
`__import__(...)` and `importlib.import_module(...)` calls, including aliases.
Import bindings are collected across the whole file regardless of scope.

An attribute chain rooted at an import-bound name counts as a dependency on the
longest scanned module it spells, unless an import in the same file already
targets that module. Each such module counts once per access line. Because scope
is ignored, a local variable that rebinds an imported name is still treated as
the import.

It doesn't see `sys.modules[...]` lookups, `getattr` with a computed name, modules
reached through an alias assigned from an import, computed dynamic targets,
reassigned callables, reflection, subprocesses, or data-file access. It checks
module surfaces, not which exported symbols an importer uses: a name a facade binds
but leaves out of `__all__` can still be imported. It does not check that the names
in `__all__` exist, and does not see names added through `globals()` or a module
`__getattr__`. Code outside the configured source roots is not checked.

## Develop

```bash
uv sync
uv run python -m unittest
uvx prek run --all-files
```

Tests run the installed CLI against temporary Git repositories. Release by
bumping `version` in `pyproject.toml` and pushing a matching `vX.Y.Z` tag.
