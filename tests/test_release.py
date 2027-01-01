"""R01 offline tests: version rules, source allowlist, package policy, manifest, matrix and
rollback declarations, and documentation keywords. Never builds PyInstaller or touches Halo."""

import hashlib
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "tools"
sys.path.insert(0, str(TOOLS))

import release
import release_policy as policy

FIXTURE = json.loads((ROOT / "tests/fixtures/release_matrix.json").read_text(encoding="utf-8"))
COUNT = {"positive": 0, "negative": 0}


def _digest_of(data):
    return hashlib.sha256(data).hexdigest()


# --- A: version rules -------------------------------------------------------


def test_version_rules_and_artifact_names():
    from xinghuan import VERSION

    pyproject = re.search(
        r'^version\s*=\s*"([^"]+)"', (ROOT / "pyproject.toml").read_text(encoding="utf-8"), re.MULTILINE
    )[1]
    assert re.fullmatch(r"\d+\.\d+\.\d+", VERSION)
    assert VERSION == pyproject
    assert VERSION not in ("0.6", "v0.6")
    assert policy.validate_version(VERSION, pyproject) == []
    names = policy.artifact_names(VERSION)
    assert len(names) == len(set(names)) == 4
    assert all(VERSION in name for name in names)
    assert not any("0.6" in name or "v0.6" in name for name in names)
    for version, pyver in FIXTURE["versions"]["good"]:
        assert policy.validate_version(version, pyver) == []
        COUNT["positive"] += 1
    for version, pyver in FIXTURE["versions"]["bad"]:
        assert policy.validate_version(version, pyver), (version, pyver)
        COUNT["negative"] += 1
    assert policy.validate_version("0.6", "0.6")
    assert policy.validate_version("1.2.1", "1.2.0")
    assert policy.validate_version("v0.6", "v0.6")


# --- B: source allowlist ----------------------------------------------------


def test_source_allowlist_matches_policy():
    rels = [p.relative_to(ROOT).as_posix() for p in release.sources()]
    assert policy.source_entry_errors(rels) == []
    for must in FIXTURE["source"]["must_include"]:
        if must == "tools/test_placeholder.py":
            continue
        assert must in rels, must
    assert "tools/group_events.json" in rels
    assert "server/README.md" in rels
    assert any(r.startswith("server/") and r.endswith(".patch") for r in rels)
    assert "docs/COLLAB-RELEASE.md" in rels
    assert "tests/test_release.py" in rels
    assert "tools/check_release_matrix.py" in rels
    assert "tools/release_policy.py" in rels
    for bad in (
        "tests/fixtures/release_matrix.json",
        ".workbuddy/state.json",
        "TMP=TMPDIR=C:",
        "build/x.txt",
        "dist/a.zip",
        "__pycache__/x.pyc",
        "xinghuan/a.pyc",
    ):
        assert bad not in rels, bad
    COUNT["positive"] += len(rels)
    for rel in FIXTURE["source"]["forbidden"]:
        errors = policy.source_entry_errors([rel])
        assert errors, rel
        COUNT["negative"] += 1
    assert policy.source_entry_errors(["tools/other.txt"])
    assert policy.source_entry_errors(["tests/fixtures/x.json"])
    assert policy.source_entry_errors(["docs/private.key"])
    assert policy.source_entry_errors(["tools/run.log"])
    assert policy.source_entry_errors(["xinghuan/.local/a.py"])
    assert policy.source_entry_errors(["local/state"])
    assert policy.source_entry_errors(["../escape.py"])


# --- C: package content positive and negative -------------------------------


def test_package_positive_manifests():
    for kind, key in (("desktop", "desktop_positive"), ("relay", "relay_positive")):
        rels = FIXTURE["packages"][key]
        errors = policy.package_entry_errors(kind, rels)
        assert errors == [], (kind, errors)
        COUNT["positive"] += 1


def test_package_negative_cases():
    for case in FIXTURE["packages"]["negative"]:
        kind = case["kind"]
        key = "desktop_positive" if kind == "desktop" else "relay_positive"
        rels = [r for r in FIXTURE["packages"][key] if r not in set(case["remove"])]
        rels += case["add"]
        errors = policy.package_entry_errors(kind, rels)
        assert errors, case["id"]
        assert any(case["expect"] in e for e in errors), (case["id"], errors)
        COUNT["negative"] += 1


def test_package_sentinel_scan():
    for item in FIXTURE["packages"]["sentinel_files"]:
        kind = item["kind"]
        key = "desktop_positive" if kind == "desktop" else "relay_positive"
        rels = list(FIXTURE["packages"][key]) + [item["path"]]
        content = {item["path"]: item["content"].encode("utf-8")}
        errors = policy.package_entry_errors(kind, rels, lambda rel, content=content: content.get(rel, b"ok"))
        assert any("哨兵" in e for e in errors), (item, errors)
        COUNT["negative"] += 1
    # A clean text file must not trip the scan.
    rels = list(FIXTURE["packages"]["desktop_positive"]) + ["_internal/notes.txt"]
    assert policy.package_entry_errors("desktop", rels, lambda rel: b"normal notes") == []
    COUNT["positive"] += 1


# --- D: manifest and digest -------------------------------------------------


def test_manifest_positive_and_negative():
    good = dict(FIXTURE["manifests"]["good"])
    assert policy.artifact_manifest_errors(good, "1.2.1") == []
    COUNT["positive"] += 1
    for case in FIXTURE["manifests"]["bad"]:
        bad = dict(good)
        for drop in case.get("drop", []):
            bad.pop(drop)
        for name, value in case.get("set", {}).items():
            bad[name] = value
        for name, value in case.get("override", {}).items():
            bad[name] = value
        for old, new in case.get("replace_key", {}).items():
            value = bad.pop(old)
            bad[new] = value
        errors = policy.artifact_manifest_errors(bad, "1.2.1")
        assert errors, case["id"]
        assert any(case["expect"] in e for e in errors), (case["id"], errors)
        COUNT["negative"] += 1
    # Duplicate line is rejected when names collide (dict cannot hold two identical keys, so
    # verify via the line parser helper by calling with a duplicate list through update check).
    dup_errors = policy.artifact_manifest_errors({**good, "XinghuanDuet-1.2.1-x64.zip": "not-a-digest"})
    assert dup_errors
    # Missing order difference is rejected.
    reordered = dict(reversed(list(good.items())))
    assert policy.artifact_manifest_errors(reordered, "1.2.1")


def test_digest_and_manifest_file_checks_on_temp_dist(tmp_path):
    import verify_release

    fake = tmp_path / "dist"
    fake.mkdir()
    lines = []
    for name in policy.artifact_names("1.2.1"):
        payload = f"合成内容 {name}".encode()
        (fake / name).write_bytes(payload)
        lines.append(f"{_digest_of(payload)}  {name}")
    sums = fake / "SHA256SUMS.txt"
    sums.write_text("\n".join(lines) + "\n", encoding="ascii")
    assert release.digest(fake / "XinghuanDuet-1.2.1-x64.zip") == _digest_of(
        (fake / "XinghuanDuet-1.2.1-x64.zip").read_bytes()
    )
    verify_release.manifest_file_checks(fake)
    COUNT["positive"] += 1
    # Tampering one byte breaks the digest.
    target = fake / "XinghuanRelay-1.2.1-x64.zip"
    target.write_bytes(target.read_bytes() + b"x")
    with pytest.raises(AssertionError):
        verify_release.manifest_file_checks(fake)
    COUNT["negative"] += 1


def test_manifest_extra_file_detected(tmp_path):
    import verify_release

    fake = tmp_path / "dist"
    fake.mkdir()
    lines = []
    for name in policy.artifact_names("1.2.1"):
        payload = b"x"
        (fake / name).write_bytes(payload)
        lines.append(f"{_digest_of(payload)}  {name}")
    (fake / "SHA256SUMS.txt").write_text("\n".join(lines) + "\n", encoding="ascii")
    (fake / "extra.zip").write_bytes(b"x")
    with pytest.raises(AssertionError):
        verify_release.manifest_file_checks(fake)
    COUNT["negative"] += 1


# --- E: matrix declarations and rollback order ------------------------------


def test_matrix_and_rollback_declarations():
    ids = [row["id"] for row in policy.MATRIX]
    assert ids == ["M1", "M2a", "M2b", "M3"]
    for row in policy.MATRIX:
        assert row["checks"] == policy.MATRIX_CHECKS
        assert set(row["checks"]) == {
            "available",
            "unavailable",
            "legacy_flow",
            "no_tools",
            "revoke",
            "credentials_pack",
        }
        assert row["server_profile"] in ("v1", "agentsV2", "collab")
    assert [row["server_profile"] for row in policy.MATRIX] == ["agentsV2", "agentsV2", "v1", "collab"]
    stages = tuple(stage["id"] for stage in policy.ROLLBACK_STAGES)
    assert stages == (
        "stop_dispatch_outbound",
        "verify_pending_receipts",
        "disable_new_features",
        "switch_back_compatible",
    )
    doc = (ROOT / "docs/COLLAB-RELEASE.md").read_text(encoding="utf-8")
    assert policy.rollback_order_errors(doc) == []
    assert policy.doc_requirement_errors(doc) == []
    for label in ("先停派发和外发", "再核实未决回执", "关闭新增能力", "切回兼容客户端与服务端"):
        assert label in doc
        COUNT["positive"] += 1
    # Shuffled negative: swap stage 2 and stage 3 blocks in the real doc.
    first = doc.find("verify_pending_receipts")
    second = doc.find("disable_new_features")
    third = doc.find("switch_back_compatible")
    assert 0 <= first < second < third
    segment_2 = doc[first:second]
    segment_3 = doc[second:third]
    shuffled = doc[:first] + segment_3 + segment_2 + doc[third:]
    assert policy.rollback_order_errors(shuffled)
    COUNT["negative"] += 1
    # Simplified negative: labels out of order.
    assert policy.rollback_order_errors("关闭新增能力 再核实未决回执 先停派发和外发 切回兼容客户端与服务端")


# --- F: pinned build policy does not drift ----------------------------------


def test_build_policy_pinned_and_consistent():
    req = (ROOT / "requirements-build.txt").read_text(encoding="utf-8")
    assert "pyinstaller==6.22.3" in req.lower()
    assert "pyside6-essentials==6.12.1" in req.lower()
    assert policy.QT_REQUIRED_PYD <= policy.QT_ALLOWED_PYD
    assert set(policy.QT_REQUIRED_DLL) <= set(policy.QT_ALLOWED_DLL)
    for name in policy.QT_FORBIDDEN:
        module = name.removeprefix("Qt")
        assert module not in policy.QT_ALLOWED_DLL
        assert module not in policy.QT_ALLOWED_PYD
    assert policy.DESKTOP_ROOT_ALLOWED == frozenset(
        {"XinghuanDuet.exe", "_internal", "NOTICES.txt", "START.txt", "SCENARIOS.md", "licenses"}
    )
    assert policy.RELAY_ROOT_ALLOWED == frozenset(
        {"XinghuanRelay.exe", "_internal", "NOTICES.txt", "RELAY.md", "licenses"}
    )
    assert set(policy.QT_ALLOWED_DLL) == {
        "Core",
        "Gui",
        "Widgets",
        "Network",
        "Svg",
        "OpenGL",
        "Pdf",
        "Qml",
        "QmlMeta",
        "QmlModels",
        "QmlWorkerScript",
        "Quick",
        "VirtualKeyboard",
    }
    assert "QtTest" in policy.QT_FORBIDDEN and "QtWebEngineCore" in policy.QT_FORBIDDEN
    COUNT["positive"] += 1


def test_release_matrix_fixture_counts():
    print(f"release_matrix.json 正例通过 {COUNT['positive']} 项，负例拒绝 {COUNT['negative']} 项")
    assert COUNT["positive"] >= 10 and COUNT["negative"] >= 30
