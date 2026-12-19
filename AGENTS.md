# architecture-boundaries

[README.md](README.md) owns usage, the policy schema, and the tool's opinions.
[architecture.toml](architecture.toml) is this repo's own policy: one stdlib-only
package whose sole public module is `architecture_boundaries.api`.

Keep the package free of third-party imports. Keep it opinionated: add a rule
rather than an option, and don't add a baseline generator.

Test through the CLI in `tests/test_cli.py`, not implementation helpers. A
behavior or schema change is a release: bump `version` in `pyproject.toml`, tag
`vX.Y.Z`, and update the pinned `rev` in consuming repositories.

Run `uvx prek run --all-files` before committing.
