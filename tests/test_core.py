import copy
import os
import uuid

import pytest

from xinghuan.codex import desktop_thread
from xinghuan.common import Problem, safe_text
from xinghuan.vault import Vault, protect


def test_realistic_alternation(env):
    r = env.local(limit=10, gap=4)
    env.tick(n=100)
    assert r.phase == "done" and len(r.history) == len(env.c.sent) == 10
    assert [t for t, p in env.c.sent] == [env.a, env.b] * 5
    for i, (tid, p) in enumerate(env.c.sent):
        assert env.topic in p
        if i:
            assert r.history[i - 1]["body"] in p
    assert len({x["turn"] for x in r.history}) == 10
    assert not r.pending and not r.wire


def test_state_snapshot(env):
    r = env.local()
    env.tick()
    assert "pending" not in r.view() and r.view()["waiting"]
    assert r.phase == "waiting"
    old = env.e.store.all()[r.id]
    assert old.pending["queue"] and old.pending["prompt"] == env.c.sent[0][1]


def test_read_failure_and_dead_worker(env):
    r = env.local()
    env.tick()
    env.c.down = True
    env.e.store.close()
    env.e = env.engine("A")
    r = env.e.rooms[r.id]
    env.tick(n=15)
    assert r.failures >= 2 and r.pending and len(env.c.sent) == 1
    env.c.down = False
    env.tick(n=80)
    assert len(env.c.sent) == 6 and r.phase == "done"


def test_interrupted_intent_no_resend(env):
    env.c.uncertain = True
    r = env.local()
    env.tick(n=130)
    assert r.paused and r.pending and len(env.c.sent) == 1
    env.e.action(r.id, "resume")
    env.tick(n=130)
    assert r.paused and len(env.c.sent) == 1
    env.e.action(r.id, "stop")
    assert r.terminal
    env.e.action(r.id, "delete")
    assert not env.e.rooms and not env.e.store.all()


def test_preflight_stop(env):
    env.local()
    orig = env.c.snapshot

    def hook(tid):
        env.e.blocked = lambda rid: True
        return orig(tid)

    env.c.snapshot = hook
    env.tick(n=10)
    assert not env.c.sent


def test_review_and_pause(env):
    r = env.local(auto=False)
    env.tick(n=10)
    assert r.phase == "review" and len(env.c.sent) == 1
    env.e.action(r.id, "pause")
    with pytest.raises(Problem):
        env.e.action(r.id, "approve", "新正文")
    env.e.action(r.id, "resume")
    with pytest.raises(Problem):
        env.e.action(r.id, "approve", "api_key = 12345678")
    env.e.action(r.id, "approve", "新正文")
    env.tick(n=15)
    assert r.phase == "review" and len(env.c.sent) == 2
    assert "新正文" in env.c.sent[-1][1]
    env.e.action(r.id, "stop")
    env.tick(n=5)
    assert r.terminal and len(env.c.sent) == 2


@pytest.mark.parametrize(
    "mode", ["before", "tool", "marker", "user", "other", "commentary", "outside", "failed"]
)
def test_suppresses_other_activity(env, mode):
    r = env.local()
    if mode == "before":
        env.c.data[env.a][0]["id"] = str(uuid.uuid4())
    env.tick()
    t = env.c.data[env.a][0]
    if mode == "tool":
        t["items"].insert(1, {"type": "commandExecution"})
    if mode == "marker":
        t["items"][-1]["text"] = "unmarked"
    if mode == "user":
        t["items"][0]["content"][0]["text"] = "other"
    if mode == "other":
        t["items"].append({"type": "userMessage", "content": []})
    if mode == "commentary":
        t["items"][-1]["phase"] = "commentary"
    if mode == "outside":
        env.c.data[env.a].insert(0, copy.deepcopy(t))
    if mode == "failed":
        t["status"] = "failed"
    env.tick(n=10)
    assert r.paused and not r.history and len(env.c.sent) <= 1
    env.e.action(r.id, "resume")
    env.tick(n=10)
    assert r.paused and not r.history and len(env.c.sent) <= 1


def test_session_lock(env):
    env.local()
    with pytest.raises(Problem):
        env.local()
    with pytest.raises(Problem):
        env.e.local(env.a, env.a, env.topic, env.roles)
    assert not env.c.sent


@pytest.mark.parametrize(
    "v",
    [
        "\x00",
        "a\u200b",
        "XHD1-12345",
        "-----BEGIN PRIVATE KEY-----",
        "https://site?access_token=abcdefg",
        "D:\\hello",
        "sk-proj-1234567890",
        "x" * 1300,
    ],
)
def test_blocked(v):
    with pytest.raises(Problem):
        safe_text(v)


def test_original_thread_required(env):
    t = {"id": env.a, "originator": "Codex Desktop", "path": "c:/sessions/abc"}
    assert desktop_thread(t)
    for k, v in {
        "parentThreadId": env.b,
        "forkedFromId": env.b,
        "ephemeral": True,
        "originator": "CLI",
        "path": "C:/archived_sessions/t",
    }.items():
        assert not desktop_thread({**t, k: v})


def test_expiry_while_paused(env):
    r = env.local()
    env.e.action(r.id, "pause")
    env.clock.add(25 * 3600)
    env.tick()
    assert not env.c.sent and r.phase == "expired"


@pytest.mark.skipif(os.name != "nt", reason="Win32")
def test_dpapi(env):
    v = Vault(env.path / "protected")
    r = env.local()
    v.put(r)
    assert v.all()[r.id] == r
    v.close()
    assert env.topic.encode() not in (env.path / "protected" / "rooms.sqlite3").read_bytes()
    with pytest.raises(Problem):
        protect(b"garbage", True)


def test_disk_error_prevents_queue(env):
    env.local()

    def full(room):
        raise OSError("disk full")

    env.e.store.put = full
    with pytest.raises(OSError):
        env.tick()
    env.tick()
    assert env.e.failstop and not env.c.sent
