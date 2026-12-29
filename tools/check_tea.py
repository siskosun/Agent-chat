"""Isolated tests using two installed clients and the real HTTP service, never employee credentials."""

import concurrent.futures
import http.client
import json
import os
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path
from urllib.parse import urlsplit

HOME = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(HOME), str(HOME / "tests")]
from conftest import Clock, Fake, plain

from xinghuan.common import Offline, Problem
from xinghuan.core import Engine
from xinghuan.tea import API, Tea
from xinghuan.vault import Vault

SOURCE = Path(os.environ.get("TEAHOUSE_SOURCE", HOME.parent / "teahouse-service")).resolve()


@contextmanager
def sandbox():
    assert __debug__
    loader = (SOURCE / "node_modules/tsx/dist/loader.mjs").as_uri()
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.upper().startswith(("WB_", "PG", "NODE_", "DATABASE_", "FEISHU_", "OTEL_"))
    }
    with tempfile.TemporaryDirectory() as tmp:
        p = subprocess.Popen(
            ["node", "--import", loader, str(HOME / "tools/tea_sandbox.mts"), str(SOURCE)],
            cwd=tmp,
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            encoding="utf8",
        )
        try:
            ready = next((line for line in p.stdout if line.startswith("LAB-READY ")), None)
            if not ready:
                raise RuntimeError("fixture failed to start")
            url = ready.strip().split()[1]
            API(url)
            assert url.startswith("http://127.0.0.1:")
            yield url
        finally:
            if p.poll() is None:
                p.stdin.close()
            output = p.stdout.read()
            assert p.wait(timeout=60) == 0 and "LAB-CLOSED" in output, "fixture cleanup not confirmed"


class Browser:
    def __init__(self, url, uid):
        assert url.startswith("http://127.0.0.1:") and uid in (
            "ops",
            "qa",
            "lead",
            "analyst",
            "new",
            "dev",
        )
        self.url = url
        self.headers = {"Origin": url, "Content-Type": "application/json"}
        self.request("/auth/demo", {"uid": uid})

    def request(self, path, data=None, expected=200):
        conn = http.client.HTTPConnection("127.0.0.1", urlsplit(self.url).port, timeout=12)
        try:
            conn.request(
                "POST" if data is not None else "GET",
                path,
                json.dumps(data) if data is not None else None,
                self.headers,
            )
            r = conn.getresponse()
            body = json.loads(r.read())
            assert r.status == expected, (r.status, body.get("message"))
            if path == "/auth/demo":
                self.headers.update(
                    {"Cookie": r.headers["Set-Cookie"].split(";")[0], "x-wb-csrf": body["csrf"]}
                )
            return body
        finally:
            conn.close()

    def approve(self, tea):
        url = tea.link()
        assert url.startswith(self.url + "/duet/link?id=")
        tea.sync()
        assert not tea.connected
        self.request("/duet/approve", {"id": tea.config["id"]})
        tea.sync()
        assert tea.connected


class Inspect(API):
    def __init__(self, url):
        super().__init__(url)
        self.writes = []
        self.lose = ""
        self.offline = False

    def post(self, path, secret, body):
        if self.offline:
            raise Offline("模拟掉线")
        self.writes.append(body.copy())
        value = super().post(path, secret, body)
        if self.lose and self.lose == body.get("op"):
            self.lose = ""
            raise Offline("模拟回执丢失")
        return value


def fails(action):
    try:
        action()
    except Problem:
        return True
    raise AssertionError("unexpected access")


def suite(url, path):
    clock = Clock()
    stack = ExitStack()

    def endpoint(name, uid, bind=True):
        v = Vault(path / name, plain)
        stack.callback(v.close)
        client = Fake()
        e = Engine(v, client, clock)
        e.tea = Tea(v, Inspect(url), clock)
        if bind:
            Browser(url, uid).approve(e.tea)
        return e

    def tick(*engines, times=1):
        for _ in range(times):
            for e in engines:
                for r in list(e.rooms.values()):
                    e.poll_room(r)
                    assert not r.paused, r.reason
            clock.add(2)

    def host(e, count=12, uid="qa"):
        clock.t = time.time()
        assert any(x["id"] == uid for x in e.tea.roster()["people"])
        return e.tea.host(e, e.client.tids[0], uid, "隔离暗号天河猫", ["数据", "产品"], count, 0, True)

    def join(e, rid):
        e.tea.sync()
        selected = next(x for x in e.tea.view()["items"] if x["id"] == rid)
        return e.tea.accept(e, e.client.tids[1], rid, selected, True)

    with stack:
        a = endpoint("a", "ops")
        b = endpoint("b", "qa")
        c = endpoint("c", "lead")
        b2 = endpoint("other", "qa")
        assert not any(row["id"] == "ops" for row in a.tea.roster()["people"])
        assert len(Browser(url, "qa").request("/duet/devices")) == 2
        Browser(url, "lead").request("/duet/revoke", {"id": b.tea.config["id"]}, 404)
        rid = host(a)
        a.tea.api.lose = "create"
        tick(a, times=5)
        assert not a.client.sent and a.rooms[rid].phase == "invited"
        c.tea.sync()
        assert not c.tea.inbox
        for call in ["status", "accept", "decline"]:
            fails(
                lambda call=call: c.tea.call(call, id=rid, **({"after": 0} if call == "status" else {}))
            )
        join(b, rid)
        join(b2, rid)
        assert not a.client.sent and not b.client.sent
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            res = list(pool.map(lambda x: x.tea.call("accept", id=rid), [b, b2]))
        assert sorted(x["state"] for x in res) == ["active", "claimed"]
        if res[0]["state"] != "active":
            b, b2 = b2, b
        tick(b, b2)
        assert b.rooms[rid].started and b2.rooms[rid].terminal
        assert b2.tea.call("status", id=rid, after=0) == {"state": "claimed"}
        assert not b2.client.sent
        print("directory / consent / independent reviewer / single winner OK", flush=True)
        for side in [a, b]:
            side.tea.api.lose = "put"
        tick(a, b, times=8)
        a.tea.api.offline = True
        sent = len(a.client.sent)
        tick(a, b, times=8)
        assert len(a.client.sent) == sent and a.rooms[rid].note
        a.tea.api.offline = False
        recovered = Engine(a.store, a.client, clock)
        recovered.tea = Tea(a.store, a.tea.api, clock)
        recovered.tea.sync()
        a = recovered
        tick(a, b, times=93)
        for e in (a, b):
            r = e.rooms[rid]
            assert r.phase == "done" and len(r.history) == 12, (r.phase, len(r.history))
            assert len(e.client.sent) == 6
            data = json.dumps(e.tea.api.writes, ensure_ascii=False)
            assert all(x not in data for x in ["隔离暗号天河猫", *e.client.tids, "纸艺", "折痕", "XH-"])
        assert [x["body"] for x in a.rooms[rid].history] == [x["body"] for x in b.rooms[rid].history]
        print("12 replies / secret isolation / lost receipts / offline / engine restart OK", flush=True)
        rid = host(a, 6)
        tick(a, times=2)
        b.tea.sync()
        b.tea.decline(rid)
        tick(a, times=4)
        assert a.rooms[rid].terminal and "婉拒" in a.rooms[rid].reason
        rid = host(a, 4, "new")
        tick(a, times=3)
        assert not a.rooms[rid].wire["delivered"]
        n = endpoint("first", "new")
        tick(a, times=3)
        join(n, rid)
        tick(n)
        Browser(url, "new").request("/duet/revoke", {"id": n.tea.config["id"]})
        tick(a, n, times=4)
        assert n.rooms[rid].terminal and a.rooms[rid].terminal and not n.client.sent
        print("decline / employee without Agent card / late enrolment / revocation OK", flush=True)
        rid = host(a, 8)
        tick(a, times=2)
        join(b, rid)
        tick(b, a, times=3)
        a.action(rid, "stop")
        tick(a, b, times=6)
        assert all(e.rooms[rid].terminal and not e.rooms[rid].cancel_pending for e in (a, b))
        print("remote stop OK", flush=True)
        rid = host(a, 2)
        tick(a, times=2)
        join(b, rid)
        tick(b)
        b.tea.api.lose = "put"
        for _ in range(30):
            tick(a, b)
            if b.rooms[rid].note:
                break
        assert b.rooms[rid].phase == "deliver" and b.rooms[rid].note
        tick(a, times=6)
        assert a.rooms[rid].phase == "done"
        tick(b, times=3)
        assert b.rooms[rid].phase == "done" and len(b.rooms[rid].history) == 2
        print("final receipt lost after server cleanup OK", flush=True)


if __name__ == "__main__":
    with sandbox() as url, tempfile.TemporaryDirectory() as temp:
        suite(url, Path(temp))
