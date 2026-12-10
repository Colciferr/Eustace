"""The shape of the eustace package: one load order, the view's library in one group, and no names copied between modules."""
import ast
import os
import re
import unittest

from _harness import REPO, program_files
import eustace

PACKAGE = os.path.join(REPO, "eustace")
GROUPS = sorted({name.split(".")[0] for name in eustace.MODULES})


def _tree(path):
    with open(path, encoding="utf-8") as f:
        return ast.parse(f.read())


class LayoutTests(unittest.TestCase):
    def test_every_module_file_is_in_the_load_order_once(self):
        on_disk = set()
        for folder, _, files in os.walk(PACKAGE):
            for name in files:
                if name.endswith(".py") and name not in ("__init__.py", "__main__.py"):
                    on_disk.add(os.path.relpath(os.path.join(folder, name), PACKAGE)[:-3].replace(os.sep, "."))
        self.assertEqual(on_disk, set(eustace.MODULES))
        self.assertEqual(len(eustace.MODULES), len(set(eustace.MODULES)))

    def test_each_module_first_loads_the_one_before_it(self):
        # One fixed order, whatever is imported first: the flags are handled before the settings are read, and the
        # tools are registered in the order the model is shown them.
        for before, name, path in zip((None,) + eustace.MODULES, eustace.MODULES, program_files()):
            loads = [node.names[0].name for node in _tree(path).body
                     if isinstance(node, ast.Import) and node.names[0].name.startswith("eustace.")]
            with self.subTest(module=name):
                self.assertEqual(loads, ["eustace." + before] if before else [])

    def test_modules_reach_each_other_through_their_group_and_copy_no_names(self):
        # "from eustace.ui.screen import SCREEN" would keep the old value after a test or the program replaces it.
        for name, path in zip(eustace.MODULES, program_files()):
            for node in ast.walk(_tree(path)):
                if isinstance(node, ast.ImportFrom) and (node.level or (node.module or "").split(".")[0] in ("eustace", "cli")):
                    with self.subTest(module=name, line=node.lineno):
                        self.assertEqual(node.module, "eustace")
                        self.assertLessEqual({alias.name for alias in node.names}, set(GROUPS))
                        self.assertTrue(all(alias.asname is None for alias in node.names))
                if isinstance(node, ast.Import):
                    with self.subTest(module=name, line=node.lineno):
                        self.assertNotIn("cli", [alias.name for alias in node.names])

    def test_the_groups_and_the_package_import_nothing_themselves(self):
        # "python -m eustace" runs eustace/__init__.py before __main__.py has taken the current folder off the
        # module path, so nothing may be imported there.
        for path in [os.path.join(PACKAGE, "__init__.py")] + [os.path.join(PACKAGE, group, "__init__.py") for group in GROUPS]:
            with self.subTest(path=path):
                self.assertFalse([node for node in ast.walk(_tree(path)) if isinstance(node, (ast.Import, ast.ImportFrom))])

    def test_only_the_ui_group_uses_the_view_library(self):
        for name, path in zip(eustace.MODULES, program_files()):
            with open(path, encoding="utf-8") as f:
                uses = re.search(r"""_need\(["']prompt_toolkit|^\s*(import|from) prompt_toolkit""", f.read(), re.M)
            if not name.startswith("ui."):
                with self.subTest(module=name):
                    self.assertIsNone(uses)


if __name__ == "__main__":
    unittest.main()
