"""Use an isolated dependency environment. Never walk a home, live state or configuration folder."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, ".")
BASE = Path(__file__).resolve().parent.parent
assert Path.cwd().resolve() == BASE and sys.maxsize > 2**32 and os.name == "nt"


def prepare_out(argv):
    """Resolve the optional `--out <absolute empty directory>` with strict checks."""
    from release import build_root

    if "--out" not in argv:
        return BASE
    out = build_root(argv)
    if out.exists():
        if not out.is_dir() or out.is_symlink() or out.is_junction():
            raise SystemExit("--out 必须是独立目录，不得是符号链接或联接点")
        if any(out.iterdir()):
            raise SystemExit("--out 必须是空目录，不得复用已有构建目录")
    else:
        out.mkdir(parents=True)
    if (out / "build").exists() or (out / "dist").exists():
        raise SystemExit("--out 下不得预先存在 build/ 或 dist/")
    return out


def build(relay, out=None):
    out = out or BASE
    name = "XinghuanRelay" if relay else "XinghuanDuet"
    from xinghuan import VERSION

    version_file = out / "build" / ("version-" + name + ".txt")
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
    build_dir = out / "build"
    dist_dir = out / "dist"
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
        str(build_dir / "spec"),
        "--workpath",
        str(build_dir / "obj"),
        "--distpath",
        str(dist_dir),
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
    dest = dist_dir / name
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
    argv = sys.argv[1:]
    out = prepare_out(argv)
    subprocess.run([sys.executable, "tools/assets.py"], check=True)
    if "--relay-only" not in argv:
        build(False, out)
    if "--desktop-only" not in argv:
        build(True, out)
