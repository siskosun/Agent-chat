"""Extract all archives, verify hashes, check package policy, execute GUI --check and test the
packaged loopback server. Uses Windows Installer administrative extraction; never registers.

`--out <dir>` reads artifacts from <dir>/dist (default repository root).
`--allow-codex-unavailable` records `--check` exit 15/16 as an explicit uncovered environment
item; it never marks it as passing, and 11-14 always fail structurally.
"""

import http.client
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import tomllib
import zipfile
from pathlib import Path

sys.path.insert(0, ".")
import release_policy as policy
from release import ROOT, build_root, digest, sources

from xinghuan import VERSION
from xinghuan.mail import b64, post

TEXT_SCAN_LIMIT = 4 * 1024 * 1024


def manifest(base):
    return {p.relative_to(base).as_posix(): digest(p) for p in base.rglob("*") if p.is_file()}


def rel_paths(base):
    return sorted(p.relative_to(base).as_posix() for p in base.rglob("*") if p.is_file())


def unpack(dist, where, name):
    with zipfile.ZipFile(dist / (name + ".zip")) as z:
        assert z.testzip() is None and len(set(z.namelist())) == len(z.namelist())
        for rel in z.namelist():
            assert (where / rel).resolve().is_relative_to(where.resolve())
        z.extractall(where)


def run(cmd, **options):
    return subprocess.run(
        [str(x) for x in cmd],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        creationflags=subprocess.CREATE_NO_WINDOW,
        timeout=options.pop("timeout", 90),
        check=True,
        **options,
    )


def check_desktop(path, allow_codex):
    assert list((path.parent / "_internal").glob("_cffi_backend*.pyd")), "缺少 cffi 后端"
    before = manifest(path.parent)
    cp = subprocess.run(
        [str(path), "--check"],
        cwd=path.parent,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        creationflags=subprocess.CREATE_NO_WINDOW,
        timeout=120,
        check=False,
    )
    after = manifest(path.parent)
    assert after == before, "自检向安装包目录写入了文件"
    code = cp.returncode
    if code == 0:
        print("PASS 便携桌面 --check exit 0", flush=True)
        return code
    if allow_codex and code in (15, 16):
        print(
            f"WARN/未覆盖：Codex CLI 未就绪（--check={code}），已按 --allow-codex-unavailable 标记未覆盖，不计通过",
            flush=True,
        )
        return code
    tail = (cp.stderr or cp.stdout or b"").decode("utf8", errors="ignore")[-800:]
    raise AssertionError(f"桌面 --check 失败 exit={code}: {tail}")


def check_server(exe, data):
    args = ["--data", str(data)]
    run([exe, "init", *args])
    key = (data / "creator.key").read_text()
    assert len(key) == 43
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    p = subprocess.Popen(
        [str(exe), "serve", *args, "--port", str(port)],
        cwd=exe.parent,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    try:
        end = time.monotonic() + 15
        while time.monotonic() < end:
            assert p.poll() is None
            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=0.5)
            try:
                connection.request("GET", "/health")
                assert json.loads(connection.getresponse().read()) == {"ok": True, "protocol": 1}
                break
            except OSError:
                time.sleep(0.08)
            finally:
                connection.close()
        else:
            raise TimeoutError("Packaged relay did not start")
        ticket = b64(os.urandom(32))
        room = os.urandom(16).hex()
        post(url, key, {"op": "open", "room": room, "ticket": ticket})
        original = b64(os.urandom(80))
        obj = {"slot": "m1", "room": room}
        assert post(url, ticket, dict(**obj, op="put", data=original))["data"] == original
        assert post(url, ticket, dict(**obj, op="put", data=b64(os.urandom(80))))["data"] == original
        assert post(url, ticket, dict(**obj, op="get"))["data"] == original
    finally:
        if p.poll() is None:
            p.terminate()
            p.wait(6)
    run([exe, "clean", *args])


def registry_snapshot():
    import winreg

    def scan(path):
        try:
            key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_READ)
        except OSError:
            return None
        out = {}
        try:
            index = 0
            while True:
                try:
                    name, value, kind = winreg.EnumValue(key, index)
                except OSError:
                    break
                index += 1
                out["=" + str(name)] = (kind, repr(value))
            subs = []
            index = 0
            while True:
                try:
                    subs.append(winreg.EnumKey(key, index))
                except OSError:
                    break
                index += 1
            for sub in sorted(subs):
                out[sub] = scan(path + "\\" + sub)
        finally:
            winreg.CloseKey(key)
        return out

    return scan(r"Software\Xinghuan\Duet")


def userdata_snapshot():
    base = Path(os.environ.get("LOCALAPPDATA", "")) / "XinghuanDuet"
    if not base.exists():
        return None
    if not base.is_dir():
        return {"": digest(base)}
    return manifest(base)


def read_bytes_for(base):
    def read(rel):
        path = base / rel
        if path.stat().st_size > TEXT_SCAN_LIMIT:
            return b""
        return path.read_bytes()

    return read


def check_package(kind, base, docs):
    rels = rel_paths(base)
    errors = policy.package_entry_errors(kind, rels, read_bytes_for(base))
    assert not errors, (kind, errors)
    for name, source in docs.items():
        target = base / name
        assert target.is_file(), f"{kind} 缺少文档 {name}"
        assert target.read_bytes() == source.read_bytes(), f"{kind} 文档与仓库不一致：{name}"
    print(
        f"PASS {kind} 包内容与 Qt 策略通过（{len(rels)} 个文件，根目录与 _internal 允许集合、禁止项、哨兵均为空）",
        flush=True,
    )


def docs_for(kind):
    docs_dir = ROOT / "docs"
    out = {"NOTICES.txt": docs_dir / "NOTICES.txt"}
    if kind == "desktop":
        out["START.txt"] = docs_dir / "START.txt"
        out["SCENARIOS.md"] = docs_dir / "SCENARIOS.md"
    else:
        out["RELAY.md"] = docs_dir / "RELAY.md"
    for p in sorted((docs_dir / "licenses").glob("*.txt")):
        out["licenses/" + p.name] = p
    return out


def source_checks(src):
    src_manifest = manifest(src)
    expected = {p.relative_to(ROOT).as_posix(): digest(p) for p in sources()}
    assert src_manifest == expected, (
        "源码包清单与白名单不一致",
        sorted(set(src_manifest) ^ set(expected))[:8],
    )
    errors = policy.source_entry_errors(list(src_manifest))
    assert not errors, errors
    for doc in ("docs/COLLAB-RELEASE.md", "docs/VERIFICATION.md"):
        assert (src / doc).is_file(), f"源码包缺少 {doc}"
    release_doc = (src / "docs/COLLAB-RELEASE.md").read_text(encoding="utf-8")
    verify_doc = (src / "docs/VERIFICATION.md").read_text(encoding="utf-8")
    errors = policy.rollback_order_errors(release_doc)
    assert not errors, errors
    errors = policy.rollback_order_errors(verify_doc)
    assert not errors, ("docs/VERIFICATION.md 回退阶段顺序", errors)
    errors = policy.doc_requirement_errors(release_doc)
    assert not errors, errors
    print(
        f"PASS 源码包与白名单逐一相等（{len(src_manifest)} 个文件，含 tools/group_events.json、server/README.md、server/*.patch）",
        flush=True,
    )
    print(
        "PASS 源码包禁止项为空，docs/COLLAB-RELEASE.md 与 docs/VERIFICATION.md 存在，回退四阶段顺序正确",
        flush=True,
    )
    return src_manifest


def manifest_file_checks(dist):
    sums = dist / "SHA256SUMS.txt"
    lines = sums.read_text(encoding="ascii").splitlines()
    assert len(lines) == 4, f"SHA256SUMS.txt 应为 4 行，实际 {len(lines)} 行"
    names_to_digest = {}
    for line in lines:
        assert "  " in line, f"SHA256SUMS.txt 行格式错误：{line!r}"
        value, name = line.split("  ", 1)
        assert name not in names_to_digest, f"SHA256SUMS.txt 重复行：{name}"
        names_to_digest[name] = value
    errors = policy.artifact_manifest_errors(names_to_digest, VERSION)
    assert not errors, errors
    for name, value in names_to_digest.items():
        assert digest(dist / name) == value, f"摘要不匹配：{name}"
    expected = set(policy.artifact_names(VERSION))
    allowed = expected | {"SHA256SUMS.txt", "XinghuanDuet", "XinghuanRelay"}
    extras = sorted(p.name for p in dist.iterdir() if p.name not in allowed)
    assert not extras, f"dist 下存在未登记产物：{extras}"
    print(
        f"PASS 产物清单与摘要：版本 {VERSION}（semver 且与 pyproject.toml 一致，拒绝 0.6/v0.6），4 行 SHA256SUMS.txt 与实际文件一致",
        flush=True,
    )
    return names_to_digest


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    allow_codex = "--allow-codex-unavailable" in argv
    out = build_root(argv)
    dist = out / "dist"
    assert Path.cwd().resolve() == ROOT
    assert dist.is_dir(), f"缺少产物目录：{dist}"
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    errors = policy.validate_version(VERSION, pyproject["project"]["version"])
    assert not errors, errors
    manifest_file_checks(dist)
    names = policy.artifact_names(VERSION)

    reg_before = registry_snapshot()
    data_before = userdata_snapshot()

    with tempfile.TemporaryDirectory(prefix="Duet 验收 ") as temp:
        test = Path(temp)
        for name in names[:3]:
            unpack(dist, test, name[:-4])
        src = test / ("XinghuanDuet-" + VERSION + "-source")
        source_checks(src)
        desktop = test / "XinghuanDuet"
        relay = test / "XinghuanRelay"
        desktop_manifest = manifest(desktop)
        relay_manifest = manifest(relay)
        assert desktop_manifest == manifest(dist / "XinghuanDuet"), "便携包与 dist 不一致"
        assert relay_manifest == manifest(dist / "XinghuanRelay"), "中转包与 dist 不一致"
        check_package("desktop", desktop, docs_for("desktop"))
        check_package("relay", relay, docs_for("relay"))
        check_desktop(desktop / "XinghuanDuet.exe", allow_codex)
        assert manifest(desktop) == desktop_manifest, "自检后便携桌面目录发生变化"
        check_server(relay / "XinghuanRelay.exe", test / "中转 数据")
        print("PASS 打包中转 init/serve/health/重复写/清理", flush=True)

        msi = dist / names[3]
        dest = test / "Administrative image"
        dest.mkdir()
        # Windows Installer requires NAME="value" rather than quoting the full assignment.
        binary = Path(os.environ["SystemRoot"]) / "System32/msiexec.exe"
        assert all('"' not in str(p) for p in (binary, msi, dest))
        subprocess.run(
            f'"{binary}" /a "{msi}" /qn TARGETDIR="{dest}"',
            executable=str(binary),
            shell=False,
            check=True,
            timeout=120,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        payload = dest / "Programs" / "XinghuanDuet"
        assert manifest(payload) == desktop_manifest, "MSI 管理解包 payload 与便携桌面不一致"
        check_package("desktop", payload, docs_for("desktop"))
        check_desktop(payload / "XinghuanDuet.exe", allow_codex)
        print(
            f"PASS MSI 管理解包 payload 与便携包 manifest 相等（{len(desktop_manifest)} 个文件），未注册产品",
            flush=True,
        )

    reg_after = registry_snapshot()
    data_after = userdata_snapshot()
    assert reg_after == reg_before, "HKCU\\Software\\Xinghuan\\Duet 在验证期间发生变化"
    assert data_after == data_before, "%LOCALAPPDATA%\\XinghuanDuet 在验证期间发生变化"
    print("PASS 注册表 HKCU\\Software\\Xinghuan\\Duet 与用户数据目录快照未变化", flush=True)
    print("PASS 回退清单顺序：先停派发和外发 → 再核实未决回执 → 关闭新增能力 → 切回兼容客户端与服务端", flush=True)
    if allow_codex:
        print("WARN/未覆盖：Codex CLI 未就绪时的打包桌面 --check（exit 15/16）不计通过", flush=True)
    print("通过：R01 发布校验（离线、结构断言全部通过）", flush=True)


if __name__ == "__main__":
    main()
