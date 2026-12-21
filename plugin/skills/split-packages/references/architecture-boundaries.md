# Architecture-boundaries migrations

Read the README for the consuming repository's pinned checker and its actual
policy before editing. The details here apply to
[v8](https://github.com/crypdick/architecture-boundaries/blob/v8.0.0/README.md).

- If only the enclosing capability needs the new API, declare a directory
  package without a role. With `public = true`, it exposes an internal
  `api.py`; unrelated packages cannot see it, and the child cannot import
  upward, even through the parent's facade. Move shared contracts to a sibling
  or inject what the child needs. Give a capability a top-level role only when
  it needs an independent boundary and the dependency rules support it.
- Declare a literal `__all__` on the public module and expose only what
  consumers need, not modules. Update the consumers and their imports in the
  same change. Type-only imports still count.
- `package_max_lines` measures owned code, including docstrings, not the
  length of `api.py`. Each declared nested package counts separately.
  `api_max_exports` caps the number of names in the public module's
  `__all__`. The checker reports violations, not a full size inventory.
  If estimating counts yourself, follow package ownership in the policy
  rather than tallying a directory recursively.
- Update the baseline to match actual remaining debt. An oversized package's
  ceiling is its measured count rounded up to a multiple of 500. Lower a stale
  ceiling, or remove the entry once the package fits. Export entries track the
  exact remaining count. The ratchet accounts for moving existing line debt
  through a split; it does not permit arbitrary new debt. Don't loosen rules,
  generate a new baseline, or add exceptions to get a refactor through.
