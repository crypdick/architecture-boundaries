"""Contract tests through the installed CLI against unrelated fixture repositories."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from importlib import metadata
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
# Both files must name the installed tool's major version, whatever the release under test is.
MAJOR = int(metadata.version("architecture-boundaries").split(".")[0])
VERSION = f"version = {MAJOR}"
# What only a composition root may write, so a fixture root is not reported as unused.
EXEMPT_IMPORT = "import acme.domain.internal\n"
PLUGIN_ROLE = '[roles.plugin]\nallowed_dependencies = ["domain"]'


def code(lines: int) -> str:
    """Return module source holding ``lines`` code lines."""
    return "A = 1\n" * lines


def facade(width: int) -> str:
    """Return facade source exporting ``width`` bound names."""
    names = [f"name_{index}" for index in range(width)]
    return f"{' = '.join(names)} = None\n__all__ = {names!r}\n"


class ArchitectureTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.git_env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
        subprocess.run(  # noqa: S603 -- isolated fixture repository
            # The ratchet's default base is main, whatever branch name this machine's Git prefers.
            ["git", "init", "--quiet", "--initial-branch=main", str(self.root)],  # noqa: S607 -- Git is required on PATH
            check=True,
            capture_output=True,
            env=self.git_env,
        )
        for filename in (
            "__init__",
            "entry",
            "sibling",
            "domain/__init__",
            "domain/api",
            "domain/internal",
            "adapter/__init__",
            "adapter/api",
            "adapter/internal",
        ):
            self.write(f"src/acme/{filename}.py", "")
        self.policy = (
            VERSION
            + """
api_max_exports = 50
source_roots = [{path = "src/acme", module = "acme"}]
[roles.domain]
allowed_dependencies = []
[roles.adapter]
allowed_dependencies = ["domain"]
[[packages]]
name = "root"
root = "acme"
role = "adapter"
public = false
include_descendants = false
[[packages]]
name = "entry"
root = "acme.entry"
role = "adapter"
public = false
[[packages]]
name = "sibling"
root = "acme.sibling"
role = "adapter"
public = false
[[packages]]
name = "domain"
root = "acme.domain"
role = "domain"
public = true
[[packages]]
name = "adapter"
root = "acme.adapter"
role = "adapter"
public = true
"""
        )

    def write(self, filename: str, source: str) -> None:
        # Every facade must declare __all__; unrelated fixtures need no exports.
        # Two statements per facade for package-size fixtures.
        if filename.endswith("/api.py") and "__all__" not in source:
            source += "Contract = object(); __all__ = []\n"
        path = self.root / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")

    def configure(self, settings: str) -> None:
        """Add top-level policy settings, which TOML requires ahead of the first table."""
        self.policy = f"{settings}\n{self.policy}"

    def cli(self, root: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(  # noqa: S603 -- installed CLI against an isolated fixture repository
            [sys.executable, "-m", "architecture_boundaries", "--root", str(root), *arguments],
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
        )

    def run_check(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        self.write("architecture.toml", self.policy)
        return self.cli(self.root, *arguments)

    def assert_passes(self, *arguments: str) -> None:
        result = self.run_check(*arguments)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def assert_rejected(self, *codes: str) -> str:
        result = self.run_check()
        self.assertIn(result.returncode, (1, 2), result.stdout + result.stderr)
        self.assertNotIn("Traceback", result.stdout + result.stderr)
        for code in codes:
            self.assertIn(code, result.stdout)
        return result.stdout

    def assert_config_error(self, fragment: str, *arguments: str) -> None:
        result = self.run_check(*arguments)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("architecture configuration error", result.stdout)
        self.assertIn(fragment, result.stdout)
        self.assertNotIn("Traceback", result.stdout + result.stderr)

    def test_allowed_public_and_internal_imports_pass(self) -> None:
        self.write("src/acme/domain/api.py", "Contract = object(); __all__ = ['Contract']\n")
        self.write(
            "src/acme/adapter/api.py", "from acme.domain.api import Contract\nfrom . import internal\n"
        )
        self.assert_passes()

    def test_visibility_and_direction_are_independent(self) -> None:
        self.write("src/acme/adapter/api.py", "import acme.domain.internal\n")
        self.assertNotIn("architecture-direction", self.assert_rejected("architecture-visibility"))
        self.write("src/acme/adapter/api.py", "")
        self.write("src/acme/domain/api.py", "import acme.adapter.api\n")
        self.assertNotIn("architecture-visibility", self.assert_rejected("architecture-direction"))
        self.write("src/acme/domain/api.py", "import acme.adapter.internal\n")
        self.assert_rejected("architecture-direction", "architecture-visibility")

    def test_import_forms_cannot_bypass_visibility(self) -> None:
        for source in (
            "from ..domain import internal\n",
            "from acme.domain import internal\n",
            "from acme.domain.api import *\nimport acme.domain.internal\n",
            "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    import acme.domain.internal\n",
            'import importlib as loader\nloader.import_module("acme.domain.internal")\n',
            'from importlib import import_module as load\nload("acme.domain.internal")\n',
            '__import__("acme.domain.internal")\n',
        ):
            with self.subTest(source=source):
                self.write("src/acme/adapter/api.py", source)
                self.assert_rejected("architecture-visibility")

    def test_attribute_chain_cannot_reach_an_unimported_module(self) -> None:
        for filename, source in (
            ("src/acme/adapter/api.py", "import acme.domain.api\nacme.domain.internal.SECRET\n"),
            ("src/acme/adapter/api.py", "from acme import domain\ndomain.internal.SECRET\n"),
            ("src/acme/adapter/api.py", "from .. import domain\ndomain.internal.SECRET\n"),
            ("src/acme/entry.py", "from . import domain\ndomain.internal.SECRET\n"),
        ):
            with self.subTest(source=source):
                self.write(filename, source)
                output = self.assert_rejected("architecture-visibility")
                self.assertIn(f"{filename}:2: architecture-visibility", output)
                self.assertIn(
                    "'acme.domain.internal' from package 'acme.domain' via attribute-access", output
                )
                self.write(filename, "")

    def test_attribute_chain_counts_only_import_bound_names_and_unimported_modules(self) -> None:
        for source in (
            "import acme.domain.api\nacme.domain.api.Contract\n",
            "import acme.adapter.internal\nacme.domain.api.Contract\n",
        ):
            with self.subTest(source=source):
                self.write("src/acme/domain/api.py", "Contract = object(); __all__ = ['Contract']\n")
                self.write("src/acme/adapter/api.py", source)
                self.assert_passes()

        self.write("src/acme/domain/api.py", "")
        self.write("src/acme/adapter/api.py", "domain = object()\ndomain.internal.SECRET\n")
        self.assert_passes()

    def test_attribute_access_is_baselined_apart_from_the_import_it_repeats(self) -> None:
        baseline = (
            VERSION
            + """
[[violations]]
importer = "acme.adapter.api"
importer_role = "adapter"
target_role = "domain"
rule = "visibility"
kind = "runtime-import"
count = 1
imports = ["acme.domain.internal"]
reason = "Migrate caller with domain facade."
"""
        )
        self.write("architecture-baseline.toml", baseline)
        # Uses of an imported module add nothing to the one recorded import.
        imported = "import acme.domain.internal\nacme.domain.internal.A\nacme.domain.internal.B\n"
        self.write("src/acme/adapter/api.py", imported)
        self.assert_passes()
        # Without the import, each access line is one occurrence of its own kind.
        reached = "import acme.domain.api\nacme.domain.internal.A, acme.domain.internal.B\n"
        self.write("src/acme/adapter/api.py", reached)
        self.assert_rejected("architecture-visibility", "architecture-baseline-stale")
        self.write("architecture-baseline.toml", baseline.replace("runtime-import", "attribute-access"))
        self.assert_passes()
        self.write("src/acme/adapter/api.py", reached + "acme.domain.internal.C\n")
        self.assert_rejected("architecture-visibility")

    def test_mixed_from_import_retains_parent_dependency(self) -> None:
        self.write("src/acme/adapter/api.py", "from acme.domain import api, SECRET\n")
        self.assert_rejected("architecture-visibility", "'acme.domain'")

    def test_literal_loaders_share_dependency_and_permission_checks(self) -> None:
        self.configure("stdlib_only = true")
        for source in (
            'import importlib\nimportlib.import_module(name="acme.adapter.internal")\n',
            'from importlib import import_module as load\nload(name="acme.adapter.internal")\n',
            'def load():\n    importlib.import_module("acme.adapter.internal")\nimport importlib\n',
            'import builtins\nbuiltins.__import__(name="acme.adapter.internal")\n',
            '__import__(name="acme.adapter.internal")\n',
        ):
            with self.subTest(source=source):
                self.write("src/acme/domain/api.py", source)
                self.assert_rejected(
                    "architecture-dynamic", "architecture-visibility", "architecture-direction"
                )
                original = self.policy
                self.policy += '\n[dynamic_loading]\n"acme.domain.api"="Intentional literal loader."\n'
                output = self.assert_rejected("architecture-visibility", "architecture-direction")
                self.assertNotIn("architecture-dynamic", output)
                self.policy = original

    def test_standalone_diagnostics_keep_location_and_code(self) -> None:
        self.configure("stdlib_only = true")
        self.write("src/acme/domain/api.py", "import ast\nimport requests\n")
        output = self.assert_rejected("src/acme/domain/api.py:2: architecture-script:")
        self.assertNotIn(str(self.root), output)
        self.write("src/acme/domain/api.py", "def broken(\n")
        output = self.assert_rejected("architecture-parse")
        self.assertEqual(output.count("architecture-parse"), 1)

    def test_composition_exception_is_exact_and_stale_checked(self) -> None:
        self.configure('composition_roots = ["acme.entry"]')
        self.write("src/acme/entry.py", "import acme.adapter.internal\n")
        self.assert_passes()
        self.write("src/acme/sibling.py", "import acme.adapter.internal\n")
        self.assert_rejected("architecture-visibility", "architecture-direction")
        self.policy = self.policy.replace('["acme.entry"]', '["acme.absent"]')
        self.assert_rejected("stale exact module")

    def test_added_units_require_ownership_but_internal_modules_stay_private(self) -> None:
        self.write("src/acme/unowned.py", "")
        self.assert_rejected("unclassified")
        (self.root / "src/acme/unowned.py").unlink()
        self.write("src/acme/domain/implementation.py", "")
        self.assert_passes()
        self.write("src/acme/adapter/api.py", "import acme.domain.implementation\n")
        self.assert_rejected("architecture-visibility")

    def test_invalid_policy_fails_closed(self) -> None:
        valid = self.policy
        for policy, fragment in (
            (valid.replace(VERSION, "version = true"), f"policy version must be integer {MAJOR}"),
            (valid.replace(VERSION, f"{VERSION}.0"), f"policy version must be integer {MAJOR}"),
            (valid.replace(VERSION, f"version = {MAJOR - 1}"), "review the release notes, then set it"),
            (
                valid.replace(VERSION, f"version = {MAJOR + 1}"),
                "the major version of architecture-boundaries",
            ),
            ("unknown = true\n" + valid, "unknown field(s): unknown"),
            (valid.replace('module = "acme"', 'module = "acme.*"'), "source_roots[0].module"),
            (valid.replace('path = "src/acme"', 'path = "../outside"'), "source_roots[0].path"),
            (valid.replace('path = "src/acme"', 'path = "absent"'), "source root is not a directory"),
            (valid.replace('role = "domain"', 'role = "unknown"'), "unknown role 'unknown'"),
            (
                valid.replace("allowed_dependencies = []", 'allowed_dependencies = ["unknown"]'),
                "roles.domain allows unknown role(s): unknown",
            ),
            (valid.replace("public = true", 'public = "true"', 1), "packages[3].public must be a boolean"),
            (valid.replace("public = true\n", "", 1), "packages[3] is missing field(s): public"),
            (
                valid.replace("public = true", 'public_modules = ["acme.domain.api"]', 1),
                "packages[3].public_modules is no longer a field; set public = true",
            ),
            (
                valid
                + '[[package_families]]\nname="x"\nroot_pattern="acme.*"\nrole="adapter"\npublic_modules=[]\n',
                "package_families[0].public_modules is no longer a field; set public = true",
            ),
            (
                valid + '[[package_families]]\nname="x"\nroot_pattern="acme.*"\npublic=false\n',
                "package_families[0] is missing field(s): role",
            ),
            (
                valid.replace("include_descendants = false", 'include_descendants = "false"'),
                "packages[0].include_descendants must be a boolean",
            ),
            ("not valid TOML", "architecture.toml is not valid TOML"),
        ):
            with self.subTest(policy=policy):
                self.policy = policy
                self.assert_config_error(fragment)

    def test_policy_findings_that_need_the_source_tree_use_relative_paths(self) -> None:
        valid = self.policy
        for policy, fragment in (
            (
                valid.replace('root = "acme.adapter"', 'root = "acme.absent"'),
                "package 'adapter' has unknown root module 'acme.absent'",
            ),
            (valid.replace('name = "domain"', 'name = "adapter"'), "duplicate package name 'adapter'"),
            (
                valid.replace('root = "acme.sibling"', 'root = "acme.entry"'),
                "duplicate package root 'acme.entry'",
            ),
        ):
            with self.subTest(policy=policy):
                self.policy = policy
                output = self.assert_rejected(f"architecture.toml: architecture-policy: {fragment}")
                self.assertNotIn(str(self.root), output)

    def test_public_api_must_belong_to_declared_owner(self) -> None:
        self.policy += '\n[[packages]]\nname="nested"\nroot="acme.domain.api"\nrole="domain"\npublic=false\n'
        self.assert_rejected("owned by another package")

    def test_public_multi_module_package_exposes_exactly_api(self) -> None:
        self.write("src/acme/adapter/api.py", "import acme.domain\n")
        self.assert_rejected("architecture-visibility", "public module: acme.domain.api")
        self.write("src/acme/adapter/api.py", "")
        (self.root / "src/acme/domain/api.py").unlink()
        self.assert_rejected("public multi-module package 'domain' has no facade module 'acme.domain.api'")

    def test_same_role_packages_are_strangers_and_no_role_may_allow_itself(self) -> None:
        self.write("src/acme/entry.py", "import acme.adapter.api\n")
        self.assert_rejected("architecture-direction")
        self.policy = self.policy.replace(
            'allowed_dependencies = ["domain"]', 'allowed_dependencies = ["adapter", "domain"]'
        )
        self.assert_config_error("roles.adapter must not allow itself")

    def test_unknown_imports_and_parse_errors_fail(self) -> None:
        self.write("src/acme/domain/api.py", "import acme.domain.absent\n")
        self.assert_rejected("architecture-import")
        self.write("src/acme/domain/api.py", "def broken(\n")
        self.assert_rejected("architecture-parse")

    def test_role_and_package_cycles_are_separate(self) -> None:
        self.policy = self.policy.replace("allowed_dependencies = []", 'allowed_dependencies = ["adapter"]')
        self.assert_rejected("architecture-cycle")
        self.policy = self.policy.replace('allowed_dependencies = ["adapter"]', "allowed_dependencies = []")
        self.assert_passes()
        # Package cycles are found from real imports, whatever the gates or the baseline say.
        self.write("src/acme/domain/api.py", "import acme.adapter.api\n")
        self.write("src/acme/adapter/api.py", "import acme.domain.api\n")
        self.write(
            "architecture-baseline.toml",
            VERSION + '\n[[violations]]\nimporter = "acme.domain.api"\nimporter_role = "domain"\n'
            'target_role = "adapter"\nrule = "direction"\nkind = "runtime-import"\ncount = 1\n'
            'imports = ["acme.adapter.api"]\nreason = "Invert this dependency."\n',
        )
        output = self.assert_rejected(
            "architecture-package-cycle: acme.adapter -> acme.domain -> acme.adapter"
        )
        self.assertNotIn("architecture-direction", output)
        # The check is a rule, so its old switch is an unknown field.
        self.configure("check_package_cycles = true")
        self.assert_config_error("unknown field(s): check_package_cycles")

    def test_baseline_is_exact_reviewed_and_shrinks(self) -> None:
        source = "import acme.domain.internal\n"
        self.write("src/acme/adapter/api.py", source)
        baseline = (
            VERSION
            + """
[[violations]]
importer = "acme.adapter.api"
importer_role = "adapter"
target_role = "domain"
rule = "visibility"
kind = "runtime-import"
count = 1
imports = ["acme.domain.internal"]
reason = "Migrate caller with domain facade."
"""
        )
        self.write("architecture-baseline.toml", baseline)
        self.assert_passes()
        self.write("src/acme/adapter/api.py", source * 2)
        self.assert_rejected("architecture-visibility")
        self.write("src/acme/adapter/api.py", "import acme.domain\n")
        self.assert_rejected("architecture-visibility", "architecture-baseline-stale")
        self.write("src/acme/adapter/api.py", "")
        self.assert_rejected("architecture-baseline-stale")
        self.write("src/acme/adapter/api.py", source)
        self.write(
            "architecture-baseline.toml",
            baseline.replace('importer_role = "adapter"', 'importer_role = "domain"'),
        )
        self.assert_rejected("architecture-visibility", "architecture-baseline-stale")
        for invalid in (
            baseline.replace('reason = "Migrate caller with domain facade."', 'reason = ""'),
            baseline.replace("count = 1", "count = true"),
            baseline + baseline[baseline.index("[[violations]]") :],
        ):
            self.write("architecture-baseline.toml", invalid)
            self.assert_rejected("architecture")

    def test_standalone_and_stdlib_constraints_with_exact_loader_exception(self) -> None:
        self.configure('stdlib_only = true\nstandalone_modules = ["acme.entry"]')
        for source, code in (
            ("import requests\n", "architecture-script"),
            ("import acme.domain.api\n", "architecture-script"),
            ("from . import domain\n", "architecture-script"),
            ('__import__("requests")\n', "architecture-dynamic"),
        ):
            self.write("src/acme/entry.py", source)
            self.assert_rejected(code)
        self.write("src/acme/entry.py", "import ast\n")
        self.write("src/acme/adapter/api.py", "from . import internal\n")
        self.assert_passes()
        self.write(
            "src/acme/entry.py",
            'import importlib.util as loader\nloader.spec_from_file_location("hook", path)\n',
        )
        self.assert_rejected("architecture-dynamic")
        self.policy += '\n[dynamic_loading]\n"acme.entry"="Exercise public hook entry points."\n'
        self.assert_passes()
        self.write("src/acme/entry.py", "")
        self.assert_rejected("architecture-stale")

    def test_scan_ignores_generated_untracked_files_but_not_new_sources(self) -> None:
        self.write(".gitignore", "generated/\n")
        self.write("src/acme/generated/output.py", "import absent\n")
        self.assert_passes()
        self.write("src/acme/new.py", "")
        self.assert_rejected("unclassified")

    def test_nested_module_cannot_disguise_external_import_as_first_party(self) -> None:
        self.configure("stdlib_only = true")
        self.write("src/acme/domain/requests.py", "")
        self.write("src/acme/adapter/api.py", "import requests\n")
        self.assert_rejected("architecture-script")

    def test_git_hook_context_cannot_redirect_fixture_or_scan(self) -> None:
        for command in (
            [
                "git",
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=fixture@example.invalid",
                "commit",
                "--allow-empty",
                "--quiet",
                "-m",
                "fixture",
            ],
            ["git", "worktree", "add", "--quiet", "--detach", str(self.root / "linked")],
        ):
            subprocess.run(command, cwd=self.root, capture_output=True, check=True, env=self.git_env)  # noqa: S603 -- fixed commands in temporary repository
        config = self.root / ".git/config"
        original = config.read_bytes()
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "unittest",
                "tests.test_cli.ArchitectureTests.test_allowed_public_and_internal_imports_pass",
            ],
            cwd=REPO,
            env={**os.environ, "GIT_DIR": str(self.root / ".git/worktrees/linked")},
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(config.read_bytes(), original)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_root_budget_counts_modules_not_statements_and_ratchets(self) -> None:
        self.configure("root_module_max_inbound_importers = 1")
        self.policy += '\n[[packages]]\nname="shared"\nroot="acme.shared"\nrole="domain"\npublic=true\n'
        self.write("src/acme/shared.py", "__all__ = []\n")
        self.write("src/acme/entry.py", "import acme.shared\nimport acme.shared\n")
        self.assert_passes()
        self.write("src/acme/sibling.py", "import acme.shared\n")
        self.assert_rejected("architecture-root-module-inbound-importers")
        self.write(
            "architecture-baseline.toml",
            VERSION
            + '\n[[root_module_inbound_imports]]\npath="src/acme/shared.py"\ncount=2\nreason="Move consumers inward."\n',
        )
        self.assert_passes()
        self.write("src/acme/sibling.py", "")
        self.assert_rejected("architecture-baseline-stale")
        self.write("architecture-baseline.toml", VERSION + "\n")
        self.policy += '\n[file_overrides."src/acme/shared.py"]\nallow_unbounded_inbound_imports=true\nreason="Universal identifiers."\n'
        self.write("src/acme/shared.py", "import acme.domain.internal\n__all__ = []\n")
        self.assert_rejected("architecture-visibility")

    def enable_api_budget(self, limit: int) -> None:
        self.policy = self.policy.replace("api_max_exports = 50", f"api_max_exports = {limit}")

    def test_star_imports_are_rejected_everywhere(self) -> None:
        for filename, source in (
            ("src/acme/adapter/internal.py", "from acme.domain.api import *\n"),
            ("src/acme/domain/__init__.py", "import os\nfrom .api import *\n"),
            ("src/acme/entry.py", "from os.path import *\n"),
        ):
            with self.subTest(filename=filename):
                self.write(filename, source)
                line = source.count("\n")
                self.assert_rejected(f"{filename}:{line}: architecture-star-import:")
                self.write(filename, "")

    def test_facade_must_declare_one_literal_all(self) -> None:
        path = self.root / "src/acme/domain/api.py"
        for source, finding in (
            (
                "from .internal import name\n",
                "api.py: architecture-api-all: public module must define __all__",
            ),
            (
                "NAMES = ['a']\n__all__ = [*NAMES]\n",
                "api.py:2: architecture-api-all: __all__ must be a literal",
            ),
            ("__all__ = ['a', 1]\n", "api.py:1: architecture-api-all: __all__ must be a literal"),
            ("__all__ = ['a', 'a']\n", "api.py:1: architecture-api-all: __all__ lists a name more than once"),
            (
                "__all__ = ['a']\n__all__ += ['b']\n",
                "api.py:2: architecture-api-all: __all__ must be assigned once",
            ),
            (
                "__all__ = ['a']\n__all__.extend(['b'])\n",
                "api.py:2: architecture-api-all: __all__ must be assigned",
            ),
            (
                "__all__ = ['a']\n__all__ = ['b']\n",
                "api.py:2: architecture-api-all: __all__ must be assigned once",
            ),
            (
                "if True:\n    __all__ = ['a']\n",
                "api.py: architecture-api-all: public module must define __all__",
            ),
        ):
            with self.subTest(source=source):
                # Written directly: the fixture helper would add the declaration under test.
                path.write_text(source, encoding="utf-8")
                self.assert_rejected(f"src/acme/domain/{finding}")
        for source, consumer in (
            ("a = b = 1\n__all__ = ['a', 'b']\n", "from acme.domain.api import a, b\n"),
            ("a = 1\n__all__: tuple[str, ...] = ('a',)\n", "from acme.domain.api import a\n"),
            ("__all__ = []\n", ""),
        ):
            with self.subTest(source=source):
                self.write("src/acme/entry.py", consumer)
                path.write_text(source, encoding="utf-8")
                self.assert_passes()

    def test_exported_names_must_be_bound_and_must_not_be_modules(self) -> None:
        for source, fragment in (
            (
                "from acme.domain import internal\n__all__ = ['internal']\n",
                "the module 'acme.domain.internal'",
            ),
            ("from . import internal as held\n__all__ = ['held']\n", "the module 'acme.domain.internal'"),
            (
                "import acme.domain.internal as held\n__all__ = ['held']\n",
                "the module 'acme.domain.internal'",
            ),
            ("import acme\n__all__ = ['acme']\n", "the module 'acme'"),
            (
                "from . import internal\nheld = internal\n__all__ = ['held']\n",
                "the module 'acme.domain.internal'",
            ),
            (
                "import acme\nheld = acme.domain.internal\n__all__ = ['held']\n",
                "the module 'acme.domain.internal'",
            ),
            ("__all__ = ['ghost']\n", "'ghost', which no top-level statement binds"),
            ("if True:\n    ghost = 1\n__all__ = ['ghost']\n", "'ghost', which no top-level statement binds"),
            (
                "def outer():\n    ghost = 1\n__all__ = ['ghost']\n",
                "'ghost', which no top-level statement binds",
            ),
        ):
            with self.subTest(source=source):
                self.write("src/acme/domain/api.py", source)
                line = source.count("\n")
                output = self.assert_rejected(f"src/acme/domain/api.py:{line}: architecture-api-all:")
                self.assertIn(fragment, output)
        self.write(
            "src/acme/domain/api.py",
            "import json\nfrom .internal import Shown as Renamed\n\ndef function(): ...\nclass Class: ...\n"
            "VALUE: int = 1\nFIRST, SECOND = 1, 2\n"
            "__all__ = ['json', 'Renamed', 'function', 'Class', 'VALUE', 'FIRST', 'SECOND']\n",
        )
        self.write(
            "src/acme/entry.py",
            "from acme.domain.api import json, Renamed, function, Class, VALUE, FIRST, SECOND\n",
        )
        self.assert_passes()

    def test_public_module_may_not_use_a_module_as_a_value(self) -> None:
        held = "from acme.domain import internal as _internal\n"
        for source in (
            held + "impl = (_internal,)\n",
            held + "impl = {'core': _internal}\n",
            held + "impl = vars(_internal)\n",
            held + "class impl:\n    core = _internal\n",
            held + "def impl(core=_internal): ...\n",
            held + "def impl():\n    return _internal\n",
            "def impl():\n    from . import internal\n    return internal\n",
            "import acme.domain.internal\nimpl = [acme.domain.internal]\n",
            "import acme\nimpl = [acme.domain]\n",
            'import importlib\nimpl = (importlib.import_module("acme.domain.internal"),)\n',
            'impl = [__import__("acme.domain.internal")]\n',
            # A class body keeps what it imports, and a namespace holds every module its scope imported.
            "class impl:\n    from . import internal\n",
            "class impl:\n    import acme.domain.internal as held\n",
            "class impl:\n    if True:\n        import acme.domain.internal\n",
            held + "impl = globals()['_internal']\n",
            held + "impl = vars()\n",
            held + "import builtins\nimpl = builtins.globals()\n",
            "def impl():\n    from . import internal\n    return locals()\n",
        ):
            with self.subTest(source=source):
                self.write("src/acme/domain/api.py", source + "__all__ = ['impl']\n")
                line = source.count("\n")
                output = self.assert_rejected(f"src/acme/domain/api.py:{line}: architecture-api-module:")
                self.assertNotIn("architecture-api-all", output)
        # Reading an attribute of a module is how a facade re-exports, and private modules are not held to this.
        self.write(
            "src/acme/domain/api.py",
            "import importlib\nimport acme.domain.internal\nfrom . import internal\n"
            "first = internal.first\nsecond = acme.domain.internal.second\n"
            'third = importlib.import_module("acme.domain.internal").third\n'
            "def fourth():\n    from . import internal as lazy\n    return lazy.fourth()\n"
            "class fifth:\n    from .internal import sixth\n    def method(self):\n"
            "        import acme.domain.internal\n        return vars(self)\n"
            "__all__ = ['first', 'second', 'third', 'fourth', 'fifth']\n",
        )
        self.write("src/acme/adapter/internal.py", "from . import api\nheld = (api,)\n")
        self.write("src/acme/entry.py", "from acme.domain.api import first, second, third, fourth, fifth\n")
        self.assert_passes()

    def test_every_public_module_is_a_contract(self) -> None:
        self.policy = self.policy.replace(
            'root = "acme.sibling"\nrole = "adapter"\npublic = false',
            'root = "acme.sibling"\nrole = "domain"\npublic = true',
        )
        # A private module needs no declaration; a single-module package's public root does.
        self.write("src/acme/domain/internal.py", "FIRST = 1\nSECOND = 2\n")
        self.write("src/acme/sibling.py", "FIRST = 1\nSECOND = 2\n")
        self.assert_rejected("src/acme/sibling.py: architecture-api-all: public module must define __all__")
        self.write("src/acme/sibling.py", "FIRST = 1\nSECOND = 2\n__all__ = ['FIRST']\n")
        self.assert_rejected("architecture-unused-export: 'acme.sibling.FIRST'")
        self.write("src/acme/entry.py", "from acme.sibling import FIRST\n")
        self.assert_passes()
        self.write("src/acme/entry.py", "from acme.sibling import SECOND\n")
        output = self.assert_rejected("src/acme/entry.py:1: architecture-api-contract:")
        self.assertIn("takes 'SECOND' from 'acme.sibling'", output)
        self.write("src/acme/entry.py", "")
        self.write("src/acme/sibling.py", "FIRST = 1\nSECOND = 2\n__all__ = ['FIRST', 'SECOND']\n")
        self.enable_api_budget(1)
        output = self.assert_rejected("src/acme/sibling.py: architecture-api-width:")
        self.assertIn("public module 'acme.sibling' exports 2 names; limit is 1", output)

    def test_only_cross_package_symbol_uses_consume_exports(self) -> None:
        self.write("src/acme/domain/api.py", "One = Two = 1\n__all__ = [\n    'One',\n    'Two',\n]\n")
        self.write("src/acme/domain/internal.py", "from .api import Two\n")
        self.write("src/acme/entry.py", "import acme.domain.api\nfrom acme.domain.api import One as Two\n")
        self.write("tests/test_domain.py", "from acme.domain.api import Two\n")
        self.policy += '\n[unchecked]\n"tests/**" = "Outside the production graph."\n'
        result = self.run_check()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(
            "src/acme/domain/api.py:4: architecture-unused-export: 'acme.domain.api.Two'", result.stdout
        )
        self.assertIn("Found 1 architecture policy problem", result.stdout)
        for access in (
            "from ..domain import api as contract\ncontract.Two.method()\n",
            "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from ..domain.api import Two\n",
            "from importlib import import_module as load\nload('.api', 'acme.domain').Two.method()\n",
            "from pkgutil import resolve_name\nresolve_name('acme.domain.api:Two')\n",
        ):
            with self.subTest(access=access):
                self.write("src/acme/adapter/internal.py", access)
                self.assert_passes()

    def test_consumers_include_internal_packages_reexports_and_composition_roots(self) -> None:
        self.nest()
        self.configure('composition_roots = ["acme.entry"]')
        self.write("src/acme/domain/store/api.py", "Item = 1\n__all__ = ['Item']\n")
        self.write("src/acme/domain/api.py", "from .store.api import Item as Public\n__all__ = ['Public']\n")
        self.write("src/acme/entry.py", EXEMPT_IMPORT + "from acme.domain.api import Public\n")
        self.assert_passes()
        self.write("src/acme/entry.py", EXEMPT_IMPORT)
        output = self.assert_rejected("architecture-unused-export: 'acme.domain.api.Public'")
        self.assertNotIn("architecture-unused-export: 'acme.domain.store.api.Item'", output)

    def test_external_exports_are_exact_and_must_stay_necessary(self) -> None:
        self.policy += '\n[external_exports]\n"acme.domain.api.Plugin" = "Loaded by entry point."\n'
        self.write("src/acme/domain/api.py", "Plugin = Extra = 1\n__all__ = ['Plugin', 'Extra']\n")
        self.assert_rejected("architecture-unused-export: 'acme.domain.api.Extra'")
        self.write("src/acme/domain/api.py", "Plugin = 1\n__all__ = ['Plugin']\n")
        self.assert_passes()
        self.write("src/acme/entry.py", "from acme.domain.api import Plugin\n")
        stale = "architecture.toml: architecture-stale: external_exports entry 'acme.domain.api.Plugin'"
        self.assert_rejected(stale)
        self.write("src/acme/entry.py", "")
        self.write("src/acme/domain/api.py", "__all__ = [*NAMES]\n")
        self.assertNotIn(stale, self.assert_rejected("architecture-api-all"))
        self.write("src/acme/domain/api.py", "")
        self.assert_rejected(stale)

    def test_external_exports_require_qualified_names_and_reasons(self) -> None:
        original = self.policy
        for entry in (
            '"acme.domain.api.*" = "All"',
            'Plugin = "Unqualified"',
            '"acme.domain.api.Plugin" = " "',
        ):
            with self.subTest(entry=entry):
                self.policy = original + f"\n[external_exports]\n{entry}\n"
                self.assert_config_error("external_exports")

    def test_external_export_exceptions_cannot_be_added_to_pass_the_check(self) -> None:
        self.commit()
        self.write("src/acme/domain/api.py", "Plugin = 1\n__all__ = ['Plugin']\n")
        self.policy += '\n[external_exports]\n"acme.domain.api.Plugin" = "Loaded by entry point."\n'
        self.assert_ratchet("architecture.toml", "external_exports gained 'acme.domain.api.Plugin'")

    def test_other_packages_may_take_only_names_in_all(self) -> None:
        self.write("src/acme/domain/api.py", "from .internal import Hidden, Shown\n__all__ = ['Shown']\n")
        for source in (
            "from acme.domain.api import Hidden\n",
            "import acme.domain.api\nacme.domain.api.Hidden\n",
            "from acme.domain import api\napi.Hidden()\n",
            "from acme.domain import api as domain\nvalue = domain.Hidden.attribute\n",
        ):
            with self.subTest(source=source):
                self.write("src/acme/adapter/internal.py", source)
                line = source.count("\n")
                output = self.assert_rejected(
                    f"src/acme/adapter/internal.py:{line}: architecture-api-contract:"
                )
                self.assertIn("takes 'Hidden' from 'acme.domain.api'", output)
        self.write("src/acme/sibling.py", "from acme.domain.api import Shown\n")
        # Only module metadata is open; any other dunder is a name like the rest.
        for dunder in ("__dict__", "__getattribute__", "__builtins__", "__loader__", "__spec__"):
            with self.subTest(dunder=dunder):
                self.write("src/acme/adapter/internal.py", f"from acme.domain import api\napi.{dunder}\n")
                output = self.assert_rejected("src/acme/adapter/internal.py:2: architecture-api-contract:")
                self.assertIn(f"takes {dunder!r} from 'acme.domain.api'", output)
        for source in (
            "from acme.domain.api import Shown\n",
            "from acme.domain import api\napi.Shown()\nprint(api.__name__)\n",
            "from acme.domain import api\napi.__doc__, api.__file__, api.__all__, api.__version__\n",
        ):
            with self.subTest(source=source):
                self.write("src/acme/adapter/internal.py", source)
                self.assert_passes()
        self.write("src/acme/adapter/internal.py", "")
        # The owning package and composition roots are not bound by the contract.
        self.write("src/acme/domain/internal.py", "from .api import Hidden\n")
        self.assert_passes()
        self.configure('composition_roots = ["acme.entry"]')
        self.write("src/acme/entry.py", "from acme.domain.api import Hidden\n")
        self.assert_passes()

    def git(self, *arguments: str) -> None:
        subprocess.run(  # noqa: S603 -- fixed commands in temporary repository
            ["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", *arguments],  # noqa: S607 -- Git is required on PATH
            cwd=self.root,
            capture_output=True,
            check=True,
            env=self.git_env,
        )

    def test_namespace_reflection_through_an_import_is_rejected_everywhere(self) -> None:
        self.write("src/acme/domain/api.py", "from .internal import Shown\n__all__ = ['Shown']\n")
        for filename, source in (
            ("src/acme/adapter/internal.py", "from acme.domain import api\napi.Shown.__globals__['_s']\n"),
            ("src/acme/adapter/internal.py", "from acme.domain.api import Shown\nShown.__globals__\n"),
            ("src/acme/adapter/internal.py", "from acme.domain.api import Shown\nShown.__dict__['_s']\n"),
            (
                "src/acme/adapter/internal.py",
                "import acme.domain.api\nacme.domain.api.Shown.method.__globals__\n",
            ),
            # The owning package gets no pass: reflection is never how a name should be read.
            ("src/acme/domain/internal.py", "from . import api\napi.__dict__\n"),
            ("src/acme/domain/internal.py", "import json\nfrom .api import __dict__ as names\n"),
            ("src/acme/domain/internal.py", "import json\nfrom acme.domain.api import __globals__\n"),
            # These lead back to the module or to a loader for it.
            ("src/acme/domain/internal.py", "from . import api\napi.__loader__\n"),
            ("src/acme/domain/internal.py", "from . import api\napi.__spec__.loader\n"),
            ("src/acme/domain/internal.py", "from . import api\napi.__builtins__\n"),
        ):
            with self.subTest(source=source):
                self.write(filename, source)
                self.assert_rejected(f"{filename}:2: architecture-reflection:")
                self.write(filename, "")
        self.write(
            "src/acme/adapter/internal.py",
            "import json\nfrom acme.domain.api import Shown\n"
            "class Local:\n    def state(self):\n        return self.__dict__, json.__dict__, Shown.__name__\n",
        )
        self.assert_passes()

    def test_composition_roots_are_private_unshared_and_used(self) -> None:
        original = self.policy
        self.policy = 'composition_roots = ["acme.domain.api"]\n' + original
        self.assert_rejected(
            "architecture.toml: architecture-policy: "
            "composition root 'acme.domain.api' is a declared public module"
        )
        # A root whose imports would all pass anyway is a standing exemption nobody needs.
        self.policy = 'composition_roots = ["acme.entry"]\n' + original
        self.write("src/acme/entry.py", "import acme.domain.api\n")
        self.assert_rejected(
            "architecture.toml: architecture-policy: composition root 'acme.entry' uses no exemption"
        )
        self.write("src/acme/entry.py", "import acme.domain.internal\n")
        self.assert_passes()
        # Another package importing the root would carry its exempt imports back out.
        self.write("src/acme/sibling.py", "from acme.entry import acme\n")
        output = self.assert_rejected("src/acme/sibling.py:1: architecture-composition:")
        self.assertIn("'acme.sibling' imports composition root 'acme.entry'", output)
        self.write("src/acme/sibling.py", "")
        # So would a module of the root's own package, where imports are otherwise unchecked.
        self.policy = 'composition_roots = ["acme.adapter.internal", "acme.entry"]\n' + original
        self.write("src/acme/adapter/internal.py", "import acme.domain.internal\n")
        self.write("src/acme/adapter/api.py", "from .internal import acme\n")
        output = self.assert_rejected("src/acme/adapter/api.py:1: architecture-composition:")
        self.assertNotIn("architecture-visibility", output)
        self.write(
            "architecture-baseline.toml",
            VERSION + '\n[[violations]]\nimporter = "acme.adapter.api"\nimporter_role = "adapter"\n'
            'target_role = "adapter"\nrule = "composition"\nkind = "runtime-import"\ncount = 1\n'
            'imports = ["acme.adapter.internal"]\nreason = "Move the wiring out of the facade."\n',
        )
        self.assert_passes()
        self.write("src/acme/adapter/api.py", "")
        self.assert_rejected("architecture-baseline-stale")
        (self.root / "architecture-baseline.toml").unlink()
        # A root may import a root, and needing that is itself a use of the exemption.
        self.write("src/acme/entry.py", "import acme.adapter.internal\n")
        self.assert_passes()

    def test_every_python_file_is_scanned_or_declared_unchecked(self) -> None:
        self.write("scripts/tool.py", "import acme.domain.internal\n")
        output = self.assert_rejected("scripts/tool.py: architecture-unchecked:")
        self.assertEqual(output.count("architecture-unchecked"), 1)
        original = self.policy
        for pattern in ("scripts/**", "scripts/tool.py"):
            with self.subTest(pattern=pattern):
                self.policy = original + f'\n[unchecked]\n"{pattern}" = "Operator scripts nothing imports."\n'
                self.assert_passes()
        self.write(".gitignore", "build/\n")
        self.write("build/generated.py", "")
        self.assert_passes()
        (self.root / "scripts/tool.py").unlink()
        self.assert_rejected(
            "architecture.toml: architecture-policy: "
            "unchecked entry 'scripts/tool.py' matches no unscanned Python file"
        )
        # An entry over files a source root already scans exempts nothing, so it is stale too.
        self.policy = original + '\n[unchecked]\n"src/acme/domain/**" = "Scanned anyway."\n'
        self.assert_rejected("unchecked entry 'src/acme/domain/**' matches no unscanned Python file")
        for table, fragment in (
            ('"scripts/**" = ""', "unchecked.'scripts/**' must be a nonempty string"),
            ('"scripts/*.py" = "Glob."', "unchecked key must be an exact repository-relative path"),
            ('"../outside/**" = "Escape."', "unchecked key must be an exact repository-relative path"),
        ):
            with self.subTest(table=table):
                self.policy = original + f"\n[unchecked]\n{table}\n"
                self.assert_config_error(fragment)

    def test_excluded_file_needs_another_source_root_or_an_unchecked_entry(self) -> None:
        self.write("src/acme/vendored/tool.py", "")
        excluding = self.policy.replace('module = "acme"}', 'module = "acme", exclude = ["vendored/**"]}')
        self.policy = excluding
        self.assert_rejected("src/acme/vendored/tool.py: architecture-unchecked:")
        self.policy = excluding + '\n[unchecked]\n"src/acme/vendored/**" = "Vendored upstream copy."\n'
        self.assert_passes()
        self.policy = excluding.replace(
            'exclude = ["vendored/**"]}',
            'exclude = ["vendored/**"]}, {path = "src/acme/vendored", module = ""}',
        )
        self.policy += '\n[[packages]]\nname="tool"\nroot="tool"\nrole="domain"\npublic=false\n'
        self.assert_passes()

    def test_loader_target_the_checker_cannot_read_needs_registration(self) -> None:
        register = '\n[dynamic_loading]\n"acme.adapter.internal" = "Loads plugins named in configuration."\n'
        original = self.policy
        for source in (
            'import importlib\nimportlib.import_module("acme.domain." + "internal")\n',
            "import importlib\nimportlib.import_module(name)\n",
            'import importlib\nimportlib.import_module(".internal", __package__)\n',
            'import importlib\nimportlib.import_module(*["acme.domain.internal"])\n',
            '__import__("acme.domain", fromlist=["internal"])\n',
            '__import__("domain.internal", globals(), locals(), [], 2)\n',
            "import pkgutil\npkgutil.resolve_name(target)\n",
            'from importlib.util import spec_from_file_location\nspec_from_file_location("hook", path)\n',
        ):
            with self.subTest(source=source):
                self.write("src/acme/adapter/internal.py", source)
                line = source.count("\n")
                self.assert_rejected(f"src/acme/adapter/internal.py:{line}: architecture-dynamic:")
                self.policy = original + register
                self.assert_passes()
                self.policy = original
        # A literal target is an import like any other: the gates apply, and registration is unneeded.
        for source, code in (
            ('import importlib\nimportlib.import_module(".internal", "acme.domain")\n', "visibility"),
            (
                'import importlib\nimportlib.import_module(name="..internal", package="acme.domain.api")\n',
                "visibility",
            ),
            ('import pkgutil\npkgutil.resolve_name("acme.domain.internal:SECRET")\n', "visibility"),
            ('import pkgutil\npkgutil.resolve_name("acme.domain.internal.SECRET.attribute")\n', "visibility"),
            ('import pkgutil\npkgutil.resolve_name("acme.domain:internal")\n', "visibility"),
            ('from pkgutil import resolve_name\nresolve_name("acme.domain.api:Hidden")\n', "api-contract"),
            ('import pkgutil\npkgutil.resolve_name("acme.absent:name")\n', "import"),
        ):
            with self.subTest(source=source):
                self.write("src/acme/adapter/internal.py", source)
                output = self.assert_rejected(f"src/acme/adapter/internal.py:2: architecture-{code}:")
                self.assertNotIn("architecture-dynamic", output)
        self.write("src/acme/domain/api.py", "Contract = object(); __all__ = ['Contract']\n")
        self.write(
            "src/acme/adapter/internal.py",
            'import importlib\nimport pkgutil\nimportlib.import_module("acme.domain.api")\n'
            'importlib.import_module(".api", "acme.domain")\npkgutil.resolve_name("acme.domain.api:Contract")\n'
            'pkgutil.resolve_name("json:loads")\n',
        )
        self.assert_passes()
        self.policy = original + register
        self.assert_rejected("src/acme/adapter/internal.py: architecture-stale:")

    def test_touching_the_import_path_needs_registration(self) -> None:
        register = '\n[dynamic_loading]\n"acme.adapter.internal" = "Adds the vendored plugin directory."\n'
        original = self.policy
        for source in (
            'import sys\nsys.path.insert(0, "src/acme")\n',
            'import sys\nsys.path.append("src/acme")\n',
            'import sys\nsys.path.extend(["src/acme"])\n',
            'import sys\nsys.path += ["src/acme"]\n',
            'import sys\nsys.path = ["src/acme"]\n',
            'import sys\nsys.path[0:0] = ["src/acme"]\n',
            'from sys import path\npath.insert(0, "src/acme")\n',
            'from sys import path as held\nheld += ["src/acme"]\n',
            "import sys as system\nheld = system.path\n",
            # Every module that imports sys exposes it as an attribute.
            'import os\nos.sys.path.insert(0, "src/acme")\n',
            "import importlib\nheld = importlib.sys.path\n",
            'from os import sys\nsys.path.append("src/acme")\n',
            "import sys\nsys.meta_path.append(finder)\n",
            "import sys\nsys.path_hooks.clear()\n",
            "from sys import meta_path\nmeta_path.clear()\n",
        ):
            with self.subTest(source=source):
                self.write("src/acme/adapter/internal.py", source)
                output = self.assert_rejected("src/acme/adapter/internal.py:2: architecture-dynamic:")
                self.assertIn(" can give first-party code a second import name", output)
                self.policy = original + register
                self.assert_passes()
                self.policy = original
        self.write(
            "src/acme/adapter/internal.py",
            'import sys\nfrom os import path\nsys.path_importer_cache\nsys.argv\npath.join("src", "acme")\n'
            "holder.sys.path\n",
        )
        self.assert_passes()
        self.policy = original + register
        self.assert_rejected("src/acme/adapter/internal.py: architecture-stale:")

    def commit(self) -> None:
        self.write("architecture.toml", self.policy)
        self.git("add", "--all")
        self.git("commit", "--quiet", "--allow-empty", "-m", "x")

    def assert_ratchet(self, filename: str, fragment: str) -> None:
        output = self.assert_rejected(f"{filename}: architecture-ratchet: {fragment}")
        self.assertIn("only a human committing with --no-verify may loosen it", output)

    def test_policy_may_not_loosen_past_a_commit(self) -> None:
        self.configure(
            'composition_roots = ["acme.entry"]\nroot_module_max_inbound_importers = 5\npackage_max_lines = 5000'
        )
        self.enable_api_budget(5)
        self.policy += "\n[roles.plugin]\nallowed_dependencies = []\n"
        self.write("src/acme/entry.py", EXEMPT_IMPORT)
        self.commit()
        self.assert_passes()
        committed = self.policy
        root = 'module = "acme"}'
        override = (
            '\n[file_overrides."src/acme/sibling.py"]\nallow_unbounded_inbound_imports=true\nreason="x"\n'
        )
        for loosened, finding in (
            (
                committed.replace('["acme.entry"]', '["acme.entry", "acme.sibling"]'),
                "composition_roots gained 'acme.sibling', which it did not hold at HEAD",
            ),
            (committed + override, "file_overrides gained 'src/acme/sibling.py'"),
            (
                committed + '\n[dynamic_loading]\n"acme.sibling" = "x"\n',
                "dynamic_loading gained 'acme.sibling'",
            ),
            (
                committed.replace(root, 'module = "acme", exclude = ["adapter/internal.py"]}'),
                "source_roots exclude gained 'src/acme/adapter/internal.py'",
            ),
            (
                committed + '\n[unchecked]\n"tools/absent.py" = "x"\n',
                "unchecked gained 'tools/absent.py', which it did not hold at HEAD",
            ),
            (
                committed.replace("[roles.plugin]\nallowed_dependencies = []", PLUGIN_ROLE),
                "roles.plugin.allowed_dependencies gained 'domain'",
            ),
            (
                committed.replace("importers = 5", "importers = 6"),
                "root_module_max_inbound_importers was 5 at HEAD and rose to 6",
            ),
            (
                committed.replace("root_module_max_inbound_importers = 5\n", ""),
                "root_module_max_inbound_importers was 5 at HEAD and is now unset",
            ),
            (
                committed.replace("api_max_exports = 5", "api_max_exports = 6"),
                "api_max_exports was 5 at HEAD and rose to 6",
            ),
        ):
            with self.subTest(finding=finding):
                self.policy = loosened
                self.assert_ratchet("architecture.toml", finding)
        # A role for each package would undo the rule that same-role peers are strangers.
        self.policy = committed + '\n[roles.extra]\nallowed_dependencies = ["domain"]\n'
        self.assert_ratchet("architecture.toml", "roles gained 'extra', which it did not hold at HEAD")

    def test_policy_may_always_tighten(self) -> None:
        tight = self.policy
        self.configure(
            'composition_roots = ["acme.entry", "acme.sibling"]\n'
            "root_module_max_inbound_importers = 5\npackage_max_lines = 5000"
        )
        self.enable_api_budget(5)
        self.policy = self.policy.replace('module = "acme"}', 'module = "acme", exclude = ["vendored/**"]}')
        self.policy += (
            f"\n{PLUGIN_ROLE}\n"
            '\n[file_overrides."src/acme/sibling.py"]\nallow_unbounded_inbound_imports=true\nreason="x"\n'
            '\n[dynamic_loading]\n"acme.entry" = "x"\n'
            '\n[unchecked]\n"src/acme/vendored/**" = "x"\n'
        )
        self.write("src/acme/vendored/copy.py", "")
        self.write("src/acme/entry.py", EXEMPT_IMPORT + "import importlib\nimportlib.import_module(name)\n")
        self.write("src/acme/sibling.py", EXEMPT_IMPORT)
        self.commit()
        self.assert_passes()
        # Every exemption, permission, and budget given back at once.
        (self.root / "src/acme/vendored/copy.py").unlink()
        self.write("src/acme/entry.py", EXEMPT_IMPORT)
        self.write("src/acme/sibling.py", "")
        self.policy = (
            'composition_roots = ["acme.entry"]\nroot_module_max_inbound_importers = 4\n'
            "package_max_lines = 4000\n" + tight.replace("api_max_exports = 50", "api_max_exports = 4")
        )
        self.assert_passes()

    def test_structure_may_not_be_redrawn_past_a_commit(self) -> None:
        self.configure('stdlib_only = true\nstandalone_modules = ["acme.sibling"]')
        self.commit()
        self.assert_passes()
        committed = self.policy
        domain = 'role = "domain"\npublic = true'
        absorbed = committed.replace("include_descendants = false\n", "").replace(
            f'[[packages]]\nname = "domain"\nroot = "acme.domain"\n{domain}\n', ""
        )
        for redrawn, findings in (
            (
                # Renaming the prefix would make every acme import look third-party.
                committed.replace('"acme', '"xacme').replace('path = "src/xacme"', 'path = "src/acme"'),
                ["source_roots scanned 'src/acme' as module 'acme' at HEAD and no longer does"],
            ),
            (
                absorbed,
                [
                    "package root 'acme.domain' was declared at HEAD and is not now",
                    "package 'acme' now owns its descendants, unlike at HEAD",
                ],
            ),
            (
                committed.replace(domain, domain.replace('"domain"', '"adapter"', 1)),
                ["package 'acme.domain' had role 'domain' at HEAD and now has role 'adapter'"],
            ),
            (
                committed.replace(
                    'root = "acme.entry"\nrole = "adapter"\npublic = false',
                    'root = "acme.entry"\nrole = "adapter"\npublic = true',
                ),
                ["package 'acme.entry' was private at HEAD and now exposes a public module"],
            ),
            (committed.replace("stdlib_only = true\n", ""), ["stdlib_only was on at HEAD and is now off"]),
            (
                committed.replace('standalone_modules = ["acme.sibling"]\n', ""),
                ["standalone_modules lost 'acme.sibling', which it held at HEAD"],
            ),
        ):
            with self.subTest(findings=findings):
                self.write("src/acme/entry.py", 'Entry = 1\n__all__ = ["Entry"]\n')
                self.policy = redrawn
                for finding in findings:
                    self.assert_ratchet("architecture.toml", finding)
        self.write("src/acme/entry.py", "")
        # Restating a root one level up names every module as before.
        self.policy = committed.replace('{path = "src/acme", module = "acme"}', '{path = "src", module = ""}')
        self.assert_passes()
        # A package may be carved out of another, and may go when its code goes.
        carved = '[[packages]]\nname = "carved"\nroot = "acme.adapter.internal"\nrole = "adapter"\npublic = false\n'
        gone = '[[packages]]\nname = "entry"\nroot = "acme.entry"\nrole = "adapter"\npublic = false\n'
        (self.root / "src/acme/entry.py").unlink()
        self.policy = committed.replace(gone, carved)
        self.assert_passes()

    def test_removed_policy_cannot_come_back_looser(self) -> None:
        self.commit()
        self.git("rm", "--cached", "--quiet", "architecture.toml")
        self.git("commit", "--quiet", "-m", "x")
        self.assert_ratchet(
            "architecture.toml", "architecture.toml is absent at HEAD, but an earlier commit held it"
        )

    def test_scanned_code_has_one_import_name_and_imports_nothing_unchecked(self) -> None:
        (self.root / "src/zdomain").symlink_to(self.root / "src/acme/domain", target_is_directory=True)
        output = self.assert_rejected("src/zdomain: architecture-unchecked:")
        self.assertIn("symlink to scanned code gives it a second import name", output)
        (self.root / "src/zdomain").unlink()
        self.policy += '\n[unchecked]\n"scripts/**" = "Operator scripts."\n'
        self.write("scripts/blob.py", "")
        self.assert_passes()
        self.write("src/acme/entry.py", "import scripts.blob\n")
        output = self.assert_rejected("architecture-unchecked: 'scripts.blob' is unchecked code")
        self.assertIn("src/acme/entry.py:1:", output)

    def test_violation_debt_may_not_grow_past_a_commit(self) -> None:
        entry = """
[[violations]]
importer = "acme.adapter.api"
importer_role = "adapter"
target_role = "domain"
rule = "visibility"
kind = "runtime-import"
count = 1
imports = ["acme.domain.internal"]
reason = "Migrate caller with domain facade."
"""
        source = "import acme.domain.internal\n"
        self.write("src/acme/adapter/api.py", source * 2)
        doubled = entry.replace("count = 1", "count = 2").replace(
            '["acme.domain.internal"]', '["acme.domain.internal", "acme.domain.internal"]'
        )
        self.write("architecture-baseline.toml", VERSION + doubled)
        self.commit()
        self.assert_passes()
        # Paying debt down is free.
        self.write("src/acme/adapter/api.py", source)
        self.write("architecture-baseline.toml", VERSION + entry)
        self.assert_passes()
        self.commit()
        # Recording the import again is growth, though the first commit once held as much.
        self.write("src/acme/adapter/api.py", source * 2)
        self.write("architecture-baseline.toml", VERSION + doubled)
        self.assert_ratchet(
            "architecture-baseline.toml",
            "violations entry ('acme.adapter.api', 'adapter', 'domain', 'visibility', 'runtime-import') "
            "recorded 1 import(s) at HEAD and now records 2, gaining acme.domain.internal",
        )
        self.write("src/acme/adapter/api.py", source)
        self.write("src/acme/adapter/internal.py", source)
        self.write(
            "architecture-baseline.toml",
            VERSION + entry + entry.replace("acme.adapter.api", "acme.adapter.internal"),
        )
        self.assert_ratchet(
            "architecture-baseline.toml",
            "violations entry ('acme.adapter.internal', 'adapter', 'domain', 'visibility', 'runtime-import') "
            "is new since HEAD, with 1 import(s)",
        )
        # The composition rule is held like the two gates.
        self.write("src/acme/adapter/internal.py", "")
        self.write("src/acme/sibling.py", "import acme.entry\n")
        self.write("src/acme/entry.py", EXEMPT_IMPORT)
        self.configure('composition_roots = ["acme.entry"]')
        composition = (
            entry.replace("acme.adapter.api", "acme.sibling")
            .replace('target_role = "domain"', 'target_role = "adapter"')
            .replace('"visibility"', '"composition"')
            .replace("acme.domain.internal", "acme.entry")
        )
        self.write("architecture-baseline.toml", VERSION + entry + composition)
        self.assert_ratchet(
            "architecture-baseline.toml",
            "violations entry ('acme.sibling', 'adapter', 'adapter', 'composition', 'runtime-import') "
            "is new since HEAD, with 1 import(s)",
        )

    def test_budget_debt_may_not_grow_past_a_commit(self) -> None:
        exports = '[[api_exports]]\nmodule="acme.{}.api"\ncount={}\nreason="Split the facade."\n'
        importers = (
            '[[root_module_inbound_imports]]\npath="src/acme/shared.py"\ncount={}\nreason="Move inward."\n'
        )
        self.policy += '\n[[packages]]\nname="shared"\nroot="acme.shared"\nrole="domain"\npublic=true\n'
        self.write("src/acme/shared.py", facade(1))
        self.configure('composition_roots = ["acme.entry"]')
        self.write("src/acme/entry.py", EXEMPT_IMPORT + "from acme.shared import name_0\n")
        self.write("src/acme/sibling.py", "import acme.shared\n")
        self.write("src/acme/adapter/internal.py", "from acme.domain.api import name_0, name_1, name_2\n")
        self.write("src/acme/domain/api.py", facade(3))
        self.commit()
        # A budget switched on or lowered after the commit records the debt it finds: tightening is free.
        self.enable_api_budget(2)
        self.configure("root_module_max_inbound_importers = 1")
        baseline = VERSION + "\n" + exports.format("domain", 3) + importers.format(2)
        self.write("architecture-baseline.toml", baseline)
        self.assert_passes()
        self.commit()

        self.write("src/acme/domain/api.py", facade(4))
        self.write("architecture-baseline.toml", baseline.replace("count=3", "count=4"))
        self.assert_ratchet(
            "architecture-baseline.toml", "api_exports entry 'acme.domain.api' was 3 at HEAD and rose to 4"
        )
        self.write("src/acme/domain/api.py", facade(3))
        self.write("src/acme/adapter/internal.py", "import acme.shared\n")
        self.write("architecture-baseline.toml", baseline.replace("count=2", "count=3"))
        self.assert_ratchet(
            "architecture-baseline.toml",
            "root_module_inbound_imports entry 'src/acme/shared.py' was 2 at HEAD and rose to 3",
        )
        self.write("src/acme/adapter/internal.py", "from acme.domain.api import name_0, name_1, name_2\n")
        # A second facade cannot buy its way past a limit that was already in force.
        self.write("src/acme/adapter/api.py", facade(3))
        self.write("architecture-baseline.toml", baseline + exports.format("adapter", 3))
        self.assert_ratchet(
            "architecture-baseline.toml",
            "api_exports entry 'acme.adapter.api' is new since HEAD, with count 3",
        )
        # A lowered limit may record what was legal under the old one, and nothing wider.
        self.write(
            "src/acme/entry.py",
            "from acme.shared import name_0\nfrom acme.adapter.api import name_0, name_1\n",
        )
        self.write("src/acme/adapter/api.py", facade(2))
        self.policy = self.policy.replace("api_max_exports = 2", "api_max_exports = 1")
        self.write("architecture-baseline.toml", baseline + exports.format("adapter", 2))
        self.assert_passes()
        self.write("src/acme/adapter/api.py", facade(3))
        self.write("architecture-baseline.toml", baseline + exports.format("adapter", 3))
        self.assert_ratchet("architecture-baseline.toml", "api_exports entry 'acme.adapter.api' is new")
        # Shrinking and removing entries is free.
        self.write(
            "src/acme/entry.py", "from acme.shared import name_0\nfrom acme.adapter.api import name_0\n"
        )
        self.write("src/acme/adapter/internal.py", "from acme.domain.api import name_0, name_1\n")
        self.write("src/acme/adapter/api.py", facade(1))
        self.write("src/acme/domain/api.py", facade(2))
        self.write("src/acme/sibling.py", "")
        self.write("architecture-baseline.toml", VERSION + "\n" + exports.format("domain", 2))
        self.assert_passes()

    def test_adopting_the_tool_or_a_new_major_may_record_debt(self) -> None:
        entry = '\n[[api_exports]]\nmodule="acme.domain.api"\ncount=3\nreason="Split the facade."\n'
        self.write("src/acme/domain/api.py", facade(3))
        self.enable_api_budget(1)
        self.write("src/acme/entry.py", "from acme.domain.api import name_0, name_1, name_2\n")
        adopted = self.policy
        # No commit holds the policy, then one holds it under another major version.
        for committed in (None, adopted.replace(VERSION, f"version = {MAJOR - 1}")):
            with self.subTest(committed=committed):
                self.git("add", "src")
                if committed is not None:
                    self.write("architecture.toml", committed)
                    self.git("add", "architecture.toml")
                self.git("commit", "--quiet", "--allow-empty", "-m", "x")
                self.policy = adopted
                self.write("architecture-baseline.toml", VERSION + entry)
                self.assert_passes()
                (self.root / "architecture-baseline.toml").unlink()
        # Once committed under this version, the same policy binds.
        self.commit()
        self.write("architecture-baseline.toml", VERSION + entry)
        self.assert_ratchet("architecture-baseline.toml", "api_exports entry 'acme.domain.api' is new")

    def test_history_without_a_usable_base_fails_closed(self) -> None:
        self.commit()
        self.git("branch", "--move", "trunk")
        self.assert_config_error("cannot find base ref origin/main or main")
        self.assert_config_error("pass --base REF", "--base", "absent")
        self.assert_config_error("cannot find base ref -n", "--base=-n")
        self.assert_passes("--base", "trunk")
        self.git("checkout", "--quiet", "-b", "feature")
        self.commit()
        self.commit()
        # A shallow clone holds both refs but not the history that joins them.
        clone = self.root.with_name(f"{self.root.name}-shallow")
        self.addCleanup(shutil.rmtree, clone, ignore_errors=True)
        self.git("clone", "--quiet", "--depth=1", "--no-single-branch", self.root.as_uri(), str(clone))
        result = self.cli(clone, "--base", "origin/trunk")
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("share no commit in this clone; fetch full history", result.stdout)

    def test_branch_answers_to_its_fork_point_not_the_base_tip(self) -> None:
        loose = self.policy
        self.configure('composition_roots = ["acme.entry", "acme.sibling"]')
        forked = self.policy
        for filename in ("entry", "sibling"):
            self.write(f"src/acme/{filename}.py", EXEMPT_IMPORT)
        self.commit()
        self.git("checkout", "--quiet", "-b", "feature")
        self.commit()
        self.git("checkout", "--quiet", "main")
        self.policy = f'composition_roots = ["acme.entry"]\n{loose}'
        self.commit()
        # main tightened after the fork; the branch never loosened anything.
        self.git("checkout", "--quiet", "feature")
        self.policy = forked
        self.assert_passes()
        # A loosening already committed on the branch is still caught at the fork point.
        self.policy = forked.replace('"acme.sibling"]', '"acme.sibling", "acme.adapter.internal"]')
        self.commit()
        output = self.assert_rejected("architecture.toml: architecture-ratchet:")
        self.assertIn("did not hold at the merge-base with main", output)
        self.assertNotIn("did not hold at HEAD", output)

    def test_ratchet_reads_history_for_a_root_below_the_repository_top(self) -> None:
        self.policy = f"""{VERSION}
api_max_exports = 5
source_roots = [{{path = "src", module = ""}}]
[roles.core]
allowed_dependencies = []
[[packages]]
name = "pkg"
root = "pkg"
role = "core"
public = false
"""
        nested = self.root / "nested"
        self.write("nested/src/pkg/__init__.py", "")
        self.write("nested/architecture.toml", self.policy)
        self.git("add", "--all")
        self.git("commit", "--quiet", "-m", "x")
        result = self.cli(nested)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.write("nested/architecture.toml", self.policy.replace("exports = 5", "exports = 6"))
        result = self.cli(nested)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("architecture.toml: architecture-ratchet: api_max_exports was 5 at HEAD", result.stdout)
        self.write("outside.toml", self.policy)
        for outside in (("--policy", "../outside.toml"), ("--baseline", "../absent.toml")):
            result = self.cli(nested, *outside)
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertIn("must be inside the repository", result.stdout)

    def package_lines(self, **ceilings: int) -> None:
        """Record a ceiling for each named ``acme`` package."""
        entry = '[[package_lines]]\npackage="acme.{}"\nlines={}\nreason="Split out parsing."\n'
        entries = "".join(entry.format(*item) for item in ceilings.items())
        self.write("architecture-baseline.toml", f"{VERSION}\n{entries}")

    def test_package_line_budget_counts_code_and_holds_a_ceiling(self) -> None:
        # Every count is two above internal.py: the fixture facade holds two statements.
        self.configure("package_max_lines = 500")
        self.write("src/acme/domain/internal.py", "# comment\n\n" + code(498))
        self.assert_passes()
        self.write("src/acme/domain/internal.py", code(499))
        output = self.assert_rejected("src/acme/domain/__init__.py: architecture-package-size:")
        self.assertIn("package 'acme.domain' has 501 code lines; limit is 500", output)
        self.package_lines(domain=1000)
        self.assert_passes()
        self.write("src/acme/domain/internal.py", code(998))
        self.assert_passes()
        self.write("src/acme/domain/internal.py", code(999))
        self.assert_rejected("has 1001 code lines; its recorded ceiling is 1000")
        self.write("src/acme/domain/internal.py", "")
        self.assertIn("remove it", self.assert_rejected("architecture-baseline-stale"))
        self.policy = self.policy.replace("package_max_lines = 500\n", "")
        self.assert_rejected("package_lines entries require package_max_lines")
        self.configure("package_max_lines = 499")
        self.assert_config_error("package_max_lines must be at least 500")

    def test_package_line_ceiling_is_the_count_rounded_up_to_a_step(self) -> None:
        self.configure("package_max_lines = 500")
        self.write("src/acme/domain/internal.py", code(499))
        # Neither the exact count nor a roomier multiple: one value is valid.
        for ceiling in (501, 1500):
            with self.subTest(ceiling=ceiling):
                self.package_lines(domain=ceiling)
                output = self.assert_rejected("architecture-baseline.toml: architecture-baseline-stale:")
                self.assertIn(f"entry 'acme.domain' is {ceiling} for 501 code lines; set it to 1000", output)
        # A package that shrinks past a step must take its ceiling down with it.
        self.write("src/acme/domain/internal.py", code(1199))
        self.package_lines(domain=1500)
        self.assert_passes()
        self.write("src/acme/domain/internal.py", code(998))
        self.assert_rejected("entry 'acme.domain' is 1500 for 1000 code lines; set it to 1000")

    def test_package_line_ceilings_only_go_down(self) -> None:
        self.configure("package_max_lines = 1000")
        self.write("src/acme/domain/internal.py", code(999))
        self.package_lines(domain=1500)
        self.assert_passes()
        self.commit()
        self.assert_passes()
        self.write("src/acme/domain/internal.py", code(1499))
        self.package_lines(domain=2000)
        output = self.assert_rejected("architecture-baseline.toml: architecture-ratchet:")
        self.assertIn("package-line ceilings total 2000, above the 1500 allowed by HEAD", output)
        self.write("src/acme/domain/internal.py", code(999))
        self.package_lines(domain=1500)
        for loosened, finding in (
            ("package_max_lines = 1001", "package_max_lines was 1000 at HEAD and rose to 1001"),
            ("", "package_max_lines was 1000 at HEAD and is now unset"),
        ):
            with self.subTest(loosened=loosened):
                committed = self.policy
                self.policy = self.policy.replace("package_max_lines = 1000", loosened)
                self.assert_rejected(f"architecture.toml: architecture-ratchet: {finding}")
                self.policy = committed
        # A second package cannot buy its way past a limit that was already in force.
        self.write("src/acme/adapter/internal.py", code(999))
        self.package_lines(domain=1500, adapter=1500)
        self.assert_rejected("package-line ceilings total 3000, above the 2000 allowed by HEAD")
        # A package that shrinks under the limit does not hand its ceiling to another.
        self.write("src/acme/domain/internal.py", "")
        self.package_lines(adapter=1500)
        self.assert_rejected("package-line ceilings total 1500, above the 1498 allowed by HEAD")
        # A package that is gone does: the code moved, so its debt moved with it.
        shutil.rmtree(self.root / "src/acme/domain")
        domain = '[[packages]]\nname = "domain"\nroot = "acme.domain"\nrole = "domain"\npublic = true\n'
        self.assertIn(domain, self.policy)
        self.policy = self.policy.replace(domain, "")
        self.assert_passes()
        # A lowered limit may bring in packages that were legal before, at no more than the old limit.
        self.policy = self.policy.replace("package_max_lines = 1000", "package_max_lines = 500")
        self.write("src/acme/entry.py", code(1200))
        self.package_lines(adapter=1500, entry=1500)
        self.assert_rejected("package-line ceilings total 3000, above the 2000 allowed by HEAD")
        self.write("src/acme/entry.py", code(600))
        self.package_lines(adapter=1500, entry=1000)
        self.assert_passes()

    def test_split_may_round_each_new_ceiling_up_one_step(self) -> None:
        self.configure("package_max_lines = 500")
        self.write("src/acme/domain/internal.py", code(1098))
        self.package_lines(domain=1500)
        self.commit()
        self.assert_passes()
        # Two halves of 550 lines each round up to 1000: one step more than the whole did.
        self.write("src/acme/domain/internal.py", code(548))
        self.write("src/acme/adapter/internal.py", code(548))
        self.package_lines(domain=1000, adapter=1000)
        self.assert_passes()
        self.write("src/acme/entry.py", code(501))
        self.package_lines(domain=1000, adapter=1000, entry=1000)
        self.assert_rejected("package-line ceilings total 3000, above the 2500 allowed by HEAD")

    def test_statements_joined_on_one_line_count_separately(self) -> None:
        self.configure("package_max_lines = 500")
        self.write("src/acme/domain/internal.py", "; ".join(["A = 1"] * 600) + "\n")
        self.assert_rejected("package 'acme.domain' has 602 code lines; limit is 500")

    def test_api_budget_counts_declared_exports(self) -> None:
        self.write("src/acme/entry.py", "from acme.domain.api import a, b\n")
        self.enable_api_budget(2)
        self.write(
            "src/acme/domain/api.py", "import os\nimport json\nimport ast\na = b = 1\n__all__ = ['a', 'b']\n"
        )
        self.assert_passes()
        self.write("src/acme/domain/api.py", "a = b = c = 1\n__all__ = ['a', 'b', 'c']\n")
        output = self.assert_rejected("src/acme/domain/api.py: architecture-api-width:")
        self.assertIn("exports 3 names; limit is 2", output)
        self.assertEqual(output.count("architecture-api-width"), 1)

    def test_api_budget_baseline_ratchets(self) -> None:
        self.enable_api_budget(1)
        entry = VERSION + '\n[[api_exports]]\nmodule="acme.domain.api"\ncount=3\nreason="Split the facade."\n'
        self.write("src/acme/entry.py", "from acme.domain.api import a, b, c\n")
        bound = "a = b = c = d = 1\n"
        self.write("src/acme/domain/api.py", bound + "__all__ = ['a', 'b', 'c']\n")
        self.assert_rejected("architecture-api-width")
        self.write("architecture-baseline.toml", entry)
        self.assert_passes()
        self.write("src/acme/domain/api.py", bound + "__all__ = ['a', 'b', 'c', 'd']\n")
        output = self.assert_rejected("exports 4 names; limit is 1")
        self.assertNotIn("architecture-baseline-stale", output)
        self.write("src/acme/domain/api.py", bound + "__all__ = ['a', 'b']\n")
        output = self.assert_rejected("architecture-baseline.toml: architecture-baseline-stale:")
        self.assertIn("shrink the entry", output)
        self.write("src/acme/domain/api.py", bound + "__all__ = ['a']\n")
        output = self.assert_rejected("architecture-baseline.toml: architecture-baseline-stale:")
        self.assertIn("remove it", output)
        # An untrustworthy __all__ hides the count, so it cannot prove the entry stale.
        self.write("src/acme/domain/api.py", "__all__ = [*NAMES]\n")
        self.assertNotIn("architecture-baseline-stale", self.assert_rejected("architecture-api-all"))
        self.write("architecture-baseline.toml", entry.replace("acme.domain.api", "acme.domain.absent"))
        self.write("src/acme/domain/api.py", "")
        self.assertIn("remove it", self.assert_rejected("architecture-baseline-stale"))

    def test_api_budget_configuration_fails_closed(self) -> None:
        entry = '[[api_exports]]\nmodule="acme.domain.api"\ncount=3\nreason="Split the facade."\n'
        budgeted = self.policy
        self.policy = budgeted.replace("api_max_exports = 50\n", "")
        self.assert_config_error("policy is missing field(s): api_max_exports")
        self.policy = budgeted
        self.enable_api_budget(1)
        for baseline, fragment in (
            (VERSION + "\n" + entry * 2, "duplicate api-export entry 'acme.domain.api'"),
            (VERSION + "\n" + entry.replace("count=3", "count=0"), "api_exports[0].count"),
            (VERSION + "\n" + entry.replace("Split the facade.", ""), "api_exports[0].reason"),
            (VERSION + "\n" + entry.replace("acme.domain.api", "src/api.py"), "api_exports[0].module"),
            (VERSION + "\n" + entry + "path='src'\n", "api_exports[0] has unknown field(s): path"),
        ):
            with self.subTest(fragment=fragment):
                self.write("architecture-baseline.toml", baseline)
                self.assert_config_error(fragment)
        (self.root / "architecture-baseline.toml").unlink()
        for value in ("0", "true", '"3"'):
            with self.subTest(value=value):
                self.policy = self.policy.replace("api_max_exports = 1", f"api_max_exports = {value}")
                self.assert_config_error("api_max_exports must be a positive integer")
                self.policy = self.policy.replace(f"api_max_exports = {value}", "api_max_exports = 1")

    def test_one_level_families_do_not_expose_internal_descendants(self) -> None:
        self.policy += '\n[[package_families]]\nname="plugins"\nroot_pattern="acme.plugins.*"\nrole="adapter"\npublic=true\n'
        for filename in ("__init__", "api", "internal", "nested/__init__"):
            self.write(f"src/acme/plugins/example/{filename}.py", "")
        self.assert_passes()
        self.write("src/acme/domain/api.py", "Contract = object(); __all__ = ['Contract']\n")
        self.write("src/acme/plugins/example/api.py", "from acme.domain.api import Contract\n")
        self.assert_passes()
        self.write("src/acme/entry.py", "import acme.plugins.example.internal\n")
        self.assert_rejected("architecture-visibility")
        self.policy = self.policy.replace('root_pattern="acme.plugins.*"', 'root_pattern="acme.plugins.**"')
        self.assert_rejected("architecture configuration")

    def nest(self) -> None:
        """Partition ``acme.domain`` into ``store`` and ``rules``, with ``index`` nested inside ``store``."""
        for filename in (
            "store/__init__",
            "store/api",
            "store/internal",
            "store/index/__init__",
            "store/index/api",
            "store/index/deep",
            "rules/__init__",
            "rules/api",
        ):
            self.write(f"src/acme/domain/{filename}.py", "")
        for name in ("store", "rules", "store.index"):
            self.policy += f'[[packages]]\nname = "{name}"\nroot = "acme.domain.{name}"\npublic = true\nallowed_dependencies = []\n'

    def allow_sibling(self, source: str, target: str) -> None:
        marker = f'root = "acme.domain.{source}"\npublic = true\nallowed_dependencies = '
        self.assertIn(marker + "[]", self.policy)
        self.policy = self.policy.replace(marker + "[]", marker + f'["{target}"]')

    def test_one_layer_pattern_constrains_two_domains_independently_of_sibling_grants(self) -> None:
        layers = {
            "types": [],
            "config": ["types"],
            "repo": ["types"],
            "service": ["types", "config", "repo"],
            "runtime": ["types", "service"],
            "interface": ["types", "runtime"],
        }
        for layer, targets in layers.items():
            self.policy += f"[patterns.layered.layers.{layer}]\nallowed_dependencies = {targets!r}\n"
        self.policy += """
[domains.conversations]
pattern = "layered"
[domains.workflows]
pattern = "layered"
allowed_dependencies = ["conversations"]
allowed_contracts.types = ["acme.domain.conversations_types"]
allowed_contracts.runtime = ["acme.domain.conversations_runtime"]
"""
        imports: dict[str, list[str]] = {}
        for domain in ("conversations", "workflows"):
            for layer, targets in layers.items():
                name = f"{domain}_{layer}"
                siblings = [f"{domain}_{target}" for target in targets]
                contract = layer in {"types", "runtime"}
                if domain == "workflows" and contract:
                    siblings.append(f"conversations_{layer}")
                imports[name] = siblings
                self.policy += (
                    f'[[packages]]\nname = "{name}"\nroot = "acme.domain.{name}"\npublic = true\n'
                    f'domain = "{domain}"\nlayer = "{layer}"\ncontract = {str(contract).lower()}\n'
                    f"allowed_dependencies = {siblings!r}\n"
                )
                self.write(f"src/acme/domain/{name}/__init__.py", "")
                self.write(
                    f"src/acme/domain/{name}/api.py",
                    "".join(f"from ..{target} import api\n" for target in siblings),
                )
        # Exercise entry through real operations as well as all module edges.
        self.policy += """
[[packages]]
name = "http"
root = "acme.domain.http"
public = true
allowed_dependencies = ["workflows_runtime"]
[[packages]]
name = "provider"
root = "acme.domain.provider"
public = true
allowed_dependencies = ["workflows_types"]
"""
        for adapter in ("http", "provider"):
            self.write(f"src/acme/domain/{adapter}/__init__.py", "")
        self.write("src/acme/domain/http/api.py", "from ..workflows_runtime.api import launch\n")
        self.write("src/acme/domain/provider/api.py", "from ..workflows_types.api import Request\n")
        for layer, addition in {
            "types": "class Request: pass\n__all__ = ['Request']\n",
            "service": "def admit(request): return True\n__all__ = ['admit']\n",
            "runtime": (
                "from ..workflows_service.api import admit\n"
                "def launch(request): return admit(request)\n__all__ = ['launch']\n"
            ),
        }.items():
            self.write(
                f"src/acme/domain/workflows_{layer}/api.py",
                "".join(f"from ..{name} import api\n" for name in imports[f"workflows_{layer}"]) + addition,
            )
        self.assert_passes()
        prior = self.policy
        self.policy = self.policy.replace(
            'allowed_dependencies = ["workflows_runtime"]',
            'allowed_dependencies = ["workflows_runtime", "workflows_service"]',
        )
        self.write("src/acme/domain/http/shortcut.py", "from ..workflows_service.api import admit\n")
        self.assert_rejected("http/shortcut.py:1: architecture-pattern:")
        self.policy = prior
        self.write("src/acme/domain/http/shortcut.py", "")
        self.assert_passes()

        # Hold visibility, sibling and domain grants open. Only the importing layer changes.
        self.policy = self.policy.replace(
            "contract = true\nallowed_dependencies = ['conversations_types']",
            "contract = true\nallowed_dependencies = ['conversations_types', 'conversations_runtime']",
        )
        self.write(
            "src/acme/domain/workflows_types/check.py",
            "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from ..conversations_runtime import api\n",
        )
        output = self.assert_rejected(
            "workflows_types/check.py:3: architecture-pattern:", "type-checking-import"
        )
        self.assertNotIn("architecture-internal-dependency", output)

        # Exercise every ordered pair. Even when sibling or cycle checks also fail,
        # the pattern gate must independently diagnose exactly the forbidden edges.
        expected = set()
        for source, permitted in imports.items():
            path = f"src/acme/domain/{source}/check.py"
            self.write(path, "".join(f"from ..{target} import api\n" for target in imports))
            expected.update(
                f"{path}:{line}"
                for line, target in enumerate(imports, 1)
                if target != source and target not in permitted
            )
        output = self.assert_rejected("architecture-pattern:")
        actual = {
            line.split(": architecture-pattern:")[0]
            for line in output.splitlines()
            if ": architecture-pattern:" in line
        }
        self.assertEqual(actual, expected)

    def assign_layer(self, package: str, domain: str, layer: str) -> None:
        marker = f'name = "{package}"\n'
        self.assertIn(marker, self.policy)
        self.policy = self.policy.replace(marker, marker + f'domain = "{domain}"\nlayer = "{layer}"\n')

    def test_layer_exports_cannot_relay_another_units_symbols(self) -> None:
        self.press_pattern()
        self.assign_layer("domain", "books", "proof")
        self.assign_layer("adapter", "books", "print")
        self.policy = self.policy.replace('layer = "print"', 'layer = "print"\ncontract = true')
        self.policy = self.policy.replace(
            "[roles.domain]", '[roles.start]\nallowed_dependencies=["adapter"]\n[roles.domain]'
        )
        self.policy = self.policy.replace(
            'root = "acme.entry"\nrole = "adapter"', 'root = "acme.entry"\nrole = "start"'
        )
        self.write("src/acme/entry.py", "from acme.adapter.api import action\n")
        self.write("src/acme/domain/api.py", "def erase(): pass\n__all__ = ['erase']\n")
        self.write("src/acme/adapter/api.py", "from .internal import relay as action\n__all__ = ['action']\n")
        for source in (
            "from ..domain.api import erase as relay",
            "from importlib import import_module as load\nrelay = load('acme.domain.api').erase",
            "from pkgutil import resolve_name\nrelay = resolve_name('acme.domain.api:erase')",
            "from ..domain import api as imported\ntemporary = imported.erase\nrelay: object = temporary",
            "from ..domain.api import erase\n@decorate\nasync def relay(): return erase",
            "import acme.domain.api as m\ndef relay(): return m.erase",
            "from ..domain.api import erase\nrelay = {'operations': [erase]}",
            "from ..domain.api import erase\nrelay = (None, {erase})",
            "from ..domain.api import erase\nrelay, _ = (erase, 1)",
            "from ..domain.api import erase\nclass relay: operation = erase",
            "from ..domain.api import erase\nclass relay: operation = staticmethod(erase)",
            "from ..domain.api import erase\nclass relay:\n    def capability(self): return erase",
            "from ..domain.api import erase\nclass relay:\n    @property\n    def ops(self): return [erase]",
            "from ..domain.api import erase\ndef relay(): return {'erase': erase}",
            "from ..domain.api import erase\nops = [erase]\ndef relay(): return ops",
            "from ..domain.api import erase\ndef relay():\n    result = erase\n    return result",
            "from ..domain.api import erase\ndef relay(ok):\n    if ok: return erase\n    return None",
            "def relay():\n    from ..domain.api import erase as operation\n    return operation",
            "from ..domain.api import erase\ndef relay():\n    with lock:\n        return erase",
            "from ..domain.api import erase\ndef relay():\n    try: return None\n    except ValueError: return erase",
            "from ..domain.api import erase\ndef relay(ok): return erase if ok else None",
            "from ..domain.api import erase\ndef relay():\n    audit()\n    return erase",
            "from ..domain.api import erase\nfrom types import SimpleNamespace as Box\ndef relay(): return Box(op=erase)",
            "from ..domain.api import erase\nfrom functools import partial\nrelay = partial(erase, 'x')",
            "from ..domain.api import erase\ndef relay(): return dict(operation=erase)",
            "from ..domain.api import erase\nfrom dataclasses import dataclass\n@dataclass(frozen=True)\nclass Receipt: op: object\ndef relay(): return Receipt(erase)",
            "from ..domain.api import erase\ndef relay():\n    result = [erase]\n    return result",
        ):
            with self.subTest(source=source):
                self.write("src/acme/adapter/internal.py", source + "\n")
                self.assert_rejected(
                    "src/acme/adapter/api.py:2: architecture-api-origin:", "acme.domain.api.erase"
                )
        self.write(
            "src/acme/adapter/internal.py", "from ..domain.api import erase\ndef relay(): return erase()\n"
        )
        self.assert_passes()
        for body in (
            "relay = {'result': erase()}",
            "_, relay = (erase, 'data')",
            "def relay():\n    result = erase()\n    return result",
            "def relay():\n    erase = 3\n    return erase",
            "def relay(erase):\n    result = erase\n    return result",
            "def relay():\n    result = erase\n    result = 3\n    return result",
            "def relay():\n    def local(): return erase\n    return local()",
            "def relay(): return use_callback(erase)",
            "from types import SimpleNamespace\ndef relay(): return SimpleNamespace(value=erase())",
            "from dataclasses import dataclass\n@dataclass\nclass Receipt: data: object\ndef relay(): return Receipt(erase())",
            "from dataclasses import dataclass\n@dataclass\nclass Worker: _op: object\ndef relay(): return Worker(erase)",
            "def relay(erase): return (erase,)",
            "class relay:\n    def operation(self): return erase()",
            "class relay:\n    def operation(self, erase): return {'value': erase}",
        ):
            with self.subTest(body=body):
                self.write("src/acme/adapter/internal.py", f"from ..domain.api import erase\n{body}\n")
                self.assert_passes()
        self.write("src/acme/domain/api.py", "class Vault:\n    def erase(self): pass\n__all__ = ['Vault']\n")
        for body in (
            "class relay:\n    def __init__(self, root): self.store = Vault(root)",
            "class relay:\n    def __init__(instance): instance.read: object = Vault",
            "class relay:\n    def __init__(self): self.ops = [Vault()]",
            "class relay:\n    @property\n    def store(self): return Vault()",
            "class relay: store = Vault()",
            "make = Vault\ndef relay(): return make()",
            "relay = Vault()",
            "class relay(Vault): pass",
            "class relay:\n    from ..domain.api import Vault as store",
            "class relay:\n    from ..domain.api import Vault as _v\n    store = _v",
            "class relay(Vault[int]): pass",
            "class relay: op = staticmethod(Vault.erase)",
            "relay = Vault.erase",
            "def relay(): return Vault.erase",
            "def relay(): return Vault().erase",
            "class relay:\n    def __init__(self): self.op = Vault().erase",
        ):
            with self.subTest(body=body):
                self.write("src/acme/adapter/internal.py", f"from ..domain.api import Vault\n{body}\n")
                self.assert_rejected("architecture-api-origin", "acme.domain.api.Vault")
        for body in (
            "class relay:\n    def __init__(self): self._store = Vault()",
            "class relay:\n    def __init__(self, Vault): self.store = Vault()",
            "def relay(): return Vault().read()",
            "def relay(): return Vault().erase()",
            "class relay(list[Vault]): pass",
            "class relay:\n    from ..domain.api import Vault as _v",
            "def relay(Vault): return Vault().erase",
        ):
            with self.subTest(body=body):
                self.write("src/acme/adapter/internal.py", f"from ..domain.api import Vault\n{body}\n")
                self.assert_passes()
        self.policy = self.policy.replace('layer = "proof"', 'layer = "proof"\ncontract = true')
        self.write(
            "src/acme/adapter/internal.py", "from ..domain.api import Vault\ndef relay(): return Vault()\n"
        )
        self.assert_passes()
        self.policy = self.policy.replace('layer = "proof"\ncontract = true', 'layer = "proof"')
        self.write("src/acme/domain/api.py", "def erase(): pass\n__all__ = ['erase']\n")
        # Unassigned facades cannot launder domain exports either.
        self.policy = self.policy.replace('domain = "books"\nlayer = "print"\ncontract = true\n', "")
        self.policy = self.policy.replace('layer = "proof"', 'layer = "proof"\ncontract = true')
        self.write(
            "src/acme/adapter/api.py", "from acme.domain.api import erase as action\n__all__ = ['action']\n"
        )
        self.assert_rejected("architecture-api-origin", "acme.domain.api.erase")

    def test_inherited_unit_can_reexport_local_definitions_and_return_data(self) -> None:
        self.nest()
        self.press_pattern()
        self.assign_layer("domain", "books", "print")
        self.assign_layer("rules", "books", "proof")
        self.policy = self.policy.replace('layer = "print"', 'layer = "print"\ncontract = true')
        self.write("src/acme/domain/rules/api.py", "VERSION = 1\n__all__ = ['VERSION']\n")
        self.write("src/acme/domain/store/api.py", "class Page: pass\n__all__ = ['Page']\n")
        self.write(
            "src/acme/domain/api.py",
            "from .store.api import Page\nfrom .rules.api import VERSION\ndef version(): return VERSION\n__all__ = ['Page', 'version']\n",
        )
        self.write("src/acme/entry.py", "from acme.domain.api import Page, version\n")
        self.assert_passes()

    def test_private_importers_cannot_pass_another_units_module_as_a_value(self) -> None:
        self.press_pattern()
        self.assign_layer("domain", "books", "proof")
        self.policy = self.policy.replace('layer = "proof"', 'layer = "proof"\ncontract = true')
        self.write("src/acme/domain/api.py", "def erase(): pass\n__all__ = []\n")
        for use in ("alias = contract\nalias.erase()", "getattr(contract, 'erase')()", "invoke(contract)"):
            with self.subTest(use=use):
                self.write(
                    "src/acme/adapter/internal.py", f"from acme.domain import api as contract\n{use}\n"
                )
                self.assert_rejected("src/acme/adapter/internal.py:2: architecture-api-module:")
        self.write("src/acme/domain/api.py", "def action(): pass\n__all__ = ['action']\n")
        self.write(
            "src/acme/adapter/internal.py", "from acme.domain import api as contract\ncontract.action()\n"
        )
        self.assert_passes()

    def press_pattern(self) -> None:
        self.policy += """
[patterns.press.layers.proof]
allowed_dependencies = []
[patterns.press.layers.print]
allowed_dependencies = ["proof"]
[domains.books]
pattern = "press"
[domains.news]
pattern = "press"
"""

    def test_pattern_inheritance_is_not_a_new_layer_or_a_way_out(self) -> None:
        self.nest()
        self.press_pattern()
        self.assign_layer("store", "books", "print")
        self.assign_layer("rules", "books", "proof")
        self.write("src/acme/domain/store/internal.py", "import acme.domain.store.index.api\n")
        self.write(
            "src/acme/domain/store/index/deep.py",
            "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from ...rules import api\n",
        )
        self.assertNotIn("architecture-pattern", self.assert_rejected("architecture-internal-dependency"))
        self.allow_sibling("store", "rules")
        self.assert_passes()
        self.policy = self.policy.replace('layer = "proof"', 'layer = "print"')
        self.assert_rejected(
            "src/acme/domain/store/index/deep.py:3: architecture-pattern:", "type-checking-import"
        )

    def test_pattern_contract_needs_a_domain_edge_and_the_public_module(self) -> None:
        self.press_pattern()
        self.assign_layer("adapter", "news", "print")
        self.assign_layer("domain", "books", "proof")
        self.write("src/acme/adapter/api.py", "import acme.domain.api\n")
        self.write("src/acme/entry.py", "import acme.domain.api\n")
        self.policy += 'allowed_dependencies = ["books"]\n'
        self.assert_rejected(
            "src/acme/adapter/api.py:1: architecture-pattern:", "src/acme/entry.py:1: architecture-pattern:"
        )
        self.policy = self.policy.replace('layer = "proof"', 'layer = "proof"\ncontract = true')
        self.assert_rejected("architecture-pattern", "layer 'print'", "acme.domain")
        self.policy += 'allowed_contracts = {print = ["acme.domain"]}\n'
        self.assert_passes()
        allowed = self.policy
        self.policy = allowed.replace('allowed_dependencies = ["books"]', "")
        self.assert_rejected(
            "src/acme/adapter/api.py:1: architecture-pattern:", "domain 'news' does not allow domain 'books'"
        )
        self.policy = allowed
        self.configure('composition_roots = ["acme.entry"]')
        self.write("src/acme/entry.py", EXEMPT_IMPORT)
        self.assertNotIn("architecture-visibility", self.assert_rejected("architecture-pattern"))
        # Entering through the contract module cannot expose its unlisted names either.
        self.write("src/acme/entry.py", "from acme.domain.api import Contract\n")
        self.assert_rejected("src/acme/entry.py:1: architecture-api-contract:", "Contract")

    def test_contract_grants_select_source_layer_and_exact_root(self) -> None:
        self.press_pattern()
        self.assign_layer("adapter", "news", "print")
        self.assign_layer("domain", "books", "proof")
        self.policy = self.policy.replace('layer = "proof"', 'layer = "proof"\ncontract = true')
        self.policy += 'allowed_dependencies = ["books"]\nallowed_contracts = {print = ["acme.domain"]}\n'
        self.policy += """
[[packages]]
name = "second"
root = "acme.second"
public = true
role = "domain"
domain = "books"
layer = "proof"
contract = true
"""
        self.write("src/acme/second.py", "__all__ = []\n")
        path = "src/acme/adapter/internal.py"
        allowed = self.policy
        for source in (
            "from acme.domain import api\n",
            "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    import acme.domain.api\n",
            "from importlib import import_module\nimport_module('acme.domain.api').__name__\n",
        ):
            with self.subTest(source=source):
                self.policy = allowed
                self.write(path, source)
                self.assert_passes()
                self.policy = allowed.replace('layer = "print"', 'layer = "proof"', 1)
                self.assert_rejected("architecture-pattern", "layer 'proof'", "acme.domain")
        self.policy = allowed
        self.write(path, "import acme.second\n")
        self.assert_rejected("architecture-pattern", "layer 'print'", "acme.second")
        self.write(path, "import acme.domain.api\n")
        self.commit()
        for wider in ('print = ["acme.domain", "acme.second"]', 'proof = ["acme.domain"]'):
            self.policy = allowed.replace('print = ["acme.domain"]', wider)
            self.assert_rejected("architecture-ratchet", "allowed_contracts")

    def test_contract_grants_validate_names_and_cannot_bypass_composition(self) -> None:
        self.press_pattern()
        self.assign_layer("adapter", "news", "print")
        self.assign_layer("domain", "books", "proof")
        self.policy += 'allowed_dependencies = ["books"]\n'
        valid = self.policy
        for grant, problem in (
            ('ghost = ["acme.domain"]', "unknown layer"),
            ('proof = ["acme.*"]', "exact dotted"),
            ('proof = ["acme.domain", "acme.domain"]', "duplicate"),
        ):
            self.policy = valid + f"allowed_contracts = {{{grant}}}\n"
            self.assert_config_error(problem)
        for root in ("acme.domain", "acme.entry", "acme.missing"):
            self.policy = valid + f'allowed_contracts = {{print = ["{root}"]}}\n'
            self.assert_rejected("architecture-policy", root, "contract")
        self.policy = valid.replace('layer = "proof"', 'layer = "proof"\ncontract = true')
        self.configure('composition_roots = ["acme.adapter.internal"]')
        self.write("src/acme/adapter/internal.py", "import acme.domain.api\n")
        self.assert_rejected("architecture-pattern", "layer 'print'")

    def test_pattern_family_contract_does_not_expose_nested_packages(self) -> None:
        self.press_pattern()
        self.policy += """
[[package_families]]
name = "editions"
root_pattern = "acme.editions.*"
role = "domain"
public = true
domain = "books"
layer = "proof"
contract = true
[[packages]]
name = "index"
root = "acme.editions.local.index"
public = true
allowed_dependencies = []
"""
        for filename in ("__init__", "api", "index/__init__", "index/api"):
            self.write(f"src/acme/editions/local/{filename}.py", "")
        self.write("src/acme/editions/national/__init__.py", "")
        self.write("src/acme/editions/national/api.py", "")
        self.write("src/acme/entry.py", "import acme.editions.local.api\n")
        self.assert_passes()
        held = self.policy
        self.configure('composition_roots = ["acme.entry"]')
        self.write("src/acme/entry.py", "import acme.editions.local.index.api\n")
        self.assert_rejected("architecture-pattern", "public contract")
        self.policy = held
        self.write("src/acme/entry.py", "")
        # Each family member owns its own unit. Its child cannot silently become another one.
        self.write("src/acme/editions/local/api.py", "import acme.editions.national.api\n")
        self.assert_rejected("architecture-pattern", "does not allow layer 'proof'")
        self.write("src/acme/editions/local/api.py", "")
        self.commit()
        self.assign_layer("index", "books", "proof")
        self.assert_rejected("architecture-ratchet:", "acme.editions.local.index")
        self.policy = held
        self.assign_layer("index", "news", "print")
        self.assert_rejected("architecture-policy", "must stay in that domain")
        self.policy = held.replace(
            "public = true\nallowed_dependencies = []", 'public = true\nrole = "domain"'
        )
        self.assert_rejected("architecture-policy", "must stay in that domain")

    def test_pattern_role_grants_only_narrow_existing_permissions(self) -> None:
        self.press_pattern()
        self.assign_layer("adapter", "news", "print")
        self.write("src/acme/adapter/api.py", "import acme.domain.api\n")
        self.assertNotIn(
            "architecture-direction", self.assert_rejected("architecture-pattern", "external role 'domain'")
        )
        self.policy = self.policy.replace(
            "[patterns.press.layers.print]",
            '[patterns.press.layers.print]\nallowed_roles = ["domain", "adapter"]',
        )
        self.assert_passes()
        self.write("src/acme/adapter/api.py", "import acme.entry\n")
        self.assertNotIn("architecture-pattern", self.assert_rejected("architecture-direction"))

    def test_pattern_schema_and_declared_cycles(self) -> None:
        self.press_pattern()
        self.assign_layer("adapter", "news", "print")
        self.assign_layer("domain", "books", "proof")
        valid = self.policy
        for setting, fragment in (
            ('allowed_dependencies = ["ghost"]', "ghost"),
            ('allowed_dependencies = ["news"]', "itself"),
            ('allowed_dependencies = ["books", "books"]', "duplicate"),
            ('allowed_layers = ["proof"]', "unknown field"),
        ):
            with self.subTest(setting=setting):
                self.policy = valid + setting
                self.assert_config_error(fragment)
        for marker, invalid, fragment in (
            ('layer = "print"', "", "layer"),
            ('layer = "print"', 'layer = "print"\ncontract = 1', "must be a boolean"),
            (
                'name = "entry"',
                'name = "entry"\ndomain = "books"\nlayer = "proof"\ncontract = true',
                "public",
            ),
            ('layer = "print"', 'layer = "ghost"', "ghost"),
            ('domain = "news"', 'domain = "ghost"', "ghost"),
            ('pattern = "press"', 'pattern = "ghost"', "ghost"),
            ('["proof"]', '["ghost"]', "ghost"),
            ('["proof"]', '["print"]', "itself"),
            ('["proof"]', '["proof"]\nallowed_roles = ["ghost"]', "ghost"),
        ):
            with self.subTest(invalid=invalid):
                self.policy = valid.replace(marker, invalid)
                self.assert_config_error(fragment)
        self.policy = valid.replace(
            "proof]\nallowed_dependencies = []", 'proof]\nallowed_dependencies = ["print"]'
        )
        self.assert_rejected("architecture-cycle", "print -> proof -> print")
        self.policy = valid.replace("[domains.books]", '[domains.books]\nallowed_dependencies = ["news"]')
        self.policy += 'allowed_dependencies = ["books"]\n'
        self.assert_rejected("architecture-cycle", "books -> news -> books")

    def test_pattern_ratchet_holds_assignments_contracts_and_permissions(self) -> None:
        self.commit()
        self.press_pattern()
        self.assign_layer("adapter", "news", "print")
        self.assign_layer("domain", "books", "proof")
        self.assert_passes()
        self.commit()
        held = self.policy
        for marker, replacement in (
            ('domain = "news"\nlayer = "print"', ""),
            ('layer = "print"', 'layer = "proof"'),
            ('layer = "proof"', 'layer = "proof"\ncontract = true'),
            ("[domains.news]", '[domains.news]\nallowed_dependencies = ["books"]'),
            ("[patterns.press.layers.print]", '[patterns.press.layers.print]\nallowed_roles = ["domain"]'),
        ):
            with self.subTest(replacement=replacement):
                self.policy = held.replace(marker, replacement)
                self.assert_rejected("architecture-ratchet:")
        self.policy = held.replace('["proof"]', "[]")
        self.assert_passes()
        self.commit()
        self.policy = held
        self.assert_rejected("architecture-ratchet:")

    def test_internal_dependencies_must_name_exact_siblings(self) -> None:
        self.nest()
        valid = self.policy
        marker = 'root = "acme.domain.store"\npublic = true\n'
        declaration = marker + "allowed_dependencies = []\n"
        for replacement, error in (
            (marker, "is missing field(s): allowed_dependencies"),
            ('role = "adapter"\n' + declaration, "unknown field(s): allowed_dependencies"),
            (declaration.replace("[]", '["rules", "rules"]'), "allowed_dependencies has duplicate entries"),
            (declaration.replace("[]", '"rules"'), "allowed_dependencies must be a list"),
        ):
            with self.subTest(error=error):
                self.policy = valid.replace(declaration, replacement)
                self.assert_config_error(error)
        for target, fragment in (
            ("store", "must not allow itself"),
            ("typo", "allows unknown package 'typo'"),
            ("acme.domain.rules", "allows unknown package 'acme.domain.rules'"),
            ("domain", "is not a sibling"),
            ("store.index", "is not a sibling"),
        ):
            with self.subTest(target=target):
                self.policy = valid
                self.allow_sibling("store", target)
                self.assert_rejected("architecture-policy: internal package 'store'", fragment)

    def test_sibling_grants_must_be_used_and_form_a_dag_even_without_imports(self) -> None:
        self.nest()
        self.allow_sibling("store", "rules")
        self.write("src/acme/domain/api.py", "import acme.domain.rules.api\n")
        self.assert_rejected(
            "architecture-stale: internal package 'acme.domain.store' does not import sibling 'acme.domain.rules'"
        )
        self.allow_sibling("rules", "store")
        self.assert_rejected(
            "architecture-cycle: internal package allowed dependency graph contains rules -> store -> rules"
        )

    def test_sibling_edges_are_checked_at_the_first_divergence(self) -> None:
        self.nest()
        self.write(
            "src/acme/domain/store/index/deep.py",
            "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from ...rules import api\n",
        )
        self.assert_rejected(
            "src/acme/domain/store/index/deep.py:3: architecture-internal-dependency:",
            "via type-checking-import, but internal package 'store' does not allow sibling 'rules'",
        )
        self.allow_sibling("store", "rules")
        self.assert_passes()
        # The grant belongs to store, not to each of its children. A deeper split has its own graph.
        for filename in ("__init__", "api"):
            self.write(f"src/acme/domain/store/cache/{filename}.py", "")
        self.policy += '[[packages]]\nname = "cache"\nroot = "acme.domain.store.cache"\npublic = true\nallowed_dependencies = []\n'
        self.write("src/acme/domain/store/cache/api.py", "from ..index import api\n")
        self.assert_rejected("internal package 'cache' does not allow sibling 'store.index'")
        self.allow_sibling("store.cache", "store.index")
        self.assert_passes()

    def test_composition_can_bypass_visibility_but_not_sibling_direction(self) -> None:
        self.nest()
        self.write("src/acme/domain/rules/wire.py", "import acme.domain.store.index.deep\n")
        self.assert_rejected("architecture-internal-dependency", "architecture-visibility")
        self.configure('composition_roots = ["acme.domain.rules.wire"]')
        output = self.assert_rejected(
            "architecture-internal-dependency", "package 'rules' does not allow sibling 'store'"
        )
        self.assertNotIn("architecture-visibility", output)
        self.allow_sibling("rules", "store")
        self.assert_passes()

    def test_sibling_grants_follow_roots_not_editable_package_names(self) -> None:
        self.nest()
        self.allow_sibling("store", "rules")
        self.write("src/acme/domain/store/internal.py", "import acme.domain.rules.api\n")
        self.commit()
        original = self.policy
        self.policy = original.replace('"rules"', '"policy"').replace('"store"', '"storage"')
        self.assert_passes()
        # Swap the names without changing the named edge. Its direction by root is now reversed.
        self.policy = (
            original.replace('root = "acme.domain.rules"', 'root = "temporary"')
            .replace('root = "acme.domain.store"', 'root = "acme.domain.rules"')
            .replace('root = "temporary"', 'root = "acme.domain.store"')
        )
        self.write("src/acme/domain/store/internal.py", "")
        self.write("src/acme/domain/rules/api.py", "import acme.domain.store.api\n")
        self.assert_ratchet(
            "architecture.toml",
            "internal package 'acme.domain.rules' gained dependency 'acme.domain.store' since HEAD",
        )

    def test_new_sibling_can_have_edges_in_both_directions_but_cannot_widen_existing_pairs(self) -> None:
        self.nest()
        self.commit()
        self.git("checkout", "--quiet", "-b", "extraction")
        for filename in ("__init__", "api"):
            self.write(f"src/acme/domain/shared/{filename}.py", "")
        self.policy += '[[packages]]\nname = "shared"\nroot = "acme.domain.shared"\npublic = true\nallowed_dependencies = []\n'
        self.allow_sibling("store", "shared")
        self.allow_sibling("shared", "rules")
        self.write("src/acme/domain/store/internal.py", "import acme.domain.shared.api\n")
        self.write("src/acme/domain/shared/api.py", "import acme.domain.rules.api\n")
        self.assert_passes()
        self.commit()
        self.assert_passes()
        self.policy = self.policy.replace('["shared"]', '["rules"]')
        self.write("src/acme/domain/store/internal.py", "import acme.domain.rules.api\n")
        self.assert_ratchet(
            "architecture.toml",
            "internal package 'acme.domain.store' gained dependency 'acme.domain.rules' since HEAD",
        )
        self.commit()
        self.assert_ratchet(
            "architecture.toml",
            "internal package 'acme.domain.store' gained dependency 'acme.domain.rules' since the merge-base with main",
        )
        self.policy = self.policy.replace('["rules"]', "[]")
        self.write("src/acme/domain/store/internal.py", "")
        self.write("src/acme/domain/shared/api.py", "")
        self.assert_passes()

    def test_internal_api_is_visible_only_inside_its_enclosing_package(self) -> None:
        self.nest()
        no_edges = self.policy
        self.allow_sibling("rules", "store")
        # The enclosing package and a sibling, which shares its role, may both import the api.
        self.write("src/acme/domain/internal.py", "import acme.domain.store.api\n")
        self.write("src/acme/domain/rules/api.py", "import acme.domain.store.api\n")
        self.write("src/acme/domain/store/internal.py", "import acme.domain.store.index.api\n")
        self.assert_passes()
        # So may a package nested any depth below a sibling.
        self.policy = no_edges
        self.allow_sibling("store", "rules")
        self.write("src/acme/domain/rules/api.py", "")
        self.write("src/acme/domain/store/index/deep.py", "import acme.domain.rules.api\n")
        self.assert_passes()
        # Nothing outside the enclosing package may, though its role allows the dependency.
        self.write("src/acme/adapter/api.py", "import acme.domain.store.api\n")
        output = self.assert_rejected("src/acme/adapter/api.py:1: architecture-visibility:")
        self.assertIn("package 'acme.domain.store' is internal to 'acme.domain'", output)
        self.assertNotIn("architecture-direction", output)
        self.write("src/acme/adapter/api.py", "")
        # A package sees one level down: what a nested package nests is hidden from it.
        self.write("src/acme/domain/internal.py", "import acme.domain.store.index.api\n")
        output = self.assert_rejected("src/acme/domain/internal.py:1: architecture-visibility:")
        self.assertIn("is internal to 'acme.domain.store'", output)
        self.write("src/acme/domain/internal.py", "import acme.domain.store.internal\n")
        self.assert_rejected("imports private module 'acme.domain.store.internal'")
        self.write("src/acme/domain/internal.py", "")
        # A composition root assembles internal packages like any other.
        self.configure('composition_roots = ["acme.entry"]')
        self.write("src/acme/entry.py", "import acme.domain.store.index.deep\n")
        self.assert_passes()

    def test_nested_package_may_not_import_a_package_it_is_nested_in(self) -> None:
        self.nest()
        for target in ("acme.domain.api", "acme.domain.store.api"):
            with self.subTest(target=target):
                self.write("src/acme/domain/store/index/deep.py", f"import {target}\n")
                output = self.assert_rejected(
                    "src/acme/domain/store/index/deep.py:1: architecture-ancestor-import:"
                )
                self.assertNotIn("architecture-visibility", output)
        self.write("src/acme/domain/store/index/deep.py", "import acme.domain.internal\n")
        self.assert_rejected("architecture-ancestor-import", "architecture-visibility")
        # The rule orders packages, so a composition root answers to it as to package cycles.
        self.configure('composition_roots = ["acme.domain.store.index.deep"]')
        self.assert_rejected("architecture-ancestor-import")

    def test_internal_package_has_the_role_of_its_anchor(self) -> None:
        self.nest()
        for filename in ("__init__", "api"):
            self.write(f"src/acme/adapter/http/{filename}.py", "")
        self.policy += '[[packages]]\nname = "http"\nroot = "acme.adapter.http"\npublic = true\nallowed_dependencies = []\n'
        self.write("src/acme/adapter/http/api.py", "import acme.domain.api\n")
        self.assert_passes()
        self.write("src/acme/adapter/http/api.py", "import acme.sibling\n")
        self.assert_rejected("'acme.adapter.http.api' (adapter) imports 'acme.sibling' (adapter)")
        self.write("src/acme/adapter/http/api.py", "")
        self.write("src/acme/domain/store/index/deep.py", "import acme.adapter.api\n")
        output = self.assert_rejected("src/acme/domain/store/index/deep.py:1: architecture-direction:")
        self.assertIn("'acme.domain.store.index.deep' (domain) imports 'acme.adapter.api' (adapter)", output)
        # Recorded debt is keyed by that role too.
        self.write(
            "architecture-baseline.toml",
            VERSION
            + '\n[[violations]]\nimporter = "acme.domain.store.index.deep"\nimporter_role = "domain"\n'
            'target_role = "adapter"\nrule = "direction"\nkind = "runtime-import"\ncount = 1\n'
            'imports = ["acme.adapter.api"]\nreason = "Invert this dependency."\n',
        )
        self.assert_passes()

    def test_package_cycles_are_found_at_every_level_of_nesting(self) -> None:
        self.nest()
        # index is nested in store, so its import is store's: neither store nor rules imports the other back.
        self.write("src/acme/domain/store/index/deep.py", "import acme.domain.rules.api\n")
        self.write("src/acme/domain/rules/api.py", "import acme.domain.store.api\n")
        self.assert_rejected(
            "architecture-package-cycle: acme.domain.rules -> acme.domain.store -> acme.domain.rules"
        )
        # An import leaving the global package is that package's.
        self.write("src/acme/domain/rules/api.py", "")
        self.write("src/acme/domain/store/index/deep.py", "import acme.adapter.api\n")
        self.write("src/acme/adapter/api.py", "import acme.domain.api\n")
        self.assert_rejected("architecture-package-cycle: acme.adapter -> acme.domain -> acme.adapter")

    def test_internal_package_is_a_directory_nested_in_a_declared_package(self) -> None:
        valid = self.policy
        self.policy += '[[packages]]\nname = "one"\nroot = "acme.domain.internal"\npublic = false\nallowed_dependencies = []\n'
        self.assert_rejected(
            "internal package 'one' must be a directory with __init__.py, "
            "not the single file 'acme.domain.internal'"
        )
        # The namespace package owns no descendants, so nothing encloses a package below it.
        self.write("src/acme/plugins/__init__.py", "")
        self.policy = (
            valid
            + '[[packages]]\nname = "plugins"\nroot = "acme.plugins"\npublic = false\nallowed_dependencies = []\n'
        )
        self.assert_rejected("internal package 'plugins' has no role and no enclosing package")

    def test_budgets_and_the_contract_hold_for_internal_packages(self) -> None:
        self.nest()
        # Each nested package is counted alone: together these would be over the limit.
        self.configure("package_max_lines = 500")
        self.write("src/acme/domain/internal.py", code(400))
        self.write("src/acme/domain/store/internal.py", code(400))
        self.assert_passes()
        self.write("src/acme/domain/store/internal.py", code(499))
        self.assert_rejected("package 'acme.domain.store' has 501 code lines; limit is 500")
        self.write("src/acme/domain/store/internal.py", "")
        self.write(
            "src/acme/domain/store/api.py", "from .internal import Hidden, Shown\n__all__ = ['Shown']\n"
        )
        self.write("src/acme/domain/rules/api.py", "from acme.domain.store.api import Hidden\n")
        self.assert_rejected("src/acme/domain/rules/api.py:1: architecture-api-contract:")
        self.policy = self.policy.replace("api_max_exports = 50", "api_max_exports = 1")
        self.write("src/acme/domain/store/api.py", facade(2))
        self.assert_rejected("src/acme/domain/store/api.py:")

    def test_internal_package_may_not_become_global(self) -> None:
        self.nest()
        internal = 'root = "acme.domain.store"\npublic = true\nallowed_dependencies = []\n'
        roled = 'root = "acme.domain.store"\nrole = "adapter"\npublic = true\n'
        self.policy = self.policy.replace(internal, roled)
        self.commit()
        self.assert_passes()
        # Inside one global package no role gate applies, so dropping a role is not a tightening.
        self.policy = self.policy.replace(roled, internal)
        self.assert_ratchet(
            "architecture.toml", "package 'acme.domain.store' had role 'adapter' at HEAD and is now internal"
        )
        self.git("commit", "--quiet", "--all", "--no-verify", "-m", "x")
        self.commit()
        self.assert_passes()
        for role in ("adapter", "domain"):
            with self.subTest(role=role):
                self.policy = self.policy.replace(internal, roled.replace("adapter", role))
                self.assert_ratchet(
                    "architecture.toml",
                    f"package 'acme.domain.store' was internal at HEAD and now has role {role!r}",
                )
                self.policy = self.policy.replace(roled.replace("adapter", role), internal)
        self.policy = self.policy.replace(
            'root = "acme.domain.rules"\npublic = true', 'root = "acme.domain.rules"\npublic = false'
        )
        self.commit()
        self.policy = self.policy.replace(
            'root = "acme.domain.rules"\npublic = false', 'root = "acme.domain.rules"\npublic = true'
        )
        self.assert_ratchet(
            "architecture.toml",
            "package 'acme.domain.rules' was private at HEAD and now exposes a public module",
        )

    def test_internal_package_stays_where_it_is_nested(self) -> None:
        self.nest()
        self.commit()
        self.assert_passes()
        committed = self.policy
        store = 'root = "acme.domain.store"\npublic = true\n'
        # Giving up its descendants would hand index to domain, where rules could import it.
        self.policy = committed.replace(store, store + "include_descendants = false\n")
        output = self.assert_rejected("architecture.toml: architecture-ratchet:")
        self.assertIn("package 'acme.domain.store' no longer owns its descendants, unlike at HEAD", output)
        self.assertIn(
            "internal package 'acme.domain.store.index' was nested in 'acme.domain.store' at HEAD "
            "and is now nested in 'acme.domain'",
            output,
        )

    def test_carved_package_passes_its_ceiling_to_its_parts(self) -> None:
        self.configure("package_max_lines = 500")
        self.write("src/acme/domain/internal.py", code(1198))
        self.package_lines(domain=1500)
        self.commit()
        self.assert_passes()
        # 700 lines move into an internal package; the parent, now under the limit, needs no entry.
        self.write("src/acme/domain/internal.py", code(400))
        self.write("src/acme/domain/part/__init__.py", "")
        self.write("src/acme/domain/part/api.py", "")
        self.write("src/acme/domain/part/internal.py", code(698))
        self.policy += '[[packages]]\nname = "part"\nroot = "acme.domain.part"\npublic = true\nallowed_dependencies = []\n'
        self.package_lines(**{"domain.part": 1000})
        self.assert_passes()

    def test_merging_a_split_package_back_gives_up_its_step(self) -> None:
        self.configure("package_max_lines = 500")
        self.write("src/acme/domain/internal.py", code(998))
        self.write("src/acme/adapter/internal.py", code(998))
        self.package_lines(domain=1000, adapter=1000)
        self.commit()
        self.assert_passes()
        # 2,000 lines in one package again: one entry fewer holds one step less.
        self.write("src/acme/domain/internal.py", code(1996))
        self.write("src/acme/adapter/internal.py", "")
        self.package_lines(domain=2000)
        self.assert_rejected("package-line ceilings total 2000, above the 1498 allowed by HEAD")
        # With the other package gone, its ceiling moves over, less the step the split gained.
        shutil.rmtree(self.root / "src/acme/adapter")
        adapter = '[[packages]]\nname = "adapter"\nroot = "acme.adapter"\nrole = "adapter"\npublic = true\n'
        self.policy = self.policy.replace(adapter, "")
        self.assert_rejected("package-line ceilings total 2000, above the 1500 allowed by HEAD")
        self.write("src/acme/domain/internal.py", code(1498))
        self.package_lines(domain=1500)
        self.assert_passes()

    def test_documented_starter_passes_and_rejects_a_private_import(self) -> None:
        # The starter names its own tree; the shared fixture's would be unaccounted for.
        shutil.rmtree(self.root / "src/acme")
        for filename in ("__init__", "cli", "core/__init__", "core/api", "core/internal"):
            self.write(f"src/app/{filename}.py", "")
        for filename in ("__init__", "api"):
            self.write(f"src/app/core/storage/{filename}.py", "")
        self.write("tests/__init__.py", "")
        self.write("src/app/cli.py", "import app.core.internal\n")
        self.policy = (REPO / "examples/architecture.toml").read_text(encoding="utf-8")
        self.assert_passes()
        self.write("tests/test_contract.py", "import app.core.internal\n")
        self.assert_rejected("architecture-visibility")
        self.write("tests/test_contract.py", "import app.core.storage.api\n")
        self.assert_rejected("architecture-visibility", "is internal to 'app.core'")


if __name__ == "__main__":
    unittest.main()
