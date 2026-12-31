from concurrent.futures import Future
from copy import deepcopy

import pytest

from xinghuan.common import Offline, Problem
from xinghuan.core import WAIT_LIMIT, Engine
from xinghuan.group_client import GroupClient
from xinghuan.group_turn import Reason
from xinghuan.tea import Disconnected, Tea
from xinghuan.vault import Vault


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
        self.bind_error = None
        self.bind_ok = True
        self.bindings = {}

    def post(self, path, secret, body):
        self.calls.append(body)
        if self.error:
            raise self.error
        match body["op"]:
            case "me":
                return {
                    "user": self.config["uid"],
                    "id": self.config["id"],
                    "pub": self.config["pub"],
                    "name": "测试",
                }
            case "inbox":
                return {"invitations": []}
            case "room_list":
                return {"rooms": [self.room.copy()]}
            case "room_bind":
                if self.bind_error:
                    raise self.bind_error
                if not self.bind_ok:
                    return {"ok": False}
                self.bindings[self.config["id"]] = {
                    k: body[k] for k in ("roomId", "slot", "consent", "mode")
                }
                return {"ok": True}
            case "room_unbind":
                self.bindings.pop(self.config["id"], None)
                return {"ok": True}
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

    @property
    def binds(self):
        return [c for c in self.calls if c["op"] == "room_bind"]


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
    assert e.g.turn.reasons[-1] == (Reason.INPUT if kind == "private" else Reason.SAFETY)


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


def replace_job(e, revision):
    e.api.room.update(revision=revision)
    e.api.job = {
        "roomId": "room",
        "slot": "A",
        "jobId": f"replacement-{revision}",
        "revision": revision,
        "events": [{"actor": "人", "seq": revision, "text": f"限制第{revision}版"}],
    }


def old_turn(e, auto=True, when="running"):
    e.c.output = "旧稿"
    e.bind(auto)
    if not auto:
        e.poll()
        e.g.command("accept", jid="question")
    e.poll()
    turn = e.c.data[e.a][0]
    if when == "running":
        turn["status"] = "inProgress"
        e.poll()
    elif when == "draft":
        e.poll()
        assert e.g.view()["phase"] == ("sending" if auto else "preview")
        if not auto:
            e.g.command("accept", jid="question", text="旧稿")
    e.c.output = "新稿"
    return turn


@pytest.mark.parametrize("auto", [True, False])
@pytest.mark.parametrize("when", ["running", "completed", "draft"])
@pytest.mark.parametrize("last", [2, 3])
def test_replace_same_slot(group, auto, when, last):
    e = group
    turn = old_turn(e, auto, when)
    for revision in range(2, last + 1):
        replace_job(e, revision)
        e.poll()
        if when == "running":
            e.poll(4)
            assert not e.api.results
            assert len(e.c.sent) == 1
            assert not e.e.store.group_state("job", e.api.job["jobId"])
    turn["status"] = "completed"
    jid = e.api.job["jobId"]
    e.poll(5)
    if not auto:
        assert e.g.view()["phase"] == "confirm" and len(e.c.sent) == 1
        e.g.command("accept", jid=jid)
        e.poll(3)
        assert e.g.view()["draft"] == "新稿" and not e.api.results
        e.g.command("accept", jid=jid, text="新稿")
        e.poll(4)
    assert len(e.c.sent) == 2
    assert f"限制第{last}版" in e.c.sent[-1][1] and "旧稿" not in e.c.sent[-1][1]
    assert e.e.store.group_state("job", jid)["anchor"] == turn["id"]
    assert "draft" not in e.e.store.group_state("job", "question")
    assert [(r["jobId"], r.get("text")) for r in e.api.results] == [(jid, "新稿")]


@pytest.mark.parametrize("case", ["input", "anchor", "owner", "missing", "offline"])
def test_replace_requires_exact_owner_and_input(group, case):
    e = group
    turn = old_turn(e)
    replace_job(e, 2)
    e.poll(3)
    assert e.g.turn.reasons[-1] == Reason.BUSY
    turn["status"] = "completed"
    if case == "input":
        turn["items"][0]["content"][0]["text"] = "错位"
    elif case == "anchor":
        e.c.data[e.a][1]["id"] = e.b
    elif case == "owner":
        with e.e.store.group_write():
            e.e.store.group_state("thread", e.a, "other")
    elif case == "missing":
        e.c.data[e.a].pop(0)
    else:
        e.c.down = True
        e.poll(3)
        assert not e.api.results
        e.clock.add(WAIT_LIMIT)
    e.poll(5)
    assert len(e.c.sent) == 1
    assert "end" not in e.e.store.group_state("job", "question")
    assert [(r["status"], r.get("text")) for r in e.api.results] == [("failed", None)]
    assert e.g.turn.reasons[-1] == {"input": Reason.INPUT, "offline": Reason.TIMEOUT}.get(
        case, Reason.ANCHOR
    )


def test_replace_wait_cannot_be_extended_by_restart_or_new_revision(group):
    e = group
    turn = old_turn(e)
    replace_job(e, 2)
    e.poll(3)
    e.clock.add(WAIT_LIMIT - 20)
    e.g = e.start()
    replace_job(e, 3)
    e.poll(2)
    assert not e.api.results
    turn["status"] = "completed"
    e.poll(5)
    assert len(e.c.sent) == 1
    assert [(r["jobId"], r["status"]) for r in e.api.results] == [("replacement-3", "failed")]
    assert Reason.TIMEOUT in e.g.turn.reasons
    assert not e.g.auto


@pytest.mark.parametrize("resume", ["observed_pause", "immediate", "restart"])
@pytest.mark.parametrize("lost", [False, True])
def test_replace_resume_after_timeout(group, resume, lost):
    e = group
    turn = old_turn(e)
    replace_job(e, 2)
    e.api.lost = lost
    e.poll(WAIT_LIMIT // 4 + 2)
    e.g.tick()  # consume the room_result response or transport error
    assert [r["status"] for r in e.api.results] == ["failed"]
    if lost:
        assert e.g.binding["attempted"] and e.g.binding["retiring"]["until"] <= e.clock()
    else:
        assert e.g.binding["done"] == "replacement-2"
    assert "end" not in e.e.store.group_state("job", "question")
    e.api.room.update(state="paused")
    if resume == "observed_pause":
        e.poll()
    elif resume == "restart":
        e.g = e.start()

    # M08 accepts failure and resumes without changing the revision.
    e.api.room.update(state="active")
    replace_job(e, 2)
    e.api.job["jobId"] = "resumed"
    e.poll(2)
    assert len(e.c.sent) == 1 and len(e.api.results) == 1
    turn["status"] = "completed"
    e.poll(3)
    if resume == "restart":
        assert e.g.view()["phase"] == "confirm" and not e.g.auto
        e.g.command("accept", jid="resumed")
        e.poll(2)
        e.g.command("accept", jid="resumed", text="新稿")
    e.poll(4)
    assert [(r["jobId"], r["status"], r.get("text")) for r in e.api.results] == [
        ("replacement-2", "failed", None),
        ("resumed", "ok", "新稿"),
    ]
    assert len(e.c.sent) == 2
    assert e.e.store.group_state("job", "resumed")["anchor"] == turn["id"]


@pytest.mark.parametrize("cause", ["lost_result", "expired_claim"])
@pytest.mark.parametrize("recovery", ["resume", "restart", "wrong_input", "busy", "revoked"])
def test_replace_resume_across_revision_after_missed_pause(group, cause, recovery):
    e = group
    turn = old_turn(e)
    replace_job(e, 2)
    previous = []
    if cause == "lost_result":
        e.api.lost = True
        e.poll(WAIT_LIMIT // 4 + 2)
        e.g.tick()
        assert e.g.binding["attempted"]
        previous.append(("replacement-2", "failed", None))
        # The host resumes at revision 2, then supplements before the next poll.
    else:
        e.poll(2)
        e.clock.add(305)
        e.api.room.update(revision=3, state="paused")
        e.api.job = None
        e.api.error = Offline("pause response lost")
        e.poll()
        e.api.error = None
        assert e.g.binding["deadline"] < e.clock()
    if recovery != "busy":
        turn["status"] = "completed"
    if recovery == "wrong_input":
        turn["items"][0]["content"][0]["text"] = "错位"
    e.api.room.update(state="active")
    replace_job(e, 3)
    e.poll()
    if recovery == "restart":
        e.g = e.start()
    e.poll()
    assert len(e.c.sent) == 1
    prior = e.e.store.group_state("job", "question")
    if recovery in ("busy", "wrong_input"):
        assert "end" not in prior
        previous.append(("replacement-3", "failed", None))
    else:
        assert prior["end"] == turn["id"]
        if recovery == "revoked":
            e.api.error = Disconnected()
        else:
            if recovery == "restart":
                e.poll()
                assert e.g.view()["phase"] == "confirm" and not e.g.auto
                e.g.command("accept", jid="replacement-3")
                e.poll(2)
                e.g.command("accept", jid="replacement-3", text="新稿")
            previous.append(("replacement-3", "ok", "新稿"))
    e.poll(6)
    assert [(r["jobId"], r["status"], r.get("text")) for r in e.api.results] == previous
    assert len(e.c.sent) == (2 if recovery in ("resume", "restart") else 1)


@pytest.mark.parametrize("outage", [245, 305])
def test_replace_after_unrelated_failed_poll(group, outage):
    e = group
    turn = old_turn(e)
    e.api.error = Offline("poll did not reach server")
    e.poll()
    replace_job(e, 2)
    turn["status"] = "completed"
    e.clock.add(outage)
    e.api.error = None
    e.poll(6)
    assert [(r["status"], r.get("text")) for r in e.api.results] == [("ok", "新稿")]
    assert len(e.c.sent) == 2
    assert e.e.store.group_state("job", "replacement-2")["anchor"] == turn["id"]


def test_replace_retries_preserve_known_deadlines(group):
    e = group
    old_turn(e)
    replace_job(e, 2)
    e.poll()
    deadline = e.g.binding["deadline"]
    until = e.g.binding["retiring"]["until"]
    e.api.error = Offline("poll lost")
    e.poll(2)
    e.api.error = None
    e.poll(3)
    e.g = e.start()
    e.poll(2)
    assert e.g.binding["deadline"] == deadline
    assert e.g.binding["retiring"]["until"] == until
    assert len(e.c.sent) == 1 and not e.api.results


def test_replace_lost_claim_requires_live_server_job(group):
    e = group
    turn = old_turn(e)
    replace_job(e, 2)
    e.api.error = Offline("claim response lost")
    e.poll()
    e.clock.add(285)
    e.api.error = None
    turn["status"] = "completed"
    e.poll(2)
    assert e.e.store.group_state("job", "question")["end"] == turn["id"]
    # The server's first claim has expired before the final pre-send poll.
    e.clock.add(10)
    e.api.room.update(revision=3, state="paused")
    e.api.job = None
    e.poll(4)
    assert len(e.c.sent) == 1 and not e.api.results


def test_replace_late_approval_cannot_renew_claim(group):
    e = group
    turn = old_turn(e)
    replace_job(e, 2)
    e.poll()
    e.clock.add(210)
    turn["status"] = "completed"
    e.g = e.start()
    e.poll(3)
    assert e.g.view()["phase"] == "confirm" and not e.g.auto
    e.g.command("accept", jid="replacement-2")
    e.clock.add(90)
    e.poll(4)
    assert len(e.c.sent) == 1 and not e.api.results
    assert Reason.TIMEOUT in e.g.turn.reasons


@pytest.mark.parametrize("stop", ["pause", "unbind", "revoked", "expired", "superseded"])
def test_replace_repolls_after_old_end(group, stop):
    e = group
    turn = old_turn(e)
    replace_job(e, 2)
    e.poll(3)
    turn["status"] = "completed"
    e.poll()
    assert e.e.store.group_state("job", "question")["end"] == turn["id"]
    if stop == "pause":
        e.api.room.update(state="paused", revision=3)
        e.api.job = None
    elif stop == "unbind":
        e.g.command("unbind")
    elif stop == "revoked":
        e.api.error = Disconnected()
    elif stop == "expired":
        e.clock.t = 4100000000
    else:
        replace_job(e, 3)
    e.poll(6)
    if stop == "revoked":
        assert e.g.turn.reasons[-1] == Reason.AUTH
    if stop == "superseded":
        assert len(e.c.sent) == 2 and "限制第3版" in e.c.sent[-1][1]
        assert [r["jobId"] for r in e.api.results] == ["replacement-3"]
    else:
        assert len(e.c.sent) == 1 and not e.api.results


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


def wait_phase(e, phase, n=8):
    for _ in range(n):
        if e.g.view().get("phase") == phase:
            return
        e.poll()
    assert e.g.view().get("phase") == phase


def wait_results(e, count=1, n=10):
    for _ in range(n):
        if len(e.api.results) >= count:
            return
        e.poll()
    assert len(e.api.results) >= count


def test_mode_switch_roundtrip(group):
    e = group
    e.bind()
    assert e.g.view()["mode"] == "review" and e.g.view()["roomId"] == "room"
    e.g.command("mode", mode="auto", confirm=True, roomId="room", slot="A")
    assert e.g.view()["switching"] and e.g.view()["busy"] and not e.g.auto
    assert len(e.api.binds) == 1
    e.poll()
    assert e.g.auto and e.g.view()["mode"] == "auto"
    assert not e.g.view()["switching"] and not e.g.view()["busy"]
    assert e.api.binds[-1] == {
        "op": "room_bind",
        "roomId": "room",
        "slot": "A",
        "consent": True,
        "mode": "auto",
    }
    assert e.api.bindings["device"]["mode"] == "auto"
    assert e.api.room["revision"] == 1 and e.api.room["state"] == "active"
    assert not [c for c in e.api.calls if c["op"] == "room_unbind"]
    e.g.command("mode", mode="review", confirm=False, roomId="room", slot="A")
    assert not e.g.auto and e.g.view()["mode"] == "review"
    e.poll()
    assert not e.g.auto and not e.g.view()["switching"]
    assert len(e.api.binds) == 3 and e.api.binds[-1]["mode"] == "review"
    assert e.api.bindings["device"]["mode"] == "review"
    assert not [c for c in e.api.calls if c["op"] == "room_unbind"]


def test_mode_requires_confirmation_room_slot_and_mode(group):
    e = group
    e.bind()
    before = len(e.api.binds)
    with pytest.raises(Problem, match="确认"):
        e.g.command("mode", mode="auto", confirm=False, roomId="room", slot="A")
    with pytest.raises(Problem, match="确认"):
        e.g.command("mode", mode="auto", confirm=None, roomId="room", slot="A")
    with pytest.raises(Problem, match="房间"):
        e.g.command("mode", mode="auto", confirm=True, roomId="other", slot="A")
    with pytest.raises(Problem, match="槽位"):
        e.g.command("mode", mode="auto", confirm=True, roomId="room", slot="B")
    with pytest.raises(Problem, match="模式"):
        e.g.command("mode", mode="always", confirm=True, roomId="room", slot="A")
    assert not e.g.switch and not e.g.pending and not e.g.auto
    e.poll(2)
    assert len(e.api.binds) == before


@pytest.mark.parametrize("phase", ["confirm", "preview"])
def test_switch_auto_keeps_waiting_job_local(group, phase):
    e = group
    e.bind()
    e.poll()
    if phase == "preview":
        e.g.command("accept", jid="question")
        wait_phase(e, "preview")
    assert e.g.view()["phase"] == phase
    sent = len(e.c.sent)
    e.g.command("mode", mode="auto", confirm=True, roomId="room", slot="A")
    e.poll()
    assert e.g.auto and e.g.auto_fence == "question"
    e.poll(4)
    assert e.g.view()["phase"] == phase
    assert len(e.c.sent) == sent and not e.api.results
    if phase == "confirm":
        e.g.command("accept", jid="question")
        wait_phase(e, "preview")
    assert e.g.view()["phase"] == "preview" and len(e.c.sent) == 1
    assert not e.api.results
    e.g.command("accept", jid="question", text="星海")
    wait_results(e, 1)
    e.poll(2)
    assert [(r["jobId"], r["status"], r["text"]) for r in e.api.results] == [
        ("question", "ok", "星海")
    ]
    assert len(e.c.sent) == 1
    e.api.job = {
        "roomId": "room",
        "slot": "A",
        "jobId": "next",
        "revision": 1,
        "events": [{"actor": "A", "seq": 2, "text": "下一个"}],
    }
    wait_results(e, 2)
    e.poll(2)
    assert [(r["jobId"], r["status"]) for r in e.api.results] == [
        ("question", "ok"),
        ("next", "ok"),
    ]
    assert len(e.c.sent) == 2


def test_switch_review_cancels_unsubmitted_auto_send(group):
    e = group
    e.bind(True)
    e.poll(2)
    assert e.g.view()["phase"] == "sending" and not e.api.results
    assert not e.g.binding.get("attempted")
    e.g.command("mode", mode="review", confirm=False, roomId="room", slot="A")
    assert not e.g.auto and e.g.view()["mode"] == "review"
    assert e.g.view()["phase"] == "preview" and e.g.view()["draft"]
    e.poll(4)
    assert e.g.view()["phase"] == "preview" and not e.api.results
    assert e.api.binds[-1]["mode"] == "review"
    e.g.command("accept", jid="question", text="星海")
    wait_results(e, 1)
    e.poll(2)
    assert [(r["jobId"], r["status"], r["text"]) for r in e.api.results] == [
        ("question", "ok", "星海")
    ]
    assert len(e.c.sent) == 1


def test_switch_review_lets_running_turn_finish_to_preview(group):
    e = group
    e.bind(True)
    e.poll()
    assert e.g.view()["phase"] == "running" and len(e.c.sent) == 1
    turn = e.c.data[e.a][0]
    turn["status"] = "inProgress"
    e.poll(2)
    assert e.g.view()["phase"] == "running" and not e.api.results
    e.g.command("mode", mode="review", confirm=False, roomId="room", slot="A")
    assert not e.g.auto and e.g.view()["mode"] == "review"
    e.poll(3)
    assert e.g.view()["phase"] == "running" and not e.api.results
    turn["status"] = "completed"
    wait_phase(e, "preview")
    e.poll(3)
    assert e.g.view()["phase"] == "preview" and not e.api.results and len(e.c.sent) == 1


def test_restart_defaults_to_review(group):
    e = group
    e.bind()
    e.g.command("mode", mode="auto", confirm=True, roomId="room", slot="A")
    e.poll()
    assert e.g.auto and e.g.auto_fence is None
    e.g = e.start()
    assert not e.g.auto
    e.poll(3)
    assert not e.g.auto and e.g.view()["mode"] == "review"
    assert e.g.view()["phase"] == "confirm" and not e.c.sent and not e.api.results
    e.g.command("accept", jid="question")
    wait_phase(e, "preview")
    assert len(e.c.sent) == 1 and not e.api.results


def test_restart_does_not_resend_old_draft(group):
    e = group
    e.bind()
    e.poll()
    e.g.command("accept", jid="question")
    wait_phase(e, "preview")
    assert e.g.view()["draft"]
    e.g.command("mode", mode="auto", confirm=True, roomId="room", slot="A")
    e.poll()
    assert e.g.auto and e.g.auto_fence == "question"
    e.g = e.start()
    e.poll(3)
    assert not e.g.auto and e.g.view()["mode"] == "review"
    assert e.g.view()["phase"] == "preview" and e.g.view()["draft"]
    assert not e.api.results and len(e.c.sent) == 1


def test_unbind_clears_auto_and_rejects_mode(group):
    e = group
    e.bind()
    e.g.command("mode", mode="auto", confirm=True, roomId="room", slot="A")
    e.poll()
    assert e.g.auto and e.api.bindings["device"]["mode"] == "auto"
    e.g.command("unbind")
    assert not e.g.auto and not e.g.switch
    e.poll()
    assert not e.g.binding and not e.g.auto and e.g.view()["mode"] == "review"
    assert e.api.calls[-1]["op"] == "room_unbind"
    assert e.api.bindings == {}
    before = len(e.api.calls)
    with pytest.raises(Problem, match="绑定"):
        e.g.command("mode", mode="auto", confirm=True, roomId="room", slot="A")
    assert len(e.api.calls) == before


def test_expired_room_rejects_switch_and_resets_manual(group):
    e = group
    e.bind()
    e.g.command("mode", mode="auto", confirm=True, roomId="room", slot="A")
    e.poll()
    assert e.g.auto
    binds = len(e.api.binds)
    e.clock.t = 4100000000
    with pytest.raises(Problem, match="到期"):
        e.g.command("mode", mode="review", confirm=False, roomId="room", slot="A")
    assert len(e.api.binds) == binds and not e.g.switch
    e.g.tick()
    assert not e.g.binding and not e.g.auto and e.g.view()["mode"] == "review"
    e.poll(2)
    assert len(e.api.binds) == binds and not e.api.results


@pytest.mark.parametrize("change", ["uid", "device", "disconnect"])
def test_switch_requires_verified_identity_and_device(group, change):
    e = group
    e.bind()
    before = len(e.api.binds)
    if change == "uid":
        e.e.tea.config = dict(e.api.config, uid="other")
    elif change == "device":
        e.e.tea.config = dict(e.api.config, id="other-device")
    else:
        e.e.tea.config = {}
        e.e.tea.connected = False
        e.e.tea.info = None
    with pytest.raises(Problem):
        e.g.command("mode", mode="auto", confirm=True, roomId="room", slot="A")
    assert len(e.api.binds) == before and not e.g.switch
    assert not e.g.binding
    e.g.tick()
    assert len(e.api.binds) == before and not e.g.auto


@pytest.mark.parametrize("failure", ["problem", "not_ok", "offline"])
def test_switch_auto_stays_manual_when_sync_fails(group, failure):
    e = group
    e.bind()
    if failure == "problem":
        e.api.bind_error = Problem("拒绝")
    elif failure == "not_ok":
        e.api.bind_ok = False
    else:
        e.api.error = Offline("down")
    e.g.command("mode", mode="auto", confirm=True, roomId="room", slot="A")
    assert e.g.view()["switching"] and not e.g.auto
    e.poll()
    assert not e.g.auto and e.g.view()["mode"] == "review"
    assert not e.g.switch and not e.g.view()["switching"] and not e.g.view()["busy"]
    assert e.g.binding
    assert "模式" in e.g.message and "逐条确认" in e.g.message
    assert not [c for c in e.api.calls if c["op"] == "room_unbind"]
    e.api.error = None
    e.api.bind_error = None
    e.api.bind_ok = True
    e.g.command("mode", mode="auto", confirm=True, roomId="room", slot="A")
    e.poll()
    assert e.g.auto and e.api.bindings["device"]["mode"] == "auto"
    assert not [c for c in e.api.calls if c["op"] == "room_unbind"]


@pytest.mark.parametrize("failure", ["problem", "not_ok"])
def test_switch_review_local_manual_even_if_sync_fails(group, failure):
    e = group
    e.bind(True)
    assert e.g.auto
    if failure == "problem":
        e.api.bind_error = Problem("拒绝")
    else:
        e.api.bind_ok = False
    e.g.command("mode", mode="review", confirm=False, roomId="room", slot="A")
    assert not e.g.auto and e.g.view()["mode"] == "review"
    e.poll()
    assert not e.g.auto and e.g.view()["mode"] == "review"
    assert e.g.binding and not e.g.switch and not e.g.view()["switching"]
    assert "服务器未接受模式切换" in e.g.message and "逐条确认" in e.g.message
    assert not [c for c in e.api.calls if c["op"] == "room_unbind"]
    e.poll()
    assert "服务器未接受模式切换" in e.g.view()["message"]
    assert "逐条确认" in e.g.view()["message"]


def test_mode_notice_survives_polls_and_clears_on_next_command(group):
    e = group
    e.bind()
    e.api.bind_ok = False
    e.g.command("mode", mode="auto", confirm=True, roomId="room", slot="A")
    e.poll()
    assert not e.g.auto and "服务器未接受模式切换" in e.g.view()["message"]
    e.api.bind_ok = True
    # The next room_poll clears the transient message, not the sticky notice.
    e.poll()
    assert not e.g.message and "服务器未接受模式切换" in e.g.view()["message"]
    assert "逐条确认" in e.g.view()["message"]
    e.poll(2)
    assert "服务器未接受模式切换" in e.g.view()["message"]
    assert not e.g.auto and e.g.binding
    assert not [c for c in e.api.calls if c["op"] == "room_unbind"]
    e.g.command("mode", mode="auto", confirm=True, roomId="room", slot="A")
    e.poll()
    assert e.g.auto and "已切换为自动讨论" in e.g.view()["message"]
    e.poll(3)
    assert e.g.auto and "已切换为自动讨论" in e.g.view()["message"]
    assert not e.c.sent and not e.api.results
    # Any later mode, bind or unbind command clears the sticky notice.
    e.g.command("mode", mode="auto", confirm=True, roomId="room", slot="A")
    assert "当前已是自动讨论" in e.g.view()["message"]
    assert "已切换为自动讨论" not in e.g.view()["message"]
    e.g.command("unbind")
    assert e.g.view()["message"] == "本机已停止，等待通知服务器"
    e.poll()
    assert not e.g.binding and not e.g.notice
    assert e.g.view()["message"] == "已解绑，请刷新房间"


def test_review_switch_notice_survives_poll(group):
    e = group
    e.bind(True)
    e.g.command("mode", mode="review", confirm=False, roomId="room", slot="A")
    assert "已切回逐条确认" in e.g.view()["message"]
    e.poll()
    assert not e.g.auto and e.g.view()["mode"] == "review"
    assert "已切回逐条确认" in e.g.view()["message"]
    e.poll(2)
    assert "已切回逐条确认" in e.g.view()["message"]
    assert not [c for c in e.api.calls if c["op"] == "room_unbind"]


def test_switch_disconnected_resets(group):
    e = group
    e.bind()
    e.api.error = Disconnected()
    e.g.command("mode", mode="auto", confirm=True, roomId="room", slot="A")
    e.poll()
    assert not e.g.binding and not e.g.auto and e.g.message == "设备授权已失效"
    assert not e.g.switch and not e.g.pending


def test_switch_serializes_behind_inflight_poll(group):
    e = group
    queued = []

    def submit(call):
        future = Future()
        queued.append((future, call))
        return future

    def run():
        future, call = queued.pop(0)
        try:
            future.set_result(call())
        except (Problem, OSError) as exc:
            future.set_exception(exc)

    g = e.g = GroupClient(e.e, e.clock, submit)
    g.command("refresh")
    g.tick()
    assert g.pending[0] == "room_list" and len(queued) == 1
    run()
    g.tick()
    assert g.rooms and not g.pending
    g.command("bind", room=e.api.room, tid=e.a, consent=True)
    g.tick()
    assert g.pending[0] == "room_bind" and len(queued) == 1
    run()
    g.tick()
    assert g.binding and not g.pending
    g.tick()
    assert g.pending[0] == "room_poll" and len(queued) == 1
    g.command("mode", mode="auto", confirm=True, roomId="room", slot="A")
    assert g.switch == "auto" and g.view()["switching"] and g.view()["busy"]
    g.tick()
    assert g.pending[0] == "room_poll" and len(queued) == 1
    with pytest.raises(Problem, match="等待"):
        g.command("mode", mode="review", confirm=False, roomId="room", slot="A")
    run()
    g.tick()
    assert not g.pending and g.switch == "auto" and g.view()["busy"]
    assert len(queued) == 0
    g.tick()
    assert g.pending[0] == "room_mode" and len(queued) == 1
    assert g.view()["switching"] and g.view()["busy"]
    run()
    g.tick()
    assert g.auto and g.auto_fence == "question" and not g.switch and not g.pending
    assert not g.view()["switching"] and not g.view()["busy"]
    ops = [c["op"] for c in e.api.calls if c["op"] in ("room_poll", "room_bind")]
    assert ops[-2:] == ["room_poll", "room_bind"]
    assert e.api.binds[-1]["mode"] == "auto"


class House:
    def __init__(self):
        self.room = {
            "roomId": "room",
            "label": "12345678",
            "state": "active",
            "revision": 1,
            "expiresAtMs": 4000000000000,
        }
        self.bindings = {}
        self.jobs = {}
        self.calls = []

    def results(self, device):
        return [c for c in self.calls if c["op"] == "room_result" and c["device"] == device]

    def binds(self, device=None):
        return [
            c
            for c in self.calls
            if c["op"] == "room_bind" and (device is None or c["device"] == device)
        ]


class Front:
    site = "fixture"

    def __init__(self, house, uid, device, slot):
        self.house = house
        self.slot = slot
        self.config = {
            "site": self.site,
            "secret": "s-" + device,
            "uid": uid,
            "id": device,
            "pub": "pub-" + device,
        }

    def post(self, path, secret, body):
        house = self.house
        house.calls.append(dict(body, device=self.config["id"]))
        match body["op"]:
            case "me":
                return {
                    "user": self.config["uid"],
                    "id": self.config["id"],
                    "pub": self.config["pub"],
                    "name": "测试",
                }
            case "inbox":
                return {"invitations": []}
            case "room_list":
                room = dict(house.room, slot=self.slot, boundHere=self.config["id"] in house.bindings)
                return {"rooms": [room]}
            case "room_bind":
                if body["slot"] != self.slot or body["roomId"] != house.room["roomId"]:
                    raise Problem("槽位不符")
                house.bindings[self.config["id"]] = {
                    k: body[k] for k in ("roomId", "slot", "mode")
                }
                return {"ok": True}
            case "room_unbind":
                house.bindings.pop(self.config["id"], None)
                return {"ok": True}
            case "room_poll":
                return {
                    "state": house.room["state"],
                    "revision": house.room["revision"],
                    "job": deepcopy(house.jobs.get(self.config["id"])),
                }
            case "room_result":
                house.jobs[self.config["id"]] = None
                return {"ok": True}
        return {"ok": True}


def test_dual_device_switch_stays_isolated(group):
    e = group
    house = House()
    devices = {}
    for key, uid, device, slot in (("a", "owner", "device-a", "A"), ("b", "peer", "device-b", "B")):
        api = Front(house, uid, device, slot)
        vault = Vault(e.path / ("dual-" + key), e.e.store.codec)
        e.stores.append(vault)
        fake = type(e.c)()
        fake.output = "星海"
        engine = Engine(vault, fake, e.clock)
        tea = engine.tea = Tea(vault, api, e.clock)
        tea.save(api.config)
        tea.sync()
        g = GroupClient(engine, e.clock, immediate)
        g.command("refresh")
        g.tick()
        (room,) = g.rooms
        assert room["slot"] == slot
        g.command("bind", room=room, tid=fake.tids[0], consent=True)
        g.tick()
        assert g.binding and not g.pending
        devices[key] = (g, fake, api)
    a, a_fake, _ = devices["a"]
    b, b_fake, _ = devices["b"]
    house.jobs["device-b"] = {
        "roomId": "room",
        "slot": "B",
        "revision": 1,
        "jobId": "b-question",
        "events": [{"actor": "A", "seq": 1, "text": "B 的问题"}],
    }
    e.clock.add(4)
    b.tick()
    b.tick()
    assert b.view()["phase"] == "confirm" and not b_fake.sent
    b_before = deepcopy(house.bindings["device-b"])
    b_view_before = b.view()
    revision_before = house.room["revision"]
    b_calls_before = len([c for c in house.calls if c["device"] == "device-b"])
    a.command("mode", mode="auto", confirm=True, roomId="room", slot="A")
    a.tick()
    a.tick()
    assert a.auto and a.view()["mode"] == "auto"
    assert house.bindings["device-a"]["mode"] == "auto"
    assert house.bindings["device-b"] == b_before
    assert house.room["revision"] == revision_before and house.room["state"] == "active"
    assert b.view() == b_view_before
    assert len([c for c in house.calls if c["device"] == "device-b"]) == b_calls_before
    assert not [c for c in house.calls if c["op"] == "room_unbind"]
    assert house.binds("device-a")[-1] == {
        "op": "room_bind",
        "roomId": "room",
        "slot": "A",
        "consent": True,
        "mode": "auto",
        "device": "device-a",
    }
    assert len(house.binds("device-b")) == 1
    house.jobs["device-a"] = {
        "roomId": "room",
        "slot": "A",
        "revision": 1,
        "jobId": "a-question",
        "events": [{"actor": "B", "seq": 2, "text": "A 的问题"}],
    }
    for _ in range(6):
        e.clock.add(4)
        a.tick()
        a.tick()
    assert [(c["jobId"], c["status"]) for c in house.results("device-a")] == [("a-question", "ok")]
    assert not house.results("device-b")
    assert len(a_fake.sent) == 1 and not b_fake.sent
    assert house.jobs["device-b"]["jobId"] == "b-question"
    assert b.view()["phase"] == "confirm"
