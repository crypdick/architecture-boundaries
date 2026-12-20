"""Contract tests through the installed CLI against unrelated fixture repositories."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


class ArchitectureTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.git_env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
        subprocess.run(  # noqa: S603 -- isolated fixture repository
            ["git", "init", "--quiet", str(self.root)],  # noqa: S607 -- Git is required on PATH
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
        self.policy = """version = 2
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
public_modules = []
include_descendants = false
[[packages]]
name = "entry"
root = "acme.entry"
role = "adapter"
public_modules = []
[[packages]]
name = "sibling"
root = "acme.sibling"
role = "adapter"
public_modules = []
[[packages]]
name = "domain"
root = "acme.domain"
role = "domain"
public_modules = ["acme.domain.api"]
[[packages]]
name = "adapter"
root = "acme.adapter"
role = "adapter"
public_modules = ["acme.adapter.api"]
"""

    def write(self, filename: str, source: str) -> None:
        # Every facade must declare __all__; fixtures about other rules export the one name they share.
        # One physical line, so the fixtures' code-line counts stay one per facade.
        if filename.endswith("/api.py") and "__all__" not in source:
            source += 'Contract = object(); __all__ = ["Contract"]\n'
        path = self.root / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")

    def run_check(self) -> subprocess.CompletedProcess[str]:
        self.write("architecture.toml", self.policy)
        return subprocess.run(  # noqa: S603 -- installed CLI against an isolated fixture repository
            [sys.executable, "-m", "architecture_boundaries", "--root", str(self.root)],
            cwd=self.root,
            capture_output=True,
            text=True,
            check=False,
        )

    def assert_passes(self) -> None:
        result = self.run_check()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def assert_rejected(self, *codes: str) -> str:
        result = self.run_check()
        self.assertIn(result.returncode, (1, 2), result.stdout + result.stderr)
        self.assertNotIn("Traceback", result.stdout + result.stderr)
        for code in codes:
            self.assertIn(code, result.stdout)
        return result.stdout

    def assert_config_error(self, fragment: str) -> None:
        result = self.run_check()
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("architecture configuration error", result.stdout)
        self.assertIn(fragment, result.stdout)
        self.assertNotIn("Traceback", result.stdout + result.stderr)

    def test_allowed_public_and_internal_imports_pass(self) -> None:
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
            "domain = object()\ndomain.internal.SECRET\n",
        ):
            with self.subTest(source=source):
                self.write("src/acme/adapter/api.py", source)
                self.assert_passes()

    def test_attribute_access_is_baselined_apart_from_the_import_it_repeats(self) -> None:
        baseline = """version = 2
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
        self.policy = self.policy.replace("version = 2", "version = 2\nstdlib_only = true")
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
        self.policy = self.policy.replace("version = 2", "version = 2\nstdlib_only = true")
        self.write("src/acme/domain/api.py", "import ast\nimport requests\n")
        output = self.assert_rejected("src/acme/domain/api.py:2: architecture-script:")
        self.assertNotIn(str(self.root), output)
        self.write("src/acme/domain/api.py", "def broken(\n")
        output = self.assert_rejected("architecture-parse")
        self.assertEqual(output.count("architecture-parse"), 1)

    def test_composition_exception_is_exact_and_stale_checked(self) -> None:
        self.policy = self.policy.replace("version = 2", 'version = 2\ncomposition_roots = ["acme.entry"]')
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
            (valid.replace("version = 2", "version = true"), "version must be integer 2"),
            (valid.replace("version = 2", "version = 2.0"), "version must be integer 2"),
            (valid.replace("version = 2", "version = 2\nunknown = true"), "unknown field(s): unknown"),
            (valid.replace('module = "acme"', 'module = "acme.*"'), "source_roots[0].module"),
            (valid.replace('path = "src/acme"', 'path = "../outside"'), "source_roots[0].path"),
            (valid.replace('path = "src/acme"', 'path = "absent"'), "source root is not a directory"),
            (valid.replace('role = "domain"', 'role = "unknown"'), "unknown role 'unknown'"),
            (
                valid.replace("allowed_dependencies = []", 'allowed_dependencies = ["unknown"]'),
                "roles.domain allows unknown role(s): unknown",
            ),
            (
                valid.replace('public_modules = ["acme.domain.api"]', 'public_modules = ["acme.other.api"]'),
                "outside its root 'acme.domain'",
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
                valid.replace(
                    'public_modules = ["acme.domain.api"]', 'public_modules = ["acme.domain.absent"]'
                ),
                "package 'domain' exposes unknown module 'acme.domain.absent'",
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
        self.policy += (
            '\n[[packages]]\nname="nested"\nroot="acme.domain.api"\nrole="domain"\npublic_modules=[]\n'
        )
        self.assert_rejected("owned by another package")

    def test_public_multi_module_package_must_expose_only_api(self) -> None:
        self.policy = self.policy.replace(
            'public_modules = ["acme.domain.api"]',
            'public_modules = ["acme.domain.api", "acme.domain.internal"]',
        )
        self.assert_rejected("must expose exactly acme.domain.api")
        self.policy = self.policy.replace(
            'public_modules = ["acme.domain.api", "acme.domain.internal"]', 'public_modules = ["acme.domain"]'
        )
        self.assert_rejected("must expose exactly acme.domain.api")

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
            'version = 2\n[[violations]]\nimporter = "acme.domain.api"\nimporter_role = "domain"\n'
            'target_role = "adapter"\nrule = "direction"\nkind = "runtime-import"\ncount = 1\n'
            'imports = ["acme.adapter.api"]\nreason = "Invert this dependency."\n',
        )
        output = self.assert_rejected(
            "architecture-package-cycle: acme.adapter -> acme.domain -> acme.adapter"
        )
        self.assertNotIn("architecture-direction", output)
        # The check is a rule, so its old switch is an unknown field.
        self.policy = self.policy.replace("version = 2", "version = 2\ncheck_package_cycles = true")
        self.assert_config_error("unknown field(s): check_package_cycles")

    def test_baseline_is_exact_reviewed_and_shrinks(self) -> None:
        source = "import acme.domain.internal\n"
        self.write("src/acme/adapter/api.py", source)
        baseline = """version = 2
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
        self.policy = self.policy.replace(
            "version = 2", 'version = 2\nstdlib_only = true\nstandalone_modules = ["acme.entry"]'
        )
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
        self.policy = self.policy.replace("version = 2", "version = 2\nstdlib_only = true")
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
        self.policy = self.policy.replace("version = 2", "version = 2\nroot_module_max_inbound_importers = 1")
        self.policy += '\n[[packages]]\nname="shared"\nroot="acme.shared"\nrole="domain"\npublic_modules=["acme.shared"]\n'
        self.write("src/acme/shared.py", "__all__ = []\n")
        self.write("src/acme/entry.py", "import acme.shared\nimport acme.shared\n")
        self.assert_passes()
        self.write("src/acme/sibling.py", "import acme.shared\n")
        self.assert_rejected("architecture-root-module-inbound-importers")
        self.write(
            "architecture-baseline.toml",
            'version=2\n[[root_module_inbound_imports]]\npath="src/acme/shared.py"\ncount=2\nreason="Move consumers inward."\n',
        )
        self.assert_passes()
        self.write("src/acme/sibling.py", "")
        self.assert_rejected("architecture-baseline-stale")
        self.write("architecture-baseline.toml", "version=2\n")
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
        for source in (
            "a = b = 1\n__all__ = ['a', 'b']\n",
            "a = 1\n__all__: tuple[str, ...] = ('a',)\n",
            "__all__ = []\n",
        ):
            with self.subTest(source=source):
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
        self.assert_passes()

    def test_every_public_module_is_a_contract(self) -> None:
        self.policy = self.policy.replace(
            'root = "acme.sibling"\nrole = "adapter"\npublic_modules = []',
            'root = "acme.sibling"\nrole = "domain"\npublic_modules = ["acme.sibling"]',
        )
        # A private module needs no declaration; a single-module package's public root does.
        self.write("src/acme/domain/internal.py", "FIRST = 1\nSECOND = 2\n")
        self.write("src/acme/sibling.py", "FIRST = 1\nSECOND = 2\n")
        self.assert_rejected("src/acme/sibling.py: architecture-api-all: public module must define __all__")
        self.write("src/acme/sibling.py", "FIRST = 1\nSECOND = 2\n__all__ = ['FIRST']\n")
        self.assert_passes()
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
        self.policy = self.policy.replace("version = 2", 'version = 2\ncomposition_roots = ["acme.entry"]')
        self.write("src/acme/entry.py", "from acme.domain.api import Hidden\n")
        self.assert_passes()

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
        self.policy = original.replace("version = 2", 'version = 2\ncomposition_roots = ["acme.domain.api"]')
        self.assert_rejected(
            "architecture.toml: architecture-policy: "
            "composition root 'acme.domain.api' is a declared public module"
        )
        # A root whose imports would all pass anyway is a standing exemption nobody needs.
        self.policy = original.replace("version = 2", 'version = 2\ncomposition_roots = ["acme.entry"]')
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
        self.policy = original.replace(
            "version = 2", 'version = 2\ncomposition_roots = ["acme.adapter.internal", "acme.entry"]'
        )
        self.write("src/acme/adapter/internal.py", "import acme.domain.internal\n")
        self.write("src/acme/adapter/api.py", "from .internal import acme\n")
        output = self.assert_rejected("src/acme/adapter/api.py:1: architecture-composition:")
        self.assertNotIn("architecture-visibility", output)
        self.write(
            "architecture-baseline.toml",
            'version = 2\n[[violations]]\nimporter = "acme.adapter.api"\nimporter_role = "adapter"\n'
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
        self.policy += '\n[[packages]]\nname="tool"\nroot="tool"\nrole="domain"\npublic_modules=[]\n'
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
        self.write(
            "src/acme/adapter/internal.py",
            'import importlib\nimport pkgutil\nimportlib.import_module("acme.domain.api")\n'
            'importlib.import_module(".api", "acme.domain")\npkgutil.resolve_name("acme.domain.api:Contract")\n'
            'pkgutil.resolve_name("json:loads")\n',
        )
        self.assert_passes()
        self.policy = original + register
        self.assert_rejected("src/acme/adapter/internal.py: architecture-stale:")

    def commit(self) -> None:
        self.write("architecture.toml", self.policy)
        for command in (
            ["git", "add", "--all"],
            [
                "git",
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=fixture@example.invalid",
                "commit",
                "-qm",
                "x",
            ],
        ):
            subprocess.run(command, cwd=self.root, capture_output=True, check=True, env=self.git_env)  # noqa: S603 -- fixed commands in temporary repository

    def test_package_line_budget_counts_code_and_holds_a_ceiling(self) -> None:
        self.policy = self.policy.replace("version = 2", "version = 2\npackage_max_lines = 3")
        self.write("src/acme/domain/internal.py", "# comment\n\nA = 1\nB = 2\n")
        self.assert_passes()
        self.write("src/acme/domain/internal.py", "A = 1\nB = 2\nC = 3\n")
        output = self.assert_rejected("src/acme/domain/__init__.py: architecture-package-size:")
        self.assertIn("package 'acme.domain' has 4 code lines; limit is 3", output)
        entry = 'version=2\n[[package_lines]]\npackage="acme.domain"\nlines=5\nreason="Split out parsing."\n'
        self.write("architecture-baseline.toml", entry)
        self.assert_passes()
        self.write("src/acme/domain/internal.py", "A = 1\nB = 2\nC = 3\nD = 4\n")
        self.assert_passes()
        self.write("src/acme/domain/internal.py", "A = 1\nB = 2\nC = 3\nD = 4\nE = 5\n")
        self.assert_rejected("has 6 code lines; its recorded ceiling is 5")
        self.write("src/acme/domain/internal.py", "")
        self.assertIn("remove it", self.assert_rejected("architecture-baseline-stale"))
        self.policy = self.policy.replace("package_max_lines = 3\n", "")
        self.assert_rejected("package_lines entries require package_max_lines")

    def test_package_line_ceilings_only_go_down(self) -> None:
        self.policy = self.policy.replace("version = 2", "version = 2\npackage_max_lines = 3")
        entry = 'version=2\n[[package_lines]]\npackage="acme.domain"\nlines=6\nreason="Split out parsing."\n'
        self.write("src/acme/domain/internal.py", "A = 1\nB = 2\nC = 3\n")
        self.write("architecture-baseline.toml", entry)
        self.assert_passes()
        self.commit()
        self.assert_passes()
        self.write("architecture-baseline.toml", entry.replace("lines=6", "lines=5"))
        self.assert_passes()
        self.write("architecture-baseline.toml", entry.replace("lines=6", "lines=7"))
        output = self.assert_rejected("architecture-baseline.toml: architecture-ratchet:")
        self.assertIn("package-line ceilings total 7, above the 6 allowed by HEAD", output)
        self.write("architecture-baseline.toml", entry)
        for loosened, finding in (
            ("package_max_lines = 4", "package_max_lines was 3 at HEAD and rose to 4"),
            ("", "package_max_lines was 3 at HEAD and is now unset"),
        ):
            with self.subTest(loosened=loosened):
                self.policy = self.policy.replace("package_max_lines = 3", loosened)
                self.assert_rejected(f"architecture.toml: architecture-ratchet: {finding}")
                self.policy = self.policy.replace(
                    "version = 2\n" + loosened, "version = 2\npackage_max_lines = 3"
                )
        # A second package cannot buy its way past a limit that was already in force.
        self.write("src/acme/adapter/internal.py", "A = 1\nB = 2\nC = 3\n")
        second = '[[package_lines]]\npackage="acme.adapter"\nlines=9\nreason="Later."\n'
        self.write("architecture-baseline.toml", entry + second)
        self.assert_rejected("package-line ceilings total 15, above the 6 allowed by HEAD")
        # Moving code moves its debt: the total did not rise, so a rename or split passes.
        self.write("src/acme/domain/internal.py", "")
        self.write("architecture-baseline.toml", entry.replace("acme.domain", "acme.adapter"))
        self.assert_passes()
        # A lowered limit may bring in packages that were legal before, at no more than the old limit.
        self.policy = self.policy.replace("package_max_lines = 3", "package_max_lines = 2")
        self.write("src/acme/entry.py", "A = 1\nB = 2\nC = 3\n")
        moved = entry.replace("acme.domain", "acme.adapter")
        newly = '[[package_lines]]\npackage="acme.entry"\nlines={}\nreason="Newly covered."\n'
        self.write("architecture-baseline.toml", moved + newly.format(9))
        self.assert_rejected("package-line ceilings total 15, above the 6 allowed by HEAD")
        self.write("architecture-baseline.toml", moved + newly.format(3))
        self.assert_passes()

    def test_api_budget_counts_declared_exports(self) -> None:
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
        entry = 'version=2\n[[api_exports]]\nmodule="acme.domain.api"\ncount=3\nreason="Split the facade."\n'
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
            ("version=2\n" + entry * 2, "duplicate api-export entry 'acme.domain.api'"),
            ("version=2\n" + entry.replace("count=3", "count=0"), "api_exports[0].count"),
            ("version=2\n" + entry.replace("Split the facade.", ""), "api_exports[0].reason"),
            ("version=2\n" + entry.replace("acme.domain.api", "src/api.py"), "api_exports[0].module"),
            ("version=2\n" + entry + "path='src'\n", "api_exports[0] has unknown field(s): path"),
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
        self.policy += '\n[[package_families]]\nname="plugins"\nroot_pattern="acme.plugins.*"\nrole="adapter"\npublic_modules=["{root}.api"]\n'
        for filename in ("__init__", "api", "internal", "nested/__init__"):
            self.write(f"src/acme/plugins/example/{filename}.py", "")
        self.assert_passes()
        self.write("src/acme/plugins/example/api.py", "from acme.domain.api import Contract\n")
        self.assert_passes()
        self.write("src/acme/entry.py", "import acme.plugins.example.internal\n")
        self.assert_rejected("architecture-visibility")
        self.policy = self.policy.replace('root_pattern="acme.plugins.*"', 'root_pattern="acme.plugins.**"')
        self.assert_rejected("architecture configuration")

    def test_documented_starter_passes_and_rejects_a_private_import(self) -> None:
        # The starter names its own tree; the shared fixture's would be unaccounted for.
        shutil.rmtree(self.root / "src/acme")
        for filename in ("app/__init__", "app/cli", "app/core/__init__", "app/core/api", "app/core/internal"):
            self.write(f"src/{filename}.py", "")
        self.write("tests/__init__.py", "")
        self.write("src/app/cli.py", "import app.core.internal\n")
        self.policy = (REPO / "examples/architecture.toml").read_text(encoding="utf-8")
        self.assert_passes()
        self.write("tests/test_contract.py", "import app.core.internal\n")
        self.assert_rejected("architecture-visibility")


if __name__ == "__main__":
    unittest.main()
