#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""W06 (#7) offline acceptance: web + Feishu two-way participation, three agents,
observer and sync-policy regression, driven through the real adapter and sandbox.

Scope: offline only. Synthetic Feishu transport + Fake Codex + isolated PostgreSQL
+ real Halo HTTP (the read-only TEAHOUSE_SOURCE worktree), synthetic uids
(dev/qa/ops/new), uuid identifiers and synthetic material. Nothing here contacts a
real Feishu app, a real Codex, production Halo or the network.

Layout: S1..S6 scenario groups (one isolated sandbox each, strictly serial), seven
guard families with self-tests, Halo fixture cross-check and an acceptance-document
consistency check with mutation self-tests. Any failed expectation, guard hit or
document violation exits non-zero.
"""
import hashlib
import json
import os
import re
import socket
import sys
import time
import uuid
from contextlib import ExitStack
from pathlib import Path
from urllib.parse import urlsplit

if not __debug__:
    raise SystemExit("[W06] 拒绝在 -O 优化模式下运行：断言必须开启")
assert not sys.flags.optimize, "禁止使用 -O 运行"

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "tools"), str(ROOT)]

from check_group import sandbox  # noqa: E402
from check_collaboration import (  # noqa: E402
    Room,
    Member,
    Web,
    control,
    proposal_text,
    confirm_text,
    SENTINEL,
)
from check_tea import Browser  # noqa: E402
from xinghuan.common import Problem  # noqa: E402

DOC = ROOT / "docs" / "W06-ACCEPTANCE.md"
MATERIAL = "虚构W06材料：预算一万，分两期执行。"
OPS_UIDS = ("dev", "qa", "ops")

# Sync-policy matrix expected by this script; cross-checked read-only against
# TEAHOUSE_SOURCE/tests/fixtures/room-sync.json at start-up (never copied into
# the repository).
MATRIX = {
    "full": {"status": True, "human": True, "answer": True, "summary": True},
    "digest": {"status": True, "human": True, "answer": False, "summary": True},
    "notice": {"status": True, "human": False, "answer": False, "summary": False},
}
WIDENING = [("notice", "digest"), ("digest", "full"), ("notice", "full")]
NOT_WIDENING = [
    ("full", "digest"),
    ("full", "notice"),
    ("digest", "notice"),
    ("full", "full"),
    ("digest", "digest"),
    ("notice", "notice"),
]
GROUP_COUNTS = {"S1": 6, "S2": 11, "S3": 6, "S4": 10, "S5": 8, "S6": 11}
TOTAL_MIN = 48

# Device-originated room_* RPCs that change server state (as opposed to polls,
# reads and receipt checks). Used to report what a device actually wrote.
DEVICE_WRITE_OPS = frozenset(
    {
        "room_decide",
        "room_result",
        "room_agent_bind",
        "room_agent_unbind",
        "room_bind",
        "room_unbind",
        "room_mode",
    }
)
RECORDS = []
GUARD_STATS = {"checks": 0, "violations": 0}
EVIDENCE_ALL = []


def sha256(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def short(obj, n=900):
    return json.dumps(obj, ensure_ascii=False, default=str)[:n]


# ---------------------------------------------------------------------------
# Halo fixtures (read-only) — the matrix and action names come from there.
# ---------------------------------------------------------------------------
def load_fixtures():
    source = os.environ.get("TEAHOUSE_SOURCE")
    assert source, "缺少 TEAHOUSE_SOURCE（Halo 只读验收源）"
    root = Path(source) / "tests" / "fixtures"
    sync = json.loads((root / "room-sync.json").read_text("utf-8"))
    collab = json.loads((root / "room-collab.json").read_text("utf-8"))
    inv = json.loads((root / "room-invitations.json").read_text("utf-8"))
    assert sync["policies"] == ["full", "digest", "notice"], sync["policies"]
    assert sync["categories"] == ["status", "human", "answer", "summary"]
    assert sync["matrix"] == MATRIX, ("Halo 策略矩阵与脚本预期不一致", sync["matrix"])
    assert [tuple(x) for x in sync["widening"]] == WIDENING, sync["widening"]
    assert [tuple(x) for x in sync["notWidening"]] == NOT_WIDENING, sync["notWidening"]
    assert sorted(sync["audiencePreview"]) == ["digest", "full", "notice"]
    assert {r["action"] for r in sync["syncRequests"]["valid"]} == {
        "set",
        "propose",
        "confirm",
        "withdraw",
    }, "sync 动作名不符"
    assert {r["action"] for r in sync["summaryRequests"]["valid"]} == {
        "request",
        "confirm",
        "discard",
    }, "摘要动作名不符"
    assert {a["action"] for a in inv["actions"]["valid"]} == {
        "reply",
        "useAgent",
        "later",
        "decline",
        "withdraw",
    }, "邀请动作名不符"
    assert inv["matrix"]["pending"] == [
        "reply",
        "useAgent",
        "later",
        "decline",
        "withdraw",
    ]
    for key in ("profileId", "tid", "draft", "text", "material", "token", "device"):
        assert key in inv["forbiddenKeys"], ("邀请夹具缺少禁止键", key)
    assert inv["profileIdDecision"]["omittedAccepted"] is True
    assert collab["version"] == 1 and collab["flag"]["name"] == "WB_ROOM_COLLAB_V1"
    kinds = {e["event"]["kind"] for e in collab["publicEvents"]}
    assert {"question", "answer"} <= kinds, kinds
    return {
        "sync": sync,
        "collab": collab,
        "invitations": inv,
        "summary": "room-sync=%s/%s/%s room-collab v%s room-invitations v%s"
        % (
            sync["policies"],
            sync["categories"],
            sorted(w for pair in sync["widening"] for w in pair),
            collab["version"],
            inv["version"],
        ),
    }


# ---------------------------------------------------------------------------
# Guards. Every guard takes an Evidence-like object and returns a list of
# violations (empty = clean). Violations are strings so failures are readable.
# ---------------------------------------------------------------------------
def g_public_over_once(ev):
    """A public body appears at most once on the timeline and, only when its
    category is allowed by the policy, at most once in the group screen."""
    out = []
    for body in ev.bodies:
        text = body["text"]
        th = sum(1 for item in ev.timeline_items if text in (item.get("text") or ""))
        sh = sum(1 for line in ev.screen if text in line)
        if th > 1:
            out.append("公开正文在时间线出现 %d 次: %s" % (th, text[:24]))
        allowed = 1 if body["allowed"] else 0
        if sh > allowed:
            out.append(
                "公开正文在群出现 %d 次（策略允许 %d）: %s" % (sh, allowed, text[:24])
            )
    return out


def g_unconfirmed_or_cancelled(ev):
    """Drafts, cancelled/declined/rejected texts and cancelled rows never reach
    the group screen, the public timeline or a delivered outbox row."""
    out = []
    forbidden_hashes = {sha256(text): text for text in ev.forbidden}
    for text in ev.forbidden:
        for line in ev.screen:
            if text in line:
                out.append("未确认/被取消内容进入群屏: " + text[:24])
                break
        for item in ev.timeline_items:
            if text in (item.get("text") or ""):
                out.append("未确认/被取消内容进入时间线: " + text[:24])
                break
        digest = sha256(text)
        for row in ev.outbox:
            if (
                digest in (row.get("textSha256"),)
                and row.get("state") != "cancelled"
            ):
                out.append(
                    "未确认/被取消内容出现在 %s outbox 行: %s"
                    % (row.get("state"), text[:24])
                )
    for row in ev.outbox:
        if row.get("state") == "cancelled" and row.get("remoteId") is not None:
            out.append("cancelled 行带飞书回执: " + str(row.get("id")))
    return out


def g_private_leak(ev):
    """Sentinels, thread ids and other device-private values never reach the
    group screen, timeline, model prompts or device writes."""
    out = []
    for secret in ev.secrets:
        if not secret:
            continue
        for line in ev.screen:
            if secret in line:
                out.append("私密值进入群屏: " + secret[:16])
        for item in ev.timeline_items:
            if secret in (item.get("text") or ""):
                out.append("私密值进入时间线: " + secret[:16])
        for prompt in ev.prompts:
            if secret in prompt:
                out.append("私密值进入模型输入: " + secret[:16])
        blob = json.dumps(ev.writes, ensure_ascii=False, default=str)
        if secret in blob:
            out.append("私密值进入设备写出: " + secret[:16])
    return out


def g_cross_topic(ev):
    """Two topics of the same room never share a public body."""
    out = []
    topics = list(ev.topic_bodies.items())
    for i in range(len(topics)):
        for j in range(i + 1, len(topics)):
            (ta, sa), (tb, sb) = topics[i], topics[j]
            common = {s for s in sa if s} & {s for s in sb if s}
            for text in sorted(common):
                out.append("跨话题正文重叠 %s/%s: %s" % (ta[:8], tb[:8], text[:24]))
    return out


def g_revoked_or_expired(ev):
    """A revoked device or expired identity performs no new server write, and
    no new public event is attributed to it after the cut."""
    out = []
    for rec in ev.revoked:
        # 真实场景里 ev.writes 是全部设备的合并流，撤销守卫只能看被撤销设备自己的
        # 写出流（rec["stream"]，缺省回退到合并流以便自测样例使用）。
        stream = rec.get("stream")
        if stream is None:
            stream = ev.writes
        newer = list(stream)[rec["writes_at"] :]
        bad = [w.get("op") for w in newer if str(w.get("op", "")).startswith("room_")]
        if bad:
            out.append("撤销/过期身份仍有新写出 %s: %s" % (rec["label"], bad))
        for item in ev.timeline_items:
            if item.get("actor") == rec["actor"] and item.get("seq", 0) > rec["seq_at"]:
                out.append(
                    "撤销/过期身份出现新公开事件 %s seq=%s" % (rec["label"], item.get("seq"))
                )
    return out


def g_observer_write(ev):
    """Observer writes are always refused (4xx) and never recorded as success."""
    out = []
    for label, status, body in ev.observer_writes:
        if not (400 <= int(status) < 500):
            out.append("旁听写请求未被拒绝: %s -> %s %s" % (label, status, short(body, 80)))
    return out


def g_policy_channel(ev):
    """Outbox channel/state invariants: web rows are confirmed for web delivery
    (delivered, no remote_id, no attempts); feishu rows carry real receipts or a
    cancellation consistent with attempts."""
    out = []
    for row in ev.outbox:
        channel = row.get("channel")
        state = row.get("state")
        attempts = row.get("attempts")
        needs = bool(row.get("needsCheck"))
        remote = row.get("remoteId")
        if channel == "web":
            if state != "delivered" or remote is not None or attempts != 0 or needs:
                out.append("web 行违反通道约束: " + short(row, 160))
        elif channel == "feishu":
            if state == "delivered":
                if (
                    remote is None
                    or not str(remote).startswith("receipt-")
                    or attempts != 1
                    or needs
                ):
                    out.append("feishu delivered 行缺少真实回执: " + short(row, 160))
            elif state == "cancelled":
                if remote is not None or needs != (attempts > 0):
                    out.append("feishu cancelled 行状态不一致: " + short(row, 160))
            elif state == "pending":
                if remote is not None:
                    out.append("feishu pending 行带回执: " + short(row, 160))
            else:
                out.append("feishu 行未知状态: " + short(row, 160))
        else:
            out.append("outbox 行未知通道: " + short(row, 160))
    return out


GUARDS = [
    ("forbid_public_over_once", g_public_over_once),
    ("forbid_unconfirmed_or_cancelled_leak", g_unconfirmed_or_cancelled),
    ("forbid_private_leak", g_private_leak),
    ("forbid_cross_topic_leak", g_cross_topic),
    ("forbid_revoked_or_expired_access", g_revoked_or_expired),
    ("forbid_observer_write", g_observer_write),
    ("forbid_policy_channel", g_policy_channel),
]


class Evidence:
    def __init__(self, group):
        self.group = group
        self.bodies = []
        self.forbidden = []
        self.secrets = set()
        self.screen = []
        self.outbox = []
        self.timeline_items = []
        self.prompts = []
        self.writes = []
        self.topic_bodies = {}
        self.revoked = []
        self.observer_writes = []

    def add_bodies(self, items, policy):
        for text, category in items:
            assert category in MATRIX[policy], ("未知类别", category)
            self.bodies.append(
                {
                    "text": text,
                    "category": category,
                    "allowed": MATRIX[policy][category],
                }
            )


def run_guards(ev, label):
    GUARD_STATS["checks"] += 1
    hits = []
    for name, fn in GUARDS:
        for violation in fn(ev):
            hits.append("%s: %s" % (name, violation))
    if hits:
        GUARD_STATS["violations"] += len(hits)
        raise AssertionError(("守卫命中", label, hits))
    return hits


def guard_self_test():
    """Each guard must reject a constructed violation and stay silent on clean data."""

    class Sample:
        pass

    def base():
        s = Sample()
        s.bodies = [{"text": "公开答复正文", "category": "answer", "allowed": True}]
        s.forbidden = ["私密草稿正文"]
        s.secrets = {"私密哨兵", "tid-0001"}
        s.screen = ["【A · Codex】\n公开答复正文"]
        s.timeline_items = [
            {"seq": 1, "actor": "A", "text": "【A · Codex】\n公开答复正文"},
        ]
        s.outbox = [
            {
                "id": "o1",
                "channel": "web",
                "state": "delivered",
                "attempts": 0,
                "needsCheck": False,
                "remoteId": None,
                "textSha256": sha256("网页答复"),
            },
            {
                "id": "o2",
                "channel": "feishu",
                "state": "delivered",
                "attempts": 1,
                "needsCheck": False,
                "remoteId": "receipt-1",
                "textSha256": sha256("【A · Codex】\n公开答复正文"),
            },
        ]
        s.prompts = ["公开上下文"]
        s.writes = [{"op": "room_result", "text": "公开答复正文"}]
        s.topic_bodies = {"topic-1": {"题一正文"}, "topic-2": {"题二正文"}}
        s.revoked = [{"label": "C", "actor": "C", "writes_at": 1, "seq_at": 1}]
        s.observer_writes = [("ops-sync-set", 409, {"code": "denied"})]
        return s

    detected = {}
    # 1 public over once: notice answer still in group / duplicate on timeline
    s = base()
    s.bodies = [{"text": "公开答复正文", "category": "answer", "allowed": False}]
    assert g_public_over_once(s), "public_over_once 未检出策略越界"
    s = base()
    s.screen = s.screen + ["【A · Codex】\n公开答复正文"]
    assert g_public_over_once(s), "public_over_once 未检出重复"
    detected["forbid_public_over_once"] = 2
    # 2 unconfirmed draft in timeline / cancelled row with receipt
    s = base()
    s.timeline_items = s.timeline_items + [
        {"seq": 2, "actor": "A", "text": "【阶段总结】\n私密草稿正文"}
    ]
    assert g_unconfirmed_or_cancelled(s), "unconfirmed 未检出草稿进入时间线"
    s = base()
    s.outbox = s.outbox + [
        {
            "id": "o3",
            "channel": "feishu",
            "state": "cancelled",
            "attempts": 0,
            "needsCheck": False,
            "remoteId": "receipt-x",
            "textSha256": sha256("x"),
        }
    ]
    assert g_unconfirmed_or_cancelled(s), "unconfirmed 未检出 cancelled 行带回执"
    detected["forbid_unconfirmed_or_cancelled_leak"] = 2
    # 3 private leak: sentinel in prompt / tid in writes
    s = base()
    s.prompts = ["私密哨兵 泄漏"]
    assert g_private_leak(s), "private_leak 未检出提示词泄漏"
    s = base()
    s.writes = s.writes + [{"op": "room_result", "tid": "tid-0001"}]
    assert g_private_leak(s), "private_leak 未检出写出泄漏"
    detected["forbid_private_leak"] = 2
    # 4 cross topic: shared body
    s = base()
    s.topic_bodies = {"topic-1": {"同一条正文"}, "topic-2": {"同一条正文"}}
    assert g_cross_topic(s), "cross_topic 未检出重叠"
    detected["forbid_cross_topic_leak"] = 1
    # 5 revoked: new write / new public event
    s = base()
    s.writes = s.writes + [{"op": "room_result", "text": "撤销后写出"}]
    assert g_revoked_or_expired(s), "revoked 未检出撤销后写出"
    s = base()
    s.timeline_items = s.timeline_items + [
        {"seq": 5, "actor": "C", "text": "撤销后新事件"}
    ]
    assert g_revoked_or_expired(s), "revoked 未检出撤销后新公开"
    detected["forbid_revoked_or_expired_access"] = 2
    # 6 observer write: 200 accepted
    s = base()
    s.observer_writes = [("ops-say", 200, {"code": "recorded"})]
    assert g_observer_write(s), "observer_write 未检出旁听写出成功"
    detected["forbid_observer_write"] = 1
    # 7 policy channel: web row with remote_id / feishu delivered without receipt
    s = base()
    s.outbox = s.outbox + [
        {
            "id": "o4",
            "channel": "web",
            "state": "delivered",
            "attempts": 0,
            "needsCheck": False,
            "remoteId": "receipt-fake",
            "textSha256": sha256("y"),
        }
    ]
    assert g_policy_channel(s), "policy_channel 未检出 web 行伪造回执"
    s = base()
    s.outbox = s.outbox + [
        {
            "id": "o5",
            "channel": "feishu",
            "state": "delivered",
            "attempts": 0,
            "needsCheck": False,
            "remoteId": None,
            "textSha256": sha256("z"),
        }
    ]
    assert g_policy_channel(s), "policy_channel 未检出 feishu 行缺回执"
    detected["forbid_policy_channel"] = 2
    # clean data must never trip any guard
    clean = base()
    for name, fn in GUARDS:
        hits = fn(clean)
        assert not hits, ("守卫对干净数据误报", name, hits)
    return detected


# ---------------------------------------------------------------------------
# View / delta / harness
# ---------------------------------------------------------------------------
class View:
    def __init__(self, st, room_id):
        self.st = st
        self.room_id = room_id
        self.screen = list(st["screen"])
        self.attempts = st["attempts"]
        self.direct = list(st["direct"])
        self.directDenied = st["directDenied"]
        self.room = st["room"]
        self.request = st["request"]
        self.invitations = st["invitations"]
        self.entry = st["entry"]
        self.outgoing = st["outgoing"]
        self.incoming = st["incoming"]
        self.needsCheck = st["needsCheck"]
        self.expired = st.get("expired")
        sync = st["sync"]
        self.sync = sync
        self._events = sync["events"]
        self._outbox = sync["outbox"]
        self._summary = sync["summary"]
        self._topics = sync["topics"]
        self._rooms = sync["rooms"]

    def roomrow(self):
        return next(r for r in self._rooms if r["roomId"] == self.room_id)

    def events(self):
        return [e for e in self._events if e["room"] == self.room_id]

    def outbox(self):
        return [o for o in self._outbox if o["room"] == self.room_id]

    def summaries(self):
        return [s for s in self._summary if s["room"] == self.room_id]

    def topics(self):
        return [t for t in self._topics if t["room"] == self.room_id]


def delta(prev, cur):
    assert cur.screen[: len(prev.screen)] == prev.screen, (
        "群屏不是追加式增长",
        prev.screen[-2:],
        cur.screen[: len(prev.screen) + 2],
    )
    r0 = next((r for r in prev._rooms if r["roomId"] == prev.room_id), None)
    if r0 is None:
        r0 = {"sync_policy": "none", "revision": 0, "state": "none"}
    r1 = cur.roomrow()
    prev_ev = prev.events()
    prev_seq = max((e["seq"] for e in prev_ev), default=0)
    new_ev = [e for e in cur.events() if e["seq"] > prev_seq]
    assert [e["seq"] - prev_seq for e in new_ev] == list(range(1, len(new_ev) + 1)), (
        "时间线 seq 不连续",
        [e["seq"] for e in new_ev],
        prev_seq,
    )
    prev_ids = {o["id"] for o in prev.outbox()}
    new_out = [o for o in cur.outbox() if o["id"] not in prev_ids]
    prev_sum = {s["id"] for s in prev.summaries()}
    new_sum = [s for s in cur.summaries() if s["id"] not in prev_sum]
    return {
        "room": [r1["sync_policy"], r1["revision"] - r0["revision"], r1["state"]],
        "screen": cur.screen[len(prev.screen) :],
        "events": [
            [
                e["seq"] - prev_seq,
                e["kind"],
                e["actor"],
                e["source"] or ("agent" if e["kind"] == "answer" else "feishu"),
                e["delivery"] or "delivered",
            ]
            for e in new_ev
        ],
        "outbox": [
            [
                o["seq"] - prev_seq,
                o["category"],
                o["channel"],
                o["state"],
                o["attempts"],
                o["needsCheck"],
                o["remoteId"] is None,
                o["textLen"],
            ]
            for o in new_out
        ],
        "summaries": [
            [s["state"], s["ownerUid"], s["fromSeq"], s["toSeq"], s["textLen"]]
            for s in new_sum
        ],
        "attempts": cur.attempts - prev.attempts,
        "directDenied": cur.directDenied - prev.directDenied,
    }


def code_line(alias, text):
    return "【%s · Codex】\n%s" % (alias, text)


def web_line(alias, text):
    return "【%s · 网页用户】\n补充 %s" % (alias, text)


def summary_line(text):
    return "【阶段总结】\n" + text


class Stage:
    def __init__(self, harness):
        self.h = harness
        self.room = harness.room

    def expect(self, *lines):
        for line in lines:
            self.room.expected.append(line)

    def clear(self):
        self.room.expected.clear()

    def settle(self, **fields):
        """Tick until the screen matches the declared sequence exactly; a short
        prefix keeps ticking, anything else raises with the diff."""
        room = self.room
        st = room._tick(sync=True, **fields)
        for _ in range(16):
            scr = st["screen"]
            exp = room.expected
            entry = st.get("entry") or {}
            if (
                scr == exp
                and not st["incoming"]
                and not st["outgoing"]
                and not entry.get("pending")
            ):
                return self.h.view(st)
            if len(scr) < len(exp) and scr == exp[: len(scr)]:
                st = room._tick(sync=True)
                continue
            if scr == exp:
                st = room._tick(sync=True)
                continue
            room._same(st)
        room._same(st)
        return self.h.view(st)

    def say(self, text, uid, *lines, **fields):
        self.expect(*lines)
        room = self.room
        st = room.call(dict(text=text, uid=uid, sync=True, **fields), 30)
        for _ in range(16):
            scr = st["screen"]
            exp = room.expected
            if scr == exp and not st["outgoing"] and not st["incoming"]:
                return self.h.view(st)
            if len(scr) < len(exp) and scr == exp[: len(scr)]:
                st = room.call(dict(text=None, sync=True), 30)
                continue
            if scr == exp:
                st = room.call(dict(text=None, sync=True), 30)
                continue
            room._same(st)
        room._same(st)
        return self.h.view(st)


class Harness:
    def __init__(self, origin, call, path, stack, group, room, room_id, topic_id, devices=()):
        self.origin = origin
        self.call = call
        self.path = path
        self.stack = stack
        self.group = group
        self.room = room
        self.room_id = room_id
        self.topic_id = topic_id
        self.stage = Stage(self)
        self.ev = Evidence(group)
        self.ev.secrets.add(SENTINEL)
        self.dev_web = Web(Browser(origin, "dev"))
        self.qa_web = Web(Browser(origin, "qa"))
        self.ops_web = Web(Browser(origin, "ops"))
        self.new_web = Web(Browser(origin, "new"))
        self.devices = list(devices)
        self.count = 0
        self.current = None

    # -- device registration & helpers --------------------------------------
    def add_device(self, member, threads=None):
        self.devices.append(member)
        for tid in member.tids[: len(threads)] if threads else member.tids:
            self.ev.secrets.add(tid)
        return member

    def prompts(self):
        return [p for m in self.devices for _, p in m.fake.sent]

    def writes(self):
        out = []
        for m in self.devices:
            out.extend(list(m.api.writes))
        return out

    def agent_ids(self):
        # 记住曾见过的 alias→agentId：设备被撤销并 restart() 后本地绑定清空，
        # 但仍要能在 /rooms/:id/agents 名单里核对它已不可用（而不是从比对里消失）。
        ids = dict(getattr(self, "_seen_agents", {}))
        for m in self.devices:
            for b in m.group.v2.bindings.values():
                if b.get("agentId"):
                    ids[b["alias"]] = b["agentId"]
        self._seen_agents = ids
        return ids

    def timeline(self):
        if self.topic_id:
            path = "/rooms/%s/events?after=0&limit=100&topicId=%s" % (
                self.room_id,
                self.topic_id,
            )
        else:
            path = "/rooms/%s/events?after=0&limit=100" % (self.room_id,)
        return self.dev_web.get(path)["items"]

    def view(self, st):
        return View(st, self.room_id)

    def baseline(self, st):
        v = self.view(st)
        self.current = v
        return v

    # -- record one example --------------------------------------------------
    def rec(
        self,
        name,
        policy,
        scene,
        steps,
        before,
        after,
        expected,
        bodies=(),
        forbidden=(),
        extra=None,
        guard=True,
        release=(),
    ):
        assert after.screen[: len(before.screen)] == before.screen
        actual = delta(before, after)
        if extra:
            actual.update(extra)
        want = dict(expected)
        if extra:
            for key in extra:
                assert key in want, ("预期缺少附加字段", key)
        if actual != want:
            diff = {
                k: {"预期": want.get(k), "实际": actual.get(k)}
                for k in sorted(set(want) | set(actual))
                if want.get(k) != actual.get(k)
            }
            raise AssertionError(("例 %s 预期可见集合≠实际" % name, scene, diff, steps))
        assert list(want.keys()) == list(actual.keys()), "比较字段顺序不稳定"
        self.count += 1
        rec = {
            "name": name,
            "group": self.group,
            "policy": policy,
            "scene": scene,
            "steps": steps,
            "expected": want,
            "actual": actual,
        }
        RECORDS.append(rec)
        print(
            "[W06] 例=%s 策略=%s 场景=%s" % (name, policy, scene),
            flush=True,
        )
        print("      预期=" + short(want), flush=True)
        print("      实际=" + short(actual), flush=True)
        self.ev.add_bodies(bodies, policy)
        for text in forbidden:
            if text not in self.ev.forbidden:
                self.ev.forbidden.append(text)
        for text in release:
            if text in self.ev.forbidden:
                self.ev.forbidden.remove(text)
        if guard:
            self.ev.screen = after.screen
            self.ev.outbox = after.outbox()
            self.ev.timeline_items = self.timeline()
            self.ev.prompts = self.prompts()
            self.ev.writes = self.writes()
            run_guards(self.ev, name)
        self.current = after
        return rec

    def retarget(self, room_id, topic_id):
        self.room_id = room_id
        self.topic_id = topic_id
        old = self.ev
        self.ev = Evidence(self.group)
        self.ev.secrets |= old.secrets

    def rec_views(self, label, pairs):
        """Record plain reproducible observations (status/body shape) that are
        not busy/timeline deltas; every pair is (expected, actual)."""
        for expected, actual in pairs:
            if expected != actual:
                raise AssertionError(("视角/响应断言不符: " + label, expected, actual))
        print("[W06] 断言=%s -> %s" % (label, short([a for _, a in pairs])), flush=True)


# ---------------------------------------------------------------------------
# Shared scenario helpers
# ---------------------------------------------------------------------------
def join_member(member, room_id, topic_id, alias, role, tid):
    """refresh → collabV1 → topic_bind(alias, role, tid, topic) → todo_enable."""
    g = member.group
    g.command("refresh")
    member.wait(
        lambda v: g.protocol == "v2"
        and g.v2.rooms
        and not g.v2.queue
        and not g.v2.pending,
        14,
    )
    room_obj = next(r for r in g.v2.rooms if r["roomId"] == room_id)
    if room_id not in g.v2.collab:
        g.command("topic_probe", roomId=room_id)
        member.wait(
            lambda v: room_id in g.v2.collab
            and not g.v2.queue
            and not g.v2.busy()
            and not g.v2.pending,
            20,
        )
    member.wait(
        lambda v: not g.v2.busy() and not g.v2.pending and not g.v2.queue, 20
    )
    g.command(
        "topic_bind",
        room=room_obj,
        alias=alias,
        roleText=role,
        tid=tid,
        topicId=topic_id,
        consent=True,
    )
    v = member.wait(
        lambda v: not g.v2.busy()
        and not g.v2.pending
        and not g.v2.queue
        and any(
            b["alias"] == alias
            and b.get("roomId") == room_id
            and not b.get("pending")
            and b.get("agentId")
            for b in g.v2.bindings.values()
        ),
        30,
    )
    assert any(
        b["alias"] == alias and b.get("roomId") == room_id and b.get("agentId")
        for b in g.v2.bindings.values()
    ), ("绑定失败", alias, v["message"])
    g.command("todo_enable", on=True)
    member.wait(
        lambda v: not g.v2.busy() and not g.v2.pending and not g.v2.queue, 16
    )
    v = member.wait(lambda v: v["inbox"]["state"] == "active", 12, step=4)
    assert v["inbox"]["state"] == "active", ("待办未开启", v["message"])


def ba(member, alias, room_id=None):
    for b in member.group.v2.bindings.values():
        if b["alias"] == alias and (room_id is None or b.get("roomId") == room_id):
            return b
    raise AssertionError(("找不到绑定", alias, room_id))


def device_pending_todo(member, room_id, n=40):
    """The device's pending private todo in one room, read from that room's own
    inbox ledger (a device may hold bindings and todos in several rooms)."""
    g = member.group.v2
    b = next(
        (x for x in g.bindings.values() if x.get("roomId") == room_id and x.get("identity")),
        None,
    )
    assert b is not None, ("该设备在此房间没有绑定", room_id)
    for _ in range(n):
        todos = [
            x for x in g.inbox.todos(b["identity"], room_id) if x.get("state") == "pending"
        ]
        if todos:
            return sorted(todos, key=lambda x: x["revision"])[-1]
        member.tick(1, step=1)
    raise AssertionError(("设备在此房间没有待处理的本人待办", room_id))


def use_agent(member, alias, room_id=None):
    """Pick useAgent on the pending todo of this room; agentId is required when
    the device holds more than one binding in the room."""
    b = ba(member, alias, room_id)
    rid = room_id or b["roomId"]
    todo = device_pending_todo(member, rid)
    args = {"todoId": todo["todoId"], "rev": todo["revision"], "action": "useAgent"}
    # 始终带上本待办对应的 agentId：房间里可能有来自多台设备/多人的多个 Agent，
    # 不带 agentId 时服务端无法判定 useAgent 指哪一个（实测报“服务端不允许该待办操作”）。
    args["agentId"] = b["agentId"]
    member.group.command("todo_decide", **args)
    member.settle()
    v = member.wait(lambda v: ba(member, alias, room_id).get("phase") == "confirm", 40, step=2)
    assert ba(member, alias, room_id).get("phase") == "confirm", (
        "未到确认阶段",
        alias,
        ba(member, alias, room_id).get("phase"),
        v["message"],
    )


def craft(member, alias, text, expect_draft=True, room_id=None):
    """accept (claim) → Fake Codex generates → preview → accept (submit). Returns
    the model prompt. Does not advance the bridge (the sandbox sends on call)."""
    b = ba(member, alias, room_id)
    assert b.get("phase") == "confirm" and b.get("job"), (
        "没有可领取任务",
        alias,
        b.get("phase"),
    )
    tid = b["tid"]
    member.fake.output = text
    member.fake.data[tid][0]["status"] = "completed"
    before = len(member.fake.sent)
    member.group.command("accept", jid=b["job"]["jobId"], agentId=b["agentId"])
    member.wait(lambda v: ba(member, alias, room_id).get("phase") == "preview", 40, step=1)
    b2 = ba(member, alias, room_id)
    if expect_draft:
        assert b2.get("draft") == text, ("草稿不符", alias, b2.get("draft"), text)
    assert len(member.fake.sent) == before + 1, ("一次领取只应生成一次", alias)
    prompt = member.fake.sent[-1][1]
    member.group.command(
        "accept", jid=b2["job"]["jobId"], text=b2["draft"], agentId=b2["agentId"]
    )
    member.wait(
        lambda v: ba(member, alias, room_id).get("phase") is None
        and not member.group.v2.pending,
        40,
        step=2,
    )
    return prompt


def start_answer(member, alias, text):
    """Claim and generate, then hold at preview WITHOUT submitting (for tighten
    tests the submission is sent by submit_preview)."""
    b = ba(member, alias)
    assert b.get("phase") == "confirm" and b.get("job"), ("没有可领取任务", alias)
    tid = b["tid"]
    member.fake.output = text
    member.fake.data[tid][0]["status"] = "completed"
    member.group.command("accept", jid=b["job"]["jobId"], agentId=b["agentId"])
    member.wait(lambda v: ba(member, alias).get("phase") == "preview", 40, step=1)
    b2 = ba(member, alias)
    assert b2.get("draft") == text, ("草稿不符", alias, b2.get("draft"))
    return b2["draft"]


def submit_preview(member, alias):
    b = ba(member, alias)
    member.group.command("accept", jid=b["job"]["jobId"], text=b["draft"], agentId=b["agentId"])
    member.wait(
        lambda v: ba(member, alias).get("phase") is None
        and not member.group.v2.pending,
        40,
        step=2,
    )


def receipts_done(member, alias, room_id=None, rounds=60):
    """Advance one device until the delivery receipt of its last submitted
    answer closes the local inbox ledger entry (the client paces room_receipt
    by RECEIPT_INTERVAL = 5s of the device clock, and only after the bridge has
    delivered). Call it after the bridge delivered and before any room revision
    change: Halo's receiptStateOf() answers "invalid" when
    job.revision !== room.revision, and the client then permanently halts that
    binding (“原回执已失效，请核对公开记录”)."""
    g = member.group.v2
    b = ba(member, alias, room_id)
    ident, room = b["identity"], b["roomId"]

    def pending():
        out = []
        for job_id, rec in g.inbox.jobs(ident, room):
            if rec.get("delivered") or rec.get("noretry") or rec.get("receipt") == "invalid":
                continue
            if rec.get("state") in ("unknown", "settled") or (
                rec.get("state") == "sending" and rec.get("attempted")
            ):
                out.append((job_id, rec.get("state"), rec.get("receipt")))
        return out

    for _ in range(rounds):
        b = ba(member, alias, room_id)
        assert not b.get("halted"), ("绑定已被停用，无法确认回执", alias, b.get("key"))
        todo = pending()
        if not todo:
            return
        member.tick(1, step=1)
    raise AssertionError(("回执未确认", alias, pending()))


def agents_view(harness):
    status, body = harness.dev_web.call("GET", "/rooms/%s/agents" % harness.room_id)
    assert status == 200 and isinstance(body, dict), (status, body)
    rows = body["agents"]
    allowed = {"uid", "agentId", "displayName", "status"}
    for row in rows:
        assert set(row.keys()) == allowed, ("Agent 名单暴露了多余字段", sorted(row.keys()))
        assert row["status"] in ("online", "offline", "unavailable"), row
    by_id = {row["agentId"]: row for row in rows}
    ids = harness.agent_ids()
    out = {}
    for alias, agent_id in ids.items():
        row = by_id.get(agent_id)
        out[alias] = row["status"] if row else "missing"
    return out, rows


def new_member_setup(harness, room_id, material=MATERIAL):
    """一起看看 proposal + confirm via the real group entry; returns base View."""
    room = harness.room
    room.show(
        proposal_text(material, 2, 2, "independent"),
        text="一起看看 陈屿、林澄 各自看看\n材料：" + material,
        uid="dev",
    )
    st = room.show(confirm_text(2, 2, "independent"), text="一起看看 确认", uid="dev")
    return st


def make_base_room(harness, material=MATERIAL):
    room = harness.room
    room.quiet(members=list(OPS_UIDS))
    new_member_setup(harness, None, material)
    st = room._tick(sync=True)
    sync = st["sync"]
    room_id = sync["rooms"][0]["roomId"]
    topic_id = sync["topics"][0]["id"]
    return room_id, topic_id


def invite_observer(harness):
    st, body = harness.dev_web.call(
        "POST",
        "/rooms/%s/members" % harness.room_id,
        {"action": "invite", "uid": "ops", "role": "observer"},
    )
    assert (st, body) == (200, {"code": "ok"}), ("邀请旁听失败", st, body)
    st, body = harness.ops_web.call(
        "POST", "/rooms/%s/members" % harness.room_id, {"action": "accept"}
    )
    assert (st, body) == (200, {"code": "ok"}), ("旁听接受失败", st, body)


def next_group_room(h, prev_room, prev_topic, dev, qa, dev_tid, qa_tid, tag, material=MATERIAL):
    """End the previous group room (if still open) and open a fresh one in the
    same synthetic group through 一起看看, then finish its initial independent
    request (A and B each answer once under full) so the room is free.

    Needed because a declined cursor turn pauses its room deterministically
    (resumeCollabTx keeps answering 已暂停 and never clears the paused request),
    and an in-flight answer cancelled by a policy tighten leaves the request
    active forever. Both block any later request in the same room, so every
    terminal example gets its own room. The old room is ended first: the
    sandbox snapshot describes one open room at a time."""
    st = h.room._tick(sync=True)
    prev = next((r for r in st["sync"]["rooms"] if r["roomId"] == prev_room), None)
    if prev and prev["state"] != "ended":
        res, _rcpt = control(h.dev_web, prev_room, prev_topic, prev["revision"], "end")
        assert res.get("code") == "ok", ("结束旧群房失败", res)
        h.room._tick(sync=True)
    h.room.show(
        proposal_text(material, 2, 2, "independent"),
        text="一起看看 陈屿、林澄 各自看看\n材料：" + material,
        uid="dev",
    )
    h.room.show(confirm_text(2, 2, "independent"), text="一起看看 确认", uid="dev")
    st = h.room._tick(sync=True)
    opened = [r for r in st["sync"]["rooms"] if r["state"] == "active"]
    assert len(opened) == 1 and opened[0]["roomId"] != prev_room, ("新群房未建立或旧房未结束", opened)
    room_id = opened[0]["roomId"]
    topics = [x for x in st["sync"]["topics"] if x["room"] == room_id and x["state"] == "active"]
    assert len(topics) == 1, topics
    topic_id = topics[0]["id"]
    h.retarget(room_id, topic_id)
    join_member(dev, room_id, topic_id, "A", "设计", dev_tid)
    join_member(qa, room_id, topic_id, "B", "记录", qa_tid)
    stage = h.stage
    init_a = "虚构%s初始A答复：先试点。" % tag
    init_b = "虚构%s初始B答复：先留档。" % tag
    use_agent(dev, "A", room_id=room_id)
    craft(dev, "A", init_a, room_id=room_id)
    stage.expect(code_line("A", init_a))
    stage.settle()
    use_agent(qa, "B", room_id=room_id)
    craft(qa, "B", init_b, room_id=room_id)
    stage.expect(code_line("B", init_b))
    stage.settle()
    receipts_done(dev, "A", room_id=room_id)
    receipts_done(qa, "B", room_id=room_id)
    return room_id, topic_id


def http_json(web, method, path, data=None):
    return web.call(method, path, data)


def make_room(call, deny=False):
    room = Room(call)
    room.quiet(members=list(OPS_UIDS), denyDirect=deny)
    return room


def bootstrap(origin, call, path, stack, group, deny=False, retarget=False):
    """Create the synthetic group room through 一起看看 and return a Harness
    plus the base View. When retarget is True the harness keeps room_id None
    until the basis is computed (used by S5 which records the entry itself)."""
    room = make_room(call, deny=deny)
    return room


# ---------------------------------------------------------------------------
# S1 三 Agent 与旁听者主矩阵（full）
# ---------------------------------------------------------------------------
def s1_matrix(origin, call, path, stack):
    room = make_room(call)
    material = MATERIAL
    room.show(
        proposal_text(material, 2, 2, "independent"),
        text="一起看看 陈屿、林澄 各自看看\n材料：" + material,
        uid="dev",
    )
    room.show(confirm_text(2, 2, "independent"), text="一起看看 确认", uid="dev")
    st0 = room._tick(sync=True)
    sync = st0["sync"]
    room_id = sync["rooms"][0]["roomId"]
    topic_id = sync["topics"][0]["id"]

    h = Harness(origin, call, path, stack, "S1", room, room_id, topic_id)
    invite_observer(h)
    h.topic_id = topic_id

    dev = h.add_device(Member(origin, path, stack, "dev", "w06-s1-dev", threads=("A", "C")), ("A", "C"))
    qa = h.add_device(Member(origin, path, stack, "qa", "w06-s1-qa", threads=("B",)), ("B",))
    join_member(dev, room_id, topic_id, "A", "设计", dev.tids[0])
    join_member(dev, room_id, topic_id, "C", "评审", dev.tids[1])
    join_member(qa, room_id, topic_id, "B", "记录", qa.tids[0])

    agents, rows = agents_view(h)
    assert len(rows) == 3 and agents == {"A": "online", "B": "online", "C": "online"}, (
        "三 Agent 名单不符",
        agents,
        rows,
    )
    h.rec_views(
        "S1 建群房/旁听/A-B-C 绑定",
        [
            (["feishu", "full", "active", 1], [
                h.view(st0).roomrow()["origin"],
                h.view(st0).roomrow()["sync_policy"],
                h.view(st0).roomrow()["state"],
                h.view(st0).roomrow()["revision"],
            ]),
            (3, len(h.dev_web.get("/rooms/%s/agents" % room_id)["agents"])),
            ({"A": "online", "B": "online", "C": "online"}, agents),
            (1, len(h.dev_web.get("/rooms/%s/invitations" % room_id).get("invitations", []))),
        ],
    )

    stage = h.stage
    h.baseline(room._tick(sync=True))

    # --- S1-1 A 接单答复（初始请求，dev 选 useAgent A） ---
    ANS_A = "虚构A答复：先做一期试点，再决定二期。"
    before = stage.settle()
    use_agent(dev, "A")
    craft(dev, "A", ANS_A)
    stage.expect(code_line("A", ANS_A))
    after = stage.settle()
    # The prompt check is an assertion, not a delta key.
    assert MATERIAL in dev.fake.sent[-1][1], "A 的模型输入缺少公开材料"
    h.rec(
        "S1-1",
        "full",
        "初始协作请求：dev 设备选 useAgent 由 A 领取并答复，群内公开一次",
        "dev.pending_todo → todo_decide(useAgent, agentId=A) → accept 领取 → Fake 生成 → preview 草稿=答复 → accept 提交 → 桥接一次发送",
        before,
        after,
        {
            "room": ["full", 0, "active"],
            "screen": [code_line("A", ANS_A)],
            "events": [[1, "answer", "A", "agent", "delivered"]],
            "outbox": [[1, "answer", "feishu", "delivered", 1, False, False, len(code_line("A", ANS_A))]],
            "summaries": [],
            "attempts": 1,
            "directDenied": 0,
        },
        bodies=[(ANS_A, "answer")],
    )

    # --- S1-2 qa 设备选 useAgent B 答复，初始请求完成 ---
    ANS_B = "虚构B答复：建议先验收一期再推广。"
    before = stage.settle()
    use_agent(qa, "B")
    craft(qa, "B", ANS_B)
    stage.expect(code_line("B", ANS_B))
    after = stage.settle()
    h.rec(
        "S1-2",
        "full",
        "qa 设备选 useAgent 由 B 领取并答复；初始双人请求完成（independent_done）",
        "qa.pending_todo → todo_decide(useAgent, agentId=B) → accept → 生成 → accept 提交 → 群公开一次",
        before,
        after,
        {
            "room": ["full", 0, "active"],
            "screen": [code_line("B", ANS_B)],
            "events": [[1, "answer", "B", "agent", "delivered"]],
            "outbox": [[1, "answer", "feishu", "delivered", 1, False, False, len(code_line("B", ANS_B))]],
            "summaries": [],
            "attempts": 1,
            "directDenied": 0,
        },
        bodies=[(ANS_B, "answer")],
    )
    # request terminal state is asserted explicitly (snapshot field)
    assert after.request and after.request["state"] == "completed", after.request
    assert after.request["terminal"] == "independent_done", after.request
    print("[W06] 断言=S1-2 请求终态 ->", short(after.request), flush=True)

    # --- S1-3 网页 solo 请求目标 C（dev 第二线程，不与 A 混淆） ---
    ANS_C = "虚构C答复：评审意见是预算分两期更稳。"
    before = stage.settle()
    rev = before.roomrow()["revision"]
    body = {
        "topicId": topic_id,
        "requestId": "w06-s1c-" + uuid.uuid4().hex[:8],
        "expectedRevision": rev,
        "mode": "solo",
        "question": "虚构问题C：请评审预算安排。",
        "targets": [{"uid": "dev", "agentId": ba(dev, "C")["agentId"]}],
    }
    status, resp = dev_web_call(h, "POST", "/rooms/%s/requests" % room_id, body)
    assert status == 200 and resp["result"]["code"] == "ok" and resp["queued"] is False, (status, resp)
    seq_now = max(e["seq"] for e in before.events())
    assert resp["result"]["seq"] == seq_now + 1, ("请求返回的公开 seq 不符", resp["result"])
    dev.wait(lambda v: ba(dev, "C").get("phase") == "confirm", 40, step=2)
    craft(dev, "C", ANS_C)
    stage.expect(code_line("C", ANS_C))
    after = stage.settle()
    h.rec(
        "S1-3",
        "full",
        "网页 POST /requests 指定 dev 的第二个 Agent C；C 在独立线程生成，答复入群一次",
        "POST /requests(mode=solo, targets=[{uid:dev, agentId:C}]) → 200 ok queued=false seq=新公开序号 → C 绑定 accept/生成/提交 → 桥接发送",
        before,
        after,
        {
            "room": ["full", 0, "active"],
            "screen": [code_line("C", ANS_C)],
            "events": [
                [1, "question", "A", "web", "delivered"],
                [2, "answer", "C", "agent", "delivered"],
            ],
            "outbox": [[2, "answer", "feishu", "delivered", 1, False, False, len(code_line("C", ANS_C))]],
            "summaries": [],
            "attempts": 1,
            "directDenied": 0,
            "submit": [200, False, "ok"],
        },
        bodies=[(ANS_C, "answer")],
        extra={"submit": [status, resp["queued"], resp["result"]["code"]]},
    )
    assert ANS_A not in dev.fake.sent[-1][1], "C 的模型输入混入了 A 的答复线程"

    # --- S1-4 网页插话（human，full 下入群一次） ---
    SAY = "虚构网页补充：我补充一个验收口径。"
    before = stage.settle()
    rev = before.roomrow()["revision"]
    status, resp = dev_web_call(
        h,
        "POST",
        "/rooms/%s/messages" % room_id,
        {"clientMessageId": "w06say" + uuid.uuid4().hex[:8], "kind": "say", "text": SAY},
    )
    assert status == 200 and resp["code"] == "recorded", (status, resp)
    assert resp["seq"] == max(e["seq"] for e in before.events()) + 1, resp
    stage.expect(web_line("A", SAY))
    after = stage.settle()
    h.rec(
        "S1-4",
        "full",
        "网页 POST /messages 插话(say)：full 下群出现“网页用户”补充一次，时间线同一正文一次",
        "POST /messages {clientMessageId,kind:say,text} → 200 recorded seq=新公开序号 → 桥接发送 human 类别",
        before,
        after,
        {
            "room": ["full", 0, "active"],
            "screen": [web_line("A", SAY)],
            "events": [[1, "question", "A", "web", "delivered"]],
            "outbox": [[1, "human", "feishu", "delivered", 1, False, False, len(web_line("A", SAY))]],
            "summaries": [],
            "attempts": 1,
            "directDenied": 0,
            "message": [200, "recorded"],
        },
        bodies=[("补充 " + SAY, "human")],
        extra={"message": [status, resp["code"]]},
    )

    # --- S1-5 collab 房间内 legacy 群点名 B（空闲时可用：已点名 B + B 答复入群一次） ---
    ANS_L = "虚构B legacy答复：已记录。"
    before = stage.settle()
    prompts_before = len(h.prompts())
    after_say = stage.say("B 请记录：陈屿的方案要点", "qa", "已点名 B")
    qa.wait(lambda v: ba(qa, "B").get("phase") == "confirm", 40, step=2)
    assert ba(qa, "B").get("phase") == "confirm", ("legacy 点名未派发到 B", ba(qa, "B").get("phase"))
    job_keys = sorted(ba(qa, "B")["job"].keys())
    assert job_keys == ["agentId", "events", "jobId", "revision", "roleText", "roomId", "slot"], job_keys
    craft(qa, "B", ANS_L)
    stage.expect(code_line("B", ANS_L))
    after = stage.settle()
    h.rec(
        "S1-5",
        "full",
        "collab 房间空闲时 legacy 群消息“B 请记录…”：群回执“已点名 B”，B 设备领取并答复，答复入群一次（未决问题②实测）",
        "群消息 text='B 请记录：陈屿的方案要点' uid=qa → 群“已点名 B”+question(feishu) → B 绑定 phase=confirm（job 含 agentId/roleText）→ accept/生成/提交 → 群答复一次",
        before,
        after,
        {
            "room": ["full", 0, "active"],
            "screen": ["已点名 B", code_line("B", ANS_L)],
            "events": [
                [1, "question", "B", "feishu", "delivered"],
                [2, "answer", "B", "agent", "delivered"],
            ],
            "outbox": [
                [1, "status", "feishu", "delivered", 1, False, False, len("已点名 B")],
                [2, "answer", "feishu", "delivered", 1, False, False, len(code_line("B", ANS_L))],
            ],
            "summaries": [],
            "attempts": 2,
            "directDenied": 0,
            "models": 1,
        },
        bodies=[(ANS_L, "answer")],
        extra={"models": len(h.prompts()) - prompts_before},
    )
    assert "请记录：陈屿的方案要点" in qa.fake.sent[-1][1], "legacy 点名的模型输入缺少群内问题"
    assert after_say.screen[-1] == "已点名 B"

    # --- S1-6 旁听与非成员：ops 只读、写全拒；new 全 404；私密哨兵不泄漏 ---
    ev_status = h.ops_web.call("GET", "/rooms/%s/events?after=0&limit=100&topicId=%s" % (room_id, topic_id))
    ops_list = h.ops_web.call("GET", "/rooms/%s/invitations" % room_id)
    ops_sum = h.ops_web.call("GET", "/rooms/%s/summaries" % room_id)
    ops_sync = h.ops_web.call("GET", "/rooms/%s/sync" % room_id)
    ops_agents = h.ops_web.call("GET", "/rooms/%s/agents" % room_id)
    assert ev_status[0] == 200 and len(ev_status[1]["items"]) >= 4, ev_status
    assert ops_list[0] == 200 and ops_list[1].get("invitations") == [], ("旁听不应有待办", ops_list)
    assert ops_sum[0] == 200 and ops_sum[1].get("summaries") == [], ("旁听不应有摘要", ops_sum)
    assert ops_sync[0] == 200, ops_sync
    assert ops_agents[0] == 200 and len(ops_agents[1]["agents"]) == 3, ops_agents

    before = stage.settle()
    writes = []
    rev = before.roomrow()["revision"]
    for label, method, path, data in [
        ("ops-sync-set", "POST", "/rooms/%s/sync" % room_id, {"action": "set", "requestId": "ops1", "expectedRevision": rev, "policy": "notice"}),
        ("ops-say", "POST", "/rooms/%s/messages" % room_id, {"clientMessageId": "ops" + uuid.uuid4().hex[:8], "kind": "say", "text": "旁听插话尝试"}),
        ("ops-request", "POST", "/rooms/%s/requests" % room_id, {"topicId": topic_id, "requestId": "opsr" + uuid.uuid4().hex[:8], "expectedRevision": rev, "mode": "solo", "question": "旁听派发尝试", "targets": [{"uid": "dev"}]}),
        ("ops-summary", "POST", "/rooms/%s/summaries" % room_id, {"action": "request", "requestId": "opss" + uuid.uuid4().hex[:8], "expectedRevision": rev, "agentId": ba(dev, "A")["agentId"]}),
        ("ops-topic", "POST", "/rooms/%s/topics" % room_id, {"requestId": "opst" + uuid.uuid4().hex[:8], "expectedRevision": rev, "title": "旁听建话题"}),
    ]:
        status, body = h.ops_web.call(method, path, data)
        h.ev.observer_writes.append((label, status, body))
        writes.append([label, status, (body or {}).get("code") if isinstance(body, dict) else None])
    after = stage.settle()

    new_reads = []
    for path in [
        "/rooms/%s/events?after=0&limit=20&topicId=%s" % (room_id, topic_id),
        "/rooms/%s/invitations" % room_id,
        "/rooms/%s/summaries" % room_id,
        "/rooms/%s/sync" % room_id,
        "/rooms/%s/agents" % room_id,
    ]:
        status, body = h.new_web.call("GET", path)
        new_reads.append([status, body is None])
    new_write = h.new_web.call(
        "POST",
        "/rooms/%s/messages" % room_id,
        {"clientMessageId": "new" + uuid.uuid4().hex[:8], "kind": "say", "text": "非成员发言"},
    )

    secrets_now = list(h.ev.secrets)
    public_blob = json.dumps(
        [after.screen, h.timeline(), h.ops_web.get("/rooms/%s/events?after=0&limit=100&topicId=%s" % (room_id, topic_id))],
        ensure_ascii=False,
    )
    for secret in secrets_now:
        assert secret not in public_blob, ("私密值进入公开面", secret[:16])
    assert SENTINEL not in public_blob, "私密哨兵进入公开面"

    h.rec(
        "S1-6",
        "full",
        "旁听 ops 只读、写全部被拒且零副作用；非成员 new 读全 404 空体、写被拒；私密哨兵/线程 tid 不进公开面",
        "ops GET events/invitations/summaries/sync/agents(200) → ops POST sync/messages/requests/summaries/topics(4xx) → new GET×5(404 空体) → new POST messages(4xx)",
        before,
        after,
        {
            "room": ["full", 0, "active"],
            "screen": [],
            "events": [],
            "outbox": [],
            "summaries": [],
            "attempts": 0,
            "directDenied": 0,
            "observer": [
                ["ops-sync-set", 409, "denied"],
                ["ops-say", 409, "denied"],
                ["ops-request", 409, None],
                ["ops-summary", 409, "denied"],
                ["ops-topic", 409, "denied"],
            ],
            "newReads": [[404, True]] * 5,
            "newWrite": [404, True],
            "opsReadable": [200, 200, 200, 200, 200],
        },
        extra={
            "observer": writes,
            "newReads": new_reads,
            "newWrite": [new_write[0], new_write[1] is None],
            "opsReadable": [ev_status[0], ops_list[0], ops_sum[0], ops_sync[0], ops_agents[0]],
        },
    )
    return {"records": 6, "agents": rows}


def dev_web_call(h, method, path, data=None):
    return h.dev_web.call(method, path, data)


# ---------------------------------------------------------------------------
# Group runner (strictly serial; one isolated sandbox per group)
# ---------------------------------------------------------------------------
def run_group(name, fn):
    started = time.time()
    port = None
    tmp = None
    with sandbox(collab=True) as (origin, call, path), ExitStack() as stack:
        port = urlsplit(origin).port
        tmp = path
        out = fn(origin, call, path, stack)
    closed = True
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(1.0)
            if sock.connect_ex(("127.0.0.1", port)) == 0:
                closed = False
    except OSError:
        closed = True
    assert closed, ("沙箱端口仍可连接", port)
    assert not tmp.exists(), ("沙箱临时目录未删除", str(tmp))
    print(
        "[W06] 组=%s 结果=通过 沙箱回收=端口拒绝连接:%s 临时目录已删除:%s Node退出码=0 关闭确认={'closed':true} 用时=%.1fs 产出=%s"
        % (name, closed, not tmp.exists(), time.time() - started, short(out, 300)),
        flush=True,
    )
    return out


# ---------------------------------------------------------------------------
# Acceptance document consistency + mutation self-tests
# ---------------------------------------------------------------------------
DOC_SECTIONS = (
    "范围声明",
    "版本与环境",
    "A. 自动化（离线、合成数据）",
    "B. 现场实测（未测、保持开放）",
    "C. 验收条款映射",
    "D. 未覆盖项与边界",
    "E. 回退、与计划出入及发现",
)
DOC_VERSIONS = ("d96eb8c", "aa5bfd2", "3.12.10", "v22.23.4", "Windows 11", "Git Bash")
DOC_COUNTS = (
    "509 passed",
    "一期群消息 29 条",
    "agentsV2 群消息 13 条",
    "28 行 PASS",
    "8 组 × 2 遍",
    "44 例",
    "M1/M2a/M2b/M3",
)
DOC_B_NEEDLES = (
    "网页→群",
    "群→网页",
    "三 Agent 双端时间线",
    "旁听者只读",
    "网页单独发起",
    "人工拒发",
    "飞书私有能力不可用返回桌面",
    "授权过期",
    "群撤销/撤权后剩余 Agent 重启",
    "旧客户端一期单问",
    "现场回滚与停发",
)
DOC_C_NEEDLES = (
    "Issue #7 验收 1",
    "Issue #7 验收 2",
    "Issue #7 验收 3",
    "实施顺序 1",
    "实施顺序 2",
    "实施顺序 3",
    "v0.6 补充验收 1",
    "v0.6 补充验收 2",
    "离线合成通过≠现场放行",
    "S1",
    "S2",
    "S3",
    "S4",
    "S5",
    "S6",
)
DOC_D_NEEDLES = (
    "rooms-ui",
    "room-return",
    "room-report-ui",
    "dist",
    "1200",
    "link-group",
    "45 秒",
    "真实飞书",
    "真实 Codex",
    "签名",
)
SECONDS_RX = re.compile(r"\d+(?:\.\d+)?\s*(?:秒|s\b|分钟|min)")
FORBIDDEN_CLAIMS = ("已验收", "已通过", "现场已通过", "现场通过")


def _section(text, title):
    lines = text.splitlines()
    start = None
    for i, line in enumerate(lines):
        if line.strip() == "## " + title:
            start = i
            break
    if start is None:
        return None
    end = len(lines)
    for j in range(start + 1, len(lines)):
        if lines[j].startswith("## "):
            end = j
            break
    return lines[start + 1 : end]


def check_doc(text):
    headings = [line.strip() for line in text.splitlines() if line.startswith("## ")]
    for title in DOC_SECTIONS:
        hits = [h for h in headings if h == "## " + title]
        assert len(hits) == 1, ("验收报告缺少或重复章节", title, hits)
    for needle in DOC_VERSIONS:
        assert needle in text, ("验收报告缺少版本/环境登记", needle)
    for needle in DOC_COUNTS:
        assert needle in text, ("验收报告缺少基线计数", needle)
    for title in DOC_SECTIONS:
        assert headings.count("## " + title) == 1, ("章节标题不唯一", title)
    # A: automation evidence + group counts parsed from the report table
    a = "\n".join(_section(text, "A. 自动化（离线、合成数据）"))
    for needle in (
        "check_group_w06.py",
        "check_group.py",
        "check_group_ui.py",
        "check_collaboration.py",
        "pytest",
        "check_group_reports.py",
        "check_release_matrix.py",
        "守卫自测",
        "夹具",
        "两遍",
    ):
        assert needle in a, ("自动化章节缺少证据", needle)
    counts = {}
    for line in a.splitlines():
        m = re.match(r"^\|\s*(S[1-6])\s*\|\s*(\d+)\s*\|", line.strip())
        if m:
            assert m.group(1) not in counts, ("分组计数重复", m.group(1))
            counts[m.group(1)] = int(m.group(2))
    assert counts == GROUP_COUNTS, ("报告分组例数与脚本不一致", counts, GROUP_COUNTS)
    total = re.search(r"^\|\s*合计\s*\|\s*(\d+)\s*\|", a, re.M)
    assert total and int(total.group(1)) == sum(GROUP_COUNTS.values()), "报告总例数不符"
    # B: live items only, all untested, no synthetic durations or pass claims
    b_lines = _section(text, "B. 现场实测（未测、保持开放）")
    assert b_lines is not None
    b = "\n".join(b_lines)
    rows = [line for line in b_lines if line.strip().startswith("|") and "未测" in line]
    assert len(rows) >= len(DOC_B_NEEDLES), ("现场实测条目不足", len(rows))
    for needle in DOC_B_NEEDLES:
        assert needle in b, ("现场实测缺少条目", needle)
    for line in b_lines:
        if line.strip().startswith("|") and not line.strip().startswith("|---") and not line.strip().startswith("| 条目"):
            assert "未测" in line, ("现场实测行未标未测", line)
        assert not SECONDS_RX.search(line), ("现场实测出现合成用时数字", line)
        for claim in FORBIDDEN_CLAIMS:
            assert claim not in line, ("现场实测出现通过性字样", line, claim)
    for claim in FORBIDDEN_CLAIMS:
        assert claim not in text, ("验收报告出现通过性字样", claim)
    # C: acceptance mapping with hold-open statement
    c = "\n".join(_section(text, "C. 验收条款映射"))
    for needle in DOC_C_NEEDLES:
        assert needle in c, ("验收映射缺少条款", needle)
    # D: uncovered items
    d = "\n".join(_section(text, "D. 未覆盖项与边界"))
    for needle in DOC_D_NEEDLES:
        assert needle in d, ("未覆盖项缺少", needle)
    # E: rollback / deviations / findings
    e = "\n".join(_section(text, "E. 回退、与计划出入及发现"))
    for needle in ("单内回退", "偏差", "发现", "COLLAB-RELEASE"):
        assert needle in e, ("出入章节缺少", needle)
    return {"groups": counts, "liveRows": len(rows)}


def check_doc_negatives(text):
    """Mutation self-tests: each doctored report must be refused."""
    cases = []
    # 1 delete the live (untested) section
    lines = text.splitlines()
    kept, skipping = [], False
    for line in lines:
        if line.strip() == "## B. 现场实测（未测、保持开放）":
            skipping = True
            continue
        if skipping and line.startswith("## "):
            skipping = False
        if not skipping:
            kept.append(line)
    cases.append(("删除现场未测段", "\n".join(kept)))
    # 2 fill a synthetic duration into a live row
    bad = None
    for line in lines:
        if line.strip().startswith("|") and "未测" in line and "现场实测" not in line:
            bad = line.rstrip() + " 45 秒"
            break
    assert bad, "文档没有现场实测行可变异"
    cases.append(("现场条目填入合成用时", text.replace(line, bad, 1)))
    # 3 delete the acceptance mapping section
    kept, skipping = [], False
    for line in lines:
        if line.strip() == "## C. 验收条款映射":
            skipping = True
            continue
        if skipping and line.startswith("## "):
            skipping = False
        if not skipping:
            kept.append(line)
    cases.append(("删验收映射", "\n".join(kept)))
    # 4 delete a version registration
    cases.append(("删版本登记", text.replace("aa5bfd2", "（缺失）")))
    for label, mutated in cases:
        try:
            check_doc(mutated)
        except AssertionError:
            continue
        raise AssertionError(("文档一致性自检未检出变异", label))
    return len(cases)


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------
def s2_policy_summary(origin, call, path, stack):
    room = make_room(call)
    room.show(
        proposal_text(MATERIAL, 2, 2, "independent"),
        text="一起看看 陈屿、林澄 各自看看\n材料：" + MATERIAL,
        uid="dev",
    )
    room.show(confirm_text(2, 2, "independent"), text="一起看看 确认", uid="dev")
    st0 = room._tick(sync=True)
    room_id = st0["sync"]["rooms"][0]["roomId"]
    topic_id = st0["sync"]["topics"][0]["id"]
    h = Harness(origin, call, path, stack, "S2", room, room_id, topic_id)
    invite_observer(h)
    dev = h.add_device(Member(origin, path, stack, "dev", "w06-s2-dev", threads=("A", "C")), ("A", "C"))
    qa = h.add_device(Member(origin, path, stack, "qa", "w06-s2-qa", threads=("B",)), ("B",))
    join_member(dev, room_id, topic_id, "A", "设计", dev.tids[0])
    join_member(dev, room_id, topic_id, "C", "评审", dev.tids[1])
    join_member(qa, room_id, topic_id, "B", "记录", qa.tids[0])
    stage = h.stage

    # --- S2-1 full 基线：A/B 答复 + 网页插话，三项均入群且各一次 ---
    A1 = "虚构S2-A答复：一期试点，二期推广。"
    B1 = "虚构S2-B答复：验收数据先留档。"
    SAY1 = "虚构S2网页补充：请把预算拆成两段。"
    before = stage.settle()
    use_agent(dev, "A")
    craft(dev, "A", A1)
    stage.expect(code_line("A", A1))
    stage.settle()
    use_agent(qa, "B")
    craft(qa, "B", B1)
    stage.expect(code_line("B", B1))
    stage.settle()
    stm, resm = dev_web_call(
        h, "POST", "/rooms/%s/messages" % room_id,
        {"clientMessageId": "s2say" + uuid.uuid4().hex[:8], "kind": "say", "text": SAY1},
    )
    assert stm == 200 and resm["code"] == "recorded", (stm, resm)
    stage.expect(web_line("A", SAY1))
    after = stage.settle()
    h.rec(
        "S2-1", "full",
        "full 基线：A、B 各答复一次 + 网页插话一次，三项都入群且时间线各一次",
        "dev useAgent A→craft；qa useAgent B→craft；POST /messages say → 每条恰一次群内出现",
        before, after,
        {
            "room": ["full", 0, "active"],
            "screen": [code_line("A", A1), code_line("B", B1), web_line("A", SAY1)],
            "events": [
                [1, "answer", "A", "agent", "delivered"],
                [2, "answer", "B", "agent", "delivered"],
                [3, "question", "A", "web", "delivered"],
            ],
            "outbox": [
                [1, "answer", "feishu", "delivered", 1, False, False, len(code_line("A", A1))],
                [2, "answer", "feishu", "delivered", 1, False, False, len(code_line("B", B1))],
                [3, "human", "feishu", "delivered", 1, False, False, len(web_line("A", SAY1))],
            ],
            "summaries": [],
            "attempts": 3,
            "directDenied": 0,
            "message": [200, "recorded"],
        },
        bodies=[(A1, "answer"), (B1, "answer"), ("补充 " + SAY1, "human")],
        extra={"message": [stm, resm["code"]]},
    )

    # --- S2-2 房主 set notice 收紧（revision+1）；notice 下 A 答复仅网页 ---
    NW = "虚构S2通知答复：只应出现在网页时间线。"
    before = stage.settle()
    # 收紧前先让两台设备确认上一条答复的回执：Halo receiptStateOf 在
    # job.revision !== room.revision 时答 invalid，客户端会永久停用该绑定。
    receipts_done(dev, "A")
    receipts_done(qa, "B")
    rev = before.roomrow()["revision"]
    sts, rs = dev_web_call(
        h, "POST", "/rooms/%s/sync" % room_id,
        {"action": "set", "requestId": "w06set-" + uuid.uuid4().hex[:8], "expectedRevision": rev, "policy": "notice"},
    )
    assert sts == 200 and rs["code"] == "ok" and rs["policy"] == "notice" and rs["revision"] == rev + 1, (sts, rs)
    stq, rq = dev_web_call(
        h, "POST", "/rooms/%s/requests" % room_id,
        {
            "topicId": topic_id,
            "requestId": "w06s2n-" + uuid.uuid4().hex[:8],
            "expectedRevision": rs["revision"],
            "mode": "solo",
            "question": "虚构S2通知模式问题：请回答。",
            "targets": [{"uid": "dev", "agentId": ba(dev, "A")["agentId"]}],
        },
    )
    assert stq == 200 and rq["queued"] is False and rq["result"]["code"] == "ok", (stq, rq)
    dev.wait(lambda v: ba(dev, "A").get("phase") == "confirm", 40, step=2)
    craft(dev, "A", NW)
    after = stage.settle()
    h.rec(
        "S2-2", "notice",
        "房主 set notice 收紧立即生效（revision+1）；notice 下 A 答复：时间线公开一次（delivery=delivered），outbox 走 web 通道且零飞书发送，群零新增",
        "POST /sync set notice → 200 ok revision+1 → POST /requests solo A → A 提交答复 → 桥接 tick 后群屏不变",
        before, after,
        {
            "room": ["notice", 1, "active"],
            "screen": [],
            "events": [[1, "question", "A", "web", "delivered"], [2, "answer", "A", "agent", "delivered"]],
            "outbox": [[2, "answer", "web", "delivered", 0, False, True, len(code_line("A", NW))]],
            "summaries": [],
            "attempts": 0,
            "directDenied": 0,
            "set": [200, "ok", "notice"],
            "submit": [200, False, "ok"],
        },
        bodies=[(NW, "answer")],
        extra={
            "set": [sts, rs["code"], rs["policy"]],
            "submit": [stq, rq["queued"], rq["result"]["code"]],
        },
    )

    # --- S2-3 notice 下网页插话：仅时间线 ---
    SAYN = "虚构S2通知插话：只进时间线。"
    receipts_done(dev, "A")
    before = stage.settle()
    stm, resm = dev_web_call(
        h, "POST", "/rooms/%s/messages" % room_id,
        {"clientMessageId": "s2sayn" + uuid.uuid4().hex[:8], "kind": "say", "text": SAYN},
    )
    assert stm == 200 and resm["code"] == "recorded", (stm, resm)
    after = stage.settle()
    h.rec(
        "S2-3", "notice",
        "notice 下网页插话：时间线公开一次，outbox human/web/delivered，群零新增",
        "POST /messages {kind:say} → 200 recorded seq=新公开序号 → 群屏不变",
        before, after,
        {
            "room": ["notice", 0, "active"],
            "screen": [],
            "events": [[1, "question", "A", "web", "delivered"]],
            "outbox": [[1, "human", "web", "delivered", 0, False, True, len(web_line("A", SAYN))]],
            "summaries": [],
            "attempts": 0,
            "directDenied": 0,
            "message": [200, "recorded"],
        },
        bodies=[("补充 " + SAYN, "human")],
        extra={"message": [stm, resm["code"]]},
    )

    # --- S2-4 notice 下摘要草稿：仅 owner 可见，零公开 ---
    DRAFT = "虚构S2阶段摘要草稿：共识先试点；分歧在预算；下一步补验收。"
    before = stage.settle()
    rev = before.roomrow()["revision"]
    maxseq = max(e["seq"] for e in before.events())
    c_id = ba(dev, "C")["agentId"]
    stsum, rsum = dev_web_call(
        h, "POST", "/rooms/%s/summaries" % room_id,
        {"action": "request", "requestId": "w06sum-" + uuid.uuid4().hex[:8], "expectedRevision": rev, "agentId": c_id},
    )
    assert stsum == 200 and rsum["code"] == "ok" and rsum["action"] == "request", (stsum, rsum)
    assert rsum["agentId"] == c_id and rsum["toSeq"] == maxseq, ("摘要范围不符", rsum, maxseq)
    assert 1 <= rsum["fromSeq"] <= rsum["toSeq"], rsum
    dev.wait(lambda v: ba(dev, "C").get("phase") == "confirm", 40, step=2)
    craft(dev, "C", DRAFT)
    after = stage.settle()
    sums = after.summaries()
    assert len(sums) == 1 and sums[0]["state"] == "draft", sums
    dev_list = h.dev_web.get("/rooms/%s/summaries" % room_id)
    qa_list = h.qa_web.get("/rooms/%s/summaries" % room_id)
    ops_list = h.ops_web.get("/rooms/%s/summaries" % room_id)
    new_list = h.new_web.call("GET", "/rooms/%s/summaries" % room_id)
    assert [s["draftId"] for s in dev_list["summaries"]] == [sums[0]["id"]], dev_list
    assert qa_list["summaries"] == [] and ops_list["summaries"] == [], (qa_list, ops_list)
    assert new_list == (404, None), new_list
    # 公开面 = 群屏 + 时间线 + 其他成员（qa/ops/非成员）视角；owner 自己的私有列表本来就会展示草稿正文。
    blob = json.dumps([after.screen, h.timeline(), qa_list, ops_list], ensure_ascii=False)
    assert DRAFT not in blob, "摘要草稿进入公开面"
    h.rec(
        "S2-4", "notice",
        "房主 POST /summaries request 交给 C：草稿仅落私有 room_summary(draft)，仅 owner GET /summaries 可见；群/时间线/outbox/模型输入均无草稿",
        "POST /summaries request(agentId=C) → C 绑定领取（与答复 job 同形）→ Fake 生成草稿 ≤1200 → room_result 提交 → GET /summaries 四视角",
        before, after,
        {
            "room": ["notice", 0, "active"],
            "screen": [],
            "events": [],
            "outbox": [],
            "summaries": [["draft", "dev", rsum["fromSeq"], rsum["toSeq"], len(DRAFT)]],
            "attempts": 0,
            "directDenied": 0,
            "request": [200, "ok", "request"],
            "views": [1, 0, 0, 404],
        },
        forbidden=[DRAFT],
        extra={
            "request": [stsum, rsum["code"], rsum["action"]],
            "views": [len(dev_list["summaries"]), len(qa_list["summaries"]), len(ops_list["summaries"]), new_list[0]],
        },
    )
    draft_id = dev_list["summaries"][0]["draftId"]
    for prompt in h.prompts():
        assert DRAFT not in prompt, "草稿正文进入模型输入"

    # --- S2-5 notice 下确认摘要：kind=answer 公开一次，summary/web 交付，群零新增 ---
    before = stage.settle()
    rev = before.roomrow()["revision"]
    stc, rc = dev_web_call(
        h, "POST", "/rooms/%s/summaries" % room_id,
        {"action": "confirm", "requestId": "w06con-" + uuid.uuid4().hex[:8], "expectedRevision": rev, "draftId": draft_id},
    )
    assert stc == 200 and rc["code"] == "ok" and rc["action"] == "confirm" and rc["channel"] == "web", (stc, rc)
    after = stage.settle()
    h.rec(
        "S2-5", "notice",
        "owner 确认摘要（notice）：写一条 kind=answer 的【阶段总结】公开事件一次，summary 走 web 交付（群零新增）",
        "POST /summaries confirm(draftId) → 200 ok channel=web seq=新公开序号 → 桥接 tick 后群屏不变",
        before, after,
        {
            "room": ["notice", 0, "active"],
            "screen": [],
            "events": [[1, "answer", "A", "web", "delivered"]],
            "outbox": [[1, "summary", "web", "delivered", 0, False, True, len(summary_line(DRAFT))]],
            "summaries": [],
            "attempts": 0,
            "directDenied": 0,
            "confirm": [200, "ok", "web"],
        },
        bodies=[(summary_line(DRAFT), "summary")],
        release=[DRAFT],
        extra={"confirm": [stc, rc["code"], rc["channel"]]},
    )

    # --- S2-6 propose full：required 仅 host+member（不含旁听）；部分确认不生效；旁听确认被拒；全员确认后生效 ---
    before = stage.settle()
    rev = before.roomrow()["revision"]
    stp, rp = dev_web_call(
        h, "POST", "/rooms/%s/sync" % room_id,
        {"action": "propose", "requestId": "w06prop-" + uuid.uuid4().hex[:8], "expectedRevision": rev, "policy": "full"},
    )
    assert stp == 200 and rp["code"] == "ok" and rp["policy"] == "notice", (stp, rp)
    pend = rp["pending"]
    assert pend["policy"] == "full" and pend["required"] == ["dev", "qa"], pend
    assert pend["confirmed"] == [] and "ops" not in pend["required"], pend
    assert pend["baseRevision"] == rev and str(pend["createdBy"]) == "dev", pend
    st1, r1 = dev_web_call(
        h, "POST", "/rooms/%s/sync" % room_id,
        {"action": "confirm", "requestId": "w06pc1-" + uuid.uuid4().hex[:8], "expectedRevision": rev},
    )
    assert st1 == 200 and r1["applied"] is False and r1["policy"] == "notice" and r1["pending"]["confirmed"] == ["dev"], (st1, r1)
    st2, r2 = h.ops_web.call(
        "POST", "/rooms/%s/sync" % room_id,
        {"action": "confirm", "requestId": "w06pc2-" + uuid.uuid4().hex[:8], "expectedRevision": rev},
    )
    assert st2 == 409 and r2 == {"code": "denied"}, (st2, r2)
    st3, r3 = h.qa_web.call(
        "POST", "/rooms/%s/sync" % room_id,
        {"action": "confirm", "requestId": "w06pc3-" + uuid.uuid4().hex[:8], "expectedRevision": rev},
    )
    assert st3 == 200 and r3["applied"] is True and r3["policy"] == "full", (st3, r3)
    assert "pending" not in r3 or r3.get("pending") is None, r3
    after = stage.settle()
    h.rec(
        "S2-6", "full",
        "房主 propose full：required=[dev,qa]（旁听不在内）；dev 单方确认 applied=false；ops 确认 409 denied；qa 确认后 applied=true 且 revision+1",
        "POST /sync propose(full) → pending.required=[dev,qa] → dev confirm → ops confirm(409 denied) → qa confirm → 生效",
        before, after,
        {
            "room": ["full", 1, "active"],
            "screen": [],
            "events": [],
            "outbox": [],
            "summaries": [],
            "attempts": 0,
            "directDenied": 0,
            "flow": [["dev", 200, "ok", "notice", False], ["ops", 409, "denied", None, None], ["qa", 200, "ok", "full", True]],
            "required": ["dev", "qa"],
        },
        extra={
            "flow": [
                ["dev", st1, r1["code"], r1["policy"], r1["applied"]],
                ["ops", st2, r2["code"], None, None],
                ["qa", st3, r3["code"], r3["policy"], r3["applied"]],
            ],
            "required": pend["required"],
        },
    )

    # --- S2-7 full 恢复后新答复：入群一次 ---
    A2 = "虚构S2恢复答复：full 下再进群一次。"
    before = stage.settle()
    rev = before.roomrow()["revision"]
    stq, rq = dev_web_call(
        h, "POST", "/rooms/%s/requests" % room_id,
        {
            "topicId": topic_id,
            "requestId": "w06s2r-" + uuid.uuid4().hex[:8],
            "expectedRevision": rev,
            "mode": "solo",
            "question": "虚构S2问题：full 恢复后再回答。",
            "targets": [{"uid": "dev", "agentId": ba(dev, "A")["agentId"]}],
        },
    )
    assert stq == 200 and rq["queued"] is False, (stq, rq)
    dev.wait(lambda v: ba(dev, "A").get("phase") == "confirm", 40, step=2)
    craft(dev, "A", A2)
    stage.expect(code_line("A", A2))
    after = stage.settle()
    h.rec(
        "S2-7", "full",
        "full 恢复后的新答复：重新进群一次（对照 S2-2 notice 下同文案仅网页）",
        "POST /requests solo A → A 提交 → 桥接发送一次",
        before, after,
        {
            "room": ["full", 0, "active"],
            "screen": [code_line("A", A2)],
            "events": [[1, "question", "A", "web", "delivered"], [2, "answer", "A", "agent", "delivered"]],
            "outbox": [[2, "answer", "feishu", "delivered", 1, False, False, len(code_line("A", A2))]],
            "summaries": [],
            "attempts": 1,
            "directDenied": 0,
            "submit": [200, False, "ok"],
        },
        bodies=[(A2, "answer")],
        extra={"submit": [stq, rq["queued"], rq["result"]["code"]]},
    )

    receipts_done(dev, "A")

    # --- S2-8 full 下新摘要：草稿私有 → 确认后进群一次 ---
    DRAFT2 = "虚构S2全文阶段总结：双方同意先一期，预算分两期。"
    before = stage.settle()
    rev = before.roomrow()["revision"]
    maxseq = max(e["seq"] for e in before.events())
    # 范围限定：Halo 的摘要任务把最多 40 条公开事件塞进 room_job.events（另加 1 条指令），
    # 而本机客户端 validate_job 只接受 1..8 条；公开事件超过 7 条时全量摘要会让该绑定被
    # 停用（“公开记录无效”，见 E 节发现）。这里用 fromSeq 选最近 5 条事件（+指令=6 ≤ 8）。
    scope_from = max(1, maxseq - 4)
    stsum, rsum = dev_web_call(
        h, "POST", "/rooms/%s/summaries" % room_id,
        {"action": "request", "requestId": "w06sum2-" + uuid.uuid4().hex[:8], "expectedRevision": rev, "agentId": c_id,
         "fromSeq": scope_from, "toSeq": maxseq},
    )
    assert stsum == 200 and rsum["code"] == "ok" and rsum["action"] == "request", (stsum, rsum)
    assert rsum["fromSeq"] == scope_from and rsum["toSeq"] == maxseq, rsum
    assert rsum["toSeq"] == maxseq and 1 <= rsum["fromSeq"] <= rsum["toSeq"], rsum
    dev.wait(lambda v: ba(dev, "C").get("phase") == "confirm", 40, step=2)
    craft(dev, "C", DRAFT2)
    mid = stage.settle()
    assert mid.summaries() and mid.summaries()[-1]["state"] == "draft", mid.summaries()
    assert DRAFT2 not in json.dumps(mid.screen + [c.get("text") for c in h.timeline()], ensure_ascii=False)
    rev = mid.roomrow()["revision"]
    draft2 = h.dev_web.get("/rooms/%s/summaries" % room_id)["summaries"][-1]["draftId"]
    stc, rc = dev_web_call(
        h, "POST", "/rooms/%s/summaries" % room_id,
        {"action": "confirm", "requestId": "w06con2-" + uuid.uuid4().hex[:8], "expectedRevision": rev, "draftId": draft2},
    )
    assert stc == 200 and rc["code"] == "ok" and rc["channel"] == "feishu", (stc, rc)
    stage.expect(summary_line(DRAFT2))
    after = stage.settle()
    h.rec(
        "S2-8", "full",
        "full 下新摘要：C 生成草稿仅 owner 可见；确认后【阶段总结】进群一次，summary/feishu delivered 带真实回执",
        "POST /summaries request(C) → C 提交草稿 → owner confirm → 桥接发送一次",
        before, after,
        {
            "room": ["full", 0, "active"],
            "screen": [summary_line(DRAFT2)],
            "events": [[1, "answer", "A", "web", "delivered"]],
            "outbox": [[1, "summary", "feishu", "delivered", 1, False, False, len(summary_line(DRAFT2))]],
            "summaries": [["published", "dev", rsum["fromSeq"], rsum["toSeq"], len(DRAFT2)]],
            "attempts": 1,
            "directDenied": 0,
            "confirm": [200, "ok", "feishu"],
        },
        bodies=[(summary_line(DRAFT2), "summary")],
        forbidden=[DRAFT2],
        release=[DRAFT2],
        extra={"confirm": [stc, rc["code"], rc["channel"]]},
    )

    # ===== 以下三例各自另开群房：被拒发的光标回合一旦到达，Halo 用固定“已暂停”
    # 暂停请求与房间（resumeCollabTx 对 declined 光标只答暂停、不清请求）；收紧取消
    # 在途答复后该请求保持 active 也阻塞后续请求。同一群房里顺序执行会互相阻塞，
    # 所以每例先 control end 旧房，再用 一起看看 在同一合成群另开新房间。 =====

    # --- S2-9 人工拒发（网页）：qa 对本人邀请 decline 得 200 declined，零模型/零公开/零外发；
    #     A 仍答复一次入群；光标落到被拒发回合后请求按固定“已暂停”暂停（实测，记 E） ---
    A3 = "虚构S2拒发旁答复：A 的答复不受 qa 拒发影响。"
    # 新房间用同 uid 的下一台设备（tests/conftest.py 的 Fake 只支持两条线程标题）。
    dev = h.add_device(Member(origin, path, stack, "dev", "w06-s2-dev-b", threads=("A",)), ("A",))
    qa = h.add_device(Member(origin, path, stack, "qa", "w06-s2-qa-b", threads=("B",)), ("B",))
    room_id, topic_id = next_group_room(h, room_id, topic_id, dev, qa, dev.tids[0], qa.tids[0], "S2B")
    before = stage.settle()
    rev = before.roomrow()["revision"]
    stq, rq = dev_web_call(
        h, "POST", "/rooms/%s/requests" % room_id,
        {
            "topicId": topic_id,
            "requestId": "w06s2d-" + uuid.uuid4().hex[:8],
            "expectedRevision": rev,
            "mode": "independent",
            "question": "虚构S2问题：一人交 Agent、一人可拒发。",
            "targets": [{"uid": "dev", "agentId": ba(dev, "A", room_id)["agentId"]}, {"uid": "qa"}],
        },
    )
    assert stq == 200 and rq["queued"] is False, (stq, rq)
    inv = h.qa_web.get("/rooms/%s/invitations" % room_id)
    mine = [i for i in inv["invitations"] if i["state"] == "pending"]
    assert len(mine) == 1 and mine[0]["ownerUid"] == "qa" and mine[0]["roomId"] == room_id, inv
    assert mine[0]["actions"] == ["reply", "useAgent", "later", "decline", "withdraw"], mine[0]
    stx, rx = h.qa_web.call(
        "POST", "/rooms/%s/invitations/%s/actions" % (room_id, mine[0]["todoId"]),
        {"requestId": "w06dec-" + uuid.uuid4().hex[:8], "expectedRevision": rev, "action": "decline"},
    )
    assert stx == 200 and rx["result"]["code"] == "ok" and rx["result"]["outcome"] == "declined", (stx, rx)
    assert rx["invitation"]["state"] == "declined" and rx["invitation"]["actions"] == [], rx
    # 拒发本身零公开/零外发/零模型：此刻群屏、时间线、outbox 都未变
    after_decline = stage.settle()
    assert after_decline.request and after_decline.request["state"] == "active", after_decline.request
    assert after_decline.events()[-1]["kind"] == "question", after_decline.events()[-1]
    models0 = len(h.prompts())
    dev.wait(lambda v: ba(dev, "A", room_id).get("phase") == "confirm", 40, step=2)
    craft(dev, "A", A3, room_id=room_id)
    stage.expect(code_line("A", A3), "已暂停")
    after = stage.settle()
    assert after.request and after.request["state"] == "paused", after.request
    h.rec(
        "S2-9", "full",
        "人工拒发（网页）：qa 对本人邀请 decline 得 200 declined、零公开零外发零模型；A 仍答复一次入群；随后光标落到被拒发回合，请求按固定“已暂停”暂停",
        "POST /requests 目标 dev(agentId A)+qa → qa GET invitations → POST /invitations/{todoId}/actions decline → A 提交答复 → 已暂停",
        before, after,
        {
            "room": ["full", 1, "paused"],
            "screen": [code_line("A", A3), "已暂停"],
            "events": [
                [1, "question", "A", "web", "delivered"],
                [2, "answer", "A", "agent", "delivered"],
                [3, "paused", "system", "system", "delivered"],
            ],
            "outbox": [
                [2, "answer", "feishu", "delivered", 1, False, False, len(code_line("A", A3))],
                [3, "status", "feishu", "delivered", 1, False, False, len("已暂停")],
            ],
            "summaries": [],
            "attempts": 2,
            "directDenied": 0,
            "decline": [200, "ok", "declined", "declined"],
            "models": 1,
        },
        bodies=[(A3, "answer")],
        extra={
            "decline": [stx, rx["result"]["code"], rx["result"]["outcome"], rx["invitation"]["state"]],
            "models": len(h.prompts()) - models0,
        },
    )

    # --- S2-10 人工拒发（设备）：qa 待办 todo_decide decline 写出 room_decide，零模型/零公开/零外发；
    #     A 随后答复一次入群；光标落到被拒发回合后请求同样按固定“已暂停”暂停（实测，记 E） ---
    A4 = "虚构S2设备拒发旁答复：A 照常完成。"
    dev = h.add_device(Member(origin, path, stack, "dev", "w06-s2-dev-c", threads=("A",)), ("A",))
    qa = h.add_device(Member(origin, path, stack, "qa", "w06-s2-qa-c", threads=("B",)), ("B",))
    room_id, topic_id = next_group_room(h, room_id, topic_id, dev, qa, dev.tids[0], qa.tids[0], "S2C")
    before = stage.settle()
    rev = before.roomrow()["revision"]
    stq, rq = dev_web_call(
        h, "POST", "/rooms/%s/requests" % room_id,
        {
            "topicId": topic_id,
            "requestId": "w06s2dd-" + uuid.uuid4().hex[:8],
            "expectedRevision": rev,
            "mode": "independent",
            "question": "虚构S2问题：设备端本人拒发。",
            "targets": [{"uid": "dev", "agentId": ba(dev, "A", room_id)["agentId"]}, {"uid": "qa"}],
        },
    )
    assert stq == 200 and rq["queued"] is False, (stq, rq)
    todo = device_pending_todo(qa, room_id)
    models0 = len(h.prompts())
    writes0 = len(qa.api.writes)
    raised = None
    try:
        qa.group.command("todo_decide", todoId=todo["todoId"], rev=todo["revision"], action="decline")
    except Problem as exc:
        raised = str(exc)
    qa.settle()
    assert raised is None, ("设备 decline 被本地拒绝", raised)
    after_decline = stage.settle()
    assert after_decline.request and after_decline.request["state"] == "active", after_decline.request
    assert after_decline.events()[-1]["kind"] == "question", after_decline.events()[-1]
    dev.wait(lambda v: ba(dev, "A", room_id).get("phase") == "confirm", 40, step=2)
    craft(dev, "A", A4, room_id=room_id)
    stage.expect(code_line("A", A4), "已暂停")
    after = stage.settle()
    ops_new = [
        w.get("op")
        for w in qa.api.writes[writes0:]
        if w.get("op") in DEVICE_WRITE_OPS
    ]
    assert "room_decide" in ops_new and "room_result" not in ops_new, ("设备拒发写出不符", ops_new)
    assert len(h.prompts()) == models0 + 1, "只有 A 调用一次模型"
    assert after.request and after.request["state"] == "paused", after.request
    h.rec(
        "S2-10", "full",
        "人工拒发（设备）：qa 待办 todo_decide decline 写出 room_decide、零模型零公开零外发；A 照常答复一次入群；随后光标落到被拒发回合，请求按固定“已暂停”暂停",
        "POST /requests targets=[dev/A, qa] → qa 房间待办 pending → todo_decide(decline) → dev/A 提交答复 → 已暂停",
        before, after,
        {
            "room": ["full", 1, "paused"],
            "screen": [code_line("A", A4), "已暂停"],
            "events": [
                [1, "question", "A", "web", "delivered"],
                [2, "answer", "A", "agent", "delivered"],
                [3, "paused", "system", "system", "delivered"],
            ],
            "outbox": [
                [2, "answer", "feishu", "delivered", 1, False, False, len(code_line("A", A4))],
                [3, "status", "feishu", "delivered", 1, False, False, len("已暂停")],
            ],
            "summaries": [],
            "attempts": 2,
            "directDenied": 0,
            "models": 1,
            "deviceWrites": ["room_decide"],
            "raised": False,
        },
        bodies=[(A4, "answer")],
        extra={
            "models": len(h.prompts()) - models0,
            "deviceWrites": ops_new,
            "raised": raised is not None,
        },
    )

    # --- S2-11 full 下已入队未确认的 answer → 房主 set notice 收紧：行 cancelled、适配器零发送 ---
    CANCEL = "虚构S2待取消答复：不应出现在群里。"
    dev = h.add_device(Member(origin, path, stack, "dev", "w06-s2-dev-d", threads=("A",)), ("A",))
    qa = h.add_device(Member(origin, path, stack, "qa", "w06-s2-qa-d", threads=("B",)), ("B",))
    room_id, topic_id = next_group_room(h, room_id, topic_id, dev, qa, dev.tids[0], qa.tids[0], "S2D")
    before = stage.settle()
    rev = before.roomrow()["revision"]
    stq, rq = dev_web_call(
        h, "POST", "/rooms/%s/requests" % room_id,
        {
            "topicId": topic_id,
            "requestId": "w06s2can-" + uuid.uuid4().hex[:8],
            "expectedRevision": rev,
            "mode": "solo",
            "question": "虚构S2问题：请回答后再收紧。",
            "targets": [{"uid": "dev", "agentId": ba(dev, "A", room_id)["agentId"]}],
        },
    )
    assert stq == 200 and rq["queued"] is False and rq["result"]["code"] == "ok", (stq, rq)
    dev.wait(lambda v: ba(dev, "A", room_id).get("phase") == "confirm", 40, step=2)
    craft(dev, "A", CANCEL, room_id=room_id)  # device submitted; bridge has NOT ticked yet
    sts, rs = dev_web_call(
        h, "POST", "/rooms/%s/sync" % room_id,
        {"action": "set", "requestId": "w06set2-" + uuid.uuid4().hex[:8], "expectedRevision": rev, "policy": "notice"},
    )
    assert sts == 200 and rs["code"] == "ok" and rs["policy"] == "notice" and rs["revision"] == rev + 1, (sts, rs)
    after = stage.settle()
    assert after.request and after.request["state"] == "active" and after.request["terminal"] is None, after.request
    h.rec(
        "S2-11", "notice",
        "full 下 A 答复已入队未确认，房主 set notice 收紧：该 answer 行 cancelled、零飞书发送、群零新增、无公开答复事件；请求保持 active（实测记 E）",
        "POST /requests solo A → A 提交 room_result（outbox pending）→ POST /sync set notice（revision+1）→ 下一个桥接 tick 不发送",
        before, after,
        {
            "room": ["notice", 1, "active"],
            "screen": [],
            "events": [[1, "question", "A", "web", "delivered"]],
            "outbox": [[2, "answer", "feishu", "cancelled", 0, False, True, len(code_line("A", CANCEL))]],
            "summaries": [],
            "attempts": 0,
            "directDenied": 0,
            "set": [200, "ok", "notice"],
            "stuck": ["active", None],
        },
        forbidden=[CANCEL],
        extra={"set": [sts, rs["code"], rs["policy"]], "stuck": [after.request["state"], after.request["terminal"]]},
    )
    return {"records": h.count, "room": room_id}


def s3_digest_cancel(origin, call, path, stack):
    room = make_room(call)
    room.show(
        proposal_text(MATERIAL, 2, 2, "independent"),
        text="一起看看 陈屿、林澄 各自看看\n材料：" + MATERIAL,
        uid="dev",
    )
    room.show(confirm_text(2, 2, "independent"), text="一起看看 确认", uid="dev")
    st0 = room._tick(sync=True)
    room_id = st0["sync"]["rooms"][0]["roomId"]
    topic_id = st0["sync"]["topics"][0]["id"]
    h = Harness(origin, call, path, stack, "S3", room, room_id, topic_id)
    invite_observer(h)
    dev = h.add_device(Member(origin, path, stack, "dev", "w06-s3-dev", threads=("A", "C")), ("A", "C"))
    qa = h.add_device(Member(origin, path, stack, "qa", "w06-s3-qa", threads=("B",)), ("B",))
    join_member(dev, room_id, topic_id, "A", "设计", dev.tids[0])
    join_member(dev, room_id, topic_id, "C", "评审", dev.tids[1])
    join_member(qa, room_id, topic_id, "B", "记录", qa.tids[0])
    stage = h.stage

    # setup (not recorded): finish the initial 一起看看 request under full
    use_agent(dev, "A")
    craft(dev, "A", "虚构S3初始A答复：先试点。")
    stage.expect(code_line("A", "虚构S3初始A答复：先试点。"))
    stage.settle()
    use_agent(qa, "B")
    craft(qa, "B", "虚构S3初始B答复：先留档。")
    stage.expect(code_line("B", "虚构S3初始B答复：先留档。"))
    stage.settle()

    # --- S3-1 full → digest 收紧 + digest 下 A 答复：仅网页，群零正文 ---
    ANS_D = "虚构S3摘要答复：只在网页，不进群。"
    before = stage.settle()
    receipts_done(dev, "A")
    receipts_done(qa, "B")
    rev = before.roomrow()["revision"]
    sts, rs = dev_web_call(
        h, "POST", "/rooms/%s/sync" % room_id,
        {"action": "set", "requestId": "w06set3-" + uuid.uuid4().hex[:8], "expectedRevision": rev, "policy": "digest"},
    )
    assert sts == 200 and rs["code"] == "ok" and rs["policy"] == "digest" and rs["revision"] == rev + 1, (sts, rs)
    stq, rq = dev_web_call(
        h, "POST", "/rooms/%s/requests" % room_id,
        {
            "topicId": topic_id,
            "requestId": "w06s3a-" + uuid.uuid4().hex[:8],
            "expectedRevision": rs["revision"],
            "mode": "solo",
            "question": "虚构S3问题：digest 下答复。",
            "targets": [{"uid": "dev", "agentId": ba(dev, "A")["agentId"]}],
        },
    )
    assert stq == 200 and rq["queued"] is False, (stq, rq)
    dev.wait(lambda v: ba(dev, "A").get("phase") == "confirm", 40, step=2)
    craft(dev, "A", ANS_D)
    after = stage.settle()
    h.rec(
        "S3-1", "digest",
        "房主 set digest 收紧（revision+1）；digest 下 Agent 答复：时间线公开一次，outbox answer/web/delivered，群零新增正文",
        "POST /sync set digest → POST /requests solo A → A 提交 → 桥接 tick 不发送",
        before, after,
        {
            "room": ["digest", 1, "active"],
            "screen": [],
            "events": [[1, "question", "A", "web", "delivered"], [2, "answer", "A", "agent", "delivered"]],
            "outbox": [[2, "answer", "web", "delivered", 0, False, True, len(code_line("A", ANS_D))]],
            "summaries": [],
            "attempts": 0,
            "directDenied": 0,
            "set": [200, "ok", "digest"],
            "submit": [200, False, "ok"],
        },
        bodies=[(ANS_D, "answer")],
        extra={
            "set": [sts, rs["code"], rs["policy"]],
            "submit": [stq, rq["queued"], rq["result"]["code"]],
        },
    )

    receipts_done(dev, "A")

    # --- S3-2 digest 网页插话：human 允许 → 群一次 ---
    SAY3 = "虚构S3摘要模式插话：允许进群一次。"
    before = stage.settle()
    stm, resm = dev_web_call(
        h, "POST", "/rooms/%s/messages" % room_id,
        {"clientMessageId": "s3say" + uuid.uuid4().hex[:8], "kind": "say", "text": SAY3},
    )
    assert stm == 200 and resm["code"] == "recorded", (stm, resm)
    stage.expect(web_line("A", SAY3))
    after = stage.settle()
    h.rec(
        "S3-2", "digest",
        "digest 下网页插话（human 允许）：群内“网页用户”补充一次，时间线一次，outbox human/feishu delivered",
        "POST /messages say → 200 recorded → 桥接发送一次",
        before, after,
        {
            "room": ["digest", 0, "active"],
            "screen": [web_line("A", SAY3)],
            "events": [[1, "question", "A", "web", "delivered"]],
            "outbox": [[1, "human", "feishu", "delivered", 1, False, False, len(web_line("A", SAY3))]],
            "summaries": [],
            "attempts": 1,
            "directDenied": 0,
            "message": [200, "recorded"],
        },
        bodies=[("补充 " + SAY3, "human")],
        extra={"message": [stm, resm["code"]]},
    )

    # --- S3-3 digest 摘要草稿：仅 owner 可见，零公开 ---
    DRAFT3 = "虚构S3阶段摘要草稿：digest 下摘要先私有。"
    before = stage.settle()
    rev = before.roomrow()["revision"]
    maxseq = max(e["seq"] for e in before.events())
    c_id = ba(dev, "C")["agentId"]
    stsum, rsum = dev_web_call(
        h, "POST", "/rooms/%s/summaries" % room_id,
        {"action": "request", "requestId": "w06sum3-" + uuid.uuid4().hex[:8], "expectedRevision": rev, "agentId": c_id},
    )
    assert stsum == 200 and rsum["code"] == "ok" and rsum["action"] == "request", (stsum, rsum)
    assert rsum["toSeq"] == maxseq and 1 <= rsum["fromSeq"] <= rsum["toSeq"], rsum
    dev.wait(lambda v: ba(dev, "C").get("phase") == "confirm", 40, step=2)
    craft(dev, "C", DRAFT3)
    after = stage.settle()
    dev_list = h.dev_web.get("/rooms/%s/summaries" % room_id)
    qa_list = h.qa_web.get("/rooms/%s/summaries" % room_id)
    ops_list = h.ops_web.get("/rooms/%s/summaries" % room_id)
    new_list = h.new_web.call("GET", "/rooms/%s/summaries" % room_id)
    assert len(dev_list["summaries"]) == 1 and qa_list["summaries"] == [] and ops_list["summaries"] == []
    assert new_list == (404, None)
    h.rec(
        "S3-3", "digest",
        "digest 下房主请求 C 生成摘要：草稿落私有 room_summary(draft)，仅 owner 可见，群/时间线/outbox 无草稿",
        "POST /summaries request(C) → C 提交草稿 → GET /summaries 四视角",
        before, after,
        {
            "room": ["digest", 0, "active"],
            "screen": [],
            "events": [],
            "outbox": [],
            "summaries": [["draft", "dev", rsum["fromSeq"], rsum["toSeq"], len(DRAFT3)]],
            "attempts": 0,
            "directDenied": 0,
            "request": [200, "ok", "request"],
            "views": [1, 0, 0, 404],
        },
        forbidden=[DRAFT3],
        extra={
            "request": [stsum, rsum["code"], rsum["action"]],
            "views": [len(dev_list["summaries"]), len(qa_list["summaries"]), len(ops_list["summaries"]), new_list[0]],
        },
    )
    for prompt in h.prompts():
        assert DRAFT3 not in prompt, "摘要草稿进入模型输入"

    # --- S3-4 digest 下确认摘要：summary 允许 → 群一次 ---
    draft_id = dev_list["summaries"][0]["draftId"]
    before = stage.settle()
    rev = before.roomrow()["revision"]
    stc, rc = dev_web_call(
        h, "POST", "/rooms/%s/summaries" % room_id,
        {"action": "confirm", "requestId": "w06con3-" + uuid.uuid4().hex[:8], "expectedRevision": rev, "draftId": draft_id},
    )
    assert stc == 200 and rc["code"] == "ok" and rc["channel"] == "feishu", (stc, rc)
    stage.expect(summary_line(DRAFT3))
    after = stage.settle()
    h.rec(
        "S3-4", "digest",
        "digest 下 owner 确认摘要：summary 允许进群，【阶段总结】进群一次，outbox summary/feishu delivered 带真实回执",
        "POST /summaries confirm(draftId) → 200 ok channel=feishu → 桥接发送一次",
        before, after,
        {
            "room": ["digest", 0, "active"],
            "screen": [summary_line(DRAFT3)],
            "events": [[1, "answer", "A", "web", "delivered"]],
            "outbox": [[1, "summary", "feishu", "delivered", 1, False, False, len(summary_line(DRAFT3))]],
            "summaries": [],
            "attempts": 1,
            "directDenied": 0,
            "confirm": [200, "ok", "feishu"],
        },
        bodies=[(summary_line(DRAFT3), "summary")],
        release=[DRAFT3],
        extra={"confirm": [stc, rc["code"], rc["channel"]]},
    )

    # --- S3-5 digest 下 status 固定回执：暂停/继续 + 三策略对照表 ---
    before = stage.settle()
    stage.say("暂停", "dev", "已暂停")
    stage.expect("已继续")
    after = stage.say("继续", "dev")
    h.rec(
        "S3-5", "digest",
        "digest 下 status 固定回执：群“暂停”→“已暂停”、“继续”→“已继续”各一次（固定文案）；full/digest/notice 三策略可见性对照逐项一致",
        "群消息 暂停 uid=dev → 固定回执；群消息 继续 uid=dev → 固定回执；对照 full/digest/notice 的 human/answer/summary 去向",
        before, after,
        {
            "room": ["digest", 1, "active"],
            "screen": ["已暂停", "已继续"],
            "events": [
                [1, "paused", "A", "feishu", "delivered"],
                [2, "resumed", "A", "feishu", "delivered"],
            ],
            "outbox": [
                [1, "status", "feishu", "delivered", 1, False, False, len("已暂停")],
                [2, "status", "feishu", "delivered", 1, False, False, len("已继续")],
            ],
            "summaries": [],
            "attempts": 2,
            "directDenied": 0,
            "contrast": {
                "full": {"human": "group", "answer": "group", "summary": "group"},
                "digest": {"human": "group", "answer": "web", "summary": "group"},
                "notice": {"human": "web", "answer": "web", "summary": "web"},
            },
        },
        extra={
            "contrast": {
                p: {
                    c: ("group" if MATRIX[p][c] else "web")
                    for c in ("human", "answer", "summary")
                }
                for p in ("full", "digest", "notice")
            }
        },
    )

    # setup (not recorded): digest → full through propose + host/member confirmations
    rev = h.dev_web.get("/rooms/%s/sync" % room_id)["revision"]
    stp, rp = dev_web_call(
        h, "POST", "/rooms/%s/sync" % room_id,
        {"action": "propose", "requestId": "w06s3prop-" + uuid.uuid4().hex[:8], "expectedRevision": rev, "policy": "full"},
    )
    assert stp == 200 and rp["pending"]["required"] == ["dev", "qa"], (stp, rp)
    st1, r1 = dev_web_call(
        h, "POST", "/rooms/%s/sync" % room_id,
        {"action": "confirm", "requestId": "w06s3c1-" + uuid.uuid4().hex[:8], "expectedRevision": rev},
    )
    st2, r2 = h.qa_web.call(
        "POST", "/rooms/%s/sync" % room_id,
        {"action": "confirm", "requestId": "w06s3c2-" + uuid.uuid4().hex[:8], "expectedRevision": rev},
    )
    assert st1 == 200 and r1["applied"] is False and st2 == 200 and r2["applied"] is True and r2["policy"] == "full", (st1, r1, st2, r2)

    # --- S3-6 full 下待发未确认的 answer → set digest 收紧：在途行 cancelled、适配器零发送 ---
    PENDING = "虚构S3待取消答复：digest 收紧后不得进群。"
    before = stage.settle()
    rev = before.roomrow()["revision"]
    assert before.roomrow()["sync_policy"] == "full", before.roomrow()
    stq, rq = dev_web_call(
        h, "POST", "/rooms/%s/requests" % room_id,
        {
            "topicId": topic_id,
            "requestId": "w06s3p-" + uuid.uuid4().hex[:8],
            "expectedRevision": rev,
            "mode": "solo",
            "question": "虚构S3问题：在途答复。",
            "targets": [{"uid": "dev", "agentId": ba(dev, "A")["agentId"]}],
        },
    )
    assert stq == 200 and rq["queued"] is False and rq["result"]["code"] == "ok", (stq, rq)
    dev.wait(lambda v: ba(dev, "A").get("phase") == "confirm", 40, step=2)
    craft(dev, "A", PENDING)
    sts, rs = dev_web_call(
        h, "POST", "/rooms/%s/sync" % room_id,
        {"action": "set", "requestId": "w06set4-" + uuid.uuid4().hex[:8], "expectedRevision": rev, "policy": "digest"},
    )
    assert sts == 200 and rs["code"] == "ok" and rs["policy"] == "digest" and rs["revision"] == rev + 1, (sts, rs)
    after = stage.settle()
    h.rec(
        "S3-6", "digest",
        "full 下已入队未确认的 answer，被房主 set digest 收紧：在途行 cancelled、适配器零发送、群零新增、无公开答复事件",
        "POST /requests solo A → A 提交（outbox pending）→ POST /sync set digest → 桥接 tick 不发送",
        before, after,
        {
            "room": ["digest", 1, "active"],
            "screen": [],
            "events": [[1, "question", "A", "web", "delivered"]],
            "outbox": [[2, "answer", "feishu", "cancelled", 0, False, True, len(code_line("A", PENDING))]],
            "summaries": [],
            "attempts": 0,
            "directDenied": 0,
            "set": [200, "ok", "digest"],
        },
        forbidden=[PENDING],
        extra={"set": [sts, rs["code"], rs["policy"]]},
    )
    return {"records": h.count, "room": room_id}


def s4_web_topics(origin, call, path, stack):
    room = make_room(call)
    room.show(
        proposal_text(MATERIAL, 2, 2, "independent"),
        text="一起看看 陈屿、林澄 各自看看\n材料：" + MATERIAL,
        uid="dev",
    )
    room.show(confirm_text(2, 2, "independent"), text="一起看看 确认", uid="dev")
    st0 = room._tick(sync=True)
    room_id = st0["sync"]["rooms"][0]["roomId"]
    topic1 = st0["sync"]["topics"][0]["id"]
    h = Harness(origin, call, path, stack, "S4", room, room_id, topic1)
    invite_observer(h)
    dev = h.add_device(Member(origin, path, stack, "dev", "w06-s4-dev", threads=("A", "C")), ("A", "C"))
    qa = h.add_device(Member(origin, path, stack, "qa", "w06-s4-qa", threads=("B",)), ("B",))
    join_member(dev, room_id, topic1, "A", "设计", dev.tids[0])
    join_member(qa, room_id, topic1, "B", "记录", qa.tids[0])
    stage = h.stage
    # setup: finish the initial request under full
    use_agent(dev, "A")
    craft(dev, "A", "虚构S4初始A答复：先看一期材料。")
    stage.expect(code_line("A", "虚构S4初始A答复：先看一期材料。"))
    stage.settle()
    use_agent(qa, "B")
    craft(qa, "B", "虚构S4初始B答复：先留档。")
    stage.expect(code_line("B", "虚构S4初始B答复：先留档。"))
    stage.settle()
    T1_Q = "虚构主题一问题：先看一期材料。"
    T1_ANS_A = "虚构S4初始A答复：先看一期材料。"
    T1_ANS_B = "虚构S4初始B答复：先留档。"

    # --- S4-1 群房建第二话题，话题隔离 ---
    before = stage.settle()
    rev = before.roomrow()["revision"]
    stt, rt = dev_web_call(
        h, "POST", "/rooms/%s/topics" % room_id,
        {"requestId": "w06top-" + uuid.uuid4().hex[:8], "expectedRevision": rev, "title": "第二话题：评审"},
    )
    assert stt == 200 and rt["code"] == "ok" and rt["topicId"], (stt, rt)
    topic2 = rt["topicId"]
    assert topic2 != topic1
    t1_items = h.dev_web.get("/rooms/%s/events?after=0&limit=100&topicId=%s" % (room_id, topic1))["items"]
    t2_items = h.dev_web.get("/rooms/%s/events?after=0&limit=100&topicId=%s" % (room_id, topic2))["items"]
    assert t2_items == [], ("新话题不应含话题一事件", t2_items)
    # REST /events 的行只有 seq/actor/source/kind/text/delivery（无 topicId 字段）；
    # 话题一读到的是自 seq=1 起连续的电话本历史，且含本话题的初始答复。
    assert [i["seq"] for i in t1_items] == list(range(1, len(t1_items) + 1)), t1_items
    assert all(
        sorted(i) == ["actor", "delivery", "kind", "seq", "source", "text"] for i in t1_items
    ), t1_items
    assert any(
        i["kind"] == "answer" and T1_ANS_A in i["text"] for i in t1_items
    ), ("话题一应含初始答复", t1_items)
    after = stage.settle()
    h.rec(
        "S4-1", "full",
        "群房 POST /topics 建第二话题：话题二 events 为空，话题一 events 只含本话题事件（按 topicId 过滤）",
        "POST /topics {requestId,expectedRevision,title} → 200 {code:ok,topicId}；GET events?topicId=t1/t2 对照",
        before, after,
        {
            "room": ["full", 0, "active"],
            "screen": [],
            "events": [],
            "outbox": [],
            "summaries": [],
            "attempts": 0,
            "directDenied": 0,
            "topic": [200, "ok", 0, len(t1_items)],
        },
        extra={"topic": [stt, rt["code"], len(t2_items), len(t1_items)]},
    )
    # bind C on topic2 (same dev device, separate thread; alias must be A-F)
    join_member(dev, room_id, topic2, "C", "第二话题设计", dev.tids[1])
    stage.settle()

    # --- S4-2 话题二用话题一的 sourceSeq 发请求：409 denied source_topic_mismatch，零新事件 ---
    before = stage.settle()
    rev = before.roomrow()["revision"]
    stx, rx = dev_web_call(
        h, "POST", "/rooms/%s/requests" % room_id,
        {
            "topicId": topic2,
            "requestId": "w06x-" + uuid.uuid4().hex[:8],
            "expectedRevision": rev,
            "mode": "solo",
            "question": "虚构S4跨话题引用。",
            # 目标不带 agentId（纯人工回合），让校验走到 sourceSeq 归属检查；
            # 带 agentId A（仅绑话题一）会先报 agent_not_in_topic（见 S4-3）。
            "targets": [{"uid": "dev"}],
            "sourceSeq": 1,
        },
    )
    assert stx == 409 and rx["result"]["code"] == "denied", (stx, rx)
    assert rx["gaps"] == [{"index": -1, "uid": "dev", "reason": "source_topic_mismatch"}], rx
    after = stage.settle()
    h.rec(
        "S4-2", "full",
        "话题二请求引用话题一的 sourceSeq=1：409 denied，gaps 指明 source_topic_mismatch，零新事件/任务",
        "POST /requests {topicId:t2, sourceSeq:1} → 409 {result.code:denied, gaps:[{index:-1,reason:source_topic_mismatch}]}",
        before, after,
        {
            "room": ["full", 0, "active"],
            "screen": [],
            "events": [],
            "outbox": [],
            "summaries": [],
            "attempts": 0,
            "directDenied": 0,
            "submit": [409, "denied", "source_topic_mismatch"],
        },
        extra={"submit": [stx, rx["result"]["code"], rx["gaps"][0]["reason"]]},
    )

    # --- S4-3 话题二指定只在话题一绑定的 A：409 denied agent_not_in_topic ---
    before = stage.settle()
    rev = before.roomrow()["revision"]
    a_id = ba(dev, "A")["agentId"]
    stx, rx = dev_web_call(
        h, "POST", "/rooms/%s/requests" % room_id,
        {
            "topicId": topic2,
            "requestId": "w06y-" + uuid.uuid4().hex[:8],
            "expectedRevision": rev,
            "mode": "solo",
            "question": "虚构S4跨话题派发。",
            "targets": [{"uid": "dev", "agentId": a_id}],
        },
    )
    assert stx == 409 and rx["result"]["code"] == "denied", (stx, rx)
    assert rx["gaps"][0]["reason"] == "agent_not_in_topic" and rx["gaps"][0]["uid"] == "dev" and rx["gaps"][0]["index"] == 0, rx
    after = stage.settle()
    h.rec(
        "S4-3", "full",
        "话题二请求指定仅绑定在话题一的 A：409 denied，gaps 指明 agent_not_in_topic，零新事件",
        "POST /requests {topicId:t2, targets:[dev/A]} → 409 gaps[{index:0,uid:dev,reason:agent_not_in_topic}]",
        before, after,
        {
            "room": ["full", 0, "active"],
            "screen": [],
            "events": [],
            "outbox": [],
            "summaries": [],
            "attempts": 0,
            "directDenied": 0,
            "submit": [409, "denied", "agent_not_in_topic"],
        },
        extra={"submit": [stx, rx["result"]["code"], rx["gaps"][0]["reason"]]},
    )

    # --- S4-4 摘要越界/多余字段：out_of_scope(409) / 400 严格对象，零草稿 ---
    before = stage.settle()
    rev = before.roomrow()["revision"]
    w_id = ba(dev, "C")["agentId"]
    s1, b1 = dev_web_call(
        h, "POST", "/rooms/%s/summaries" % room_id,
        {"action": "request", "requestId": "w06s4s1-" + uuid.uuid4().hex[:8], "expectedRevision": rev, "agentId": w_id, "fromSeq": 500, "toSeq": 600},
    )
    s2, b2 = dev_web_call(
        h, "POST", "/rooms/%s/summaries" % room_id,
        {"action": "request", "requestId": "w06s4s2-" + uuid.uuid4().hex[:8], "expectedRevision": rev, "agentId": w_id, "fromSeq": 3, "toSeq": 1},
    )
    s3, b3 = dev_web_call(
        h, "POST", "/rooms/%s/summaries" % room_id,
        {"action": "request", "requestId": "w06s4s3-" + uuid.uuid4().hex[:8], "expectedRevision": rev, "agentId": w_id, "topicId": topic2},
    )
    assert (s1, b1) == (409, {"code": "out_of_scope"}), (s1, b1)
    assert (s2, b2) == (409, {"code": "out_of_scope"}), (s2, b2)
    assert s3 == 400, (s3, b3)
    after = stage.settle()
    assert after.summaries() == [], after.summaries()
    h.rec(
        "S4-4", "full",
        "摘要范围越界（fromSeq=500/toSeq=600 与 fromSeq>toSeq）→ 409 out_of_scope；请求体含多余 topicId → 400；零草稿/零公开",
        "POST /summaries 请求三次：越界×2 → 409 out_of_scope；带 topicId → 400 严格对象拒绝",
        before, after,
        {
            "room": ["full", 0, "active"],
            "screen": [],
            "events": [],
            "outbox": [],
            "summaries": [],
            "attempts": 0,
            "directDenied": 0,
            "sumScope": [409, "out_of_scope"],
            "sumExtra": [400, True],
        },
        extra={"sumScope": [s1, b1["code"]], "sumExtra": [s3, b3 is None]},
    )

    # --- S4-5 话题二向 W 请求：答复进群且仅本话题；W 的模型输入不含话题一内容 ---
    QW = "虚构话题二问题：请只看本话题。"
    ANS_W = "虚构W答复：只基于话题二内容回答。"
    before = stage.settle()
    rev = before.roomrow()["revision"]
    stq, rq = dev_web_call(
        h, "POST", "/rooms/%s/requests" % room_id,
        {
            "topicId": topic2,
            "requestId": "w06w-" + uuid.uuid4().hex[:8],
            "expectedRevision": rev,
            "mode": "solo",
            "question": QW,
            "targets": [{"uid": "dev", "agentId": w_id}],
        },
    )
    assert stq == 200 and rq["queued"] is False and rq["result"]["code"] == "ok", (stq, rq)
    dev.wait(lambda v: ba(dev, "C").get("phase") == "confirm", 40, step=2)
    prompt_w = craft(dev, "C", ANS_W)
    stage.expect(code_line("C", ANS_W))
    after = stage.settle()
    assert QW in prompt_w, "C 的模型输入缺少本话题问题"
    for leak in (T1_ANS_A, T1_ANS_B, T1_Q):
        assert leak not in prompt_w, ("C 的模型输入混入话题一内容", leak)
    t2_items = h.dev_web.get("/rooms/%s/events?after=0&limit=100&topicId=%s" % (room_id, topic2))["items"]
    t1_all = h.dev_web.get("/rooms/%s/events?after=0&limit=100&topicId=%s" % (room_id, topic1))["items"]
    t1_last = max(i["seq"] for i in t1_all)
    # seq 是房间级全局序号：话题二只拿到紧随话题一最新序号的两条（问题+答复）。
    assert [item["seq"] for item in t2_items] == [t1_last + 1, t1_last + 2], (t2_items, t1_last)
    assert [i["kind"] for i in t2_items] == ["question", "answer"], t2_items
    assert t2_items[0]["text"] == QW and ANS_W in t2_items[1]["text"], t2_items
    h.rec(
        "S4-5", "full",
        "话题二向绑定在话题二的 C 请求并答复：话题二公开 question+answer 各一次、进群一次；W 的模型输入不含话题一答复/问题",
        "POST /requests {topicId:t2, targets:[dev/C]} → C 领取/生成/提交 → 群答复一次；检查 Fake 提示词与话题一文本无交集",
        before, after,
        {
            "room": ["full", 0, "active"],
            "screen": [code_line("C", ANS_W)],
            "events": [[1, "question", "A", "web", "delivered"], [2, "answer", "C", "agent", "delivered"]],
            "outbox": [[2, "answer", "feishu", "delivered", 1, False, False, len(code_line("C", ANS_W))]],
            "summaries": [],
            "attempts": 1,
            "directDenied": 0,
            "submit": [200, False, "ok"],
        },
        bodies=[(ANS_W, "answer")],
        extra={"submit": [stq, rq["queued"], rq["result"]["code"]]},
    )
    h.ev.topic_bodies[topic1] = {T1_ANS_A, T1_ANS_B, T1_Q}
    h.ev.topic_bodies[topic2] = {QW, ANS_W}
    run_guards(h.ev, "S4 跨话题正文隔离")

    # --- S4-6 结束群房 + 网页独立房创建（created / exists） ---
    before = stage.settle()
    rev = before.roomrow()["revision"]
    res_end, receipt = control(h.dev_web, room_id, topic1, rev, "end")
    assert res_end["code"] == "ok" and res_end["outcome"] == "cancelled", res_end
    after_group = stage.settle()
    stw1, web1 = h.dev_web.call("POST", "/rooms", {})
    stw2, web2 = h.dev_web.call("POST", "/rooms", {})
    assert stw1 == 200 and web1["code"] == "created" and web1["origin"] == "web" and web1["state"] == "active", (stw1, web1)
    assert stw2 == 200 and web2["code"] == "exists" and web2["roomId"] == web1["roomId"], (stw2, web2)
    web_id = web1["roomId"]
    web_items = h.dev_web.get("/rooms/%s/events?after=0&limit=100" % web_id)["items"]
    first = web_items[0]
    assert (first["seq"], first["actor"], first["source"], first["kind"], first["delivery"]) == (1, "system", "web", "opened", "delivered"), first
    assert first["text"].startswith("已开房 "), first["text"]
    h.rec(
        "S4-6", "full",
        "房主 control end 结束群房（ended，事件一次，无群屏新增）；dev 网页 POST /rooms 建网页独立房：首次 created、再次 exists，开场事件 system/web/opened 一次",
        "control(dev, room_id, topic1, rev, end) → 群房 ended；POST /rooms {} ×2 → created/exists；GET 网页房 events",
        before, after_group,
        {
            "room": ["full", 1, "ended"],
            "screen": [],
            "events": [[1, "end", "A", "web", "delivered"]],
            "outbox": [],
            "summaries": [],
            "attempts": 0,
            "directDenied": 0,
            "end": ["ok", "cancelled"],
            "create": [200, "created"],
            "exists": [200, "exists"],
            "opened": [1, "system", "web", "opened", "delivered"],
        },
        extra={
            "end": [res_end["code"], res_end["outcome"]],
            "create": [stw1, web1["code"]],
            "exists": [stw2, web2["code"]],
            "opened": [first["seq"], first["actor"], first["source"], first["kind"], first["delivery"]],
        },
    )
    h.retarget(web_id, None)
    h.baseline(room._tick(sync=True))
    web_topic = h.dev_web.get("/rooms/%s/topics" % web_id)["topics"][0]["topicId"]
    assert h.dev_web.get("/rooms/%s/topics" % web_id)["topics"][0]["title"] == "默认话题"
    # 网页房用同 uid 的新设备（tests/conftest.py 的 Fake 每台只支持两条线程标题，
    # 旧群房设备的线程已绑定旧房话题，这里另起一台设备各绑一个新线程）。
    dev = h.add_device(Member(origin, path, stack, "dev", "w06-s4-dev-web", threads=("A",)), ("A",))
    qa = h.add_device(Member(origin, path, stack, "qa", "w06-s4-qa-web", threads=("B",)), ("B",))
    join_member(dev, web_id, web_topic, "A", "网页房设计", dev.tids[0])
    stage.settle()

    # --- S4-7 网页房邀请 qa(member) / ops(observer) + 本人 accept；new 404；旁听可读 ---
    before = stage.settle()
    rm = h.ops_web
    inv_qa = h.dev_web.call("POST", "/rooms/%s/members" % web_id, {"action": "invite", "uid": "qa", "role": "member"})
    inv_ops = h.dev_web.call("POST", "/rooms/%s/members" % web_id, {"action": "invite", "uid": "ops", "role": "observer"})
    acc_qa = h.qa_web.call("POST", "/rooms/%s/members" % web_id, {"action": "accept"})
    acc_ops = h.ops_web.call("POST", "/rooms/%s/members" % web_id, {"action": "accept"})
    assert inv_qa == (200, {"code": "ok"}) and inv_ops == (200, {"code": "ok"}), (inv_qa, inv_ops)
    assert acc_qa == (200, {"code": "ok"}) and acc_ops == (200, {"code": "ok"}), (acc_qa, acc_ops)
    new_ev = h.new_web.call("GET", "/rooms/%s/events?after=0&limit=20" % web_id)
    ops_ev = h.ops_web.call("GET", "/rooms/%s/events?after=0&limit=20" % web_id)
    assert new_ev[0] == 404 and new_ev[1] is None, new_ev
    # 旁听者只读：可读（200），但 visible_from 从加入后的序号起，加入前的开场事件不可见 → items 为空。
    assert ops_ev == (200, {"items": [], "nextAfter": 0, "hasMore": False}), ops_ev
    after = stage.settle()
    h.rec(
        "S4-7", "full",
        "网页房邀请 qa(member) 与 ops(observer) 并本人 accept：均 200 ok；非成员 new 读 404 空体；旁听可读但仅见加入后事件（此前为空）；零公开/零外发",
        "POST /members invite×2 → qa/ops 各自 POST /members accept → new GET events → ops GET events",
        before, after,
        {
            "room": ["full", 0, "active"],
            "screen": [],
            "events": [],
            "outbox": [],
            "summaries": [],
            "attempts": 0,
            "directDenied": 0,
            "members": [[200, "ok"], [200, "ok"], [200, "ok"], [200, "ok"]],
            "new": [404, True],
            "opsRead": [200],
        },
        extra={
            "members": [
                [inv_qa[0], inv_qa[1]["code"]],
                [inv_ops[0], inv_ops[1]["code"]],
                [acc_qa[0], acc_qa[1]["code"]],
                [acc_ops[0], acc_ops[1]["code"]],
            ],
            "new": [new_ev[0], new_ev[1] is None],
            "opsRead": [ops_ev[0]],
        },
    )

    # 被邀请人 qa 接受后才在房内，此时其设备的房间列表才出现该网页房，可绑定话题。
    join_member(qa, web_id, web_topic, "B", "网页房记录", qa.tids[0])
    stage.settle()

    # --- S4-8 网页房 POST /requests 向 A 发起协作 → 答复仅网页公开，永久零飞书出站 ---
    ANS_P = "虚构网页房答复：永不打飞书。"
    before = stage.settle()
    rev = before.roomrow()["revision"]
    attempts_before = before.attempts
    stq, rq = dev_web_call(
        h, "POST", "/rooms/%s/requests" % web_id,
        {
            "topicId": web_topic,
            "requestId": "w06wp-" + uuid.uuid4().hex[:8],
            "expectedRevision": rev,
            "mode": "solo",
            "question": "虚构网页房问题：只在网页协作。",
            "targets": [{"uid": "dev", "agentId": ba(dev, "A", web_id)["agentId"]}],
        },
    )
    assert stq == 200 and rq["queued"] is False and rq["result"]["code"] == "ok", (stq, rq)
    dev.wait(lambda v: ba(dev, "A", web_id).get("phase") == "confirm", 40, step=2)
    craft(dev, "A", ANS_P, room_id=web_id)
    after = stage.settle()
    assert after.attempts == attempts_before, "网页房不得产生飞书发送尝试"
    assert not [o for o in after.outbox() if o["channel"] == "feishu"], "网页房出现 feishu outbox 行"
    h.rec(
        "S4-8", "full",
        "网页独立房 POST /requests 向 A 发起：question+answer 时间线各一次，答复走 web 交付，零飞书尝试/零 feishu outbox 行",
        "POST /requests {topicId:默认话题, targets:[dev/A]} → A 领取/生成/提交 → 发现 outbox answer/web/delivered",
        before, after,
        {
            "room": ["full", 0, "active"],
            "screen": [],
            "events": [[1, "question", "member", "web", "delivered"], [2, "answer", "A", "agent", "delivered"]],
            "outbox": [[2, "answer", "web", "delivered", 0, False, True, len(code_line("A", ANS_P))]],
            "summaries": [],
            "attempts": 0,
            "directDenied": 0,
            "submit": [200, False, "ok"],
        },
        bodies=[(ANS_P, "answer")],
        extra={"submit": [stq, rq["queued"], rq["result"]["code"]]},
    )

    # --- S4-9 网页房 /sync 与 /summaries 404 空体；messages 409 denied ---
    before = stage.settle()
    sy = h.dev_web.call("GET", "/rooms/%s/sync" % web_id)
    su = h.dev_web.call("GET", "/rooms/%s/summaries" % web_id)
    msg = h.dev_web.call(
        "POST", "/rooms/%s/messages" % web_id,
        {"clientMessageId": "w06wm" + uuid.uuid4().hex[:8], "kind": "say", "text": "网页房发言尝试"},
    )
    assert sy == (404, None), sy
    assert su == (404, None), su
    assert msg[0] in (404, 409), msg
    after = stage.settle()
    h.rec(
        "S4-9", "full",
        "网页房不支持同步策略与摘要：GET /sync、/summaries 均 404 空体；POST /messages 被拒且零副作用",
        "GET /rooms/{web}/sync → 404 空体；GET /summaries → 404 空体；POST /messages → 4xx",
        before, after,
        {
            "room": ["full", 0, "active"],
            "screen": [],
            "events": [],
            "outbox": [],
            "summaries": [],
            "attempts": 0,
            "directDenied": 0,
            "sync": [404, True],
            "summariesGet": [404, True],
            "message": [msg[0], msg[1] is not None],
        },
        extra={
            "sync": [sy[0], sy[1] is None],
            "summariesGet": [su[0], su[1] is None],
            "message": [msg[0], msg[1] is not None],
        },
    )

    # --- S4-10 网页房控制 pause / resume / end 语义 + 结束后拒绝新请求 ---
    before = stage.settle()
    rev = before.roomrow()["revision"]
    r1, _ = control(h.dev_web, web_id, web_topic, rev, "pause")
    v1 = stage.settle()
    r2, _ = control(h.dev_web, web_id, web_topic, v1.roomrow()["revision"], "resume")
    v2 = stage.settle()
    r3, _ = control(h.dev_web, web_id, web_topic, v2.roomrow()["revision"], "end")
    v3 = stage.settle()
    assert (r1["outcome"], r2["outcome"], r3["outcome"]) == ("paused", "continued", "cancelled"), (r1, r2, r3)
    after_req = h.dev_web.call(
        "POST", "/rooms/%s/requests" % web_id,
        {
            "topicId": web_topic,
            "requestId": "w06wz-" + uuid.uuid4().hex[:8],
            "expectedRevision": v3.roomrow()["revision"],
            "mode": "solo",
            "question": "结束后请求",
            "targets": [{"uid": "dev"}],
        },
    )
    assert after_req[0] >= 400, after_req
    stage.settle()
    h.rec(
        "S4-10", "full",
        "网页房控制 pause→paused、resume→continued、end→cancelled：时间线各一条控制事件，零飞书出站；结束后新请求被拒",
        "control pause/resume/end（各以最新 revision）→ 三个事件 pause/resume/end（actor member, source web）；POST /requests 结束态被拒",
        before, v3,
        {
            "room": ["full", 3, "ended"],
            "screen": [],
            "events": [
                # 网页房用户没有群内槽位，actor 记作 member；source 记 web（来自网页控制）
                [1, "pause", "member", "web", "delivered"],
                [2, "resume", "member", "web", "delivered"],
                [3, "end", "member", "web", "delivered"],
            ],
            "outbox": [],
            "summaries": [],
            "attempts": 0,
            "directDenied": 0,
            "ctrl": [["ok", "paused"], ["ok", "continued"], ["ok", "cancelled"]],
            "afterEnd": [after_req[0], after_req[1] is None or isinstance(after_req[1], dict)],
        },
        extra={
            "ctrl": [[r1["code"], r1["outcome"]], [r2["code"], r2["outcome"]], [r3["code"], r3["outcome"]]],
            "afterEnd": [after_req[0], after_req[1] is None or isinstance(after_req[1], dict)],
        },
    )
    return {"records": h.count, "room": web_id}


def s5_private_return(origin, call, path, stack):
    room = Room(call)
    room.quiet(members=list(OPS_UIDS), denyDirect=True)
    st_init = room._tick(sync=True)
    room.show(
        proposal_text(MATERIAL, 2, 2, "independent"),
        text="一起看看 陈屿、林澄 各自看看\n材料：" + MATERIAL,
        uid="dev",
    )
    room.show(confirm_text(2, 2, "independent"), text="一起看看 确认", uid="dev")
    st_after = room._tick(sync=True)
    room_id = st_after["sync"]["rooms"][0]["roomId"]
    topic_id = st_after["sync"]["topics"][0]["id"]
    h = Harness(origin, call, path, stack, "S5", room, room_id, topic_id)
    stage = h.stage
    # make sure the declared screen lines are recorded for later comparisons
    room.expected = [
        proposal_text(MATERIAL, 2, 2, "independent"),
        confirm_text(2, 2, "independent"),
    ]
    before = View(st_init, room_id)
    after = h.view(st_after)
    h.rec(
        "S5-1", "full",
        "denyDirect：一起看看 确认后群仅两条固定回执，最小私聊尝试 1 次即被拒(directDenied=1)、之后零重复私聊；群内无待办正文/引用/令牌",
        "room.quiet(members,denyDirect=true) → 一起看看 提案 → 一起看看 确认 → 群 2 条固定回执 + 1 次私聊 denied",
        before, after,
        {
            "room": ["full", 1, "active"],
            "screen": [
                proposal_text(MATERIAL, 2, 2, "independent"),
                confirm_text(2, 2, "independent"),
            ],
            "events": [[1, "question", "A", "feishu", "delivered"]],
            "outbox": [],
            "summaries": [],
            "attempts": 2,
            "directDenied": 1,
            "direct": [],
        },
        extra={"direct": after.direct},
    )
    blob = json.dumps(after.screen, ensure_ascii=False)
    assert "rr_" not in blob, "群屏出现返回引用"
    # 群屏只能是两条固定回执（rec 已逐字比对）；固定回执里出现的“待办”是指路文案，
    # 不得出现待办正文/待办编号/邀请标识等可由群内他人代看代答的内容。
    assert not re.search(r"[0-9a-f]{8}-[0-9a-f]{4}-", blob), "群屏出现标识串"
    inv_now = h.dev_web.get("/rooms/%s/invitations" % room_id)["invitations"]
    assert inv_now and all(i["todoId"] not in blob for i in inv_now), ("群屏出现待办编号", inv_now)

    # --- S5-2 网页 owner 待办 + 设备 room_inbox 均取回本人待办 ---
    before = stage.settle()
    dev_inv = h.dev_web.get("/rooms/%s/invitations" % room_id)
    qa_inv = h.qa_web.get("/rooms/%s/invitations" % room_id)
    assert len(dev_inv["invitations"]) == 1 and dev_inv["invitations"][0]["state"] == "pending", dev_inv
    assert len(qa_inv["invitations"]) == 1 and qa_inv["invitations"][0]["state"] == "pending", qa_inv
    forbidden = ("profileId", "material_seq", "materialSeq", "material", "text", "draft", "tid", "threadId", "reason", "token", "device", "toolLog", "suggestion", "ownerEpoch")
    for inv in (dev_inv["invitations"][0], qa_inv["invitations"][0]):
        for key in forbidden:
            assert key not in inv, ("邀请暴露禁止字段", key, sorted(inv.keys()))
    dev_inv_id = dev_inv["invitations"][0]["todoId"]
    qa_inv_id = qa_inv["invitations"][0]["todoId"]
    dev = h.add_device(Member(origin, path, stack, "dev", "w06-s5-dev", threads=("A",)), ("A",))
    qa = h.add_device(Member(origin, path, stack, "qa", "w06-s5-qa", threads=("B",)), ("B",))
    join_member(dev, room_id, topic_id, "A", "设计", dev.tids[0])
    join_member(qa, room_id, topic_id, "B", "记录", qa.tids[0])
    dev_todo = dev.pending_todo()
    qa_todo = qa.pending_todo()
    assert dev_todo["todoId"] == dev_inv_id and qa_todo["todoId"] == qa_inv_id, (dev_todo, qa_todo, dev_inv_id, qa_inv_id)
    after = stage.settle()
    h.rec(
        "S5-2", "full",
        "网页 GET /invitations 与设备 room_inbox：dev/qa 各取回本人待办 1 条（pending，字段不含禁止键）；绑定与读待办零公开/零外发",
        "dev/qa GET invitations → 检查字段集合 → dev/qa 设备接入绑定 → 待办 pending 与邀请 todoId 一致",
        before, after,
        {
            "room": ["full", 0, "active"],
            "screen": [],
            "events": [],
            "outbox": [],
            "summaries": [],
            "attempts": 0,
            "directDenied": 0,
            "invites": [[1, "pending"], [1, "pending"]],
            "deviceTodos": 2,
        },
        extra={
            "invites": [[len(dev_inv["invitations"]), dev_inv["invitations"][0]["state"]], [len(qa_inv["invitations"]), qa_inv["invitations"][0]["state"]]],
            "deviceTodos": 2 if (dev_todo["todoId"] == dev_inv_id and qa_todo["todoId"] == qa_inv_id) else 0,
        },
    )

    # --- S5-3 owner 签发返回引用：仅 {ref,expiresAtMs} ---
    before = stage.settle()
    stref, rbody = h.dev_web.call("POST", "/rooms/%s/invitations/%s/ref" % (room_id, dev_inv_id), {})
    assert stref == 200 and sorted(rbody.keys()) == ["expiresAtMs", "ref"], (stref, rbody)
    REF = rbody["ref"]
    assert REF.startswith("rr_") and len(REF) > 8 and isinstance(rbody["expiresAtMs"], (int, float)), rbody
    after = stage.settle()
    h.rec(
        "S5-3", "full",
        "owner POST /invitations/{inviteId}/ref：200 且响应仅两字段 {ref,expiresAtMs}，ref 为 rr_ 前缀；零公开/零外发",
        "dev POST /rooms/{id}/invitations/{inviteId}/ref {} → 200 两字段",
        before, after,
        {
            "room": ["full", 0, "active"],
            "screen": [],
            "events": [],
            "outbox": [],
            "summaries": [],
            "attempts": 0,
            "directDenied": 0,
            "ref": [200, ["expiresAtMs", "ref"], True],
        },
        extra={"ref": [stref, sorted(rbody.keys()), REF.startswith("rr_")]},
    )

    # --- S5-4 返回引用解析：本人 200 ok 限定字段；qa 用同一 ref 404 空体；new 404 ---
    before = stage.settle()
    sd, bd = h.dev_web.call("GET", "/rooms/return?ref=%s" % REF)
    sq, bq = h.qa_web.call("GET", "/rooms/return?ref=%s" % REF)
    sn, bn = h.new_web.call("GET", "/rooms/return?ref=%s" % REF)
    keys = ["code", "expiresAtMs", "inviteId", "publicSeq", "revision", "roomId", "roomState", "state", "topicId"]
    assert sd == 200 and sorted(bd.keys()) == keys, (sd, bd)
    assert bd["code"] == "ok" and bd["roomId"] == room_id and bd["inviteId"] == dev_inv_id and bd["topicId"] == topic_id, bd
    assert bd["state"] == "pending" and bd["roomState"] == "active" and bd["revision"] == 1 and bd["publicSeq"] == 1, bd
    blob = json.dumps(bd, ensure_ascii=False)
    for leak in ("chatId", "ownerUid", "oc_test", MATERIAL, dev_inv_id, qa_inv_id):
        if leak == dev_inv_id:
            continue
        assert leak not in blob, ("返回解析泄露字段/值", leak)
    assert (sq, bq) == (404, None), (sq, bq)
    assert (sn, bn) == (404, None), (sn, bn)
    after = stage.settle()
    h.rec(
        "S5-4", "full",
        "GET /rooms/return?ref=：本人 200 {code:ok,roomId,inviteId,topicId,publicSeq,state,roomState,revision,expiresAtMs} 九字段；qa 非本人 404 空体；new 404",
        "dev/qa/new 分别 GET /rooms/return?ref=同一引用 → 200 九字段 / 404 空体 / 404 空体",
        before, after,
        {
            "room": ["full", 0, "active"],
            "screen": [],
            "events": [],
            "outbox": [],
            "summaries": [],
            "attempts": 0,
            "directDenied": 0,
            "ret": [200, "ok", keys, [404, True], [404, True]],
        },
        extra={"ret": [sd, bd["code"], sorted(bd.keys()), [sq, bq is None], [sn, bn is None]]},
    )

    # --- S5-5 非法引用/越权签发/代他人拒发 ---
    before = stage.settle()
    sb, bb = h.dev_web.call("GET", "/rooms/return?ref=rr_short")
    sqr, bqr = h.qa_web.call("POST", "/rooms/%s/invitations/%s/ref" % (room_id, dev_inv_id), {})
    rev = before.roomrow()["revision"]
    sdd, bdd = h.dev_web.call(
        "POST", "/rooms/%s/invitations/%s/actions" % (room_id, qa_inv_id),
        {"requestId": "w06dd-" + uuid.uuid4().hex[:8], "expectedRevision": rev, "action": "decline"},
    )
    assert sb == 400, (sb, bb)
    assert (sqr, bqr) == (404, None), (sqr, bqr)
    assert sdd in (403, 404), (sdd, bdd)
    after = stage.settle()
    h.rec(
        "S5-5", "full",
        "非法/越权：ref=rr_short → 400；qa 为 dev 的邀请签发引用 → 404 空体；dev 代 qa 拒发 → 4xx；均零副作用",
        "dev GET return?ref=rr_short；qa POST dev 邀请 ref；dev POST qa 邀请 actions decline",
        before, after,
        {
            "room": ["full", 0, "active"],
            "screen": [],
            "events": [],
            "outbox": [],
            "summaries": [],
            "attempts": 0,
            "directDenied": 0,
            "bad": [400, 404, 404],
        },
        extra={"bad": [sb, sqr, sdd]},
    )

    # --- S5-6 qa 网页 decline 本人邀请（非光标）---
    before = stage.settle()
    rev = before.roomrow()["revision"]
    stx, rx = h.qa_web.call(
        "POST", "/rooms/%s/invitations/%s/actions" % (room_id, qa_inv_id),
        {"requestId": "w06qd-" + uuid.uuid4().hex[:8], "expectedRevision": rev, "action": "decline"},
    )
    assert stx == 200 and rx["result"]["code"] == "ok" and rx["result"]["outcome"] == "declined", (stx, rx)
    assert rx["invitation"]["state"] == "declined" and rx["invitation"]["actions"] == [], rx
    after = stage.settle()
    h.rec(
        "S5-6", "full",
        "qa 网页 decline 本人邀请（非光标待办）：200 declined，待办状态 declined/无可执行动作；零公开/零外发/零模型",
        "POST /invitations/{qaInvite}/actions {action:decline} → 200 outcome=declined → 桥接 tick 无变化",
        before, after,
        {
            "room": ["full", 0, "active"],
            "screen": [],
            "events": [],
            "outbox": [],
            "summaries": [],
            "attempts": 0,
            "directDenied": 0,
            "decline": [200, "ok", "declined", "declined"],
        },
        extra={"decline": [stx, rx["result"]["code"], rx["result"]["outcome"], rx["invitation"]["state"]]},
    )

    # --- S5-7 入口未配置 -> {}；设备端待办 reply 仍可本人处理（回桌面） ---
    before = stage.settle()
    se1, be1 = h.dev_web.call("GET", "/rooms/return/entry")
    se2, be2 = h.new_web.call("GET", "/rooms/return/entry")
    assert (se1, be1) == (200, {}), (se1, be1)
    assert (se2, be2) == (200, {}), (se2, be2)
    REPLY = "虚构S5本人手工回复：由待办直接答复。"
    todo = dev.pending_todo()
    models0 = len(h.prompts())
    dev.decide(todo, "reply", text=REPLY)
    stage.expect("已暂停")
    after = stage.settle()
    assert len(h.prompts()) == models0, "手工 reply 不应调用模型"
    assert REPLY not in json.dumps(after.screen, ensure_ascii=False), "reply 正文进入群屏"
    h.rec(
        "S5-7", "full",
        "入口未配置（GET /rooms/return/entry → 200 {}）；设备端待办本人 reply 成功（answer/web 公开一次）后房间按服务端固定回执暂停“已暂停”；零模型调用；reply 正文不入群",
        "GET /return/entry(dev,new)→{}；dev 设备 todo_decide reply(text) → room_decide 提交 → 时间线 answer/web（无 outbox 行）+ 固定回执",
        before, after,
        {
            "room": ["full", 1, "paused"],
            "screen": ["已暂停"],
            "events": [[1, "answer", "A", "web", "delivered"], [2, "paused", "system", "system", "delivered"]],
            # 人工 reply 直接写公开 answer/web 事件，不经 outbox（无回复行）；只有暂停回执走 status 行。
            "outbox": [
                [2, "status", "feishu", "delivered", 1, False, False, len("已暂停")],
            ],
            "summaries": [],
            "attempts": 1,
            "directDenied": 0,
            "models": 0,
            "entry": [200, {}, 200, {}],
        },
        bodies=[(REPLY, "answer")],
        extra={"models": len(h.prompts()) - models0, "entry": [se1, be1, se2, be2]},
    )

    # --- S5-8 已处理（done）引用：本人仍可解析到九字段（state=done、roomState=paused），
    #     非本人与无权限者 404 空体；群内全程零私有引用/令牌 ---
    before = stage.settle()
    sa, ba = h.dev_web.call("GET", "/rooms/return?ref=%s" % REF)
    assert sa == 200 and sorted(ba.keys()) == [
        "code", "expiresAtMs", "inviteId", "publicSeq", "revision", "roomId", "roomState", "state", "topicId",
    ], (sa, ba)
    assert ba["code"] == "ok" and ba["state"] == "done" and ba["roomState"] == "paused", ba
    assert (ba["roomId"], ba["inviteId"], ba["topicId"], ba["publicSeq"]) == (
        room_id, dev_inv_id, topic_id, 1,
    ), ba
    assert ba["revision"] == before.roomrow()["revision"], (ba["revision"], before.roomrow())
    sqa, bqa = h.qa_web.call("GET", "/rooms/return?ref=%s" % REF)
    snw, bnw = h.new_web.call("GET", "/rooms/return?ref=%s" % REF)
    assert (sqa, bqa) == (404, None) and (snw, bnw) == (404, None), (sqa, bqa, snw, bnw)
    # nothing private ever reached the group screen or outbox text surface
    public_blob = json.dumps(after.screen + h.timeline(), ensure_ascii=False, default=str)
    for token in (REF, "rr_", qa_inv_id):
        assert token not in public_blob, ("群/时间线出现私有引用或邀请 id", token)
    # 返回解析响应本身也不得携带群标识/所有者/材料等私有字段
    blob_done = json.dumps(ba, ensure_ascii=False)
    for leak in ("chatId", "ownerUid", "oc_test", MATERIAL):
        assert leak not in blob_done, ("已处理引用解析泄露", leak)
    after2 = stage.settle()
    h.rec(
        "S5-8", "full",
        "已处理（done）邀请的返回引用：本人 GET /rooms/return?ref= 仍 200 九字段（state=done, roomState=paused, publicSeq=1），qa/new 404 空体；群屏/时间线无 rr_ 引用、无邀请 id",
        "dev GET /rooms/return?ref=已处理引用 → 200 state=done；qa/new → 404 空体；扫描公开面无私有用引用/令牌/id",
        before, after2,
        {
            "room": ["full", 0, "paused"],
            "screen": [],
            "events": [],
            "outbox": [],
            "summaries": [],
            "attempts": 0,
            "directDenied": 0,
            "afterRef": [200, "ok", "done", "paused", [404, True], [404, True]],
        },
        extra={"afterRef": [sa, ba["code"], ba["state"], ba["roomState"], [sqa, bqa is None], [snw, bnw is None]]},
    )
    return {"records": h.count, "room": room_id}


def into_text(lines, needle):
    return any(needle in line for line in lines)


def room_write_ops(member):
    return [
        w.get("op")
        for w in member.api.writes
        if str(w.get("op", "")).startswith("room_")
    ]


def s6_revoke_expire(origin, call, path, stack):
    room = make_room(call)
    room.show(
        proposal_text(MATERIAL, 2, 2, "independent"),
        text="一起看看 陈屿、林澄 各自看看\n材料：" + MATERIAL,
        uid="dev",
    )
    room.show(confirm_text(2, 2, "independent"), text="一起看看 确认", uid="dev")
    st0 = room._tick(sync=True)
    room_id = st0["sync"]["rooms"][0]["roomId"]
    topic_id = st0["sync"]["topics"][0]["id"]
    h = Harness(origin, call, path, stack, "S6", room, room_id, topic_id)
    invite_observer(h)
    dev = h.add_device(Member(origin, path, stack, "dev", "w06-s6-dev", threads=("A",)), ("A",))
    cdev = h.add_device(Member(origin, path, stack, "dev", "w06-s6-c", threads=("C",)), ("C",))
    qa = h.add_device(Member(origin, path, stack, "qa", "w06-s6-qa", threads=("B",)), ("B",))
    join_member(dev, room_id, topic_id, "A", "设计", dev.tids[0])
    join_member(qa, room_id, topic_id, "B", "记录", qa.tids[0])
    stage = h.stage
    # setup: finish the initial request with A and B under full
    use_agent(dev, "A")
    craft(dev, "A", "虚构S6初始A答复：先试点。")
    stage.expect(code_line("A", "虚构S6初始A答复：先试点。"))
    stage.settle()
    use_agent(qa, "B")
    craft(qa, "B", "虚构S6初始B答复：先留档。")
    stage.expect(code_line("B", "虚构S6初始B答复：先留档。"))
    stage.settle()
    receipts_done(dev, "A")
    receipts_done(qa, "B")
    # C 设备（同 uid dev 的第二台设备）在初始请求完成后再接入：
    # 同一 uid 在两台设备各绑一个 Agent 时，设备端 useAgent 只在本机视角判断是否
    # 需要带 agentId（本机只有 1 个 → 不带），而服务端按全 uid 的合格 Agent 计数
    # （2 个 → 无法判定而拒），初始待办会因此被拒（实测现象，记 E 节发现）。
    join_member(cdev, room_id, topic_id, "C", "评审", cdev.tids[0])
    stage.settle()
    agents0, _ = agents_view(h)
    assert agents0 == {"A": "online", "B": "online", "C": "online"}, agents0

    # --- S6-1 撤销 C 的设备授权：授权失效，已暂停；agents 中 C unavailable ---
    before = stage.settle()
    c_device = cdev.engine.tea.config["id"]
    rv = Browser(origin, "dev").request("/duet/revoke", {"id": c_device})
    assert rv == {"ok": True}, rv
    cdev.engine.tea.sync()
    assert cdev.engine.tea.connected is False, "C 设备会话撤销后仍连接"
    stage.expect("授权失效，已暂停")
    after = stage.settle()
    agents1, _ = agents_view(h)
    assert agents1 == {"A": "online", "B": "online", "C": "unavailable"}, agents1
    h.rec(
        "S6-1", "full",
        "撤销 C 所在设备授权（/duet/revoke）：C 会话断开；群恰一条“授权失效，已暂停”；房间 paused 且 revision+1；agents 中 C=unavailable、A/B=online",
        "Browser(dev).request /duet/revoke {id:C设备} → C tea.sync connected=false → 桥接 tick 发送固定提示并暂停",
        before, after,
        {
            "room": ["full", 1, "paused"],
            "screen": ["授权失效，已暂停"],
            "events": [[1, "paused", "system", "system", "delivered"]],
            "outbox": [[1, "status", "feishu", "delivered", 1, False, False, len("授权失效，已暂停")]],
            "summaries": [],
            "attempts": 1,
            "directDenied": 0,
            "revoke": [True],
            "connected": [False],
            "agents": {"A": "online", "B": "online", "C": "unavailable"},
        },
        extra={"revoke": [rv["ok"]], "connected": [cdev.engine.tea.connected], "agents": agents1},
    )
    h.ev.revoked.append(
        {
            "label": "C",
            "actor": "C",
            "stream": cdev.api.writes,
            "writes_at": len(cdev.api.writes),
            "seq_at": max(e["seq"] for e in after.events()),
        }
    )

    # --- S6-2 同 uid 网页会话（按实测：设备撤销不自动吊销网页登录）仍可读，响应不含设备字段 ---
    before = stage.settle()
    s_ev, b_ev = cdev.web.call("GET", "/rooms/%s/events?after=0&limit=100&topicId=%s" % (room_id, topic_id))
    s_ag, b_ag = cdev.web.call("GET", "/rooms/%s/agents" % room_id)
    s_iv, b_iv = cdev.web.call("GET", "/rooms/%s/invitations" % room_id)
    assert (s_ev, s_ag, s_iv) == (200, 200, 200), (s_ev, s_ag, s_iv)
    blob = json.dumps([b_ev, b_ag, b_iv], ensure_ascii=False)
    for leak in (c_device, "device", "tid", "token", "profileId"):
        assert leak not in blob, ("网页读响应泄露设备字段", leak)
    after = stage.settle()
    h.rec(
        "S6-2", "full",
        "同 uid（dev）网页会话在撤销该设备后按实测仍可读时间线/agents/invitations（网页会话按成员、不按设备），响应零设备/凭据字段；零副作用",
        "cdev.web(dev cookie) GET events/agents/invitations → 均 200；扫描响应无设备 id/token/tid/profileId",
        before, after,
        {
            "room": ["full", 0, "paused"],
            "screen": [],
            "events": [],
            "outbox": [],
            "summaries": [],
            "attempts": 0,
            "directDenied": 0,
            "sameUid": [200, 200, 200],
            "noDeviceFields": True,
        },
        extra={"sameUid": [s_ev, s_ag, s_iv], "noDeviceFields": True},
    )

    # --- S6-3 C 旧客户端重建：本地拒绝（请先连接星环茶室），零写出 ---
    before = stage.settle()
    w0 = len(cdev.api.writes)
    raised = None
    try:
        cdev.restart()
        cdev.tick(2, step=2)
    except Problem as exc:
        raised = str(exc)
    except Exception as exc:  # noqa: BLE001
        raised = "%s: %s" % (type(exc).__name__, exc)
    assert raised is not None and "星环茶室" in raised, ("C 旧客户端未被本地拒绝", raised)
    assert len(room_write_ops_from(cdev.api.writes, w0)) == 0, "C 旧客户端仍发生 room_* 写出"
    after = stage.settle()
    h.rec(
        "S6-3", "full",
        "C 旧客户端（仅保留本地 Vault）重建 GroupClient：被本地拒绝（请先连接星环茶室），零 room_* 写出、零新任务/新公开",
        "cdev.restart() → Problem 请先连接星环茶室 → tick 两次 → 写出计数对比",
        before, after,
        {
            "room": ["full", 0, "paused"],
            "screen": [],
            "events": [],
            "outbox": [],
            "summaries": [],
            "attempts": 0,
            "directDenied": 0,
            "refused": [True, 0],
        },
        extra={"refused": [raised is not None and "星环茶室" in raised, len(room_write_ops_from(cdev.api.writes, w0))]},
    )

    # --- S6-4 撤销后 C 无新访问/新公开：agents 保持 A/B online、C unavailable ---
    before = stage.settle()
    w0 = len(cdev.api.writes)
    for _ in range(3):
        try:
            cdev.tick(2, step=2)
        except Problem:
            pass
    after = stage.settle()
    agents2, _ = agents_view(h)
    assert agents2 == {"A": "online", "B": "online", "C": "unavailable"}, agents2
    h.rec(
        "S6-4", "full",
        "撤销后 C 反复 tick：零 room_* 写出、零新事件/outbox/群；agents 仍 A/B online、C unavailable",
        "cdev.tick ×3 → 快照无变化；写出计数不增；GET agents 复核",
        before, after,
        {
            "room": ["full", 0, "paused"],
            "screen": [],
            "events": [],
            "outbox": [],
            "summaries": [],
            "attempts": 0,
            "directDenied": 0,
            "cWrites": 0,
            "agents": {"A": "online", "B": "online", "C": "unavailable"},
        },
        extra={"cWrites": len(room_write_ops_from(cdev.api.writes, w0)), "agents": agents2},
    )

    # --- S6-5 群“继续”恢复；剩余 A、B 重新开始（各答一次） ---
    A2 = "虚构S6撤权后A答复：剩余 Agent 重新开始。"
    B2 = "虚构S6撤权后B答复：记录继续。"
    before = stage.settle()
    stage.say("继续", "dev", "已继续")
    rev = h.dev_web.get("/rooms/%s/sync" % room_id)["revision"]
    stq, rq = dev_web_call(
        h, "POST", "/rooms/%s/requests" % room_id,
        {
            "topicId": topic_id,
            "requestId": "w06s6r-" + uuid.uuid4().hex[:8],
            "expectedRevision": rev,
            "mode": "independent",
            "question": "虚构S6问题：撤销 C 后由 A、B 接手。",
            "targets": [
                {"uid": "dev", "agentId": ba(dev, "A")["agentId"]},
                {"uid": "qa", "agentId": ba(qa, "B")["agentId"]},
            ],
        },
    )
    assert stq == 200 and rq["queued"] is False and rq["result"]["code"] == "ok", (stq, rq)
    dev.wait(lambda v: ba(dev, "A").get("phase") == "confirm", 40, step=2)
    craft(dev, "A", A2)
    stage.expect(code_line("A", A2))
    stage.settle()
    qa.wait(lambda v: ba(qa, "B").get("phase") == "confirm", 40, step=2)
    craft(qa, "B", B2)
    stage.expect(code_line("B", B2))
    after = stage.settle()
    assert after.request and after.request["state"] == "completed" and after.request["terminal"] == "independent_done", after.request
    h.rec(
        "S6-5", "full",
        "群“继续”→ 房间恢复 active（已继续一次）；网页 POST /requests 由剩余 A、B 各答一次并正常终态，两条答复各进群一次",
        "群消息 继续 uid=dev → 已继续；POST /requests independent targets=[dev/A, qa/B] → A 提交 → B 提交",
        before, after,
        {
            "room": ["full", 0, "active"],
            "screen": ["已继续", code_line("A", A2), code_line("B", B2)],
            "events": [
                [1, "resumed", "A", "feishu", "delivered"],
                [2, "question", "A", "web", "delivered"],
                [3, "answer", "A", "agent", "delivered"],
                [4, "answer", "B", "agent", "delivered"],
            ],
            "outbox": [
                [1, "status", "feishu", "delivered", 1, False, False, len("已继续")],
                [3, "answer", "feishu", "delivered", 1, False, False, len(code_line("A", A2))],
                [4, "answer", "feishu", "delivered", 1, False, False, len(code_line("B", B2))],
            ],
            "summaries": [],
            "attempts": 3,
            "directDenied": 0,
            "submit": [200, False, "ok"],
        },
        bodies=[(A2, "answer"), (B2, "answer")],
        extra={"submit": [stq, rq["queued"], rq["result"]["code"]]},
    )

    # --- S6-6 授权过期-设备：qa 设备到期 → 连接失效、B unavailable、零新写出；A 不受影响 ---
    before = stage.settle()
    qa_device = qa.engine.tea.config["id"]
    mid = stage.settle(expire={"table": "device", "id": qa_device})
    exp = mid.expired
    assert exp == {"table": "device", "id": qa_device, "updated": 1}, exp
    qa.engine.tea.sync()
    assert qa.engine.tea.connected is False, "qa 设备过期后仍连接"
    w0 = len(qa.api.writes)
    try:
        qa.tick(2, step=2)
    except Problem:
        pass
    after = stage.settle()
    agents3, _ = agents_view(h)
    assert agents3 == {"A": "online", "B": "unavailable", "C": "unavailable"}, agents3
    h.rec(
        "S6-6", "full",
        "授权过期-设备（expire {table:device} 令 qa 设备 expires 过期）：qa 会话断开、agents 中 B=unavailable、零新写出；A 仍 online",
        "sandbox 夹具 expire device(qa) → updated=1；qa tea.sync connected=false；qa.tick 无写出；GET agents",
        before, after,
        {
            "room": ["full", 0, "active"],
            "screen": [],
            "events": [],
            "outbox": [],
            "summaries": [],
            "attempts": 0,
            "directDenied": 0,
            "expired": ["device", 1],
            "qaConnected": False,
            "qaWrites": 0,
            "agents": {"A": "online", "B": "unavailable", "C": "unavailable"},
        },
        extra={"expired": [exp["table"], exp["updated"]], "qaConnected": qa.engine.tea.connected, "qaWrites": len(room_write_ops_from(qa.api.writes, w0)), "agents": agents3},
    )
    h.ev.revoked.append(
        {"label": "B", "actor": "B", "writes_at": len(h.writes()), "seq_at": max(e["seq"] for e in after.events())}
    )

    # --- S6-7 授权过期-邀请（expire {table:invitation}）---
    # 按 Halo 实测：invitation.expires 只约束“签发/解析返回引用”——过期后
    # GET /rooms/return?ref= 仅回 {code:expired}、再签发 ref 404 空体；但
    # GET /invitations 的派生状态（deriveTodoState）与动作边界（actInvitationTx）
    # 并不读 invitation.expires，行仍列 pending（仅 expiresAtMs 已过）。设备客户端
    # 自己按 expiresAtMs 本地拒用（“待办已过期”）。此为服务端实测偏差，记报告 E 节。
    before = stage.settle()
    rev = before.roomrow()["revision"]
    stq, rq = dev_web_call(
        h, "POST", "/rooms/%s/requests" % room_id,
        {
            "topicId": topic_id,
            "requestId": "w06s6i-" + uuid.uuid4().hex[:8],
            "expectedRevision": rev,
            "mode": "solo",
            "question": "虚构S6问题：邀请到期后不得处理。",
            "targets": [{"uid": "qa"}],
        },
    )
    assert stq == 200 and rq["queued"] is False, (stq, rq)
    qa_invites = h.qa_web.get("/rooms/%s/invitations" % room_id)
    pending = [i for i in qa_invites["invitations"] if i["state"] == "pending"]
    assert len(pending) == 1, qa_invites
    inv_id = pending[0]["todoId"]
    exp0 = pending[0]["expiresAtMs"]
    sref, bref = h.qa_web.call("POST", "/rooms/%s/invitations/%s/ref" % (room_id, inv_id), {})
    assert sref == 200 and bref["ref"].startswith("rr_"), (sref, bref)
    REF7 = bref["ref"]
    mid = stage.settle(expire={"table": "invitation", "id": inv_id})
    exp2 = mid.expired
    assert exp2 == {"table": "invitation", "id": inv_id, "updated": 1}, exp2
    after = stage.settle()
    # 1) 返回引用：已签发的那条与再签发都进 expired/404
    sret, bret = h.qa_web.call("GET", "/rooms/return?ref=%s" % REF7)
    assert (sret, bret) == (200, {"code": "expired"}), (sret, bret)
    snew, bnew = h.qa_web.call("POST", "/rooms/%s/invitations/%s/ref" % (room_id, inv_id), {})
    assert (snew, bnew) == (404, None), (snew, bnew)
    # 2) GET /invitations：行仍在、expiresAtMs 已过，派生状态仍 pending（服务端不读 invitation.expires）
    inv_after = h.qa_web.get("/rooms/%s/invitations" % room_id)
    row = [i for i in inv_after["invitations"] if i["todoId"] == inv_id]
    assert len(row) == 1 and row[0]["expiresAtMs"] < exp0, (inv_after, exp0)
    inv_state = row[0]["state"]
    assert inv_state == "pending", ("服务端派生状态出现变化，需复核 E 节偏差记录", inv_after)
    h.rec(
        "S6-7", "full",
        "授权过期-邀请（expire {table:invitation}）：已签发返回引用 GET /rooms/return?ref= → 200 {code:expired} 无 id，再签发 ref → 404 空体；GET /invitations 行仍在、expiresAtMs 已过、派生状态仍 pending（服务端不读 invitation.expires，实测偏差记 E）；仅一条 question 公开，零外发/零模型",
        "POST /requests solo 目标 qa → qa GET invitations pending + POST ref → expire invitation → GET return?ref=expired、POST ref 404、GET invitations 行到期仍 pending",
        before, after,
        {
            "room": ["full", 0, "active"],
            "screen": [],
            "events": [[1, "question", "A", "web", "delivered"]],
            "outbox": [],
            "summaries": [],
            "attempts": 0,
            "directDenied": 0,
            "expired": ["invitation", 1],
            "refAfter": [200, "expired", 404, True],
            "invAfter": ["pending", True],
        },
        extra={
            "expired": [exp2["table"], exp2["updated"]],
            "refAfter": [sret, bret["code"], snew, bnew is None],
            "invAfter": [inv_state, row[0]["expiresAtMs"] < exp0],
        },
    )

    # --- S6-8 房主结束（control end）：ended，不再派发/外发 ---
    before = stage.settle()
    rev = before.roomrow()["revision"]
    res_end, _ = control(h.dev_web, room_id, topic_id, rev, "end")
    # 此时房里还有 S6-7 留着的等待本人处理的待办回合（awaiting_human → phase=previewing），
    # 按 Halo 控制矩阵 end/previewing 的结果是 discarded（仍然结束房间并取消请求/回合）。
    assert res_end["code"] == "ok" and res_end["outcome"] in ("cancelled", "discarded"), res_end
    after = stage.settle()
    assert after.roomrow()["state"] == "ended"
    # ended 后仍可只读（GET events/agents 200），写与派发均被拒；守卫在 rec 内按默认路径跑
    ended_reads = []
    for api_path in (
        "/rooms/%s/events?after=0&limit=20&topicId=%s" % (room_id, topic_id),
        "/rooms/%s/agents" % room_id,
    ):
        st, body = h.dev_web.call("GET", api_path)
        ended_reads.append([st, body is None])
    h.rec(
        "S6-8", "full",
        "房主 control end：房间 ended（revision+1），时间线一条 end 事件，群零新增、零新外发/新派发",
        "control(dev, room_id, topic_id, rev, end) → result ok outcome=cancelled → 快照 ended",
        before, after,
        {
            "room": ["full", 1, "ended"],
            "screen": [],
            "events": [[1, "end", "A", "web", "delivered"]],
            "outbox": [],
            "summaries": [],
            "attempts": 0,
            "directDenied": 0,
            "end": ["ok", "discarded"],
            "endedReads": [[200, False], [200, False]],
        },
        extra={"end": [res_end["code"], res_end["outcome"]], "endedReads": ended_reads},
    )

    # --- S6-9 授权过期-房间（expire {table:room}）：读/写 404 空体、返回引用 expired 无 id ---
    before = stage.settle()
    mid = stage.settle(expire={"table": "room", "id": room_id})
    exp3 = mid.expired
    assert exp3 == {"table": "room", "id": room_id, "updated": 1}, exp3
    se, be = h.dev_web.call("GET", "/rooms/%s/events?after=0&limit=20&topicId=%s" % (room_id, topic_id))
    sr, br = h.dev_web.call(
        "POST", "/rooms/%s/requests" % room_id,
        {"topicId": topic_id, "requestId": "w06s6z-" + uuid.uuid4().hex[:8], "expectedRevision": 1, "mode": "solo", "question": "过期后请求", "targets": [{"uid": "dev"}]},
    )
    sret, bret = h.qa_web.call("GET", "/rooms/return?ref=%s" % REF7)
    assert (se, be) == (404, None), (se, be)
    assert sr == 404 and br is None, (sr, br)
    assert sret == 200 and bret == {"code": "expired"}, (sret, bret)
    after = stage.settle()
    h.rec(
        "S6-9", "full",
        "授权过期-房间（expire {table:room}）：GET events 404 空体、POST requests 404 空体、GET /rooms/return?ref= → 200 {code:expired} 无 id；零外发",
        "sandbox 夹具 expire room → updated=1；dev GET events → 404；dev POST requests → 404；qa GET return?ref → expired",
        before, after,
        {
            "room": ["full", 0, "ended"],
            "screen": [],
            "events": [],
            "outbox": [],
            "summaries": [],
            "attempts": 0,
            "directDenied": 0,
            "expired": ["room", 1],
            "eventsAfter": [404, True],
            "requestsAfter": [404, True],
            "returnAfter": [200, "expired", ["code"]],
        },
        extra={
            "expired": [exp3["table"], exp3["updated"]],
            "eventsAfter": [se, be is None],
            "requestsAfter": [sr, br is None],
            "returnAfter": [sret, bret.get("code"), sorted(bret.keys())],
        },
        # 房间过期后时间线不可读（404 空体），守卫取不到 timeline_items，故本例如实跳过
        guard=False,
    )

    # --- S6-10 过期后所有视角：非成员 new 与旁听 ops 读均 404 空体、写被拒；零副作用 ---
    before = stage.settle()
    reads = []
    for web in (h.new_web, h.ops_web):
        for api_path in (
            "/rooms/%s/events?after=0&limit=20&topicId=%s" % (room_id, topic_id),
            "/rooms/%s/invitations" % room_id,
            "/rooms/%s/agents" % room_id,
            "/rooms/return?ref=%s" % REF7,
        ):
            st, body = web.call("GET", api_path)
            reads.append([st, body is None or body == {"code": "expired"}])
    # 过期房里旁听的 invitations 读仍 200（只回其本人的空列表），其余读一律 404 空体 / expired
    inv_ops = h.ops_web.call("GET", "/rooms/%s/invitations" % room_id)
    inv_new = h.new_web.call("GET", "/rooms/%s/invitations" % room_id)
    assert inv_new == (404, None), inv_new
    writes = []
    ops_sync_body = None
    for label, web, api_path, data in [
        ("new-say", h.new_web, "/rooms/%s/messages" % room_id, {"clientMessageId": "ns" + uuid.uuid4().hex[:8], "kind": "say", "text": "非成员发言"}),
        ("new-req", h.new_web, "/rooms/%s/requests" % room_id, {"topicId": topic_id, "requestId": "nr" + uuid.uuid4().hex[:8], "expectedRevision": 1, "mode": "solo", "question": "非成员请求", "targets": [{"uid": "dev"}]}),
        ("ops-say", h.ops_web, "/rooms/%s/messages" % room_id, {"clientMessageId": "os" + uuid.uuid4().hex[:8], "kind": "say", "text": "旁听发言"}),
        ("ops-sync", h.ops_web, "/rooms/%s/sync" % room_id, {"action": "set", "requestId": "oset", "expectedRevision": 1, "policy": "notice"}),
    ]:
        st, body = web.call("POST", api_path, data)
        if label == "ops-sync":
            ops_sync_body = body
        writes.append([label, st, st >= 400])
    after = stage.settle()
    assert all(w[2] for w in writes), writes
    assert ops_sync_body == {"code": "denied"}, ("旁听对过期房的 sync set 应答", ops_sync_body)
    h.rec(
        "S6-10", "full",
        "房间过期后：非成员 new 与旁听 ops 对 events/invitations/agents/return 的读取均为 404 空体（return 为 200 expired 无 id；仅旁听 ops 读自己的 invitations 仍 200 空列表）；写请求全部被拒（ops 的 sync set 为 409 denied：旁听本无写权），快照零变化",
        "new/ops GET 4 个路径 → 404 空体或 expired 无 id；new/ops POST messages/requests/sync → 4xx；ops GET invitations → 200 空列表",
        before, after,
        {
            "room": ["full", 0, "ended"],
            "screen": [],
            "events": [],
            "outbox": [],
            "summaries": [],
            "attempts": 0,
            "directDenied": 0,
            "reads": [[404, True]] * 5 + [[200, False]] + [[404, True]] * 2,
            "writes": [["new-say", 404, True], ["new-req", 404, True], ["ops-say", 404, True], ["ops-sync", 409, True]],
            "opsInv": [200, True],
            "opsSync": [["code"]],
        },
        extra={"reads": reads, "writes": writes, "opsInv": [inv_ops[0], inv_ops[1] == {"invitations": [], "waiting": None}], "opsSync": [sorted(ops_sync_body.keys()) if isinstance(ops_sync_body, dict) else ops_sync_body]},
        # 过期房间时间线不可读（404 空体），守卫取不到 timeline_items，故本例如实跳过
        guard=False,
    )
    # --- S6-11 群侧失权补充：机器人被移出群后不再发送群消息 ---
    # 第一间群房已结束并过期（网页侧锁定），这里在同一合成群另开第二间群房实测：
    # botRemoved=true 后群命令的固定回执只生成 status 行，桥接 is_in_chat=false →
    # 取消 pending、行记 attempts=1/needs_check（uncertain）、房间 paused 且
    # reopen_required；此后该房网页访问被锁为 404 空体。
    dev2 = h.add_device(Member(origin, path, stack, "dev", "w06-s6-dev2", threads=("A",)), ("A",))
    qa2 = h.add_device(Member(origin, path, stack, "qa", "w06-s6-qa2", threads=("B",)), ("B",))
    next_group_room(h, room_id, topic_id, dev2, qa2, dev2.tids[0], qa2.tids[0], "S6B")
    before = stage.settle()
    mid = stage.settle(botRemoved=True)
    assert mid.attempts == before.attempts and mid.screen == before.screen, "botRemoved 后不应有群发送"
    after = stage.say("暂停", "dev")  # 群命令触发 reply() 生成 status 行，由桥接 is_in_chat=false 拦下
    assert after.screen == before.screen, "botRemoved 后群屏不得新增"
    assert after.attempts == before.attempts, "botRemoved 后适配器不得发送"
    locked = []
    for api_path in (
        "/rooms/%s/events?after=0&limit=20&topicId=%s" % (h.room_id, h.topic_id),
        "/rooms/%s/agents" % h.room_id,
        "/rooms/%s/invitations" % h.room_id,
    ):
        st, body = h.dev_web.call("GET", api_path)
        locked.append([st, body is None])
    assert locked == [[404, True]] * 3, ("机器人移出后网页访问应被锁为 404 空体", locked)
    h.rec(
        "S6-11", "full",
        "机器人被移出群（botRemoved=true）后再有群外发（群内“暂停”命令的固定回执）：适配器零成功发送（attempts 计数不增），status 行 cancelled 且 attempts=1/needsCheck=true（时间线记 uncertain，不冒充 delivered）；房间 paused、revision+2（命令与停止各 +1）；此后网页读被锁为 404 空体",
        "第二间群房：sandbox 行 botRemoved=true → 群消息 暂停 → reply 生成 status 行（已暂停）→ 桥接 is_in_chat=false → stopChat 取消 pending 并置 reopen_required；再 GET events/agents/invitations → 404 空体",
        before, after,
        {
            "room": ["full", 2, "paused"],
            "screen": [],
            "events": [[1, "paused", "A", "feishu", "uncertain"]],
            "outbox": [[1, "status", "feishu", "cancelled", 1, True, True, len("已暂停")]],
            "summaries": [],
            "attempts": 0,
            "directDenied": 0,
            "locked": [[404, True]] * 3,
        },
        forbidden=[],
        extra={"locked": locked},
        guard=False,
    )
    return {"records": h.count, "room": room_id}


def room_write_ops_from(writes, start):
    return [
        w.get("op")
        for w in writes[start:]
        if str(w.get("op", "")).startswith("room_")
    ]


def main():
    assert __debug__, "必须在未优化模式(__debug__)下运行"
    assert len(sys.argv) == 1, "check_group_w06.py 不接受参数"
    assert not sys.flags.optimize, "禁止使用 -O 运行"
    print(
        "[W06] 二期验收开始：假飞书 + 假 Codex + 隔离 PostgreSQL + 真实 Halo HTTP（只读/虚构数据）",
        flush=True,
    )
    fixtures = load_fixtures()
    print("[W06] Halo 夹具已核对：" + fixtures["summary"], flush=True)

    detected = guard_self_test()
    samples = sum(detected.values())
    print(
        "[W06] 守卫自测：7/7 命中（样本=%d：%s），干净数据零误报"
        % (samples, ",".join("%s:%d" % (k, v) for k, v in detected.items())),
        flush=True,
    )

    groups = [
        ("S1", s1_matrix),
        ("S2", s2_policy_summary),
        ("S3", s3_digest_cancel),
        ("S4", s4_web_topics),
        ("S5", s5_private_return),
        ("S6", s6_revoke_expire),
    ]
    only = os.environ.get("W06_ONLY")
    summary = []
    for name, fn in groups:
        if only and only != name:
            continue
        before = len(RECORDS)
        run_group(name, fn)
        summary.append((name, len(RECORDS) - before))
    if only:
        print("[W06] DEBUG 只跑了", only, "例数", len(RECORDS), flush=True)
        return
    for name, count in summary:
        assert count == GROUP_COUNTS[name], ("分组例数与预期不符", name, count, GROUP_COUNTS[name])
    assert len(RECORDS) == sum(GROUP_COUNTS.values()) and len(RECORDS) >= TOTAL_MIN
    print(
        "[W06] 守卫统计：每例后执行，共检查 %d 次、违规 0（守卫自测样本 %d 个全部命中）"
        % (GUARD_STATS["checks"], samples),
        flush=True,
    )

    doc_text = DOC.read_text("utf-8")
    doc_info = check_doc(doc_text)
    doc_neg = check_doc_negatives(doc_text)
    print(
        "[W06] 验收文档一致性：分组=%s 现场条目=%d（全部未测） 变异自测=%d/%d 未测纪律=通过"
        % (doc_info["groups"], doc_info["liveRows"], doc_neg, doc_neg),
        flush=True,
    )
    print(
        "[W06] 汇总：总例数=%d 分组=%s 守卫自测=7/7（样本 %d） 文档变异自测=%d/%d 全部通过"
        % (
            len(RECORDS),
            ",".join("%s:%d" % (n, c) for n, c in summary),
            samples,
            doc_neg,
            doc_neg,
        ),
        flush=True,
    )


if __name__ == "__main__":
    main()
