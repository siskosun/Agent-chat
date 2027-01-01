"""B13: home 'my todos', read-only resume guide, zero automatic execution and gates.

Every server, Codex and todo here is a synthetic double with fictitious UUIDs and text.
The strict `AgentsAPI` double from tests/test_group_client.py is extended opt-in only for
the home/multi-room cases; nothing is sent to a real Halo, Codex or group.
"""

import json
import uuid
from pathlib import Path

import pytest
from test_group_client import V2_ID, AgentsAPI, immediate

from xinghuan.common import Offline, Problem
from xinghuan.core import Engine
from xinghuan.group_client import GroupClient, parse_agent_row, v2_rooms
from xinghuan.group_inbox import (
    HOME_MIN_KEYS,
    HOME_OPEN_LIMIT,
    HOME_PROJECTION_KEYS,
    HOME_STATES,
    HOME_TERMINAL,
    RESUME_STAGES,
    HomeBook,
    home_projection,
    parse_home_inbox,
    parse_inbox,
    parse_todo,
    resume_plan,
    valid_home_todo,
)
from xinghuan.service import Service
from xinghuan.tea import Tea
from xinghuan.vault import Vault

FIXTURE = json.loads(
    (Path(__file__).parent / "fixtures" / "invite-resume.json").read_text("utf-8")
)
IDS = FIXTURE["ids"]
ROOM = V2_ID
ROOM2 = IDS["room2"]
TOPIC_A = "12345678-1234-4123-a123-123456789ab2"
TOPIC_B = "12345678-1234-4123-a123-123456789ab3"
TOPIC_C = "12345678-1234-4123-a123-123456789ab5"
OWNER = "owner"
OTHER = "other-fixture"
IDENT = ["fixture", OWNER, "device"]
DECIDE_KEYS_TEXT = {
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
DECIDE_KEYS_PLAIN = DECIDE_KEYS_TEXT - {"text"}
HOME_ROW_BASE = HOME_PROJECTION_KEYS - {"publicSeq"}


def xor_codec(data, unseal=False):
    return bytes(b ^ 0x5A for b in data)


def calls(api, op):
    return api.ops(op)


# -- A. protocol fixture: positive and negative shapes -----------------------------


def test_fixture_positive_shapes_parse_and_project():
    pos = FIXTURE["positive"]
    inbox = parse_home_inbox(pos["room_inbox"])
    assert set(inbox) == {"invitations", "waiting"} and inbox["waiting"] is None
    states = [t["state"] for t in inbox["invitations"]]
    assert states == ["pending", "later", "accepted", "declined", "withdrawn", "expired", "done"]
    assert parse_inbox(pos["room_inbox"])["todos"] == inbox["invitations"]
    # Existing parse_todo shape is unchanged by the new fields.
    first = parse_todo(pos["room_inbox"]["invitations"][0])
    assert set(first) == {
        "todoId",
        "roomId",
        "topicId",
        "requestId",
        "ownerUid",
        "state",
        "revision",
        "expiresAtMs",
        "actions",
    }
    ident = ["fixture", IDS["owner"], IDS["device"]]
    now = IDS["nowMs"]
    active = [t for t in inbox["invitations"] if t["state"] in HOME_STATES]
    assert [t["state"] for t in active] == ["pending", "later", "accepted"]
    terminal = [t for t in inbox["invitations"] if t["state"] in HOME_TERMINAL]
    assert [t["state"] for t in terminal] == ["declined", "withdrawn", "expired", "done"]
    for todo in inbox["invitations"]:
        assert valid_home_todo(todo, ident, now) is (todo["state"] in HOME_STATES)
        row = home_projection(todo, "房间标签", now)
        if todo["state"] in HOME_STATES:
            assert row is not None
            assert set(row) <= HOME_PROJECTION_KEYS
            assert set(row) == HOME_ROW_BASE | ({"publicSeq"} if "publicSeq" in todo else set())
            assert row["short"] == todo["todoId"][:8]
            assert row["roomShort"] == "房间标签"[:8] and row["roomLabel"] == "房间标签"
            assert row["topicShort"] == todo["topicId"][:8]
            assert row["actions"] == todo["actions"]
            assert row["stateText"] == {
                "pending": "待处理",
                "later": "已暂缓",
                "accepted": "待确认",
            }[todo["state"]]
        else:
            assert row is None
    # The valid fixture todo parses and validates; a stranger's uid never validates.
    good = FIXTURE["positive"]["home_todo_valid"]
    assert valid_home_todo(good["todo"], good["identity"], good["nowMs"]) is True
    assert valid_home_todo(good["todo"], ["fixture", IDS["other"], "device"], good["nowMs"]) is False
    assert valid_home_todo(good["todo"], good["identity"], IDS["expiresAtMs"]) is False
    assert valid_home_todo(good["todo"], "not-an-identity", good["nowMs"]) is False
    assert set(good["todo"]) >= HOME_MIN_KEYS
    # Room list / agents positive shapes pass the same strict checks the client uses.
    rooms = pos["room_list"]
    assert rooms["agentsV2"] is True and v2_rooms(rooms["rooms"])
    rows = pos["room_agent_row"]["agents"]
    assert pos["room_agent_row"]["collabV1"] is True
    assert [parse_agent_row(a)["availability"] for a in rows] == ["online"]
    for value, row in pos["room_agents_availability"].items():
        assert parse_agent_row(row)["availability"] == value
    assert pos["room_agents_empty"] == {"agentsV2": True, "collabV1": True, "agents": []}


def test_fixture_projection_strips_every_extra_field():
    sample = FIXTURE["positive"]["home_projection_strip"]
    row = home_projection(sample["todo"], sample["roomLabel"], IDS["nowMs"])
    assert row is not None and set(row) == HOME_ROW_BASE | {"publicSeq"}
    assert row["publicSeq"] == 2 and row["roomShort"] == "12345678"
    blob = json.dumps(row, ensure_ascii=False)
    for needle in ("虚构原题", "虚构草稿", "虚构答复", "虚构正文", "rr_fixture_ref", "tid", "draft"):
        assert needle not in blob
    # A row for another employee's todo is valid shape but never valid for this identity.
    other = dict(sample["todo"], ownerUid=IDS["other"])
    assert valid_home_todo(other, ["fixture", IDS["owner"], IDS["device"]], IDS["nowMs"]) is False


def test_fixture_negative_shapes_are_rejected_or_ignored():
    neg = FIXTURE["negative"]
    for item in neg["room_inbox"]:
        with pytest.raises(Problem):
            parse_home_inbox(item["data"])
    same = neg["room_inbox_other_owner"]
    parsed = parse_home_inbox(same["data"])
    assert len(parsed["invitations"]) == 1
    kept = [
        t for t in parsed["invitations"] if valid_home_todo(t, same["identity"], same["nowMs"])
    ]
    assert kept == []
    # room_agents rows fail the strict agent row whitelist where the shape is a collab row.
    for item in neg["room_agents"]:
        data = item["data"]
        if data.get("agentsV2") is not True:
            assert "agentsV2 not" in item["why"] or data.get("agentsV2") is not True
            continue
        if data.get("collabV1") is True:
            with pytest.raises(Problem):
                for row in data["agents"]:
                    parse_agent_row(row)
        else:
            # Missing collabV1 turns the same rows into plain V2 rows, which reject the
            # collab keys (displayName/topicId/availability/lastSeenAt).
            for row in data["agents"]:
                assert set(row) != {"agentId", "alias", "roleText", "state", "position", "boundHere", "legacy"}
    for item in neg["room_list"]:
        data = item["data"]
        accepted = isinstance(data, dict) and data.get("agentsV2") is True and v2_rooms(data.get("rooms"))
        assert accepted is False, item["why"]
    cases = neg["home_projection_none"]
    for case in cases["cases"]:
        todo = dict(cases["todo_prefix"], **case["patch"])
        assert home_projection(todo, "12345678", case["nowMs"]) is None, case["why"]


def test_fixture_resume_plan_stages_and_whitelist():
    for case in FIXTURE["positive"]["resume"]:
        plan = resume_plan(**case["args"])
        assert set(plan) == {
            "stage",
            "missing",
            "candidates",
            "selected",
            "reason",
            "availability",
            "ai_allowed",
        }, case["name"]
        assert plan["stage"] in RESUME_STAGES
        expect = case["expect"]
        assert plan["stage"] == expect["stage"], case["name"]
        assert plan["missing"] == expect["missing"], case["name"]
        assert plan["ai_allowed"] is expect["ai_allowed"], case["name"]
        if "candidates" in expect:
            assert plan["selected"] is None and len(plan["candidates"]) == expect["candidates"]
        if "selected" in expect and expect["selected"] is not None:
            assert plan["selected"]["key"] == expect["selected"]
            assert set(plan["selected"]) == {"key", "agentId", "alias", "tid", "title"}
        # Never selects a "most recent" candidate on its own.
        if plan["stage"] == "choose":
            assert plan["selected"] is None and plan["missing"] == []
        assert plan["reason"] in (
            "",
            "请先连接星环茶室",
            "请先打开 Codex 桌面端并登录，左下角显示「Codex CLI 就绪」后再试",
            "还需：选择本次话题会话",
            "有多个可用会话，请手动选择本次要用的一个",
            "请核对本人待办",
            "待办已过期",
            "授权已撤销，请重新连接星环茶室",
        )


def test_home_book_only_sealed_open_target(tmp_path):
    vault = Vault(tmp_path / "sealed", xor_codec)
    with vault.group_write():
        vault.group_state("desktop", "binding", {"old": True})
    before = {bytes(i): bytes(p) for i, p in vault.db.execute("SELECT id, payload FROM group_turns")}
    book = HomeBook(vault, lambda: 100.0)
    ident = ["fixture", IDS["owner"], IDS["device"]]
    assert book.open_target(ident) is None
    with pytest.raises(Problem):
        book.set_open_unlocked(ident, ROOM, IDS["todoPending"], IDS["topicA"])  # outside a write
    with vault.group_write():
        book.set_open_unlocked(ident, ROOM, IDS["todoPending"], IDS["topicA"])
    target = book.open_target(ident)
    assert target == {
        "roomId": ROOM,
        "todoId": IDS["todoPending"],
        "topicId": IDS["topicA"],
        "at": 100.0,
    }
    after = {bytes(i): bytes(p) for i, p in vault.db.execute("SELECT id, payload FROM group_turns")}
    for key, val in before.items():
        assert after[key] == val
    new_rows = {k: v for k, v in after.items() if k not in before}
    assert len(new_rows) == 1
    raw = b"".join(new_rows.values())
    for needle in (ROOM, IDS["todoPending"], IDS["topicA"], "home_open", "虚构"):
        assert needle.encode() not in raw
    # Other identities have their own isolated target and do not see this one.
    other = ["fixture", IDS["other"], "device-other"]
    assert book.open_target(other) is None
    # purge drops only an invalid/expired target; clear_identity removes this identity's row.
    assert book.purge(ident, valid=True) is False and book.open_target(ident) is not None
    assert book.purge(ident, valid=False) is True and book.open_target(ident) is None
    with vault.group_write():
        book.set_open_unlocked(ident, ROOM, IDS["todoPending"], IDS["topicA"])
    book.clear_identity(ident)
    assert book.open_target(ident) is None
    vault.close()


# -- live client fixture -----------------------------------------------------------


@pytest.fixture
def home(env):
    api = AgentsAPI()
    api.collab = True
    api.inbox = True
    env.api = api
    base = env.c

    def threads(search="", cursor=None):
        rows = [
            {"id": tid, "title": "专用会话 " + tid[-6:], "updated": 1900000000}
            for tid in base.tids
        ]
        return {
            "rows": [r for r in rows if search in r["title"] or search == r["id"]],
            "cursor": None,
        }

    base.threads = threads
    env.e.tea = Tea(env.e.store, api, env.clock)
    env.g = GroupClient(env.e, env.clock, immediate)

    def login(secret="test", g=None):
        g = g or env.g
        env.e.tea.save(api.config(secret))
        env.e.tea.sync()
        assert env.e.tea.info is not None
        g.wake()
        return g

    def new_thread(fake=None):
        fake = fake or base
        tid = str(uuid.uuid4())
        fake.tids.append(tid)
        fake.data[tid] = [{"id": str(uuid.uuid4()), "status": "completed", "items": []}]
        return tid

    def new_client(g=None):
        env.g = GroupClient(env.e, env.clock, immediate)
        return env.g

    def settled(g):
        return not g.pending and not g.probing and (
            g.v2 is None or (not g.v2.pending and not g.v2.queue)
        )

    def tick(g=None, n=1, step=0.05):
        g = g or env.g
        for _ in range(n):
            env.clock.t += step
            g.tick()
        return g

    def settle(g=None, n=200, step=0.05):
        g = g or env.g
        quiet = 0
        for _ in range(n):
            env.clock.t += step
            g.tick()
            if settled(g):
                quiet += 1
                if quiet >= 2:
                    break
            else:
                quiet = 0
        return g

    def until(g, cond, n=160, step=0.25):
        for _ in range(n):
            if cond():
                return True
            env.clock.t += step
            g.tick()
        return cond()

    def advance(g=None, seconds=1.0, step=0.25):
        g = g or env.g
        left = seconds
        while left > 0:
            env.clock.t += min(step, left)
            left -= step
            g.tick()
        return settle(g)

    def admin(g=None):
        return (g or env.g).v2

    def view(g=None):
        return (g or env.g).view()["home"]

    def rows(g=None):
        return view(g)["rows"]

    def probe(g=None, room=None):
        g = g or env.g
        room = room or ROOM
        g.command("topic_probe", roomId=room)
        assert until(
            g,
            lambda: room in g.v2.collab
            and not g.v2.pending
            and not g.v2.queue
            and not g.pending,
        ), g.view().get("message")
        return g

    def bind_topic(g, alias, topic_id, tid, role="评审"):
        room = next(r for r in g.v2.rooms if r["roomId"] == ROOM)
        g.command(
            "topic_bind",
            room=room,
            alias=alias,
            roleText=role,
            tid=tid,
            topicId=topic_id,
            consent=True,
            auto=False,
        )

        def done():
            b = next(
                (
                    b
                    for b in g.v2.bindings.values()
                    if b.get("roomId") == ROOM and b.get("alias") == alias
                ),
                None,
            )
            return bool(
                b
                and b.get("agentId")
                and not b.get("topicAdd")
                and topic_id in (b.get("topicIds") or [])
                and not g.v2.pending
                and not g.pending
            )

        assert until(g, done), g.view().get("message")
        return next(
            b
            for b in g.v2.bindings.values()
            if b.get("roomId") == ROOM and b.get("alias") == alias
        )

    def home_open(g, room_id, todo_id, key=None):
        args = {"roomId": room_id, "todoId": todo_id}
        if key is not None:
            args["key"] = key
        return g.command("home_open", **args)

    def gate(agent_id, value, g=None):
        g = g or env.g
        api.agents[agent_id]["availability"] = value
        env.clock.add(16)
        settle(g)
        return g.v2._identity_availability(IDENT)

    def no_sends(g=None):
        g = g or env.g
        return (
            calls(api, "room_decide") == []
            and calls(api, "room_result") == []
            and calls(api, "room_agent_bind") == []
            and base.sent == []
        )

    env.new_thread, env.new_client = new_thread, new_client
    env.tick, env.settle, env.until, env.advance = tick, settle, until, advance
    env.admin, env.view_home, env.rows, env.probe = admin, view, rows, probe
    env.bind_topic, env.home_open, env.gate, env.no_sends = bind_topic, home_open, gate, no_sends
    env.login = login
    return env


# -- B. default off: zero traffic; strict read-only requests ----------------------


def test_home_watch_default_off_sends_nothing(home):
    e = home
    g = e.g
    e.login()
    # Existing v2 refresh flow without home_watch: no home traffic at all.
    g.command("refresh")
    e.settle(g)
    assert g.protocol == "v2" and g.v2.rooms
    before = {op: len(calls(e.api, op)) for op in ("room_list", "room_agents", "room_inbox")}
    e.advance(g, 40)
    for op, n in before.items():
        assert len(calls(e.api, op)) == n, op
    home_view = e.view_home(g)
    assert set(home_view) == {
        "enabled",
        "supported",
        "connected",
        "offline",
        "rows",
        "open",
        "restore",
        "notice",
    }
    assert home_view["enabled"] is False and home_view["rows"] == []
    assert g.v2.home_enabled is False


def test_v1_server_with_home_watch_fails_soft_without_collab_requests(home):
    e = home
    e.api.v2 = False
    e.login()
    e.g.command("home_watch", on=True)
    e.settle(e.g)
    assert e.g.protocol == "v1"
    hv = e.view_home(e.g)
    assert hv["supported"] is False and hv["enabled"] is False and hv["rows"] == []
    assert hv["notice"] == "当前服务端未启用话题协作，首页待办不可用"
    assert e.g.v2 is None
    assert calls(e.api, "room_agents") == [] and calls(e.api, "room_inbox") == []
    # The probe asked for agentsV2 and the server answered with its legacy V1 list.
    room_lists = calls(e.api, "room_list")
    assert len(room_lists) == 1 and room_lists[0] == {"op": "room_list", "agentsV2": True}
    assert "room_agents" not in [c["op"] for c in e.api.calls]
    assert calls(e.api, "room_decide") == []


def test_home_list_after_login_is_strict_read_only_and_minimal(home):
    e = home
    g = e.g
    g.command("home_watch", on=True)
    e.tick(g, 3)
    assert e.api.calls == []  # Not connected: zero probes and zero list requests.
    hv = e.view_home(g)
    assert hv["connected"] is False and hv["rows"] == [] and hv["enabled"] is False
    # A blank login returns only the login stage; no records, no network.
    assert e.home_open(g, ROOM, IDS["todoPending"])["stage"] == "login"
    assert e.api.calls == []

    todo_pending = e.api.add_todo(TOPIC_A, state="pending")["todoId"]
    todo_later = e.api.add_todo(TOPIC_A, state="later")["todoId"]
    todo_accepted = e.api.add_todo(TOPIC_B, state="accepted")["todoId"]
    todo_declined = e.api.add_todo(TOPIC_A, state="declined")["todoId"]
    todo_withdrawn = e.api.add_todo(TOPIC_A, state="withdrawn")["todoId"]
    todo_expired = e.api.add_todo(TOPIC_A, state="expired")["todoId"]
    todo_done = e.api.add_todo(TOPIC_A, state="done")["todoId"]
    todo_stale = e.api.add_todo(TOPIC_A, state="pending", expires=int(e.clock.t * 1000) - 1)["todoId"]
    stranger = {
        "todoId": "22345678-1234-4123-a123-0000000000c9",
        "roomId": ROOM,
        "topicId": TOPIC_A,
        "requestId": "rfixture000000000000000000000009",
        "ownerUid": OTHER,
        "state": "pending",
        "revision": 1,
        "expiresAtMs": 4000000000000,
        "actions": ["reply", "useAgent", "later", "decline", "withdraw"],
    }
    e.api.leak = [stranger]  # Server misbehaviour: another employee's row smuggled in.

    e.login()
    e.settle(g)
    assert g.protocol == "v2" and g.v2.home_enabled is True
    home_lists = [c for c in calls(e.api, "room_list") if c == {"op": "room_list", "agentsV2": True}]
    assert home_lists
    agents = calls(e.api, "room_agents")[-1]
    assert agents == {"op": "room_agents", "roomId": ROOM, "agentsV2": True, "collabV1": True}
    inbox = calls(e.api, "room_inbox")[-1]
    assert inbox == {"op": "room_inbox", "roomId": ROOM, "agentsV2": True, "collabV1": True}
    # Every home request strictly matches the existing whitelists: no extra or None values.
    for call in e.api.calls:
        assert set(call) <= AgentsAPI.ALLOWED[call["op"]]
        assert all(v is not None for v in call.values())
        assert "ref" not in call and "tid" not in call and "text" not in call

    hv = e.view_home(g)
    assert hv["enabled"] is True and hv["supported"] is True and hv["connected"] is True
    assert hv["offline"] is False and hv["open"] is None and hv["restore"] is None
    assert hv["notice"] == ""
    shown = [r["todoId"] for r in hv["rows"]]
    assert shown == [todo_pending, todo_later, todo_accepted]
    for gone in (todo_declined, todo_withdrawn, todo_expired, todo_done, todo_stale):
        assert gone not in shown
    assert stranger["todoId"] not in shown
    for row in hv["rows"]:
        assert set(row) == HOME_ROW_BASE | {"opened", "stage"}
        assert row["roomId"] == ROOM and row["roomLabel"] == "12345678"
        assert row["roomShort"] == "12345678"
        assert row["short"] == row["todoId"][:8] and row["topicShort"] == row["topicId"][:8]
        assert row["opened"] is False and row["stage"] == "session"
        blob = json.dumps(row, ensure_ascii=False)
        for forbidden in ("requestId", "question", "draft", "answer", "text", "tid", OTHER, OWNER):
            assert forbidden not in blob
    by_id = {r["todoId"]: r for r in hv["rows"]}
    assert by_id[todo_pending]["stateText"] == "待处理"
    assert by_id[todo_later]["stateText"] == "已暂缓" and by_id[todo_later]["actions"] == [
        "reply",
        "useAgent",
        "decline",
        "withdraw",
    ]
    assert by_id[todo_accepted]["stateText"] == "待确认"
    # Polling alone never decides, binds, reports or generates anything.
    assert e.no_sends(g)
    assert calls(e.api, "room_report_submit") == []
    assert g.v2.auto_once is None


# -- C. blank environment: login -> codex -> one bind -> review, never twice ------


def test_blank_environment_returns_to_review_with_one_bind_and_zero_decides(home):
    e = home
    g = e.g
    g.command("home_watch", on=True)
    e.tick(g, 3)
    assert e.api.calls == []
    assert e.view_home(g)["connected"] is False
    e.login()
    todo = e.api.add_todo(TOPIC_A)
    todo_id, topic_id = todo["todoId"], todo["topicId"]
    e.settle(g)
    assert [r["todoId"] for r in e.rows(g)] == [todo_id]

    # 1. Codex not ready: only a fixed hint, zero records, zero binding requests.
    def broken():
        raise Problem("未找到 Codex CLI")

    diagnose = e.c.diagnose
    calls_seen = []

    def fake_diagnose():
        calls_seen.append(1)
        return diagnose()

    e.c.diagnose = broken
    res = e.home_open(g, ROOM, todo_id)
    assert res["stage"] == "codex" and res["missing"] == ["codex"]
    assert res["message"] == "请先打开 Codex 桌面端并登录，左下角显示「Codex CLI 就绪」后再试"
    assert calls(e.api, "room_agent_bind") == [] and calls(e.api, "room_decide") == []
    assert e.view_home(g)["open"] is None
    e.c.diagnose = fake_diagnose

    # 2. Codex ready, no session yet: only the binding/session step is listed.
    res = e.home_open(g, ROOM, todo_id)
    assert res["stage"] == "session" and res["prep"] == "bind" and res["missing"] == ["session"]
    assert res["roomId"] == ROOM and res["topicId"] == topic_id and res["candidates"] == []
    assert e.view_home(g)["open"] is None  # Not yet at the review page: nothing sealed.
    assert e.g.v2.selected is None and e.g.v2.todo_sel == {}
    assert calls_seen == [1]
    assert e.no_sends(g)

    # 3. The employee clicks the existing B04 controls once: probe, bind with one thread.
    e.probe(g)
    tid = e.new_thread()
    b = e.bind_topic(g, "A", topic_id, tid)
    agent = b["agentId"]
    assert len(calls(e.api, "room_agent_bind")) == 1
    assert e.no_sends(g) is False  # The one bind above is the only write so far.
    inbox_before = len(calls(e.api, "room_inbox"))
    bind_before = len(calls(e.api, "room_agent_bind"))

    # 4. Back to the original question: unique candidate -> review, no extra guide.
    res = e.home_open(g, ROOM, todo_id)
    assert res["stage"] == "review" and res["missing"] == []
    assert res["candidate"]["key"] == f"{ROOM}/{agent}" and res["candidate"]["tid"] == tid
    assert res["ai_allowed"] is True and res["availability"] == "online"
    assert "prep" not in res
    assert len(calls(e.api, "room_agent_bind")) == bind_before  # no second bind
    assert calls(e.api, "room_decide") == [] and calls(e.api, "room_result") == []
    assert e.c.sent == [] and g.v2.auto_once is None
    rec = g.v2.inbox.room(IDENT, ROOM)
    assert rec["enabled"] is True and rec["available"] is True
    assert g.v2.selected == f"{ROOM}/{agent}" and g.v2.todo_sel[ROOM] == todo_id
    target = g.v2.homebook.open_target(IDENT)
    assert target["roomId"] == ROOM and target["todoId"] == todo_id and target["topicId"] == topic_id
    record = g.v2.book.get(IDENT, ROOM, agent, topic_id, clean=False)
    assert record["tid"] == tid
    e.settle(g)
    assert len(calls(e.api, "room_inbox")) == inbox_before + 1  # one read-only refresh only
    assert e.view_home(g)["open"] == {"roomId": ROOM, "todoId": todo_id}
    row = e.rows(g)[0]
    assert row["opened"] is True and row["stage"] == "review"
    assert g.v2.todo_sel[ROOM] == todo_id

    # 5. Clicking "继续处理" again: already connected and selected -> review directly,
    #    no repeated bind, no second diagnose, no rewritten home_open, no decide.
    at_before = g.v2.homebook.open_target(IDENT)["at"]
    inbox_before = len(calls(e.api, "room_inbox"))
    res = e.home_open(g, ROOM, todo_id)
    assert res["stage"] == "review" and res["missing"] == [] and "prep" not in res
    assert calls_seen == [1]  # diagnose was not called a second time
    assert len(calls(e.api, "room_agent_bind")) == bind_before
    assert g.v2.homebook.open_target(IDENT)["at"] >= at_before
    assert len(calls(e.api, "room_inbox")) == inbox_before
    assert calls(e.api, "room_decide") == [] and calls(e.api, "room_result") == []
    assert e.c.sent == []


def test_multi_room_todos_are_independent(home):
    e = home
    g = e.g
    e.api.add_room(
        {
            "roomId": ROOM2,
            "label": "87654321",
            "state": "active",
            "revision": 1,
            "expiresAtMs": 4000000000000,
        }
    )
    e.login()
    g.command("home_watch", on=True)
    t1 = e.api.add_todo(TOPIC_A, room=ROOM)
    t2 = e.api.add_todo(TOPIC_C, room=ROOM2)
    e.settle(g)
    # Both rooms are polled read-only with collabV1; rows span both rooms.
    inbox_rooms = {c["roomId"] for c in calls(e.api, "room_inbox")}
    assert inbox_rooms == {ROOM, ROOM2}
    shown = {(r["roomId"], r["todoId"], r["roomShort"], r["topicShort"]) for r in e.rows(g)}
    assert shown == {
        (ROOM, t1["todoId"], "12345678", TOPIC_A[:8]),
        (ROOM2, t2["todoId"], "87654321", TOPIC_C[:8]),
    }
    # Opening one room's todo only guides that room; the other stays session/untouched.
    assert e.home_open(g, ROOM2, t2["todoId"])["stage"] == "session"
    assert e.view_home(g)["open"] is None
    assert e.no_sends(g)


# -- D. single match returns to the question; several candidates must be chosen ---


def test_single_match_and_explicit_choice_among_candidates(home):
    e = home
    g = e.g
    e.login()
    g.command("home_watch", on=True)
    todo = e.api.add_todo(TOPIC_A)
    todo_id = todo["todoId"]
    e.settle(g)
    e.probe(g)
    tid_a, tid_c = e.new_thread(), e.new_thread()
    b_a = e.bind_topic(g, "A", TOPIC_A, tid_a)
    e.api.shared_topic = True  # The double may hold two agents on the same topic.
    b_c = e.bind_topic(g, "C", TOPIC_A, tid_c)
    key_a, key_c = f"{ROOM}/{b_a['agentId']}", f"{ROOM}/{b_c['agentId']}"
    binds = len(calls(e.api, "room_agent_bind"))
    assert binds == 2
    selected_before = g.v2.selected

    # Two valid candidates: never auto-pick, never write, list both for the owner.
    res = e.home_open(g, ROOM, todo_id)
    assert res["stage"] == "choose" and res["missing"] == []
    assert [c["key"] for c in res["candidates"]] == sorted([key_a, key_c])
    assert all(set(c) == {"key", "agentId", "alias", "tid", "title"} for c in res["candidates"])
    assert g.v2.selected == selected_before and g.v2.todo_sel == {}
    assert g.v2.homebook.open_target(IDENT) is None
    assert g.v2.inbox.room(IDENT, ROOM)["enabled"] is False
    assert calls(e.api, "room_decide") == [] and calls(e.api, "room_result") == []
    assert len(calls(e.api, "room_agent_bind")) == binds
    # A key that is not a real candidate is refused with zero network.
    with pytest.raises(Problem, match="请选择可用的会话"):
        e.home_open(g, ROOM, todo_id, key=f"{ROOM}/not-an-agent")
    assert calls(e.api, "room_decide") == []

    # The owner explicitly chooses A: review targets A; C and its records stay untouched.
    res = e.home_open(g, ROOM, todo_id, key=key_a)
    assert res["stage"] == "review" and res["candidate"]["key"] == key_a
    assert res["candidate"]["tid"] == tid_a
    assert g.v2.selected == key_a and g.v2.todo_sel[ROOM] == todo_id
    assert g.v2.homebook.open_target(IDENT)["todoId"] == todo_id
    assert g.v2.book.get(IDENT, ROOM, b_c["agentId"], TOPIC_A, clean=False)["tid"] == tid_c
    assert g.v2.book.get(IDENT, ROOM, b_a["agentId"], TOPIC_A, clean=False)["tid"] == tid_a
    assert calls(e.api, "room_decide") == [] and calls(e.api, "room_result") == []


def test_no_candidate_returns_session_and_snapshot_failure_is_not_a_candidate(home):
    e = home
    g = e.g
    e.login()
    g.command("home_watch", on=True)
    todo = e.api.add_todo(TOPIC_A)
    e.settle(g)
    e.probe(g)
    tid = e.new_thread()
    e.bind_topic(g, "A", TOPIC_A, tid)
    # The thread is still generating / not completed: it is not a usable candidate.
    e.c.data[tid] = [{"id": str(uuid.uuid4()), "status": "in_progress", "items": []}]
    res = e.home_open(g, ROOM, todo["todoId"])
    assert res["stage"] == "session" and res["prep"] == "topic"
    assert res["missing"] == ["session"] and res["candidates"] == []
    assert g.v2.homebook.open_target(IDENT) is None
    assert calls(e.api, "room_decide") == [] and calls(e.api, "room_result") == []
    # Once the first turn completes, the same binding becomes the unique candidate.
    e.c.data[tid] = [{"id": str(uuid.uuid4()), "status": "completed", "items": []}]
    res = e.home_open(g, ROOM, todo["todoId"])
    assert res["stage"] == "review" and res["candidate"]["tid"] == tid


# -- E. restart returns to the review page only ------------------------------------


def test_restart_returns_to_review_only_without_any_send(home):
    e = home
    g = e.g
    e.login()
    g.command("home_watch", on=True)
    todo = e.api.add_todo(TOPIC_A)
    todo_id = todo["todoId"]
    e.settle(g)
    e.probe(g)
    tid = e.new_thread()
    e.bind_topic(g, "A", TOPIC_A, tid)
    res = e.home_open(g, ROOM, todo_id)
    assert res["stage"] == "review"
    e.settle(g)
    draft = "虚构人工草稿：重启后仍在核对页"
    g.command("todo_save", todoId=todo_id, text=draft)
    e.settle(g)
    before = g.v2.inbox.local(IDENT, ROOM, todo_id)
    assert before["draft"]["text"] == draft
    decides, results = len(calls(e.api, "room_decide")), len(calls(e.api, "room_result"))

    # Restart: same Vault/Engine, a fresh GroupClient exactly like a new process.
    g2 = e.new_client()
    assert g2.protocol == "v2" and g2.v2.home_open is None
    g2.command("home_watch", on=True)
    e.tick(g2, 1)
    hv = e.view_home(g2)
    assert hv["rows"] == [] and hv["open"] == {"roomId": ROOM, "todoId": todo_id}
    assert hv["restore"] is None  # Before the first fresh inbox read nothing navigates.
    e.settle(g2)
    hv = e.view_home(g2)
    assert hv["restore"] == {"roomId": ROOM, "todoId": todo_id, "stage": "review"}
    assert e.view_home(g2)["restore"] is None  # One-shot navigation hint only.
    assert hv["rows"][0]["opened"] is True and hv["rows"][0]["stage"] == "review"
    assert len(calls(e.api, "room_decide")) == decides
    assert len(calls(e.api, "room_result")) == results
    assert e.c.sent == [] and g2.v2.auto_once is None
    assert g2.v2.selected is None  # The review page is opened only by the one-shot restore hint.
    local = g2.v2.inbox.local(IDENT, ROOM, todo_id)
    assert local["draft"]["text"] == draft and local["draft"]["baseRevision"] == before["draft"]["baseRevision"]
    assert g2.v2.inbox.todo(IDENT, ROOM, todo_id)["revision"] == todo["revision"]
    # The user can still act only through the existing review page; nothing was decided.
    assert calls(e.api, "room_decide") == []
    assert e.api.todos[todo_id]["state"] == "pending"
    assert g2.v2.homebook.open_target(IDENT)["todoId"] == todo_id


def test_restart_drops_target_when_todo_terminal_or_gone(home):
    e = home
    g = e.g
    e.login()
    g.command("home_watch", on=True)
    todo = e.api.add_todo(TOPIC_A)
    todo_id = todo["todoId"]
    e.settle(g)
    e.probe(g)
    tid = e.new_thread()
    e.bind_topic(g, "A", TOPIC_A, tid)
    assert e.home_open(g, ROOM, todo_id)["stage"] == "review"
    e.api.set_todo(todo_id, state="withdrawn")
    before = len(calls(e.api, "room_inbox"))
    g2 = e.new_client()
    g2.command("home_watch", on=True)
    e.settle(g2)
    hv = e.view_home(g2)
    assert hv["rows"] == [] and hv["restore"] is None and hv["open"] is None
    assert g2.v2.homebook.open_target(IDENT) is None
    assert len(calls(e.api, "room_inbox")) > before
    assert calls(e.api, "room_decide") == [] and calls(e.api, "room_result") == []

    # Same when the todo simply disappears from the inbox answer or the room is gone.
    todo2 = e.api.add_todo(TOPIC_A)
    e.advance(g2, 11)
    assert [r["todoId"] for r in e.rows(g2)] == [todo2["todoId"]]
    assert e.home_open(g2, ROOM, todo2["todoId"])["stage"] == "review"
    e.api.inbox_gone.add(ROOM)
    e.advance(g2, 11)
    hv = e.view_home(g2)
    assert hv["rows"] == [] and hv["open"] is None and hv["restore"] is None
    assert g2.v2.homebook.open_target(IDENT) is None
    assert calls(e.api, "room_decide") == [] and calls(e.api, "room_result") == []


def test_restart_without_local_binding_only_guides_session(home):
    e = home
    g = e.g
    e.login()
    g.command("home_watch", on=True)
    todo = e.api.add_todo(TOPIC_A)
    todo_id = todo["todoId"]
    e.settle(g)
    e.probe(g)
    tid = e.new_thread()
    e.bind_topic(g, "A", TOPIC_A, tid)
    review = e.home_open(g, ROOM, todo_id)
    assert review["stage"] == "review"
    # Local bindings and topic records are gone (e.g. another machine), the todo stays.
    sends = {op: len(calls(e.api, op)) for op in ("room_decide", "room_result", "room_agent_bind")}
    with e.e.store.group_write():
        for b in list(g.v2.bindings.values()):
            g.v2.book.drop_agent_unlocked(IDENT, ROOM, b["agentId"])
        e.e.store.group_state("agents", "bindings", {})
    g2 = e.new_client()
    assert g2.protocol is None
    g2.command("home_watch", on=True)
    e.settle(g2)
    hv = e.view_home(g2)
    assert hv["restore"] == {"roomId": ROOM, "todoId": todo_id, "stage": "session"}
    for op, n in sends.items():
        assert len(calls(e.api, op)) == n, op
    assert e.c.sent == []
    assert [r["todoId"] for r in hv["rows"]] == [todo_id]


# -- F. forwarded invitations, other employees and switching accounts -------------


def test_other_employee_and_smuggled_rows_execute_nothing(home):
    e = home
    g = e.g
    e.login()
    g.command("home_watch", on=True)
    todo = e.api.add_todo(TOPIC_A)
    todo_id = todo["todoId"]
    e.settle(g)
    assert [r["todoId"] for r in e.rows(g)] == [todo_id]
    # A second employee on another device with their own Vault, while the server smugly
    # includes the first employee's row in every inbox answer.
    e.api.add_device(OTHER, "device-b", "s-other")
    e.api.leak = [dict(e.api.todos[todo_id])]
    fake = type(e.c)()
    vault = Vault(e.path / "vault-b", e.e.store.codec)
    e.stores.append(vault)
    engine = Engine(vault, fake, e.clock)
    tea = engine.tea = Tea(vault, e.api, e.clock)
    tea.save(e.api.config("s-other"))
    tea.sync()
    gb = GroupClient(engine, e.clock, immediate)
    gb.command("home_watch", on=True)
    e.settle(gb)
    hv = e.view_home(gb)
    assert hv["connected"] is True and hv["rows"] == []
    assert calls(e.api, "room_inbox") and calls(e.api, "room_inbox")[-1]["roomId"] == ROOM
    # Trying the original employee's todo id is refused locally: no request, no action.
    ops_before = len(e.api.calls)
    with pytest.raises(Problem, match="待办已变化"):
        e.home_open(gb, ROOM, todo_id)
    with pytest.raises(Problem):
        gb.command("todo_decide", todoId=todo_id, action="reply", rev=1, text="替别人回答")
    with pytest.raises(Problem):
        gb.command("todo_decide", todoId=todo_id, action="useAgent", rev=1)
    assert calls(e.api, "room_decide") == [] and calls(e.api, "room_result") == []
    assert calls(e.api, "room_agent_bind") == []
    assert len(e.api.calls) == ops_before
    assert fake.sent == []
    # The first employee also cannot open a todo that is not in their own list.
    other_todo = e.api.add_todo(TOPIC_B, owner=OTHER)
    e.settle(g)
    with pytest.raises(Problem, match="待办已变化"):
        e.home_open(g, ROOM, other_todo["todoId"])
    assert calls(e.api, "room_decide") == []
    # No request ever carries a webpage ref or return path.
    for call in e.api.calls:
        assert "ref" not in call and "return" not in call
        assert call["op"] not in ("room_return", "return", "invite_return")


def test_switching_employee_clears_previous_home_rows_and_target(home):
    e = home
    g = e.g
    e.login()
    g.command("home_watch", on=True)
    todo = e.api.add_todo(TOPIC_A)
    todo_id = todo["todoId"]
    e.settle(g)
    e.probe(g)
    tid = e.new_thread()
    e.bind_topic(g, "A", TOPIC_A, tid)
    assert e.home_open(g, ROOM, todo_id)["stage"] == "review"
    e.settle(g)
    g.command("todo_save", todoId=todo_id, text="虚构旧员工草稿")
    e.settle(g)
    assert g.v2.homebook.open_target(IDENT)["todoId"] == todo_id
    assert e.view_home(g)["rows"]

    # Same process/Vault now logs in as another employee.
    e.api.add_device(OTHER, "device-b", "s-other")
    e.api.add_todo(TOPIC_B, owner=OTHER)
    e.e.tea.save(e.api.config("s-other"))
    e.e.tea.sync()
    g.wake()
    e.settle(g)
    assert g.identity == ["fixture", OTHER, "device-b"]
    assert g.v2.homebook.open_target(IDENT) is None
    hv = e.view_home(g)
    assert [r["todoId"] for r in hv["rows"]] == [
        t["todoId"] for t in e.api.todos.values() if t["ownerUid"] == OTHER
    ]
    assert todo_id not in [r["todoId"] for r in hv["rows"]]
    assert g.v2.inbox.room(IDENT, ROOM)["enabled"] is False
    assert g.v2.inbox.local(IDENT, ROOM, todo_id)["draft"] is None
    assert calls(e.api, "room_decide") == [] and calls(e.api, "room_result") == []


# -- G. offline / retry / repeated open: zero automatic execution ------------------


def test_repeated_open_switch_and_offline_never_send(home):
    e = home
    g = e.g
    e.login()
    g.command("home_watch", on=True)
    todo = e.api.add_todo(TOPIC_A)
    todo_id = todo["todoId"]
    e.settle(g)
    e.probe(g)
    tid = e.new_thread()
    agent = e.bind_topic(g, "A", TOPIC_A, tid)["agentId"]
    assert e.home_open(g, ROOM, todo_id)["stage"] == "review"
    e.settle(g)
    counts = {op: len(calls(e.api, op)) for op in ("room_decide", "room_result", "room_agent_bind", "room_inbox")}
    for _ in range(3):
        res = e.home_open(g, ROOM, todo_id)
        assert res["stage"] == "review"
    e.settle(g)
    assert len(calls(e.api, "room_inbox")) == counts["room_inbox"]
    assert len(calls(e.api, "room_agent_bind")) == counts["room_agent_bind"]
    assert calls(e.api, "room_decide") == [] and calls(e.api, "room_result") == []

    # Connection lost while polling: keep the last minimal rows, flag offline, zero sends.
    e.api.error = Offline("断网")
    e.advance(g, 31)
    hv = e.view_home(g)
    assert hv["offline"] is True and hv["notice"] == "网络异常，待办列表可能不是最新"
    assert [r["todoId"] for r in hv["rows"]] == [todo_id]
    res = e.home_open(g, ROOM, todo_id)
    assert res["stage"] == "review" and res["ai_allowed"] is False
    e.settle(g)
    assert calls(e.api, "room_decide") == [] and calls(e.api, "room_result") == []
    assert len(calls(e.api, "room_agent_bind")) == counts["room_agent_bind"] and e.c.sent == []
    e.api.error = None
    e.advance(g, 31)
    assert e.view_home(g)["offline"] is False and e.view_home(g)["notice"] == ""
    # Switching the selected binding/topic/room never answers the pending todo.
    other = f"{ROOM}/{agent}"
    g.command("select", key=other)
    e.settle(g)
    assert e.api.todos[todo_id]["state"] == "pending"
    assert calls(e.api, "room_decide") == [] and calls(e.api, "room_result") == []
    assert e.c.sent == []


# -- H. revoked / expired / gone cleanup -------------------------------------------


def test_revoked_or_expired_or_removed_rows_are_cleaned_without_decides(home):
    e = home
    g = e.g
    e.api.add_room(
        {
            "roomId": ROOM2,
            "label": "87654321",
            "state": "active",
            "revision": 1,
            "expiresAtMs": 4000000000000,
        }
    )
    e.login()
    g.command("home_watch", on=True)
    keep = e.api.add_todo(TOPIC_A, room=ROOM2)
    gone = e.api.add_todo(TOPIC_A, room=ROOM)
    e.settle(g)
    assert {r["todoId"] for r in e.rows(g)} == {keep["todoId"], gone["todoId"]}
    e.probe(g)
    tid = e.new_thread()
    e.bind_topic(g, "A", TOPIC_A, tid)
    assert e.home_open(g, ROOM, gone["todoId"])["stage"] == "review"
    e.settle(g)
    # Withdrawn: the next inbox poll drops the row and the saved target, keeping the other.
    e.api.set_todo(gone["todoId"], state="withdrawn")
    e.advance(g, 11)
    hv = e.view_home(g)
    assert [r["todoId"] for r in hv["rows"]] == [keep["todoId"]]
    assert hv["open"] is None and g.v2.homebook.open_target(IDENT) is None
    # Expired by time: filtered without a server state change.
    e.api.set_todo(keep["todoId"], expiresAtMs=int(e.clock.t * 1000) - 1)
    e.advance(g, 11)
    assert e.rows(g) == []
    assert calls(e.api, "room_decide") == [] and calls(e.api, "room_result") == []

    # A room that disappears from room_list drops all its rows and stops its polling.
    third = e.api.add_todo(TOPIC_A, room=ROOM2)
    e.api.set_todo(third["todoId"], expiresAtMs=4000000000000)
    e.advance(g, 11)
    assert [r["todoId"] for r in e.rows(g)] == [third["todoId"]]
    e.api.extra_rooms[:] = [r for r in e.api.extra_rooms if r["roomId"] != ROOM2]
    e.advance(g, 31)
    assert e.view_home(g)["rows"] == []
    assert ROOM2 not in g.v2.home_rooms
    before = len(calls(e.api, "room_inbox"))
    e.advance(g, 31)
    inbox_calls = [c for c in calls(e.api, "room_inbox")[before:] if c["roomId"] == ROOM2]
    assert inbox_calls == []


def test_removed_room_rows_leave_server_and_lift_cross_room_gate(home):
    e = home
    g = e.g
    e.api.add_room(
        {
            "roomId": ROOM2,
            "label": "87654321",
            "state": "active",
            "revision": 1,
            "expiresAtMs": 4000000000000,
        }
    )
    # ROOM2 carries the same identity's offline row without any local binding of its own.
    e.api.add_room_agent(ROOM2, availability="offline")
    e.login()
    g.command("home_watch", on=True)
    todo = e.api.add_todo(TOPIC_A)
    e.settle(g)
    e.probe(g)
    tid = e.new_thread()
    b_room = e.bind_topic(g, "A", TOPIC_A, tid)
    key = f"{ROOM}/{b_room['agentId']}"
    assert e.home_open(g, ROOM, todo["todoId"])["stage"] == "review"
    e.settle(g)
    # Both rooms polled: ROOM2's offline row makes the aggregate offline and gates ROOM.
    assert ROOM in g.v2.server and ROOM2 in g.v2.server
    assert g.v2._identity_availability(IDENT) == "offline"
    assert g.v2._gated(g.v2.bindings[key]) is True
    res = e.home_open(g, ROOM, todo["todoId"])
    assert res["stage"] == "review" and res["ai_allowed"] is False

    # ROOM2 leaves room_list: its stale rows must go, lifting the gate on the live ROOM binding.
    e.api.extra_rooms[:] = [r for r in e.api.extra_rooms if r["roomId"] != ROOM2]
    e.advance(g, 31)
    e.advance(g, 60)
    assert ROOM2 not in g.v2.server and ROOM2 not in g.v2.home_rooms
    assert ROOM in g.v2.server
    assert g.v2._identity_availability(IDENT) == "online"
    assert g.v2._gated(g.v2.bindings[key]) is False
    res = e.home_open(g, ROOM, todo["todoId"])
    assert res["stage"] == "review" and res["ai_allowed"] is True
    assert calls(e.api, "room_decide") == [] and calls(e.api, "room_result") == []


def test_gone_room_rows_leave_server_and_lift_cross_room_gate(home):
    e = home
    g = e.g
    e.api.add_room(
        {
            "roomId": ROOM2,
            "label": "87654321",
            "state": "active",
            "revision": 1,
            "expiresAtMs": 4000000000000,
        }
    )
    e.api.add_room_agent(ROOM2, availability="offline")
    e.login()
    g.command("home_watch", on=True)
    e.api.add_todo(TOPIC_A)
    e.settle(g)
    e.probe(g)
    tid = e.new_thread()
    b_room = e.bind_topic(g, "A", TOPIC_A, tid)
    key = f"{ROOM}/{b_room['agentId']}"
    e.settle(g)
    assert ROOM2 in g.v2.server
    assert g.v2._identity_availability(IDENT) == "offline"
    assert g.v2._gated(g.v2.bindings[key]) is True

    # ROOM2 starts answering 404: its cached rows are dropped and the surviving topic reopens.
    e.api.gone_rooms.add(ROOM2)
    e.advance(g, 16)
    assert ROOM2 not in g.v2.server and ROOM in g.v2.server
    assert g.v2._identity_availability(IDENT) == "online"
    assert g.v2._gated(g.v2.bindings[key]) is False
    assert calls(e.api, "room_decide") == [] and calls(e.api, "room_result") == []


def test_room_list_removal_drops_server_rows_and_lifts_gate(home):
    e = home
    g = e.g
    e.api.add_room(
        {
            "roomId": ROOM2,
            "label": "87654321",
            "state": "active",
            "revision": 1,
            "expiresAtMs": 4000000000000,
        }
    )
    e.api.add_room_agent(ROOM2, availability="offline")
    e.login()
    g.command("refresh")
    e.settle(g)
    e.probe(g)
    tid = e.new_thread()
    b_room = e.bind_topic(g, "A", TOPIC_A, tid)
    key = f"{ROOM}/{b_room['agentId']}"
    # Ordinary B04 multi-room path: ROOM2 negotiates collab rows that carry availability.
    g.v2.collab.add(ROOM2)
    g.command("refresh")
    e.settle(g)
    assert ROOM in g.v2.server and ROOM2 in g.v2.server
    assert g.v2._identity_availability(IDENT) == "offline"
    assert g.v2._gated(g.v2.bindings[key]) is True

    e.api.extra_rooms[:] = [r for r in e.api.extra_rooms if r["roomId"] != ROOM2]
    g.command("refresh")
    e.settle(g)
    assert ROOM2 not in g.v2.server and ROOM in g.v2.server
    assert g.v2._identity_availability(IDENT) == "online"
    assert g.v2._gated(g.v2.bindings[key]) is False
    assert calls(e.api, "room_decide") == [] and calls(e.api, "room_result") == []


# -- I. offline / rechecking across topics: AI off, manual reply and later stay ----


def test_offline_and_rechecking_gate_ai_but_keep_manual_reply_and_later(home):
    e = home
    g = e.g
    e.login()
    g.command("home_watch", on=True)
    todo_a = e.api.add_todo(TOPIC_A)
    e.settle(g)
    e.probe(g)
    tid_a, tid_c = e.new_thread(), e.new_thread()
    b_a = e.bind_topic(g, "A", TOPIC_A, tid_a)
    b_c = e.bind_topic(g, "C", TOPIC_B, tid_c)
    agent_a, agent_c = b_a["agentId"], b_c["agentId"]
    key_a, key_c = f"{ROOM}/{agent_a}", f"{ROOM}/{agent_c}"
    g.command("todo_enable", on=True, key=key_a)
    e.settle(g)
    assert g.v2.inbox.room(IDENT, ROOM)["enabled"] is True
    todo_a_id = todo_a["todoId"]

    # Binding A reports offline: aggregate offline; both bindings are gated.
    assert e.gate(agent_a, "offline") == "offline"
    assert g.v2._gated(g.v2.bindings[key_a]) is True and g.v2._gated(g.v2.bindings[key_c]) is True
    rev_a = e.api.todos[todo_a_id]["revision"]
    with pytest.raises(Problem, match="本机已离线"):
        g.command("todo_decide", key=key_a, todoId=todo_a_id, action="useAgent", rev=rev_a)
    with pytest.raises(Problem, match="本机已离线"):
        g.command("todo_decide", key=key_c, todoId=todo_a_id, action="useAgent", rev=rev_a)
    with pytest.raises(Problem, match="本机已离线"):
        g.command("todo_auto", key=key_a, todoId=todo_a_id, on=True, confirm=True)
    assert calls(e.api, "room_decide") == [] and g.v2.auto_once is None
    # Manual reply stays available on the offline binding: strict existing wire body.
    g.command("todo_decide", key=key_a, todoId=todo_a_id, action="reply", rev=rev_a, text="虚构人工答复")
    e.settle(g)
    decide = calls(e.api, "room_decide")[-1]
    assert set(decide) == DECIDE_KEYS_TEXT and decide["action"] == "reply"
    assert decide["text"] == "虚构人工答复" and decide["inviteId"] == todo_a_id
    assert e.api.todos[todo_a_id]["state"] == "done"

    # Rechecking also keeps manual `later` on the other topic while AI stays off.
    todo_b = e.api.add_todo(TOPIC_B)
    e.advance(g, 11)
    assert e.gate(agent_a, "rechecking") == "rechecking"
    todo_b_id = todo_b["todoId"]
    rev_b = e.api.todos[todo_b_id]["revision"]
    with pytest.raises(Problem, match="设备重连待核对"):
        g.command("todo_decide", key=key_c, todoId=todo_b_id, action="useAgent", rev=rev_b)
    with pytest.raises(Problem, match="设备重连待核对"):
        g.command("todo_auto", key=key_c, todoId=todo_b_id, on=True, confirm=True)
    assert len(calls(e.api, "room_decide")) == 1  # only the earlier manual reply
    g.command("todo_decide", key=key_c, todoId=todo_b_id, action="later", rev=rev_b)
    e.settle(g)
    later = calls(e.api, "room_decide")[-1]
    assert set(later) == DECIDE_KEYS_PLAIN and later["action"] == "later"
    assert e.api.todos[todo_b_id]["state"] == "later"

    # Revoked (from any topic) stops manual actions too; unknown availability fails closed.
    assert e.gate(agent_a, "revoked") == "revoked"
    todo_c = e.api.add_todo(TOPIC_B, state="pending")
    e.advance(g, 11)
    rev_c = e.api.todos[todo_c["todoId"]]["revision"]
    sent = len(calls(e.api, "room_decide"))
    with pytest.raises(Problem, match="授权已撤销"):
        g.command("todo_decide", key=key_c, todoId=todo_c["todoId"], action="reply", rev=rev_c, text="不应发出")
    with pytest.raises(Problem, match="授权已撤销"):
        g.command("todo_decide", key=key_c, todoId=todo_c["todoId"], action="decline", rev=rev_c)
    assert len(calls(e.api, "room_decide")) == sent
    g.v2.bindings[key_c]["availability"] = None
    with pytest.raises(Problem, match="设备状态待核对"):
        g.command("todo_decide", key=key_c, todoId=todo_c["todoId"], action="reply", rev=rev_c, text="不应发出")
    assert len(calls(e.api, "room_decide")) == sent

    # Back online everywhere: the gate lifts and the original todo/draft remain available.
    g.v2.bindings[key_c]["availability"] = "online"
    assert e.gate(agent_a, "online") == "online"
    assert not g.v2._gated(g.v2.bindings[key_a]) and not g.v2._gated(g.v2.bindings[key_c])
    g.command("todo_save", key=key_c, todoId=todo_c["todoId"], text="恢复在线后的草稿")
    assert g.v2.inbox.local(IDENT, ROOM, todo_c["todoId"])["draft"]["text"] == "恢复在线后的草稿"
    g.command("todo_auto", key=key_c, todoId=todo_c["todoId"], on=True, confirm=True)
    assert g.v2.auto_once == (ROOM, todo_c["todoId"])
    assert calls(e.api, "room_decide")[-1]["action"] == "later"  # only the manual later was sent


def test_other_device_revoked_row_does_not_block_manual_reply_and_later(home):
    e = home
    g = e.g
    e.login()
    g.command("home_watch", on=True)
    todo_a = e.api.add_todo(TOPIC_A)
    e.settle(g)
    e.probe(g)
    # The same employee on another device: one topicId=null, boundHere=false, revoked row.
    foreign = e.api.new_id()
    e.api.agents[foreign] = {
        "agentId": foreign,
        "alias": "B",
        "uid": OWNER,
        "device": "other-device",
        "mode": "review",
        "roleText": "评审",
        "position": 2,
        "consent": True,
        "state": "active",
        "legacy": False,
        "topics": [],
        "displayName": "虚构星火",
        "availability": "revoked",
    }
    tid_a = e.new_thread()
    b_a = e.bind_topic(g, "A", TOPIC_A, tid_a)
    key = f"{ROOM}/{b_a['agentId']}"
    g.command("todo_enable", on=True, key=key)
    e.advance(g, 16)
    rows = g.v2.server[ROOM]
    other = next(r for r in rows if r["agentId"] == foreign)
    assert other["topicId"] is None and other["boundHere"] is False
    assert other["availability"] == "revoked"
    assert any(r["agentId"] == b_a["agentId"] and r["availability"] == "online" for r in rows)
    assert g.v2._identity_availability(IDENT) == "online"
    assert g.v2._gated(g.v2.bindings[key]) is False

    todo_a_id = todo_a["todoId"]
    rev_a = e.api.todos[todo_a_id]["revision"]
    g.command("todo_decide", key=key, todoId=todo_a_id, action="reply", rev=rev_a, text="虚构人工答复")
    e.settle(g)
    decide = calls(e.api, "room_decide")[-1]
    assert decide["action"] == "reply" and decide["inviteId"] == todo_a_id
    assert e.api.todos[todo_a_id]["state"] == "done"

    todo_b = e.api.add_todo(TOPIC_A)
    e.advance(g, 11)
    rev_b = e.api.todos[todo_b["todoId"]]["revision"]
    g.command("todo_decide", key=key, todoId=todo_b["todoId"], action="later", rev=rev_b)
    e.settle(g)
    later = calls(e.api, "room_decide")[-1]
    assert later["action"] == "later" and later["inviteId"] == todo_b["todoId"]
    assert e.api.todos[todo_b["todoId"]]["state"] == "later"
    assert g.v2._identity_availability(IDENT) == "online"
    assert g.v2._gated(g.v2.bindings[key]) is False


def test_unattributed_and_legacy_revoked_rows_do_not_block_manual_reply(home):
    e = home
    g = e.g
    e.login()
    g.command("home_watch", on=True)
    todo = e.api.add_todo(TOPIC_A)
    e.settle(g)
    e.probe(g)
    tid = e.new_thread()
    b = e.bind_topic(g, "A", TOPIC_A, tid)
    key = f"{ROOM}/{b['agentId']}"
    g.command("todo_enable", on=True, key=key)
    e.settle(g)

    def revoked_row(agent_id, legacy):
        return parse_agent_row(
            {
                "agentId": agent_id,
                "alias": "B",
                "roleText": "评审",
                "state": "active",
                "position": 2,
                "boundHere": False,
                "legacy": legacy,
                "displayName": "虚构星火",
                "topicId": None,
                "availability": "revoked",
                "lastSeenAt": 1900000000000,
            }
        )

    # Another member's row smuggled into this room's cached rows...
    g.v2.server[ROOM].append(revoked_row(str(uuid.uuid4()), False))
    # ...and a stale pre-bind legacy snapshot carrying this binding's own agentId.
    g.v2.server[ROOM].append(revoked_row(b["agentId"], True))
    g.v2._apply_availability(g.v2.bindings[key])
    assert g.v2._identity_availability(IDENT) == "online"
    assert g.v2._gated(g.v2.bindings[key]) is False
    todo_id = todo["todoId"]
    rev = e.api.todos[todo_id]["revision"]
    g.command("todo_decide", key=key, todoId=todo_id, action="reply", rev=rev, text="虚构人工答复")
    e.settle(g)
    decide = calls(e.api, "room_decide")[-1]
    assert decide["action"] == "reply" and decide["inviteId"] == todo_id
    assert e.api.todos[todo_id]["state"] == "done"


def test_own_revoked_topic_still_blocks_manual_reply_and_later(home):
    e = home
    g = e.g
    e.login()
    g.command("home_watch", on=True)
    todo = e.api.add_todo(TOPIC_B)
    e.settle(g)
    e.probe(g)
    tid_a, tid_c = e.new_thread(), e.new_thread()
    b_a = e.bind_topic(g, "A", TOPIC_A, tid_a)
    b_c = e.bind_topic(g, "C", TOPIC_B, tid_c)
    key_a, key_c = f"{ROOM}/{b_a['agentId']}", f"{ROOM}/{b_c['agentId']}"
    g.command("todo_enable", on=True, key=key_c)
    e.settle(g)
    assert g.v2._identity_availability(IDENT) == "online"
    # One own binding on this device reports revoked: every manual action stays refused.
    assert e.gate(b_a["agentId"], "revoked") == "revoked"
    assert g.v2._gated(g.v2.bindings[key_a]) is True and g.v2._gated(g.v2.bindings[key_c]) is True
    todo_id = todo["todoId"]
    rev = e.api.todos[todo_id]["revision"]
    sent = len(calls(e.api, "room_decide"))
    with pytest.raises(Problem, match="授权已撤销"):
        g.command("todo_decide", key=key_c, todoId=todo_id, action="reply", rev=rev, text="不应发出")
    with pytest.raises(Problem, match="授权已撤销"):
        g.command("todo_decide", key=key_c, todoId=todo_id, action="later", rev=rev)
    assert len(calls(e.api, "room_decide")) == sent
    assert e.api.todos[todo_id]["state"] == "pending"


def test_invalid_home_responses_fail_closed_with_zero_writes(home):
    e = home
    g = e.g
    e.login()
    g.command("home_watch", on=True)
    todo = e.api.add_todo(TOPIC_A)
    e.settle(g)
    assert [r["todoId"] for r in e.rows(g)] == [todo["todoId"]]
    orig = e.api.post

    def broken(path, secret, body):
        out = orig(path, secret, body)
        if body["op"] == "room_inbox":
            out = {"invitations": [dict(out["invitations"][0], draft={"text": "x"})], "waiting": None}
        return out

    e.api.post = broken
    e.advance(g, 11)
    hv = e.view_home(g)
    assert hv["rows"] == [] and hv["notice"] == "待办数据格式异常，已暂停显示"
    assert calls(e.api, "room_decide") == [] and calls(e.api, "room_result") == []
    e.api.post = orig

    # A room_agents answer that is not a valid collab row also fails closed for that room.
    g.command("home_refresh")
    e.settle(g)

    def bad_agents(path, secret, body):
        out = orig(path, secret, body)
        if body["op"] == "room_agents":
            out = {
                "agentsV2": True,
                "collabV1": True,
                "agents": [
                    {
                        "agentId": "12345678-1234-4123-a123-123456789ab1",
                        "alias": "A",
                        "roleText": "评审",
                        "state": "active",
                        "position": 1,
                        "boundHere": True,
                        "legacy": False,
                        "displayName": "虚构星火",
                        "topicId": TOPIC_A,
                        "availability": "sleepy",
                        "lastSeenAt": 1900000000000,
                    }
                ],
            }
        return out

    e.api.post = bad_agents
    e.advance(g, 31)
    hv = e.view_home(g)
    assert hv["rows"] == []
    assert hv["notice"] == "待办数据格式异常，已暂停显示"
    assert calls(e.api, "room_decide") == [] and calls(e.api, "room_result") == []
    e.api.post = orig


# -- J. privacy: sealed target, drafts and views never leak to the wire ------------


def test_private_draft_and_target_stay_out_of_wire_and_home_views(home):
    e = home
    g = e.g
    e.login()
    g.command("home_watch", on=True)
    todo = e.api.add_todo(TOPIC_A)
    todo_id = todo["todoId"]
    e.settle(g)
    e.probe(g)
    tid = e.new_thread()
    e.bind_topic(g, "A", TOPIC_A, tid)
    assert e.home_open(g, ROOM, todo_id)["stage"] == "review"
    e.settle(g)
    secret = "虚构私稿哨兵：茶室折页要用米白宣纸"
    g.command("todo_save", todoId=todo_id, text=secret)
    e.settle(g)
    top = g.view()
    home_blob = json.dumps(
        {
            "home": top["home"],
            "message": top.get("message", ""),
            "notice": top.get("notice", ""),
            "status": top.get("status", ""),
        },
        ensure_ascii=False,
    )
    for forbidden in (secret, tid, "requestId"):
        assert forbidden not in home_blob
        assert secret not in top.get("message", "")
        for call in e.api.calls:
            assert secret not in json.dumps(call, ensure_ascii=False)
            assert tid not in json.dumps(call, ensure_ascii=False)
    assert tid not in json.dumps(e.view_home(g), ensure_ascii=False)
    # The local draft remains only in the private inbox view of its owner.
    assert g.view()["inbox"]["todos"][0]["draft"]["text"] == secret
    assert e.no_sends(g) or calls(e.api, "room_agent_bind")
    assert calls(e.api, "room_decide") == [] and calls(e.api, "room_result") == []


# -- service hooks: login wakes the poll, revoke clears the current identity -------


def test_service_tea_sync_wakes_home_and_tea_revoke_clears_only_current(home, tmp_path):
    e = home
    g = e.g
    svc = Service(tmp_path / "svc", e.c, e.api)
    svc.engine = e.e
    svc.group = g
    g.command("home_watch", on=True)
    # tea_sync requires a pending browser login; the double starts with none, so emulate
    # the moment the config already carries uid (as Tea.sync sees after the browser step).
    e.e.tea.config = {"site": e.api.site, "uid": OWNER, "id": "device", "secret": "test", "pub": "pub"}
    e.e.tea.connected = True
    svc.dispatch("tea_sync", {})
    assert e.e.tea.info is not None
    e.settle(g)
    assert g.protocol == "v2"
    todo = e.api.add_todo(TOPIC_A)
    e.advance(g, 11)
    assert [r["todoId"] for r in e.rows(g)] == [todo["todoId"]]
    e.probe(g)
    tid = e.new_thread()
    e.bind_topic(g, "A", TOPIC_A, tid)
    e.advance(g, 11)
    assert e.home_open(g, ROOM, todo["todoId"])["stage"] == "review"
    e.settle(g)
    assert g.v2.homebook.open_target(IDENT)["todoId"] == todo["todoId"]
    svc.dispatch("tea_revoke", {})
    assert g.v2.homebook.open_target(IDENT) is None
    assert e.view_home(g)["rows"] == [] and e.view_home(g)["open"] is None
    assert e.e.tea.connected is False
    assert calls(e.api, "room_decide") == [] and calls(e.api, "room_result") == []


def test_home_limit_and_defaults_are_bounded():
    assert HOME_OPEN_LIMIT == 50
    assert set(HOME_STATES) == {"pending", "later", "accepted"}
    assert set(HOME_TERMINAL) == {"declined", "withdrawn", "expired", "done"}
    assert RESUME_STAGES == ("login", "codex", "session", "choose", "review", "blocked")
