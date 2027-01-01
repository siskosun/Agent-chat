from concurrent.futures import Future
from copy import deepcopy

import pytest

from xinghuan.common import Offline, Problem
from xinghuan.core import WAIT_LIMIT, Engine
from xinghuan.group_client import GroupClient, reserved
from xinghuan.group_turn import Reason
from xinghuan.service import Service
from xinghuan.tea import Disconnected, Gone, Refused, Tea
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
        or c == {"op": "room_list", "agentsV2": True}  # one-time protocol probe; V1 calls stay V1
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


# ---------------------------------------------------------------------------
# agentsV2 (multi-binding) client tests
# ---------------------------------------------------------------------------

import json
import re
import time
import uuid
from pathlib import Path

from conftest import Fake

V2_ID = "12345678-1234-4123-a123-123456789abc"
V2_FIXTURE = Path(__file__).with_name("fixtures") / "room-agents.json"


class FixtureAPI:
    """Scripted server that accepts only the exact agentsV2 requests from tests/fixtures/room-agents.json."""

    site = "fixture"

    def __init__(self):
        self.pairs = {p["request"]["op"]: p for p in json.loads(V2_FIXTURE.read_text(encoding="utf-8"))}
        self.requests = []
        self.bodies = []
        self.results = 0

    def config(self, secret="test"):
        return {"site": self.site, "secret": secret, "uid": "owner", "id": "device", "pub": "pub"}

    def post(self, path, secret, body):
        self.requests.append(deepcopy(body))
        if body["op"] == "me":
            return {"user": "owner", "id": "device", "pub": "pub", "name": "测试"}
        if body["op"] == "inbox":
            return {"invitations": []}
        pair = self.pairs[body["op"]]
        assert body == pair["request"], body
        self.bodies.append(body)
        response = deepcopy(pair["response"])
        if body["op"] == "room_agent_poll" and self.results:
            response["job"] = None
        if body["op"] == "room_result":
            self.results += 1
        return response


def test_v2_fixture_roundtrip_matches_every_server_pair(env):
    api = env.api = FixtureAPI()
    tea = env.e.tea = Tea(env.e.store, api, env.clock)
    tea.save(api.config())
    tea.sync()
    g = env.g = GroupClient(env.e, env.clock, immediate)
    room = api.pairs["room_list"]["response"]["rooms"][0]
    agent = api.pairs["room_agent_bind"]["response"]["agentId"]
    job = api.pairs["room_agent_poll"]["response"]["job"]
    g.command("refresh")
    for _ in range(6):
        g.tick()
        if g.protocol == "v2" and g.v2.server and not g.v2.queue and not g.v2.pending:
            break
    assert g.protocol == "v2" and g.v2.rooms == [room] and [a["agentId"] for a in g.v2.server[room["roomId"]]] == [agent]
    # Bind: room_list(discover) -> room_agent_bind -> room_agents list is reapplied by refresh.
    g.command("bind", room=room, alias="C", roleText="评审", tid=env.a, consent=True)
    for _ in range(3):
        g.tick()
    assert list(g.v2.bindings) == [f"{room['roomId']}/{agent}"]
    assert not g.v2.busy() and g.view()["alias"] == "C" and g.view()["roleText"] == "评审"
    # Poll claims the fixture job, accept runs the local model, the preview holds the draft.
    for _ in range(4):
        g.tick()
        if g.view().get("phase") == "confirm":
            break
    assert g.view().get("phase") == "confirm" and g.view()["jid"] == job["jobId"]
    assert g.view()["events"] == job["events"]
    g.command("accept", jid=job["jobId"], agentId=agent)
    for _ in range(4):
        g.tick()
        if g.view().get("phase") == "preview":
            break
    assert g.view().get("phase") == "preview" and env.c.sent and env.c.sent[0][0] == env.a
    # Confirm the fixture reply text; the client submits exactly the fixture room_result body.
    g.command("accept", jid=job["jobId"], text="已核对", agentId=agent)
    for _ in range(4):
        g.tick()
        if api.results == 1 and not g.v2.busy():
            break
    assert api.results == 1 and g.v2.bindings[f"{room['roomId']}/{agent}"].get("phase") is None
    assert api.pairs["room_result"]["request"]["text"] == "已核对"
    # Unbind sends exactly the fixture room_agent_unbind body and removes only this binding.
    g.command("unbind", agentId=agent)
    for _ in range(3):
        g.tick()
    assert not g.v2.bindings and api.requests[-1] == api.pairs["room_agent_unbind"]["request"]
    seen = [b["op"] for b in api.bodies]
    for op in ("room_list", "room_agent_bind", "room_agents", "room_agent_poll", "room_result", "room_agent_unbind"):
        assert op in seen, op
    # Every wire body was byte-for-byte one of the six fixture requests: no V1 keys, no extras.
    assert all(b in [p["request"] for p in api.pairs.values()] for b in api.bodies)
    assert all("slot" not in b and "tid" not in b for b in api.bodies)


class AgentsAPI:
    """Strict synthetic agentsV2 server double for one room; follow halo room-rpc.ts."""

    site = "fixture"
    ALLOWED = {
        "me": {"op"},
        "inbox": {"op"},
        "disconnect": {"op"},
        "room_list": {"op", "agentsV2"},
        "room_agents": {"op", "roomId", "agentsV2", "collabV1"},
        "room_agent_bind": {
            "op",
            "roomId",
            "agentsV2",
            "collabV1",
            "alias",
            "roleText",
            "consent",
            "mode",
            "agentId",
            "profileId",
            "topicId",
        },
        "room_agent_poll": {"op", "roomId", "agentsV2", "agentId", "collabV1"},
        "room_agent_unbind": {"op", "roomId", "agentsV2", "agentId"},
        "room_inbox": {"op", "roomId", "agentsV2", "collabV1"},
        "room_decide": {
            "op",
            "roomId",
            "agentsV2",
            "collabV1",
            "inviteId",
            "requestId",
            "expectedRevision",
            "action",
            "text",
            "agentId",
        },
        "room_receipt": {"op", "roomId", "agentsV2", "collabV1", "jobId"},
        "room_result": {
            "op",
            "roomId",
            "agentsV2",
            "agentId",
            "jobId",
            "revision",
            "status",
            "text",
            "collabV1",
        },
        "room_bind": {"op", "roomId", "slot", "consent", "mode"},
        "room_unbind": {"op", "roomId"},
        "room_poll": {"op", "roomId"},
        "room_report_get": {"op", "roomId", "agentsV2", "collabV1", "reportId"},
        "room_report_receipt": {
            "op",
            "roomId",
            "agentsV2",
            "collabV1",
            "reportId",
            "sourceEventId",
        },
        "room_report_submit": {
            "op",
            "roomId",
            "agentsV2",
            "collabV1",
            "reportId",
            "sourceEventId",
            "policyVersion",
            "phase",
            "terminalBasis",
            "artifactVersion",
            "occurredAt",
            "summary",
            "manualApproval",
        },
        "room_report_decide": {
            "op",
            "roomId",
            "agentsV2",
            "collabV1",
            "reportId",
            "requestId",
            "expectedVersion",
            "decision",
            "mode",
            "trigger",
            "audience",
            "expiresAtMs",
            "taskDeadlineAtMs",
            "taskExpiresAtMs",
            "text",
            "maxAudience",
            "planId",
            "consent",
        },
    }

    def __init__(self, v2=True):
        self.v2 = v2
        self.devices = {
            "test": {
                "site": self.site,
                "secret": "test",
                "uid": "owner",
                "id": "device",
                "pub": "pub",
            }
        }
        self.room = {
            "roomId": V2_ID,
            "label": "12345678",
            "state": "active",
            "revision": 1,
            "expiresAtMs": 4000000000000,
        }
        self.agents = {}
        self.extra_rooms = []
        self.jobs = {}
        self.calls = []
        self.error = None
        self.lost = False
        self.lose_bind = False
        self.bind_error = None
        self.bad_rooms = False
        self.bad_agents = False
        self.counter = 0
        # B03 collabV1 is negotiated only when this server switch is on and the request asks.
        self.collab = False
        self.collab_jobs = set()
        self.unavailable_topics = set()
        # B05 private todos: opt-in state machine; None keeps the server double inert.
        self.inbox = None
        self.inbox_enabled = True
        self.todos = {}
        self.decisions = {}
        self.receipts = {}
        self.job_seqs = {}
        self.lose_decide = False
        self.force_code = None
        self.tamper = None
        # C03 progress reports: opt-in state machine; None keeps the server double inert.
        self.reports = None
        self.report_enabled = True
        self.report_rows = {}
        self.authored_reports = []
        self.report_events = {}
        self.report_terminals = {}
        self.report_manual = {}
        self.report_decisions = {}
        self.report_rounds = {}
        self.report_deliver = False
        self.report_lose_submit = False
        self.report_lose_decide = False
        self.report_quarantine = False
        self.report_stale_event = False
        self.report_widen = False
        self.report_error = None
        self.report_decide_error = None
        # Persistent decide refusal, shaped like halo's HTTP error token (forbidden/unavailable).
        self.report_decide_refuse = None
        self.report_decide_reply = None
        self.report_receipt_overrides = {}
        self.report_tamper = None
        self.report_receipt_lost = False
        self.report_clock = None
        # B13 home opt-in: extra rooms with their own collab agents, plus smuggled rows; all
        # empty by default so every existing test keeps the old single-room behaviour.
        self.room_agents_extra = {}
        self.gone_rooms = set()
        self.inbox_gone = set()
        self.leak = []
        self.shared_topic = False  # B13 opt-in: allow two agents on the same topic (choice case)

    def add_room(self, room, collab=True):
        """B13 opt-in: register an extra room (with optional collab negotiation) for home polls."""
        self.extra_rooms.append(dict(room))
        self.room_agents_extra.setdefault(room["roomId"], {"collab": collab, "agents": {}})
        return room

    def add_room_agent(self, room_id, availability="online", alias="A", topic_id=None, uid="owner"):
        """B13 opt-in: one own collab agent row in an extra room, to shape availability."""
        meta = self.room_agents_extra.setdefault(room_id, {"collab": True, "agents": {}})
        agent_id = self.new_id()
        meta["agents"][agent_id] = {
            "agentId": agent_id,
            "alias": alias,
            "uid": uid,
            "device": "device",
            "displayName": "虚构星火",
            "topicId": topic_id,
            "availability": availability,
        }
        return agent_id

    def set_todo(self, todo_id, **changes):
        """B13 opt-in: move a registered todo to another state or expiry."""
        todo = self.todos[todo_id]
        if "state" in changes:
            self._todo_state(todo, changes.pop("state"))
        todo.update(changes)
        return deepcopy(todo)

    def config(self, secret="test"):
        return dict(self.devices[secret])

    def add_device(self, uid, device, secret):
        self.devices[secret] = {
            "site": self.site,
            "secret": secret,
            "uid": uid,
            "id": device,
            "pub": "pub-" + device,
        }

    def new_id(self):
        self.counter += 1
        return "12345678-1234-4123-a123-0000000000%02d" % self.counter

    def pause(self):
        self.room["state"] = "paused"
        self.room["revision"] += 1
        self.jobs.clear()

    def results(self, agent=None):
        return [
            c
            for c in self.calls
            if c["op"] == "room_result" and (agent is None or c["agentId"] == agent)
        ]

    def add_todo(self, topic_id, state="pending", owner="owner", revision=1, expires=None, room=None):
        """Register one PrivateTodo owned by `owner` in the current (or given) room."""
        todo_id = "22345678-1234-4123-a123-%012d" % (len(self.todos) + 1)
        actions = {
            "pending": ["reply", "useAgent", "later", "decline", "withdraw"],
            "later": ["reply", "useAgent", "decline", "withdraw"],
            "accepted": ["reply", "useAgent", "withdraw"],
        }.get(state, [])
        todo = {
            "todoId": todo_id,
            "roomId": room or self.room["roomId"],
            "topicId": topic_id,
            "requestId": "r" + "0" * 31,
            "ownerUid": owner,
            "state": state,
            "revision": revision,
            "expiresAtMs": 4000000000000 if expires is None else expires,
            "actions": list(actions),
        }
        self.todos[todo_id] = todo
        return todo

    @staticmethod
    def _todo_state(todo, state):
        todo["state"] = state
        todo["revision"] += 1
        todo["actions"] = list(
            {
                "pending": ["reply", "useAgent", "later", "decline", "withdraw"],
                "later": ["reply", "useAgent", "decline", "withdraw"],
                "accepted": ["reply", "useAgent", "withdraw"],
            }.get(state, [])
        )

    def _inbox_call(self, op, me, body):
        retry = {
            "ok": "none",
            "replayed": "none",
            "denied": "none",
            "closed": "none",
            "expired": "none",
            "invalid": "none",
            "conflict": "new_request_after_change",
            "stale_revision": "new_request_after_change",
            "uncertain": "reconcile_receipt",
        }
        if not self.inbox_enabled or self.room["state"] == "ended":
            raise Gone("未找到当前邀请，可能已到期")
        if op == "room_inbox":
            if body["roomId"] in self.inbox_gone or body["roomId"] in self.gone_rooms:
                raise Gone("未找到当前邀请，可能已到期")
            rows = [
                deepcopy(t)
                for t in self.todos.values()
                if t["ownerUid"] == me["uid"]
                and t["roomId"] == body["roomId"]
                and t["state"] != "done"
            ]
            # B13 opt-in: smuggle rows the server should never have sent (other owners).
            rows += [deepcopy(t) for t in self.leak if t.get("roomId") == body["roomId"]]
            return {"invitations": rows, "waiting": None}
        if op == "room_receipt":
            job_id = body["jobId"]
            state = self.receipts.get(job_id, "delivered")
            out = {"jobId": job_id, "state": state}
            if state == "delivered":
                out["seq"] = self.job_seqs.setdefault(job_id, len(self.job_seqs) + 1)
            return out
        todo = self.todos.get(body["inviteId"])
        if todo is None or todo["ownerUid"] != me["uid"] or todo["roomId"] != body["roomId"]:
            raise Gone("未找到当前邀请，可能已到期")
        digest = str(
            (
                body.get("inviteId"),
                body.get("requestId"),
                body.get("expectedRevision"),
                body.get("action"),
                body.get("text"),
                body.get("agentId"),
            )
        )

        def result(code, seq=None):
            out = {
                "requestId": body["requestId"],
                "roomId": todo["roomId"],
                "topicId": todo["topicId"],
                "code": code,
                "revision": todo["revision"],
                "retry": retry[code],
            }
            if seq is not None:
                out["seq"] = seq
            return out

        def answer(out):
            payload = {"result": out, "invitation": deepcopy(todo)}
            if self.tamper is not None:
                payload = self.tamper(payload)
            return payload

        key = (me["uid"], body["requestId"])
        if key in self.decisions:
            first, first_result = self.decisions[key]
            if first == digest:
                replay = dict(first_result, code="replayed", retry="none")
                return answer(replay)
            return answer(result("conflict"))
        if self.force_code is not None:
            # One-shot scripted answer without executing or recording the decision.
            code, self.force_code = self.force_code, None
            return answer(result(code))
        if body["expectedRevision"] != todo["revision"]:
            return answer(result("stale_revision"))
        if body["action"] not in todo["actions"]:
            return answer(result("denied"))
        if self.room["state"] != "active":
            return answer(result("closed"))
        action = body["action"]
        seq = None
        if action == "reply":
            if not isinstance(body.get("text"), str) or not body["text"].strip():
                raise Problem("茶室请求被拒绝")
            if "agentId" in body:
                raise Problem("茶室请求被拒绝")
            self.job_seqs.setdefault("reply-" + body["requestId"], len(self.job_seqs) + 1)
            seq = self.job_seqs["reply-" + body["requestId"]]
            self._todo_state(todo, "done")
            todo["publicSeq"] = seq
        elif action == "useAgent":
            if "text" in body:
                raise Problem("茶室请求被拒绝")
            self._todo_state(todo, "accepted")
        elif action == "later":
            if "text" in body or "agentId" in body:
                raise Problem("茶室请求被拒绝")
            self._todo_state(todo, "later")
        elif action == "decline":
            self._todo_state(todo, "declined")
        elif action == "withdraw":
            self._todo_state(todo, "withdrawn")
        out = result("ok", seq)
        self.decisions[key] = (digest, out)
        if self.lose_decide:
            self.lose_decide = False
            raise Offline("response lost after commit")
        return answer(out)

    def add_report(
        self,
        topic_id,
        agent_id=None,
        mode="review",
        trigger="on_result",
        audience="group",
        expires=None,
        policy_version=1,
        state="active",
        outbound=None,
        owner="owner",
        label=None,
    ):
        """Register one owner ReportOwnerView (C01) for the current room."""
        n = len(self.report_rows) + 1
        report_id = f"37345678-1234-4123-a123-{n:012d}"
        until = 4000000000000 if expires is None else expires
        if outbound is None:
            outbound = "review" if mode == "review" else "allowed"
        row = {
            "reportId": report_id,
            "topicId": topic_id,
            "audience": audience,
            "mode": mode,
            "trigger": trigger,
            "expiresAtMs": until,
            "effectiveExpiresAtMs": until,
            "policyVersion": policy_version,
            "state": state,
            "consent": True,
            "createdAtMs": 1900000000000,
            "updatedAtMs": 1900000000000,
            "publication": {"effectiveAudience": audience, "outbound": outbound},
            "authors": [
                {
                    "uid": owner,
                    "maxAudience": audience,
                    "state": "active",
                    "consent": True,
                    "self": True,
                }
            ],
            "_owner": owner,
        }
        if outbound in ("stopped", "frozen", "expired"):
            row["effectiveExpiresAtMs"] = until
        if agent_id is not None:
            row["agentId"] = agent_id
        del label
        self.report_rows[report_id] = row
        return report_id

    def report_view(self, report_id):
        row = deepcopy(self.report_rows[report_id])
        row.pop("_owner", None)
        row.pop("_phase", None)
        return row

    def report_calls(self):
        return [c for c in self.calls if c["op"].startswith("room_report_")]

    def _report_now_ms(self):
        return int(self.report_clock()) * 1000 if self.report_clock else 1900000000000

    @staticmethod
    def _report_id_ok(value):
        try:
            return type(value) is str and str(uuid.UUID(value)) == value
        except ValueError:
            return False

    @staticmethod
    def _report_summary_ok(summary):
        if not isinstance(summary, dict) or not ({"heading"} <= set(summary) <= {"heading", "bullets"}):
            return False
        heading = summary["heading"]
        if type(heading) is not str or not heading.strip() or len(heading) > 120:
            return False
        bullets = summary.get("bullets", [])
        if type(bullets) is not list or len(bullets) > 6:
            return False
        return all(type(b) is str and 1 <= len(b) <= 280 and b.strip() for b in bullets)

    def _report_selected(self, row, phase):
        """C02 trigger x mode selection for a submission without manualApproval."""
        mode, trigger = row["mode"], row["trigger"]
        if mode in ("review", "off"):
            return False
        terminal = phase == "terminal"
        changed = row.get("_phase") != phase
        if trigger == "manual":
            return False
        if trigger == "on_result":
            selected = terminal
        elif trigger == "on_milestone":
            selected = terminal or changed
        elif trigger == "on_progress":
            selected = True
        else:
            return False
        if selected and mode == "final" and not terminal:
            selected = False
        if selected and mode == "milestone" and not terminal and not changed:
            selected = False
        return selected

    def _report_submit(self, me, body):
        if any(v is None for v in body.values()):
            raise Problem("茶室请求被拒绝")
        keys = {
            "op",
            "roomId",
            "agentsV2",
            "collabV1",
            "reportId",
            "sourceEventId",
            "policyVersion",
            "phase",
            "artifactVersion",
            "occurredAt",
            "summary",
        }
        if not (keys <= set(body) <= keys | {"terminalBasis", "manualApproval"}):
            raise Problem("茶室请求被拒绝")
        rid = body["reportId"]
        row = self.report_rows.get(rid)
        if row is None or row["_owner"] != me["uid"]:
            raise Gone("未找到当前邀请，可能已到期")
        if self.report_error is not None:
            error, self.report_error = self.report_error, None
            raise error
        sid = body["sourceEventId"]
        if type(sid) is not str or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", sid):
            raise Refused("提交编号无效", "invalid")
        phase = body["phase"]
        basis = body.get("terminalBasis")
        if phase not in ("started", "progress", "blocked", "terminal"):
            raise Refused("阶段无效", "invalid")
        if (phase == "terminal") != (basis in ("result", "not_reproduced", "failed")):
            raise Refused("终态依据不匹配", "invalid")
        if not self._report_summary_ok(body["summary"]):
            raise Refused("摘要格式错误", "invalid")
        if type(body["artifactVersion"]) is not int or body["artifactVersion"] < 1:
            raise Refused("工作版本无效", "invalid")
        occurred = body["occurredAt"]
        if type(occurred) is not int or occurred <= 0 or occurred > self._report_now_ms() + 300000:
            raise Refused("更新时间无效", "invalid")
        if body["policyVersion"] != row["policyVersion"]:
            raise Refused("汇报策略已变化", "stale_policy")
        if self.report_stale_event:
            raise Refused("事件已过期", "stale_event")
        outbound = row["publication"]["outbound"]
        if outbound in ("stopped", "frozen", "expired"):
            raise Refused("约定不可发送", outbound)
        if self.report_quarantine:
            raise Refused("存在待核对的发送", "uncertain")
        manual = body.get("manualApproval")
        if manual is not None and manual != {
            "artifactVersion": body["artifactVersion"],
            "consent": True,
        }:
            raise Refused("手动批准无效", "invalid")
        if outbound == "allowed" and manual is not None:
            raise Refused("当前约定不接受手动批准", "invalid")
        if manual is None:
            if outbound == "review":
                return self._report_answer({"code": "review", "outcome": "review", "receipt": None})
            if not self._report_selected(row, phase):
                return self._report_answer({"code": "ok", "outcome": "not_selected", "receipt": None})
        digest = json.dumps(body, sort_keys=True, ensure_ascii=False)
        prior = self.report_events.get((rid, sid))
        if prior is not None:
            if prior["digest"] != digest:
                raise Refused("同一编号携带了不同内容", "conflict")
            return self._report_answer(
                {"code": "replayed", "outcome": "replayed", "receipt": deepcopy(prior["receipt"])}
            )
        audience = row["publication"]["effectiveAudience"]
        av = body["artifactVersion"]
        if manual is not None and (rid, av) in self.report_manual:
            first = self.report_manual[(rid, av)]
            if (rid, first) not in self.report_events:
                self.report_manual.pop((rid, av), None)
        if manual is not None and (rid, av) in self.report_manual:
            first = self.report_manual[(rid, av)]
            return self._report_answer(
                {
                    "code": "replayed",
                    "outcome": "replayed",
                    "receipt": deepcopy(self.report_events[(rid, first)]["receipt"]),
                }
            )
        if phase == "terminal" and (rid, audience) in self.report_terminals:
            first = self.report_terminals[(rid, audience)]
            if (rid, first) not in self.report_events:
                self.report_terminals.pop((rid, audience), None)
        if phase == "terminal" and (rid, audience) in self.report_terminals:
            first = self.report_terminals[(rid, audience)]
            return self._report_answer(
                {
                    "code": "replayed",
                    "outcome": "terminal_exists",
                    "receipt": deepcopy(self.report_events[(rid, first)]["receipt"]),
                }
            )
        receipt = {
            "reportId": rid,
            "sourceEventId": sid,
            "audience": audience,
            "kind": "terminal" if phase == "terminal" else "progress",
            "state": "pending",
            "phase": phase,
            "artifactVersion": av,
            "policyVersion": row["policyVersion"],
            "attempts": 1,
            "remoteId": None,
            "needsCheck": False,
            "uuid": str(uuid.uuid4()),
        }
        if phase == "terminal":
            receipt["terminalBasis"] = basis
        if self.report_deliver:
            round_no = self.report_rounds.get((rid, audience), 0) + 1
            self.report_rounds[(rid, audience)] = round_no
            receipt["state"] = "delivered"
            receipt["remoteId"] = "om_fixture_" + str(round_no)
            snapshot = {
                "audience": audience,
                "phase": phase,
                "round": round_no,
                "occurredAtMs": occurred,
                "artifactVersion": av,
                "policyVersion": row["policyVersion"],
            }
            if phase == "terminal":
                snapshot["terminalBasis"] = basis
            receipt["snapshot"] = snapshot
            row["_phase"] = phase
        self.report_events[(rid, sid)] = {"digest": digest, "receipt": receipt}
        if phase == "terminal":
            self.report_terminals[(rid, audience)] = sid
        if manual is not None:
            self.report_manual[(rid, av)] = sid
        out = {
            "code": "ok",
            "outcome": "delivered" if receipt["state"] == "delivered" else "accepted",
            "receipt": deepcopy(receipt),
        }
        out = self._report_answer(out)
        if self.report_lose_submit:
            self.report_lose_submit = False
            raise Offline("response lost after commit")
        return out

    def _report_answer(self, out):
        return self.report_tamper(out) if self.report_tamper is not None else out

    def _report_receipt(self, me, body):
        if set(body) != {"op", "roomId", "agentsV2", "collabV1", "reportId", "sourceEventId"}:
            raise Problem("茶室请求被拒绝")
        rid, sid = body["reportId"], body["sourceEventId"]
        row = self.report_rows.get(rid)
        if row is None or row["_owner"] != me["uid"]:
            raise Gone("未找到当前邀请，可能已到期")
        if self.report_error is not None:
            error, self.report_error = self.report_error, None
            raise error
        if self.report_receipt_lost:
            self.report_receipt_lost = False
            raise Offline("receipt unavailable")
        event = self.report_events.get((rid, sid))
        if event is None:
            return {"roomId": self.room["roomId"], "reportId": rid, "sourceEventId": sid, "state": "none"}
        receipt = deepcopy(event["receipt"])
        receipt.update(self.report_receipt_overrides.pop((rid, sid), {}))
        return {"roomId": self.room["roomId"], **receipt}

    def _report_publication(self, row):
        return deepcopy(row["publication"])

    def _report_decide(self, me, body):
        if any(v is None for v in body.values()):
            raise Problem("茶室请求被拒绝")
        required = {"op", "roomId", "agentsV2", "collabV1", "reportId", "requestId", "decision"}
        optional = {
            "expectedVersion",
            "mode",
            "trigger",
            "audience",
            "expiresAtMs",
            "taskDeadlineAtMs",
            "taskExpiresAtMs",
            "text",
            "maxAudience",
            "planId",
            "consent",
        }
        if not (required <= set(body) <= required | optional):
            raise Problem("茶室请求被拒绝")
        request_id = body["requestId"]
        if type(request_id) is not str or not re.fullmatch(r"[A-Za-z0-9_-]{8,128}", request_id):
            raise Problem("茶室请求被拒绝")
        decision = body["decision"]
        if decision not in (
            "stop",
            "update",
            "confirm",
            "withdraw",
            "instruction",
            "author_consent",
            "author_revoke",
        ):
            raise Problem("茶室请求被拒绝")
        if self.report_decide_error is not None:
            error, self.report_decide_error = self.report_decide_error, None
            raise error
        if self.report_decide_refuse:
            # halo need(false, message, status): http.ts copies the default token into `error`.
            raise Refused("茶室拒绝了本次操作，请核对人员及设备权限", self.report_decide_refuse)
        rid = body["reportId"]
        row = self.report_rows.get(rid)
        if row is None or row["_owner"] != me["uid"]:
            raise Gone("未找到当前邀请，可能已到期")
        digest = json.dumps(body, sort_keys=True, ensure_ascii=False)
        key = (me["uid"], request_id)
        prior = self.report_decisions.get(key)
        if prior is not None:
            if prior[0] != digest:
                raise Refused("同一请求编号携带了不同内容", "conflict")
            return deepcopy(prior[1])
        if self.report_decide_reply is not None:
            forced, self.report_decide_reply = self.report_decide_reply, None
            return deepcopy(forced)
        out = self._report_decide_apply(row, body, decision)
        if out["code"] not in ("ok", "stopped", "confirmed", "withdrawn"):
            return out
        self.report_decisions[key] = (digest, deepcopy(out))
        if self.report_lose_decide:
            self.report_lose_decide = False
            raise Offline("response lost after commit")
        return out

    def _report_decide_apply(self, row, body, decision):
        rid = row["reportId"]
        version = row["policyVersion"]

        def reply(code, pending=None):
            out = {
                "reportId": rid,
                "code": code,
                "policyVersion": row["policyVersion"],
                "publication": self._report_publication(row),
            }
            if pending is not None:
                out["pending"] = deepcopy(pending)
            return out

        if body.get("expectedVersion") != version:
            return reply("stale_revision")
        if decision == "update":
            mode = body.get("mode", row["mode"])
            trigger = body.get("trigger", row["trigger"])
            if mode not in ("review", "final", "milestone", "live", "off"):
                return reply("invalid")
            if trigger not in ("manual", "on_result", "on_milestone", "on_progress"):
                return reply("invalid")
            if (mode == "final" and trigger != "on_result") or (
                mode == "milestone" and trigger != "on_milestone"
            ):
                return reply("invalid")
            if self.report_widen and mode in ("final", "milestone", "live"):
                self.report_widen = False
                pending = {
                    "planId": str(uuid.uuid4()),
                    "kind": "widen_auto",
                    "expiresAtMs": self._report_now_ms() + 600000,
                    "plan": {
                        "target": {
                            "mode": mode,
                            "audience": row["audience"],
                            "trigger": trigger,
                            "expiresAtMs": row["expiresAtMs"],
                            "taskDeadlineAtMs": None,
                        },
                        "author": None,
                        "checklist": {
                            "task": True,
                            "group": True,
                            "trigger": True,
                            "expiry": True,
                            "authors": True,
                            "policy": True,
                        },
                    },
                }
                row["pending"] = pending
                return reply("confirm_required", pending)
            row["mode"], row["trigger"] = mode, trigger
            row["policyVersion"] = version + 1
            row["publication"]["outbound"] = "review" if mode == "review" else "allowed"
            row.pop("pending", None)
            return reply("ok")
        if decision == "stop":
            row["mode"] = "off"
            row["policyVersion"] = version + 1
            row["publication"]["outbound"] = "stopped"
            row.pop("pending", None)
            return reply("stopped")
        if decision == "withdraw":
            pending = row.get("pending")
            if pending is None or body.get("planId") != pending["planId"]:
                return reply("no_pending")
            row.pop("pending", None)
            return reply("withdrawn")
        if decision == "confirm":
            pending = row.get("pending")
            if pending is None:
                return reply("no_pending")
            if body.get("planId") != pending["planId"] or body.get("consent") is not True:
                return reply("stale_revision")
            if self._report_now_ms() >= pending["expiresAtMs"]:
                return reply("expired")
            target = pending["plan"]["target"]
            row["mode"], row["trigger"] = target["mode"], target["trigger"]
            row["policyVersion"] = version + 1
            row["publication"]["outbound"] = "review" if target["mode"] == "review" else "allowed"
            row.pop("pending", None)
            return reply("confirmed")
        return reply("invalid")

    def ops(self, op):
        return [c for c in self.calls if c["op"] == op]

    def post(self, path, secret, body):
        self.calls.append(body)
        me = self.devices[secret]
        op = body["op"]
        allowed = self.ALLOWED.get(op)
        if self.error:
            raise self.error
        if allowed is not None and not set(body) <= allowed:
            raise Problem("茶室请求被拒绝")
        if op in (
            "room_agents",
            "room_agent_bind",
            "room_agent_poll",
            "room_agent_unbind",
            "room_result",
            "room_inbox",
            "room_decide",
            "room_receipt",
            "room_report_get",
            "room_report_submit",
            "room_report_receipt",
            "room_report_decide",
        ) and body.get("agentsV2") is not True:
            raise Problem("茶室请求被拒绝")
        if op == "me":
            return {"user": me["uid"], "id": me["id"], "pub": me["pub"], "name": "测试"}
        if op == "inbox":
            return {"invitations": []}
        if op == "disconnect":
            return {"ok": True}
        if op == "room_list":
            if body.get("agentsV2") is True and self.v2:
                room = dict(self.room)
                if self.bad_rooms:
                    room["slot"] = "A"
                return {"agentsV2": True, "rooms": [room] + [dict(r) for r in self.extra_rooms]}
            return {
                "rooms": [
                    dict(
                        self.room,
                        slot="A",
                        boundHere=any(a["device"] == me["id"] for a in self.agents.values()),
                    )
                ]
            }
        if op == "room_agents":
            if any(body["roomId"] == r["roomId"] for r in self.extra_rooms):
                rid = body["roomId"]
                if rid in self.gone_rooms:
                    raise Gone("未找到当前邀请，可能已到期")
                meta = self.room_agents_extra.get(rid)
                if meta is None:
                    return {"agentsV2": True, "agents": []}
                collab = meta["collab"] and body.get("collabV1") is True
                rows = []
                for a in meta["agents"].values():
                    if a["uid"] != me["uid"]:
                        continue
                    row = {
                        "agentId": a["agentId"],
                        "alias": a["alias"],
                        "roleText": "评审",
                        "state": "active",
                        "position": ord(a["alias"]) - 64,
                        "boundHere": a["device"] == me["id"],
                        "legacy": False,
                    }
                    if collab:
                        row.update(
                            displayName=a["displayName"],
                            topicId=a.get("topicId"),
                            availability=a["availability"],
                            lastSeenAt=1900000000000,
                        )
                    rows.append(row)
                out = {"agentsV2": True, "agents": rows}
                if collab:
                    out["collabV1"] = True
                return out
            if body["roomId"] != self.room["roomId"]:
                raise Problem("未找到当前邀请，可能已到期")
            collab = self.collab and body.get("collabV1") is True
            mine = sorted(
                (a for a in self.agents.values() if a["uid"] == me["uid"]),
                key=lambda a: (a["position"], a["alias"]),
            )
            rows = []
            for a in mine:
                row = {
                    "agentId": a["agentId"],
                    "alias": a["alias"],
                    "roleText": a["roleText"],
                    "state": a["state"],
                    "position": a["position"],
                    "boundHere": a["device"] == me["id"] and not a["legacy"],
                    "legacy": a["legacy"],
                    **({"extra": True} if self.bad_agents else {}),
                }
                if collab:
                    for topic in a.get("topics") or [None]:
                        rows.append(
                            {
                                **row,
                                "displayName": a.get("displayName", "我的 Codex"),
                                "topicId": topic,
                                "availability": a.get("availability", "online"),
                                "lastSeenAt": 1900000000000,
                                **(
                                    {"profileId": a["profileId"]}
                                    if a.get("profileId")
                                    else {}
                                ),
                            }
                        )
                else:
                    rows.append(row)
            out = {"agentsV2": True, "agents": rows}
            if collab:
                out["collabV1"] = True
            return out
        if op == "room_agent_bind":
            if self.bind_error:
                raise self.bind_error
            room_id, alias, mode = body["roomId"], body["alias"], body["mode"]
            role = body.get("roleText", "")
            collab = self.collab and body.get("collabV1") is True
            wants = any(k in body for k in ("collabV1", "topicId", "profileId"))
            if wants and not collab:
                raise Problem("协议不匹配")
            if body.get("profileId") is not None:
                raise Problem("协议不匹配")
            topic = body.get("topicId")
            if "topicId" in body and topic is not None and (
                type(topic) is not str or len(topic) < 8 or "\x00" in topic
            ):
                raise Problem("茶室请求被拒绝")
            if (
                room_id != self.room["roomId"]
                or body.get("consent") is not True
                or mode not in ("review", "auto")
                or alias not in "ABCDEF"
                or type(role) is not str
                or len(role.strip()) > 240
                or "\x00" in role
            ):
                raise Problem("茶室请求被拒绝")
            existing = next((a for a in self.agents.values() if a["alias"] == alias), None)
            agent_id = body.get("agentId")
            if existing is not None and existing["uid"] != me["uid"]:
                raise Problem("茶室拒绝了本次操作，请核对人员及设备权限")
            if agent_id and (existing is None or existing["agentId"] != agent_id):
                raise Problem("邀请已处理或状态有变化，请刷新")
            if (
                existing is not None
                and existing["device"]
                and not (
                    not existing["legacy"]
                    and existing["device"] == me["id"]
                    and agent_id == existing["agentId"]
                )
            ):
                raise Problem("邀请已处理或状态有变化，请刷新")
            mine = [a for a in self.agents.values() if a["uid"] == me["uid"]]
            if existing is None and (len(mine) >= 2 or len(self.agents) >= 6):
                raise Problem("邀请已处理或状态有变化，请刷新")
            if existing is not None and existing["device"] and existing["mode"] != mode:
                self.pause()
            if existing is None and self.room.get("remaining"):
                raise Problem("邀请已处理或状态有变化，请刷新")
            if collab and topic is not None:
                if topic in self.unavailable_topics:
                    raise Problem("话题不可用")
                if not self.shared_topic and any(
                    other is not existing and topic in (other.get("topics") or [])
                    for other in self.agents.values()
                ):
                    raise Problem("话题已绑定其他 Agent")
            if existing is None:
                new_id = self.new_id()
                self.agents[new_id] = {
                    "agentId": new_id,
                    "alias": alias,
                    "uid": me["uid"],
                    "device": me["id"],
                    "mode": mode,
                    "roleText": role.strip(),
                    "position": ord(alias) - 64,
                    "consent": True,
                    "state": "active",
                    "legacy": False,
                    "topics": [topic] if topic is not None else [],
                    "displayName": "虚构星火",
                    "availability": "online",
                }
            else:
                new_id = existing["agentId"]
                existing.update(
                    device=me["id"], mode=mode, roleText=role.strip(), consent=True, legacy=False
                )
                if collab and topic is not None:
                    existing["topics"] = sorted(set(existing.get("topics") or []) | {topic})
            if self.lose_bind:
                self.lose_bind = False
                raise Offline("response lost after commit")
            if collab:
                a = self.agents[new_id]
                return {
                    "ok": True,
                    "agentId": new_id,
                    "agentsV2": True,
                    "collabV1": True,
                    "displayName": a.get("displayName", "我的 Codex"),
                    "topicId": topic if topic is not None else None,
                    "boundHere": True,
                    "availability": a.get("availability", "online"),
                    "lastSeenAt": 1900000000000,
                }
            return {"ok": True, "agentId": new_id, "agentsV2": True}
        if op == "room_agent_poll":
            a = self.agents.get(body["agentId"])
            if a is None or a["device"] != me["id"] or a["state"] != "active":
                raise Problem("茶室拒绝了本次操作，请核对人员及设备权限")
            negotiated = self.collab and body.get("collabV1") is True
            job = deepcopy(self.jobs.get(a["agentId"]))
            if job is not None:
                # Negotiated polls only receive collab jobs (request non-null); legacy polls
                # never see them. Everything else keeps the old job shape without topicId.
                if (job["jobId"] in self.collab_jobs) != negotiated:
                    job = None
            out = {
                "state": self.room["state"],
                "revision": self.room["revision"],
                "job": job,
            }
            if negotiated:
                out["collabV1"] = True
            return out
        if op == "room_result":
            a = self.agents.get(body["agentId"])
            if a is None or a["device"] != me["id"]:
                raise Problem("茶室拒绝了本次操作，请核对人员及设备权限")
            job = self.jobs.pop(a["agentId"], None)
            if job is None or job["jobId"] != body["jobId"]:
                raise Problem("邀请已处理或状态有变化，请刷新")
            if body["status"] == "ok":
                if type(body.get("text")) is not str or not body["text"].strip():
                    raise Problem("茶室请求被拒绝")
            elif "text" in body:
                raise Problem("茶室请求被拒绝")
            if body["revision"] != self.room["revision"]:
                raise Problem("邀请已处理或状态有变化，请刷新")
            if self.lost:
                self.lost = False
                raise Offline("lost")
            # A submitted answer settles the agent's accepted todo on that topic (halo B06).
            for t in self.todos.values():
                if (
                    t["ownerUid"] == me["uid"]
                    and t["state"] == "accepted"
                    and t["topicId"] in (a.get("topics") or [])
                ):
                    self._todo_state(t, "done")
            return {"ok": True}
        if op in ("room_inbox", "room_decide", "room_receipt"):
            if self.inbox is None:
                raise Problem("茶室请求被拒绝")
            if body.get("agentsV2") is not True or body.get("collabV1") is not True:
                raise Problem("茶室请求被拒绝")
            return self._inbox_call(op, me, body)
        if op.startswith("room_report_"):
            if self.reports is None:
                raise Problem("茶室请求被拒绝")
            if not self.report_enabled or self.room["state"] == "ended":
                raise Gone("未找到当前邀请，可能已到期")
            if body.get("collabV1") is not True:
                raise Problem("茶室请求被拒绝")
            if body.get("roomId") != self.room["roomId"]:
                raise Gone("未找到当前邀请，可能已到期")
            if op == "room_report_get":
                if not ({"op", "roomId", "agentsV2", "collabV1"} <= set(body)):
                    raise Problem("茶室请求被拒绝")
                rid = body.get("reportId")
                if rid is not None and not self._report_id_ok(rid):
                    raise Problem("茶室请求被拒绝")
                mine = [
                    self.report_view(r["reportId"])
                    for r in self.report_rows.values()
                    if r["_owner"] == me["uid"] and (rid is None or r["reportId"] == rid)
                ]
                authored = [
                    deepcopy(a)
                    for a in self.authored_reports
                    if rid is None or a["reportId"] == rid
                ]
                out = {"reports": mine, "authored": authored}
                return self.report_tamper(out) if self.report_tamper is not None else out
            if op == "room_report_submit":
                return self._report_submit(me, body)
            if op == "room_report_receipt":
                return self._report_receipt(me, body)
            return self._report_decide(me, body)
        if op == "room_agent_unbind":
            a = self.agents.get(body["agentId"])
            if a is None:
                raise Problem("未找到当前邀请，可能已到期")
            if a["device"] != me["id"]:
                raise Problem("茶室拒绝了本次操作，请核对人员及设备权限")
            del self.agents[a["agentId"]]
            self.jobs.pop(a["agentId"], None)
            self.pause()
            return {"ok": True}
        return {"ok": True}


def make_job(api, agent, text="检查方案", actor="A", revision=None, collab=False, **extra):
    a = api.agents[agent]
    rev = api.room["revision"] if revision is None else revision
    job = {
        "roomId": api.room["roomId"],
        "jobId": str(uuid.uuid4()),
        "revision": rev,
        "slot": a["alias"],
        "events": [{"seq": 1, "actor": actor, "text": text}],
        "agentId": agent,
        "roleText": a["roleText"],
    }
    job.update(extra)
    api.jobs[agent] = job
    if collab:
        api.collab_jobs.add(job["jobId"])
    return job


@pytest.fixture
def v2(env):
    api = AgentsAPI()
    env.api = api
    tea = env.e.tea = Tea(env.e.store, api, env.clock)
    tea.save(api.config("test"))
    tea.sync()
    env.g = GroupClient(env.e, env.clock, immediate)
    env.room = api.room["roomId"]
    base = env.c

    def threads(search="", cursor=None):
        rows = [{"id": t, "title": "专用会话 " + t[-6:], "updated": int(time.time())} for t in base.tids]
        return {"rows": [r for r in rows if search in r["title"] or search == r["id"]], "cursor": None}

    base.threads = threads

    def thread(fake=None):
        fake = fake or base
        tid = str(uuid.uuid4())
        fake.tids.append(tid)
        fake.data[tid] = [{"id": str(uuid.uuid4()), "status": "completed", "items": []}]
        return tid

    def refresh(g=None):
        g = g or env.g
        g.command("refresh")
        for _ in range(10):
            g.tick()
            v = g.v2
            if g.protocol == "v2" and v and v.rooms and v.server and not v.queue and not v.pending:
                break
        assert g.protocol == "v2" and g.v2.rooms and g.v2.server
        return g

    def bind(g, tid, alias, role="评审", auto=False):
        g.command("bind", room=api.room, alias=alias, roleText=role, tid=tid, consent=True, auto=auto)
        for _ in range(10):
            g.tick()
            if not g.v2.busy() and not g.v2.pending:
                break
        b = next((b for b in g.v2.bindings.values() if b["tid"] == tid), None)
        assert b and b.get("agentId"), g.view()["message"]
        return b

    def step(g):
        due = min((b.get("due", 0) for b in g.v2.bindings.values()), default=0)
        env.clock.t = max(env.clock.t + 0.1, due)
        g.tick()
        g.tick()

    def poll(g=None, n=1):
        g = g or env.g
        for _ in range(n):
            step(g)

    def wait_phase(g, phase, n=16):
        for _ in range(n):
            if g.view().get("phase") == phase:
                return
            step(g)
        assert g.view().get("phase") == phase, g.view().get("message")

    env.thread, env.refresh, env.bind, env.poll, env.step, env.wait_phase = (
        thread,
        refresh,
        bind,
        poll,
        step,
        wait_phase,
    )
    return env


def test_v2_probe_and_refresh(v2):
    e = v2
    g = e.g
    g.command("refresh")
    assert g.pending[0] == "room_list" and e.api.calls[-1] == {"op": "room_list", "agentsV2": True}
    g.tick()
    assert g.protocol == "v2" and g.v2.rooms == [e.api.room] and g.v2.queue == [
        {"kind": "agents", "roomId": e.room}
    ]
    assert g.rooms == []
    g.tick()
    assert e.api.calls[-1] == {"op": "room_agents", "roomId": e.room, "agentsV2": True}
    assert "slot" not in e.api.calls[-1] and "consent" not in e.api.calls[-1]
    g.tick()
    view = g.view()
    assert view["protocol"] == "v2" and view["agents"] == [] and view["rooms"][0]["label"] == "12345678"
    assert view["rooms"][0].keys() == {"roomId", "label", "state", "revision", "expiresAtMs"}
    assert not view["label"] and not view["busy"]
    assert view["message"] == "请选择已加入的房间"
    # V2 requests never carry V1-only keys.
    assert all(
        "slot" not in c and "consent" not in c
        for c in e.api.calls
        if c["op"] in ("room_list", "room_agents", "room_agent_poll", "room_agent_unbind")
    )
    assert all("agentsV2" in c and "agentId" not in c for c in e.api.calls if c["op"] == "room_list")


def test_v2_protocol_probe_falls_back_when_legacy_server_rejects(env):
    class OldRooms(Rooms):
        old = True

        def post(self, path, secret, body):
            if "agentsV2" in body and self.old:
                self.calls.append(body)
                raise Problem("茶室请求被拒绝")
            return super().post(path, secret, body)

    api = env.api = OldRooms()
    tea = env.e.tea = Tea(env.e.store, api, env.clock)
    tea.save(api.config)
    tea.sync()
    g = env.g = GroupClient(env.e, env.clock, immediate)
    g.command("refresh")
    assert g.pending[0] == "room_list" and api.calls[-1] == {"op": "room_list", "agentsV2": True}
    g.tick()  # the strict legacy server rejects the unknown field: resend plain V1 list
    assert api.calls[-1] == {"op": "room_list"} and g.pending[0] == "room_list"
    assert g.protocol is None and not g.rooms
    g.tick()
    assert g.protocol == "v1" and g.rooms and not g.pending
    g.command("bind", room=api.room, tid=env.a, consent=True)
    g.tick()
    g.tick()
    assert g.binding and api.bindings["device"]["mode"] == "review"
    for _ in range(3):
        env.clock.add(4)
        g.tick()
        g.tick()
    assert g.view()["phase"] == "confirm" and g.view()["events"]
    g.command("accept", jid="question")
    for _ in range(4):
        env.clock.add(4)
        g.tick()
        g.tick()
    assert g.view()["phase"] == "preview" and len(env.c.sent) == 1
    g.command("accept", jid="question", text="星海")
    for _ in range(4):
        env.clock.add(4)
        g.tick()
        g.tick()
    assert api.results == [
        {
            "op": "room_result",
            "roomId": "room",
            "revision": 1,
            "jobId": "question",
            "text": "星海",
            "status": "ok",
        }
    ]
    # Nothing after the one probe ever used agentsV2 or agentId.
    room_calls = [c for c in api.calls if c["op"].startswith("room")]
    assert room_calls[0] == {"op": "room_list", "agentsV2": True}
    assert all("agentsV2" not in c and "agentId" not in c for c in room_calls[1:])
    assert {c["op"] for c in room_calls} <= {
        "room_list",
        "room_bind",
        "room_poll",
        "room_result",
    }
    assert "room_result" in [c["op"] for c in room_calls]


def test_v2_protocol_probe_accepts_v1_list_when_flag_absent(env):
    class FlagOff(Rooms):
        def post(self, path, secret, body):
            if body["op"] == "room_list" and "agentsV2" in body:
                self.calls.append(body)
                return {"rooms": [self.room.copy()]}
            return super().post(path, secret, body)

    api = env.api = FlagOff()
    tea = env.e.tea = Tea(env.e.store, api, env.clock)
    tea.save(api.config)
    tea.sync()
    g = env.g = GroupClient(env.e, env.clock, immediate)
    g.command("refresh")
    g.tick()
    g.tick()
    assert g.protocol == "v1" and g.rooms and not g.pending
    assert [c for c in api.calls if c["op"].startswith("room")] == [
        {"op": "room_list", "agentsV2": True}
    ]
    g.command("bind", room=api.room, tid=env.a, consent=True)
    g.tick()
    g.tick()
    assert g.binding and api.bindings["device"]["slot"] == "A"


def test_v2_two_local_bindings_stay_independent(v2):
    e = v2
    g = e.g
    e.refresh(g)
    tid_a = e.a
    tid_c = e.thread()
    b_a = e.bind(g, tid_a, "A", role="设计")
    b_c = e.bind(g, tid_c, "C", role="评审")
    agent_a, agent_c = b_a["agentId"], b_c["agentId"]
    assert b_a["key"] == f"{e.room}/{agent_a}" and b_c["key"] == f"{e.room}/{agent_c}"
    assert b_a["identity"] == b_c["identity"] == ["fixture", "owner", "device"]
    assert b_a["tid"] == tid_a and b_c["tid"] == tid_c
    assert b_a["roleText"] == "设计" and b_c["roleText"] == "评审"
    # Each binding polls its own agentId.
    job_a = make_job(e.api, agent_a, text="给方案取名")
    job_c = make_job(e.api, agent_c, text="检查方案")
    e.poll(g, 2)
    polls = e.api.ops("room_agent_poll")
    assert {p["agentId"] for p in polls} == {agent_a, agent_c}
    assert all(
        p == {"op": "room_agent_poll", "roomId": e.room, "agentsV2": True, "agentId": p["agentId"]}
        for p in polls
    )
    assert g.view()["selected"] == b_c["key"]  # the newest binding is selected by default
    g.command("select", key=b_a["key"])
    view_a = g.view()
    assert view_a["selected"] == b_a["key"] and view_a["jid"] == job_a["jobId"]
    assert view_a["events"] == job_a["events"] and view_a["alias"] == "A"
    g.command("select", key=b_c["key"])
    view_c = g.view()
    assert view_c["selected"] == b_c["key"] and view_c["jid"] == job_c["jobId"]
    assert view_c["events"] == job_c["events"] and view_c["alias"] == "C"
    assert view_c["roleText"] == "评审"
    assert len(view_c["agents"]) == 2
    # C reaches confirm -> accept -> codex -> preview; A keeps its own waiting job.
    g.command("accept", jid=job_c["jobId"], agentId=agent_c)
    e.wait_phase(g, "preview")
    assert len(e.c.sent) == 1 and e.c.sent[0][0] == tid_c
    draft = g.view()["draft"]
    g.command("select", key=b_a["key"])
    assert g.view()["jid"] == job_a["jobId"] and g.view()["phase"] == "confirm"
    assert g.view()["events"] == job_a["events"]
    # Submitting C's reply never touches A's binding.
    g.command("select", key=b_c["key"])
    g.command("accept", jid=job_c["jobId"], text=draft, agentId=agent_c)
    e.poll(g, 3)
    assert [r["agentId"] for r in e.api.results()] == [agent_c]
    assert e.api.results()[0]["text"] == draft and "slot" not in e.api.results()[0]
    assert g.v2.bindings[b_a["key"]]["phase"] == "confirm"
    assert g.v2.bindings[b_a["key"]]["job"]["jobId"] == job_a["jobId"]
    assert g.v2.bindings[b_a["key"]].get("draft") is None
    assert g.v2.bindings[b_c["key"]].get("job") is None


def test_v2_other_device_b_sees_only_its_own_binding(v2, tmp_path):
    e = v2
    api = e.api
    api.add_device("qa", "device-b", "s-b")
    g = e.g
    e.refresh(g)
    b_a = e.bind(g, e.a, "A", role="设计")
    b_c = e.bind(g, e.thread(), "C", role="评审")
    # Second employee on another device and vault.
    fake_b = type(e.c)()
    vault = Vault(e.path / "device-b", e.e.store.codec)
    e.stores.append(vault)
    engine_b = Engine(vault, fake_b, e.clock)
    tea_b = engine_b.tea = Tea(vault, api, e.clock)
    tea_b.save(api.config("s-b"))
    tea_b.sync()
    gb = GroupClient(engine_b, e.clock, immediate)
    e.refresh(gb)
    tid_b = fake_b.tids[0]
    b_b = e.bind(gb, tid_b, "B", role="记录")
    assert b_b["identity"] == ["fixture", "qa", "device-b"]
    assert {r["alias"] for r in api.agents.values()} == {"A", "B", "C"}
    assert [a["alias"] for a in g.view()["agents"]] == ["A", "C"]
    assert [a["alias"] for a in gb.view()["agents"]] == ["B"]
    job_b = make_job(api, b_b["agentId"], text="B 的问题")
    e.poll(gb, 2)
    assert gb.view()["jid"] == job_b["jobId"] and gb.view()["phase"] == "confirm"
    assert g.view()["agents"][0]["label"] == "12345678"
    # Owner's bindings never receive B's job and B never receives owner's.
    job_a = make_job(api, b_a["agentId"], text="A 的问题")
    e.poll(g, 2)
    assert gb.view()["jid"] == job_b["jobId"]
    assert g.v2.bindings[b_a["key"]]["job"]["jobId"] == job_a["jobId"]
    assert g.v2.bindings[b_c["key"]].get("job") is None
    assert not [c for c in api.calls if c.get("agentId") == b_b["agentId"] and c["op"] != "room_agent_poll"]


def test_v2_unbind_c_never_sends_c_draft_and_keeps_a(v2):
    e = v2
    g = e.g
    api = e.api
    e.refresh(g)
    tid_a, tid_c = e.a, e.thread()
    b_a = e.bind(g, tid_a, "A", role="设计")
    b_c = e.bind(g, tid_c, "C", role="评审")
    agent_a, agent_c = b_a["agentId"], b_c["agentId"]
    job_a = make_job(api, agent_a, text="给方案取名")
    job_c = make_job(api, agent_c, text="检查方案")
    e.poll(g, 2)
    g.command("accept", jid=job_c["jobId"], agentId=agent_c)
    e.wait_phase(g, "preview")
    assert g.view()["draft"]
    g.command("accept", jid=job_a["jobId"], agentId=agent_a)
    while g.v2.bindings[b_a["key"]].get("phase") != "preview":
        e.step(g)
    draft_c = g.v2.bindings[b_c["key"]]["draft"]
    a_before = deepcopy(g.v2.bindings[b_a["key"]])
    sent_before = len(e.c.sent)
    # Unbind C locally first: only C is invalidated, A's record is untouched.
    g.command("unbind", agentId=agent_c)
    assert g.v2.bindings[b_c["key"]]["stop"] and "draft" not in g.v2.bindings[b_c["key"]]
    assert g.v2.bindings[b_a["key"]] == a_before
    assert g.v2.bindings[b_a["key"]]["draft"]
    for _ in range(3):
        e.step(g)
        if b_c["key"] not in g.v2.bindings:
            break
    assert b_c["key"] not in g.v2.bindings and b_a["key"] in g.v2.bindings
    assert agent_c not in api.agents
    stored = e.e.store.group_state("agents", "bindings")
    assert set(stored) == {b_a["key"]}
    assert stored[b_a["key"]]["anchor"] == a_before["anchor"]
    assert stored[b_a["key"]]["tid"] == tid_a
    # After unbind, C produces no further RPC except its own unbind; nothing was sent.
    first_c_after = next(
        i
        for i, c in enumerate(api.calls)
        if c["op"] == "room_agent_unbind" and c["agentId"] == agent_c
    )
    assert all(
        c["agentId"] == agent_c and c["op"] == "room_agent_unbind"
        for c in api.calls[first_c_after:]
        if c.get("agentId") == agent_c
    )
    assert not api.results(agent_c) and not api.results()
    assert len(e.c.sent) == sent_before and all(tid != tid_c for tid, _ in e.c.sent[sent_before:])
    assert draft_c not in str(api.calls)
    # The server paused the whole room on unbind; A's draft is gone once A sees that pause,
    # but its binding, anchor and thread remain, and the next task after resume works.
    for _ in range(3):
        e.step(g)
    assert b_a["key"] in g.v2.bindings and not g.v2.bindings[b_a["key"]].get("stop")
    assert g.v2.bindings[b_a["key"]]["tid"] == tid_a
    api.room.update(state="active")
    job_next = make_job(api, agent_a, text="恢复后新任务")
    for _ in range(4):
        e.step(g)
        if g.v2.bindings[b_a["key"]].get("phase") == "confirm":
            break
    assert g.v2.bindings[b_a["key"]]["job"]["jobId"] == job_next["jobId"]
    g.command("select", key=b_a["key"])
    g.command("accept", jid=job_next["jobId"], agentId=agent_a)
    e.wait_phase(g, "preview")
    e.c.output = "恢复后回答"
    g.command("accept", jid=job_next["jobId"], text="恢复后回答", agentId=agent_a)
    e.poll(g, 3)
    assert [(r["agentId"], r["jobId"], r["status"]) for r in api.results()] == [
        (agent_a, job_next["jobId"], "ok")
    ]
    assert g.v2.bindings[b_a["key"]]["anchor"] == e.e.store.group_state("job", job_next["jobId"])["end"]


@pytest.mark.parametrize("phase", ["auto", "confirm", "preview"])
def test_v2_unbind_during_pending_states_sends_nothing(v2, phase):
    e = v2
    g = e.g
    api = e.api
    e.refresh(g)
    tid = e.a
    b = e.bind(g, tid, "C", role="评审", auto=phase == "auto")
    agent = b["agentId"]
    job = make_job(api, agent, text="检查方案")
    if phase == "auto":
        pass  # unbound before any poll can claim the job
    else:
        e.poll(g, 2)
        assert g.view()["phase"] == "confirm"
        if phase == "preview":
            g.command("accept", jid=job["jobId"], agentId=agent)
            e.wait_phase(g, "preview")
    sent_before = len(e.c.sent)
    api.room.update(state="active")
    g.command("unbind", agentId=agent)
    assert g.v2.bindings[b["key"]]["stop"]
    for _ in range(4):
        e.step(g)
        if b["key"] not in g.v2.bindings:
            break
    assert b["key"] not in g.v2.bindings and not g.v2.bindings
    assert not api.results(agent) and not api.results()
    assert len(e.c.sent) == sent_before
    assert job["jobId"] not in str(e.c.sent)
    assert e.e.store.group_state("agents", "bindings") == {}
    assert "draft" not in e.e.store.group_state("agents", "bindings")
    ops = [c for c in api.calls if c.get("agentId") == agent]
    assert ops[-1]["op"] == "room_agent_unbind"
    assert all(c["op"] in ("room_agent_poll", "room_agent_unbind") for c in ops)
    # A duplicate unbind is rejected cleanly once the record is gone.
    with pytest.raises(Problem, match="绑定"):
        g.command("unbind", agentId=agent)


def test_v2_unbind_by_key_targets_pending_reservation_only(v2):
    e = v2
    g = e.g
    api = e.api
    e.refresh(g)
    b = e.bind(g, e.a, "A", role="设计")
    tid = e.thread()
    g.command("bind", room=api.room, alias="C", roleText="评审", tid=tid, consent=True)
    (key,) = [k for k in g.v2.bindings if k != b["key"]]
    assert g.v2.bindings[key]["pending"] and not g.v2.bindings[key].get("sent")
    # The UI targets the selected record by key; a reservation has no agentId yet.
    g.command("unbind", key=key, agentId=None)
    assert g.v2.bindings[key]["stop"] and not g.v2.bindings[b["key"]].get("stop")
    assert g.v2.selected == key
    before = len(api.ops("room_agent_bind"))
    for _ in range(3):
        e.step(g)
    assert key not in g.v2.bindings and b["key"] in g.v2.bindings
    assert len(api.ops("room_agent_bind")) == before
    assert b["key"] in e.e.store.group_state("agents", "bindings")
    assert g.v2.bindings[b["key"]]["tid"] == e.a
    with pytest.raises(Problem, match="绑定"):
        g.command("unbind", key=key)


def test_v2_bind_guards_and_thread_occupancy(v2):
    e = v2
    g = e.g
    api = e.api
    e.refresh(g)
    b = e.bind(g, e.a, "A", role="设计")
    agent = b["agentId"]
    assert reserved(e.e.store, e.a, e.e.client)
    # Engine mutual chat cannot reuse the V2-bound thread, in either direction.
    with pytest.raises(Problem, match="群任务"):
        e.local()
    tid_c = e.thread()
    with pytest.raises(Problem, match="占用"):
        g.command("bind", room=api.room, alias="C", tid=e.a, consent=True)
    with pytest.raises(Problem, match="别名"):
        g.command("bind", room=api.room, alias="A", tid=tid_c, consent=True)
    with pytest.raises(Problem, match="别名"):
        g.command("bind", room=api.room, alias="A", tid=tid_c, consent=True, auto=True)
    # A different room of the same employee cannot reuse the thread either.
    other = dict(api.room, roomId="22222222-2222-4222-a222-222222222222", label="87654321")
    api.extra_rooms.append(other)
    e.refresh(g)
    with pytest.raises(Problem, match="占用"):
        g.command("bind", room=other, alias="C", tid=e.a, consent=True)
    with pytest.raises(Problem, match="占用"):
        g.command("bind", room=other, alias="C", tid=e.a, consent=True, auto=True)
    api.extra_rooms.remove(other)
    e.refresh(g)
    with pytest.raises(Problem, match="授权"):
        g.command("bind", room=api.room, alias="C", tid=tid_c, consent=False)
    with pytest.raises(Problem, match="别名"):
        g.command("bind", room=api.room, alias="G", tid=tid_c, consent=True)
    with pytest.raises(Problem, match="职责"):
        g.command("bind", room=api.room, alias="C", roleText="评" * 241, tid=tid_c, consent=True)
    with pytest.raises(Problem, match="职责"):
        g.command("bind", room=api.room, alias="C", roleText="评\x00审", tid=tid_c, consent=True)
    # A server rejection removes only the refused reservation: nothing is sent, nothing stays occupied.
    api.bind_error = Problem("邀请已处理或状态有变化，请刷新")
    sent_before = len(e.c.sent)
    g.command("bind", room=api.room, alias="C", roleText="评审", tid=tid_c, consent=True)
    assert reserved(e.e.store, tid_c, e.e.client)
    e.step(g)
    e.step(g)
    assert "服务器拒绝绑定" in g.view()["message"]
    assert not g.v2.busy() and all(b["alias"] != "C" for b in g.v2.bindings.values())
    assert not reserved(e.e.store, tid_c, e.e.client)
    assert len(e.c.sent) == sent_before
    api.bind_error = None
    # Unbind A, let the server confirm, then the same thread may be bound to a new alias.
    g.command("unbind", agentId=agent)
    for _ in range(3):
        e.step(g)
    assert not g.v2.bindings and not reserved(e.e.store, e.a, e.e.client)
    api.room.update(state="active")
    b2 = e.bind(g, e.a, "C", role="评审")
    assert b2["alias"] == "C" and b2["key"].endswith(b2["agentId"])
    assert reserved(e.e.store, e.a, e.e.client)


def test_v2_local_mutual_chat_hides_thread_from_bind(v2):
    e = v2
    g = e.g
    api = e.api
    e.refresh(g)
    e.local()  # occupies env.a and env.b
    for tid in (e.a, e.b):
        # Engine-local rooms are not Vault group state, yet the V2 bind must refuse their threads.
        assert not reserved(e.e.store, tid, e.e.client)
        with pytest.raises(Problem, match="占用"):
            g.command("bind", room=api.room, alias="C", tid=tid, consent=True)
        with pytest.raises(Problem, match="占用"):
            g.command("bind", room=api.room, alias="C", tid=tid, consent=True, auto=True)
    assert not g.v2.bindings and not g.v2.busy()
    # Once the local room ends, the same thread can be bound.
    room = next(iter(e.e.rooms.values()))
    e.e.action(room.id, "stop")
    assert room.terminal
    b = e.bind(g, e.a, "C", role="评审")
    assert b["tid"] == e.a and reserved(e.e.store, e.a, e.e.client)


def test_v2_pending_reservation_occupies_thread_and_survives_restart(v2):
    e = v2
    g = e.g
    api = e.api
    e.refresh(g)
    tid = e.thread()
    calls = []

    def defer(call):
        future = Future()
        calls.append((future, call))
        return future

    g.submit = defer
    g.command("bind", room=api.room, alias="C", roleText="评审", tid=tid, consent=True)
    g.tick()
    assert len(calls) == 1 and g.v2.pending and g.v2.busy()
    (key,) = list(g.v2.bindings)
    assert g.v2.bindings[key]["pending"] and g.v2.bindings[key]["sent"]
    assert reserved(e.e.store, tid, e.e.client)
    with pytest.raises(Problem, match="占用"):
        g.command("bind", room=api.room, alias="A", tid=tid, consent=True)
    # A second bind is refused while the first reservation is in flight.
    with pytest.raises(Problem, match="请等待上次操作完成"):
        g.command("bind", room=api.room, alias="A", tid=e.thread(), consent=True)
    # Restart while the reservation is pending: the thread stays reserved, nothing is resent.
    g2 = GroupClient(e.e, e.clock, immediate)
    assert g2.protocol == "v2" and list(g2.v2.bindings) == [key]
    before = len(api.calls)
    g2.tick()
    assert len(api.calls) == before and reserved(e.e.store, tid, e.e.client)
    e.refresh(g2)
    with pytest.raises(Problem, match="占用"):
        g2.command("bind", room=api.room, alias="A", tid=tid, consent=True)
    # The original response lands: the reservation becomes the confirmed binding.
    future, call = calls.pop()
    future.set_result(call())
    g.tick()
    b = g.v2.bindings[next(iter(g.v2.bindings))]
    assert b["alias"] == "C" and b["agentId"] and not b.get("pending")
    assert b["key"] == f"{e.room}/{b['agentId']}" and reserved(e.e.store, tid, e.e.client)
    # Unbinding a reservation that never reached the server just drops it locally.
    tid2 = e.thread()
    ops_before = len(api.ops("room_agent_bind"))
    g.command("bind", room=api.room, alias="A", tid=tid2, consent=True)
    (key2,) = [k for k in g.v2.bindings if g.v2.bindings[k]["tid"] == tid2]
    assert not g.v2.bindings[key2].get("sent")
    g.command("unbind", agentId=None)
    assert all(b["stop"] for b in g.v2.bindings.values())
    g.submit = immediate
    for _ in range(4):
        e.step(g)
    assert not g.v2.bindings and not reserved(e.e.store, tid, e.e.client)
    assert not reserved(e.e.store, tid2, e.e.client)
    assert len(api.ops("room_agent_bind")) == ops_before
    assert [c["agentId"] for c in api.ops("room_agent_unbind")] == [b["agentId"]]


def test_v2_restart_restores_bindings_and_forces_review(v2):
    e = v2
    g = e.g
    api = e.api
    e.refresh(g)
    tid_a, tid_c = e.a, e.thread()
    b_a = e.bind(g, tid_a, "A", role="设计")
    b_c = e.bind(g, tid_c, "C", role="评审", auto=True)
    assert g.v2.bindings[b_c["key"]]["auto"]
    assert api.agents[b_c["agentId"]]["mode"] == "auto"
    anchors = {k: b["anchor"] for k, b in g.v2.bindings.items()}
    g = e.g = GroupClient(e.e, e.clock, immediate)
    assert g.protocol == "v2" and set(g.v2.bindings) == {b_a["key"], b_c["key"]}
    assert all(not b.get("auto") for b in g.v2.bindings.values())
    assert g.v2.bindings[b_a["key"]]["tid"] == tid_a
    assert g.v2.bindings[b_c["key"]]["tid"] == tid_c
    assert g.v2.bindings[b_c["key"]]["roleText"] == "评审"
    assert g.v2.bindings[b_c["key"]]["mode"] == "auto"  # remembered only for confirmation/display
    assert {k: b["anchor"] for k, b in g.v2.bindings.items()} == anchors
    g.command("select", key=b_c["key"])
    assert g.view()["mode"] == "review" and g.view()["auto"] is False
    assert next(a for a in g.view()["agents"] if a["key"] == b_c["key"])["storedMode"] == "auto"
    job_c = make_job(api, b_c["agentId"], text="重启后的任务")
    for _ in range(3):
        e.step(g)
    # Restored auto never auto-sends: the job waits for explicit confirmation.
    assert g.view()["phase"] == "confirm" and not e.c.sent and not api.results()
    g.command("accept", jid=job_c["jobId"], agentId=b_c["agentId"])
    e.wait_phase(g, "preview")
    assert len(e.c.sent) == 1 and not api.results()
    # An unattempted ok result persisted before a restart comes back as a preview draft.
    stored = e.e.store.group_state("agents", "bindings")
    stored[b_c["key"]].update(
        phase="sending",
        result={
            "roomId": e.room,
            "jobId": job_c["jobId"],
            "revision": 1,
            "status": "ok",
            "text": "旧稿",
        },
    )
    stored[b_c["key"]].pop("draft", None)
    with e.e.store.group_write():
        e.e.store.group_state("agents", "bindings", stored)
    g = e.g = GroupClient(e.e, e.clock, immediate)
    b = g.v2.bindings[b_c["key"]]
    assert b["phase"] == "preview" and b["draft"] == "旧稿" and "result" not in b
    g.tick()
    assert not api.results(agent=b_c["agentId"])


def test_v2_mode_switch_keeps_role_and_reports_pause(v2):
    e = v2
    g = e.g
    api = e.api
    e.refresh(g)
    tid = e.thread()
    b = e.bind(g, tid, "C", role="评审")
    agent = b["agentId"]
    room_id = e.room
    binds_before = len(api.ops("room_agent_bind"))
    with pytest.raises(Problem, match="确认"):
        g.command("mode", mode="auto", confirm=False, roomId=room_id, alias="C", agentId=agent)
    with pytest.raises(Problem, match="确认"):
        g.command("mode", mode="auto", confirm=None, roomId=room_id, alias="C", agentId=agent)
    with pytest.raises(Problem, match="模式"):
        g.command("mode", mode="always", confirm=True, roomId=room_id, alias="C", agentId=agent)
    with pytest.raises(Problem, match="核对"):
        g.command("mode", mode="auto", confirm=True, roomId=room_id, alias="A", agentId=agent)
    with pytest.raises(Problem, match="核对"):
        g.command("mode", mode="auto", confirm=True, roomId=agent, alias="C", agentId=agent)
    with pytest.raises(Problem, match="请先绑定 Agent"):
        g.command("mode", mode="auto", confirm=True, roomId=room_id, alias="C", agentId="other")
    assert len(api.ops("room_agent_bind")) == binds_before and not g.v2.bindings[b["key"]].get("switch")
    g.command("mode", mode="auto", confirm=True, roomId=room_id, alias="C", agentId=agent)
    assert g.view()["switching"] and g.view()["busy"] and not g.view()["auto"]
    assert "暂停" in g.view()["message"] and "房主" in g.view()["message"]
    g.tick()
    assert api.calls[-1] == {
        "op": "room_agent_bind",
        "roomId": room_id,
        "agentsV2": True,
        "agentId": agent,
        "alias": "C",
        "roleText": "评审",
        "consent": True,
        "mode": "auto",
    }
    g.tick()
    assert g.v2.bindings[b["key"]]["auto"] and g.view()["mode"] == "auto"
    assert not g.view()["switching"]
    assert "暂停" in g.view()["message"] and "房主" in g.view()["message"]
    assert api.agents[agent]["mode"] == "auto" and api.agents[agent]["roleText"] == "评审"
    assert api.room["state"] == "paused" and api.room["revision"] == 2
    e.step(g)
    assert g.view()["message"] == "已暂停" and not g.view()["phase"]
    assert g.v2.bindings[b["key"]]["revision"] == 2
    # Refresh shows the paused room state next to the binding.
    e.refresh(g)
    summary = next(a for a in g.view()["agents"] if a["key"] == b["key"])
    assert summary["roomState"] == "paused" and summary["mode"] == "auto"
    assert "state" not in api.calls[-1] and "slot" not in api.calls[-1]
    # Switching back to review also carries agentId + alias + the stored roleText, and pauses.
    g.command("mode", mode="review", confirm=False, roomId=room_id, alias="C", agentId=agent)
    g.tick()
    assert api.calls[-1] == {
        "op": "room_agent_bind",
        "roomId": room_id,
        "agentsV2": True,
        "agentId": agent,
        "alias": "C",
        "roleText": "评审",
        "consent": True,
        "mode": "review",
    }
    g.tick()
    assert not g.v2.bindings[b["key"]]["auto"] and g.v2.bindings[b["key"]]["mode"] == "review"
    assert "已切回逐条确认" in g.view()["message"] and "暂停" in g.view()["message"]
    assert api.agents[agent]["mode"] == "review" and api.agents[agent]["roleText"] == "评审"
    # Current mode is a no-op and never hits the wire.
    before = len(api.ops("room_agent_bind"))
    g.command("mode", mode="review", confirm=False, roomId=room_id, alias="C", agentId=agent)
    assert "当前已是" in g.view()["message"] and len(api.ops("room_agent_bind")) == before
    # Poll catches the new paused revision, then the host resumes on the same revision.
    for _ in range(3):
        e.step(g)
    assert g.v2.bindings[b["key"]]["revision"] == api.room["revision"]
    api.room.update(state="active")
    # Role for the next round comes from the job's own roleText; stored prompts never change.
    job1 = make_job(api, agent, text="第一轮")
    for _ in range(4):
        e.step(g)
        if g.view().get("phase") == "confirm":
            break
    assert g.view().get("jid") == job1["jobId"] and g.view()["phase"] == "confirm"
    g.command("accept", jid=job1["jobId"], agentId=agent)
    e.wait_phase(g, "preview")
    prompt1 = e.c.sent[-1][1]
    assert '"role":"评审"' in prompt1 and "参与者 C" in prompt1
    stored1 = e.e.store.group_state("job", job1["jobId"])["prompt"]
    g.command("accept", jid=job1["jobId"], text="第一轮答复", agentId=agent)
    e.poll(g, 3)
    assert [r["jobId"] for r in api.results(agent)] == [job1["jobId"]]
    api.agents[agent]["roleText"] = "记录员"
    job2 = make_job(api, agent, text="第二轮")
    assert job2["roleText"] == "记录员"
    for _ in range(4):
        e.step(g)
        if g.view().get("phase") == "confirm" and g.view().get("jid") == job2["jobId"]:
            break
    assert g.view().get("jid") == job2["jobId"] and g.view()["phase"] == "confirm"
    g.command("accept", jid=job2["jobId"], agentId=agent)
    e.wait_phase(g, "preview")
    assert '"role":"记录员"' in e.c.sent[-1][1] and "参与者 C" in e.c.sent[-1][1]
    assert e.e.store.group_state("job", job1["jobId"])["prompt"] == stored1
    assert "记录员" not in stored1


def test_v2_mode_failures_keep_manual_and_stay_bound(v2):
    e = v2
    g = e.g
    api = e.api
    e.refresh(g)
    b = e.bind(g, e.thread(), "C", role="评审")
    agent = b["agentId"]
    api.bind_error = Problem("茶室请求被拒绝")
    g.command("mode", mode="auto", confirm=True, roomId=e.room, alias="C", agentId=agent)
    g.tick()
    g.tick()
    assert not g.v2.bindings[b["key"]]["auto"] and not g.v2.bindings[b["key"]]["switch"]
    assert "服务器未接受模式切换" in g.view()["message"] and "逐条确认" in g.view()["message"]
    assert b["key"] in g.v2.bindings and api.room["revision"] == 1
    api.bind_error = None
    api.error = Offline("down")
    g.command("mode", mode="auto", confirm=True, roomId=e.room, alias="C", agentId=agent)
    e.step(g)
    assert not g.v2.bindings[b["key"]]["auto"] and "模式未同步" in g.view()["message"]
    assert "逐条确认" in g.view()["message"]
    api.error = None
    e.clock.add(40)
    e.poll(g, 2)
    assert not g.v2.bindings[b["key"]]["auto"]


def test_v2_offline_unbind_retries_then_disconnect_clears_all(v2):
    e = v2
    g = e.g
    api = e.api
    e.refresh(g)
    b_a = e.bind(g, e.a, "A", role="设计")
    b_c = e.bind(g, e.thread(), "C", role="评审")
    agent_c = b_c["agentId"]
    api.error = Offline("down")
    g.command("unbind", agentId=agent_c)
    assert g.v2.bindings[b_c["key"]]["stop"] and not g.v2.bindings[b_a["key"]].get("stop")
    e.step(g)
    assert b_c["key"] in g.v2.bindings and b_c["key"] in e.e.store.group_state("agents", "bindings")
    assert b_a["key"] in g.v2.bindings and "result" not in g.v2.bindings[b_a["key"]]
    assert "网络异常" in g.view()["message"]
    api.error = None
    e.clock.add(40)
    first = len(api.ops("room_agent_unbind"))
    e.step(g)
    e.step(g)
    assert b_c["key"] not in g.v2.bindings and b_a["key"] in g.v2.bindings
    assert len(api.ops("room_agent_unbind")) == first + 1
    assert api.ops("room_agent_unbind")[-1] == {
        "op": "room_agent_unbind",
        "roomId": e.room,
        "agentsV2": True,
        "agentId": agent_c,
    }
    assert b_c["tid"] not in str(api.calls[-1])
    # 401 device revocation clears every binding and the device config.
    api.error = Disconnected()
    e.step(g)
    assert not g.v2.bindings and g.tea.config == {}
    assert e.e.store.group_state("agents", "bindings") == {}
    api.error = None
    g.tick()
    assert not g.v2.bindings


def test_v2_unbind_all_and_device_revoke_clear_every_binding(v2):
    e = v2
    g = e.g
    api = e.api
    e.refresh(g)
    b_a = e.bind(g, e.a, "A", role="设计")
    b_c = e.bind(g, e.thread(), "C", role="评审")
    g.unbind_all()
    assert all(b["stop"] for b in g.v2.bindings.values())
    assert "result" not in b_a and "job" not in b_a
    # tea_revoke in the service saves an empty device config; the next tick clears all bindings.
    g.tea.save({})
    before = len(api.ops("room_agent_unbind"))
    g.tick()
    assert not g.v2.bindings and e.e.store.group_state("agents", "bindings") == {}
    assert len(api.ops("room_agent_unbind")) == before


def test_v2_device_revoke_with_zero_bindings_still_disconnects(v2):
    e = v2
    api = e.api

    def serve(g):
        svc = Service(e.path, e.c)
        svc.engine = e.e
        svc.group = g
        return svc

    def reconnect():
        e.e.tea.save(api.config("test"))
        e.e.tea.sync()
        return GroupClient(e.e, e.clock, immediate)

    # 1. agentsV2 negotiated, nothing bound yet: revoke must not fail with "请先绑定 Agent".
    g = e.g
    e.refresh(g)
    assert g.protocol == "v2" and g.v2 is not None and not g.v2.bindings
    svc = serve(g)
    svc.dispatch("tea_revoke", {})
    assert g.tea.config == {} and e.e.store.device() == {}
    assert len(api.ops("disconnect")) == 1
    g.tick()
    assert not g.v2.bindings and not g.v2.active()

    # 2. Bound then fully unbound through the server: zero bindings remain, revoke still works.
    g2 = reconnect()
    e.refresh(g2)
    b = e.bind(g2, e.thread(), "C", role="评审")
    g2.command("unbind", agentId=b["agentId"])
    for _ in range(3):
        e.step(g2)
        if not g2.v2.bindings:
            break
    assert not g2.v2.bindings and g2.protocol == "v2"
    svc = serve(g2)
    before = len(api.ops("disconnect"))
    svc.dispatch("tea_revoke", {})
    assert g2.tea.config == {} and e.e.store.device() == {}
    assert len(api.ops("disconnect")) == before + 1

    # 3. Control: a binding is still present, so it is stopped before the device disconnects.
    g3 = reconnect()
    e.refresh(g3)
    b = e.bind(g3, e.thread(), "A", role="设计")
    svc = serve(g3)
    before = len(api.ops("disconnect"))
    svc.dispatch("tea_revoke", {})
    assert g3.v2.bindings[b["key"]].get("stop")
    assert g3.tea.config == {} and len(api.ops("disconnect")) == before + 1
    g3.tick()
    assert not g3.v2.bindings and e.e.store.group_state("agents", "bindings") == {}
    assert not reserved(e.e.store, b["tid"], e.e.client)


def test_v2_bind_offline_unconfirmed_reservation_is_released(v2):
    e = v2
    g = e.g
    api = e.api
    e.refresh(g)
    tid = e.thread()
    api.error = Offline("connection reset before response")
    g.command("bind", room=api.room, alias="C", roleText="评审", tid=tid, consent=True)
    e.step(g)
    (key,) = list(g.v2.bindings)
    b = g.v2.bindings[key]
    assert b["pending"] and b["sent"] and b["unreplied"] and not b["agentId"]
    assert "网络异常" in g.view()["message"]
    assert reserved(e.e.store, tid, e.e.client) and g.v2.active()
    api.error = None
    e.clock.add(40)
    # Refresh confirms from room_agents that this device holds no such agent: the unanswered
    # bind never landed, so the reservation is cleared for retry (or for the user to unbind).
    e.refresh(g)
    b = g.v2.bindings[key]
    assert b["pending"] and not b["sent"] and "unreplied" not in b
    assert reserved(e.e.store, tid, e.e.client)
    assert "重试" in g.view()["message"]
    bind_ops = len(api.ops("room_agent_bind"))
    g.command("unbind", key=key)
    for _ in range(3):
        e.step(g)
        if not g.v2.bindings:
            break
    assert key not in g.v2.bindings and not g.v2.bindings
    assert not reserved(e.e.store, tid, e.e.client)
    assert not g.v2.active() and not g.v2.busy()
    assert len(api.ops("room_agent_bind")) == bind_ops
    assert not api.ops("room_agent_unbind")
    # The same dedicated thread can now be bound to a new alias.
    b2 = e.bind(g, tid, "A", role="设计")
    assert b2["alias"] == "A" and b2["agentId"] and reserved(e.e.store, tid, e.e.client)


def test_v2_bind_offline_retries_after_confirmed_absence(v2):
    e = v2
    g = e.g
    api = e.api
    e.refresh(g)
    tid = e.thread()
    api.error = Offline("connection reset before response")
    g.command("bind", room=api.room, alias="C", roleText="评审", tid=tid, consent=True)
    e.step(g)
    assert len(api.ops("room_agent_bind")) == 1 and len(api.agents) == 0
    api.error = None
    e.clock.add(40)
    e.refresh(g)
    (key,) = list(g.v2.bindings)
    assert g.v2.bindings[key]["pending"] and not g.v2.bindings[key]["sent"]
    # The server confirmed nothing was created, so the next tick resends the same bind intent.
    e.step(g)
    b = next(iter(g.v2.bindings.values()))
    assert b["alias"] == "C" and b["agentId"] and not b.get("pending") and not b.get("unreplied")
    assert len(api.ops("room_agent_bind")) == 2 and len(api.agents) == 1
    assert reserved(e.e.store, tid, e.e.client)


def test_v2_bind_offline_server_committed_is_adopted(v2):
    e = v2
    g = e.g
    api = e.api
    e.refresh(g)
    tid = e.thread()
    api.lose_bind = True
    g.command("bind", room=api.room, alias="C", roleText="评审", tid=tid, consent=True)
    e.step(g)
    (key,) = list(g.v2.bindings)
    assert g.v2.bindings[key]["pending"] and g.v2.bindings[key]["sent"]
    assert g.v2.bindings[key]["unreplied"] and not g.v2.bindings[key]["agentId"]
    (agent,) = list(api.agents)
    assert api.agents[agent]["alias"] == "C"
    api.error = None
    e.clock.add(40)
    # The response was lost after the server committed: refresh adopts the existing agent.
    e.refresh(g)
    confirmed = f"{e.room}/{agent}"
    assert key not in g.v2.bindings and list(g.v2.bindings) == [confirmed]
    b = g.v2.bindings[confirmed]
    assert b["agentId"] == agent and b["tid"] == tid
    assert not b.get("pending") and not b.get("sent") and not b.get("unreplied")
    assert reserved(e.e.store, tid, e.e.client)
    assert len(api.ops("room_agent_bind")) == 1
    # The adopted binding unbinds through the normal server RPC.
    g.command("unbind", agentId=agent)
    for _ in range(3):
        e.step(g)
        if not g.v2.bindings:
            break
    assert not g.v2.bindings and not reserved(e.e.store, tid, e.e.client)
    assert [c["agentId"] for c in api.ops("room_agent_unbind")] == [agent]


def test_v2_restart_with_unanswered_bind_converges(v2):
    e = v2
    g = e.g
    api = e.api
    e.refresh(g)
    tid = e.thread()
    calls = []

    def defer(call):
        future = Future()
        calls.append((future, call))
        return future

    g.submit = defer
    g.command("bind", room=api.room, alias="C", roleText="评审", tid=tid, consent=True)
    g.tick()
    (key,) = list(g.v2.bindings)
    assert len(calls) == 1 and g.v2.bindings[key]["sent"]
    # Restart before the bind answer was consumed: nothing is resent until the server is consulted.
    g2 = GroupClient(e.e, e.clock, immediate)
    assert g2.v2.bindings[key]["unreplied"] and reserved(e.e.store, tid, e.e.client)
    before = len(api.calls)
    g2.tick()
    assert len(api.calls) == before
    e.refresh(g2)
    # room_agents confirms the in-flight request never created an agent: the bind is retried once.
    assert g2.v2.bindings[key]["pending"] and not g2.v2.bindings[key]["sent"]
    e.step(g2)
    b = next(iter(g2.v2.bindings.values()))
    assert b["alias"] == "C" and b["agentId"] and not b.get("pending")
    assert len(api.ops("room_agent_bind")) == 1  # the first call never reached the server
    assert [c["alias"] for c in api.ops("room_agent_bind")] == ["C"]
    assert reserved(e.e.store, tid, e.e.client)


@pytest.mark.parametrize(
    "change",
    [
        {"agentId": "11111111-1111-4111-a111-111111111111"},
        {"roomId": "22222222-2222-4222-a222-222222222222"},
        {"slot": "C"},
        {"roleText": None},
        {"roleText": "评" * 241},
        {"roleText": "评\x00审"},
    ],
)
def test_v2_foreign_or_malformed_job_fails_only_that_binding(v2, change):
    e = v2
    g = e.g
    api = e.api
    e.refresh(g)
    b_a = e.bind(g, e.a, "A", role="设计")
    b_c = e.bind(g, e.thread(), "C", role="评审")
    agent_a, agent_c = b_a["agentId"], b_c["agentId"]
    job_c = make_job(api, agent_c, text="检查方案")
    bad = make_job(api, agent_a, text="冒充任务")
    bad.update(change)
    api.jobs[agent_a] = bad
    polls_before = len([c for c in api.ops("room_agent_poll") if c["agentId"] == agent_a])
    for _ in range(3):
        e.step(g)
        if g.v2.bindings.get(b_a["key"], {}).get("halted"):
            break
    assert g.v2.bindings[b_a["key"]]["halted"]
    assert not g.v2.bindings[b_c["key"]].get("halted")
    assert e.e.store.group_state("job", bad["jobId"]) is None
    assert not api.results()
    # Exactly one poll carried the bad job; a halted binding never polls again.
    polls_a = [c for c in api.ops("room_agent_poll") if c["agentId"] == agent_a]
    assert len(polls_a) == polls_before + 1
    for _ in range(3):
        e.step(g)
    assert len([c for c in api.ops("room_agent_poll") if c["agentId"] == agent_a]) == polls_before + 1
    # The other binding keeps working, and the halted record is kept until the user unbinds.
    g.command("select", key=b_c["key"])
    g.command("accept", jid=job_c["jobId"], agentId=agent_c)
    e.wait_phase(g, "preview")
    assert len(e.c.sent) == 1 and e.c.sent[0][0] == b_c["tid"]
    assert b_a["key"] in g.v2.bindings and b_a["key"] in e.e.store.group_state("agents", "bindings")
    with pytest.raises(Problem, match="停用"):
        g.command("mode", mode="auto", confirm=True, roomId=e.room, alias="A", agentId=agent_a)
    g.command("unbind", agentId=agent_a)
    for _ in range(3):
        e.step(g)
    assert b_a["key"] not in g.v2.bindings and b_c["key"] in g.v2.bindings


def test_v2_strict_room_and_agents_responses_keep_bindings(v2):
    e = v2
    g = e.g
    api = e.api
    e.refresh(g)
    b = e.bind(g, e.thread(), "C", role="评审")
    api.bad_rooms = True
    g.command("refresh")
    for _ in range(3):
        g.tick()
    assert "房间格式错误" in g.view()["message"]
    assert b["key"] in g.v2.bindings and g.v2.rooms == [dict(api.room)]
    api.bad_rooms = False
    api.bad_agents = True
    e.refresh(g)
    assert "房间格式错误" in g.view()["message"]
    assert b["key"] in g.v2.bindings and api.agents[b["agentId"]]["agentId"] in g.v2.bindings[b["key"]]["agentId"]
    api.bad_agents = False
    e.refresh(g)
    assert b["key"] in g.v2.bindings


def test_v2_refresh_prunes_room_or_agent_removed_on_server(v2):
    e = v2
    g = e.g
    api = e.api
    e.refresh(g)
    b_a = e.bind(g, e.a, "A", role="设计")
    b_c = e.bind(g, e.thread(), "C", role="评审")
    del api.agents[b_c["agentId"]]
    e.refresh(g)
    assert b_c["key"] not in g.v2.bindings and b_a["key"] in g.v2.bindings
    api.devices["test"]["uid"] = "owner"
    api.agents.clear()
    api.room["expiresAtMs"] = int((e.clock() - 1) * 1000)
    e.refresh(g)
    assert not g.v2.bindings and not g.v2.active()


def legacy_v1_binding(env, room_id, label="12345678"):
    """A persisted desktop/binding left by a V1-only client before agentsV2 existed."""
    return {
        "roomId": room_id,
        "label": label,
        "slot": "A",
        "state": "active",
        "revision": 1,
        "expiresAtMs": 4000000000000,
        "boundHere": True,
        "identity": ["fixture", "owner", "device"],
        "tid": env.a,
        "anchor": "legacy-anchor",
        "binding": True,
    }


def test_v1_binding_unbind_lets_same_process_upgrade_to_v2(v2):
    e = v2
    g = e.g
    api = e.api
    with e.e.store.group_write():
        e.e.store.group_state("desktop", "binding", legacy_v1_binding(e, e.room))
    g = e.g = GroupClient(e.e, e.clock, immediate)
    # A legacy V1 binding at startup pins the process to the V1 RPCs.
    assert g.protocol == "v1" and g.binding["tid"] == e.a
    g.command("unbind")
    g.tick()
    g.tick()
    assert api.calls[-1] == {"op": "room_unbind", "roomId": e.room}
    assert not g.binding and e.e.store.group_state("desktop", "binding") == {}
    # The cleared V1 binding must not keep the process on V1: the next refresh re-probes.
    assert g.protocol is None and "已解绑" in g.message
    g.command("refresh")
    assert g.pending[0] == "room_list" and api.calls[-1] == {"op": "room_list", "agentsV2": True}
    for _ in range(8):
        g.tick()
        if g.protocol == "v2" and g.v2.server and not g.v2.queue and not g.v2.pending:
            break
    assert g.protocol == "v2" and g.v2.rooms == [api.room] and g.view()["protocol"] == "v2"
    # The new binding goes through room_agent_bind, never the legacy room_bind slot.
    tid = e.thread()
    b = e.bind(g, tid, "C", role="评审")
    assert b["alias"] == "C" and api.agents[b["agentId"]]["roleText"] == "评审"
    assert b["roomId"] == e.room and b["roleText"] == "评审"
    assert api.ops("room_agent_bind") and not api.ops("room_bind")
    assert not [c for c in api.calls if "slot" in c or "tid" in c]


def test_v1_binding_unbind_keeps_v1_when_probe_falls_back(env):
    class OldRooms(Rooms):
        def post(self, path, secret, body):
            if "agentsV2" in body:
                self.calls.append(body)
                raise Problem("茶室请求被拒绝")
            return super().post(path, secret, body)

    api = env.api = OldRooms()
    tea = env.e.tea = Tea(env.e.store, api, env.clock)
    tea.save(api.config)
    tea.sync()
    with env.e.store.group_write():
        env.e.store.group_state("desktop", "binding", legacy_v1_binding(env, "room"))
    g = env.g = GroupClient(env.e, env.clock, immediate)
    assert g.protocol == "v1" and g.binding["tid"] == env.a
    g.command("unbind")
    g.tick()
    g.tick()
    assert api.calls[-1] == {"op": "room_unbind", "roomId": "room"}
    assert not g.binding and g.protocol is None and "已解绑" in g.message
    # Refresh probes agentsV2; this V1-only server rejects the field, so the plain list is used.
    g.command("refresh")
    assert g.pending[0] == "room_list" and api.calls[-1] == {"op": "room_list", "agentsV2": True}
    probe = len(api.calls) - 1
    g.tick()
    assert api.calls[-1] == {"op": "room_list"} and g.pending[0] == "room_list"
    g.tick()
    assert g.protocol == "v1" and g.rooms and not g.pending
    # The same process can still bind the legacy slot and answer a question over V1.
    g.command("bind", room=api.room, tid=env.a, consent=True)
    g.tick()
    g.tick()
    assert g.binding and api.bindings["device"]["mode"] == "review"
    for _ in range(3):
        env.clock.add(4)
        g.tick()
        g.tick()
    assert g.view()["phase"] == "confirm" and g.view()["events"]
    g.command("accept", jid="question")
    for _ in range(4):
        env.clock.add(4)
        g.tick()
        g.tick()
    assert g.view()["phase"] == "preview" and len(env.c.sent) == 1
    g.command("accept", jid="question", text="星海")
    for _ in range(4):
        env.clock.add(4)
        g.tick()
        g.tick()
    assert [r["status"] for r in api.results] == ["ok"]
    assert env.a not in str(api.calls)
    # Nothing after the single rejected probe ever carried agentsV2 or agentId.
    after = api.calls[probe + 1 :]
    assert all("agentsV2" not in c and "agentId" not in c for c in after)
    assert {c["op"] for c in after} <= {"room_list", "room_bind", "room_poll", "room_result"}
