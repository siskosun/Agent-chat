"""R01 two-repo compatibility matrix (M1, M2a, M2b, M3) on the read-only Halo acceptance source.

Only loopback HTTP + a temporary PostgreSQL per group, synthetic Feishu events and Fake Codex.
Never connects to production, real Feishu, real Codex or the network. Requires TEAHOUSE_SOURCE.

Groups run serially, each in its own sandbox (server switch profile, temporary database, Vault):
- M1  agentsV2 profile, old-desktop client proxy (V1 protocol only) + V1 suite + probes.
- M2a agentsV2 profile, new desktop (home_watch on) + agentsV2 suite (一期旧模式).
- M2b v1 profile, new desktop probing then falling back to V1 + V1 single round.
- M3  collab profile, two new desktops enabling capabilities item by item.

The "old desktop" / "old service" rows are protocol-level proxies (switch off + V1 client or
V1-shaped server), not historical binaries; real cross-version upgrades stay uncovered.
"""

import json
import os
import re
import socket
import sys
import uuid
from contextlib import ExitStack, contextmanager
from pathlib import Path
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import check_collaboration as cc
import check_group as cg
from check_collaboration import (
    QUESTION,
    Member,
    Room,
    agent_answer,
    confirm_text,
    proposal_text,
    refused,
)
from check_group import Device, sandbox
from check_tea import Browser, Clock, Fake, Inspect, Tea, Vault, plain

from xinghuan.common import Problem
from xinghuan.group_client import GroupClient
from xinghuan.group_inbox import HOME_PROJECTION_KEYS

GROUP_EVENTS = json.loads((HERE / "group_events.json").read_text("utf-8"))
BOUNDARY = "禁止使用工具、命令、文件、网络或联系他人。"
SECRETS = ("私密哨兵", "隔离暗号天河猫", "creator.key", "Bearer xd_")
DISALLOWED_COLLAB_OPS = {
    "room_inbox",
    "room_decide",
    "room_report_get",
    "room_report_submit",
    "room_report_decide",
    "room_report_receipt",
}
LEGACY_OPS = {"room_list", "room_bind", "room_unbind", "room_poll", "room_result", "room_mode"}
# The sandbox snapshot counts room_event kind='answer' over the whole temporary DB.
# M3's V1 round runs first in its own (later ended) room and writes one legacy answer.
BASE_ANSWERS = 1

_CAPTURED = {"inspects": [], "fakes": []}


class CaptureInspect(Inspect):
    def __init__(self, url):
        super().__init__(url)
        _CAPTURED["inspects"].append(self)


class CaptureFake(Fake):
    def __init__(self):
        super().__init__()
        _CAPTURED["fakes"].append(self)


@contextmanager
def capture():
    """Record every request body and model input created by check_group/check_collaboration helpers."""
    modules = (cg, cc)
    saved = [(m, m.Inspect, m.Fake) for m in modules]
    for m in modules:
        m.Inspect, m.Fake = CaptureInspect, CaptureFake
    _CAPTURED["inspects"].clear()
    _CAPTURED["fakes"].clear()
    try:
        yield
    finally:
        for m, inspect_cls, fake_cls in saved:
            m.Inspect, m.Fake = inspect_cls, fake_cls


class OldGroupClient(GroupClient):
    """Protocol-level old desktop: V1 only, never probes agentsV2 or collabV1."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.protocol = "v1"

    def reset(self, *args, **kwargs):
        super().reset(*args, **kwargs)
        self.protocol = "v1"


@contextmanager
def old_desktop():
    saved = cg.GroupClient
    cg.GroupClient = OldGroupClient
    try:
        yield
    finally:
        cg.GroupClient = saved


def require_env():
    if not os.getenv("TEAHOUSE_SOURCE"):
        raise SystemExit("请设置 TEAHOUSE_SOURCE 指向只读 Halo 验收源（禁止指向生产）")
    source = Path(os.environ["TEAHOUSE_SOURCE"]).resolve()
    if not (source / "node_modules/tsx/dist/loader.mjs").is_file() or not (
        source / "apps/worker/room-bridge.ts"
    ).is_file():
        raise SystemExit(
            "Halo 验收源缺少 node_modules/tsx/dist/loader.mjs 或 apps/worker/room-bridge.ts"
        )
    return source


def all_prompts():
    return [text for fake in _CAPTURED["fakes"] for _, text in fake.sent]


def all_writes():
    return [w for inspect in _CAPTURED["inspects"] for w in inspect.writes]


def room_ops(api):
    api = getattr(api, "api", api)
    return [w.get("op") for w in api.writes if str(w.get("op") or "").startswith("room")]


def assert_no_secrets(label, *values):
    text = json.dumps(values, ensure_ascii=False, default=str)
    for needle in SECRETS:
        assert needle not in text, (label, "出现凭据或私密哨兵", needle)


def assert_cleanup(origin, path):
    port = urlsplit(origin).port
    probe = socket.socket()
    try:
        assert probe.connect_ex(("127.0.0.1", port)) != 0, "沙箱端口未回收"
    finally:
        probe.close()
    assert not path.exists(), "沙箱临时目录未删除"


def new_stats():
    return {"available": 0, "unavailable": 0, "fake": 0, "writes": 0, "revoked_new": 0}


# ---------------------------------------------------------------------------
# M1 新服务关闭协作开关 × 旧桌面（旧协议客户端代理）
# ---------------------------------------------------------------------------


def group_m1():
    print("R01 M1 新服务关闭新开关 × 旧桌面（旧协议客户端代理，非历史二进制）", flush=True)
    stats = new_stats()
    with capture(), old_desktop(), sandbox(room_source=True, profile="agentsV2") as (
        origin,
        call,
        path,
    ), ExitStack() as stack:
        port = urlsplit(origin).port
        total = cg.suite(origin, call, path, stack, GROUP_EVENTS)
        assert total == 29, total
        stats["available"] += 1
        print(f"  M1 一期旧模式全绿：群消息 {total} 条（旧协议 V1 客户端）", flush=True)
        # The suite leaves a reopen-required room; end it and open a fresh active room.
        ended = call({"text": "结束"}, 60)
        assert ended["room"] is None, ended["room"]
        call({"text": "开房"}, 60)
        (path / "m1-fresh").mkdir()
        fresh = Device(origin, path / "m1-fresh", stack, "dev")
        fresh.bind("A")
        room_id = fresh.group.binding["roomId"]
        writes = all_writes()
        legacy = [w for w in writes if str(w.get("op") or "").startswith("room")]
        assert legacy, "旧客户端应写出 V1 请求"
        assert {w["op"] for w in legacy} <= LEGACY_OPS, {w["op"] for w in legacy}
        assert all(w.get("agentsV2") is None for w in legacy), "旧协议不应带 agentsV2"
        assert all(w.get("collabV1") is None for w in legacy), "旧协议不应带 collabV1"
        prompts = all_prompts()
        assert prompts and all(BOUNDARY in p for p in prompts), "模型输入缺少禁工具边界句"
        stats["fake"] = len(prompts)
        # 旧桌面视图：无首页待办/本房待办/汇报入口（首页为 V1 固定不可用说明）。
        (path / "m1-view").mkdir()
        old = Device(origin, path / "m1-view", stack, "qa")
        view = old.group.view()
        assert view["home"]["enabled"] is False and view["home"]["supported"] is False
        assert view["home"]["rows"] == [] and "话题协作" in view["home"]["notice"]
        assert "inbox" not in view and "report" not in view
        # 探测：关闭协作开关的新服务不回显 collabV1，私有入口全部失败关闭。
        vault = Vault(path / "m1-probe", plain)
        stack.callback(vault.close)
        probe_api = CaptureInspect(origin)
        probe = Tea(vault, probe_api, Clock())
        Browser(origin, "dev").approve(probe)
        agents = probe.call("room_agents", roomId=room_id, agentsV2=True, collabV1=True)
        assert agents.get("agentsV2") is True and "collabV1" not in agents, agents
        stats["unavailable"] += 1
        for op, extra in (
            ("room_inbox", {}),
            (
                "room_report_get",
                {},
            ),
            (
                "room_decide",
                {
                    "requestId": "m1-probe-" + uuid.uuid4().hex,
                    "expectedRevision": 1,
                    "action": "reply",
                    "inviteId": str(uuid.uuid4()),
                    "text": "x",
                },
            ),
        ):
            raised = None
            try:
                probe.call(op, roomId=room_id, agentsV2=True, collabV1=True, **extra)
            except Problem as exc:
                raised = str(exc)
            assert raised, f"{op} 应被拒绝"
            stats["unavailable"] += 1
        # 撤销：设备连接失效，被拒，零新写。
        before = len(probe_api.writes)
        Browser(origin, "dev").request("/duet/revoke", {"id": probe.config["id"]})
        probe.sync()
        assert probe.connected is False, "撤销后设备仍连接"
        raised = None
        try:
            probe.call("room_list", agentsV2=True)
        except Problem as exc:
            raised = str(exc)
        assert raised, "撤销后请求应被拒绝"
        rejected_at = len(probe_api.writes)
        assert rejected_at == before + 1, "只应出现被拒的这一次探测请求"
        probe.sync()
        stats["revoked_new"] = len(probe_api.writes) - rejected_at
        assert stats["revoked_new"] == 0, "撤销后不得再写出"
        stats["writes"] = len(writes) + len(probe_api.writes)
        assert_no_secrets("M1", writes, probe_api.writes, prompts, view)
        print(
            f"  PASS M1：可用入口 1（一期旧模式 {total} 条群消息），不可用入口 {stats['unavailable']}"
            "（collabV1 不回显/room_inbox/room_report_get/room_decide），"
            f"Fake 调用 {stats['fake']} 次，写请求 {stats['writes']} 次，撤销后新提交 {stats['revoked_new']}，"
            f"禁工具边界句全部存在，凭据/哨兵扫描为空；回收端口 {port} 与临时目录",
            flush=True,
        )
    assert_cleanup(origin, path)
    return stats


# ---------------------------------------------------------------------------
# M2a 新桌面 × 新服务（仅关闭协作开关）
# ---------------------------------------------------------------------------


def converge_availability(member, rounds=4, step=5):
    """Let the quiet availability re-read replace the pre-bind roster snapshot."""
    for _ in range(rounds):
        member.tick(step=step)
    roster = [r for rows in member.group.v2.server.values() for r in rows]
    assert roster and all(r.get("availability") == "online" for r in roster), roster


def enable_inbox(member):
    member.group.command("todo_enable", on=True)
    member.wait(
        lambda v: not member.group.v2.busy()
        and not member.group.v2.pending
        and not member.group.v2.queue,
        16,
    )
    v = member.wait(
        lambda v: v["inbox"]["enabled"]
        and v["inbox"]["state"] == "active"
        and v["inbox"]["todos"],
        30,
        step=4,
    )
    assert v["inbox"]["enabled"] and v["inbox"]["state"] == "active", v["message"]
    return v


def join_collab(member, topic_id, alias, role, inbox=False):
    """Mirror check_collaboration.Member.join, optionally without enabling the room todo."""
    g = member.group
    g.command("refresh")
    member.wait(
        lambda v: g.protocol == "v2" and g.v2 and g.v2.rooms and not g.v2.queue and not g.v2.pending,
        14,
    )
    assert g.protocol == "v2" and g.v2.rooms, member.view()["message"]
    room = member.room
    g.command("topic_probe", roomId=room["roomId"])
    member.wait(lambda v: room["roomId"] in g.v2.collab, 12)
    assert "话题" in member.view()["message"], member.view()["message"]
    g.command(
        "topic_bind",
        room=room,
        alias=alias,
        roleText=role,
        tid=member.tid,
        topicId=topic_id,
        consent=True,
    )
    v = member.wait(
        lambda v: g.v2.bindings and not g.v2.busy() and not g.v2.pending and not g.v2.queue, 16
    )
    assert v["agents"] and v["agents"][0]["alias"] == alias, v["message"]
    assert member.binding.get("collab") and member.binding.get("agentId"), v["message"]
    if inbox:
        v = enable_inbox(member)
    return v


def enter_request(room, material, text=None):
    text = text if text is not None else "一起看看 材料：" + material
    state = room.show(proposal_text(material, 2, 2, "independent"), text=text, uid="dev")
    assert state["request"] is None or state["request"]["state"] == "completed", state["request"]
    state = room.show(confirm_text(2, 2, "independent"), text="一起看看 确认", uid="dev")
    assert state["request"]["mode"] == "independent" and state["request"]["state"] == "active"
    return state


def group_m2a():
    print("R01 M2a 新桌面 × 新服务（仅关闭协作开关）", flush=True)
    stats = new_stats()
    with capture(), sandbox(room_source=True, profile="agentsV2") as (
        origin,
        call,
        path,
    ), ExitStack() as stack:
        port = urlsplit(origin).port
        messages = cg.suite_v2(origin, call, path, stack)
        assert messages >= 13, messages
        stats["available"] += 1
        legacy_prompts = all_prompts()
        assert legacy_prompts and all(BOUNDARY in p for p in legacy_prompts)
        print(f"  M2a 一期旧模式（agentsV2 绑定/轮询）可用：群消息 {messages} 条", flush=True)
        new = Member(origin, path, stack, "dev", "m2a-new", threads=("N1",))
        new.group.command("home_watch", on=True)
        v = new.wait(
            lambda v: new.group.protocol == "v2" and new.group.v2 and new.group.v2.rooms, 30, step=2
        )
        assert new.group.protocol == "v2" and new.group.v2.rooms, v["message"]
        for _ in range(15):
            new.tick(step=2)
        view = new.view()
        home = view["home"]
        room_id = new.group.v2.rooms[0]["roomId"]
        assert home["enabled"] is True and home["supported"] is True, home
        assert home["rows"] == [], ("服务端未回显 collabV1，首页不得显示待办", home["rows"])
        assert home["notice"] == "", home["notice"]
        assert room_id not in new.group.v2.collab, "服务端未回显 collabV1，不得认为已协商"
        assert view["inbox"]["enabled"] is False and view["report"]["enabled"] is False
        ops = room_ops(new)
        assert ops and set(ops) <= {"room_list", "room_agents"}, ops
        for w in new.api.writes:
            if str(w.get("op") or "").startswith("room"):
                assert w.get("agentsV2") is True, w
            if w.get("op") == "room_agents":
                assert w.get("collabV1") is True, w
        assert not (DISALLOWED_COLLAB_OPS & set(ops)), ops
        assert not new.fake.sent, "关闭协作开关时零 Codex 生成"
        stats["unavailable"] += 1
        # 直接探测 room_inbox 被拒；本房待办/汇报入口以固定中文提示失败关闭（不崩）。
        direct = None
        try:
            new.engine.tea.call("room_inbox", roomId=room_id, agentsV2=True, collabV1=True)
        except Problem as exc:
            direct = str(exc)
        assert direct, "关闭协作开关时 room_inbox 应被拒绝"
        stats["unavailable"] += 1
        for command in ("todo_enable", "report_enable"):
            raised = None
            try:
                new.group.command(command, on=True)
            except Problem as exc:
                raised = str(exc)
            assert raised and re.search(r"[\u4e00-\u9fff]", raised), (command, raised)
            assert raised == "请先绑定话题 Agent", (command, raised)
            stats["unavailable"] += 1
        # 撤销新桌面设备：连接失效、零新 room 请求。
        before = len(room_ops(new))
        Browser(origin, "dev").request("/duet/revoke", {"id": new.engine.tea.config["id"]})
        new.engine.tea.sync()
        assert new.engine.tea.connected is False
        for _ in range(8):
            new.tick(step=4)
        stats["revoked_new"] = len(room_ops(new)) - before
        assert stats["revoked_new"] == 0, room_ops(new)[before:]
        stats["fake"] = len(legacy_prompts)
        stats["writes"] = len(all_writes())
        assert_no_secrets("M2a", all_writes(), legacy_prompts, view)
        print(
            f"  PASS M2a：可用入口 1（一期旧模式 agentsV2），不可用入口 {stats['unavailable']}"
            "（collabV1 未回显→首页 0 行、room_inbox 拒绝、todo_enable/report_enable 固定提示「请先绑定话题 Agent」），"
            f"零 room_decide、零 Codex 生成；Fake 调用 {stats['fake']} 次，写请求 {stats['writes']} 次，"
            f"撤销后新提交 {stats['revoked_new']}，禁工具边界句保持，凭据/哨兵扫描为空；回收端口 {port}",
            flush=True,
        )
    assert_cleanup(origin, path)
    return stats


# ---------------------------------------------------------------------------
# M2b 新桌面 × 旧服务（旧 V1 形状）
# ---------------------------------------------------------------------------


def legacy_single_round(origin, call, path, stack, room):
    """A V1 legacy single question on the same server (Device falls back to V1 on its own)."""
    device = Device(origin, path, stack, "dev")
    start = room._tick("开房")
    notice = start["screen"][-1]
    assert re.fullmatch("已开房 .{8}，你是 A", notice), notice
    room.expected.append(notice)
    device.bind("A")
    room.show("已点名 A", **GROUP_EVENTS["single"])
    device.answer("选牛皮纸", "选纸")
    state = room.show("【A · Codex】\n选牛皮纸")
    assert state["jobs"] == 0, state
    room.show("已结束", "结束")
    device.poll(2)
    assert not device.group.binding
    return device, len(room.expected)


def group_m2b():
    print("R01 M2b 新桌面 × 旧服务（旧 V1 形状）", flush=True)
    stats = new_stats()
    with capture(), sandbox(room_source=True, profile="v1") as (
        origin,
        call,
        path,
    ), ExitStack() as stack:
        port = urlsplit(origin).port
        room = Room(call)
        room.step("M2b 新桌面探测与回退 V1")
        new = Member(origin, path, stack, "dev", "m2b-new", threads=("V1",))
        new.group.command("home_watch", on=True)
        v = new.wait(lambda v: new.group.protocol == "v1", 30, step=2)
        assert new.group.protocol == "v1", (new.group.protocol, v["message"])
        for _ in range(6):
            new.tick(step=2)
        view = new.view()
        home = view["home"]
        assert home["enabled"] is False and home["supported"] is False and home["rows"] == []
        assert home["notice"] == "当前服务端未启用话题协作，首页待办不可用", home
        assert "inbox" not in view and "report" not in view
        ops = [
            (w.get("op"), w.get("agentsV2"))
            for w in new.api.writes
            if str(w.get("op") or "").startswith("room")
        ]
        # 探测被拒后仅走 V1（room_list 不带 agentsV2），不产生 v2/协作/汇报/待办请求。
        assert ops and ops[0] == ("room_list", True), ops
        assert all(op == "room_list" for op, _ in ops), ops
        assert all(flag is not True for _, flag in ops[1:]), ops
        assert not (set(DISALLOWED_COLLAB_OPS) | {"room_agents"}) & {op for op, _ in ops}, ops
        assert not new.fake.sent
        stats["unavailable"] += 1
        print(f"  M2b 新桌面探测被拒后仅走 V1：{ops}；首页固定提示：{home['notice']}", flush=True)

        device, messages = legacy_single_round(origin, call, path, stack, room)
        stats["available"] += 1
        assert device.results == ["选牛皮纸"], device.results
        prompts = list(device.fake.sent)
        assert len(prompts) == 1 and all(BOUNDARY in p for _, p in prompts)
        stats["fake"] = len(prompts) + len(new.fake.sent)
        # 撤销：设备连接失效、零新 room 请求。
        before = len(room_ops(device))
        Browser(origin, "dev").request("/duet/revoke", {"id": device.group.tea.config["id"]})
        device.group.tea.sync()
        assert device.group.tea.connected is False
        device.poll(2)
        stats["revoked_new"] = len(room_ops(device)) - before
        assert stats["revoked_new"] == 0, room_ops(device)[before:]
        stats["writes"] = len(all_writes())
        assert_no_secrets("M2b", all_writes(), [p for _, p in prompts], view)
        print(
            f"  PASS M2b：可用入口 1（V1 绑定/单问/回执 {messages} 条群消息），不可用入口 {stats['unavailable']}"
            "（探测被拒→仅走 V1，首页固定提示，零 room_decide/room_report_*），"
            f"Fake 调用 {stats['fake']} 次，写请求 {stats['writes']} 次，撤销后新提交 {stats['revoked_new']}，"
            f"禁工具边界句保持，凭据/哨兵扫描为空；回收端口 {port}",
            flush=True,
        )
    assert_cleanup(origin, path)
    return stats


# ---------------------------------------------------------------------------
# M3 两端新版逐项启用
# ---------------------------------------------------------------------------


def group_m3():
    print(
        "R01 M3 两端新版逐项启用（新开关开：WB_ROOM_ENABLED=true、WB_ROOM_COLLAB_V1=true、WB_ROOM_AGENTS_V2 未设）",
        flush=True,
    )
    stats = new_stats()
    with capture(), sandbox(room_source=True, profile="collab") as (
        origin,
        call,
        path,
    ), ExitStack() as stack:
        port = urlsplit(origin).port
        room = Room(call)
        room.step("M3 ① 一期旧模式：V1 客户端在同一服务端完成一轮单问")
        # A V1-only client (old desktop proxy) never probes agentsV2; on the collab
        # service it must still finish one legacy round through the V1 endpoints.
        with old_desktop():
            legacy_device, legacy_messages = legacy_single_round(origin, call, path, stack, room)
        assert legacy_messages == 4, legacy_messages
        assert legacy_device.results == ["选牛皮纸"], legacy_device.results
        stats["available"] += 1
        # The V1 round leaves its legacy binding in that ended room; a following
        # collab proposal creates a fresh room for the chat (no legacy rows).
        st0 = room.quiet()
        assert st0["room"] is None, ("一期 V1 结束后房间应已结束", st0["room"])
        room.step("M3 ① 协作基线：collabV1 协商；首页/本房待办/汇报均未启用")
        material = "虚构活动方案，预算一万，分两期执行。"
        state = enter_request(room, material)
        topic_id = state["topic"]["id"]
        dev = Member(origin, path, stack, "dev", "m3-dev", threads=("D1",))
        v = join_collab(dev, topic_id, "A", "设计", inbox=False)
        assert dev.binding.get("collab") is True and dev.binding.get("agentId"), v["message"]
        assert v["inbox"]["enabled"] is False and v["inbox"]["state"] == "unknown", v["inbox"]
        assert v["report"]["enabled"] is False, v["report"]
        assert dev.view()["home"]["enabled"] is False and dev.view()["home"]["rows"] == []
        dev_ops = room_ops(dev)
        assert dev_ops and dev_ops[0] == "room_list" and {"room_list", "room_agents"} <= set(dev_ops)
        assert not (DISALLOWED_COLLAB_OPS & set(dev_ops)), dev_ops
        dev_agents = [w for w in dev.api.writes if w.get("op") == "room_agents"]
        assert dev_agents and all(w.get("agentsV2") is True for w in dev_agents), dev_agents
        assert all(set(w) <= {"op", "roomId", "agentsV2", "collabV1"} for w in dev_agents), dev_agents
        assert any(w.get("collabV1") is True for w in dev_agents), "协商后 room_agents 应带 collabV1"
        dev_binds = [w for w in dev.api.writes if w.get("op") == "room_agent_bind"]
        assert dev_binds and all(
            w.get("agentsV2") is True
            and w.get("collabV1") is True
            and w.get("topicId") == topic_id
            for w in dev_binds
        ), dev_binds
        assert not dev.fake.sent
        stats["available"] += 1
        print(
            "  M3 ① 协作基线：新桌面协商得 collabV1；首页待办/本房待办/汇报均未启用，"
            f"零 room_inbox/room_decide/room_report_*；一期 V1 单问同服务端通过（{legacy_messages} 条群消息）",
            flush=True,
        )

        room.step("M3 ② 启 B13 首页待办（只读）")
        home_dev = Member(origin, path, stack, "dev", "m3-home", threads=("H1",))
        home_dev.group.command("home_watch", on=True)
        home_view = None
        for _ in range(40):
            home_dev.tick(step=2)
            hv = home_dev.view()
            if hv.get("protocol") == "v2" and hv["home"]["rows"]:
                home_view = hv
                break
        assert home_view and home_view["home"]["rows"], (
            "首页待办未出现",
            home_dev.view().get("home"),
            home_dev.view().get("message"),
        )
        rows = home_view["home"]["rows"]
        assert len(rows) == 1 and rows[0]["state"] == "pending", rows
        row = rows[0]
        assert set(row) <= HOME_PROJECTION_KEYS | {"opened", "stage"}, set(row)
        assert row["roomShort"] and row["topicShort"] and row["expiresAtMs"], row
        assert material not in json.dumps(rows, ensure_ascii=False), "首页行不得带入材料正文"
        home_ops = room_ops(home_dev)
        assert home_ops and set(home_ops) <= {"room_list", "room_agents", "room_inbox"}, home_ops
        for w in home_dev.api.writes:
            if str(w.get("op") or "").startswith("room"):
                assert w.get("agentsV2") is True, w
            if w.get("op") in ("room_agents", "room_inbox"):
                assert w.get("collabV1") is True, w
        assert "room_decide" not in home_ops, home_ops
        assert not home_dev.fake.sent
        assert not home_dev.group.v2.bindings, "首页待办不得自动绑定话题 Agent"
        try:
            rec = home_dev.group.v2.inbox.room(home_dev.group.identity, row["roomId"])
        except Problem:
            rec = {}
        assert not (rec or {}).get("enabled"), "首页待办不得自动开启本房待办"
        stats["available"] += 1
        print(
            f"  M3 ② 首页待办：只读 room_list/room_agents/room_inbox 共 {len(home_ops)} 次，"
            f"显示 {len(rows)} 条最小投影行（无正文/草稿/请求号），零 room_decide、零 Codex，未自动开启本房待办",
            flush=True,
        )

        room.step("M3 ③ 逐项启 B05 本房待办：核对/草稿/reply/later/useAgent 与回执丢失重建核对")
        qa = Member(origin, path, stack, "qa", "m3-qa", threads=("Q1",))
        qa.join(topic_id, "B", "测试")
        converge_availability(qa)
        enable_inbox(dev)
        # The quiet availability re-read must replace the probe snapshot (which still
        # showed the room's pre-bind legacy row as revoked) before using the agent.
        converge_availability(dev)
        todo = dev.todo()
        assert todo["actions"] == ["reply", "useAgent", "later", "decline", "withdraw"], todo
        draft = "虚构草稿：仅本机保存，绝不进入模型输入。"
        dev.group.command("todo_save", todoId=todo["todoId"], text=draft)
        dev.settle()
        assert draft not in json.dumps(dev.api.writes, ensure_ascii=False), "草稿不得写出"
        first_answer = "虚构答复：陈屿建议先做一期试点。"
        dev.use_agent()
        job1, _prompt = dev.answer_agent(
            first_answer, must=(material, QUESTION, BOUNDARY), forbid=(draft,)
        )
        assert job1
        state = room.show(agent_answer("A", first_answer))
        assert state["answers"] == BASE_ANSWERS + 1 and state["jobs"] == 0, state["answers"]
        assert len(dev.fake.sent) == 1, "本房待办 Agent 生成应恰 1 次"
        qa_reply = "虚构答复：林澄手写确认一期。"
        qa.decide(qa.todo(), "reply", text=qa_reply)
        state = room.quiet()
        assert state["answers"] == BASE_ANSWERS + 2 and state["request"]["terminal"] == "independent_done", (
            state["request"]
        )
        assert not qa.fake.sent, "手写答复不得调用模型"

        room.step("M3 ③ 第二条请求：later、提交回执丢失、重建客户端按原 requestId 核对")
        material2 = "虚构活动第二版，只讨论虚构成本。"
        enter_request(room, material2)
        todo2 = dev.pending_todo()
        assert "later" in todo2["actions"], todo2
        dev.decide(todo2, "later")
        v = dev.view()
        row2 = next(t for t in v["inbox"]["todos"] if t["todoId"] == todo2["todoId"])
        assert row2["state"] == "later" and "reply" in row2["actions"], row2
        later_rev = row2["revision"]
        lost_answer = "虚构待核对答复：手写提交回执丢失。"
        dev.api.lose = "room_decide"
        dev.group.command(
            "todo_decide",
            todoId=todo2["todoId"],
            rev=later_rev,
            action="reply",
            text=lost_answer,
        )
        dev.tick(1, step=1)
        unknown = [(rid, rec) for rid, rec in dev.ledgers() if rec.get("state") == "unknown"]
        assert len(unknown) == 1, dev.ledgers()
        request_id, _record = unknown[0]
        assert len(dev.fake.sent) == 1, "手写答复不得调用模型"
        state = room.quiet()
        assert state["answers"] == BASE_ANSWERS + 3, ("服务端已应用该次提交（仅回执丢失）", state["answers"])
        room_id = dev.room["roomId"]
        events = dev.web.events(room_id)
        assert [e["kind"] for e in events] == [
            "question",
            "answer",
            "answer",
            "question",
            "answer",
        ], [e["kind"] for e in events]
        assert events[-1]["text"] == lost_answer and events[-1]["delivery"] == "delivered"
        assert lost_answer not in json.dumps(state["screen"], ensure_ascii=False), "手写答复不进群消息"
        before_ops = len(dev.api.writes)
        dev.restart()
        dev.wait(
            lambda v: bool(dev.ledgers()) and all(r.get("state") == "settled" for _, r in dev.ledgers()),
            80,
            step=2,
        )
        led = dev.ledgers()
        assert all(r.get("state") == "settled" for _, r in led), led
        assert any(rid == request_id and r.get("state") == "settled" for rid, r in led), led
        state = room.quiet()
        assert state["answers"] == BASE_ANSWERS + 3, "核对不得造成第二次公开"
        events2 = dev.web.events(room_id)
        assert [e["text"] for e in events2].count(lost_answer) == 1, "公开答复恰出现一次"
        decides = [w for w in dev.api.writes[before_ops:] if w.get("op") == "room_decide"]
        assert decides and all(w["requestId"] == request_id for w in decides), "只得以同一 requestId 核对"
        assert state["screen"] == room.expected, "群内可见消息未被改写"
        qa.decide(qa.pending_todo(), "reply", text="虚构答复：林澄完成第二条。")
        state = room.quiet()
        assert state["request"]["terminal"] == "independent_done", state["request"]
        assert not qa.fake.sent
        assert len(dev.fake.sent) == 1
        stats["available"] += 1
        print(
            "  M3 ③ 本房待办：reply/useAgent/later 可用，Fake 生成恰 1 次且输入含禁工具边界句、不含本机草稿；"
            f"回执丢失后重建按原 requestId {request_id} 核对 settled，公开答复恰 1 次，群消息未改写；零 room_report_*",
            flush=True,
        )

        room.step("M3 ④ 逐项启 C03 进展汇报（未在网页创建约定）")
        ops_before = len(dev.api.writes)
        dev.group.command("report_enable", on=True)
        dev.tick(step=2)
        rep = dev.view()["report"]
        assert rep["enabled"] is True and rep["available"] is True, rep
        assert rep["reports"] == [] and rep["authored"] == [], rep
        assert rep["notice"] == "尚无本人汇报约定；请先在网页创建并绑定本机 Agent 与话题", rep["notice"]
        assert rep["actions"]["can_prepare"] is False and rep["actions"]["can_toggle"] is True, rep
        gets = [w for w in dev.api.writes[ops_before:] if w.get("op") == "room_report_get"]
        report_ops = [
            w.get("op")
            for w in dev.api.writes[ops_before:]
            if str(w.get("op") or "").startswith("room_report")
        ]
        assert gets and set(report_ops) == {"room_report_get"}, report_ops
        for w in gets:
            assert set(w) == {"op", "roomId", "agentsV2", "collabV1"}, w
            assert w["agentsV2"] is True and w["collabV1"] is True, w
        first_count = len(gets)
        for _ in range(4):
            dev.tick(step=2)  # 8 秒内不应重复轮询
        assert (
            len([w for w in dev.api.writes[ops_before:] if w.get("op") == "room_report_get"])
            == first_count
        ), "汇报在轮询间隔内出现重试循环"
        for _ in range(3):
            dev.tick(step=2)  # 跨过 10 秒间隔后按既有间隔只读一次
        later = [w for w in dev.api.writes[ops_before:] if w.get("op") == "room_report_get"]
        assert len(later) == first_count + 1, ("汇报轮询节奏异常", later)
        report_all = [w.get("op") for w in dev.api.writes[ops_before:]]
        assert not (
            {"room_report_submit", "room_report_decide", "room_report_receipt"} & set(report_all)
        ), report_all
        assert len(dev.fake.sent) == 1
        report_view = dev.view()["report"]
        stats["unavailable"] += 1
        stats["available"] += 1
        print(
            f"  M3 ④ 进展汇报：仅 room_report_get×{len(later)}（严格含 roomId,agentsV2,collabV1，间隔 10 秒）；"
            f"未在网页创建本人约定→失败关闭，固定提示「{report_view['notice']}」，"
            "零 room_report_submit/decide/receipt，无重试循环；正例端到端由 C05 #35 覆盖",
            flush=True,
        )

        room.step("M3 ⑤ 禁工具：Fake 出现工具活动时停止自动转发、零新公开")
        material3 = "虚构活动第三版，只讨论虚构展台。"
        enter_request(room, material3)
        # dev is the first target of the independent request (next_turn), so its
        # useAgent immediately produces a job; the second target stays pending.
        dev.wait(
            lambda v: any(
                t["state"] == "pending" and t["target"] == "agent" for t in v["inbox"]["todos"]
            ),
            30,
            step=2,
        )
        tool_job = dev.start_agent()
        # One generation for the first request (completed) plus this one (in progress).
        sent_before = len(dev.fake.sent)
        assert sent_before == 2, len(dev.fake.sent)
        turn = dev.fake.data[dev.tid][0]
        assert turn["status"] == "inProgress", turn["status"]
        turn["items"].append({"type": "toolCall", "name": "shell"})
        for _ in range(10):
            dev.tick(step=2)
            if any(
                w.get("op") == "room_result" and w.get("jobId") == tool_job for w in dev.api.writes
            ):
                break
        results = [
            w for w in dev.api.writes if w.get("op") == "room_result" and w.get("jobId") == tool_job
        ]
        assert len(results) == 1, ("工具活动应只提交一次拦截结果", results)
        assert results[0]["status"] == "blocked" and "text" not in results[0], results[0]
        assert len(dev.fake.sent) == sent_before, "工具活动不得触发新的生成"
        view = dev.view()
        assert view["agents"][0]["phase"] != "preview", view["agents"][0]
        state = room.show("答复已拦截")
        assert state["room"]["state"] == "paused", state["room"]
        assert state["request"]["state"] == "paused", state["request"]
        assert state["answers"] == BASE_ANSWERS + 4, ("拦截结果不得成为公开答复", state["answers"])
        events3 = dev.web.events(room_id)
        assert [e["kind"] for e in events3].count("answer") == 4, [e["kind"] for e in events3]
        # Only the V1 round's answer and the first collab answer are public under alias A.
        assert [m for m in state["screen"] if m.startswith("【A · Codex】")] == [
            "【A · Codex】\n选牛皮纸",
            agent_answer("A", first_answer),
        ], "拦截结果不得外发"
        assert state["screen"] == room.expected
        stats["available"] += 1
        print(
            f"  M3 ⑤ 禁工具：注入工具活动项后仅提交 room_result(status=blocked，无正文)，零新公开、零新生成，"
            f"群内固定提示「答复已拦截」并暂停（job {tool_job}，绑定阶段 {view['agents'][0]['phase']}）",
            flush=True,
        )

        room.step("M3 ⑥ 逐项关闭：汇报→本房待办→首页待办")
        dev.group.command("report_enable", on=False)
        dev.group.command("todo_enable", on=False)
        home_dev.group.command("home_watch", on=False)
        dev.tick(2)
        home_dev.tick(2)
        dv = dev.view()
        assert dv["report"]["enabled"] is False, dv["report"]
        assert dv["inbox"]["enabled"] is False, dv["inbox"]
        hoff = home_dev.view()["home"]
        assert hoff["enabled"] is False and hoff["rows"] == [], hoff
        snap = (len(dev.api.writes), len(home_dev.api.writes), len(dev.fake.sent), len(qa.fake.sent))
        for _ in range(12):
            dev.tick(step=4)
            home_dev.tick(step=4)
        dev_new = [
            w.get("op")
            for w in dev.api.writes[snap[0] :]
            if str(w.get("op") or "").startswith("room")
        ]
        home_new = [
            w.get("op")
            for w in home_dev.api.writes[snap[1] :]
            if str(w.get("op") or "").startswith("room")
        ]
        assert not (DISALLOWED_COLLAB_OPS & set(dev_new)), dev_new
        assert not (DISALLOWED_COLLAB_OPS & set(home_new)), home_new
        assert not home_new, ("首页待办关闭后不应再请求", home_new)
        assert len(dev.fake.sent) == snap[2] and len(qa.fake.sent) == snap[3]
        assert home_dev.view()["home"]["rows"] == []
        assert dev.ledgers(), "已提交台账不应被删除"
        rec = dev.group.v2.reports.room(dev.group.identity, room_id)
        assert rec.get("enabled") is False, "关闭汇报应保留已提交记录"
        assert dev.group.protocol == "v2" and dev.binding.get("collab")
        dev.group.command("topic_probe", roomId=room_id)
        dev.wait(lambda v: room_id in dev.group.v2.collab, 12)
        assert room_id in dev.group.v2.collab, "协作基线仍应可用"
        stats["available"] += 1
        print(
            "  M3 ⑥ 回退：汇报→本房待办→首页待办关闭后入口消失、零新请求；已提交台账/记录保留；协作基线仍可用",
            flush=True,
        )

        room.step("M3 ⑦ 撤销设备授权：dev 设备失效，零新提交；qa 设备不受影响")
        counted = ("room_decide", "room_result", "room_report_submit", "room_report_decide")
        revoked_before = len([w for w in dev.api.writes if w.get("op") in counted])
        Browser(origin, "dev").request("/duet/revoke", {"id": dev.group.tea.config["id"]})
        dev.group.tea.sync()
        assert dev.group.tea.connected is False
        for _ in range(8):
            dev.tick(step=4)
        state = room.show("授权失效，已暂停")
        assert state["room"] is not None and state["room"]["state"] == "paused", state["room"]
        revoked_after = len([w for w in dev.api.writes if w.get("op") in counted])
        stats["revoked_new"] = revoked_after - revoked_before
        assert stats["revoked_new"] == 0, "撤销后不得新提交"
        raised = None
        try:
            dev.group.command("todo_enable", on=True)
        except Problem as exc:
            raised = str(exc)
        assert raised, "撤销后待办操作应被拒绝"
        for _ in range(4):
            dev.tick(step=4)
        assert len([w for w in dev.api.writes if w.get("op") in counted]) == revoked_before
        assert qa.group.tea.connected is True, "另一设备不应受撤销影响"
        qv = qa.wait(lambda v: v["inbox"]["state"] == "paused", 30, step=4)
        assert qv["inbox"]["state"] == "paused", qv["message"]
        qa_pending = [t for t in qv["inbox"]["todos"] if t["state"] == "pending"]
        assert qa_pending, ("暂停后仍应有未处理的本人待办", qv["inbox"]["todos"])
        refused(qa, qa_pending[0], "useAgent")
        state = room.quiet()
        assert state["screen"] == room.expected
        stats["fake"] = len(all_prompts())
        stats["writes"] = len(all_writes())
        assert_no_secrets(
            "M3",
            all_writes(),
            all_prompts(),
            state,
            report_view,
            home_view,
            hoff,
            dv,
        )
        print(
            f"  PASS M3：可用入口 {stats['available']}，不可用入口 {stats['unavailable']}，Fake 调用 {stats['fake']} 次，"
            f"写请求 {stats['writes']} 次，撤销后新提交 {stats['revoked_new']}；工具活动零公开；"
            f"房间按服务端实测 {state['room']['state']}，jobs={state['jobs']}；另一设备连接未受影响；"
            f"凭据/哨兵扫描为空；回收端口 {port}",
            flush=True,
        )
    assert_cleanup(origin, path)
    return stats


GROUPS = (
    ("M1", group_m1, "新服务关闭新开关 × 旧桌面（旧协议代理）"),
    ("M2a", group_m2a, "新桌面 × 新服务（仅关闭协作开关）"),
    ("M2b", group_m2b, "新桌面 × 旧服务（旧 V1 形状）"),
    ("M3", group_m3, "两端新版逐项启用"),
)


def main():
    if not __debug__:
        raise RuntimeError("请关闭 Python 优化，以启用断言")
    if sys.argv[1:]:
        raise SystemExit("本脚本不接受参数")
    source = require_env()
    print("模拟飞书与模拟 Codex，隔离 PostgreSQL；只回环，不连接真实飞书、真实模型或任何外网", flush=True)
    print(f"只读 Halo 验收源：{source}", flush=True)
    totals = new_stats()
    for name, func, title in GROUPS:
        stats = func()
        for key in totals:
            totals[key] += stats[key]
        print(f"通过 {name}：{title}", flush=True)
    print(
        f"通过：R01 两仓兼容矩阵 {len(GROUPS)} 组串行；可用入口 {totals['available']}，不可用入口 {totals['unavailable']}，"
        f"Fake 调用 {totals['fake']} 次，写请求 {totals['writes']} 次，撤销后新提交 {totals['revoked_new']}；"
        "临时库与进程已回收。凭据不进包：见 verify_release 断言",
        flush=True,
    )


if __name__ == "__main__":
    main()
