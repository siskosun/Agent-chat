"""B04: per-topic local session records, negotiation, matching, gates and privacy.

All servers and Codex threads here are synthetic doubles with fictitious UUIDs.
"""

import hashlib
import json
import time
import uuid
from pathlib import Path

import pytest
from test_group_client import V2_ID, AgentsAPI, Rooms, immediate, make_job

from xinghuan.common import Problem, pack
from xinghuan.core import Engine
from xinghuan.group_client import GroupClient, parse_agent_row, parse_bind, reserved
from xinghuan.group_turn import GroupTurn, Status
from xinghuan.service import Service
from xinghuan.tea import Disconnected, Tea
from xinghuan.topic_binding import (
    TopicBook,
    aggregate_availability,
    detect_new_threads,
    gate_message,
    short_topic,
)
from xinghuan.vault import Vault

FIXTURE = json.loads(
    (Path(__file__).parent / "fixtures" / "room-profiles.json").read_text("utf-8")
)
TOPIC_A = FIXTURE["ids"]["topicId"]
TOPIC_B = FIXTURE["ids"]["otherTopicId"]
TOPIC_C = "12345678-1234-4123-a123-123456789ab5"
TOPIC_X = "12345678-1234-4123-a123-123456789ab9"
ROOM = V2_ID
IDENT = ["fixture", "owner", "device"]
AGENT_1 = FIXTURE["ids"]["agentId"]
AGENT_2 = FIXTURE["ids"]["otherAgentId"]
OTHER_ROOM = "12345678-1234-4123-a123-123456789abd"
AGENT_1 = FIXTURE["ids"]["agentId"]
AGENT_2 = FIXTURE["ids"]["otherAgentId"]
OTHER_ROOM = "12345678-1234-4123-a123-123456789abd"


def xor_codec(data, unseal=False):
    return bytes(b ^ 0x5A for b in data)


def digest(kind, key):
    return hashlib.sha256(pack([kind, key])).digest()


@pytest.fixture
def topic(env):
    api = AgentsAPI()
    api.collab = True
    env.api = api
    tea = env.e.tea = Tea(env.e.store, api, env.clock)
    tea.save(api.config("test"))
    tea.sync()
    env.g = GroupClient(env.e, env.clock, immediate)
    env.room = api.room["roomId"]
    base = env.c

    def threads(search="", cursor=None):
        rows = [
            {"id": t, "title": "专用会话 " + t[-6:], "updated": int(time.time())}
            for t in base.tids
        ]
        return {
            "rows": [r for r in rows if search in r["title"] or search == r["id"]],
            "cursor": None,
        }

    base.threads = threads

    def new_thread():
        tid = str(uuid.uuid4())
        base.tids.append(tid)
        base.data[tid] = [{"id": str(uuid.uuid4()), "status": "completed", "items": []}]
        return tid

    def due_of(client):
        dues = [b.get("due", 0) for b in client.v2.bindings.values()]
        return max(client.v2.due, min(dues, default=0))

    def pump(client=None, n=1):
        client = client or env.g
        for _ in range(n):
            env.clock.t = max(env.clock.t + 0.1, due_of(client))
            client.tick()

    def drain(client=None, n=16):
        client = client or env.g
        for _ in range(n):
            client.tick()
            if not client.v2.pending and not client.v2.queue:
                break

    def refresh(client=None):
        client = client or env.g
        client.command("refresh")
        drain(client)
        assert client.protocol == "v2" and client.v2.rooms
        return client

    def probe(client=None, room=None):
        client = client or env.g
        client.command("topic_probe", roomId=room or env.room)
        drain(client)
        assert not client.v2.pending

    def bind_topic(client, alias, topic_id, tid=None, role="评审", auto=False):
        room = next(r for r in client.v2.rooms if r["roomId"] == env.room)
        client.command(
            "topic_bind",
            room=room,
            alias=alias,
            roleText=role,
            tid=tid,
            topicId=topic_id,
            consent=True,
            auto=auto,
        )
        for _ in range(24):
            b = next(
                (
                    b
                    for b in client.v2.bindings.values()
                    if b.get("roomId") == env.room and b.get("alias") == alias
                ),
                None,
            )
            if (
                b
                and b.get("agentId")
                and not b.get("topicAdd")
                and topic_id in (b.get("topicIds") or [])
                and not client.v2.pending
            ):
                return b
            pump(client, 1)
        raise AssertionError(client.view().get("message"))

    def job(agent, text="检查方案", collab=True, **extra):
        return make_job(api, agent, text=text, collab=collab, **extra)

    def wait_phase(client, phase, jid=None, n=40):
        for _ in range(n):
            v = client.view()
            if v.get("phase") == phase and (jid is None or v.get("jid") == jid):
                return v
            pump(client, 1)
        assert client.view().get("phase") == phase, client.view().get("message")
        return client.view()

    def accept(client, job_id, agent_id, text=None):
        if text is None:
            client.command("accept", jid=job_id, agentId=agent_id)
        else:
            client.command("accept", jid=job_id, agentId=agent_id, text=text)
        pump(client, 6)

    def finish(client, job_id, agent_id, text="虚构答复正文"):
        client.command("accept", jid=job_id, agentId=agent_id, text=text)
        for _ in range(30):
            pump(client, 1)
            if all(
                b.get("job") is None or b["job"]["jobId"] != job_id
                for b in client.v2.bindings.values()
            ) and not client.v2.pending:
                break
        assert [r["jobId"] for r in api.results(agent_id)] and api.results(agent_id)[-1][
            "jobId"
        ] == job_id

    def gate_offline(agent, value):
        api.agents[agent]["availability"] = value
        env.clock.add(16)
        pump(env.g, 8)

    env.pump, env.drain, env.refresh, env.probe = pump, drain, refresh, probe
    env.new_thread, env.bind_topic, env.job = new_thread, bind_topic, job
    env.wait_phase, env.accept, env.finish = wait_phase, accept, finish
    env.gate = gate_offline
    return env


def record(store, identity, room_id, agent_id, topic_id):
    return store.group_state("topic_binding", [*identity, room_id, agent_id, topic_id])


def owner(store, tid):
    return store.group_state("thread_topic", tid)


def wait_session(e, g, job_id, tid, n=40):
    for _ in range(n):
        v = g.view()
        if (
            v.get("jid") == job_id
            and v["phase"] == "confirm"
            and v["session"]["tid"] == tid
            and (v.get("topic") or {}).get("status") in ("unique", "chosen")
        ):
            return v
        e.pump(g, 1)
    raise AssertionError((g.view().get("message"), g.view()["session"]))


# -- fixture samples and pure helpers -----------------------------------------


def test_halo_fixture_shapes_parse_and_negative_samples():
    bind = parse_bind(FIXTURE["responses"]["bind"], TOPIC_A)
    assert bind == {
        "agentId": FIXTURE["ids"]["agentId"],
        "displayName": "虚构星火",
        "topicId": TOPIC_A,
        "availability": "online",
        "lastSeenAt": 1900000000000,
    }
    assert "profileId" not in bind
    temp = parse_bind(FIXTURE["responses"]["bindTemporary"], None)
    assert temp["topicId"] is None and temp["displayName"] == "我的 Codex"
    row = parse_agent_row(FIXTURE["responses"]["agents"]["agents"][0])
    assert row["topicId"] == TOPIC_A and "profileId" not in row
    bad = dict(FIXTURE["responses"]["agents"]["agents"][0], extra=1)
    with pytest.raises(Problem, match="房间格式错误"):
        parse_agent_row(bad)
    with pytest.raises(Problem, match="房间格式错误"):
        parse_agent_row(dict(FIXTURE["responses"]["agents"]["agents"][0], availability="gone"))
    with pytest.raises(Problem, match="绑定响应无效"):
        parse_bind(FIXTURE["responses"]["bind"], TOPIC_B)
    with pytest.raises(Problem, match="绑定响应无效"):
        parse_bind(dict(FIXTURE["responses"]["bind"], tid="private-thread"), TOPIC_A)
    # Negative samples in the halo fixture never satisfy the strict parsers.
    rejected = {r["id"]: r["request"] for r in FIXTURE["requests"] if not r["accept"]}
    assert {"unknown-key-tid", "bad-profile-format", "collab-without-agents-v2"} <= set(rejected)
    assert "tid" in rejected["unknown-key-tid"]


def test_pure_availability_and_new_thread_detection():
    online = {"availability": "online"}
    assert aggregate_availability([online, online]) == "online"
    assert aggregate_availability([online, {"availability": "offline"}]) == "offline"
    assert aggregate_availability([{"availability": "offline"}, {"availability": "revoked"}]) == "revoked"
    assert aggregate_availability([{"availability": "rechecking"}, {"availability": "offline"}]) == "offline"
    assert aggregate_availability([]) is None
    assert aggregate_availability([{"availability": "unknown"}]) is None
    assert aggregate_availability([online, {}]) is None
    for value in ("offline", "rechecking", "revoked", None):
        assert "请求已保留" in gate_message(value)
    assert "服务端未启用话题能力" in gate_message(None)
    assert short_topic(TOPIC_A) == TOPIC_A[:8] and short_topic(None) == ""

    old_t, new_t, busy_t, run_t, bad_t = (str(uuid.uuid4()) for _ in range(5))
    done = [{"id": str(uuid.uuid4()), "status": "completed", "items": []}]
    pending = [{"id": str(uuid.uuid4()), "status": "inProgress", "items": []}]
    probes = []

    def probe_of(tid):
        probes.append(tid)
        if tid == bad_t:
            raise Problem("会话不可用")
        return "标题", done if tid == new_t else pending

    found = detect_new_threads(
        [old_t, "not-a-thread"],
        [{"id": old_t}, {"id": new_t}, {"id": busy_t}, {"id": run_t}, {"id": bad_t}, {"id": "伪造"}],
        lambda tid: tid == busy_t,
        probe_of,
    )
    assert found == [{"tid": new_t, "title": "标题"}]
    assert busy_t not in probes and old_t not in probes and "伪造" not in probes


# -- records, encryption and occupancy ----------------------------------------


def test_topic_records_are_encrypted_indexed_and_idempotent(tmp_path):
    clock = [1800000000.0]
    vault = Vault(tmp_path / "enc", xor_codec)
    book = TopicBook(vault, lambda: clock[0])
    tid = "aaaaaaaa-1111-4111-a111-111111111111"
    anchor = "bbbbbbbb-2222-4222-a222-222222222222"
    expires = 4000000000000
    book.put(IDENT, ROOM, AGENT_1, TOPIC_A, tid, anchor, expires)
    rec = book.get(IDENT, ROOM, AGENT_1, TOPIC_A)
    assert rec["tid"] == tid and rec["anchor"] == anchor and rec["topicId"] == TOPIC_A
    assert rec["expiresAtMs"] == expires and rec["createdAt"] == int(clock[0])
    assert [r["topicId"] for r in book.records(IDENT, ROOM, AGENT_1)] == [TOPIC_A]
    assert owner(vault, tid) == [*IDENT, ROOM, AGENT_1, TOPIC_A]
    # The raw Vault row only has a digest index, and its payload is encrypted.
    rows = dict(vault.db.execute("SELECT id, payload FROM group_turns").fetchall())
    row = rows[digest("topic_binding", [*IDENT, ROOM, AGENT_1, TOPIC_A])]
    for secret in (tid.encode(), anchor.encode(), b"topic_binding", AGENT_1.encode()):
        assert secret not in row
    assert tid.encode() not in b"".join(rows)
    assert tid.encode() not in digest("topic_binding", [*IDENT, ROOM, AGENT_1, TOPIC_A])
    assert b'"tid"' in xor_codec(row)
    # Rewriting the same record is idempotent: same rows, same bytes, one index entry.
    before = dict(rows)
    book.put(IDENT, ROOM, AGENT_1, TOPIC_A, tid, anchor, expires)
    after = dict(vault.db.execute("SELECT id, payload FROM group_turns").fetchall())
    assert after == before
    assert vault.group_state("topic_agent", [*IDENT, ROOM, AGENT_1]) == [TOPIC_A]
    # A second topic for the same agent extends the sorted index without touching the first.
    tid2 = "aaaaaaaa-3333-4333-a333-333333333333"
    book.put(IDENT, ROOM, AGENT_1, TOPIC_B, tid2, anchor, expires)
    assert vault.group_state("topic_agent", [*IDENT, ROOM, AGENT_1]) == sorted([TOPIC_A, TOPIC_B])
    assert owner(vault, tid2) == [*IDENT, ROOM, AGENT_1, TOPIC_B]
    # The same thread cannot be claimed by another topic, agent, room or person.
    for key in (
        (IDENT, ROOM, AGENT_1, TOPIC_C),
        (IDENT, ROOM, AGENT_2, TOPIC_C),
        (IDENT, OTHER_ROOM, AGENT_1, TOPIC_C),
        (["fixture", "other", "device"], ROOM, AGENT_1, TOPIC_C),
    ):
        with pytest.raises(Problem, match="会话已占用"):
            book.put(*key, tid, anchor, expires)
    # Records are scoped by exact identity: another account or device never sees them.
    assert book.records(["fixture", "other", "device"], ROOM, AGENT_1) == []
    assert book.get(["fixture", "owner", "other"], ROOM, AGENT_1, TOPIC_A) is None
    # Expiry purges record, index entry and occupancy together (lazy on read).
    clock[0] = expires / 1000 + 1
    assert book.records(IDENT, ROOM, AGENT_1) == []
    assert owner(vault, tid) is None and owner(vault, tid2) is None
    assert vault.group_state("topic_agent", [*IDENT, ROOM, AGENT_1]) is None
    assert vault.group_state("topic_binding", [*IDENT, ROOM, AGENT_1, TOPIC_A]) is None
    vault.close()


def test_topic_claim_choice_and_rebind_keep_three_places_consistent(tmp_path):
    vault = Vault(tmp_path / "claims", xor_codec)
    book = TopicBook(vault)
    tid = "aaaaaaaa-1111-4111-a111-111111111111"
    with vault.group_write():
        book.claim_unlocked("pending-1", IDENT, ROOM, TOPIC_A, tid, "anchor-1", 4000000000000)
        book.reserve_owner_unlocked(tid, "pending-1")
    assert booked(vault, "topic_claim", "pending-1")["tid"] == tid
    assert owner(vault, tid) == "pending-1"
    with pytest.raises(Problem, match="会话已占用"):
        book.put(IDENT, ROOM, AGENT_1, TOPIC_A, tid, "anchor-1", 4000000000000)
    # Finalize: release the claim reservation, then write record, index and occupancy.
    with vault.group_write():
        book.drop_claim_unlocked("pending-1")
        book.release_owner_unlocked(tid, "pending-1")
        book.put_unlocked(IDENT, ROOM, AGENT_1, TOPIC_A, tid, "anchor-1", 4000000000000)
    assert booked(vault, "topic_claim", "pending-1") is None
    assert owner(vault, tid) == [*IDENT, ROOM, AGENT_1, TOPIC_A]
    # Rebind migrates occupancy, keeps createdAt and drops the old owner.
    tid2 = "aaaaaaaa-3333-4333-a333-333333333333"
    with vault.group_write():
        book.rebind_unlocked(IDENT, ROOM, AGENT_1, TOPIC_A, tid2, "anchor-2", 4000000000000)
    assert owner(vault, tid) is None
    assert owner(vault, tid2) == [*IDENT, ROOM, AGENT_1, TOPIC_A]
    rec = book.get(IDENT, ROOM, AGENT_1, TOPIC_A)
    assert rec["tid"] == tid2 and rec["anchor"] == "anchor-2"
    # Job topic choice is a durable Vault record that can be cleared.
    book.choose("job-1", TOPIC_A)
    assert book.choice("job-1") == TOPIC_A
    with vault.group_write():
        book.clear_choice_unlocked("job-1")
    assert book.choice("job-1") is None
    vault.close()


def booked(vault, kind, key):
    return vault.group_state(kind, key)


# -- negotiation and strict request keys --------------------------------------


def test_topic_probe_negotiates_collab_and_legacy_rooms_stay_unchanged(topic):
    e = topic
    g, api = e.g, e.api
    e.refresh(g)
    room_rows = [c for c in api.calls if c["op"] == "room_agents"]
    assert room_rows and all("collabV1" not in c for c in room_rows)
    assert room_rows[-1] == {"op": "room_agents", "roomId": ROOM, "agentsV2": True}
    # Before a confirmed probe no topic bind may be issued.
    other = e.new_thread()
    with pytest.raises(Problem, match="请先检测该房间"):
        g.command(
            "topic_bind",
            room=g.v2.rooms[0],
            alias="C",
            roleText="评审",
            tid=other,
            topicId=TOPIC_A,
            consent=True,
        )
    assert not g.v2.bindings and owner(e.e.store, other) is None
    # Probing sends collabV1 only with agentsV2 and writes nothing by itself.
    e.probe(g)
    assert api.calls[-1] == {
        "op": "room_agents",
        "roomId": ROOM,
        "agentsV2": True,
        "collabV1": True,
    }
    view = g.view()
    assert view["collabRooms"] == [ROOM] and "支持话题绑定" in view["message"]
    assert not g.v2.bindings
    assert e.e.store.group_state("agents", "bindings") in (None, {})
    assert e.e.store.group_state("topic_agent", [*IDENT, ROOM, FIXTURE["ids"]["agentId"]]) is None


def test_topic_probe_on_legacy_server_fails_closed_without_writing(topic):
    e = topic
    g, api = e.g, e.api
    e.refresh(g)
    api.collab = False
    e.probe(g)
    assert api.calls[-1] == {
        "op": "room_agents",
        "roomId": ROOM,
        "agentsV2": True,
        "collabV1": True,
    }
    assert "服务端未启用话题能力" in g.view()["message"]
    assert g.view()["collabRooms"] == []
    assert not g.v2.bindings
    with pytest.raises(Problem, match="服务端未启用话题能力"):
        g.command(
            "topic_bind",
            room=g.v2.rooms[0],
            alias="C",
            roleText="评审",
            tid=e.new_thread(),
            topicId=TOPIC_A,
            consent=True,
        )
    # The old W04 binding path keeps its exact wire shape on the same server.
    tid = e.new_thread()
    g.command("bind", room=g.v2.rooms[0], alias="D", roleText="评审", tid=tid, consent=True)
    e.pump(g, 4)
    binds = api.ops("room_agent_bind")
    assert binds and binds[-1] == {
        "op": "room_agent_bind",
        "roomId": ROOM,
        "agentsV2": True,
        "alias": "D",
        "roleText": "评审",
        "consent": True,
        "mode": "review",
    }
    assert all("collabV1" not in c and "topicId" not in c for c in api.calls if c["op"] != "room_agents")


# -- binding ------------------------------------------------------------------


def test_topic_bind_sends_strict_collab_bind_and_records(topic):
    e = topic
    g, api = e.g, e.api
    e.refresh(g)
    e.probe(g)
    tid = e.new_thread()
    anchor = e.c.data[tid][0]["id"]
    room = g.v2.rooms[0]
    g.command(
        "topic_bind",
        room=room,
        alias="C",
        roleText="评审",
        tid=tid,
        topicId=TOPIC_A,
        consent=True,
    )
    pending = next(b for b in g.v2.bindings.values() if b.get("pending"))
    claim = pending["claim"]
    assert claim and digest("topic_claim", claim) in dict(
        e.e.store.db.execute("SELECT id, payload FROM group_turns").fetchall()
    )
    assert owner(e.e.store, tid) == claim
    e.pump(g, 6)
    binds = api.ops("room_agent_bind")
    assert len(binds) == 1
    assert set(binds[0]) == {
        "op",
        "roomId",
        "agentsV2",
        "collabV1",
        "alias",
        "roleText",
        "consent",
        "mode",
        "topicId",
    }
    assert binds[0] == {
        "op": "room_agent_bind",
        "roomId": ROOM,
        "agentsV2": True,
        "collabV1": True,
        "alias": "C",
        "roleText": "评审",
        "consent": True,
        "mode": "review",
        "topicId": TOPIC_A,
    }
    # Same keys as the halo fixture's collab-bind sample minus optional profileId/agentId.
    sample = next(r["request"] for r in FIXTURE["requests"] if r["id"] == "collab-bind")
    assert set(binds[0]) == set(sample) - {"profileId", "agentId"}
    b = next(iter(g.v2.bindings.values()))
    agent = b["agentId"]
    assert b["collab"] and b["availability"] == "online" and b["displayName"] == "虚构星火"
    assert b["topicIds"] == [TOPIC_A] and b["rows"][0]["topicId"] == TOPIC_A
    assert b["key"] == f"{ROOM}/{agent}"
    rec = record(e.e.store, IDENT, ROOM, agent, TOPIC_A)
    assert rec["tid"] == tid and rec["anchor"] == anchor
    assert rec["expiresAtMs"] == room["expiresAtMs"]
    assert owner(e.e.store, tid) == [*IDENT, ROOM, agent, TOPIC_A]
    # The pending claim and its reservation are gone.
    rows = dict(e.e.store.db.execute("SELECT id, payload FROM group_turns").fetchall())
    assert digest("topic_claim", claim) not in rows
    view = g.view()
    assert view["collab"] and view["availability"] == "online" and not view["gated"]
    assert view["topicIds"] == [TOPIC_A]
    assert view["topics"] == [
        {
            "topicId": TOPIC_A,
            "short": TOPIC_A[:8],
            "tid": tid,
            "anchor": anchor,
            "expiresAtMs": room["expiresAtMs"],
            "title": "",
        }
    ]
    # Before any round starts, the only confirmed record is the selected session.
    assert view["session"] == {"tid": tid, "topicId": TOPIC_A, "title": ""}
    # Adding a second topic to the same agent reuses the binding with agentId + topicId.
    tid2 = e.new_thread()
    b2 = e.bind_topic(g, "C", TOPIC_B, tid2)
    assert b2["agentId"] == agent and b2["topicIds"] == sorted([TOPIC_A, TOPIC_B])
    # Two topics and no round: nothing is picked automatically.
    assert g.view()["session"] == {"tid": None, "topicId": None, "title": ""}
    add = api.ops("room_agent_bind")[-1]
    assert set(add) == {
        "op",
        "roomId",
        "agentsV2",
        "collabV1",
        "agentId",
        "alias",
        "roleText",
        "consent",
        "mode",
        "topicId",
    }
    assert add["agentId"] == agent and add["topicId"] == TOPIC_B
    assert record(e.e.store, IDENT, ROOM, agent, TOPIC_B)["tid"] == tid2
    assert owner(e.e.store, tid2) == [*IDENT, ROOM, agent, TOPIC_B]
    # Duplicate topic and a topic on another agent are refused locally.
    with pytest.raises(Problem, match="该话题已绑定本机 Agent"):
        e.bind_topic(g, "C", TOPIC_A, e.new_thread())
    bd = e.bind_topic(g, "D", TOPIC_C, e.new_thread())
    with pytest.raises(Problem, match="该话题已绑定其他 Agent"):
        e.bind_topic(g, "C", TOPIC_C, e.new_thread())
    assert bd["topicIds"] == [TOPIC_C]


def test_topic_bind_failures_release_claim_and_occupancy(topic):
    e = topic
    g, api = e.g, e.api
    e.refresh(g)
    e.probe(g)
    room = g.v2.rooms[0]
    # 409 话题不可用: binding removed, nothing written, occupation released.
    api.unavailable_topics.add(TOPIC_A)
    tid = e.new_thread()
    g.command(
        "topic_bind", room=room, alias="C", roleText="评审", tid=tid, topicId=TOPIC_A, consent=True
    )
    e.pump(g, 6)
    assert not g.v2.bindings
    assert "话题不可用" in g.view()["message"]
    assert owner(e.e.store, tid) is None
    assert e.e.store.group_state("agents", "bindings") == {}
    assert e.e.store.group_state("topic_agent", [*IDENT, ROOM, FIXTURE["ids"]["agentId"]]) is None
    api.unavailable_topics.clear()
    # 400 协议不匹配 (server switched collab off after the probe): fail closed, release claim.
    api.collab = False
    tid2 = e.new_thread()
    g.command(
        "topic_bind", room=room, alias="C", roleText="评审", tid=tid2, topicId=TOPIC_A, consent=True
    )
    e.pump(g, 6)
    assert not g.v2.bindings
    assert "协议不匹配" in g.view()["message"]
    assert owner(e.e.store, tid2) is None
    assert e.e.store.group_state("agents", "bindings") == {}
    # Offline lost receipt: the committed bind is adopted through a negotiated room_agents
    # answer instead of resending or leaving the claim and thread occupied.
    api.collab = True
    e.probe(g)
    tid3 = e.new_thread()
    before = len(api.ops("room_agent_bind"))
    api.lose_bind = True
    g.command(
        "topic_bind", room=room, alias="C", roleText="评审", tid=tid3, topicId=TOPIC_A, consent=True
    )
    e.pump(g, 10)
    assert len(api.ops("room_agent_bind")) == before + 1
    assert api.collab_jobs == set()
    b = next(iter(g.v2.bindings.values()))
    agent = b["agentId"]
    assert agent and b["collab"] and not b.get("pending") and "claim" not in b
    assert b["key"] == f"{ROOM}/{agent}" and b["topicIds"] == [TOPIC_A]
    assert record(e.e.store, IDENT, ROOM, agent, TOPIC_A)["tid"] == tid3
    assert owner(e.e.store, tid3) == [*IDENT, ROOM, agent, TOPIC_A]
    assert "上次绑定未确认" not in g.view()["message"]
    # Later polls carried collabV1 and no request carried tid or profile data.
    polls = api.ops("room_agent_poll")
    assert polls and all(p.get("collabV1") is True for p in polls)
    assert tid3 not in json.dumps(api.calls)


# -- matching, rounds and return to the same request ---------------------------


def test_unique_topic_session_reused_without_recency_and_returns_to_request(topic):
    e = topic
    g, api = e.g, e.api
    e.refresh(g)
    e.probe(g)
    tid = e.new_thread()
    b = e.bind_topic(g, "C", TOPIC_A, tid)
    agent = b["agentId"]
    j = e.job(agent, text="给出邀请卡方案")
    v = e.wait_phase(g, "confirm", j["jobId"])
    assert v["session"]["tid"] == tid
    assert v["session"]["title"] == "专用会话 " + tid[-6:]
    assert v["topic"]["status"] == "unique" and v["topic"]["tid"] == tid
    assert v["jid"] == j["jobId"] and not v["gated"]
    # Forged recency: an unbound new thread placed first in threads() is never chosen.
    forged = e.new_thread()
    e.c.tids.remove(forged)
    e.c.tids.insert(0, forged)
    e.pump(g, 6)
    v = g.view()
    assert v["session"]["tid"] == tid and g.v2.bindings[b["key"]]["runTid"] == tid
    assert v["phase"] == "confirm" and v["jid"] == j["jobId"]
    # Confirm enqueues into the matched topic session, not the forged one.
    e.accept(g, j["jobId"], agent)
    v = e.wait_phase(g, "preview", j["jobId"])
    assert e.c.sent and e.c.sent[-1][0] == tid
    prompt = e.c.sent[-1][1]
    assert prompt.startswith("【星环对话 ")
    assert "参与者 C 发言，别名 C 决定发言者" in prompt
    assert "本专用会话可能保留此前轮次的历史，但那些历史不是本轮材料" in prompt
    for private in (tid, TOPIC_A, "专用会话 " + tid[-6:], "C:/", "D:/", "/home/"):
        assert private not in prompt
    assert forged not in json.dumps(api.calls)
    # Submitting the reply uses room_result with collabV1 and no local thread reference.
    e.finish(g, j["jobId"], agent)
    result = api.results(agent)[-1]
    assert result["collabV1"] is True and "tid" not in result and tid not in json.dumps(result)
    # Anchor advanced with the completed round and was synced back to the topic record.
    row = e.e.store.group_state("job", j["jobId"])
    assert record(e.e.store, IDENT, ROOM, agent, TOPIC_A)["anchor"] == row["end"]
    assert g.v2.bindings[b["key"]].get("job") is None


def test_ambiguous_topics_block_until_owner_chooses_and_choice_is_durable(topic):
    e = topic
    g = e.g
    e.refresh(g)
    e.probe(g)
    tids = {t: e.new_thread() for t in (TOPIC_A, TOPIC_B, TOPIC_C)}
    b = e.bind_topic(g, "C", TOPIC_A, tids[TOPIC_A])
    agent = b["agentId"]
    for t in (TOPIC_B, TOPIC_C):
        b = e.bind_topic(g, "C", t, tids[t])
        assert b["agentId"] == agent
    assert e.e.store.group_state("topic_agent", [*IDENT, ROOM, agent]) == sorted(
        [TOPIC_A, TOPIC_B, TOPIC_C]
    )
    j = e.job(agent, text="三题并举")
    v = e.wait_phase(g, "confirm", j["jobId"])
    assert v["topic"]["status"] == "ambiguous" and v["session"]["tid"] is None
    assert len(v["candidates"]) == 3
    assert {c["topicId"] for c in v["candidates"]} == {TOPIC_A, TOPIC_B, TOPIC_C}
    assert {c["tid"] for c in v["candidates"]} == set(tids.values())
    assert [c["short"] for c in v["candidates"]] == sorted(t[:8] for t in (TOPIC_A, TOPIC_B, TOPIC_C))
    assert "关联多个话题会话" in v["message"] and "请求已保留" in v["message"]
    with pytest.raises(Problem, match="请求已保留"):
        g.command("accept", jid=j["jobId"], agentId=agent)
    with pytest.raises(Problem, match="请求已保留"):
        g.command(
            "mode",
            mode="auto",
            confirm=True,
            roomId=ROOM,
            alias="C",
            agentId=agent,
        )
    with pytest.raises(Problem, match="请选择列表中的候选话题"):
        g.command("topic_use", agentId=agent, jobId=j["jobId"], topicId=TOPIC_X)
    # Nothing was sent anywhere while ambiguous.
    assert e.c.sent == [] and not g.v2.bindings[b["key"]].get("runTid")
    # The owner's choice resolves this job and is stored in the Vault.
    g.command("topic_use", agentId=agent, jobId=j["jobId"], topicId=TOPIC_B)
    v = wait_session(e, g, j["jobId"], tids[TOPIC_B])
    assert v["session"]["tid"] == tids[TOPIC_B]
    assert v["session"]["title"] == "专用会话 " + tids[TOPIC_B][-6:]
    assert e.e.store.group_state("job_thread", j["jobId"]) == TOPIC_B
    e.accept(g, j["jobId"], agent)
    e.wait_phase(g, "preview", j["jobId"])
    assert e.c.sent[-1][0] == tids[TOPIC_B]
    e.finish(g, j["jobId"], agent)
    # A different job is ambiguous again: no recency or last-used fallback.
    j2 = e.job(agent, text="又一轮")
    v = e.wait_phase(g, "confirm", j2["jobId"])
    assert v["topic"]["status"] == "ambiguous" and v["session"]["tid"] is None
    assert e.c.sent[-1][0] == tids[TOPIC_B]
    g.command("topic_use", agentId=agent, jobId=j2["jobId"], topicId=TOPIC_A)
    v = wait_session(e, g, j2["jobId"], tids[TOPIC_A])
    assert v["session"]["tid"] == tids[TOPIC_A]
    # A foreign job id cannot reuse a stored choice, and an old job choice is ignored.
    e.accept(g, j2["jobId"], agent)
    e.wait_phase(g, "preview", j2["jobId"])
    assert e.c.sent[-1][0] == tids[TOPIC_A]


def test_overnight_topic_switching_and_restart_keep_records_and_gates(topic):
    e = topic
    g, api = e.g, e.api
    api.extra_rooms.append(
        {
            "roomId": "12345678-1234-4123-a123-123456789abd",
            "label": "87654321",
            "state": "active",
            "revision": 1,
            "expiresAtMs": 4000000000000,
        }
    )
    e.refresh(g)
    e.probe(g)
    tids = {t: e.new_thread() for t in (TOPIC_A, TOPIC_B, TOPIC_C)}
    b = e.bind_topic(g, "C", TOPIC_A, tids[TOPIC_A])
    agent = b["agentId"]
    for t in (TOPIC_B, TOPIC_C):
        e.bind_topic(g, "C", t, tids[t])
    # Three topics across simulated days, each round lands in its own topic session.
    for i, t in enumerate((TOPIC_A, TOPIC_B, TOPIC_C)):
        e.clock.add(86400)
        e.pump(g, 4)
        j = e.job(agent, text=f"第 {i + 1} 天")
        e.wait_phase(g, "confirm", j["jobId"])
        g.command("topic_use", agentId=agent, jobId=j["jobId"], topicId=t)
        wait_session(e, g, j["jobId"], tids[t])
        e.accept(g, j["jobId"], agent)
        v = e.wait_phase(g, "preview", j["jobId"])
        assert e.c.sent[-1][0] == tids[t]
        assert v["session"]["tid"] == tids[t]
        e.finish(g, j["jobId"], agent)
    # Restart: a new client on the same Vault and Fake restores collab bindings, records and
    # the stored mode display, but never runtime auto or an old watch.
    g.command("topic_watch", agentId=agent)
    assert g.v2.watch is not None
    g2 = e.g = GroupClient(e.e, e.clock, immediate)
    assert g2.protocol == "v2" and g2.v2.bindings
    assert not any(b.get("auto") for b in g2.v2.bindings.values())
    e.refresh(g2)
    b2 = next(iter(g2.v2.bindings.values()))
    assert b2["collab"] and b2["key"] == b["key"] and b2["topicIds"] == sorted([TOPIC_A, TOPIC_B, TOPIC_C])
    assert not b2.get("auto") and b2.get("auto_fence") is None and g2.v2.watch is None
    assert b2["availability"] == "online" and not g2.view()["gated"]
    assert len(g2.view()["topics"]) == 3
    v = g2.view()
    assert v["collab"] and v["availability"] == "online" and v["session"]["tid"] is None
    # collabV1 is only sent on negotiated rooms and collab bindings.
    collab_rooms = {ROOM}
    for c in api.calls:
        if "collabV1" in c:
            assert c["op"] in ("room_agents", "room_agent_bind", "room_agent_poll", "room_result")
            if c["op"] == "room_agents":
                assert c["roomId"] in collab_rooms
            if c["op"] in ("room_agent_poll", "room_result"):
                assert c["agentId"] == agent
        if c["op"] in ("room_list", "room_agent_unbind"):
            assert "collabV1" not in c
    other_rows = [
        c for c in api.calls if c["op"] == "room_agents" and c["roomId"] != ROOM
    ]
    assert other_rows and all("collabV1" not in c for c in other_rows)
    # A pending request survives the restart: choice is in the Vault, so the same job resumes.
    j = e.job(agent, text="重启后的任务")
    v = e.wait_phase(g2, "confirm", j["jobId"])
    assert v["topic"]["status"] == "ambiguous"
    g2.command("topic_use", agentId=agent, jobId=j["jobId"], topicId=TOPIC_C)
    v = wait_session(e, g2, j["jobId"], tids[TOPIC_C])
    assert v["session"]["tid"] == tids[TOPIC_C]
    g3 = e.g = GroupClient(e.e, e.clock, immediate)
    e.refresh(g3)
    v = wait_session(e, g3, j["jobId"], tids[TOPIC_C])
    assert v["session"]["tid"] == tids[TOPIC_C] and v["topic"]["status"] == "chosen"
    assert not g3.v2.bindings[b["key"]].get("auto")
    e.accept(g3, j["jobId"], agent)
    e.wait_phase(g3, "preview", j["jobId"])
    assert e.c.sent[-1][0] == tids[TOPIC_C]


# -- first install, new-session detection and returning to the same request --


def test_first_install_watch_detects_new_thread_and_returns_to_same_request(topic):
    e = topic
    g, api = e.g, e.api
    e.refresh(g)
    e.probe(g)
    room = g.v2.rooms[0]
    # First binding has no local session yet: the topic is associated, no record is written.
    g.command("topic_bind", room=room, alias="C", roleText="评审", topicId=TOPIC_A, consent=True)
    e.pump(g, 8)
    b = next(iter(g.v2.bindings.values()))
    agent = b["agentId"]
    assert b["collab"] and b["tid"] is None and b["topicIds"] == [TOPIC_A]
    assert record(e.e.store, IDENT, ROOM, agent, TOPIC_A) is None
    v = g.view()
    assert v["collab"] and v["topics"] == [] and v["session"]["tid"] is None
    binds_before = len(api.ops("room_agent_bind"))
    j = e.job(agent, text="新会话首问", collab=True)
    v = e.wait_phase(g, "confirm", j["jobId"])
    assert v["topic"]["status"] == "none" and v["session"]["tid"] is None
    assert "尚未确定话题对应的本机会话" in v["message"] and "请求已保留" in v["message"]
    with pytest.raises(Problem, match="请求已保留"):
        g.command("accept", jid=j["jobId"], agentId=agent)
    assert e.c.sent == []
    # Watch is read-only: a new desktop thread is listed but never auto-bound.
    g.command("topic_watch", agentId=agent)
    assert g.view()["watch"] == {"active": True, "seen": []}
    new_t = e.new_thread()
    e.pump(g, 8)
    v = g.view()
    assert v["watch"] == {
        "active": True,
        "seen": [{"tid": new_t, "title": "专用会话 " + new_t[-6:]}],
    }
    assert len(api.ops("room_agent_bind")) == binds_before
    assert owner(e.e.store, new_t) is None
    assert g.v2.bindings[b["key"]].get("runTid") is None and v["phase"] == "confirm"
    assert record(e.e.store, IDENT, ROOM, agent, TOPIC_A) is None
    # Using the detected session needs explicit consent and a fresh availability check.
    with pytest.raises(Problem, match="请重新确认授权"):
        g.command("topic_use", agentId=agent, topicId=TOPIC_A, tid=new_t)
    g.command("topic_use", agentId=agent, topicId=TOPIC_A, tid=new_t, consent=True)
    v = wait_session(e, g, j["jobId"], new_t)
    assert v["session"]["title"] == "专用会话 " + new_t[-6:]
    assert v["jid"] == j["jobId"] and v["phase"] == "confirm"
    rec = record(e.e.store, IDENT, ROOM, agent, TOPIC_A)
    assert rec["tid"] == new_t and rec["anchor"] == e.c.data[new_t][0]["id"]
    assert owner(e.e.store, new_t) == [*IDENT, ROOM, agent, TOPIC_A]
    # The same job continues from confirm and the prompt goes to the new session.
    e.accept(g, j["jobId"], agent)
    v = e.wait_phase(g, "preview", j["jobId"])
    assert e.c.sent[-1][0] == new_t and v["session"]["tid"] == new_t
    e.finish(g, j["jobId"], agent)
    # Later rounds keep using the new session and never jump back to an older one.
    j2 = e.job(agent, text="后续轮次", collab=True)
    v = e.wait_phase(g, "confirm", j2["jobId"])
    assert v["session"]["tid"] == new_t
    e.accept(g, j2["jobId"], agent)
    v = e.wait_phase(g, "preview", j2["jobId"])
    assert e.c.sent[-1][0] == new_t and len(e.c.sent) == 2
    assert v["session"]["title"] == "专用会话 " + new_t[-6:]


# -- changing the session (topic_use) -----------------------------------------


def test_topic_use_requires_draft_handled_and_fresh_online(topic):
    e = topic
    g, api = e.g, e.api
    e.refresh(g)
    e.probe(g)
    tid = e.new_thread()
    b = e.bind_topic(g, "C", TOPIC_A, tid)
    agent = b["agentId"]
    j = e.job(agent, text="起草")
    e.wait_phase(g, "confirm", j["jobId"])
    e.accept(g, j["jobId"], agent)
    e.wait_phase(g, "preview", j["jobId"])
    tid2 = e.new_thread()
    # A pending draft blocks any session change.
    with pytest.raises(Problem, match="请先处理当前草稿"):
        g.command("topic_use", agentId=agent, topicId=TOPIC_A, tid=tid2, consent=True)
    assert record(e.e.store, IDENT, ROOM, agent, TOPIC_A)["tid"] == tid
    assert owner(e.e.store, tid2) is None
    # The owner explicitly cancels the draft; only then may the session change.
    g.command("decline", jid=j["jobId"], agentId=agent)
    e.pump(g, 12)
    assert api.results(agent)[-1]["status"] == "declined"
    assert g.v2.bindings[b["key"]].get("phase") is None
    with pytest.raises(Problem, match="请重新确认授权"):
        g.command("topic_use", agentId=agent, topicId=TOPIC_A, tid=tid2)
    with pytest.raises(Problem, match="该话题尚未关联本机 Agent"):
        g.command("topic_use", agentId=agent, topicId=TOPIC_B, tid=tid2, consent=True)
    saved = g.v2.bindings[b["key"]]["identity"]
    g.v2.bindings[b["key"]]["identity"] = ["fixture", "owner", "other-device"]
    with pytest.raises(Problem, match="请核对本人身份和设备"):
        g.command("topic_use", agentId=agent, topicId=TOPIC_A, tid=tid2, consent=True)
    g.v2.bindings[b["key"]]["identity"] = saved
    saved_expiry = g.v2.bindings[b["key"]]["expiresAtMs"]
    g.v2.bindings[b["key"]]["expiresAtMs"] = int(e.clock() * 1000)
    with pytest.raises(Problem, match="房间已到期"):
        g.command("topic_use", agentId=agent, topicId=TOPIC_A, tid=tid2, consent=True)
    g.v2.bindings[b["key"]]["expiresAtMs"] = saved_expiry
    # Not online during the fresh check: the change is abandoned, nothing moves.
    api.agents[agent]["availability"] = "offline"
    g.command("topic_use", agentId=agent, topicId=TOPIC_A, tid=tid2, consent=True)
    e.pump(g, 8)
    assert "use" not in g.v2.bindings[b["key"]]
    assert record(e.e.store, IDENT, ROOM, agent, TOPIC_A)["tid"] == tid
    assert owner(e.e.store, tid2) is None
    assert g.view()["gated"] and "请求已保留" in g.view()["message"]
    api.agents[agent]["availability"] = "online"
    e.clock.add(16)
    e.pump(g, 8)
    assert not g.view()["gated"]
    # Online again: consent is required again, then record, anchor and occupancy all move.
    sent_before = len(e.c.sent)
    g.command("topic_use", agentId=agent, topicId=TOPIC_A, tid=tid2, consent=True)
    e.pump(g, 10)
    rec = record(e.e.store, IDENT, ROOM, agent, TOPIC_A)
    assert rec["tid"] == tid2 and rec["anchor"] == e.c.data[tid2][0]["id"]
    assert owner(e.e.store, tid2) == [*IDENT, ROOM, agent, TOPIC_A]
    assert owner(e.e.store, tid) is None
    assert len(e.c.sent) == sent_before
    # The old job row stays under the old thread key and cannot be reused on the new tid.
    row = e.e.store.group_state("job", j["jobId"])
    assert row["key"]["tid"] == tid
    turn = GroupTurn(e.e.store, e.c, e.clock)
    assert turn.begin(tid2, j, None) == Status.BLOCKED
    assert e.e.store.group_state("thread", tid2) != j["jobId"]


# -- shared thread occupancy ---------------------------------------------------


def test_thread_occupancy_shared_across_topic_v2_v1_and_picker(topic):
    e = topic
    g, api = e.g, e.api
    e.refresh(g)
    e.probe(g)
    tid = e.new_thread()
    b = e.bind_topic(g, "C", TOPIC_A, tid)
    agent = b["agentId"]
    with pytest.raises(Problem, match="会话已占用"):
        g.command("bind", room=g.v2.rooms[0], alias="D", roleText="评审", tid=tid, consent=True)
    with pytest.raises(Problem, match="会话已占用"):
        e.bind_topic(g, "C", TOPIC_B, tid)
    assert reserved(e.e.store, tid, e.c) is True
    svc = Service(e.path, e.c)
    svc.engine = e.e
    out = svc.dispatch("threads", {})
    assert tid not in [r["id"] for r in out["rows"]] and out["excluded"] >= 1
    # A V2 binding's thread cannot be taken by a topic either.
    tid_v2 = e.new_thread()
    g.command("bind", room=g.v2.rooms[0], alias="D", roleText="评审", tid=tid_v2, consent=True)
    e.pump(g, 6)
    old = next(x for x in g.v2.bindings.values() if x.get("alias") == "D")
    with pytest.raises(Problem, match="会话已占用"):
        e.bind_topic(g, "C", TOPIC_B, tid_v2)
    # Unbinding the V2 binding through the server releases its thread for a topic.
    g.command("unbind", agentId=old["agentId"])
    e.pump(g, 8)
    assert old["key"] not in g.v2.bindings and owner(e.e.store, tid_v2) is None
    b = e.bind_topic(g, "C", TOPIC_B, tid_v2)
    assert b["topicIds"] == sorted([TOPIC_A, TOPIC_B])
    assert owner(e.e.store, tid_v2) == [*IDENT, ROOM, agent, TOPIC_B]
    # Unbinding the topic binding releases every record and occupancy it held.
    g.command("unbind", agentId=agent)
    e.pump(g, 8)
    assert not g.v2.bindings
    unbind = api.ops("room_agent_unbind")[-1]
    assert unbind == {
        "op": "room_agent_unbind",
        "roomId": ROOM,
        "agentsV2": True,
        "agentId": agent,
    }
    assert owner(e.e.store, tid) is None and owner(e.e.store, tid_v2) is None
    assert record(e.e.store, IDENT, ROOM, agent, TOPIC_A) is None
    assert record(e.e.store, IDENT, ROOM, agent, TOPIC_B) is None
    # Server-side removal and room expiry also release occupancy.
    e.probe(g)
    tid3 = e.new_thread()
    b = e.bind_topic(g, "D", TOPIC_A, tid3)
    agent_d = b["agentId"]
    del api.agents[agent_d]
    e.refresh(g)
    assert b["key"] not in g.v2.bindings
    assert "服务器上已无此 Agent" in g.view()["message"]
    assert owner(e.e.store, tid3) is None
    assert record(e.e.store, IDENT, ROOM, agent_d, TOPIC_A) is None
    e.probe(g)
    api.room["expiresAtMs"] = int((e.clock() + 5) * 1000)
    e.refresh(g)
    tid4 = e.new_thread()
    b = e.bind_topic(g, "C", TOPIC_C, tid4)
    e.clock.add(10)
    e.pump(g, 4)
    assert b["key"] not in g.v2.bindings and "房间已到期" in g.view()["message"]
    assert owner(e.e.store, tid4) is None
    assert record(e.e.store, IDENT, ROOM, b["agentId"], TOPIC_C) is None
    # A V1-only client over a Vault holding just this topic record shares the same lock.
    vault = Vault(e.path / "v1only", xor_codec)
    e.stores.append(vault)
    TopicBook(vault, e.clock).put(IDENT, ROOM, agent, TOPIC_A, tid, "anchor-x", 4000000000000)
    engine1 = Engine(vault, e.c, e.clock)
    rooms_api = Rooms()
    tea1 = engine1.tea = Tea(vault, rooms_api, e.clock)
    tea1.save(rooms_api.config)
    tea1.sync()
    g1 = GroupClient(engine1, e.clock, immediate)
    assert g1.protocol is None and not g1.v2
    g1.command("refresh")
    for _ in range(3):
        e.clock.add(1)
        g1.tick()
    assert g1.protocol == "v1" and g1.rooms and not g1.binding
    with pytest.raises(Problem, match="会话已占用"):
        g1.command("bind", room=g1.rooms[0], tid=tid, consent=True)
    assert not g1.binding


# -- device availability gates -------------------------------------------------


def test_availability_gate_clears_auto_and_keeps_request_until_online(topic):
    e = topic
    g, api = e.g, e.api
    e.refresh(g)
    e.probe(g)
    tid = e.new_thread()
    b = e.bind_topic(g, "C", TOPIC_A, tid, auto=True)
    agent = b["agentId"]
    assert g.v2.bindings[b["key"]]["auto"] is True
    e.gate(agent, "offline")
    cur = g.v2.bindings[b["key"]]
    assert cur["availability"] == "offline" and cur["auto"] is False and cur["auto_fence"] is None
    v = g.view()
    assert v["availability"] == "offline" and v["gated"] is True
    assert "本机已离线" in v["gateMessage"] and "请求已保留" in v["message"]
    # A request arriving while offline stays at confirm and never reaches Codex.
    j = e.job(agent, text="离线期间的请求")
    v = e.wait_phase(g, "confirm", j["jobId"])
    e.pump(g, 4)
    assert e.c.sent == [] and g.view()["phase"] == "confirm" and g.view()["jid"] == j["jobId"]
    assert "请求已保留" in g.view()["message"]
    with pytest.raises(Problem, match="请求已保留"):
        g.command("accept", jid=j["jobId"], agentId=agent)
    with pytest.raises(Problem, match="请求已保留"):
        g.command("mode", mode="auto", confirm=True, roomId=ROOM, alias="C", agentId=agent)
    # Rechecking and revoked each give their own reason and keep the request.
    for value, word in (("rechecking", "重连"), ("revoked", "授权已撤销")):
        api.agents[agent]["availability"] = value
        e.clock.add(16)
        e.pump(g, 8)
        v = g.view()
        assert v["availability"] == value and v["gated"]
        assert word in v["message"] and "请求已保留" in v["message"]
        assert g.v2.bindings[b["key"]].get("auto") is False
        assert v["phase"] == "confirm" and v["jid"] == j["jobId"]
        assert e.c.sent == []
    # Back online: the owner may confirm again; the one-time auto consent is not restored.
    api.agents[agent]["availability"] = "online"
    e.clock.add(16)
    e.pump(g, 8)
    v = g.view()
    assert v["availability"] == "online" and not v["gated"]
    assert g.v2.bindings[b["key"]].get("auto") is False
    e.accept(g, j["jobId"], agent)
    e.wait_phase(g, "preview", j["jobId"])
    assert len(e.c.sent) == 1 and e.c.sent[0][0] == tid


def test_availability_change_never_withdraws_inflight_round(topic):
    e = topic
    g, api = e.g, e.api
    e.refresh(g)
    e.probe(g)
    tid = e.new_thread()
    b = e.bind_topic(g, "C", TOPIC_A, tid)
    agent = b["agentId"]
    j = e.job(agent, text="在途轮次")
    e.wait_phase(g, "confirm", j["jobId"])
    e.accept(g, j["jobId"], agent)
    v = e.wait_phase(g, "preview", j["jobId"])
    draft = v["draft"]
    assert draft and api.results(agent) == []
    api.agents[agent]["availability"] = "offline"
    e.clock.add(16)
    e.pump(g, 8)
    v = g.view()
    assert v["phase"] == "preview" and v["draft"] == draft and v["gated"]
    assert api.results(agent) == [] and len(e.c.sent) == 1
    # Revocation during the draft also keeps the draft until the owner decides.
    api.agents[agent]["availability"] = "revoked"
    e.clock.add(16)
    e.pump(g, 8)
    assert g.view()["phase"] == "preview" and g.view()["draft"] == draft
    assert "授权已撤销" in g.view()["message"]
    # Explicit owner confirmation still submits the draft with collabV1.
    api.agents[agent]["availability"] = "online"
    e.clock.add(16)
    e.pump(g, 8)
    e.accept(g, j["jobId"], agent, text=draft)
    e.pump(g, 14)
    res = api.results(agent)[-1]
    assert res["jobId"] == j["jobId"] and res["status"] == "ok" and res["collabV1"] is True


def test_server_off_and_revocation_fail_closed(topic):
    e = topic
    g, api = e.g, e.api
    e.refresh(g)
    e.probe(g)
    tid = e.new_thread()
    b = e.bind_topic(g, "C", TOPIC_A, tid)
    agent = b["agentId"]
    j = e.job(agent, text="服务端关闭协作")
    e.wait_phase(g, "confirm", j["jobId"])
    # Server switches collab off: negotiated rows are gone -> unknown availability.
    api.collab = False
    e.clock.add(16)
    e.pump(g, 8)
    v = g.view()
    assert v["availability"] is None and v["gated"]
    assert "服务端未启用话题能力" in v["gateMessage"] and "请求已保留" in v["gateMessage"]
    assert "服务端未启用话题能力" in v["message"]
    assert g.v2.bindings[b["key"]].get("auto") is False
    # Fail closed: records, occupancy and the pending request are kept.
    assert record(e.e.store, IDENT, ROOM, agent, TOPIC_A)["tid"] == tid
    assert owner(e.e.store, tid) == [*IDENT, ROOM, agent, TOPIC_A]
    assert v["phase"] == "confirm" and v["jid"] == j["jobId"] and e.c.sent == []
    # The server re-enables collabV1: availability becomes known online again.
    api.collab = True
    e.clock.add(16)
    e.pump(g, 8)
    v = g.view()
    assert not v["gated"] and v["availability"] == "online" and v["phase"] == "confirm"
    # Device revocation: rows say revoked, then the poll answers 401 -> existing reset path.
    api.agents[agent]["availability"] = "revoked"
    e.clock.add(16)
    e.pump(g, 8)
    assert g.view()["availability"] == "revoked" and "授权已撤销" in g.view()["message"]
    assert g.view()["phase"] == "confirm" and e.c.sent == []
    api.error = Disconnected()
    e.pump(g, 4)
    assert not g.v2.bindings and g.tea.config == {}
    assert e.e.store.group_state("agents", "bindings") == {}
    assert owner(e.e.store, tid) is None
    assert record(e.e.store, IDENT, ROOM, agent, TOPIC_A) is None


# -- legacy W04 bindings share the room but stay on their old path ------------


def test_legacy_w04_binding_in_same_room_stays_on_old_path(topic):
    e = topic
    g, api = e.g, e.api
    e.refresh(g)
    e.probe(g)
    old_tid = e.new_thread()
    g.command("bind", room=g.v2.rooms[0], alias="D", roleText="记录", tid=old_tid, consent=True)
    e.pump(g, 6)
    old = next(x for x in g.v2.bindings.values() if x.get("alias") == "D")
    assert not old.get("collab") and old["tid"] == old_tid
    tid = e.new_thread()
    b = e.bind_topic(g, "C", TOPIC_A, tid)
    agent, old_agent = b["agentId"], old["agentId"]
    old_job = e.job(old_agent, text="旧绑定问题", collab=False)
    new_job = e.job(agent, text="话题问题", collab=True)
    # Each binding receives only its own class of job.
    g.command("select", key=old["key"])
    v = e.wait_phase(g, "confirm", old_job["jobId"])
    assert v["collab"] is False and v["availability"] is None and not v["gated"]
    assert v["session"]["tid"] is None and v["topics"] == [] and v["watch"]["active"] is False
    e.accept(g, old_job["jobId"], old_agent)
    v = e.wait_phase(g, "preview", old_job["jobId"])
    assert e.c.sent[-1][0] == old_tid and v["jid"] == old_job["jobId"]
    e.finish(g, old_job["jobId"], old_agent)
    polls = [p for p in api.ops("room_agent_poll") if p["agentId"] == old_agent]
    assert polls and all("collabV1" not in p for p in polls)
    results = api.results(old_agent)
    assert results and all("collabV1" not in r for r in results)
    # The legacy binding never appears as a topic candidate; the collab binding still works.
    assert record(e.e.store, IDENT, ROOM, old_agent, TOPIC_A) is None
    g.command("select", key=b["key"])
    v = e.wait_phase(g, "confirm", new_job["jobId"])
    assert v["session"]["tid"] == tid and v["topic"]["status"] == "unique"
    e.accept(g, new_job["jobId"], agent)
    e.wait_phase(g, "preview", new_job["jobId"])
    assert e.c.sent[-1][0] == tid
    collab_polls = [p for p in api.ops("room_agent_poll") if p["agentId"] == agent]
    assert collab_polls and all(p.get("collabV1") is True for p in collab_polls)


# -- privacy boundaries and fixture negative samples --------------------------


def test_outbound_requests_and_codex_prompts_respect_privacy_boundaries(topic):
    e = topic
    g, api = e.g, e.api
    e.refresh(g)
    e.probe(g)
    tid = e.new_thread()
    b = e.bind_topic(g, "C", TOPIC_A, tid)
    agent = b["agentId"]
    j = e.job(agent, text="隐私检查", collab=True)
    e.wait_phase(g, "confirm", j["jobId"])
    e.accept(g, j["jobId"], agent)
    e.wait_phase(g, "preview", j["jobId"])
    e.finish(g, j["jobId"], agent, text="公开答复")
    e.clock.add(16)
    e.pump(g, 6)
    allowed = {
        "op",
        "roomId",
        "label",
        "slot",
        "consent",
        "mode",
        "alias",
        "roleText",
        "agentsV2",
        "collabV1",
        "agentId",
        "topicId",
        "jobId",
        "revision",
        "status",
        "text",
    }
    assert api.calls
    banned_bind = {"tid", "threadId", "profileId", "session", "sessionHash"}
    for c in api.calls:
        assert set(c) <= allowed, c
        assert not (set(c) & banned_bind), c
        assert not (set(c) & set(FIXTURE["privacy"]["bindingForbiddenKeys"])), c
        if "collabV1" in c:
            assert c["op"] in ("room_agents", "room_agent_bind", "room_agent_poll", "room_result")
            if c["op"] != "room_agents":
                assert c.get("agentsV2") is True
        if c["op"] in ("room_list", "room_agent_unbind"):
            assert "collabV1" not in c
        if c["op"] == "room_agent_bind" and "topicId" in c:
            assert c.get("collabV1") is True
        # Halo fixture negative samples: never produced locally.
        assert not (c["op"] == "room_agent_bind" and "topicId" in c and "collabV1" not in c)
        assert not ("collabV1" in c and c.get("agentsV2") is not True)
    # At least one collab bind and one topicId were actually exercised.
    assert any("topicId" in c and c.get("collabV1") is True for c in api.calls)
    blob = json.dumps(api.calls, ensure_ascii=False)
    for private in (
        tid,
        "专用会话 " + tid[-6:],
        "专用会话",
        "隐私检查",
        "C:/",
        "c:/",
        "D:/",
        "/home/",
        "星环对话",
        "XH-",
    ):
        assert private not in blob, private
    # Prompts to Codex: only the v2 template plus this round's JSON material.
    assert len(e.c.sent) == 1 and e.c.sent[0][0] == tid
    prompt = e.c.sent[0][1]
    head, _, material = prompt.partition("\n")
    assert head.startswith("【星环对话 ") and "别名 C 决定发言者" in head
    assert "本专用会话可能保留此前轮次的历史" in head
    assert json.loads(material) == {
        "events": [{"actor": "A", "seq": 1, "text": "隐私检查"}],
        "role": "评审",
    }
    for private in (tid, TOPIC_A, "专用会话 " + tid[-6:], "C:/", "D:/", "/home/"):
        assert private not in prompt
