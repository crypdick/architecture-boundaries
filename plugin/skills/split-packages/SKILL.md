---
name: split-packages
description: "Recommend or implement cohesive package splits in a codebase with oversized packages, tangled imports, or architecture line budgets. Use for package boundaries and import cycles, not ordinary file cleanup."
---

# Split packages

Give one capability a clear owner and a narrow API without changing behavior.
Don't split a cohesive provider or workflow just to hit a line count. Private
modules can separate concerns without creating more public boundaries.

## Pick the cut

- Read repository instructions, architecture policy and baseline, and the
  pinned checker. For architecture-boundaries, see [migration notes](references/architecture-boundaries.md).
- Establish current ownership and size. Separate code lines, facade export count,
  and grandfathered ceilings. Use checker diagnostics when available. Estimate
  both resulting sizes, including wiring, and label unverified counts.
- Trace imports and callers in both directions, including function-local
  imports, package initializers, type-only imports, CLI entry points, plugin
  loading, and composition roots. Distinguish runtime loops from type-only edges
  that policy still checks.
- Prefer a capability with a coherent purpose, few collaborators, and a clear
  API. When asked only for a recommendation, name the cut, expected budget
  change, hardest dependency, and what stays put. Don't edit.

## Move ownership

- Preserve supported external imports unless the task changes them. Move
  internal consumers to the new facade together, including configuration
  strings, launchers, test fixtures, and patch targets.
- Break back-edges by moving a shared contract or pure helper to a leaf, or
  injecting a narrow operation from existing composition. Don't hide a cycle
  with a local import. Keep deliberate lazy imports for optional dependencies
  or startup when they don't hide a loop.
- Keep durable workflow names, IDs, payloads, and checkpoint ownership stable.
  Preserve replay and keep approval and authorization with their existing
  owner. Inject live lookups when policy can change between requests.

## Verify the result

Run the pinned boundary check and affected behavior tests through existing entry
points. Recheck the runtime import graph, including deferred imports, when
fixing cycles. Passing the package check alone does not prove module cycles
inside a package are gone. Recheck budgets after integrating the moves and
distinguish debt moved from debt retired.
