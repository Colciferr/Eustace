"""The shape of the eustace package: one load order, the view's library in one group, and no names copied between modules."""
import ast
import inspect
import os
import re
import unittest

from _harness import REPO, program_files
import eustace
import eustace.program.main  # noqa: F401  (loads every module)

PACKAGE = os.path.join(REPO, "eustace")
GROUPS = sorted({name.split(".")[0] for name in eustace.MODULES})


def _text(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def _tree(path):
    return ast.parse(_text(path))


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

    def test_only_the_screen_module_uses_the_view_library(self):
        for name, path in zip(eustace.MODULES, program_files()):
            uses = re.search(r"""_need\(["']prompt_toolkit|^\s*(import|from) prompt_toolkit""", _text(path), re.M)
            if name != "ui.screen":
                with self.subTest(module=name):
                    self.assertIsNone(uses)


class FrontDoorTests(unittest.TestCase):
    def test_cli_only_starts_the_program(self):
        # Everything else is reached in the module that owns it; cli is the name the start command and older
        # installs ("python -m cli --post-update") import.
        import cli
        self.assertEqual([name for name in vars(cli) if not name.startswith("_")], ["main"])


class ViewInterfaceTests(unittest.TestCase):
    """eustace/ui/view.py says what the rest of the program may ask of the view. A second view (another library)
    has to offer exactly this, so nothing may lean on more."""

    OFFERED = {name for name in vars(eustace.ui.view.View) if not name.startswith("__")}

    def test_the_shipped_view_fills_in_every_method_of_the_interface(self):
        screen = eustace.ui.screen._Screen
        self.assertTrue(issubclass(screen, eustace.ui.view.View))
        for name in sorted(self.OFFERED - {"console", "error", "mouse"}):
            with self.subTest(method=name):
                self.assertIn(name, vars(screen))
                self.assertEqual(inspect.signature(getattr(screen, name)), inspect.signature(getattr(eustace.ui.view.View, name)))

    def test_every_method_of_the_interface_refuses_until_a_view_fills_it_in(self):
        bare = eustace.ui.view.View()
        for name in sorted(self.OFFERED - {"console", "error", "mouse", "available"}):
            params = inspect.signature(getattr(bare, name)).parameters.values()
            with self.subTest(method=name), self.assertRaises(NotImplementedError):
                getattr(bare, name)(*[None for p in params if p.default is p.empty])

    def test_nothing_outside_the_screen_module_uses_more_of_the_view_than_the_interface(self):
        for name, path in zip(eustace.MODULES, program_files()):
            if name == "ui.screen":
                continue
            for node in ast.walk(_tree(path)):
                if not isinstance(node, ast.Attribute):
                    continue
                owner = node.value
                held = (isinstance(owner, ast.Attribute) and owner.attr == "SCREEN") or (
                    isinstance(owner, ast.Name) and owner.id in ("SCREEN", "screen"))
                if held:
                    with self.subTest(module=name, line=node.lineno):
                        self.assertIn(node.attr, self.OFFERED)

    def test_the_running_view_is_made_in_one_place(self):
        makers = [name for name, path in zip(eustace.MODULES, program_files()) if name != "ui.screen"
                  and re.search(r"_Screen\(", _text(path))]
        self.assertEqual(makers, ["ui.view"])


if __name__ == "__main__":
    unittest.main()
