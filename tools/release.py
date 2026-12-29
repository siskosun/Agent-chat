"""Package an allowlisted source tree plus frozen desktop, MSI and optional relay."""

import hashlib
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, ".")
from xinghuan import VERSION

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "dist"
DESKTOP = f"XinghuanDuet-{VERSION}-x64"
SERVER = f"XinghuanRelay-{VERSION}-x64"
SOURCE = f"XinghuanDuet-{VERSION}-source"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def sources():
    include = [
        ".gitignore",
        "pyproject.toml",
        "requirements-build.txt",
        "main.py",
        "relay.py",
        "README.md",
    ]
    include += [
        "xinghuan/*.py",
        "tools/*.py",
        "tools/*.mts",
        "tests/*.py",
        "docs/*.txt",
        "docs/*.md",
        "docs/star.ico",
        "docs/star.png",
        "docs/licenses/*.txt",
    ]
    return sorted({p for glob in include for p in ROOT.glob(glob) if p.is_file()})


def archive(name, root, paths, prefix):
    dest = OUT / (name + ".zip")
    assert dest.resolve() == dest
    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=8) as z:
        for path in paths:
            if not path.is_file():
                continue
            rel = path.relative_to(root)
            assert (
                path.resolve() == path
                and not path.is_symlink()
                and not any(t in rel.parts for t in [".local", ".ai", "local", "__pycache__", ".venv"])
            )
            assert path.suffix not in (
                ".db",
                ".sqlite3",
                ".key",
                ".pem",
                ".jsonl",
                ".log",
                ".xhd",
                ".lock",
                ".pyc",
            )
            z.write(path, prefix + "/" + rel.as_posix())
    print(dest.name, dest.stat().st_size)
    return dest


def main():
    assert Path.cwd().resolve() == ROOT
    targets = []
    for name, short in ((DESKTOP, "XinghuanDuet"), (SERVER, "XinghuanRelay")):
        root = OUT / short
        assert (root / (short + ".exe")).is_file()
        assert (root / "NOTICES.txt").is_file()
        targets.append(archive(name, root, sorted(root.rglob("*")), short))
    targets.append(archive(SOURCE, ROOT, sources(), SOURCE))
    targets.append(OUT / (DESKTOP + ".msi"))
    (OUT / "SHA256SUMS.txt").write_text(
        "".join(f"{digest(p)}  {p.name}\n" for p in targets), encoding="ascii"
    )


if __name__ == "__main__":
    main()
