from concurrent.futures import Future
from copy import deepcopy

import pytest

from xinghuan.common import Offline, Problem
from xinghuan.group_client import GroupClient
from xinghuan.tea import Disconnected, Tea


class Rooms:
    site = "fixture"

    def __init__(self):
        self.config = {"site": self.site, "secret": "test", "uid": "owner", "id": "device", "pub": "pub"}
        self.room = {
            "roomId": "room",
            "label": "12345678",
            "slot": "A",
            "state": "active",
            "revision": 1,
            "expiresAtMs": 4000000000000,
            "boundHere": False,
        }
        self.job = {
            "roomId": "room",
            "revision": 1,
            "slot": "A",
            "jobId": "question",
            "events": [{"actor": "A", "seq": 1, "text": "取名"}],
        }
        self.calls = []
        self.error = None
        self.lost = False

    def post(self, path, secret, body):
        self.calls.append(body)
        if self.error:
            raise self.error
        match body["op"]:
            case "me":
                return {"user": "owner", "id": "device", "pub": "pub", "name": "测试"}
            case "inbox":
                return {"invitations": []}
            case "room_list":
                return {"rooms": [self.room.copy()]}
            case "room_poll":
                return {
                    "state": self.room["state"],
                    "revision": self.room["revision"],
                    "job": deepcopy(self.job),
                }
            case "room_result":
                self.job = None
                if self.lost:
                    self.lost = False
                    raise Offline("lost")
        return {"ok": True}

    @property
    def results(self):
        return [c for c in self.calls if c["op"] == "room_result"]


def immediate(call):
    f = Future()
    try:
        f.set_result(call())
    except (Problem, OSError) as exc:
        f.set_exception(exc)
    return f


@pytest.fixture
def group(env):
    env.api = Rooms()
    tea = env.e.tea = Tea(env.e.store, env.api, env.clock)
    tea.save(env.api.config)
    tea.sync()
    env.start = lambda: GroupClient(env.e, env.clock, immediate)
    env.g = env.start()
    env.g.command("refresh")
    env.g.tick()

    def bind(auto=False):
        env.g.command("bind", room=env.api.room, tid=env.a, consent=True, auto=auto)
        env.g.tick()

    env.bind = bind

    def poll(n=1):
        for _ in range(n):
            env.clock.add(4)
            env.g.tick()
            env.g.tick()

    env.poll = poll
    return env


def test_review(group):
    e = group
    e.bind()
    e.poll(2)
    assert not e.c.sent
    e.g.command("accept", jid="question")
    e.poll(3)
    assert len(e.c.sent) == 1 and e.g.view()["draft"] and not e.api.results
    e.g.command("accept", jid="question", text="星海")
    e.poll(4)
    assert e.api.results == [
        {
            "op": "room_result",
            "roomId": "room",
            "revision": 1,
            "jobId": "question",
            "text": "星海",
            "status": "ok",
        }
    ]
    assert e.a not in str(e.api.calls)
    assert all(
        c.keys() <= {"op", "roomId", "revision", "jobId", "slot", "consent", "mode", "text", "status"}
        for c in e.api.calls
    )


def test_busy(group):
    e = group
    e.bind()
    with pytest.raises(Problem, match="群任务"):
        e.local()
    e.g.command("unbind")
    e.api.error = Offline("down")
    e.poll()
    e.g = e.start()
    e.api.error = None
    e.poll()
    assert not e.g.binding and e.api.calls[-1]["op"] == "room_unbind"
    e.local()
    e.g.command("refresh")
    e.g.tick()
    with pytest.raises(Problem, match="占用"):
        e.bind()


@pytest.mark.parametrize(
    "reason", ["decline", "pause", "switch", "expired", "revoked", "gone", "edited", "missing"]
)
def test_stale(group, reason):
    e = group
    e.bind()
    e.poll()
    e.g.command("accept", jid="question")
    e.poll(2)
    e.g.command(
        "decline" if reason == "decline" else "accept",
        jid="question",
        text="C:\\private\\key" if reason == "edited" else "星海",
    )
    e.poll()
    match reason:
        case "pause":
            e.api.room.update(state="paused", revision=2)
        case "switch":
            e.e.tea.config = dict(e.api.config, uid="other")
        case "expired":
            e.clock.t = 4100000000
        case "revoked":
            e.api.error = Disconnected()
        case "gone":
            e.api.error = Problem()
        case "missing":
            e.api.job = None
    e.poll(4)
    assert not any("text" in c for c in e.api.calls)
    assert [r["status"] for r in e.api.results] == {"decline": ["declined"], "edited": ["blocked"]}.get(
        reason, []
    )


def test_auto_retry_restart(group):
    e = group
    e.bind(True)
    e.api.lost = True
    e.poll(3)
    assert len(e.api.results) == 1
    e.g = e.start()
    e.poll(5)
    assert not e.g.auto and len(e.c.sent) == 1
    assert len(e.api.results) == 2 and e.api.results[0] == e.api.results[1]
    assert e.api.results[0]["status"] == "ok"


def test_uncertain(group):
    e = group
    e.c.uncertain = True
    e.bind(True)
    e.poll()
    e.g = e.start()
    e.poll(3)
    assert len(e.c.sent) == 1 and not e.api.results


@pytest.mark.parametrize("kind", ["tool", "wrong", "secret", "private"])
def test_no_private(group, kind):
    e = group
    e.bind(True)
    e.poll()
    turn = e.c.data[e.a][0]
    match kind:
        case "tool":
            turn["items"].append({"type": "commandExecution", "text": "private"})
        case "wrong":
            turn["items"][-1]["text"] = "XH-000\nprivate"
        case "secret":
            turn["items"][-1]["text"] += "\ntoken=private"
        case "private":
            turn["items"][0]["content"][0]["text"] = "private"
    e.poll(5)
    assert len(e.api.results) == 1 and e.api.results[0]["status"] == "blocked"
    assert "private" not in str(e.api.calls) and not any("text" in c for c in e.api.calls)


def test_unbind_during_confirmation_poll(group):
    e = group
    e.bind()
    e.poll()
    e.g.command("accept", jid="question")
    e.g.tick()
    e.g.command("unbind")
    e.g.tick()
    e.poll()
    assert not e.c.sent and not e.api.results and not e.g.binding


def test_pause_while_running_then_continue(group):
    e = group
    e.bind(True)
    e.poll()
    e.api.room.update(revision=2, state="paused")
    e.api.job = None
    e.poll()
    assert len(e.c.sent) == 1 and not e.api.results
    e.api.room.update(state="active")
    e.api.job = {
        "roomId": "room",
        "slot": "A",
        "jobId": "next",
        "revision": 2,
        "events": [{"actor": "A", "seq": 2, "text": "next"}],
    }
    e.poll(5)
    assert len(e.c.sent) == 2
    assert [r["jobId"] for r in e.api.results] == ["next"]


def test_unsupported(group):
    e = group
    e.api.error = Problem()
    e.g.command("refresh")
    e.g.tick()
    assert not e.g.rooms and e.e.tea.connected
    e.local()


@pytest.mark.parametrize("same", [True, False])
def test_offline_restart_stop_before_me(group, same):
    e = group
    e.bind(True)
    e.poll(2)
    assert e.g.view()["phase"] == "sending" and not e.api.results
    e.api.error = Offline("down")
    tea = e.e.tea = Tea(e.e.store, e.api, e.clock)
    tea.sync()
    e.g = e.start()
    assert not tea.view()["connected"] and "phase" not in e.g.view()
    e.g.command("unbind")
    e.g = e.start()
    assert e.g.view()["stopping"] and "result" not in e.g.binding
    e.poll(2)
    e.api.error = None
    tea.sync()
    if not same:
        tea.config = dict(tea.config, uid="other")
    e.poll(4)
    assert not e.g.binding and not e.api.results
    assert sum(c["op"] == "room_unbind" for c in e.api.calls) == int(same)


@pytest.mark.parametrize("case", ["complete", "delayed", "uncertain", "wrong"])
def test_unbind_running_reconcile_before_selection(group, case):
    e = group
    e.c.uncertain = case == "uncertain"
    e.bind(True)
    e.poll()
    assert e.g.view()["phase"] == "running"
    turn = e.c.data[e.a][0]
    if case == "delayed":
        turn["status"] = "inProgress"
    elif case == "wrong":
        turn["items"][0]["content"][0]["text"] = "private"
    e.g.command("unbind")
    e.poll()
    e.g = e.start()
    assert not e.g.binding
    e.g.command("refresh")
    e.g.tick()
    if case != "complete":
        with pytest.raises(Problem, match="占用"):
            e.bind()
        with pytest.raises(Problem, match="群任务"):
            e.local()
    if case == "complete":
        e.bind()
    if case == "delayed":
        turn["status"] = "completed"
        e.local()
    assert not e.api.results and len(e.c.sent) == 1


@pytest.mark.parametrize("case", ["tool", "tag", "timeout", "late_tool"])
@pytest.mark.parametrize("next_question", [False, True])
def test_terminal_exact_successor(group, case, next_question):
    e = group
    e.bind(True)
    first = deepcopy(e.api.job)
    e.poll()
    turn = e.c.data[e.a][0]
    if case in ("tool", "late_tool"):
        turn["items"].append({"type": "commandExecution", "text": "private"})
    elif case == "tag":
        turn["items"][-1]["text"] = "wrong"
    else:
        e.clock.add(241)
    if case == "late_tool":
        turn["status"] = "inProgress"
    e.poll(3)
    assert not e.g.binding.get("job")
    assert e.api.results[0]["status"] == ("failed" if case == "timeout" else "blocked")
    assert "text" not in e.api.results[0]
    if next_question:
        turn["status"] = "completed"
        e.api.job = dict(first, jobId="another")
        e.poll(5)
        assert len(e.c.sent) == 2
        assert [c["jobId"] for c in e.api.results] == ["question", "another"]
        assert e.api.results[1]["status"] == "ok"
    e.g.command("unbind")
    e.poll()
    e.g = e.start()
    if case == "late_tool" and not next_question:
        with pytest.raises(Problem, match="群任务"):
            e.local()
        turn["status"] = "completed"
    e.local()
    row = e.e.store.group_state("job", first["jobId"])
    assert row["end"] == turn["id"] and "draft" not in row
    assert "private" not in str(e.api.calls)


@pytest.mark.parametrize("case", ["wrong_input", "uncertain", "failed", "interrupted"])
def test_terminal_without_proof_stays_reserved(group, case):
    e = group
    e.c.uncertain = case == "uncertain"
    e.bind(True)
    e.poll()
    turn = e.c.data[e.a][0]
    if case == "wrong_input":
        turn["items"][0]["content"][0]["text"] = "private"
    elif case == "uncertain":
        e.clock.add(241)
    else:
        turn["status"] = case
        e.poll(2)
        assert not e.api.results
        e.clock.add(61)
    e.poll(5)
    e.g.command("unbind")
    e.poll()
    e.g = e.start()
    with pytest.raises(Problem, match="群任务"):
        e.local()
    assert len(e.c.sent) == 1 and len(e.api.results) == 1
    assert "text" not in e.api.results[0]
    assert "end" not in e.e.store.group_state("job", "question")
