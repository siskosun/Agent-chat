"""Build an unmanaged, per-user MSI with a Start menu shortcut and no custom actions.
Build only with the pinned Windows Python 3.12 toolchain (stdlib msilib)."""

import msilib as ms
import re
import sys
import tomllib
import uuid
from msilib import schema, sequence
from pathlib import Path

sys.path.insert(0, ".")
import release_policy as policy
from release import build_root

from xinghuan import VERSION

BASE = Path(__file__).resolve().parents[1]
NS = uuid.UUID("5c9dc701-9b81-4334-a4b4-6d1730bf1373")
SOURCE = BASE / "dist/XinghuanDuet"
TARGET = BASE / f"dist/XinghuanDuet-{VERSION}-x64.msi"


def guid(s):
    return "{" + str(uuid.uuid5(NS, s)).upper() + "}"


def _pyproject_version():
    data = tomllib.loads((BASE / "pyproject.toml").read_text(encoding="utf-8"))
    return data["project"]["version"]


def build(argv=None):
    global SOURCE, TARGET
    out = build_root(argv)
    errors = policy.validate_version(VERSION, _pyproject_version())
    assert not errors, errors
    SOURCE = out / "dist/XinghuanDuet"
    TARGET = out / "dist" / f"XinghuanDuet-{VERSION}-x64.msi"
    assert (
        ms.AMD64
        and Path.cwd().resolve() == BASE
        and SOURCE.resolve() == SOURCE
        and TARGET.resolve() == TARGET
    )
    assert (SOURCE / "XinghuanDuet.exe").is_file()
    db = ms.init_database(
        str(TARGET), schema, "Xinghuan Duet", guid("release:" + VERSION), VERSION, "Xinghuan"
    )

    def add(t, *rows):
        ms.add_data(db, t, list(rows))

    info = db.GetSummaryInformation(10)
    info.SetProperty(ms.PID_WORDCOUNT, 10)  # long names, embedded cabinet, per user
    info.SetProperty(ms.PID_PAGECOUNT, 500)
    info.Persist()
    add(
        "Property",
        ("UpgradeCode", guid("upgrade")),
        ("INSTALLLEVEL", "1"),
        ("ARPNOMODIFY", "1"),
        ("ARPPRODUCTICON", "duet.ico"),
        ("SecureCustomProperties", "XHOLD;XHNEW"),
    )
    add("Icon", ("duet.ico", ms.Binary(str(BASE / "docs/star.ico"))))
    add(
        "Upgrade",
        (guid("upgrade"), "0.1.0", VERSION, None, 1 | 256, None, "XHOLD"),
        (guid("upgrade"), VERSION, None, None, 2, None, "XHNEW"),
    )
    add(
        "LaunchCondition",
        ("NOT ALLUSERS", "This is a per-user package."),
        ("NOT XHNEW OR Installed", "A newer version is installed."),
        ("VersionNT64", "64-bit Windows is required."),
    )
    for name in [
        "InstallUISequence",
        "AdminUISequence",
        "AdminExecuteSequence",
        "InstallExecuteSequence",
        "AdvtExecuteSequence",
    ]:
        rows = []
        for action, condition, seq in getattr(sequence, name):
            if seq < 0:
                continue
            if action == "RemoveExistingProducts":
                seq = 1450
            rows.append((action, condition, seq))
        add(name, *rows)
    add(
        "Directory",
        ("TARGETDIR", None, "SourceDir"),
        ("LocalAppDataFolder", "TARGETDIR", "."),
        ("LOCALPROGRAMS", "LocalAppDataFolder", "Programs"),
        ("INSTALLDIR", "LOCALPROGRAMS", "XHDUET|XinghuanDuet"),
        ("ProgramMenuFolder", "TARGETDIR", "."),
    )
    add("Feature", ("Duet", None, "Xinghuan Duet", "Codex desktop connector", 1, 1, "INSTALLDIR", 8))
    cab = ms.CAB("duet.cab")
    folders = {SOURCE: "INSTALLDIR"}
    total = 0
    for p in sorted(SOURCE.rglob("*")):
        assert not p.is_symlink() and not p.is_junction() and p.resolve().is_relative_to(SOURCE)
        if p.is_dir():
            n = len(folders)
            key = "DIR" + str(n)
            folders[p] = key
            add("Directory", (key, folders[p.parent], f"X{n:07}|{p.name}"))
    for path, did in folders.items():
        files = sorted(x for x in path.iterdir() if x.is_file())
        if not files:
            continue
        rel = path.relative_to(SOURCE).as_posix()
        comp = "C_" + did
        reg = "R_" + did
        add("Component", (comp, guid("dir:" + rel), did, 260, None, reg))
        add("Registry", (reg, 1, r"Software\Xinghuan\Duet\Components", did, VERSION, comp))
        add("FeatureComponents", ("Duet", comp))
        add("RemoveFile", ("Empty_" + did, comp, None, did, 2))
        for file in files:
            assert file.name.isascii() and "|" not in file.name
            total += 1
            serial, key = cab.append(str(file), file.name, f"Payload{total}")
            suffix = re.sub("[^A-Z0-9]", "", file.suffix.upper())[:3]
            short = f"X{total:07}" + ("." + suffix if suffix else "")
            add(
                "File",
                (key, comp, short + "|" + file.name, file.stat().st_size, None, None, 512, serial),
            )
            if file == SOURCE / "XinghuanDuet.exe":
                add(
                    "Shortcut",
                    (
                        "StartDuet",
                        "ProgramMenuFolder",
                        "XHDUET|Xinghuan Duet",
                        comp,
                        "[#" + key + "]",
                        None,
                        "Xinghuan Duet for Codex",
                        None,
                        "duet.ico",
                        0,
                        1,
                        "INSTALLDIR",
                    ),
                )
    cab.commit(db)
    db.Commit()
    print("MSI", TARGET.name, "payload", total, "components", len(folders))


if __name__ == "__main__":
    build()
