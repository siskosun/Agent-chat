"""Use an isolated dependency environment. Never walk a home, live state or configuration folder."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, ".")
BASE = Path(__file__).resolve().parent.parent
assert Path.cwd().resolve() == BASE and sys.maxsize > 2**32 and os.name == "nt"


def build(relay):
    name = "XinghuanRelay" if relay else "XinghuanDuet"
    from xinghuan import VERSION

    version_file = BASE / "build" / ("version-" + name + ".txt")
    version_file.parent.mkdir(parents=True, exist_ok=True)
    filever = tuple(map(int, VERSION.split("."))) + (0,)
    description = "星环对话 · 内网中转" if relay else "星环对话 · Codex 桌面连接器"
    info = {
        "FileDescription": description,
        "OriginalFilename": name + ".exe",
        "FileVersion": VERSION,
        "InternalName": name,
        "ProductName": name,
        "ProductVersion": VERSION,
    }
    fields = ",".join(f"StringStruct({k!r},{v!r})" for k, v in info.items())
    version_file.write_text(
        f"VSVersionInfo(ffi=FixedFileInfo(filevers={filever},prodvers={filever},mask=63,flags=0,OS=262148,fileType=1,subtype=0,date=(0,0)),kids=[StringFileInfo([StringTable('080404B0',[{fields}])]),VarFileInfo([VarStruct('Translation',[2052,1200])])])",
        encoding="utf8",
    )
    args = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--version-file",
        str(version_file),
        "--noupx",
        "--onedir",
        "--specpath",
        "build/spec",
        "--workpath",
        "build/obj",
        "--distpath",
        "dist",
        "--name",
        name,
        "--icon",
        str(BASE / "docs/star.ico"),
        "--exclude-module",
        "tkinter",
        "--exclude-module",
        "PIL",
        "--exclude-module",
        "pytest",
        "--exclude-module",
        "unittest.mock",
    ]
    if relay:
        args += ["--console", "--exclude-module", "PySide6", "--exclude-module", "nacl", "relay.py"]
    else:
        args += [
            "--windowed",
            "--hidden-import",
            "_cffi_backend",
            "--exclude-module",
            "waitress",
            "--exclude-module",
            "PySide6.QtTest",
            "--exclude-module",
            "PySide6.QtQml",
            "--exclude-module",
            "PySide6.QtQuick",
            "main.py",
        ]
    dest = BASE / "dist" / name
    if dest.exists():
        if dest.resolve() != dest or dest.is_symlink() or dest.is_junction():
            raise RuntimeError("bad output")
        if not (dest / (name + ".exe")).is_file():
            raise RuntimeError("not an existing build directory")
    subprocess.run(args, check=True)
    source = BASE / "docs"
    for filename in ("NOTICES.txt", "RELAY.md" if relay else "START.txt"):
        shutil.copyfile(source / filename, dest / filename)
    if not relay:
        shutil.copyfile(source / "SCENARIOS.md", dest / "SCENARIOS.md")
    shutil.copytree(source / "licenses", dest / "licenses")
    if not relay and not list((dest / "_internal").glob("_cffi_backend*.pyd")):
        raise RuntimeError("missing cffi backend")


if __name__ == "__main__":
    subprocess.run([sys.executable, "tools/assets.py"], check=True)
    if "--relay-only" not in sys.argv:
        build(False)
    if "--desktop-only" not in sys.argv:
        build(True)
