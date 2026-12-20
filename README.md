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
target is the package's declared public module, and the importer's role may depend
on the target's role. Budgets then cap how wide each API and how large each package
may grow.

Requires Python 3.11+ and Git. No third-party runtime dependencies.

## Use it

Add the hook to `prek.toml`, pinned to a release tag:

```toml
[[repos]]
repo = "https://github.com/crypdick/architecture-boundaries"
rev = "v4.1.0"
hooks = [{id = "architecture-boundaries"}]
```

The hook runs whole-tree on every commit; it ignores filenames. Run it directly with:

```bash
uvx --from "git+https://github.com/crypdick/architecture-boundaries@v4.1.0" architecture-boundaries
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

## Opinions

These are rules, not options.

- **Every module is owned.** An unclassified module fails the check.
- **One facade.** A multi-module package with any public surface exposes exactly
  `<package>.api`. Single-module packages expose their root. An empty list means
  private-only.
- **Facades declare their surface.** Every `<package>.api` assigns `__all__` exactly
  once, at top level, to a literal list or tuple of distinct strings. Extending,
  recomputing, or reading it elsewhere in the module fails.
- **`__all__` is the contract.** Another package may take only names a facade lists
  in `__all__`, whether by `from pkg.api import name` or by attribute access. The
  owning package and composition roots are exempt.
- **Facades stay narrow.** With `api_max_exports` set, `__all__` may hold at most
  that many names. No package gets its own limit.
- **Packages stay small.** With `package_max_lines` set, a package may hold at most
  that many code lines. An oversized package gets a recorded ceiling.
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
- **Nothing loosens.** The policy and the baseline may not grant more than Git
  history already holds. Editing them is not a way past a finding.
- **History is required.** With commits but no reachable base ref, the check fails
  rather than skip the comparison.
- **No line suppressions.** Exceptions live in the policy or the baseline.

## Policy schema

Unknown fields, malformed types, duplicate list entries, and stale declarations fail.

- `version`: integer equal to the checker's major version, `4` for release 4.x.
  Any other value fails. Upgrading to a new major means reviewing its release
  notes and setting the number by hand; see [Ratchet](#ratchet).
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
- `package_max_lines`: optional positive integer. Limits the code lines in the
  modules each package owns; a nested package with its own declaration counts
  separately. A code line is any line that is neither blank nor only a comment, so
  docstrings count. Omitting the field disables the budget.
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
version = 4 # the checker's major version, as in the policy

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

[[package_lines]]
package = "app.core"
lines = 6200
reason = "Extract the scheduler into its own package."
```

Importer and export entries record the exact current count of one over-budget
module. Growth fails; a lower count or a module back under its limit makes the
entry stale.

A `package_lines` entry is a ceiling, not an exact count, because line counts move
with every commit. The package may hold up to that many lines; the entry is stale
only once the package is back under the limit.

A missing baseline file means zero allowed debt.

## Ratchet

A check of the current tree alone is satisfied by editing the files that define
it. So the checker also reads `architecture.toml` and the baseline at two commits,
`HEAD` and the merge-base of `HEAD` and `--base`, and fails with
`architecture-ratchet` if the working tree is looser than either. The merge-base
is used, not the base tip, so a branch never fails for what the base tightened
after the branch forked. Relative to each commit:

- `composition_roots` may not gain a module.
- `file_overrides`, `dynamic_loading`, and `unchecked` may not gain a key.
- No source root may gain an `exclude` pattern.
- `root_module_max_inbound_importers`, `api_max_exports`, and `package_max_lines`
  may not rise or be removed.
- A role that existed at the commit may not gain an `allowed_dependencies` entry.
- A `violations` entry may not gain an import, and no entry may appear.
- A `root_module_inbound_imports` or `api_exports` count may not rise, and no
  entry may appear.
- `package_lines` ceilings may not add up to more than they did. The total is
  held, not each ceiling, so renaming or splitting an oversized package passes:
  its debt moves with the code.

Tightening is free: remove entries, lower counts, lower budgets. A budget that was
unset at the commit may be switched on with the debt it finds. A lowered budget
may add entries for what it newly covers, each no higher than the old limit.

Anything else that needs a new exception is a human decision: only a human
committing with `--no-verify` may loosen the policy or the baseline. That includes
a refactor that moves recorded debt to another key, such as renaming a module that
has a `violations` entry or changing a package's role.

A commit binds only when its policy carries the same `version` as the working
tree. A repository with no commits, a commit without the policy, and a commit
under another major version are not compared. Adopting the checker, or a new major
version of it, is therefore one visible commit in which debt may be recorded
again; every commit after it is held.

If `HEAD` exists and the base ref does not, or the two share no commit in a
shallow clone, the check exits 2. Pass `--base`, or fetch full history.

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
reassigned callables, reflection, subprocesses, or data-file access. The `__all__`
contract covers `from` imports and attribute chains on a facade, not names fetched
with `getattr` or passed around as objects. It does not check that the names in
`__all__` exist, and does not see names added through `globals()` or a module
`__getattr__`. Code outside the configured source roots is not checked.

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
