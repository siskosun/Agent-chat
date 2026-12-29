"""Use a local known baseline source ZIP to check legacy interoperability with no live account."""

import hashlib
import importlib.util
import sys
import tempfile
import time
import zipfile
from pathlib import Path

sys.path[:0] = [".", "tests"]
from conftest import Clock, Fake

from xinghuan import core, vault, wire
from xinghuan.team import STARTERS, extract_invite, invite_text

BASELINE = "1ccf8d03187bff7b266122705e73420520e1ce7d0de87654098dafff24e8d43b"


def verify(root):
    path = Path(sys.argv[1] if len(sys.argv) > 1 else "dist/XinghuanDuet-1.0.0-source.zip")
    if hashlib.sha256(path.read_bytes()).hexdigest() != BASELINE:
        raise ValueError("仅接受已核对的 1.0.0 源码包")
    prefix = "XinghuanDuet-1.0.0-source/xinghuan/"
    old = root / "v1"
    old.mkdir()
    with zipfile.ZipFile(path) as archive:
        for py in ("__init__", "common", "core", "wire", "mail", "codex", "vault"):
            (old / (py + ".py")).write_bytes(archive.read(prefix + py + ".py"))
    spec = importlib.util.spec_from_file_location("old_duet", old / "__init__.py")
    previous = importlib.util.module_from_spec(spec)
    sys.modules["old_duet"] = previous
    spec.loader.exec_module(previous)
    from old_duet import core as old_core
    from old_duet import vault as old_vault
    from old_duet import wire as old_wire

    assert previous.VERSION == "1.0.0"
    starter = STARTERS[2]
    store = root / "data"
    store.mkdir()
    transport = {"mode": "folder", "location": str(store)}
    for old_host in (True, False):
        model = Fake()
        clock = Clock()
        clock.t = time.time()
        directory = root / ("host1" if old_host else "host2")
        a, b = directory / "a", directory / "b"
        old_side = a if old_host else b
        host, guest = (old_core, core) if old_host else (core, old_core)
        hw, gw = (old_wire, wire) if old_host else (wire, old_wire)
        hv, gv = (old_vault, vault) if old_host else (vault, old_vault)
        e = host.Engine(hv.Vault(a), model, clock)
        g = guest.Engine(gv.Vault(b), model, clock)

        def step(e=e, g=g, clock=clock):
            for engine in (e, g):
                for room in engine.rooms.values():
                    engine.poll_room(room)
            clock.add(2)

        try:
            key = e.host(
                model.tids[0], starter.topic, starter.roles, transport, limit=4, gap=0, auto=True
            )
            step()
            code = hw.encode_invite(e.rooms[key])
            if old_host:
                code = extract_invite(invite_text(code, True))
            info = gw.preview(code, str(store), clock())
            g.guest(model.tids[1], code, str(store), info, True)
            for _ in range(3):
                step()
            assert not model.sent
            e.action(key, "confirm", g.rooms[key].own_code)
            for _ in range(42):
                step()
            first, second = e.rooms[key], g.rooms[key]
            assert first.phase == second.phase == "done"
            assert len(model.sent) == 4 and [v["body"] for v in first.history] == [
                v["body"] for v in second.history
            ]
        finally:
            e.store.close()
            g.store.close()
        updated = vault.Vault(old_side)
        assert updated.all()[key].phase == "done"
        updated.connection(transport)
        updated.close()
        rollback = old_vault.Vault(old_side)
        assert rollback.all()[key].phase == "done"
        rollback.close()
        print(
            "PASS",
            "1.0 host" if old_host else "current host",
            "pairing, original turns, final ack, state reopen in both versions",
        )


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        verify(Path(tmp))
