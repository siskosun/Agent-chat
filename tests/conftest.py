import os
import re
import threading
import time
import uuid
from types import SimpleNamespace

import pytest
from waitress import create_server

from xinghuan.common import Offline, Problem
from xinghuan.core import Engine
from xinghuan.mail import b64
from xinghuan.relay import Relay
from xinghuan.vault import Vault


class Clock:
    def __init__(self):
        self.t = time.time()

    def __call__(self):
        return self.t

    def add(self, n=2):
        self.t += n


class Fake:
    def __init__(self):
        self.tids = [str(uuid.uuid4()), str(uuid.uuid4())]
        self.data = {
            tid: [{"id": str(uuid.uuid4()), "status": "completed", "items": []}] for tid in self.tids
        }
        self.sent = []
        self.down = False
        self.uncertain = False
        self.output = None

    def diagnose(self):
        return "codex-cli TEST"

    def threads(self, search="", cursor=None):
        rows = [
            {
                "id": tid,
                "title": ["茶室邀请卡 · 视觉设计", "纸艺工作坊 · 可行性"][i],
                "updated": int(time.time()),
            }
            for i, tid in enumerate(self.tids)
        ]
        return {"rows": [r for r in rows if search in r["title"] or search == r["id"]], "cursor": None}

    def snapshot(self, tid):
        if self.down:
            raise Offline("断线")
        if tid not in self.data:
            raise Problem("会话不可用")
        return self.threads(tid)["rows"][0]["title"], self.data[tid][:3]

    def send(self, tid, text):
        self.sent.append((tid, text))
        if self.uncertain:
            return ""
        marker = re.match(r"【星环对话 ([0-9A-F]{12})】", text)[1]
        body = self.output or (
            "把邀请卡折成小茶窗，打开时可以看到一盏茶。"
            if tid == self.tids[0]
            else "先做白纸样张，检查折痕和开合方向，再确定纸张厚度。"
        )
        items = [
            {"type": "userMessage", "content": [{"type": "text", "text": text}]},
            {"type": "reasoning"},
            {"type": "agentMessage", "phase": "final_answer", "text": "XH-" + marker + "\n" + body},
        ]
        self.data[tid].insert(0, {"id": str(uuid.uuid4()), "status": "completed", "items": items})
        return str(uuid.uuid4())

    def idle(self):
        pass

    def close(self):
        pass


def plain(data, unseal=False):
    return data


@pytest.fixture
def env(tmp_path):
    ctx = SimpleNamespace()
    ctx.clock = Clock()
    ctx.c = Fake()
    ctx.a, ctx.b = ctx.c.tids
    ctx.path = tmp_path
    ctx.share = tmp_path / "shared"
    ctx.share.mkdir()
    ctx.folder = {"mode": "folder", "location": str(ctx.share)}
    ctx.stores = []
    ctx.roles = ["设计", "制造"]
    ctx.topic = "做一张纸艺茶室邀请卡"

    def engine(name):
        v = Vault(tmp_path / name, plain)
        ctx.stores.append(v)
        return Engine(v, ctx.c, ctx.clock)

    ctx.engine = engine
    ctx.e = engine("A")
    ctx.g = engine("B")

    def tick(*engines, n=1):
        for _ in range(n):
            for e in engines or (ctx.e, ctx.g):
                for r in list(e.rooms.values()):
                    e.poll_room(r)
            ctx.clock.add()

    ctx.tick = tick

    def local(**kw):
        return ctx.e.rooms[ctx.e.local(ctx.a, ctx.b, ctx.topic, ctx.roles, **kw)]

    ctx.local = local
    yield ctx
    for v in ctx.stores:
        v.close()


@pytest.fixture
def relay(env):
    access = b64(os.urandom(32))
    handler = Relay(env.path / "relay.db", access, limit=5, clock=env.clock)

    def start(port=0):
        server = create_server(handler, host="127.0.0.1", port=port, threads=2)
        t = threading.Thread(target=server.run, daemon=True)
        t.start()
        env.server = server
        env.t = t
        return int(server.effective_port)

    def stop():
        env.server.task_dispatcher.shutdown()
        env.server.close()
        env.t.join(2)

    port = start()
    env.transport = {"mode": "server", "location": f"http://127.0.0.1:{port}", "access": access}
    env.handler = handler
    env.start, env.stop, env.port = start, stop, port
    yield env
    stop()
