"""3.13.0: Eustace-X.Y.Z.msi, the installer, and an install that came from it.

The installer lays down a Python of Eustace's own with everything in it; Windows Installer owns every file there.
So such an install is updated with the next release's installer and never with pip, its uninstall is Windows'
own, and the installer carries no program of its own for application control to refuse. The installer is built
and used for real by the "installer" job in .github/workflows/test.yml; these tests cover what Eustace does."""
import codecs
import contextlib
import functools
import hashlib
import http.server
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import unittest
import xml.etree.ElementTree as ET
from unittest import mock

from _harness import REPO
from eustace import core, install

if os.name != "nt":   # .cmd files are written in the console's code page, an encoding only Windows has by that name
    codecs.register(lambda name: codecs.lookup("cp437") if name == "oem" else None)

PRODUCT = "{0A1B2C3D-0000-4000-8000-00000000ABCD}"
WIX = "{http://schemas.microsoft.com/wix/2006/wi}"


@contextlib.contextmanager
def _install(record=None, files=None):
    """A settings folder and a share folder of their own; record is what installer.json holds (None: no file).
    files are served on 127.0.0.1 as the releases' downloads. Nothing is started."""
    with tempfile.TemporaryDirectory() as home, contextlib.ExitStack() as stack:
        share, settings, served = (os.path.join(home, name) for name in ("share", ".eustace", "served"))
        for folder in (share, settings, served):
            os.makedirs(folder)
        if record is not None:
            with open(os.path.join(share, install.update.INSTALLER_RECORD), "w", encoding="utf-8") as f:
                f.write(record if isinstance(record, str) else json.dumps(record))
        for name, data in (files or {}).items():
            with open(os.path.join(served, name), "wb") as f:
                f.write(data)
        handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=served)
        handler.log_message = lambda *a: None
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        stack.callback(server.server_close)
        stack.callback(server.shutdown)
        stack.enter_context(mock.patch.object(install.update, "_share_root", lambda: share))
        stack.enter_context(mock.patch.object(install.update, "_UPDATE_HOME", settings))
        stack.enter_context(mock.patch.dict(os.environ, {
            "EUSTACE_INSTALLER_URL": "http://127.0.0.1:%d/Eustace-{version}.msi" % server.server_address[1], "no_proxy": "127.0.0.1"}))
        popen = stack.enter_context(mock.patch.object(subprocess, "Popen"))
        said = []
        yield type("Install", (), dict(home=home, settings=settings, popen=popen, said=said, say=said.append))


def _release(data=b"an installer", digest=None):
    digest = digest or hashlib.sha256(data).hexdigest()
    return {"Eustace-9.9.9.msi": data, "Eustace-9.9.9.msi.sha256": f"{digest}  Eustace-9.9.9.msi\n".encode()}


class RecordTests(unittest.TestCase):
    def test_an_install_from_the_installer_is_known_by_its_record(self):
        with _install({"product": PRODUCT, "version": "3.13.0"}):
            self.assertEqual(install.update._installer_record()["product"], PRODUCT)
            self.assertEqual(install.update._install_source(), ("installer", ""))
            self.assertIn("from the installer", install.update._describe_install("installer", ""))

    def test_any_other_install_has_none(self):
        for record in (None, "", "not json", "[]", {"product": "eustace"}, {"product": PRODUCT[:-2] + "}"}, {"version": "3.13.0"}):
            with _install(record):
                self.assertEqual(install.update._installer_record(), {}, record)
                self.assertNotEqual(install.update._install_source()[0], "installer")


class UpdateTests(unittest.TestCase):
    def test_a_release_is_downloaded_checked_and_handed_to_windows_installer(self):
        with _install({"product": PRODUCT}, _release()) as i:
            self.assertEqual(install.update._start_update_window("eustace==9.9.9", i.say), 0)
            msi = os.path.join(i.settings, "update", "Eustace-9.9.9.msi")
            with open(msi, "rb") as f:
                self.assertEqual(f.read(), b"an installer")
            argv, more = i.popen.call_args
            self.assertEqual(os.path.basename(argv[0][0].replace("\\", "/")), "cmd.exe")   # never this install's Python: it is replaced
            self.assertEqual(argv[0][1:], ["/c", os.path.join(i.settings, "update", "update.cmd")])
            self.assertEqual(more["cwd"], i.settings)
            with open(argv[0][2], encoding="ascii", newline="") as f:
                script = f.read()
            self.assertIn(f'start "" /wait "%SystemRoot%\\System32\\msiexec.exe" /i "{msi}" /passive /norestart\r\n', script)
            self.assertIn(f'"{sys.executable}" -P -m cli --post-update {core.base.VERSION} ', script)
            self.assertIn("Updating in a new window", i.said[-1])

    def test_the_log_line_cannot_be_read_as_a_redirect_of_a_numbered_stream(self):
        # "echo ... exit=0>>file" sends stream 0 to the file and writes "exit=": the redirect comes first on the line
        log = [line for line in install.update._INSTALLER_UPDATE_CMD.split("\r\n") if "{log}" in line]
        self.assertEqual(log, ['>>"{log}" echo %date% %time% {release} exit=%code%'])
        # and the line is one install.doctor._last_update_failed reads: a restart owed (3010) is not a failure
        text = install.update._INSTALLER_UPDATE_CMD
        self.assertLess(text.index('if "%code%"=="3010" set code=0'), text.index('>>"{log}"'))

    def test_a_percent_sign_in_a_path_is_not_read_as_a_variable(self):
        with _install({"product": PRODUCT}, _release()) as i, mock.patch.object(sys, "executable", "C:\\100%me\\python.exe"):
            self.assertEqual(install.update._start_update_window("eustace==9.9.9", i.say), 0)
            with open(i.popen.call_args[0][0][2], encoding="ascii", newline="") as f:
                self.assertIn('"C:\\100%%me\\python.exe" -P -m cli --post-update', f.read())

    def test_a_download_that_does_not_match_its_hash_is_deleted_and_not_run(self):
        with _install({"product": PRODUCT}, _release(digest="0" * 64)) as i:
            self.assertEqual(install.update._start_update_window("eustace==9.9.9", i.say), 1)
            self.assertFalse(os.path.exists(os.path.join(i.settings, "update", "Eustace-9.9.9.msi")))
            self.assertEqual(i.popen.call_count, 0)
            self.assertIn("does not match the hash", i.said[-1])
            self.assertIn(install.update.INSTALLER_PAGE, i.said[-1])

    def test_a_release_with_no_installer_or_no_hash_is_said_plainly(self):
        for files, words in (({}, "could not be reached"), ({"Eustace-9.9.9.msi": b"x"}, "Update failed")):
            with _install({"product": PRODUCT}, files) as i:
                self.assertEqual(install.update._start_update_window("eustace==9.9.9", i.say), 1)
                self.assertEqual(i.popen.call_count, 0)
                self.assertIn(words, i.said[-1])
                self.assertIn("double-click", i.said[-1])

    def test_a_branch_is_refused_because_pip_must_not_change_what_windows_installer_owns(self):
        with _install({"product": PRODUCT}) as i:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(install.update._self_update(["main"]), 1)
            self.assertIn("releases only", out.getvalue())
            self.assertEqual(install.update._start_update_window("eustace @ https://example.invalid/main.zip", i.say), 1)
            self.assertEqual(i.popen.call_count, 0)

    def test_an_install_made_with_pip_is_updated_as_before(self):
        with _install(None) as i:
            self.assertEqual(install.update._start_update_window("eustace==9.9.9", i.say), 0)
            self.assertEqual(i.popen.call_args[0][0][:2], [sys.executable, "-c"])

    def test_the_same_release_is_already_up_to_date(self):
        with _install({"product": PRODUCT}) as i, mock.patch.object(install.update, "_index_releases", lambda: [core.base.VERSION]):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(install.update._update_from_index(""), 0)
            self.assertIn("Already up to date", out.getvalue())
            self.assertEqual(i.popen.call_count, 0)


class UninstallTests(unittest.TestCase):
    def test_uninstall_is_windows_own_and_asks_first(self):
        with _install({"product": PRODUCT}) as i, mock.patch("builtins.input", lambda prompt="": "n"), \
                mock.patch.object(install.startcmd, "_is_installed", lambda: True), \
                mock.patch.object(install.uninstall, "_remove_outside_the_program") as outside, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(install.uninstall._uninstall(["--uninstall"]), 0)
            self.assertEqual(i.popen.call_count, 0)
            self.assertEqual(install.uninstall._uninstall(["--uninstall", "--yes"]), 0)
            argv = i.popen.call_args[0][0]
            self.assertEqual(os.path.basename(argv[0].replace("\\", "/")), "msiexec.exe")
            self.assertEqual(argv[1:], ["/x", PRODUCT, "/qb", "/norestart"])
            # the installer calls Eustace back for the rest, also when the uninstall is started in Windows' list
            self.assertEqual(outside.call_count, 0)

    def test_the_installer_calls_back_to_remove_what_is_outside_the_program_folder(self):
        with _install({"product": PRODUCT}) as i:
            shim = os.path.join(i.settings, "bin", "eustace.cmd")
            os.makedirs(os.path.dirname(shim))
            with open(shim, "w") as f:
                f.write("x")
            done = []
            with mock.patch.object(install.font, "_remove_star_font", lambda: done.append("font")), \
                    mock.patch.object(install.startcmd, "_on_windows", lambda: True), \
                    mock.patch.object(install.startcmd, "_remove_start_command", lambda later: later.append(shim) or []), \
                    mock.patch.object(install.doctor, "_remove_rescue", lambda: done.append("rescue")), \
                    mock.patch.object(install.shortcut, "_remove_shortcuts", lambda ours_only=False: done.append("shortcuts") or []), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(install.uninstall._installer_removal(), 0)
            self.assertEqual(done, ["font", "rescue", "shortcuts"])
            self.assertFalse(os.path.exists(os.path.dirname(shim)))   # the file, and its folder once empty
            self.assertEqual(i.popen.call_count, 0)

    def test_the_call_back_is_a_flag_of_its_own_and_not_in_the_help(self):
        self.assertIn("--installer-removal", core.flags._FLAGS)
        with open(os.path.join(REPO, "eustace", "core", "flags.py"), encoding="utf-8") as f:
            source = f.read()
        self.assertLess(source.index('if "--installer-removal" in _ARGS'), source.index('if "--uninstall" in _ARGS'))
        self.assertNotIn("--installer-removal", source[source.index('"usage: eustace'):source.index('if "--version" in _ARGS')])


class InstallerSourceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.product = ET.parse(os.path.join(REPO, "installer", "eustace.wxs")).getroot().find(WIX + "Product")
        sys.path.insert(0, os.path.join(REPO, "installer"))
        try:
            import build
        finally:
            sys.path.pop(0)
        cls.build = build

    def test_the_upgrade_code_never_changes(self):
        # Windows finds the Eustace that is already installed by this number. A different one would install a
        # second Eustace beside the first instead of replacing it.
        self.assertEqual(self.product.get("UpgradeCode"), "6B321EFB-91CD-4454-8947-14E763258C4E")
        self.assertEqual(self.product.get("Id"), "$(var.ProductCode)")   # a new one for every build
        self.assertIsNotNone(self.product.find(WIX + "MajorUpgrade"))

    def test_it_installs_for_one_account_without_administrator_rights(self):
        package = self.product.find(WIX + "Package")
        self.assertEqual((package.get("InstallScope"), package.get("InstallPrivileges")), ("perUser", "limited"))
        top = [d.get("Id") for d in self.product.find(WIX + "Directory")]
        self.assertEqual(top[0], "LocalAppDataFolder")
        self.assertFalse({"ProgramFilesFolder", "ProgramFiles64Folder", "CommonAppDataFolder"} & set(top))
        for value in self.product.iter(WIX + "RegistryValue"):
            self.assertEqual(value.get("Root"), "HKCU")

    def test_it_carries_no_program_of_its_own(self):
        actions = {a.get("Id"): a for a in self.product.iter(WIX + "CustomAction")}
        self.assertEqual(set(actions), set(self.build.ALLOWED_ACTIONS))
        for name, action in actions.items():
            self.assertIsNone(action.get("BinaryKey"), name)
            self.assertIsNone(action.get("DllEntry"), name)
            self.assertIsNone(action.get("Script"), name)
            started = re.match(r'"\[(INSTALLDIR|System64Folder)\]([\w.]+)" ', action.get("ExeCommand"))
            self.assertEqual(started.group(2), self.build.ALLOWED_ACTIONS[name], name)
        self.assertEqual(list(self.product.iter(WIX + "Binary")), [])
        # the dialogs that bring a helper DLL of WiX's: the license page (its Print button) and the folder chooser
        with open(os.path.join(REPO, "installer", "eustace.wxs"), encoding="utf-8") as f:
            source = f.read()
        for dialog in ("LicenseAgreementDlg", "WelcomeEulaDlg", "InstallDirDlg", "BrowseDlg", "WixUI_InstallDir", "WixUI_Minimal\"", "WixUtilExtension"):
            self.assertNotIn(dialog, source.split("-->", 1)[1], dialog)

    def test_the_removal_runs_on_an_uninstall_and_never_on_an_update(self):
        when = {c.get("Action"): c.text for c in self.product.iter(WIX + "Custom")}
        self.assertEqual(when["RemoveOutside"], '(REMOVE="ALL") AND NOT UPGRADINGPRODUCTCODE')
        self.assertIn("--installer-removal", next(a for a in self.product.iter(WIX + "CustomAction") if a.get("Id") == "RemoveOutside").get("ExeCommand"))

    def test_leftovers_are_removed_by_name_and_the_folder_only_when_empty(self):
        command = next(a for a in self.product.iter(WIX + "CustomAction") if a.get("Id") == "RemoveLeftovers").get("ExeCommand")
        emptied, last = command.split(" & ")
        self.assertEqual(re.findall(r'"\[INSTALLDIR\](\w*)"', emptied), ["Lib", "Scripts", "share", "Include"])
        self.assertEqual(last, 'rmdir "[INSTALLDIR]"')   # no /s: a folder that still holds something stays

    def test_its_shortcuts_are_the_ones_eustace_knows_as_its_own(self):
        shortcuts = list(self.product.iter(WIX + "Shortcut"))
        self.assertEqual([s.get("Directory") for s in shortcuts], ["ProgramMenuFolder", "DesktopFolder"])
        for s in shortcuts:
            self.assertEqual(s.get("Name") + ".lnk", install.shortcut.SHORTCUT_NAME)
            self.assertEqual(s.get("Arguments"), install.shortcut.SHORTCUT_ARGUMENTS)
            self.assertEqual(s.get("Target"), "[INSTALLDIR]python.exe")
            self.assertEqual(s.get("Description"), install.shortcut.SHORTCUT_ABOUT)
            self.assertIsNone(s.get("Advertise"))   # an advertised shortcut makes Windows "repair" files an update changed

    def test_the_build_takes_only_signed_python_and_hashed_libraries_and_leaves_starters_out(self):
        with open(os.path.join(REPO, "installer", "build.py"), encoding="utf-8") as f:
            source = f.read()
        self.assertIn('"O=Python Software Foundation" not in said', source)
        self.assertIn('"--require-hashes", "--only-binary", ":all:", "-r", os.path.join(REPO, "requirements-locked.txt")', source)
        self.assertIn('UNUSED + ("Scripts",)', source)
        self.assertIn('"--invalidation-mode", "unchecked-hash"', source)
        self.assertEqual(self.build.PYTHON_SERIES, "3.14")   # the series install-block.ps1 unpacks, and CI tests

    def test_a_release_carries_the_installer_that_was_tested(self):
        with open(os.path.join(REPO, ".github", "workflows", "publish.yml"), encoding="utf-8") as f:
            publish = f.read()
        release = publish[publish.index("\n  release:\n"):]
        self.assertIn("needs: [tests, build, publish]", release)
        self.assertIn("name: installer", release)
        self.assertIn("contents: write", release)
        name = install.update.INSTALLER_URL.rpartition("/")[2].format(version="${{ needs.build.outputs.version }}")
        self.assertIn(name, release)
        self.assertIn(name + ".sha256", release)


if __name__ == "__main__":
    unittest.main()
