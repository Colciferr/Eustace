"""Turns starter programs into tripwires, for the "nothing-starts-a-launcher" job in .github/workflows/test.yml.

pip makes a small .exe for every command a package brings: the launcher itself, a line naming Python, and a zip
file holding the few lines that start the command. Eustace must never start one (see tests/test_no_launchers.py).
This script proves it on a real install: each .exe it is given keeps its launcher and its Python and gets other
lines to run, which write the .exe's own path into the file named by EUSTACE_TRIPPED and exit with 97. A job that
ends without that file started none of them.

usage: python tripwire_launchers.py FOLDER [FOLDER ...]     every .exe in the folders, python*.exe left alone
"""
import io
import os
import sys
import zipfile

TRIPWIRE = (
    "import os, sys\n"
    "with open(os.environ.get('EUSTACE_TRIPPED') or os.path.join(os.path.expanduser('~'), 'eustace-tripped.txt'), 'a') as f:\n"
    "    f.write(' '.join(sys.argv) + '\\n')\n"
    "print('TRIPWIRE: a starter program was started:', sys.argv[0])\n"
    "sys.exit(97)\n"
)


def arm(path: str) -> bool:
    """Rewrites one launcher. False for a file that is not one (a real program such as python.exe)."""
    with open(path, "rb") as f:
        data = f.read()
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if "__main__.py" not in archive.namelist():
                return False
            start = min(info.header_offset for info in archive.infolist())
    except zipfile.BadZipFile:
        return False
    if b"#!" not in data[:start]:
        return False
    lines = io.BytesIO()
    with zipfile.ZipFile(lines, "w") as archive:
        archive.writestr("__main__.py", TRIPWIRE)
    with open(path, "wb") as f:
        f.write(data[:start] + lines.getvalue())
    return True


def main(folders: list[str]) -> int:
    armed = 0
    for folder in folders:
        for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
            path = os.path.join(folder, name)
            if not name.lower().endswith(".exe") or name.lower().startswith("python"):
                continue
            if arm(path):
                armed += 1
                print("armed:", path)
            else:
                print("left alone (not a launcher):", path)
    print(armed, "tripwires")
    return 0 if armed else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
