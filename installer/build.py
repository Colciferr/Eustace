"""Builds Eustace-X.Y.Z.msi, the installer, from a wheel of Eustace. Runs on Windows with the WiX Toolset 3.14
(GitHub's Windows runners have it; the WIX environment variable names its folder).

    python installer/build.py --wheel dist/eustace-3.13.0-py3-none-any.whl --out out

What goes in (the program folder, out/payload):
  1. python.org's own Python, from the archive it publishes on nuget.org, kept only when the Python Software
     Foundation's signature on it is valid. The same archive install-block.ps1 unpacks.
  2. every library in requirements-locked.txt, each file checked against its hash there, then the wheel.
  3. no starter programs (Scripts\\*.exe): nobody signs them, and Eustace is started through Python.
  4. every module compiled ahead of time, so Python never writes into the folder Windows Installer owns.
  5. share\\eustace\\installer.json, by which Eustace knows it came from the installer.

Then WiX turns that folder and installer/eustace.wxs into the .msi, and the finished file is read back: it may
hold no program of its own (see the top of eustace.wxs). Nothing here needs a library outside Python's own."""
import argparse
import glob
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.request
import uuid
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
FEED = os.environ.get("EUSTACE_PYTHON_FEED", "https://api.nuget.org/v3-flatcontainer")
PYTHON_SERIES = "3.14"
# Parts of Python that Eustace never loads: the Tk window toolkit and what is built on it.
UNUSED = ("tcl", r"Lib\tkinter", r"Lib\idlelib", r"Lib\turtledemo", r"Lib\test", r"DLLs\_tkinter*.pyd", r"DLLs\tcl*.dll",
          r"DLLs\tk*.dll")
# Every custom action the finished installer may hold, with the program each starts.
ALLOWED_ACTIONS = {"LaunchEustace": "python.exe", "RemoveOutside": "pythonw.exe", "RemoveLeftovers": "cmd.exe"}
# Custom-action types that run code carried inside the installer: a DLL (1), an EXE (2) or a script (5, 6) from
# its Binary table, and the same from an installed file (17, 21, 22) or a property (37, 38, 53, 54).
_CARRIED_CODE = {1, 2, 5, 6, 17, 21, 22, 37, 38, 53, 54}


def run(*command, **more) -> None:
    print(">", " ".join(str(c) for c in command), flush=True)
    subprocess.run([str(c) for c in command], check=True, **more)


def fetch(url: str, path: str) -> None:
    print("fetching", url, flush=True)
    with urllib.request.urlopen(url, timeout=120) as answer, open(path, "wb") as f:
        shutil.copyfileobj(answer, f)


def newest_python(work: str) -> str:
    index = os.path.join(work, "index.json")
    fetch(f"{FEED}/python/index.json", index)
    with open(index, encoding="utf-8") as f:
        releases = [v for v in json.load(f)["versions"] if re.fullmatch(re.escape(PYTHON_SERIES) + r"\.\d+", v)]
    return max(releases, key=lambda v: int(v.rpartition(".")[2]))


def unpack_python(work: str, payload: str, release: str) -> None:
    archive = os.path.join(work, "python.zip")
    fetch(f"{FEED}/python/{release}/python.{release}.nupkg", archive)
    with zipfile.ZipFile(archive) as z:
        z.extractall(os.path.join(work, "x"), [n for n in z.namelist() if n.startswith("tools/")])
    shutil.move(os.path.join(work, "x", "tools"), payload)
    for exe in ("python.exe", "pythonw.exe"):
        said = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "$s = Get-AuthenticodeSignature -LiteralPath $env:EUSTACE_CHECK; \"$($s.Status)|$($s.SignerCertificate.Subject)\""],
            env=dict(os.environ, EUSTACE_CHECK=os.path.join(payload, exe)), capture_output=True, text=True, check=True).stdout.strip()
        print(f"{exe}: {said}", flush=True)
        if not said.startswith("Valid|") or "O=Python Software Foundation" not in said:
            sys.exit(f"{exe} in python.{release}.nupkg is not validly signed by the Python Software Foundation.")


def fill(payload: str, wheel: str) -> None:
    python = os.path.join(payload, "python.exe")
    pip = [python, "-m", "pip", "install", "--disable-pip-version-check", "--no-warn-script-location", "--no-cache-dir"]
    run(*pip, "--require-hashes", "--only-binary", ":all:", "-r", os.path.join(REPO, "requirements-locked.txt"))
    run(*pip, "--no-deps", wheel)
    run(python, "-m", "pip", "check", "--disable-pip-version-check")
    if not os.path.isfile(os.path.join(payload, "share", "eustace", "LICENSE")):
        sys.exit("The wheel did not bring Eustace's license (share\\eustace\\LICENSE); every copy handed out must carry it.")
    for part in UNUSED + ("Scripts",):
        for path in glob.glob(os.path.join(payload, part)):
            if os.path.isdir(path):
                shutil.rmtree(path)
            else:
                os.remove(path)
    for folder, names, _ in os.walk(payload):
        if "__pycache__" in names:
            shutil.rmtree(os.path.join(folder, "__pycache__"))
            names.remove("__pycache__")


def compile_all(payload: str) -> None:
    # unchecked-hash: Python uses the compiled file without looking at the source's date, which the installer sets
    # anew on every PC. Files that are not valid Python (a few test fixtures in libraries) are simply left out.
    python = os.path.join(payload, "python.exe")
    subprocess.run([python, "-m", "compileall", "-q", "-j", "0", "--invalidation-mode", "unchecked-hash",
                    os.path.join(payload, "Lib")], stdout=subprocess.DEVNULL)
    here = sum(name.endswith(".pyc") for _, _, names in os.walk(payload) for name in names)
    print(here, "modules compiled", flush=True)
    if here < 1000:
        sys.exit("Compiling the modules ahead of time did not work.")


def listing(payload: str) -> set:
    return {os.path.relpath(os.path.join(folder, name), payload) for folder, _, names in os.walk(payload) for name in names}


def prove(payload: str, version: str) -> None:
    """The folder runs Eustace as it is, knows where it came from, and a run writes nothing into it."""
    python = os.path.join(payload, "python.exe")
    before = listing(payload)
    said = subprocess.run([python, "-P", "-m", "eustace", "--version"], capture_output=True, text=True, cwd=HERE).stdout.strip()
    if said != f"Eustace v{version}":
        sys.exit(f"The program folder says {said!r}, not Eustace v{version}.")
    run(python, "-P", "-c",
        "import sys; sys.argv = ['x']; import cli, eustace; u = eustace.install.update; "
        "assert u._install_source() == ('installer', ''), u._install_source(); "
        "assert eustace.install.startcmd._is_installed(); "
        "import openpyxl, docx, pptx, pypdf, textual, rich, olefile, truststore, eustace.ui.window_view, eustace.ui.textual_view",
        cwd=HERE)
    written = sorted(listing(payload) - before)
    if written:
        sys.exit("Running Eustace wrote into its own program folder:\n  " + "\n  ".join(written[:40]))
    left = sorted(name for name in before if name.lower().startswith("scripts" + os.sep))
    if left:
        sys.exit("Starter programs are still in the folder: " + ", ".join(left))


def wix(payload: str, out: str, version: str, product: str) -> str:
    tools = os.path.join(os.environ.get("WIX") or sys.exit("The WiX Toolset 3.14 is not installed (no WIX variable)."), "bin")
    work = os.path.join(out, "wix")
    os.makedirs(work, exist_ok=True)
    harvest, msi = os.path.join(work, "payload.wxs"), os.path.join(out, f"Eustace-{version}.msi")
    # every file of the folder becomes a part of the installer: -ag lets WiX number them, the same from build to build
    run(os.path.join(tools, "heat.exe"), "dir", payload, "-nologo", "-cg", "Payload", "-dr", "INSTALLDIR", "-srd", "-ag",
        "-sfrag", "-sreg", "-scom", "-var", "var.Payload", "-out", harvest)
    icon = os.path.join(REPO, "fonts", "eustace.ico")
    # the pictures on the pages, drawn from the logo (eustace/ui/logo.py) by the Python just filled (it has Pillow). -B: it writes nothing there
    run(os.path.join(payload, "python.exe"), "-B", "-P", os.path.join(HERE, "art.py"), work)
    defines = [f"-dPayload={payload}", f"-dVersion={version}", f"-dProductCode={product}", f"-dIcon={icon}", f"-dArt={work}"]
    run(os.path.join(tools, "candle.exe"), "-nologo", "-arch", "x64", *defines, "-ext", "WixUIExtension",
        "-out", work + os.sep, os.path.join(HERE, "eustace.wxs"), harvest)
    # ICE38, ICE64, ICE91: advice for a per-machine install that puts files in a user's profile. This one is for
    # one account only (InstallScope perUser), where the profile is the right place and those do not apply.
    run(os.path.join(tools, "light.exe"), "-nologo", "-ext", "WixUIExtension", "-cultures:en-us", "-loc", os.path.join(HERE, "en-us.wxl"),
        "-sice:ICE38", "-sice:ICE64", "-sice:ICE91", "-out", msi,
        os.path.join(work, "eustace.wixobj"), os.path.join(work, "payload.wixobj"))
    return msi


def read_back(msi: str) -> None:
    """The finished installer holds no program of its own: only the three custom actions eustace.wxs names, each
    starting an installed or Windows program by its path, and no DLL, EXE or script in its Binary table."""
    script = (
        "$i = New-Object -ComObject WindowsInstaller.Installer; "
        "$db = $i.GetType().InvokeMember('OpenDatabase', 'InvokeMethod', $null, $i, @($env:EUSTACE_CHECK, 0)); "
        "foreach ($q in 'SELECT `Action`, `Type`, `Target` FROM `CustomAction`', 'SELECT `Name` FROM `Binary`') { "
        "$v = $db.GetType().InvokeMember('OpenView', 'InvokeMethod', $null, $db, @($q)); "
        "$null = $v.GetType().InvokeMember('Execute', 'InvokeMethod', $null, $v, $null); "
        "while ($r = $v.GetType().InvokeMember('Fetch', 'InvokeMethod', $null, $v, $null)) { "
        "$n = $r.GetType().InvokeMember('FieldCount', 'GetProperty', $null, $r, $null); "
        "(1..$n | ForEach-Object { $r.GetType().InvokeMember('StringData', 'GetProperty', $null, $r, $_) }) -join '|' } "
        "'#end of table#' }")
    out = subprocess.run(["powershell", "-NoProfile", "-Command", script], env=dict(os.environ, EUSTACE_CHECK=os.path.abspath(msi)),
                         capture_output=True, text=True, check=True).stdout
    actions, binaries = out.split("#end of table#")[:2]
    print("custom actions:\n" + actions.strip() + "\nbinary table:\n" + binaries.strip(), flush=True)
    seen = {}
    for line in filter(None, (line.strip() for line in actions.splitlines())):
        name, kind, target = line.split("|", 2)
        seen[name] = target
        if int(kind) & 0x3F in _CARRIED_CODE or name not in ALLOWED_ACTIONS or ALLOWED_ACTIONS[name] not in target:
            sys.exit(f"The installer holds a custom action it must not: {line}")
    if set(seen) != set(ALLOWED_ACTIONS):
        sys.exit(f"The installer's custom actions are {sorted(seen)}, not {sorted(ALLOWED_ACTIONS)}.")
    for name in filter(None, (line.strip() for line in binaries.splitlines())):
        if not re.fullmatch(r"WixUI_(Bmp|Ico)_\w+", name):   # the pictures on the installer's pages
            sys.exit(f"The installer carries {name} in its Binary table; only the pages' pictures may be there.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--wheel", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--python", default="", help=f"the Python release to put in (default: the newest {PYTHON_SERIES})")
    args = parser.parse_args()
    version = re.fullmatch(r"eustace-(\d+\.\d+\.\d+)-py3-none-any\.whl", os.path.basename(args.wheel))
    if not version:
        sys.exit(f"{args.wheel} is not a wheel of an Eustace release.")
    version, out = version.group(1), os.path.abspath(args.out)
    work, payload = os.path.join(out, "work"), os.path.join(out, "payload")
    for folder in (work, payload, os.path.join(out, "wix")):
        shutil.rmtree(folder, ignore_errors=True)
    os.makedirs(work)
    release = args.python or newest_python(work)
    unpack_python(work, payload, release)
    fill(payload, os.path.abspath(args.wheel))
    product = "{%s}" % str(uuid.uuid4()).upper()
    with open(os.path.join(payload, "share", "eustace", "installer.json"), "w", encoding="utf-8") as f:
        json.dump({"product": product, "version": version, "python": release}, f)
    compile_all(payload)
    prove(payload, version)
    msi = wix(payload, out, version, product)
    read_back(msi)
    with open(msi, "rb") as f:
        digest = hashlib.file_digest(f, "sha256").hexdigest()
    with open(msi + ".sha256", "w", encoding="ascii", newline="\n") as f:
        f.write(f"{digest}  {os.path.basename(msi)}\n")
    files = len(listing(payload))
    print(f"{msi}: {os.path.getsize(msi) / 1e6:.1f} MB, Python {release}, {files} files, sha256 {digest}")


if __name__ == "__main__":
    main()
