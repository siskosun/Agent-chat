"""Extract all archives, verify hashes, execute GUI --check and test the packaged loopback server."""

import http.client
import json
import os
import socket
import subprocess
import tempfile
import time
import zipfile
from pathlib import Path

from release import DESKTOP, OUT, ROOT, SERVER, SOURCE, digest, sources

from xinghuan.mail import b64, post


def manifest(base):
    return {p.relative_to(base).as_posix(): digest(p) for p in base.rglob("*") if p.is_file()}


def unpack(where, name):
    with zipfile.ZipFile(OUT / (name + ".zip")) as z:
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
        timeout=90,
        check=True,
        **options,
    )


def check_desktop(path):
    assert list((path.parent / "_internal").glob("_cffi_backend*.pyd"))
    run([path, "--check"], cwd=path.parent)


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


def main():
    assert Path.cwd().resolve() == ROOT
    lines = (OUT / "SHA256SUMS.txt").read_text().splitlines()
    assert len(lines) == 4
    for line in lines:
        h, p = line.split("  ")
        assert digest(OUT / p) == h
    with tempfile.TemporaryDirectory(prefix="Duet 验收 ") as temp:
        test = Path(temp)
        for name in [DESKTOP, SERVER, SOURCE]:
            unpack(test, name)
        src = test / SOURCE
        assert manifest(src) == {p.relative_to(ROOT).as_posix(): digest(p) for p in sources()}
        print("Source package matches allowlist", len(sources()), flush=True)
        desktop = test / "XinghuanDuet"
        relay = test / "XinghuanRelay"
        for d in [desktop, relay]:
            assert manifest(d) == manifest(OUT / d.name)
        check_desktop(desktop / "XinghuanDuet.exe")
        print("Portable desktop --check passed", flush=True)
        check_server(relay / "XinghuanRelay.exe", test / "中转 数据")
        print("Packaged relay init, serve, health, immutable put/get and cleanup passed", flush=True)
        msi = OUT / (DESKTOP + ".msi")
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
            timeout=90,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        payload = dest / "Programs" / "XinghuanDuet"
        assert manifest(payload) == manifest(desktop)
        check_desktop(payload / "XinghuanDuet.exe")
        print(
            "Administrative extraction equals portable package, --check passed, files",
            len(manifest(payload)),
            flush=True,
        )


if __name__ == "__main__":
    main()
