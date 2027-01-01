"""Package an allowlisted source tree plus frozen desktop, MSI and optional relay."""

import hashlib
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, ".")
import release_policy as policy

from xinghuan import VERSION

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "dist"
DESKTOP = f"XinghuanDuet-{VERSION}-x64"
SERVER = f"XinghuanRelay-{VERSION}-x64"
SOURCE = f"XinghuanDuet-{VERSION}-source"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build_root(argv=None, base=ROOT):
    """Parse optional `--out <absolute directory>`; default keeps the repository root."""
    argv = list(sys.argv[1:] if argv is None else argv)
    out = base
    if "--out" in argv:
        index = argv.index("--out")
        if index + 1 >= len(argv):
            raise SystemExit("--out 需要一个绝对路径目录")
        value = argv[index + 1]
        candidate = Path(value)
        if not candidate.is_absolute():
            raise SystemExit("--out 必须是绝对路径")
        if candidate.resolve() != candidate:
            raise SystemExit("--out 必须是解析后的真实路径")
        if candidate.is_symlink() or (hasattr(candidate, "is_junction") and candidate.is_junction()):
            raise SystemExit("--out 不得是符号链接或联接点")
        out = candidate
    else:
        out = base
    if out.resolve() != out:
        raise SystemExit("--out 必须是解析后的真实路径")
    return out


def paths(out):
    dist = out / "dist"
    return {
        "out": out,
        "dist": dist,
        "desktop_zip": dist / (DESKTOP + ".zip"),
        "relay_zip": dist / (SERVER + ".zip"),
        "source_zip": dist / (SOURCE + ".zip"),
        "msi": dist / (f"XinghuanDuet-{VERSION}-x64.msi"),
        "sums": dist / "SHA256SUMS.txt",
    }


def sources():
    include = policy.source_globs()
    return sorted({p for glob in include for p in ROOT.glob(glob) if p.is_file()})


def archive(name, root, rel_paths, prefix):
    dest = OUT / (name + ".zip")
    assert dest.resolve() == dest
    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=8) as z:
        for rel in rel_paths:
            path = root / rel
            if not path.is_file():
                continue
            rel_path = path.relative_to(root)
            assert (
                path.resolve() == path
                and not path.is_symlink()
                and not any(t in rel_path.parts for t in [".local", ".ai", "local", "__pycache__", ".venv"])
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
            z.write(path, prefix + "/" + rel_path.as_posix())
    print(dest.name, dest.stat().st_size)
    return dest


def _cli_out(argv=None):
    global OUT
    out = build_root(argv)
    if not out.is_dir():
        raise SystemExit(f"--out 目录不存在：{out}")
    OUT = out / "dist"
    return out


def main(argv=None):
    assert Path.cwd().resolve() == ROOT
    out = _cli_out(argv)
    dist = out / "dist"
    assert dist.is_dir(), f"缺少产物目录：{dist}"
    version = VERSION
    errors = policy.validate_version(version, _pyproject_version())
    assert not errors, errors
    expected = list(policy.artifact_names(version))
    targets = []
    for name, short in ((DESKTOP, "XinghuanDuet"), (SERVER, "XinghuanRelay")):
        root = dist / short
        assert (root / (short + ".exe")).is_file(), f"缺少可执行文件：{root}"
        assert (root / "NOTICES.txt").is_file(), f"缺少 NOTICES.txt：{root}"
        # Desktop and relay archives carry the directory contents under the short name.
        rels = sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())
        targets.append(archive(name, root, rels, short))
    source_paths = sources()
    rels = [p.relative_to(ROOT).as_posix() for p in source_paths]
    errors = policy.source_entry_errors(rels)
    assert not errors, errors
    targets.append(archive(SOURCE, ROOT, rels, SOURCE))
    targets.append(dist / (DESKTOP + ".msi"))
    for target in targets:
        assert target.is_file(), f"缺少产物：{target}"
    assert [t.name for t in targets] == expected, ([t.name for t in targets], expected)
    text = "".join(f"{digest(p)}  {p.name}\n" for p in targets)
    sums = dist / "SHA256SUMS.txt"
    sums.write_text(text, encoding="ascii")
    lines = sums.read_text(encoding="ascii").splitlines()
    assert len(lines) == 4, lines
    names_to_digest = {line.split("  ", 1)[1]: line.split("  ", 1)[0] for line in lines}
    errors = policy.artifact_manifest_errors(names_to_digest, version)
    assert not errors, errors
    print("SHA256SUMS.txt", "4 行", "已写入", sums)


def _pyproject_version():
    import tomllib

    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    return data["project"]["version"]


if __name__ == "__main__":
    main()
