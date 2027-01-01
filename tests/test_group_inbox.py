"""B05: desktop private todos over the halo B06 device RPCs.

All servers, todos and drafts here are synthetic doubles with fictitious UUIDs. The
`AgentsAPI` double in tests/test_group_client.py is the strict server state machine
(`room_inbox`/`room_decide`/`room_receipt`), extended only for this feature.
"""

import hashlib
import json

import pytest
from test_group_client import V2_ID, immediate, make_job
from test_topic_binding import TOPIC_A, TOPIC_B, topic  # noqa: F401 - re-exported fixture

from xinghuan.common import Problem, pack
from xinghuan.core import Engine
from xinghuan.group_client import GroupClient
from xinghuan.group_inbox import (
    ANSWER_LIMIT,
    RETRY_BY_CODE,
    TODO_ACTIONS,
    InboxBook,
    action_payload,
    decide_fields,
    decision_digest,
    new_request_id,
    parse_decision,
    parse_inbox,
    parse_receipt,
    parse_result,
    parse_todo,
    reply_text,
    staged_until,
)
from xinghuan.tea import Tea
from xinghuan.vault import Vault

ROOM = V2_ID
IDENT = ["fixture", "owner", "device"]
TODO_1 = "22345678-1234-4123-a123-0000000000a1"
TODO_2 = "22345678-1234-4123-a123-0000000000a2"


def xor_codec(data, unseal=False):
    return bytes(b ^ 0x5A for b in data)


def todo_row(todo_id=TODO_1, topic_id=TOPIC_A, state="pending", revision=1, **extra):
    row = {
        "todoId": todo_id,
        "roomId": ROOM,
        "topicId": topic_id,
        "requestId": "r" * 32,
        "ownerUid": "owner",
        "state": state,
        "revision": revision,
        "expiresAtMs": 4000000000000,
        "actions": list(TODO_ACTIONS.get(state, [])),
    }
    row.update(extra)
    return row


def result_row(request_id="d" + "a" * 32, code="ok", revision=1, **extra):
    row = {
        "requestId": request_id,
        "roomId": ROOM,
        "topicId": TOPIC_A,
        "code": code,
        "revision": revision,
        "retry": RETRY_BY_CODE[code],
    }
    for name, value in extra.items():
        if value is not None:
            row[name] = value
    return row


# -- A. strict protocol parsing --------------------------------------------------


def test_parsers_accept_halo_shapes():
    todo = parse_todo(todo_row(publicSeq=3, profileId="1" * 24))
    assert todo["todoId"] == TODO_1 and todo["state"] == "pending"
    assert todo["actions"] == list(TODO_ACTIONS["pending"])
    assert todo["publicSeq"] == 3 and "profileId" not in todo
    assert parse_todo(todo_row(state="later"))["actions"] == list(TODO_ACTIONS["later"])
    assert parse_todo(todo_row(state="accepted"))["actions"] == list(TODO_ACTIONS["accepted"])
    for state in ("declined", "withdrawn", "done", "expired"):
        assert parse_todo(todo_row(state=state))["actions"] == []

    inbox = parse_inbox({"invitations": [todo_row()], "waiting": None})
    assert [t["todoId"] for t in inbox["todos"]] == [TODO_1] and inbox["waiting"] is None
    inbox = parse_inbox(
        {"invitations": [], "waiting": {"uid": "owner", "expiresAtMs": 4000000000000}}
    )
    assert inbox["todos"] == [] and inbox["waiting"]["uid"] == "owner"

    for code in RETRY_BY_CODE:
        parsed = parse_result(result_row(code=code, seq=7 if code in ("ok", "replayed") else None))
        assert parsed["code"] == code and parsed["retry"] == RETRY_BY_CODE[code]
    assert parse_result(result_row(outcome="answered_human"))["outcome"] == "answered_human"
    decision = parse_decision({"result": result_row(seq=4), "invitation": todo_row(state="done")})
    assert decision["result"]["seq"] == 4 and decision["invitation"]["state"] == "done"
    assert parse_receipt({"jobId": TODO_2, "state": "checking"}) == {
        "jobId": TODO_2,
        "state": "checking",
    }
    assert parse_receipt({"jobId": TODO_2, "state": "delivered", "seq": 2})["seq"] == 2


def test_parsers_reject_every_malformed_shape():
    bad_todos = [
        todo_row(**{"unknown": 1}),
        {k: v for k, v in todo_row().items() if k != "actions"},
        todo_row(state="unknown"),
        todo_row(state="pending", actions=list(TODO_ACTIONS["later"])),
        todo_row(state="pending", actions=list(reversed(TODO_ACTIONS["pending"]))),
        todo_row(todoId="not-a-uuid"),
        todo_row(topicId="1234"),
        todo_row(revision=0),
        todo_row(expiresAtMs=-1),
        todo_row(publicSeq=0),
        todo_row(profileId=""),
        todo_row(profileId="x" * 65),
        todo_row(ownerUid=""),
    ]
    for bad in bad_todos:
        with pytest.raises(Problem):
            parse_todo(bad)
    with pytest.raises(Problem):
        parse_inbox({"invitations": []})
    with pytest.raises(Problem):
        parse_inbox({"invitations": [todo_row()], "waiting": None, "extra": 1})
    with pytest.raises(Problem):
        parse_inbox({"invitations": [todo_row(), todo_row()], "waiting": None})
    with pytest.raises(Problem):
        parse_inbox({"invitations": [], "waiting": {"uid": "owner"}})
    for bad in (
        result_row(retry="reconcile_receipt"),
        result_row(code="ok", retry="new_request_after_change"),
        result_row(seq=0),
        result_row(outcome="Bad Outcome"),
        {k: v for k, v in result_row().items() if k != "retry"},
        result_row(revision=0),
        result_row(topicId="nope"),
    ):
        with pytest.raises(Problem):
            parse_result(bad)
    with pytest.raises(Problem):
        parse_decision({"result": result_row()})
    with pytest.raises(Problem):
        parse_decision({"result": result_row(), "invitation": todo_row(), "extra": 1})
    for bad in (
        {"jobId": TODO_2, "state": "unknown"},
        {"jobId": "not-a-uuid", "state": "delivered"},
        {"jobId": TODO_2, "state": "delivered", "seq": 0},
        {"jobId": TODO_2, "state": "checking", "seq": 1},
        {"jobId": TODO_2, "state": "delivered", "extra": 1},
        {"jobId": TODO_2},
    ):
        with pytest.raises(Problem):
            parse_receipt(bad)


def test_reply_text_request_id_and_decide_fields():
    assert reply_text("  一句虚构答复  ") == "一句虚构答复"
    assert reply_text("纸" * ANSWER_LIMIT)
    for bad in ("", "   ", "a\x00b", "\ud800", "a" * (ANSWER_LIMIT + 1), "C:\\Users\\me\\x", None, 7):
        with pytest.raises(Problem):
            reply_text(bad)
    assert reply_text("纸" * 1500)  # multi-byte code points count as code points, not bytes
    rid = new_request_id()
    assert len(rid) == 33 and rid[0] == "d" and rid != new_request_id()
    fields = decide_fields(ROOM, TODO_1, rid, 2, "reply", action_payload("reply", text="答复"))
    assert fields == {
        "roomId": ROOM,
        "agentsV2": True,
        "collabV1": True,
        "inviteId": TODO_1,
        "requestId": rid,
        "expectedRevision": 2,
        "action": "reply",
        "text": "答复",
    }
    assert set(fields) == {
        "roomId",
        "agentsV2",
        "collabV1",
        "inviteId",
        "requestId",
        "expectedRevision",
        "action",
        "text",
    }
    assert "agentId" in decide_fields(ROOM, TODO_1, rid, 2, "useAgent", {"agentId": TODO_2})
    assert set(decide_fields(ROOM, TODO_1, rid, 2, "useAgent", {})) == {
        "roomId",
        "agentsV2",
        "collabV1",
        "inviteId",
        "requestId",
        "expectedRevision",
        "action",
    }
    assert set(decide_fields(ROOM, TODO_1, rid, 2, "later", {})) == {
        "roomId",
        "agentsV2",
        "collabV1",
        "inviteId",
        "requestId",
        "expectedRevision",
        "action",
    }
    for args in (
        (ROOM, TODO_1, rid, 2, "later", {"text": "x"}),
        (ROOM, TODO_1, rid, 2, "useAgent", {"text": "x"}),
        (ROOM, TODO_1, rid, 2, "reply", {}),
        (ROOM, TODO_1, "bad id", 2, "later", {}),
        (ROOM, TODO_1, rid, 0, "later", {}),
    ):
        with pytest.raises(Problem):
            decide_fields(*args)
    assert len(decision_digest(fields)) == 64
    assert staged_until(
        {"expiresAtMs": 5000}, {"expiresAtMs": 4000}, 3000
    ) == 3000
    assert staged_until({"expiresAtMs": 9000}, {"expiresAtMs": 0}, 0) == 9000


# -- B. Vault records: sealed, indexed, old rows untouched -------------------------


def test_inbox_records_are_sealed_and_old_rows_unchanged(tmp_path):
    vault = Vault(tmp_path / "sealed", xor_codec)
    with vault.group_write():
        vault.group_state("topic_binding", [*IDENT, ROOM, "a" * 24, TOPIC_A], {"tid": "t" * 36})
        vault.group_state("desktop", "binding", {"old": True})
    before = dict(
        (bytes(i), bytes(p)) for i, p in vault.db.execute("SELECT id, payload FROM group_turns")
    )
    book = InboxBook(vault, lambda: 100.0)
    secret = "虚构草稿绝不外泄"
    with vault.group_write():
        book.put_room_unlocked(IDENT, ROOM, enabled=True, label="12345678", expiresAtMs=9000000)
        book.put_todo_unlocked(IDENT, ROOM, parse_todo(todo_row(topic_id=TOPIC_A)), 100.0)
        book.put_local_unlocked(
            IDENT,
            ROOM,
            TODO_1,
            {"draft": {"text": secret, "origin": "manual", "baseRevision": 1}, "question": {"seq": 1, "text": secret}},
        )
        book.put_ledger_unlocked(
            IDENT, ROOM, new_request_id(), {"todoId": TODO_1, "action": "reply", "state": "sending", "payload": {"text": secret}}
        )
    raw = b"".join(bytes(p) for (_, p) in vault.db.execute("SELECT id, payload FROM group_turns"))
    for needle in (secret, TODO_1, "talk", "draft"):
        assert needle.encode() not in raw
    # Old records keep their exact bytes and kinds.
    after = dict(
        (bytes(i), bytes(p)) for i, p in vault.db.execute("SELECT id, payload FROM group_turns")
    )
    for key, val in before.items():
        assert after[key] == val
    assert book.room(IDENT, ROOM)["enabled"] is True
    assert book.room(["fixture", "other", "device"], ROOM)["enabled"] is False
    todo = book.todo(IDENT, ROOM, TODO_1)
    assert todo["state"] == "pending" and book.todos(IDENT, ROOM)[0]["todoId"] == TODO_1
    # group_drop removes only one sealed row and refuses to run outside a transaction.
    with pytest.raises(Problem):
        vault.group_drop("inbox_todo", [*IDENT, ROOM, TODO_1])
    with vault.group_write():
        vault.group_drop("inbox_todo", [*IDENT, ROOM, TODO_1])
    assert book.todo(IDENT, ROOM, TODO_1) is None
    assert book.room(IDENT, ROOM)["enabled"] is True
    vault.close()


# -- fixtures for the live client ------------------------------------------------


@pytest.fixture
def box(topic):
    e = topic
    api = e.api
    api.inbox = True
    e.refresh(e.g)
    e.probe(e.g)
    tid = e.new_thread()
    b = e.bind_topic(e.g, "A", TOPIC_A, tid=tid)
    e.agent = b["agentId"]
    e.rec = api.add_todo(TOPIC_A)

    def pump(client=None, n=1):
        client = client or e.g
        for _ in range(n):
            dues = [x.get("due", 0) for x in client.v2.bindings.values()]
            e.clock.t = max(e.clock.t + 0.1, client.v2.due, min(dues, default=0))
            client.tick()

    def drain(client=None, n=24):
        client = client or e.g
        for _ in range(n):
            dues = [x.get("due", 0) for x in client.v2.bindings.values()]
            e.clock.t = max(e.clock.t + 0.05, client.v2.due, min(dues, default=0))
            client.tick()
            if not client.v2.pending and not client.v2.queue:
                break
        return client

    def enable(on=True, client=None):
        client = client or e.g
        client.command("todo_enable", on=on)
        drain(client)
        if on:
            pump(client, 3)  # one collab poll records the room state before any decision
        return client.view()["inbox"]

    def inbox(view=None):
        return (view or e.g.view())["inbox"]

    def todo(view=None, index=0):
        rows = inbox(view)["todos"]
        return rows[index] if len(rows) > index else None

    e.pump, e.drain, e.enable, e.inbox, e.todo = pump, drain, enable, inbox, todo
    return e


def calls(api, op):
    return [c for c in api.calls if c["op"] == op]


def other_client(e, uid, device, secret):
    """A second device or person: own Vault, engine and client over the same double."""
    api = e.api
    api.add_device(uid, device, secret)
    fake = type(e.c)()
    vault = Vault(e.path / ("vault-" + device), e.e.store.codec)
    e.stores.append(vault)
    engine = Engine(vault, fake, e.clock)
    tea = engine.tea = Tea(vault, api, e.clock)
    tea.save(api.config(secret))
    tea.sync()
    client = GroupClient(engine, e.clock, immediate)
    return fake, client


def ledger_of(client, identity, request_id):
    return client.v2.inbox.ledger(identity, ROOM, request_id)


# -- C. disabled by default: zero traffic; enable polls strict four keys -----------


def test_v1_and_disabled_inbox_send_nothing(topic, env):
    e = topic
    e.api.inbox = True
    e.refresh(e.g)
    e.pump(e.g, 12)
    assert calls(e.api, "room_inbox") == []
    # Bound but not enabled: still zero inbox traffic on any number of rounds.
    e.probe(e.g)
    e.bind_topic(e.g, "A", TOPIC_A)
    e.clock.add(30)
    e.pump(e.g, 12)
    assert calls(e.api, "room_inbox") == []
    assert calls(e.api, "room_decide") == [] and calls(e.api, "room_receipt") == []
    view = e.g.view()
    assert view["inbox"] == {
        "enabled": False,
        "available": True,
        "state": "unknown",
        "paused": False,
        "selected": None,
        "notice": "",
        "todos": [],
    }
    # A V1 client refuses every todo operation before touching any record.
    v1 = GroupClient(env.e, env.clock, immediate)
    for op in ("todo_enable", "todo_select", "todo_save", "todo_auto", "todo_decide", "todo_reconcile"):
        with pytest.raises(Problem):
            v1.command(op, on=True, confirm=True, action="later", rev=1, text="x")


def test_enable_polls_four_keys_and_404_pauses_without_clearing(box):
    e = box
    before = len(calls(e.api, "room_inbox"))
    assert before == 0
    view = e.enable(True)
    assert view["enabled"] is True and view["available"] is True
    polls = calls(e.api, "room_inbox")
    assert polls and polls[-1] == {
        "op": "room_inbox",
        "roomId": ROOM,
        "agentsV2": True,
        "collabV1": True,
    }
    assert all(set(p) == {"op", "roomId", "agentsV2", "collabV1"} for p in polls)
    row = e.todo()
    assert row["todoId"] == e.rec["todoId"] and row["state"] == "pending"
    assert row["actions"] == list(TODO_ACTIONS["pending"])

    # Draft survives a 404 (capability off / room unknown): fail-closed, no halt, no error.
    e.g.command("todo_save", todoId=e.rec["todoId"], text="本机草稿保留")
    e.drain()
    e.api.inbox_enabled = False
    e.clock.add(6)
    e.pump(e.g, 8)
    v = e.g.view()
    assert v["inbox"]["enabled"] is True and v["inbox"]["available"] is False
    assert "待办已暂停" in v["message"]
    assert not any(b.get("halted") for b in e.g.v2.bindings.values())
    assert [t["todoId"] for t in v["inbox"]["todos"]] == [e.rec["todoId"]]
    assert v["inbox"]["todos"][0]["draft"]["text"] == "本机草稿保留"
    # Turning it back on recovers on the next poll.
    e.api.inbox_enabled = True
    e.clock.add(6)
    e.pump(e.g, 8)
    assert e.g.view()["inbox"]["available"] is True
    # Off: no more polling, private drafts cleared, the enabled flag is off.
    view = e.enable(False)
    assert view["enabled"] is False and view["todos"] == []
    count = len(calls(e.api, "room_inbox"))
    e.clock.add(30)
    e.pump(e.g, 8)
    assert len(calls(e.api, "room_inbox")) == count


# -- D. draft, reply, privacy ------------------------------------------------------


def test_manual_draft_reply_is_strict_and_private(box):
    e = box
    e.enable(True)
    draft = "虚构草稿甲：建议先做白纸样张"
    e.g.command("todo_save", todoId=e.rec["todoId"], text=draft)
    e.drain()
    row = e.todo()
    assert row["draft"]["text"] == draft and row["draft"]["origin"] == "manual"
    assert row["draft"]["edited"] is True and row["draft"]["stale"] is False
    assert row["draft"]["baseRevision"] == 1
    assert "草稿已保存（仅本机，确认后才公开）" in e.g.view()["message"]
    # Nothing private reached the wire before confirmation.
    assert draft not in str(e.api.calls)
    assert "草稿" not in str(calls(e.api, "room_decide"))
    assert calls(e.api, "room_decide") == []

    e.g.command("todo_decide", todoId=e.rec["todoId"], action="reply", rev=1, text=draft)
    e.drain()
    decides = calls(e.api, "room_decide")
    assert len(decides) == 1
    call = decides[0]
    assert set(call) == {
        "op",
        "roomId",
        "agentsV2",
        "collabV1",
        "inviteId",
        "requestId",
        "expectedRevision",
        "action",
        "text",
    }
    assert call["inviteId"] == e.rec["todoId"] and call["action"] == "reply"
    assert call["text"] == draft and call["expectedRevision"] == 1
    assert call["requestId"][0] == "d" and len(call["requestId"]) == 33
    assert e.api.todos[e.rec["todoId"]]["state"] == "done"
    view = e.g.view()
    assert "已公开发送（seq 1）" in view["message"]
    assert view["inbox"]["todos"] == []
    assert draft not in json.dumps(view, ensure_ascii=False)
    # No uid or device leaks in the view or messages.
    assert "owner" not in json.dumps(view, ensure_ascii=False)
    assert "device" not in json.dumps(view, ensure_ascii=False)


def test_local_gates_refuse_before_any_network(box):
    e = box
    e.enable(True)
    base = len(calls(e.api, "room_decide"))
    todo_id = e.rec["todoId"]
    events = e.g.v2.bindings
    # No draft / empty text.
    with pytest.raises(Problem):
        e.g.command("todo_decide", todoId=todo_id, action="reply", rev=1)
    with pytest.raises(Problem):
        e.g.command("todo_save", todoId=todo_id, text="  ")
    with pytest.raises(Problem):
        e.g.command("todo_save", todoId=todo_id, text="a\x00b")
    # Stale revision.
    e.g.command("todo_save", todoId=todo_id, text="正文")
    e.drain()
    with pytest.raises(Problem):
        e.g.command("todo_decide", todoId=todo_id, action="reply", rev=2)
    # Unknown action and unknown todo.
    with pytest.raises(Problem):
        e.g.command("todo_decide", todoId=todo_id, action="unknown", rev=1)
    with pytest.raises(Problem):
        e.g.command("todo_decide", todoId=TODO_2, action="later", rev=1)
    # later must not carry text or agentId.
    with pytest.raises(Problem):
        e.g.command("todo_decide", todoId=todo_id, action="later", rev=1, text="x")
    # Paused room: the poll records paused, then every new decision is refused.
    e.api.room["state"] = "paused"
    e.clock.add(6)
    e.pump(e.g, 8)
    assert e.g.view()["inbox"]["paused"] is True
    with pytest.raises(Problem):
        e.g.command("todo_decide", todoId=todo_id, action="later", rev=1)
    # Offline binding (#38): AI entries stay refused, manual later/reply remain allowed.
    e.api.room["state"] = "active"
    e.clock.add(6)
    e.pump(e.g, 8)
    e.api.agents[e.agent]["availability"] = "offline"
    e.clock.add(16)
    e.pump(e.g, 8)
    assert e.g.view()["availability"] == "offline"
    with pytest.raises(Problem):
        e.g.command("todo_decide", todoId=todo_id, action="useAgent", rev=1)
    assert len(calls(e.api, "room_decide")) == base
    assert e.todo()["draft"]["text"] == "正文"
    e.g.command("todo_decide", todoId=todo_id, action="later", rev=1)
    e.drain()
    offline_calls = calls(e.api, "room_decide")
    assert len(offline_calls) == base + 1
    sent = offline_calls[-1]
    assert set(sent) == {
        "op",
        "roomId",
        "agentsV2",
        "collabV1",
        "inviteId",
        "requestId",
        "expectedRevision",
        "action",
    }
    assert sent["action"] == "later" and sent["inviteId"] == todo_id
    assert "text" not in sent and "agentId" not in sent
    assert e.api.todos[todo_id]["state"] == "later"
    assert events  # bindings stay intact


# -- E. unknown receipt: same request id, byte-identical replay, single public answer --


def test_reply_lost_response_replays_same_request_id_once(box):
    e = box
    e.enable(True)
    todo_id = e.rec["todoId"]
    e.g.command("todo_save", todoId=todo_id, text="同一答复")
    e.drain()
    e.api.lose_decide = True
    e.g.command("todo_decide", todoId=todo_id, action="reply", rev=1, text="同一答复")
    e.g.tick()
    e.g.tick()
    view = e.g.view()
    assert "提交结果未确认" in view["message"]
    first = calls(e.api, "room_decide")
    assert len(first) == 1
    # While unknown, any new intent for this todo is refused.
    with pytest.raises(Problem):
        e.g.command("todo_decide", todoId=todo_id, action="later", rev=1)
    # Replay uses the exact same requestId and payload after the backoff.
    e.clock.add(6)
    e.pump(e.g, 6)
    calls_now = calls(e.api, "room_decide")
    assert len(calls_now) >= 2
    assert {c["requestId"] for c in calls_now} == {first[0]["requestId"]}
    assert all(json.dumps(c, sort_keys=True) == json.dumps(first[0], sort_keys=True) for c in calls_now)
    assert len(e.api.decisions) == 1
    view = e.g.view()
    assert "原提交已送达，未重复发送" in view["message"]
    assert e.api.todos[todo_id]["state"] == "done"
    # Settled: nothing more is sent.
    count = len(calls(e.api, "room_decide"))
    e.clock.add(30)
    e.pump(e.g, 6)
    assert len(calls(e.api, "room_decide")) == count
    assert list(e.api.job_seqs.values()).count(1) == 1


def test_reconcile_command_replays_pending_ledger_immediately(box):
    e = box
    e.enable(True)
    todo_id = e.rec["todoId"]
    e.g.command("todo_save", todoId=todo_id, text="核对答复")
    e.drain()
    e.api.lose_decide = True
    e.g.command("todo_decide", todoId=todo_id, action="reply", rev=1, text="核对答复")
    e.g.tick()
    e.g.tick()
    first = calls(e.api, "room_decide")[-1]
    e.g.command("todo_reconcile", todoId=todo_id)
    e.drain()
    last = calls(e.api, "room_decide")[-1]
    assert last == first
    assert "原提交已送达，未重复发送" in e.g.view()["message"]


# -- F. later / stage / append material / stale draft -----------------------------


def test_later_keeps_draft_bounded_and_new_material_marks_stale(box):
    e = box
    e.enable(True)
    todo_id = e.rec["todoId"]
    e.g.command("todo_save", todoId=todo_id, text="暂存草稿")
    e.drain()
    e.g.command("todo_decide", todoId=todo_id, action="later", rev=1)
    e.drain()
    assert e.api.todos[todo_id]["state"] == "later"
    row = e.todo()
    assert e.api.todos[todo_id]["state"] == "later" and row["state"] == "later"
    assert row["actions"] == list(TODO_ACTIONS["later"])
    assert row["draft"]["text"] == "暂存草稿"
    limit = min(e.api.todos[todo_id]["expiresAtMs"], e.api.room["expiresAtMs"])
    assert 0 < row["stagedUntilMs"] <= limit
    assert "已暂缓" in e.g.view()["message"]

    # A new job for this topic carries an added requirement (seq 2): draft stays, marked stale.
    job = make_job(e.api, e.agent, text="补充要求", collab=True)
    job["events"].append({"seq": 2, "actor": "B", "text": "追加：写清纸张厚度"})
    e.wait_phase(e.g, "confirm", job["jobId"])
    row = e.todo()
    assert row["draft"]["text"] == "暂存草稿"
    # The draft was saved before any material existed, so both seqs are unseen: sorted, no gaps.
    assert row["stale"] is True and row["missing"] == [1, 2]
    # Material is kept in order (no publicSeq yet, so the original question is not cached).
    local = e.g.v2.inbox.local(IDENT, ROOM, todo_id)
    assert [m["seq"] for m in local["material"]] == [1, 2]
    assert [m["text"] for m in local["material"]] == ["补充要求", "追加：写清纸张厚度"]
    assert row["question"] is None
    assert "草稿未含最新追加/替换（seq 1、2）" in e.g.view()["message"]
    # Nothing was submitted automatically by the arriving material.
    assert [c["action"] for c in calls(e.api, "room_decide")] == ["later"]
    assert e.api.results(e.agent) == []
    # Re-saving the draft accepts the new version and clears stale.
    e.g.command("todo_save", todoId=todo_id, text="暂存草稿（补充厚度）")
    e.drain()
    row = e.todo()
    assert row["stale"] is False and row["missing"] == []
    assert row["draft"]["text"] == "暂存草稿（补充厚度）"


# -- G. decline / withdraw clear drafts and auto permission ------------------------


def test_decline_clears_draft_and_one_shot_auto(box):
    e = box
    e.enable(True)
    todo_id = e.rec["todoId"]
    e.g.command("todo_save", todoId=todo_id, text="将被拒发")
    e.drain()
    e.g.command("todo_auto", todoId=todo_id, on=True, confirm=True)
    assert e.todo()["autoOnce"] is True
    assert e.g.view()["mode"] == "review" and e.todo()["target"] == "self"
    e.g.command("todo_decide", todoId=todo_id, action="decline", rev=1)
    e.drain()
    assert e.api.todos[todo_id]["state"] == "declined"
    row = e.todo()
    assert row["state"] == "declined" and row["draft"] is None and row["autoOnce"] is False
    assert "已拒发，草稿已清除" in e.g.view()["message"]
    # Terminal state: nothing further can be decided or auto-enabled.
    with pytest.raises(Problem):
        e.g.command("todo_decide", todoId=todo_id, action="later", rev=row["revision"])
    with pytest.raises(Problem):
        e.g.command("todo_auto", todoId=todo_id, on=True, confirm=True)
    # One-shot auto requires explicit confirm.
    other = e.api.add_todo(TOPIC_A)
    e.clock.add(6)
    e.pump(e.g, 6)
    with pytest.raises(Problem):
        e.g.command("todo_auto", todoId=other["todoId"], on=True)
    assert e.todo(index=1) is None or e.todo(index=1)["autoOnce"] is False
    assert [c["action"] for c in calls(e.api, "room_decide")] == ["decline"]


def test_withdraw_and_second_todo_stay_independent(box):
    e = box
    e.enable(True)
    other = e.api.add_todo(TOPIC_B)
    for _ in range(6):
        e.clock.add(6)
        e.pump(e.g, 2)
    rows = e.g.view()["inbox"]["todos"]
    assert {r["todoId"] for r in rows} == {e.rec["todoId"], other["todoId"]}
    first = next(r for r in rows if r["todoId"] == e.rec["todoId"])
    second = next(r for r in rows if r["todoId"] == other["todoId"])
    assert first["topicShort"] and second["topicShort"]
    assert e.api.todos[e.rec["todoId"]]["topicId"] != e.api.todos[other["todoId"]]["topicId"]
    assert first["todoId"] != second["todoId"]
    e.g.command("todo_save", todoId=e.rec["todoId"], text="甲稿")
    e.g.command("todo_save", todoId=other["todoId"], text="乙稿")
    e.drain()
    assert e.todo(index=0)["draft"]["text"] == "甲稿"
    assert e.todo(index=1)["draft"]["text"] == "乙稿"
    # Draft of one todo never leaks into the other's command or the wire.
    e.g.command("todo_decide", todoId=other["todoId"], action="withdraw", rev=1)
    e.drain()
    decide = calls(e.api, "room_decide")[-1]
    assert decide["inviteId"] == other["todoId"] and "甲稿" not in str(decide)
    assert "text" not in decide and "agentId" not in decide
    assert e.api.todos[other["todoId"]]["state"] == "withdrawn"
    row_a = e.todo(index=0)
    row_b = e.todo(index=1)
    a = next(r for r in (row_a, row_b) if r["todoId"] == e.rec["todoId"])
    b = next(r for r in (row_a, row_b) if r["todoId"] == other["todoId"])
    assert b["state"] == "withdrawn" and b["draft"] is None
    assert a["draft"]["text"] == "甲稿" and a["state"] == "pending"
    # The surviving todo can still be decided afterwards.
    e.g.command("todo_decide", todoId=e.rec["todoId"], action="reply", rev=1, text="甲稿")
    e.drain()
    assert e.api.todos[e.rec["todoId"]]["state"] == "done"
    assert "已公开发送" in e.g.view()["message"]


# -- H. restart and cleanup ---------------------------------------------------------


def test_restart_restores_drafts_and_drops_one_shot_auto(box):
    e = box
    e.enable(True)
    todo_id = e.rec["todoId"]
    e.g.command("todo_save", todoId=todo_id, text="重启前草稿")
    e.drain()
    e.g.command("todo_auto", todoId=todo_id, on=True, confirm=True)
    assert e.todo()["autoOnce"] is True
    # A fresh client on the same Vault: drafts and enable flag come back, auto does not.
    g2 = GroupClient(e.e, e.clock, immediate)
    e.g = g2
    view = g2.view()
    assert view["inbox"]["enabled"] is True
    row = view["inbox"]["todos"][0]
    assert row["todoId"] == todo_id and row["draft"]["text"] == "重启前草稿"
    assert row["autoOnce"] is False
    e.drain()
    assert calls(e.api, "room_inbox")[-1]["op"] == "room_inbox"
    # Unbinding clears private drafts of that binding's room.
    g2.command("unbind", agentId=e.agent, key=view["selected"])
    e.drain()
    v = g2.view()
    assert v["inbox"]["enabled"] is False and v["inbox"]["todos"] == []


def test_private_draft_never_appears_in_calls_view_or_errors(box):
    e = box
    e.enable(True)
    todo_id = e.rec["todoId"]
    secret = "私有草稿：只在本机保存的虚构句子"
    e.g.command("todo_save", todoId=todo_id, text=secret)
    e.drain()
    e.g.command("todo_decide", todoId=todo_id, action="later", rev=1)
    e.drain()
    view = e.g.view()
    blob = json.dumps(view, ensure_ascii=False)
    # The draft is shown to its owner on screen only; it never reaches the wire or messages.
    assert view["inbox"]["todos"][0]["draft"]["text"] == secret
    assert secret not in str(e.api.calls)
    assert secret not in e.g.view()["message"]
    # A refused decision never echoes the draft text in the error message.
    try:
        e.g.command("todo_decide", todoId=todo_id, action="reply", rev=99, text=secret)
        raise AssertionError("expected refusal")
    except Problem as exc:
        assert secret not in str(exc)
    # The todo block shows short codes only: no tid, full topic UUID, uid or device id.
    tid = next(iter(e.g.v2.bindings.values()))["tid"]
    inbox_blob = json.dumps(view["inbox"], ensure_ascii=False)
    for token in (tid, "owner", "device"):
        assert token not in inbox_blob
    assert view["inbox"]["todos"][0]["topicShort"] == TOPIC_A[:8]
    assert "topicId" not in view["inbox"]["todos"][0]
    for call in calls(e.api, "room_decide") + calls(e.api, "room_inbox"):
        assert secret not in str(call)
        assert not any(k in call for k in ("draft", "tid", "threadId", "runTid"))


# -- I. AI path: useAgent, job linking, room_result + room_receipt ----------------


def test_use_agent_links_unique_job_and_receipt_delivers(box):
    e = box
    e.enable(True)
    todo_id = e.rec["todoId"]
    e.g.command("todo_decide", todoId=todo_id, action="useAgent", rev=1)
    e.drain()
    decide = calls(e.api, "room_decide")[-1]
    assert decide["action"] == "useAgent" and "text" not in decide
    assert "agentId" not in decide  # single eligible binding: never chosen locally
    assert e.api.todos[todo_id]["state"] == "accepted"
    row = e.todo()
    assert row["state"] == "accepted" and row["phase"] == "submitted"
    assert row["draft"] is None and row["target"] == "agent"
    assert "已交由本机 Agent 代答" in e.g.view()["message"]

    # The public request for the same topic arrives; the job links to the unique todo.
    job = make_job(e.api, e.agent, text="公开提问", collab=True)
    e.wait_phase(e.g, "confirm", job["jobId"])
    e.g.command("accept", jid=job["jobId"], agentId=e.agent)
    e.pump(e.g, 6)
    e.wait_phase(e.g, "preview", job["jobId"])
    e.g.command("accept", jid=job["jobId"], agentId=e.agent, text="AI 草稿正文")
    for _ in range(30):
        e.pump(e.g, 1)
        if e.api.results(e.agent):
            break
    results = e.api.results(e.agent)
    assert len(results) == 1, e.g.view()["message"]
    assert results[0]["jobId"] == job["jobId"] and results[0]["text"] == "AI 草稿正文"
    # Receipt checking: no resend, job kept.
    e.api.receipts[job["jobId"]] = "checking"
    e.clock.add(6)
    e.pump(e.g, 8)
    receipts = calls(e.api, "room_receipt")
    assert receipts and receipts[-1] == {
        "op": "room_receipt",
        "roomId": ROOM,
        "agentsV2": True,
        "collabV1": True,
        "jobId": job["jobId"],
    }
    assert len(e.api.results(e.agent)) == 1
    e.clock.add(6)
    e.pump(e.g, 8)
    assert len(e.api.results(e.agent)) == 1
    # Delivered: only this todo is removed, its draft is gone and the job closes.
    e.api.receipts[job["jobId"]] = "delivered"
    e.clock.add(6)
    e.pump(e.g, 8)
    assert "已送达（seq" in e.g.view()["message"]
    assert e.todo() is None
    assert len(e.api.results(e.agent)) == 1


def test_receipt_unsubmitted_resends_original_result_once(box):
    e = box
    e.enable(True)
    todo_id = e.rec["todoId"]
    e.g.command("todo_decide", todoId=todo_id, action="useAgent", rev=1)
    e.drain()
    job = make_job(e.api, e.agent, text="公开提问", collab=True)
    e.wait_phase(e.g, "confirm", job["jobId"])
    e.g.command("accept", jid=job["jobId"], agentId=e.agent)
    e.pump(e.g, 6)
    e.wait_phase(e.g, "preview", job["jobId"])
    e.g.command("accept", jid=job["jobId"], agentId=e.agent, text="AI 草稿正文")
    for _ in range(30):
        e.pump(e.g, 1)
        if e.api.results(e.agent):
            break
    assert len(e.api.results(e.agent)) == 1, e.g.view()["message"]
    # The server answers the first receipt with unsubmitted: resend the identical payload once.
    e.api.receipts[job["jobId"]] = "unsubmitted"
    e.clock.add(6)
    e.pump(e.g, 8)
    results = e.api.results(e.agent)
    assert len(results) == 2
    assert results[1] == results[0]
    assert results[1]["jobId"] == job["jobId"] and results[1]["text"] == "AI 草稿正文"
    # Checking afterwards never resends again.
    e.api.receipts[job["jobId"]] = "checking"
    e.clock.add(40)
    e.pump(e.g, 12)
    assert len(e.api.results(e.agent)) == 2


def test_receipt_invalid_halts_and_clears_draft(box):
    e = box
    e.enable(True)
    todo_id = e.rec["todoId"]
    e.g.command("todo_decide", todoId=todo_id, action="useAgent", rev=1)
    e.drain()
    job = make_job(e.api, e.agent, text="公开提问", collab=True)
    e.wait_phase(e.g, "confirm", job["jobId"])
    e.g.command("accept", jid=job["jobId"], agentId=e.agent)
    e.pump(e.g, 6)
    e.wait_phase(e.g, "preview", job["jobId"])
    e.g.command("accept", jid=job["jobId"], agentId=e.agent, text="AI 草稿正文")
    e.pump(e.g, 8)
    e.api.receipts[job["jobId"]] = "invalid"
    e.clock.add(6)
    e.pump(e.g, 8)
    assert "原回执已失效，请核对公开记录" in e.g.view()["message"]
    assert len(e.api.results(e.agent)) == 1
    assert any(b.get("halted") for b in e.g.v2.bindings.values())
    row = e.todo()
    assert row is None or row["draft"] is None


def test_receipt_lost_result_response_stays_unknown_until_checked(box):
    e = box
    e.enable(True)
    todo_id = e.rec["todoId"]
    e.g.command("todo_decide", todoId=todo_id, action="useAgent", rev=1)
    e.drain()
    job = make_job(e.api, e.agent, text="公开提问", collab=True)
    e.wait_phase(e.g, "confirm", job["jobId"])
    e.g.command("accept", jid=job["jobId"], agentId=e.agent)
    e.pump(e.g, 6)
    e.wait_phase(e.g, "preview", job["jobId"])
    e.api.receipts[job["jobId"]] = "checking"
    e.api.lost = True
    e.g.command("accept", jid=job["jobId"], agentId=e.agent, text="AI 草稿正文")
    e.pump(e.g, 4)
    e.clock.add(6)
    e.pump(e.g, 12)
    assert "待送达或回执不明" in e.g.view()["message"]
    assert calls(e.api, "room_receipt")
    assert len(e.api.results(e.agent)) == 1  # never blind-resent while checking
    e.api.receipts[job["jobId"]] = "delivered"
    e.clock.add(6)
    e.pump(e.g, 10)
    assert "已送达（seq" in e.g.view()["message"]
    assert len(e.api.results(e.agent)) == 1


# -- J. result codes, protocol anomalies and manual reconciliation ------------------

PUBLIC_HINT = "提交响应与本地记录不一致，已停止重发，请核对公开记录"


def test_stale_revision_marks_draft_stale_and_new_request_succeeds(box):
    e = box
    e.enable(True)
    todo_id = e.rec["todoId"]
    e.g.command("todo_save", todoId=todo_id, text="旧版草稿")
    e.drain()
    # The requirement moved on (revision 2) before this device polled it.
    e.api.todos[todo_id]["revision"] = 2
    e.g.command("todo_decide", todoId=todo_id, action="reply", rev=1, text="旧版草稿")
    e.drain()
    first = calls(e.api, "room_decide")[-1]
    assert first["expectedRevision"] == 1
    assert e.api.todos[todo_id]["state"] == "pending"  # nothing was executed
    ledger = ledger_of(e.g, IDENT, first["requestId"])
    assert ledger["state"] == "settled" and ledger["resultCode"] == "stale_revision"
    assert ledger.get("payload") is None
    assert "要求已变化，请核对后重新确认" in e.g.view()["message"]
    row = e.todo()
    assert row["revision"] == 2 and row["stale"] is True
    assert row["draft"]["text"] == "旧版草稿"
    # The old request id is spent: the snapshot rejects the old revision locally, zero network.
    count = len(calls(e.api, "room_decide"))
    with pytest.raises(Problem):
        e.g.command("todo_decide", todoId=todo_id, action="reply", rev=1, text="旧版草稿")
    assert len(calls(e.api, "room_decide")) == count
    # Re-saving accepts the new revision; the next confirmation uses a new id and revision.
    e.g.command("todo_save", todoId=todo_id, text="新版草稿")
    e.drain()
    row = e.todo()
    assert row["stale"] is False and row["draft"]["baseRevision"] == 2
    e.g.command("todo_decide", todoId=todo_id, action="reply", rev=2, text="新版草稿")
    e.drain()
    again = calls(e.api, "room_decide")
    assert len(again) == count + 1
    assert again[-1]["requestId"] != first["requestId"]
    assert again[-1]["expectedRevision"] == 2 and again[-1]["text"] == "新版草稿"
    assert e.api.todos[todo_id]["state"] == "done"
    assert "已公开发送（seq" in e.g.view()["message"]
    assert len(e.api.decisions) == 1


@pytest.mark.parametrize(
    "code,message",
    [
        ("denied", "服务端不允许该待办操作，请核对当前状态"),
        ("closed", "房间已暂停或已关闭，待办未提交成功"),
        ("expired", "待办已过期，未提交成功"),
    ],
)
def test_refused_codes_clear_draft_and_never_retry(box, code, message):
    e = box
    e.enable(True)
    todo_id = e.rec["todoId"]
    e.g.command("todo_save", todoId=todo_id, text="将被服务端拒绝的草稿")
    e.drain()
    e.g.command("todo_auto", todoId=todo_id, on=True, confirm=True)
    assert e.todo()["autoOnce"] is True
    e.api.force_code = code
    e.g.command("todo_decide", todoId=todo_id, action="reply", rev=1, text="将被服务端拒绝的草稿")
    e.drain()
    decide = calls(e.api, "room_decide")[-1]
    ledger = ledger_of(e.g, IDENT, decide["requestId"])
    assert ledger["state"] == "settled" and ledger["resultCode"] == code
    assert ledger.get("payload") is None
    assert message in e.g.view()["message"]
    row = e.todo()
    assert row is not None and row["draft"] is None and row["autoOnce"] is False
    assert row["phase"] == "rejected"
    # A definite refusal is never retried and never replayed under a new id.
    count = len(calls(e.api, "room_decide"))
    e.clock.add(30)
    e.pump(e.g, 10)
    assert len(calls(e.api, "room_decide")) == count
    assert {c["requestId"] for c in calls(e.api, "room_decide")} == {decide["requestId"]}
    assert e.api.todos[todo_id]["state"] == "pending"


def test_conflict_settles_without_resend_or_second_request_id(box):
    e = box
    e.enable(True)
    todo_id = e.rec["todoId"]
    e.api.force_code = "conflict"
    e.g.command("todo_decide", todoId=todo_id, action="later", rev=1)
    e.drain()
    decide = calls(e.api, "room_decide")[-1]
    ledger = ledger_of(e.g, IDENT, decide["requestId"])
    assert ledger["state"] == "settled" and ledger["resultCode"] == "conflict"
    assert ledger.get("payload") is None
    assert "同一提交编号内容不一致，请核对公开记录后处理" in e.g.view()["message"]
    assert e.api.todos[todo_id]["state"] == "pending"
    e.clock.add(30)
    e.pump(e.g, 10)
    # Neither replayed nor replaced by a fresh id.
    assert calls(e.api, "room_decide") == [decide]
    assert e.api.decisions == {}


def test_mismatched_decision_result_stays_unknown_and_never_resends(box):
    e = box
    e.enable(True)
    todo_id = e.rec["todoId"]
    e.g.command("todo_save", todoId=todo_id, text="同一答复")
    e.drain()
    # The server applied the reply but names another topic: a cross-check failure.
    e.api.tamper = lambda p: {**p, "result": {**p["result"], "topicId": TOPIC_B}}
    e.g.command("todo_decide", todoId=todo_id, action="reply", rev=1, text="同一答复")
    e.drain()
    first = calls(e.api, "room_decide")
    assert len(first) == 1
    assert PUBLIC_HINT in e.g.view()["message"]
    ledger = ledger_of(e.g, IDENT, first[0]["requestId"])
    assert ledger["state"] == "unknown" and ledger.get("payload") == {"text": "同一答复"}
    # The retry paces at RECEIPT_INTERVAL and reuses the exact same request id and payload.
    e.clock.add(6)
    e.pump(e.g, 4)
    again = calls(e.api, "room_decide")
    assert len(again) == 2 and again[1] == again[0]
    assert len(e.api.decisions) == 1
    # The anomaly clears: reconciliation confirms the original submission, no second answer.
    e.api.tamper = None
    e.g.command("todo_reconcile", todoId=todo_id)
    e.drain()
    assert "原提交已送达，未重复发送（seq 1）" in e.g.view()["message"]
    assert len(e.api.decisions) == 1
    assert ledger_of(e.g, IDENT, first[0]["requestId"])["state"] == "settled"


def test_malformed_decision_response_stays_unknown_not_rejected(box):
    e = box
    e.enable(True)
    todo_id = e.rec["todoId"]
    e.g.command("todo_save", todoId=todo_id, text="协议漂移答复")
    e.drain()
    # The reply commits on the server, then the answer drifts from the frozen contract.
    e.api.tamper = lambda p: {**p, "invitation": {**p["invitation"], "drifted": True}}
    e.g.command("todo_decide", todoId=todo_id, action="reply", rev=1, text="协议漂移答复")
    e.drain()
    decides = calls(e.api, "room_decide")
    assert len(decides) == 1
    ledger = ledger_of(e.g, IDENT, decides[0]["requestId"])
    # A response that cannot be parsed is never settled as a refusal: it stays reconcilable.
    assert ledger["state"] == "unknown" and ledger.get("resultCode") is None
    assert ledger.get("payload") == {"text": "协议漂移答复"}
    view = e.g.view()
    assert PUBLIC_HINT in view["message"]
    assert "待办格式错误" not in view["message"]
    # While the outcome is unknown a new intent (and new request id) is refused locally.
    with pytest.raises(Problem):
        e.g.command("todo_decide", todoId=todo_id, action="later", rev=1)
    assert len(calls(e.api, "room_decide")) == 1
    # The replay after the interval is byte-identical: one public answer only.
    e.clock.add(6)
    e.pump(e.g, 4)
    again = calls(e.api, "room_decide")
    assert len(again) == 2 and again[1] == again[0]
    assert e.api.todos[todo_id]["state"] == "done" and len(e.api.decisions) == 1
    # Drift ends: the original key confirms delivery instead of publishing again.
    e.api.tamper = None
    e.g.command("todo_reconcile", todoId=todo_id)
    e.drain()
    assert "原提交已送达，未重复发送（seq 1）" in e.g.view()["message"]
    assert len(e.api.decisions) == 1


@pytest.mark.parametrize("envelope_error", ["茶室返回格式错误", "茶室返回内容过长"])
def test_envelope_problem_after_commit_stays_unknown_and_never_resends(box, envelope_error):
    e = box
    e.enable(True)
    todo_id = e.rec["todoId"]
    draft = "信封层异常答复"
    e.g.command("todo_save", todoId=todo_id, text=draft)
    e.drain()
    api = e.api
    real_post = api.post

    def post(path, secret, body):
        out = real_post(path, secret, body)
        if body.get("op") == "room_decide":
            # 200 answer after the server already applied the decision; the envelope layer
            # (tea.API.post) then rejects the body before the client can parse it.
            raise Problem(envelope_error)
        return out

    api.post = post
    e.g.command("todo_decide", todoId=todo_id, action="reply", rev=1, text=draft)
    e.drain()
    decides = calls(api, "room_decide")
    assert len(decides) == 1
    ledger = ledger_of(e.g, IDENT, decides[0]["requestId"])
    # A response lost at the envelope layer is never a definite refusal: keep it reconcilable.
    assert ledger["state"] == "unknown" and ledger.get("resultCode") is None
    assert ledger.get("payload") == {"text": draft}
    view = e.g.view()
    assert PUBLIC_HINT in view["message"]
    assert envelope_error not in view["message"]
    assert e.api.todos[todo_id]["state"] == "done" and len(e.api.decisions) == 1
    # While unknown, a new intent (and a fresh request id) is refused before any network call.
    with pytest.raises(Problem):
        e.g.command("todo_decide", todoId=todo_id, action="later", rev=1)
    assert len(calls(api, "room_decide")) == 1
    # The paced replay reuses the exact same request id and payload: still one public answer.
    e.clock.add(6)
    e.pump(e.g, 4)
    again = calls(api, "room_decide")
    assert len(again) == 2 and again[1] == again[0]
    assert {c["requestId"] for c in again} == {decides[0]["requestId"]}
    assert len(e.api.decisions) == 1
    # Envelope restored: reconciliation confirms the original delivery, no second publication.
    api.post = real_post
    e.g.command("todo_reconcile", todoId=todo_id)
    e.drain()
    assert "原提交已送达，未重复发送（seq 1）" in e.g.view()["message"]
    assert len(e.api.decisions) == 1
    assert ledger_of(e.g, IDENT, decides[0]["requestId"])["state"] == "settled"


@pytest.mark.parametrize(
    "refusal",
    [
        "茶室请求被拒绝",
        "茶室拒绝了本次操作，请核对人员及设备权限",
        "请核对本机时间和邀请有效期",
        "请先连接星环茶室",
    ],
)
def test_transport_refusal_still_settles_rejected_without_replay(box, refusal):
    e = box
    e.enable(True)
    todo_id = e.rec["todoId"]
    e.g.command("todo_save", todoId=todo_id, text="被明确拒绝的提交")
    e.drain()
    api = e.api
    real_post = api.post

    def post(path, secret, body):
        if body.get("op") == "room_decide":
            # The request reached the transport and was answered with a fixed refusal before
            # the server acted on it, so the double records the call and executes nothing.
            api.calls.append(body)
            raise Problem(refusal)
        return real_post(path, secret, body)

    api.post = post
    e.g.command("todo_decide", todoId=todo_id, action="reply", rev=1, text="被明确拒绝的提交")
    e.drain()
    api.post = real_post
    decides = calls(api, "room_decide")
    assert len(decides) == 1
    ledger = ledger_of(e.g, IDENT, decides[0]["requestId"])
    # A fixed transport refusal proves the server did not execute it: settle, drop the payload.
    assert ledger["state"] == "settled" and ledger["resultCode"] == "rejected"
    assert ledger.get("payload") is None
    assert refusal in e.g.view()["message"]
    assert PUBLIC_HINT not in e.g.view()["message"]
    assert e.api.todos[todo_id]["state"] == "pending"
    # Never replayed under the same or a fresh request id.
    e.clock.add(30)
    e.pump(e.g, 10)
    assert calls(api, "room_decide") == decides


def test_decide_gone_settles_unavailable_and_never_replays(box):
    e = box
    e.enable(True)
    todo_id = e.rec["todoId"]
    e.g.command("todo_save", todoId=todo_id, text="待办已消失时提交")
    e.drain()
    del e.api.todos[todo_id]
    e.g.command("todo_decide", todoId=todo_id, action="reply", rev=1, text="待办已消失时提交")
    e.drain()
    decide = calls(e.api, "room_decide")[-1]
    ledger = ledger_of(e.g, IDENT, decide["requestId"])
    assert ledger["state"] == "settled" and ledger["resultCode"] == "unavailable"
    assert ledger.get("payload") is None
    assert "服务端未找到该待办或待办能力未开启" in e.g.view()["message"]
    count = len(calls(e.api, "room_decide"))
    e.clock.add(30)
    e.pump(e.g, 10)
    assert len(calls(e.api, "room_decide")) == count
    assert e.todo() is None


def test_restart_replays_unknown_ledger_with_same_request_id(box):
    e = box
    e.enable(True)
    todo_id = e.rec["todoId"]
    e.g.command("todo_save", todoId=todo_id, text="重启后核对")
    e.drain()
    e.api.lose_decide = True
    e.g.command("todo_decide", todoId=todo_id, action="reply", rev=1, text="重启后核对")
    e.g.tick()
    e.g.tick()
    first = calls(e.api, "room_decide")[0]
    assert ledger_of(e.g, IDENT, first["requestId"])["state"] == "unknown"
    g2 = GroupClient(e.e, e.clock, immediate)
    e.g = g2
    for _ in range(20):
        e.clock.add(1)
        e.pump(g2, 2)
        if len(calls(e.api, "room_decide")) > 1:
            break
    again = calls(e.api, "room_decide")
    assert len(again) >= 2 and {c["requestId"] for c in again} == {first["requestId"]}
    assert all(c == first for c in again)
    assert len(e.api.decisions) == 1
    assert "原提交已送达，未重复发送" in g2.view()["message"]


def test_disable_keeps_pending_ledgers_and_stops_replaying(box):
    e = box
    e.enable(True)
    todo_id = e.rec["todoId"]
    e.g.command("todo_save", todoId=todo_id, text="待核对答复")
    e.drain()
    e.api.lose_decide = True
    e.g.command("todo_decide", todoId=todo_id, action="reply", rev=1, text="待核对答复")
    e.g.tick()
    e.g.tick()
    rid = calls(e.api, "room_decide")[-1]["requestId"]
    assert ledger_of(e.g, IDENT, rid)["state"] == "unknown"
    # Off: stop polling and replay, keep the submitted key for reconciliation.
    e.g.command("todo_enable", on=False)
    e.drain()
    kept = ledger_of(e.g, IDENT, rid)
    assert kept is not None and kept["state"] == "unknown"
    assert kept.get("payload") == {"text": "待核对答复"}
    count = len(calls(e.api, "room_decide"))
    e.clock.add(30)
    e.pump(e.g, 10)
    assert len(calls(e.api, "room_decide")) == count
    assert e.g.view()["inbox"]["enabled"] is False
    # On again: the stored key is replayed verbatim and confirms the original submission.
    e.enable(True)
    again = calls(e.api, "room_decide")
    assert len(again) > count and {c["requestId"] for c in again} == {rid}
    assert again[-1] == again[0]
    assert "原提交已送达，未重复发送" in e.g.view()["message"]
    assert len(e.api.decisions) == 1


def test_disable_drops_queued_decision_instead_of_sending(box):
    e = box
    e.enable(True)
    todo_id = e.rec["todoId"]
    e.g.command("todo_save", todoId=todo_id, text="关闭前一刻的草稿")
    e.drain()
    before = len(calls(e.api, "room_decide"))
    e.g.command("todo_decide", todoId=todo_id, action="reply", rev=1, text="关闭前一刻的草稿")
    e.g.command("todo_enable", on=False)  # same tick window, before the queue drains
    e.clock.add(1)
    e.pump(e.g, 8)
    assert len(calls(e.api, "room_decide")) == before
    assert e.api.todos[todo_id]["state"] == "pending"
    assert e.api.decisions == {}
    # Nothing was lost: turning it back on replays the sealed submission under its own id.
    e.enable(True)
    again = calls(e.api, "room_decide")
    assert len(again) == before + 1 and again[-1]["text"] == "关闭前一刻的草稿"
    assert e.api.todos[todo_id]["state"] == "done"


def test_staged_draft_expires_with_the_todo_and_says_so(box):
    e = box
    e.enable(True)
    todo_id = e.rec["todoId"]
    limit_ms = (int(e.clock.t) + 60) * 1000
    e.api.todos[todo_id]["expiresAtMs"] = limit_ms
    e.clock.add(6)
    for _ in range(12):
        e.pump(e.g, 1)
        if e.todo()["expiresAtMs"] == limit_ms:
            break
    assert e.todo()["expiresAtMs"] == limit_ms
    e.g.command("todo_save", todoId=todo_id, text="即将过期的暂存")
    e.drain()
    row = e.todo()
    assert row["draft"]["text"] == "即将过期的暂存"
    assert row["stagedUntilMs"] == limit_ms
    # Past that moment the draft is cleared on the next poll and the user is told.
    e.clock.t = limit_ms / 1000 + 1
    for _ in range(12):
        e.pump(e.g, 1)
        if e.todo()["draft"] is None:
            break
    row = e.todo()
    assert row is not None and row["draft"] is None
    assert "暂存已过期，请重新生成" in e.g.view()["message"]
    with pytest.raises(Problem):
        e.g.command("todo_decide", todoId=todo_id, action="reply", rev=1, text="即将过期的暂存")
    assert calls(e.api, "room_decide") == []


# -- K. pause / interrupt around the AI path (AC1) ---------------------------------


def test_pause_at_confirm_sends_nothing_and_keeps_state(box):
    e = box
    e.enable(True)
    todo_id = e.rec["todoId"]
    e.g.command("todo_decide", todoId=todo_id, action="useAgent", rev=1)
    e.drain()
    job = make_job(e.api, e.agent, text="公开提问", collab=True)
    e.wait_phase(e.g, "confirm", job["jobId"])
    before = calls(e.api, "room_decide")
    e.api.pause()
    e.clock.add(6)
    e.pump(e.g, 10)
    view = e.g.view()
    assert view["inbox"]["paused"] is True
    assert "暂停" in view["inbox"]["notice"]
    assert calls(e.api, "room_decide") == before  # zero new submissions
    assert e.api.results(e.agent) == []
    assert e.c.sent == []  # the turn never ran
    assert e.api.todos[todo_id]["state"] == "accepted"
    row = e.todo()
    assert row is not None and row["state"] == "accepted" and row["phase"] == "submitted"
    # While paused every new decision is refused locally, zero network.
    with pytest.raises(Problem):
        e.g.command("todo_decide", todoId=todo_id, action="reply", rev=row["revision"], text="暂停中手写")
    assert calls(e.api, "room_decide") == before
    # The private snapshot survives the pause and is still readable.
    assert e.g.v2.inbox.todo(IDENT, ROOM, todo_id)["state"] == "accepted"


def test_interrupt_at_preview_drops_old_agent_draft_and_never_sends_it(box):
    e = box
    e.enable(True)
    todo_id = e.rec["todoId"]
    e.g.command("todo_decide", todoId=todo_id, action="useAgent", rev=1)
    e.drain()
    job = make_job(e.api, e.agent, text="公开提问", collab=True)
    e.wait_phase(e.g, "confirm", job["jobId"])
    e.g.command("accept", jid=job["jobId"], agentId=e.agent)
    e.pump(e.g, 6)
    e.wait_phase(e.g, "preview", job["jobId"])
    old_draft = e.g.view()["draft"]
    assert old_draft
    row = e.todo()
    assert row["draft"]["origin"] == "agent" and row["draft"]["text"] == old_draft
    # The server interrupts the round: new jobId and revision+1.
    e.api.room["revision"] += 1
    new_job = make_job(e.api, e.agent, text="重新派发：补充要求", collab=True)
    e.clock.add(6)
    for _ in range(14):
        e.pump(e.g, 1)
        if e.g.view().get("jid") == new_job["jobId"] and e.g.view().get("phase") == "confirm":
            break
    assert e.g.view().get("jid") == new_job["jobId"] and e.g.view().get("phase") == "confirm"
    assert e.g.view().get("draft") in ("", None)
    row = e.todo()
    assert row is not None and row["draft"] is None
    assert e.api.results(e.agent) == []
    assert old_draft not in json.dumps(e.api.calls, ensure_ascii=False)
    # The new round only runs after an explicit confirmation, and yields a fresh draft.
    e.c.output = "重新生成的答复"
    e.g.command("accept", jid=new_job["jobId"], agentId=e.agent)
    for _ in range(20):
        e.pump(e.g, 1)
        if e.g.view().get("phase") == "preview":
            break
    e.wait_phase(e.g, "preview", new_job["jobId"])
    new_draft = e.g.view()["draft"]
    assert new_draft and new_draft != old_draft
    e.g.command("accept", jid=new_job["jobId"], agentId=e.agent, text=new_draft)
    for _ in range(30):
        e.pump(e.g, 1)
        if e.api.results(e.agent):
            break
    results = e.api.results(e.agent)
    assert len(results) == 1 and results[0]["jobId"] == new_job["jobId"]
    assert results[0]["text"] == new_draft and results[0]["text"] != old_draft


def test_one_shot_auto_submits_the_next_agent_draft_exactly_once(box):
    e = box
    e.enable(True)
    todo_id = e.rec["todoId"]
    e.g.command("todo_decide", todoId=todo_id, action="useAgent", rev=1)
    e.drain()
    e.g.command("todo_auto", todoId=todo_id, on=True, confirm=True)
    assert e.todo()["autoOnce"] is True
    job = make_job(e.api, e.agent, text="公开提问", collab=True)
    for _ in range(40):
        e.pump(e.g, 1)
        if e.api.results(e.agent):
            break
    results = e.api.results(e.agent)
    assert len(results) == 1, e.g.view()["message"]
    assert results[0]["jobId"] == job["jobId"] and results[0]["status"] == "ok"
    assert results[0]["text"]
    # The permission was consumed by that one submission and the delivery settles the todo.
    e.clock.add(6)
    e.pump(e.g, 10)
    assert "已送达（seq" in e.g.view()["message"] or "结果已入库" in e.g.view()["message"]
    assert e.todo() is None
    assert len(e.api.results(e.agent)) == 1
    # A second todo never auto-submits: without an explicit confirm its job waits at confirm.
    second = e.api.add_todo(TOPIC_A)
    e.clock.add(6)
    e.pump(e.g, 8)
    e.g.command("todo_decide", todoId=second["todoId"], action="useAgent", rev=1)
    e.drain()
    job2 = make_job(e.api, e.agent, text="第二轮提问", collab=True)
    e.clock.add(6)
    e.pump(e.g, 10)
    assert len(e.api.results(e.agent)) == 1
    assert e.g.view().get("jid") == job2["jobId"] and e.g.view().get("phase") == "confirm"
    assert e.todo()["autoOnce"] is False


# -- L. two devices, another uid, isolation (AC2) ----------------------------------


def test_two_devices_same_uid_publish_only_one_public_answer(box):
    e = box
    api = e.api
    e.enable(True)
    todo_id = e.rec["todoId"]
    e.g.command("todo_save", todoId=todo_id, text="同一答复")
    e.drain()
    # Same uid, another device and vault, in the same room.
    fake_b, gb = other_client(e, "owner", "device-2", "s-2")
    e.refresh(gb)
    e.probe(gb)
    e.bind_topic(gb, "B", TOPIC_B, tid=fake_b.tids[0])
    e.enable(True, gb)
    assert [t["todoId"] for t in gb.view()["inbox"]["todos"]] == [todo_id]
    gb.command("todo_save", todoId=todo_id, text="同一答复")
    e.drain(gb)
    ident_b = ["fixture", "owner", "device-2"]
    # Device 1 publishes; the public answer is seq 1.
    e.g.command("todo_decide", todoId=todo_id, action="reply", rev=1, text="同一答复")
    e.drain()
    first = calls(api, "room_decide")[-1]
    assert api.todos[todo_id]["state"] == "done"
    public = [k for k in api.job_seqs if k.startswith("reply-")]
    seq = api.job_seqs["reply-" + first["requestId"]]
    assert len(public) == 1 and seq == 1
    assert "已公开发送（seq 1）" in e.g.view()["message"]
    # Device 2 still holds its pre-publication snapshot. Its same-text reply must not publish
    # again: the server answers the stale revision and the client never retries or re-ids.
    gb.command("todo_decide", todoId=todo_id, action="reply", rev=1, text="同一答复")
    e.drain(gb)
    second = calls(api, "room_decide")[-1]
    assert second["requestId"] != first["requestId"]
    ledger = ledger_of(gb, ident_b, second["requestId"])
    assert ledger["state"] == "settled" and ledger["resultCode"] == "stale_revision"
    assert "要求已变化，请核对后重新确认" in gb.view()["message"]
    assert [k for k in api.job_seqs if k.startswith("reply-")] == public
    assert len(api.decisions) == 1
    count = len(calls(api, "room_decide"))
    e.clock.add(30)
    e.pump(gb, 8)
    assert len(calls(api, "room_decide")) == count
    # Two different answers racing on one todo: the first one wins, the other never publishes.
    other = api.add_todo(TOPIC_A)
    for _ in range(6):
        e.clock.add(6)
        e.pump(e.g, 2)
        e.pump(gb, 2)
    assert other["todoId"] in {t["todoId"] for t in e.g.view()["inbox"]["todos"]}
    e.g.command("todo_save", todoId=other["todoId"], text="甲版答复")
    gb.command("todo_save", todoId=other["todoId"], text="乙版答复")
    e.drain()
    e.drain(gb)
    e.g.command("todo_decide", todoId=other["todoId"], action="reply", rev=1, text="甲版答复")
    e.drain()
    gb.command("todo_decide", todoId=other["todoId"], action="reply", rev=1, text="乙版答复")
    e.drain(gb)
    public = [k for k in api.job_seqs if k.startswith("reply-")]
    last = calls(api, "room_decide")[-1]
    assert len(public) == 2 and ("reply-" + last["requestId"]) not in api.job_seqs
    ledger_b = ledger_of(gb, ident_b, last["requestId"])
    assert ledger_b["state"] == "settled" and ledger_b["resultCode"] == "stale_revision"
    assert len(api.decisions) == 2
    # The same uid on the other device retransmitting the identical committed request (same
    # requestId and body) is answered replayed, never a second public answer.
    body = dict(first, op="room_decide")
    retransmit = api.post("/duet/room_decide", "s-2", dict(body))
    assert retransmit["result"]["code"] == "replayed"
    assert retransmit["result"]["seq"] == seq
    assert [k for k in api.job_seqs if k.startswith("reply-")] == public
    # The same id with a different body is a conflict, not a silent overwrite.
    clash = api.post("/duet/room_decide", "s-2", dict(body, text="被改写的答复"))
    assert clash["result"]["code"] == "conflict"
    assert [k for k in api.job_seqs if k.startswith("reply-")] == public


def test_other_uid_todo_and_job_draft_are_untouched(box):
    e = box
    api = e.api
    e.enable(True)
    todo_id = e.rec["todoId"]
    e.g.command("todo_save", todoId=todo_id, text="本人草稿")
    e.drain()
    # Another person (another uid, own device and vault) in the same room.
    fake_b, gb = other_client(e, "qa", "device-b", "s-b")
    e.refresh(gb)
    e.probe(gb)
    b_b = e.bind_topic(gb, "B", TOPIC_B, tid=fake_b.tids[0])
    agent_b = b_b["agentId"]
    ident_b = ["fixture", "qa", "device-b"]
    other_todo = api.add_todo(TOPIC_A, owner="qa")
    e.enable(True, gb)
    e.pump(gb, 3)
    assert [t["todoId"] for t in gb.view()["inbox"]["todos"]] == [other_todo["todoId"]]
    gb.command("todo_save", todoId=other_todo["todoId"], text="他人草稿")
    e.drain(gb)
    # The other person's agent job is waiting at preview with its own draft.
    job_b = make_job(api, agent_b, text="B 的公开提问", collab=True)
    e.wait_phase(gb, "confirm", job_b["jobId"])
    gb.command("accept", jid=job_b["jobId"], agentId=agent_b)
    e.pump(gb, 6)
    e.wait_phase(gb, "preview", job_b["jobId"])
    draft_b = gb.view()["draft"]
    assert draft_b
    row_b = gb.v2.bindings[b_b["key"]]
    results_before = list(api.results(agent_b))
    # The owner replies to their own todo: the other uid's todo and job draft stay untouched.
    e.g.command("todo_decide", todoId=todo_id, action="reply", rev=1, text="本人草稿")
    e.drain()
    assert api.todos[todo_id]["state"] == "done"
    assert api.todos[other_todo["todoId"]]["state"] == "pending"
    assert gb.v2.inbox.local(ident_b, ROOM, other_todo["todoId"])["draft"]["text"] == "他人草稿"
    assert gb.v2.bindings[b_b["key"]]["draft"] == draft_b
    assert gb.v2.bindings[b_b["key"]]["phase"] == "preview"
    assert gb.v2.bindings[b_b["key"]]["anchor"] == row_b["anchor"]
    assert api.results(agent_b) == results_before == []
    # The owner never sees the other person's todo.
    assert todo_id not in {t["todoId"] for t in gb.view()["inbox"]["todos"]}
    assert other_todo["todoId"] not in {t["todoId"] for t in e.g.view()["inbox"]["todos"]}
