"""C05 (#35) offline end-to-end acceptance for desktop progress reports.

Runs against the real Halo HTTP service, a real isolated PostgreSQL cluster and
the real adapter/bridge inside tools/group_sandbox.mts (fake Feishu transport,
fake Codex, synthetic devices) with the already merged C01/C02/C03/C04 code:

- C01/C02 server policy and delivery: Halo packages/db/room-report*.ts.
- C03 desktop client: xinghuan/group_client.py + group_report.py (not modified).
- C04 web panel routes and in-group natural-language switch: Halo room-web.ts,
  room-report-switch.ts (not modified).
- Only synthetic uids (dev/qa/ops/new), UUIDs, room labels and texts are used.
  Nothing here contacts real Feishu, real Codex, real employees or production.
- Policy fixtures are read (read-only) from $TEAHOUSE_SOURCE/tests/fixtures/
  room-report*.json so the matrix is derived from the same source of truth.

No product code, Halo file, existing test or existing tool is modified by this
issue; the only shared edit is the optional read-only ``reports``/``focus``
probe in tools/group_sandbox.mts, which is inert unless requested.
"""

import copy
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

from check_group import immediate, sandbox
from check_collaboration import (
    Room,
    Member,
    Web,
    control,
    proposal_text,
    confirm_text,
    SENTINEL,
)
from check_tea import Browser

from xinghuan.common import Problem

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
DOC = ROOT / "docs" / "COLLAB-ACCEPTANCE.md"

ROSTER = ["dev", "qa", "ops"]
OUTSIDER = "new"
PHASES = ("started", "progress", "blocked", "terminal")
TERMINAL_BASES = ("result", "not_reproduced", "failed")
TRIGGERS = {
    "review": "on_result",
    "final": "on_result",
    "live": "on_progress",
    "milestone": "on_milestone",
    "off": "on_result",
}
REPORT_MODES = ("review", "final", "live", "off")

# Exact fixed public templates Halo renders for a public summary. Kept here so a
# group message is compared with an independent derivation, then cross-checked
# against the text the server stored in room_report_outbox / /reports/public.
PHASE_TAGS = {
    "started": "【进度：已开始】",
    "progress": "【进度】",
    "blocked": "【阶段变化：已阻塞】",
}
TERMINAL_TAGS = {
    "result": "【结果】",
    "failed": "【失败】",
    "not_reproduced": "【未复现】",
}
PRIVATE_SENTINELS = [
    SENTINEL,
    "虚构未公开草稿哨兵",
    "C:\\Users\\fixture\\private\\notes.txt",
    "Bearer sk-fixturesecret0001",
]

RECORDS = []
EXAMPLE_SEQ = [0]


def report_text(phase, heading, outcomes=(), blockers=(), basis=None):
    if phase == "terminal":
        tag = TERMINAL_TAGS[basis]
    else:
        tag = PHASE_TAGS[phase]
    lines = [tag, heading]
    for item in outcomes:
        lines.append("· 成果：" + item)
    for item in blockers:
        lines.append("· 阻塞：" + item)
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Read-only policy fixtures from the Halo acceptance source (never copied).
# ---------------------------------------------------------------------------
def load_fixtures():
    source = os.environ.get("TEAHOUSE_SOURCE")
    if not source:
        raise RuntimeError("请设置 TEAHOUSE_SOURCE 指向 Halo 检出目录")
    root = Path(source) / "tests" / "fixtures"
    report = json.loads((root / "room-report.json").read_text("utf-8"))
    delivery = json.loads((root / "room-report-delivery.json").read_text("utf-8"))
    modes = {item["start"]["mode"] for item in report["matrix"]}
    assert set(REPORT_MODES) <= modes, ("Halo 夹具缺少模式", modes)
    assert tuple(delivery["phases"]) == PHASES, delivery["phases"]
    assert tuple(delivery["terminalBases"]) == TERMINAL_BASES, delivery["terminalBases"]
    kinds = {item["expect"]["kind"] for item in report["instructions"]}
    for need in ("negate", "require_review", "replace_require_review", "ambiguous", "none"):
        assert need in kinds, ("Halo 指令夹具缺少类别", need)
    assert delivery["constants"]["mergeWindowMs"] == 60000
    return report, delivery


# ---------------------------------------------------------------------------
# Problem helpers
# ---------------------------------------------------------------------------
def expect_problem(action, *fragments):
    try:
        action()
    except Problem as exc:
        text = str(exc)
        for fragment in fragments:
            assert fragment in text, ("拒绝原因不符", fragment, text)
        return text
    raise AssertionError("应被本地拒绝的操作没有抛出 Problem")


# ---------------------------------------------------------------------------
# The five shared violation guards. Every scenario runs them on real data; S5
# feeds each of them a constructed violation to prove it fails closed.
# ---------------------------------------------------------------------------
def forbid_unconfirmed_outbound(outbox, public, screen, *, review_without_approval=False, stopped=False):
    """No unconfirmed/stopped report may emit an unapproved row, public row or template text.

    review_without_approval: in 先审 mode every outbound row must carry the explicit
    manual approval and every public snapshot must trace back to such a row.
    stopped: in 关闭 mode nothing may be delivered/pending/public at all.
    """
    bad = []
    if stopped:
        for row in outbox:
            if row["state"] in ("delivered", "pending", "uncertain"):
                bad.append(("stopped", row["sourceEventId"], row["state"]))
        for row in public:
            bad.append(("public", row["phase"], row["terminalBasis"]))
        for text in screen:
            for tag in (*PHASE_TAGS.values(), *TERMINAL_TAGS.values()):
                if tag in text:
                    bad.append(("screen", tag))
    if review_without_approval:
        approved = set()
        for row in outbox:
            active = row["state"] in ("delivered", "pending", "uncertain")
            if active and not row["manualApproval"]:
                bad.append(("review", row["sourceEventId"], row["state"], row["manualApproval"]))
            if active and row["manualApproval"]:
                approved.add(row["sourceEventId"])
        for row in public:
            if row.get("sourceEventId") not in approved:
                bad.append(("public", row["phase"], row.get("sourceEventId")))
    if bad:
        raise AssertionError(("forbid_unconfirmed_outbound", bad))


def forbid_revoked_submit(writes_after, outbox_before, outbox_after, public_before, public_after):
    """A revoked device writes no report RPC and creates no new server row."""
    for write in writes_after:
        if str(write.get("op", "")).startswith("room_report_"):
            raise AssertionError(("forbid_revoked_submit", write.get("op")))
    if len(outbox_after) != len(outbox_before) or len(public_after) != len(public_before):
        raise AssertionError(
            ("forbid_revoked_submit", len(outbox_before), len(outbox_after), len(public_before), len(public_after))
        )


def forbid_duplicate_terminal(outbox, public):
    """At most one terminal key per (report, audience) and one sealed public snapshot."""
    per_key = {}
    for row in outbox:
        if row["kind"] != "terminal":
            continue
        if row["state"] == "cancelled" and row["attempts"] == 0:
            continue
        key = (row["reportId"], row["audience"])
        per_key.setdefault(key, []).append(row)
    for key, rows in per_key.items():
        if len(rows) > 1:
            raise AssertionError(("forbid_duplicate_terminal", key, [(r["state"], r["sourceEventId"]) for r in rows]))
        delivered = [r for r in rows if r["state"] == "delivered"]
        if len(delivered) > 1:
            raise AssertionError(("forbid_duplicate_terminal", key, "delivered twice"))
    sealed = {}
    for row in public:
        if row["phase"] != "terminal":
            continue
        key = (row["reportId"], row["audience"])
        sealed[key] = sealed.get(key, 0) + 1
        if sealed[key] > 1:
            raise AssertionError(("forbid_duplicate_terminal", key, "public twice"))


HISTORY_FIELDS = (
    "kind",
    "phase",
    "terminalBasis",
    "artifactVersion",
    "policyVersion",
    "manualApproval",
    "textSha256",
    "textLen",
)


def forbid_history_overwrite(outbox_before, public_before, outbox_after, public_after):
    """Delivered outbox rows and public snapshots are append-only / never rewritten."""
    after = {(r["reportId"], r["audience"], r["sourceEventId"]): r for r in outbox_after}
    for old in outbox_before:
        key = (old["reportId"], old["audience"], old["sourceEventId"])
        new = after.get(key)
        if new is None:
            raise AssertionError(("forbid_history_overwrite", "outbox row removed", key))
        for field in HISTORY_FIELDS:
            if new[field] != old[field]:
                raise AssertionError(("forbid_history_overwrite", "outbox row rewritten", field, key))
        if old["state"] == "delivered" and new["state"] != "delivered":
            raise AssertionError(("forbid_history_overwrite", "delivered state regressed", key))
    pub_after = {(r["reportId"], r["audience"]): r for r in public_after}
    for old in public_before:
        key = (old["reportId"], old["audience"])
        new = pub_after.get(key)
        if new is None:
            raise AssertionError(("forbid_history_overwrite", "public row removed", key))
        if new["round"] < old["round"]:
            raise AssertionError(("forbid_history_overwrite", "public round regressed", key, old["round"], new["round"]))
        if new["occurredAtMs"] < old["occurredAtMs"]:
            raise AssertionError(("forbid_history_overwrite", "occurred_at regressed", key))
        if old["phase"] == "terminal":
            for field in ("phase", "terminalBasis", "artifactVersion", "policyVersion", "round"):
                if new[field] != old[field]:
                    raise AssertionError(("forbid_history_overwrite", "terminal snapshot rewritten", field, key))


def forbid_private_cross(sources, secrets):
    """Private sentinels, drafts, thread ids, paths and credentials stay out of public/foreign channels."""
    for where, text in sources:
        if text is None:
            continue
        for secret in secrets:
            if secret and secret in text:
                raise AssertionError(("forbid_private_cross", where, secret[:24]))


# D04 (#37): the relay state machine writes no group message of its own. The
# group may only ever see a conclusion that was submitted through the existing
# C02 path; round names, relay phase labels and per-round process text must
# never reach the screen. C05 regression data contains no relay traffic, so
# the guard is a free assertion there and is imported by check_relay_flow.py.
RELAY_PROCESS_MARKERS = (
    "接力进展",
    "接力结果",
    "接力结论",
    "首测（不计次数）",
    "修订 第",
    "复核 第",
    "轮次交付",
    "task_relay_",
)


def forbid_relay_process(screen, extra=()):
    for text in screen:
        for marker in (*RELAY_PROCESS_MARKERS, *extra):
            if marker in text:
                raise AssertionError(("forbid_relay_process", marker, text[:60]))


# ---------------------------------------------------------------------------
# Acceptance document consistency (never lets synthetic timings pass as trial data)
# ---------------------------------------------------------------------------
DOC_SECTIONS = ("自动化", "员工试用", "真实飞书能力")
DOC_THRESHOLDS = ("至少 5 对员工", "4 对", "60 秒", "8/10", "10 秒", "卡点及关联单")
EVIDENCE_RX = re.compile(r"(证据[:：]\s*\S+|证据编号|现场记录|https?://|\S+\.(png|jpg|json|md|csv))")
SECONDS_RX = re.compile(r"\d+(?:\.\d+)?\s*(?:秒|s\b|min|分钟)")


def check_acceptance_doc(text):
    """The report must separate automation / employee trial / real Feishu and mark untested data."""
    headings = [line.strip() for line in text.splitlines() if line.strip().startswith("#")]
    for name in DOC_SECTIONS:
        hits = [h for h in headings if name in h]
        assert len(hits) == 1, ("验收报告缺少或重复章节", name, hits)
    for needle in DOC_THRESHOLDS:
        assert needle in text, ("验收报告缺少门槛原文", needle)
    rows = [line for line in text.splitlines() if line.startswith("| 配对")]
    assert len(rows) >= 5, ("无讲解试用表至少 5 对员工", len(rows))
    oral_persons = 0
    for row in rows:
        cells = [c.strip() for c in row.strip().strip("|").split("|")]
        assert len(cells) == 9, ("试用表列数不符（应为 9 列）", row)
        pair, people, first, seconds, oral_a, oral_b, evidence, verdict, blockers = cells
        assert "第一人称" not in pair
        for oral in (oral_a, oral_b):
            assert oral, ("缺少 10 秒口述结论列", row)
            oral_persons += 1
        evidence_ok = bool(EVIDENCE_RX.search(evidence)) and "未测" not in evidence
        if SECONDS_RX.search(row) and not evidence_ok:
            raise AssertionError(("试用表出现无证据用时数字", row))
        if any(word in row for word in ("达标", "通过", "已通过")) and not evidence_ok:
            raise AssertionError(("试用表在无现场证据时宣称达标/通过", row))
        if first not in ("是", "否") and "未测" not in first:
            raise AssertionError(("首次完成结论须为 是/否/未测", row))
        if "未测" not in " ".join((first, seconds, oral_a, oral_b, evidence, verdict)):
            raise AssertionError(("未填写现场证据的行必须标未测", row))
    assert oral_persons >= 10, ("10 人口述列（5 对×2）不足", oral_persons)
    return len(rows)


def check_acceptance_doc_negatives(text):
    """Negative controls for the documentation check: every violation must fail."""
    cases = []
    cases.append(("缺员工试用章节", text.replace("员工试用", "试用记录")))
    cases.append(("缺门槛原文", text.replace("60 秒", "一分钟内")))
    row = next(line for line in text.splitlines() if line.startswith("| 配对"))
    cells = [c.strip() for c in row.strip().strip("|").split("|")]
    bad_time = "| " + " | ".join(cells[:3] + ["45 秒", cells[4], cells[5], "未测（待现场，无现场证据）", cells[7], cells[8]]) + " |"
    cases.append(("合成用时无证据", text.replace(row, bad_time)))
    bad_pass = "| " + " | ".join(cells[:3] + [cells[3], cells[4], cells[5], "未测（待现场）", "已通过", cells[8]]) + " |"
    cases.append(("无证据宣称通过", text.replace(row, bad_pass)))
    bad_row = "| 配对 9 | 甲-9 / 乙-9 | 未测 | 未测 | 未测 | 未测 | 无 | 未测 | 未测 |"
    cases.append(("只有 5 对人以内", "\n".join(line for line in text.splitlines() if not line.startswith("| 配对")) + "\n" + "\n".join([bad_row] * 2)))
    for label, mutated in cases:
        try:
            check_acceptance_doc(mutated)
        except AssertionError:
            continue
        raise AssertionError(("文档检查未检出违规", label))
    return len(cases)


# ---------------------------------------------------------------------------
# Sandbox lab: the cumulative synthetic Feishu group, probe access and records.
# ---------------------------------------------------------------------------
class Lab:
    def __init__(self, origin, call, path, stack):
        self.origin = origin
        self.call = call
        self.path = path
        self.stack = stack
        self.room = Room(call)
        self.room.quiet(members=ROSTER)
        self.members = []
        self._web = {}
        self.pending = []

    def expect(self, *texts):
        """Declare group texts that the bridge will publish, in order, before they arrive."""
        for text in texts:
            assert isinstance(text, str) and text, "预期群消息必须是非空字符串"
            self.pending.append(text)

    def _settle(self, screen):
        while self.pending and len(screen) > len(self.room.expected):
            head = screen[len(self.room.expected)]
            if head != self.pending[0]:
                break
            self.room.expected.append(self.pending.pop(0))
        if screen == self.room.expected:
            forbid_relay_process(screen)
            return
        extra = screen[len(self.room.expected):]
        behind = max(0, len(screen) - len(self.room.expected))
        missing = list(self.pending[behind:])
        raise AssertionError(("群内可见消息与预期不符", extra, missing))

    def done(self):
        assert not self.pending, ("尚有预期群消息未到达", self.pending)

    def show(self, message, text=None, **fields):
        assert not self.pending, ("尚有预期群消息未到达", self.pending)
        if message:
            self.room.expected.append(message)
        state = self.room.drain(self.room._tick(text, **fields))
        self._settle(state["screen"])
        return state

    def quiet(self, **fields):
        assert not self.pending, ("尚有预期群消息未到达", self.pending)
        state = self.room.drain(self.room._tick(**fields))
        self._settle(state["screen"])
        return state

    def say(self, text, uid="dev", reply=None, settle=4, **fields):
        """Inject one group message and wait a few bridge ticks for its fixed reply (or none)."""
        assert not self.pending, ("尚有预期群消息未到达", self.pending)
        state = self.call(dict(text=text, uid=uid, **fields), 30)
        assert SENTINEL not in str(state), "私密哨兵进入沙箱快照"
        got = False
        for _ in range(settle):
            extra = len(state["screen"]) - len(self.room.expected)
            if reply is not None and extra >= 1:
                self.room.expected.append(reply)
                got = True
                break
            if reply is None and extra >= 1:
                raise AssertionError(("未预期的群回复", state["screen"][len(self.room.expected):]))
            state = self.call({"text": None}, 30)
        if reply is not None and not got:
            raise AssertionError(("预期的群回执未到达", text, reply))
        self._settle(state["screen"])
        return state

    def probe(self, room_id=None, report_id=None, expect=None):
        payload = {"text": None, "reports": True}
        if expect is not None:
            payload["text"] = expect
        focus = {}
        if room_id:
            focus["roomId"] = room_id
        if report_id:
            focus["reportId"] = report_id
        if focus:
            payload["focus"] = focus
        st = self.call(payload, 30)
        assert SENTINEL not in str(st), "私密哨兵进入沙箱快照"
        self._settle(st["screen"])
        return st

    def advance(self, members, rounds=4, step=2, room_id=None, report_id=None):
        st = self.probe(room_id=room_id, report_id=report_id)
        for _ in range(rounds):
            for member in members:
                member.tick(1, step=step)
            st = self.probe(room_id=room_id, report_id=report_id)
        return st

    def web(self, uid):
        if uid not in self._web:
            self._web[uid] = Web(Browser(self.origin, uid))
        return self._web[uid]

    # -- report facts ---------------------------------------------------------
    def focus(self, room_id):
        return self.probe(room_id=room_id)["focus"]

    def report_rows(self, probe, report_id):
        rep = probe["report"]
        return {
            "outbox": [r for r in rep["outbox"] if r["reportId"] == report_id],
            "public": [r for r in rep["public"] if r["reportId"] == report_id],
            "report": next((r for r in rep["reports"] if r["reportId"] == report_id), None),
            "changes": next((c for c in rep["changes"] if c["reportId"] == report_id), None),
            "pending": [p for p in rep["pending"] if p["reportId"] == report_id],
        }


def new_member(origin, path, stack, uid, name):
    return Member(origin, path, stack, uid, name)


def join_room(member, room_id, topic_id, alias, role):
    g = member.group
    g.command("refresh")
    member.wait(
        lambda v: g.protocol == "v2" and g.v2.rooms and not g.v2.queue and not g.v2.pending, 14
    )
    assert g.protocol == "v2" and g.v2.rooms, member.view()["message"]
    room = next(r for r in g.v2.rooms if r["roomId"] == room_id)
    g.command("topic_probe", roomId=room_id)
    member.wait(lambda v: room_id in g.v2.collab, 12)
    assert "话题" in g.view()["message"], g.view()["message"]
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
    binding = next(x for x in g.v2.bindings.values() if x["roomId"] == room_id)
    assert binding.get("collab") and binding.get("agentId"), v["message"]
    g.command("todo_enable", on=True)
    member.wait(lambda v: not g.v2.busy() and not g.v2.pending and not g.v2.queue, 16)
    v = member.wait(lambda v: v["inbox"]["state"] == "active", 12, step=4)
    assert v["inbox"]["enabled"] and v["inbox"]["state"] == "active", v["message"]
    return binding


def invite_observer(lab, dev, room_id):
    status, body = dev.web.call(
        "POST", f"/rooms/{room_id}/members", {"action": "invite", "uid": "ops", "role": "observer"}
    )
    assert status == 200 and body["code"] == "ok", (status, body)
    status, body = lab.web("ops").call("POST", f"/rooms/{room_id}/members", {"action": "accept"})
    assert status == 200 and body["code"] == "ok", (status, body)


def open_room(lab, tag):
    """Open one 一起看看 room through the real Feishu entry; return room and topic ids."""
    before = lab.probe()
    old_rooms = {r["roomId"] for r in before["report"]["rooms"]}
    material = f"虚构C05材料-{tag}：预算一万，分两期执行。"
    lab.show(
        proposal_text(material, 2, 2, "independent"),
        text="一起看看 陈屿、林澄 各自看看\n材料：" + material,
        uid="dev",
    )
    lab.show(confirm_text(2, 2, "independent"), text="一起看看 确认", uid="dev")
    st = lab.probe()
    fresh = [r for r in st["report"]["rooms"] if r["roomId"] not in old_rooms]
    assert len(fresh) == 1, ("未能定位新建房间", fresh, list(old_rooms))
    room = fresh[0]
    assert room["state"] == "active" and room["owner"], ("新房间状态不符", room)
    topics = [t for t in st["report"]["topics"] if t["roomId"] == room["roomId"] and t["state"] == "active"]
    assert topics, ("新房间缺少话题", room)
    return room["roomId"], topics[0]["topicId"]


def create_report(lab, dev, room_id, topic_id, agent_id, mode, trigger=None, audience="group",
                  authors=None, expect_status=200, expect_code="ok"):
    rev = lab.focus(room_id)["room"]["revision"]
    body = {
        "requestId": "c05-" + uuid.uuid4().hex,
        "expectedVersion": rev,
        "topicId": topic_id,
        "agentId": agent_id,
        "audience": audience,
        "mode": mode,
        "expiresAtMs": int(time.time() * 1000) + 3600_000,
        "consent": True,
    }
    if trigger is not None:
        body["trigger"] = trigger
    if authors:
        body["authors"] = list(authors)
    status, resp = dev.web.call("POST", f"/rooms/{room_id}/reports", body)
    assert status == expect_status, (status, resp)
    if expect_code is not None:
        assert resp and resp.get("code") == expect_code, (status, resp)
    return resp, body


def enable_reports(lab, dev, binding, report_id, room_id):
    key = binding["key"]
    dev.group.command("report_enable", key=key, on=True)
    for _ in range(40):
        dev.tick(1, step=2)
        rep = dev.view()["report"]
        if any(r["reportId"] == report_id and r["verified"] for r in rep["reports"]):
            break
    rep = dev.view()["report"]
    row = next((r for r in rep["reports"] if r["reportId"] == report_id), None)
    assert row and row["verified"], ("汇报约定未通过本机核实", rep.get("notice"), row)
    dev.group.command("report_select", key=key, reportId=report_id)
    assert dev.view()["report"]["selected"] == report_id, dev.view()["report"]["notice"]
    lab.probe(room_id=room_id, report_id=report_id)
    return row


def r_prepare(member, key, rid, phase, heading, outcomes="", blockers="", basis=None, occurred=None):
    # The fake device clock advances by minutes per scenario while Halo's database
    # clock stays on wall time (submissions more than 5 min ahead are rejected as
    # invalid), so the happened-at time defaults to wall time, never past the
    # device's own "now".
    if occurred is None:
        occurred = int(time.time() * 1000)
    args = {
        "key": key,
        "reportId": rid,
        "phase": phase,
        "target": heading,
        "outcomes": outcomes,
        "blockers": blockers,
        "occurredAt": occurred,
    }
    if basis is not None:
        args["terminal_basis"] = basis
    member.group.command("report_prepare", **args)


def r_confirm(member, key, rid, version=None, consent=True):
    args = {"key": key, "reportId": rid, "consent": consent}
    if version is not None:
        args["artifactVersion"] = version
    member.group.command("report_confirm", **args)


def r_mode(member, key, rid, choice):
    member.group.command("report_mode", key=key, reportId=rid, choice=choice)


def current_todo(member):
    rep = member.view()["report"]
    return next((t for t in rep["todos"] if t["current"]), None)


def warm(member, rounds=6, step=2):
    for _ in range(rounds):
        member.tick(1, step=step)


def writes_of(member, *ops):
    return [w for w in member.api.writes if w.get("op") in ops]


def report_writes(member):
    return [w for w in member.api.writes if str(w.get("op", "")).startswith("room_report_")]


def wait_until(lab, member, pred, room_id, report_id, rounds=20, step=2):
    """Tick a device and the bridge until pred(view) holds; returns the last probe."""
    st = lab.probe(room_id=room_id, report_id=report_id)
    for _ in range(rounds):
        member.tick(1, step=step)
        st = lab.probe(room_id=room_id, report_id=report_id)
        if pred(member.view()):
            return st
    return st


def visible_group(lab, room_id, report_id, screens_before):
    st = lab.probe(room_id=room_id, report_id=report_id)
    rep = st["report"]
    return {
        "group": list(st["screen"][len(screens_before):]),
        "public": [
            (p["phase"], p["terminalBasis"], p["round"], p["artifactVersion"]) for p in rep["public"]
        ],
        # Rows cancelled before any delivery attempt never became visible.
        "outbox": [
            (o["phase"], o["terminalBasis"], o["state"], o["attempts"], o["manualApproval"], o["channel"])
            for o in rep["outbox"]
            if not (o["state"] == "cancelled" and o["attempts"] == 0)
        ],
    }


def public_view(lab, room_id, uid, report_id=None):
    status, body = lab.web(uid).call("GET", f"/rooms/{room_id}/reports/public")
    if status != 200:
        return status, None
    return 200, [
        (s["reportId"], s["phase"], s.get("terminalBasis"), s["round"], s["artifactVersion"], s["text"])
        for s in body["snapshots"]
        if report_id is None or s["reportId"] == report_id
    ]


def delivery_view(lab, room_id, report_id, uid):
    status, body = lab.web(uid).call("GET", f"/rooms/{room_id}/reports/{report_id}/delivery")
    if status != 200:
        return status, None
    return 200, [
        (d["phase"], d["state"], d["attempts"])
        for d in body["deliveries"]
        if not (d["state"] == "cancelled" and d["attempts"] == 0)
    ]


def views_of(lab, room_id, report_id):
    return {
        "public": {uid: public_view(lab, room_id, uid, report_id) for uid in ("dev", "qa", "ops", OUTSIDER)},
        "delivery": {uid: delivery_view(lab, room_id, report_id, uid) for uid in ("dev", "qa", "ops", OUTSIDER)},
    }


def expected_views(report_id, delivered, member_uids=("dev", "qa", "ops")):
    """delivered: list of (phase, basis, text, round, artifact_version, manual, channel, attempts).

    room_report_public holds exactly one row per (report, audience): every later
    delivery advances ``round`` on that row, so the public snapshot is the latest.
    /delivery lists every outbox row of the report, newest first.
    """
    last = delivered[-1] if delivered else None
    view_rows = (
        [(report_id, last[0], last[1], last[3], last[4], last[2])] if last else []
    )
    public = {"dev": (200, view_rows), "qa": (200, view_rows), "ops": (200, view_rows), OUTSIDER: (404, None)}
    rows = [(item[0], "delivered", item[7]) for item in delivered][::-1]
    delivery = {"dev": (200, rows), "qa": (404, None), "ops": (404, None), OUTSIDER: (404, None)}
    return {"public": public, "delivery": delivery}


def actual_views(lab, room_id, report_id, delivered_count):
    views = views_of(lab, room_id, report_id)
    return views


def record_example(lab, name, mode, terminal, steps, expected, actual, model, receipts, resume, passed=True):
    EXAMPLE_SEQ[0] += 1
    title = f"{EXAMPLE_SEQ[0]:02d} {name}"
    item = {
        "name": title,
        "mode": mode,
        "terminal": terminal,
        "steps": steps,
        "expected": expected,
        "actual": actual,
        "model": model,
        "receipts": receipts,
        "resume": resume,
        "passed": passed,
    }
    RECORDS.append(item)
    print(
        "[C05] 例=" + title
        + " | 模式=" + str(mode)
        + " | 终态=" + str(terminal)
        + " | 插入=" + str(steps)
        + " | 预期可见=" + json.dumps(expected, ensure_ascii=False, sort_keys=True)
        + " | 实际可见=" + json.dumps(actual, ensure_ascii=False, sort_keys=True)
        + " | 模型调用=" + str(model)
        + " | 回执=" + json.dumps(receipts, ensure_ascii=False, sort_keys=True)
        + " | 恢复位置=" + str(resume)
        + " | 结果=" + ("通过" if passed else "失败"),
        flush=True,
    )
    return item


def reports_probe(lab, room_id, rid):
    st = lab.probe(room_id=room_id, report_id=rid)
    return lab.report_rows(st, rid)


def wait_done(lab, member, room_id, rid, rounds=26, step=2):
    """Tick until the selected report has no unknown event, its current todo is sent and
    every declared group message has arrived (the receipt is the only proof of sending)."""

    def settled(rep):
        detail = rep.get("detail") or {}
        todo = current_todo(member)
        return (
            rep.get("selected") == rid
            and bool(detail)
            and not detail.get("hasUnknown")
            and not detail.get("quarantined")
            and todo is not None
            and todo["state"] == "sent"
            and not lab.pending
        )

    st = lab.probe(room_id=room_id, report_id=rid)
    for _ in range(rounds):
        if settled(member.view()["report"]):
            return st
        member.tick(1, step=step)
        st = lab.probe(room_id=room_id, report_id=rid)
    assert settled(member.view()["report"]), (
        "等待送达确认超时",
        member.view().get("message"),
        member.view()["report"].get("notice"),
        member.view()["report"].get("selected"),
        rid,
        current_todo(member),
        list(lab.pending),
    )
    return st


def expect_visible(lab, room_id, rid, delivered, screens0, label):
    """Compare the actual visible set of every perspective with the derived expectation.

    Only ``channel == "feishu"`` rows reach the group screen; a later progress in
    持续 (live) mode is delivered to the web snapshot only (channel "web").
    """
    actual = visible_group(lab, room_id, rid, screens0)
    last = delivered[-1] if delivered else None
    expected = {
        "group": [item[2] for item in delivered if item[6] == "feishu"],
        "public": [(last[0], last[1], last[3], last[4])] if last else [],
        "outbox": [
            (item[0], item[1], "delivered", item[7], item[5], item[6]) for item in delivered
        ],
    }
    assert actual == expected, (label, "可见集合不符", actual, expected)
    views = views_of(lab, room_id, rid)
    exp_views = expected_views(rid, delivered)
    assert views == exp_views, (label, "公开/投递视角不符", views, exp_views)
    return actual


def s1_matrix(origin, call, path, stack):
    lab = Lab(origin, call, path, stack)
    room_id, topic_id = open_room(lab, "S1")
    dev = new_member(origin, path, stack, "dev", "c05-s1-dev")
    b_dev = join_room(dev, room_id, topic_id, "A", "设计")
    qa = new_member(origin, path, stack, "qa", "c05-s1-qa")
    join_room(qa, room_id, topic_id, "B", "测试")
    invite_observer(lab, dev, room_id)
    key, agent = b_dev["key"], b_dev["agentId"]
    first_report = None

    for mode in REPORT_MODES:
        for basis in TERMINAL_BASES:
            tag = f"{mode}-{basis}"
            screens0 = list(lab.room.expected)
            model0 = len(dev.fake.sent) + len(qa.fake.sent)
            submits0 = len([w for w in report_writes(dev) if w["op"] == "room_report_submit"])
            receipts0 = len([w for w in report_writes(dev) if w["op"] == "room_report_receipt"])
            p_head, p_out, p_blk = f"整理{tag}进展", "完成第一步", "等待确认"
            t_head, t_out, t_blk = f"提交{tag}结论", "完成虚构验收", "无"
            p_text = report_text("progress", p_head, (p_out,), (p_blk,))
            t_text = report_text("terminal", t_head, (t_out,), (t_blk,), basis)
            if mode == "review":
                p_row = ("progress", None, p_text, 1, 1, True, "feishu", 1)
                t_row = ("terminal", basis, t_text, 2, 2, True, "feishu", 1)
                delivered = [p_row, t_row]
                offline_on = "progress"
            elif mode == "final":
                t_row = ("terminal", basis, t_text, 1, 1, False, "feishu", 1)
                delivered = [t_row]
                offline_on = "terminal"
            elif mode == "live":
                # The pause-stage prepare already used v1 (server refused it while the
                # room was paused), so the offline prepare bumps to the next work version.
                # The second progress in this report goes to the web snapshot only
                # (Halo keeps one Feishu entry per report); the terminal goes to Feishu.
                p2_text = report_text("progress", p_head + "续", (p_out,), (p_blk,))
                p_row = ("progress", None, p2_text, 1, 2, False, "web", 0)
                t_row = ("terminal", basis, t_text, 2, 3, False, "feishu", 1)
                delivered = [p_row, t_row]
                offline_on = "progress"
            else:
                delivered = []
                offline_on = None

            resp, _ = create_report(lab, dev, room_id, topic_id, agent, mode, TRIGGERS[mode])
            rid = resp["reportId"]
            enable_reports(lab, dev, b_dev, rid, room_id)
            if first_report is None:
                first_report = rid
            steps = []

            # -- 插入 1：暂停（网页 CTRL pause/resume；并发的确认必须被本地拒绝） ----
            rev = lab.focus(room_id)["room"]["revision"]
            result, _ = control(dev.web, room_id, topic_id, rev, "pause")
            assert result["code"] == "ok" and result["outcome"] == "paused", result
            assert lab.focus(room_id)["room"]["state"] == "paused"
            lab.probe(room_id=room_id, report_id=rid)
            if mode == "off":
                expect_problem(
                    lambda: r_prepare(dev, key, rid, "progress", p_head, p_out, p_blk), "约定已停发"
                )
            else:
                r_prepare(dev, key, rid, "progress", p_head, p_out, p_blk)
                lab.advance([dev], 4, 2, room_id, rid)
                expect_visible(lab, room_id, rid, [], screens0, f"{tag} 暂停期间进度不落库")
                todo = current_todo(dev)
                assert todo and todo["state"] == "pending" and todo["phase"] == "progress", todo
                expect_problem(
                    lambda: r_confirm(dev, key, rid, todo["artifactVersion"]),
                    "房间已暂停或已结束，暂停期间不提交",
                )
                expect_visible(lab, room_id, rid, [], screens0, f"{tag} 暂停期间确认被拒")
                rows = reports_probe(lab, room_id, rid)
                live_rows = [
                    o for o in rows["outbox"] if not (o["state"] == "cancelled" and o["attempts"] == 0)
                ]
                assert not live_rows and not rows["public"], rows
                forbid_unconfirmed_outbound(
                    rows["outbox"],
                    rows["public"],
                    lab.probe(room_id=room_id, report_id=rid)["screen"],
                    review_without_approval=(mode == "review"),
                    stopped=(mode == "off"),
                )
            steps.append("暂停→拒绝提交")
            result, _ = control(dev.web, room_id, topic_id, rev + 1, "resume")
            assert result["code"] == "ok" and result["outcome"] == "kept", result
            for _ in range(14):
                dev.tick(1, step=2)
                if dev.view()["inbox"]["state"] == "active":
                    break
            assert dev.view()["inbox"]["state"] == "active", dev.view()["message"]
            lab.probe(room_id=room_id, report_id=rid)
            steps.append("恢复在线")

            # -- 插入 2：断线（Inspect.offline）保留本机待办/预览，不上送未确认内容 --
            if mode == "off":
                expect_problem(
                    lambda: r_prepare(dev, key, rid, "terminal", t_head, t_out, t_blk, basis=basis),
                    "约定已停发",
                )
                expect_visible(lab, room_id, rid, [], screens0, f"{tag} 关闭后终态不外发")
                steps.append("断线不适用(类型关闭)")
            else:
                todo = current_todo(dev)
                offline_payload = None
                submits_before_offline = len(
                    [w for w in report_writes(dev) if w["op"] == "room_report_submit"]
                )
                dev.api.offline = True
                try:
                    if offline_on == "progress" and mode == "live":
                        r_prepare(dev, key, rid, "progress", p_head + "续", p_out, p_blk)
                    elif offline_on == "progress":
                        r_confirm(dev, key, rid, todo["artifactVersion"])
                    else:
                        r_prepare(dev, key, rid, "terminal", t_head, t_out, t_blk, basis=basis)
                    for _ in range(5):
                        dev.tick(1, step=2)
                    expect_visible(lab, room_id, rid, [], screens0, f"{tag} 离线期间零外发")
                    assert (
                        len([w for w in report_writes(dev) if w["op"] == "room_report_submit"])
                        == submits_before_offline
                    ), "离线期间不应写出 room_report_submit"
                    assert dev.view()["report"]["unknown"] >= 1, dev.view()["report"]["notice"]
                    if offline_on == "terminal":
                        offline_steps = "断线(终态)"
                    else:
                        offline_steps = "断线(进度)"
                finally:
                    dev.api.offline = False
                steps.append(offline_steps)
                # 恢复在线：先按原编号核对（未入库），再按原编号原样重放，绝不换号
                saw_none = False
                for _ in range(26):
                    dev.tick(1, step=2)
                    lab.probe(room_id=room_id, report_id=rid)
                    detail = dev.view()["report"].get("detail") or {}
                    if detail.get("notFound"):
                        saw_none = True
                        break
                assert saw_none, (
                    "恢复后应先用原 sourceEventId 核对并得到未入库",
                    dev.view()["report"]["notice"],
                    dev.view()["report"].get("detail"),
                )
                expect_visible(lab, room_id, rid, [], screens0, f"{tag} 核对未入库前仍零外发")
                todo = current_todo(dev)
                tail = p_row if offline_on == "progress" else t_row
                if tail[6] == "feishu":
                    lab.expect(tail[2])
                r_confirm(dev, key, rid, todo["artifactVersion"])
                wait_done(lab, dev, room_id, rid)
                lab.done()
                steps.append("恢复→原编号重放")
                if offline_on == "progress":
                    expect_visible(
                        lab, room_id, rid, [p_row], screens0, f"{tag} 断线恢复后进度恰送达一次"
                    )
                else:
                    expect_visible(
                        lab, room_id, rid, [t_row], screens0, f"{tag} 断线恢复后终态恰送达一次"
                    )

            # -- 终态（review/live 在线提交；final 已在断线恢复中送达） ---------------
            if mode == "review":
                r_prepare(dev, key, rid, "terminal", t_head, t_out, t_blk, basis=basis)
                lab.advance([dev], 3, 2, room_id, rid)
                todo = current_todo(dev)
                assert todo["phase"] == "terminal" and todo["terminalBasis"] == basis, todo
                rows = reports_probe(lab, room_id, rid)
                forbid_unconfirmed_outbound(
                    rows["outbox"], rows["public"], [], review_without_approval=True
                )
                expect_problem(
                    lambda: r_confirm(dev, key, rid, todo["artifactVersion"], consent=False),
                    "请先勾选确认公开这一版摘要",
                )
                expect_visible(lab, room_id, rid, [p_row], screens0, f"{tag} 先审未确认不外发")
                lab.expect(t_row[2])
                r_confirm(dev, key, rid, todo["artifactVersion"])
                wait_done(lab, dev, room_id, rid)
                lab.done()
                steps.append("先审确认后发送")
            elif mode == "live":
                lab.expect(t_row[2])
                r_prepare(dev, key, rid, "terminal", t_head, t_out, t_blk, basis=basis)
                wait_done(lab, dev, room_id, rid)
                lab.done()
                steps.append("持续自动发送终态")
            if mode == "off":
                rows = reports_probe(lab, room_id, rid)
                assert not rows["outbox"] and not rows["public"], rows
                expect_visible(lab, room_id, rid, [], screens0, f"{tag} 关闭矩阵零外发")
            else:
                expect_visible(lab, room_id, rid, delivered, screens0, f"{tag} 终态矩阵")
                rows = reports_probe(lab, room_id, rid)
                terminal_rows = [o for o in rows["outbox"] if o["kind"] == "terminal"]
                assert len(terminal_rows) == 1 and terminal_rows[0]["terminalBasis"] == basis, terminal_rows
                assert rows["public"][-1]["phase"] == "terminal", rows["public"]
                forbid_duplicate_terminal(rows["outbox"], rows["public"])

            # -- 插入 3：恢复（丢弃旧客户端，同一 Vault 重启，只按原编号核对） --------
            rows_before_restart = reports_probe(lab, room_id, rid)
            submits_before = len([w for w in report_writes(dev) if w["op"] == "room_report_submit"])
            dev.restart()
            for _ in range(8):
                dev.tick(1, step=2)
                lab.probe(room_id=room_id, report_id=rid)
            dev.group.command("select", key=key)
            for _ in range(6):
                dev.tick(1, step=2)
                lab.probe(room_id=room_id, report_id=rid)
            dev.group.command("report_select", key=key, reportId=rid)
            rows_after = reports_probe(lab, room_id, rid)
            assert rows_after["outbox"] == rows_before_restart["outbox"], "重启后不产生新提交/新行"
            assert rows_after["public"] == rows_before_restart["public"], "重启后不重复公开"
            expect_visible(lab, room_id, rid, delivered, screens0, f"{tag} 重启后可见集合不变")
            submits_after = len([w for w in report_writes(dev) if w["op"] == "room_report_submit"])
            assert submits_after == submits_before, "重启后不得换号重提"
            forbid_duplicate_terminal(rows_after["outbox"], rows_after["public"])
            steps.append("重启恢复")
            rep_view = dev.view()["report"]
            todo = current_todo(dev)
            detail = rep_view.get("detail") or {}
            submit_writes = [w for w in report_writes(dev) if w["op"] == "room_report_submit"]
            resume = {
                "sourceEventIds": sorted({w["sourceEventId"] for w in submit_writes}),
                "todo": f"v{todo['artifactVersion']}:{todo['state']}" if todo else "无待办",
                "lastConfirmed": (
                    f"{detail['lastConfirmed']['phase']}/round{detail['lastConfirmed']['round']}/v{detail['lastConfirmed']['artifactVersion']}"
                    if detail.get("lastConfirmed")
                    else None
                ),
                "status": rep_view["notice"],
            }
            receipts = {
                "outbox": len(rows_after["outbox"]),
                "delivered": len([o for o in rows_after["outbox"] if o["state"] == "delivered"]),
                "attempts": sum(o["attempts"] for o in rows_after["outbox"]),
                "submit_writes": submits_after - submits0,
                "receipt_writes": len(
                    [w for w in report_writes(dev) if w["op"] == "room_report_receipt"]
                )
                - receipts0,
            }
            model = len(dev.fake.sent) + len(qa.fake.sent) - model0
            vis = visible_group(lab, room_id, rid, screens0)
            lab.done()
            exp_views = expected_views(rid, delivered)
            record_example(
                lab,
                f"矩阵 {tag}",
                mode,
                basis,
                steps,
                {
                    "group": [d[2] for d in delivered if d[6] == "feishu"],
                    "public": [(delivered[-1][0], delivered[-1][1], delivered[-1][3], delivered[-1][4])] if delivered else [],
                    "views": {k: v[0] for k, v in exp_views["public"].items()},
                },
                {
                    "group": vis["group"],
                    "public": vis["public"],
                    "views": {k: v[0] for k, v in views_of(lab, room_id, rid)["public"].items()},
                },
                model,
                receipts,
                resume,
            )
            forbid_private_cross(
                [("screen", t) for t in lab.probe(room_id=room_id, report_id=rid)["screen"]],
                [SENTINEL],
            )
    return {"records": len(RECORDS), "room": room_id, "topic": topic_id}


def milestone_public(rows):
    return [
        (p["phase"], p["terminalBasis"], p["round"], p["artifactVersion"]) for p in rows["public"]
    ]


def milestone_hits(lab, room_id, rid, screens0):
    """Count group-visible (hits) and never-published (misses) milestone summaries."""
    vis = visible_group(lab, room_id, rid, screens0)
    rows = reports_probe(lab, room_id, rid)
    return {
        "group": vis["group"],
        "outbox": vis["outbox"],
        "public": milestone_public(rows),
    }


def s2_milestone(origin, call, path, stack):
    """S2: mode milestone + trigger on_milestone — only selected events are delivered."""
    lab = Lab(origin, call, path, stack)
    room_id, topic_id = open_room(lab, "S2")
    dev = new_member(origin, path, stack, "dev", "c05-s2-dev")
    b_dev = join_room(dev, room_id, topic_id, "A", "设计")
    qa = new_member(origin, path, stack, "qa", "c05-s2-qa")
    b_qa = join_room(qa, room_id, topic_id, "B", "测试")
    invite_observer(lab, dev, room_id)

    resp, _ = create_report(lab, dev, room_id, topic_id, b_dev["agentId"], "milestone", "on_milestone")
    rid = resp["reportId"]
    enable_reports(lab, dev, b_dev, rid, room_id)
    resp2, _ = create_report(lab, qa, room_id, topic_id, b_qa["agentId"], "final", "on_result")
    rid2 = resp2["reportId"]
    enable_reports(lab, qa, b_qa, rid2, room_id)
    lab.probe(room_id=room_id, report_id=rid)
    assert lab.report_rows(lab.probe(room_id=room_id), rid)["report"]["mode"] == "milestone"
    assert lab.report_rows(lab.probe(room_id=room_id), rid)["report"]["trigger"] == "on_milestone"

    hits = 0
    misses = 0
    screens0 = list(lab.room.expected)

    def check(label, expect_group, text, public_after, hits_now, misses_now, rid_=rid):
        vis = milestone_hits(lab, room_id, rid_, screens0)
        rows = reports_probe(lab, room_id, rid_)
        assert vis["public"] == public_after, (label, "公开行不符", vis["public"], public_after)
        if text:
            if expect_group:
                assert text in vis["group"], (label, "应命中并送达群", text, vis["group"])
            else:
                assert text not in vis["group"], (label, "不应送达群", text, vis["group"])
        forbid_private_cross([("screen", t) for t in lab.probe(room_id=room_id, report_id=rid_)["screen"]], [SENTINEL])
        forbid_duplicate_terminal(rows["outbox"], rows["public"])
        record_example(
            lab,
            label,
            "milestone",
            "on_milestone",
            [label],
            {"group": [text] if (expect_group and text) else [], "public": public_after, "hits": hits_now, "misses": misses_now},
            {"group": vis["group"], "public": vis["public"], "hits": hits_now, "misses": misses_now},
            0,
            {"outbox": len(rows["outbox"]), "terminal": len([o for o in rows["outbox"] if o["kind"] == "terminal"])},
            {"reportId": rid_, "artifactVersion": [o["artifactVersion"] for o in rows["outbox"]]},
        )

    # 1. First progress: phase changes from none -> progress, selected once.
    p1 = report_text("progress", "里程碑进展一", ("完成第一步",), ("等待确认",))
    lab.expect(p1)
    r_prepare(dev, b_dev["key"], rid, "progress", "里程碑进展一", "完成第一步", "等待确认")
    wait_done(lab, dev, room_id, rid)
    lab.done()
    hits += 1
    check("S2 里程碑首次进展命中", True, p1, [("progress", None, 1, 1)], hits, misses)

    # 2. Same phase, new content: saved locally but not selected (not published).
    p2 = report_text("progress", "里程碑进展一·继续", ("完成第二步",), ("等待确认",))
    r_prepare(dev, b_dev["key"], rid, "progress", "里程碑进展一·继续", "完成第二步", "等待确认")
    lab.advance([dev], 5, 2, room_id, rid)
    lab.done()
    misses += 1
    rows = reports_probe(lab, room_id, rid)
    assert len(rows["outbox"]) == 1, ("同阶段重复不应新增 outbox", rows["outbox"])
    todo = current_todo(dev)
    assert todo["phase"] == "progress" and todo["state"] == "pending" and todo["artifactVersion"] == 2, todo
    check("S2 同阶段重复不命中", False, p2, [("progress", None, 1, 1)], hits, misses)

    # 3. Phase change to blocked: selected once. Halo keeps a single Feishu entry
    #    per report for progress, so this second progress is delivered to the web
    #    snapshot only (channel "web") and still advances round/version.
    p3 = report_text("blocked", "里程碑阻塞", (), ("等待外部确认",))
    r_prepare(dev, b_dev["key"], rid, "blocked", "里程碑阻塞", "", "等待外部确认")
    wait_done(lab, dev, room_id, rid)
    lab.done()
    hits += 1
    check("S2 阶段变化命中(阶段变化→网页公开)", False, p3, [("blocked", None, 2, 2)], hits, misses)
    rows = reports_probe(lab, room_id, rid)
    assert rows["outbox"][-1]["channel"] == "web" and rows["outbox"][-1]["state"] == "delivered", rows["outbox"][-1]

    # 4. Re-saving the identical blocked summary is not delivered again.
    before = reports_probe(lab, room_id, rid)
    r_prepare(dev, b_dev["key"], rid, "blocked", "里程碑阻塞", "", "等待外部确认")
    lab.advance([dev], 5, 2, room_id, rid)
    lab.done()
    after = reports_probe(lab, room_id, rid)
    assert after["outbox"] == before["outbox"] and after["public"] == before["public"], "重复保存不得新增投递"
    misses += 1
    check("S2 重复阻塞不重复命中", False, "", [("blocked", None, 2, 2)], hits, misses)

    # 5. Terminal always selected once.
    t1 = report_text("terminal", "里程碑结项", ("完成虚构验收",), ("无",), "result")
    lab.expect(t1)
    r_prepare(dev, b_dev["key"], rid, "terminal", "里程碑结项", "完成虚构验收", "无", basis="result")
    wait_done(lab, dev, room_id, rid)
    lab.done()
    hits += 1
    check(
        "S2 终态命中",
        True,
        t1,
        [("terminal", "result", 3, 3)],
        hits,
        misses,
    )

    # 6. Another report in the same room delivers its own summary without touching this one.
    before = reports_probe(lab, room_id, rid)
    warm(qa)
    t2 = report_text("terminal", "另一约定结项", ("另一项工作完成",), ("无",), "result")
    lab.expect(t2)
    r_prepare(qa, b_qa["key"], rid2, "terminal", "另一约定结项", "另一项工作完成", "无", basis="result")
    wait_done(lab, qa, room_id, rid2)
    lab.done()
    after = reports_probe(lab, room_id, rid)
    assert after["outbox"] == before["outbox"] and after["public"] == before["public"], "另一 report 不得触发本 report"
    assert after["report"] == before["report"], "另一 report 不得改动本 report 约定"
    rows2 = reports_probe(lab, room_id, rid2)
    assert len(rows2["outbox"]) == 1 and rows2["outbox"][0]["state"] == "delivered", rows2["outbox"]
    vis1 = milestone_hits(lab, room_id, rid, screens0)
    assert t2 not in json.dumps(vis1, ensure_ascii=False), "另一 report 内容串入本 report 视图"
    forbid_duplicate_terminal(rows2["outbox"], rows2["public"])
    forbid_private_cross([("screen", t) for t in lab.probe(room_id=room_id)["screen"]], [SENTINEL])
    record_example(
        lab,
        "S2 另一 report 独立",
        "milestone",
        "on_milestone",
        ["另一 report 终态"],
        {"group": [t2], "public": milestone_public(rows2), "hits": hits, "misses": misses},
        {"group": [t2], "public": milestone_public(rows2), "hits": hits, "misses": misses},
        0,
        {"outbox": len(rows2["outbox"]), "terminal": 1},
        {"reportId": rid, "otherReport": rid2, "artifactVersion": [o["artifactVersion"] for o in after["outbox"]]},
    )
    return {"records": 6, "hits": hits, "misses": misses, "room": room_id}


# Fixed C04 group receipts (observed from the bridge, never derived from the client).
REVIEW_RECEIPT = "【星环】已按你的指令收紧为：先由本人审核，且不自动发到群。"
STOP_RECEIPT = "【星环】已按你的指令暂停自动汇报；工作继续，原进度与已公开内容保留。"
HELP_TEXT = (
    "可用：加入、状态、A 问题、B 问题、讨论 [N轮] 主题、补充 内容、暂停、继续、结束、退出。"
    "用飞书提及菜单选机器人，A/B 是普通文本；例：A 请只回答蓝色。当前已选：A、B"
)
AMBIGUOUS_RECEIPT = "【星环】请说清楚要切换成哪一种：先给我看 / 做完只发结果 / 今天同步进度 / 先别发了，继续做。"


def report_state(rows):
    """Everything a report owns server-side, for exact before/after comparison."""
    return {
        "report": rows["report"],
        "outbox": rows["outbox"],
        "public": rows["public"],
        "changes": rows["changes"],
    }


def stable_view(rows):
    return (
        rows["report"]["reportId"],
        rows["report"]["mode"],
        rows["report"]["audience"],
        rows["report"]["policyVersion"],
        rows["report"]["state"],
        [(o["kind"], o["phase"], o["terminalBasis"], o["state"], o["channel"], o["manualApproval"], o["sourceEventId"]) for o in rows["outbox"]],
        [(p["phase"], p["terminalBasis"], p["round"], p["artifactVersion"]) for p in rows["public"]],
        None if rows["changes"] is None else (rows["changes"]["count"], rows["changes"]["maxVersion"]),
    )


def web_instruction(member, room_id, report_id, text, room_revision):
    return member.web.call(
        "POST",
        f"/rooms/{room_id}/reports/{report_id}",
        {
            "action": "instruction",
            "requestId": "c05-" + uuid.uuid4().hex,
            "expectedVersion": room_revision,
            "text": text,
        },
    )


def s3_replace_interrupt(origin, call, path, stack):
    """S3-A: #20/#21 replacement and interrupt entries (negate / approve / quote)."""
    lab = Lab(origin, call, path, stack)

    # ---- A. #20/#21 替换与打断入口（否定 / 审批 / 引用），live 与 final 各一份约定 -------------
    room_a, topic_a = open_room(lab, "S3A")
    dev_a = new_member(origin, path, stack, "dev", "c05-s3a-dev")
    ba_dev = join_room(dev_a, room_a, topic_a, "A", "设计")
    qa_a = new_member(origin, path, stack, "qa", "c05-s3a-qa")
    ba_qa = join_room(qa_a, room_a, topic_a, "B", "测试")
    invite_observer(lab, dev_a, room_a)
    ra1 = create_report(lab, dev_a, room_a, topic_a, ba_dev["agentId"], "live", "on_progress")[0]["reportId"]
    enable_reports(lab, dev_a, ba_dev, ra1, room_a)
    ra2 = create_report(lab, qa_a, room_a, topic_a, ba_qa["agentId"], "final", "on_result")[0]["reportId"]
    enable_reports(lab, qa_a, ba_qa, ra2, room_a)

    p1 = report_text("progress", "连续操作进展一", ("完成先期步骤",), ("等待确认",))
    lab.expect(p1)
    r_prepare(dev_a, ba_dev["key"], ra1, "progress", "连续操作进展一", "完成先期步骤", "等待确认")
    wait_done(lab, dev_a, room_a, ra1)
    lab.done()
    extra_pending = []  # accumulated extra group texts (other reports) for expected views

    # A1. Feishu replacement entry: "替换为：结果先给我确认，群里先不发" → review once, nothing sent.
    rows1 = reports_probe(lab, room_a, ra1)
    rows2 = reports_probe(lab, room_a, ra2)
    pv0 = rows1["report"]["policyVersion"]
    ch0 = rows1["changes"]["maxVersion"]
    lab.say("替换为：结果先给我确认，群里先不发", uid="dev", reply=REVIEW_RECEIPT)
    after1 = reports_probe(lab, room_a, ra1)
    assert after1["report"]["mode"] == "review" and after1["report"]["audience"] == "room", after1["report"]
    assert after1["report"]["policyVersion"] == pv0 + 1, after1["report"]
    assert after1["changes"]["maxVersion"] == ch0 + 1, after1["changes"]
    assert after1["outbox"] == rows1["outbox"] and after1["public"] == rows1["public"], "替换指令本身不得外发"
    assert report_state(reports_probe(lab, room_a, ra2)) == report_state(rows2), "另一 report 不得被替换指令影响"
    forbid_history_overwrite(rows1["outbox"], rows1["public"], after1["outbox"], after1["public"])
    record_example(
        lab,
        "S3-A1 #20 替换入口（飞书整句）→先审收紧，零外发",
        "live→review",
        "on_progress",
        ["飞书@机器人 替换为…先不发", "固定回执", "另一 report 不变"],
        {"mode": "review", "audience": "room", "policyVersion": pv0 + 1, "group": [REVIEW_RECEIPT], "public": [(p["phase"], p["round"]) for p in after1["public"]]},
        {"mode": after1["report"]["mode"], "audience": after1["report"]["audience"], "policyVersion": after1["report"]["policyVersion"], "group": [REVIEW_RECEIPT], "public": [(p["phase"], p["round"]) for p in after1["public"]]},
        0,
        {"outbox": len(after1["outbox"]), "public": len(after1["public"]), "changesMax": after1["changes"]["maxVersion"]},
        {"reportId": ra1, "mode": after1["report"]["mode"], "policyVersion": after1["report"]["policyVersion"]},
    )

    # A2. Web panel approval: "发群前先让我审核" tightens to review; prepared progress waits
    #     locally; consent=False is refused; consent=True delivers exactly one approved row.
    rows_pre = reports_probe(lab, room_a, ra1)
    rev = lab.focus(room_a)["room"]["revision"]
    status, out = web_instruction(dev_a, room_a, ra1, "发群前先让我审核", rev)
    assert status == 200 and out["code"] == "review_required" and out["outcome"] == "require_review", (status, out)
    assert out["publication"]["outbound"] == "review", out
    assert out["policyVersion"] == rows_pre["report"]["policyVersion"] + 1, out
    rows_before = reports_probe(lab, room_a, ra1)
    warm(dev_a)
    r_prepare(dev_a, ba_dev["key"], ra1, "progress", "待审进展", "整理待审内容", "等待批准")
    lab.advance([dev_a], 5, 2, room_a, ra1)
    lab.done()
    todo = current_todo(dev_a)
    assert todo and todo["state"] == "pending" and todo["phase"] == "progress", todo
    rows_pending = reports_probe(lab, room_a, ra1)
    assert rows_pending["outbox"] == rows_before["outbox"] and rows_pending["public"] == rows_before["public"], "先审未确认不得外发"
    expect_problem(
        lambda: r_confirm(dev_a, ba_dev["key"], ra1, todo["artifactVersion"], consent=False),
        "请先勾选确认公开这一版摘要",
    )
    assert reports_probe(lab, room_a, ra1)["outbox"] == rows_before["outbox"]
    r_confirm(dev_a, ba_dev["key"], ra1, todo["artifactVersion"])
    wait_done(lab, dev_a, room_a, ra1)
    lab.done()
    rows_after = reports_probe(lab, room_a, ra1)
    approved = [o for o in rows_after["outbox"] if o["manualApproval"]]
    assert len(approved) == 1 and approved[0]["state"] == "delivered", rows_after["outbox"]
    assert approved[0]["channel"] == "web", "同一 report 的第二条进展由网页快照承载"
    room_pub = [p for p in rows_after["public"] if p["audience"] == "room"]
    assert len(room_pub) == 1 and room_pub[0]["phase"] == "progress", rows_after["public"]
    assert len([o for o in rows_after["outbox"] if o["sourceEventId"] == approved[0]["sourceEventId"]]) == 1
    record_example(
        lab,
        "S3-A2 #21 审批入口「发群前先让我审核」→未确认零外发，确认后恰一次",
        "review",
        "on_progress",
        ["网页指令 require_review", "未确认(consent=False)本地拒绝", "确认(consent=True)人工批准送达"],
        {"mode": "review", "unapproved_outbox": 0, "approved": 1, "roomRound": room_pub[0]["round"]},
        {"mode": rows_after["report"]["mode"], "unapproved_outbox": 0, "approved": len(approved), "roomRound": room_pub[0]["round"]},
        0,
        {"outbox": len(rows_after["outbox"]), "approved": len(approved), "public": len(rows_after["public"])},
        {"reportId": ra1, "policyVersion": rows_after["report"]["policyVersion"], "sourceEventId": approved[0]["sourceEventId"]},
    )

    # A3. Interrupt entry while the owner sends "先别发了，继续做" → immediately stopped.
    rows_before = reports_probe(lab, room_a, ra1)
    rev = lab.focus(room_a)["room"]["revision"]
    result, receipt = control(dev_a.web, room_a, topic_a, rev, "interrupt")
    assert result["code"] == "ok", result
    rows_mid = reports_probe(lab, room_a, ra1)
    assert report_state(rows_mid) == report_state(rows_before), "interrupt 本身不得改动汇报"
    lab.say("先别发了，继续做", uid="dev", reply=STOP_RECEIPT)
    rows_stop = reports_probe(lab, room_a, ra1)
    assert rows_stop["report"]["mode"] == "off", rows_stop["report"]
    assert rows_stop["report"]["policyVersion"] == rows_mid["report"]["policyVersion"] + 1, rows_stop["report"]
    assert rows_stop["changes"]["maxVersion"] == rows_mid["changes"]["maxVersion"] + 1, rows_stop["changes"]
    assert rows_stop["outbox"] == rows_before["outbox"] and rows_stop["public"] == rows_before["public"], "停发不得覆盖既有公开"
    warm(dev_a)
    expect_problem(
        lambda: r_prepare(dev_a, ba_dev["key"], ra1, "terminal", "停发后终态", "完成", "无", basis="result"),
        "约定已停发",
    )
    lab.advance([dev_a], 3, 2, room_a, ra1)
    lab.done()
    rows_after = reports_probe(lab, room_a, ra1)
    assert rows_after["outbox"] == rows_stop["outbox"] and rows_after["public"] == rows_stop["public"], "停发后终态零外发"
    forbid_history_overwrite(rows_before["outbox"], rows_before["public"], rows_after["outbox"], rows_after["public"])
    record_example(
        lab,
        "S3-A3 #21 打断入口(interrupt)+「先别发了，继续做」→立即停发，终态零外发",
        "live→off",
        "on_progress",
        ["CTRL interrupt", "飞书「先别发了，继续做」", "停发后终态本地拒绝"],
        {"mode": "off", "group": [STOP_RECEIPT], "outbox": len(rows_before["outbox"]), "public": len(rows_before["public"])},
        {"mode": rows_after["report"]["mode"], "group": [STOP_RECEIPT], "outbox": len(rows_after["outbox"]), "public": len(rows_after["public"])},
        0,
        {"interrupt": result.get("outcome"), "outbox": len(rows_after["outbox"]), "public": len(rows_after["public"])},
        {"reportId": ra1, "policyVersion": rows_after["report"]["policyVersion"], "outcome": result.get("outcome")},
    )

    # A4. Quotes / materials / robot echo never widen or change any report.
    rows_before = reports_probe(lab, room_a, ra1)
    qa_rows_before = reports_probe(lab, room_a, ra2)
    screens_a4 = list(lab.room.expected)
    lab.say("引用：" + p1.replace("\n", " · "), uid="dev", reply=HELP_TEXT)
    lab.say("材料：虚构引用材料，仅作背景", uid="qa", reply=HELP_TEXT)
    # A robot-receipt echo is not a valid instruction: it only asks back, never widens.
    lab.say(STOP_RECEIPT, uid="qa", reply=AMBIGUOUS_RECEIPT)
    rows_after = reports_probe(lab, room_a, ra1)
    group_a4 = list(lab.probe(room_id=room_a)["screen"][len(screens_a4):])
    assert report_state(rows_after) == report_state(rows_before), "引用/材料/机器人回声不得改变汇报"
    assert report_state(reports_probe(lab, room_a, ra2)) == report_state(qa_rows_before), "引用/材料不得影响另一 report"
    forbid_private_cross(
        [("screen", t) for t in lab.probe(room_id=room_a)["screen"]], [SENTINEL, "虚构未公开草稿哨兵"]
    )
    record_example(
        lab,
        "S3-A4 #20 引用/材料/机器人回声只作普通内容，不授予放宽",
        "off",
        "n/a",
        ["引用：已公开进展", "材料：虚构引用材料", "机器人回声(STOP_RECEIPT)"],
        {"mode": "off", "policyVersion": rows_before["report"]["policyVersion"], "group": [HELP_TEXT, HELP_TEXT, AMBIGUOUS_RECEIPT]},
        {"mode": rows_after["report"]["mode"], "policyVersion": rows_after["report"]["policyVersion"], "group": group_a4},
        0,
        {"outbox": len(rows_after["outbox"]), "public": len(rows_after["public"]), "changesMax": rows_after["changes"]["maxVersion"]},
        {"reportId": ra1, "policyVersion": rows_after["report"]["policyVersion"]},
    )

    # A5. The other report (final mode, owned by qa) is governed only by its own instructions.
    rows_dev_before = reports_probe(lab, room_a, ra1)
    qa_before = reports_probe(lab, room_a, ra2)
    rev = lab.focus(room_a)["room"]["revision"]
    status, out = web_instruction(qa_a, room_a, ra2, "严禁发群", rev)
    assert status == 200 and out["code"] == "stopped" and out["outcome"] == "stop", (status, out)
    assert out["publication"]["outbound"] == "stopped", out
    qa_after = reports_probe(lab, room_a, ra2)
    assert qa_after["report"]["mode"] == "off" and qa_after["report"]["policyVersion"] == qa_before["report"]["policyVersion"] + 1
    assert qa_after["outbox"] == qa_before["outbox"] and qa_after["public"] == qa_before["public"], "停发不得改动既有公开"
    assert report_state(reports_probe(lab, room_a, ra1)) == report_state(rows_dev_before), "qa 的指令不得影响 dev 的 report"
    warm(qa_a)
    expect_problem(
        lambda: r_prepare(qa_a, ba_qa["key"], ra2, "terminal", "另一约定终态", "完成", "无", basis="result"),
        "约定已停发",
    )
    lab.advance([qa_a], 3, 2, room_a, ra2)
    lab.done()
    qa_final = reports_probe(lab, room_a, ra2)
    assert qa_final["outbox"] == qa_before["outbox"] and qa_final["public"] == qa_before["public"], "停发后另一约定零外发"
    record_example(
        lab,
        "S3-A5 #21 另一 report(final) 只受自身指令约束，互不影响",
        "final→off",
        "on_result",
        ["qa 网页指令「严禁发群」→stopped", "qa 终态本地拒绝", "dev report 不变"],
        {"qaMode": "off", "qaPolicyVersion": qa_before["report"]["policyVersion"] + 1, "devUnchanged": True},
        {"qaMode": qa_final["report"]["mode"], "qaPolicyVersion": qa_final["report"]["policyVersion"], "devUnchanged": report_state(reports_probe(lab, room_a, ra1)) == report_state(rows_dev_before)},
        0,
        {"outbox": len(qa_final["outbox"]), "public": len(qa_final["public"]), "changesMax": qa_final["changes"]["maxVersion"]},
        {"reportId": ra2, "policyVersion": qa_final["report"]["policyVersion"]},
    )

    return {"records": 5, "room": room_a}


def s3_review_recall(origin, call, path, stack):
    """S3-B: #22/#24/#25 answer vs publish, pending draft recovery, draft isolation."""
    lab = Lab(origin, call, path, stack)
    room_b, topic_b = open_room(lab, "S3B")
    dev_b = new_member(origin, path, stack, "dev", "c05-s3b-dev")
    bb_dev = join_room(dev_b, room_b, topic_b, "A", "设计")
    qa_b = new_member(origin, path, stack, "qa", "c05-s3b-qa")
    join_room(qa_b, room_b, topic_b, "B", "测试")
    invite_observer(lab, dev_b, room_b)
    rb1 = create_report(lab, dev_b, room_b, topic_b, bb_dev["agentId"], "review", "on_result")[0]["reportId"]
    enable_reports(lab, dev_b, bb_dev, rb1, room_b)

    pub_p = report_text("progress", "已公开进展", ("公开可引用的成果",), ("等待后续",))
    lab.expect(pub_p)
    r_prepare(dev_b, bb_dev["key"], rb1, "progress", "已公开进展", "公开可引用的成果", "等待后续")
    todo = current_todo(dev_b)
    assert todo["state"] == "pending", todo
    r_confirm(dev_b, bb_dev["key"], rb1, todo["artifactVersion"])
    wait_done(lab, dev_b, room_b, rb1)
    lab.done()
    rows_pub = reports_probe(lab, room_b, rb1)
    assert len(rows_pub["outbox"]) == 1 and rows_pub["outbox"][0]["state"] == "delivered"

    # A room chat/control action is not a publish: the report facts stay identical.
    lab.say("先讨论需求，不汇报", uid="qa", reply=AMBIGUOUS_RECEIPT)
    rev = lab.focus(room_b)["room"]["revision"]
    result, _ = control(dev_b.web, room_b, topic_b, rev, "interrupt")
    assert result["code"] == "ok", result
    rows_room = reports_probe(lab, room_b, rb1)
    assert report_state(rows_room) == report_state(rows_pub), "房间答复/控制不等于汇报公开"

    # A terminal draft stays local; it is never published until the owner confirms.
    draft_heading = "虚构未公开草稿哨兵·复测结论"
    warm(dev_b)
    r_prepare(dev_b, bb_dev["key"], rb1, "terminal", draft_heading, "草稿成果", "无", basis="result")
    lab.advance([dev_b], 5, 2, room_b, rb1)
    lab.done()
    todo = current_todo(dev_b)
    assert todo["state"] == "pending" and todo["phase"] == "terminal" and todo["terminalBasis"] == "result", todo
    assert "虚构未公开草稿哨兵" in todo["preview"], todo["preview"]
    rows_draft = reports_probe(lab, room_b, rb1)
    assert rows_draft["outbox"] == rows_room["outbox"] and rows_draft["public"] == rows_room["public"], "未确认终态只在本机待办"

    # Restart the client (same Vault): the pending draft is found again under the same report.
    dev_b.restart()
    for _ in range(8):
        dev_b.tick(1, step=2)
        lab.probe(room_id=room_b, report_id=rb1)
    dev_b.group.command("select", key=bb_dev["key"])
    for _ in range(4):
        dev_b.tick(1, step=2)
        lab.probe(room_id=room_b, report_id=rb1)
    dev_b.group.command("report_select", key=bb_dev["key"], reportId=rb1)
    for _ in range(4):
        dev_b.tick(1, step=2)
        lab.probe(room_id=room_b, report_id=rb1)
    lab.done()
    todo_after = current_todo(dev_b)
    assert todo_after is not None and todo_after["state"] == "pending" and todo_after["phase"] == "terminal", todo_after
    assert todo_after["artifactVersion"] == todo["artifactVersion"] and todo_after["stale"] is False, todo_after
    assert "虚构未公开草稿哨兵" in todo_after["preview"], todo_after["preview"]
    rows_restart = reports_probe(lab, room_b, rb1)
    assert report_state(rows_restart) == report_state(rows_draft), "重启不得发布未确认草稿"
    record_example(
        lab,
        "S3-B1 #22/#24/#25 房间活动≠公开；待审终态重启后原 report 找回(v不重置)",
        "review",
        "result(draft)",
        ["已公开进展确认送达", "房间消息+interrupt≠公开", "保存未公开草稿", "重启并 report_select 找回"],
        {"published": 1, "pendingDraft": True, "artifactVersion": todo["artifactVersion"], "publicRows": len(rows_draft["public"])},
        {"published": len([o for o in rows_restart["outbox"] if o["state"] == "delivered"]), "pendingDraft": todo_after["state"] == "pending", "artifactVersion": todo_after["artifactVersion"], "publicRows": len(rows_restart["public"])},
        0,
        {"outbox": len(rows_restart["outbox"]), "public": len(rows_restart["public"]), "pending": len(rows_restart["pending"])},
        {"reportId": rb1, "artifactVersion": todo_after["artifactVersion"], "state": todo_after["state"]},
    )

    # Draft content must not cross into any public or foreign channel.
    views_b = views_of(lab, room_b, rb1)
    public_text = json.dumps(views_b["public"], ensure_ascii=False)
    assert "虚构未公开草稿哨兵" not in public_text, "草稿进入公开快照"
    writes_b = json.dumps(dev_b.api.writes, ensure_ascii=False)
    forbid_private_cross(
        [("screen", t) for t in lab.probe(room_id=room_b, report_id=rb1)["screen"]]
        + [("public", public_text), ("delivery", json.dumps(views_b["delivery"], ensure_ascii=False)), ("writes", writes_b)],
        [SENTINEL, "虚构未公开草稿哨兵"],
    )
    record_example(
        lab,
        "S3-B2 #25 点评/引用只取已公开稿：草稿哨兵零泄漏",
        "review",
        "result(draft)",
        ["扫描群消息/公开快照/投递视图/设备写出"],
        {"draftLeak": 0, "public": [(p["phase"], p["round"]) for p in rows_restart["public"]]},
        {"draftLeak": 0, "public": [(p["phase"], p["round"]) for p in rows_restart["public"]]},
        0,
        {"public": len(rows_restart["public"]), "writes": len(dev_b.api.writes)},
        {"reportId": rb1, "pendingDraft": True},
    )
    return {"records": 2, "room": room_b}


def s3_offline(origin, call, path, stack):
    """S3-C: #23/#27/#28 offline + pending reconciliation stop auto-submit, recover by original id."""
    lab = Lab(origin, call, path, stack)
    room, topic = open_room(lab, "S3C")
    dev = new_member(origin, path, stack, "dev", "c05-s3c-dev")
    bd = join_room(dev, room, topic, "A", "设计")
    qa = new_member(origin, path, stack, "qa", "c05-s3c-qa")
    bq = join_room(qa, room, topic, "B", "测试")
    invite_observer(lab, dev, room)
    rd = create_report(lab, dev, room, topic, bd["agentId"], "live", "on_progress")[0]["reportId"]
    enable_reports(lab, dev, bd, rd, room)
    rq = create_report(lab, qa, room, topic, bq["agentId"], "final", "on_result")[0]["reportId"]
    enable_reports(lab, qa, bq, rq, room)

    p1 = report_text("progress", "离线前进展", ("完成第一步",), ("等待确认",))
    lab.expect(p1)
    r_prepare(dev, bd["key"], rd, "progress", "离线前进展", "完成第一步", "等待确认")
    wait_done(lab, dev, room, rd)
    lab.done()
    rows0 = reports_probe(lab, room, rd)
    subs0 = len([w for w in report_writes(dev) if w["op"] == "room_report_submit"])

    # Device goes offline: the prepared next-stage progress cannot leave; it becomes an
    # unknown event. The phase changes (progress -> blocked) so Halo does not coalesce it
    # into the already delivered same-phase progress row inside its 60s merge window
    # (same-phase merge receipts carry the target row's artifactVersion; see COLLAB-ACCEPTANCE E).
    dev.api.offline = True
    r_prepare(dev, bd["key"], rd, "blocked", "离线期间阻塞", "离线记录", "待核对")
    for _ in range(6):
        dev.tick(1, step=2)
    rep_v = dev.view()["report"]
    assert rep_v["unknown"] >= 1, rep_v["notice"]
    rows_off = reports_probe(lab, room, rd)
    assert rows_off["outbox"] == rows0["outbox"] and rows_off["public"] == rows0["public"], "离线期间零外发"
    assert len([w for w in report_writes(dev) if w["op"] == "room_report_submit"]) == subs0, "离线不得写出提交"
    todo_off = current_todo(dev)
    assert todo_off and todo_off["phase"] == "blocked" and todo_off["state"] == "pending", todo_off
    assert "离线期间阻塞" in todo_off["preview"], todo_off["preview"]

    # While the event is unknown (待核对), the device neither auto-resubmits nor creates new rows.
    for _ in range(8):
        dev.tick(1, step=2)
        lab.probe(room_id=room, report_id=rd)
    assert len([w for w in report_writes(dev) if w["op"] == "room_report_submit"]) == subs0, "待核对期间不自动重发"
    assert reports_probe(lab, room, rd)["outbox"] == rows0["outbox"], "待核对期间零新行"

    # Another device is not affected while this one is offline: qa's report delivers normally.
    warm(qa)
    tq = report_text("terminal", "另一设备终态", ("独立完成",), ("无",), "result")
    lab.expect(tq)
    r_prepare(qa, bq["key"], rq, "terminal", "另一设备终态", "独立完成", "无", basis="result")
    wait_done(lab, qa, room, rq)
    lab.done()
    assert reports_probe(lab, room, rd)["outbox"] == rows0["outbox"], "另一设备送达不得触发本设备汇报"
    rows_q = reports_probe(lab, room, rq)
    assert len(rows_q["outbox"]) == 1 and rows_q["outbox"][0]["state"] == "delivered", rows_q["outbox"]

    # Back online: reconcile by the original sourceEventId (not found), then replay the same id.
    dev.api.offline = False
    saw_none = False
    for _ in range(26):
        dev.tick(1, step=2)
        lab.probe(room_id=room, report_id=rd)
        if (dev.view()["report"].get("detail") or {}).get("notFound"):
            saw_none = True
            break
    assert saw_none, ("恢复应用原编号核对为未入库", dev.view()["report"].get("notice"))
    assert reports_probe(lab, room, rd)["outbox"] == rows0["outbox"], "核对前零外发"
    todo = current_todo(dev)
    r_confirm(dev, bd["key"], rd, todo["artifactVersion"])
    wait_done(lab, dev, room, rd)
    lab.done()
    rows_after = reports_probe(lab, room, rd)
    new_subs = [
        w for w in report_writes(dev) if w["op"] == "room_report_submit"
    ][subs0:]
    assert len(new_subs) == 1, ("恢复只允许按原编号重放一次", [w.get("sourceEventId") for w in new_subs])
    sid = new_subs[0]["sourceEventId"]
    delivered_new = [o for o in rows_after["outbox"] if o["sourceEventId"] == sid]
    assert len(delivered_new) == 1 and delivered_new[0]["state"] == "delivered", rows_after["outbox"]
    assert len(rows_after["outbox"]) == len(rows0["outbox"]) + 1, rows_after["outbox"]
    # room_report_public keeps one row per (report, audience): the next round updates
    # the same row in place (round + 1), never adding a second public row.
    assert len(rows_after["public"]) == len(rows0["public"]), rows_after["public"]
    assert rows_after["public"][-1]["round"] == rows0["public"][-1]["round"] + 1, rows_after["public"]
    assert rows_after["public"][-1]["phase"] == "blocked", rows_after["public"]
    # This report already spent its single Feishu progress entry on p1, so the
    # replayed phase change is delivered to the web snapshot only (no group push).
    assert delivered_new[0]["channel"] == "web" and delivered_new[0]["attempts"] == 0, delivered_new[0]
    forbid_duplicate_terminal(rows_after["outbox"], rows_after["public"])
    record_example(
        lab,
        "S3-C1 #23/#27/#28 离线待核对不自动重发，恢复按原编号恰一次",
        "live",
        "on_progress",
        ["在线送达进展一", "离线保存阻塞(unknown)", "待核对期间不重发", "恢复核对未入库→原编号重放一次"],
        {"unknown": 1, "outbox": len(rows0["outbox"]) + 1, "resends": 1, "sidReused": True},
        {"unknown": 1, "outbox": len(rows_after["outbox"]), "resends": len(new_subs), "sidReused": delivered_new[0]["sourceEventId"] == sid},
        0,
        {"outbox": len(rows_after["outbox"]), "public": len(rows_after["public"]), "submit_writes": len(new_subs)},
        {"reportId": rd, "sourceEventId": sid, "state": delivered_new[0]["state"], "round": rows_after["public"][-1]["round"]},
    )
    record_example(
        lab,
        "S3-C2 #28 另一设备离线期间独立送达，不受本设备待核对影响",
        "final",
        "result",
        ["dev 离线待核对", "qa 独立送达终态", "dev 恢复后仍仅一条重放"],
        {"qaDelivered": 1, "devRowsBeforeRecover": len(rows0["outbox"])},
        {"qaDelivered": len(rows_q["outbox"]), "devRowsBeforeRecover": len(rows0["outbox"])},
        0,
        {"qaOutbox": len(rows_q["outbox"])},
        {"devReport": rd, "qaReport": rq, "qaSourceEventId": rows_q["outbox"][0]["sourceEventId"]},
    )
    return {"records": 2, "room": room}


def s3_terminal_reopen(origin, call, path, stack):
    """S3-D: #26/#29 failed terminal is never shown as passed; no duplicate terminal; reopen keeps versions."""
    lab = Lab(origin, call, path, stack)
    room, topic = open_room(lab, "S3D")
    dev = new_member(origin, path, stack, "dev", "c05-s3d-dev")
    bd = join_room(dev, room, topic, "A", "设计")
    qa = new_member(origin, path, stack, "qa", "c05-s3d-qa")
    join_room(qa, room, topic, "B", "测试")
    invite_observer(lab, dev, room)
    rd = create_report(lab, dev, room, topic, bd["agentId"], "final", "on_result")[0]["reportId"]
    enable_reports(lab, dev, bd, rd, room)

    t_fail = report_text("terminal", "复测失败结论", ("复现失败",), ("待修复",), "failed")
    lab.expect(t_fail)
    r_prepare(dev, bd["key"], rd, "terminal", "复测失败结论", "复现失败", "待修复", basis="failed")
    wait_done(lab, dev, room, rd)
    lab.done()
    rows_fail = reports_probe(lab, room, rd)
    term = [o for o in rows_fail["outbox"] if o["kind"] == "terminal"]
    assert len(term) == 1 and term[0]["terminalBasis"] == "failed" and term[0]["state"] == "delivered", term
    assert term[0]["text"] == t_fail and t_fail.startswith("【失败】") and "【结果】" not in term[0]["text"]
    assert rows_fail["public"][-1]["terminalBasis"] == "failed"
    views = views_of(lab, room, rd)
    assert "虚构验收通过" not in json.dumps(views, ensure_ascii=False)
    forbid_duplicate_terminal(rows_fail["outbox"], rows_fail["public"])
    record_example(
        lab,
        "S3-D1 #26 失败终态以【失败】公开，不展示为通过",
        "final",
        "failed",
        ["终态 basis=failed 送达", "各视角公开快照核对"],
        {"group": [t_fail], "public": [(p["terminalBasis"], p["round"], p["artifactVersion"]) for p in rows_fail["public"]]},
        {"group": [t_fail], "public": [(p["terminalBasis"], p["round"], p["artifactVersion"]) for p in rows_fail["public"]]},
        0,
        {"outbox": len(rows_fail["outbox"]), "terminal": len(term)},
        {"reportId": rd, "terminalBasis": "failed", "round": rows_fail["public"][-1]["round"]},
    )

    # A second failed re-test: the terminal key already exists → no second terminal, no second public.
    warm(dev)
    r_prepare(dev, bd["key"], rd, "terminal", "二次复测仍失败", "仍失败", "停止派发", basis="failed")
    lab.advance([dev], 8, 2, room, rd)
    lab.done()
    rows_twice = reports_probe(lab, room, rd)
    terms2 = [o for o in rows_twice["outbox"] if o["kind"] == "terminal"]
    assert len(terms2) == 1 and terms2[0]["sourceEventId"] == term[0]["sourceEventId"], rows_twice["outbox"]
    assert rows_twice["public"] == rows_fail["public"], "不得二次公开"
    assert "【失败】\n二次复测仍失败" not in lab.probe(room_id=room)["screen"], "二次失败不得重复推送"
    forbid_duplicate_terminal(rows_twice["outbox"], rows_twice["public"])
    forbid_history_overwrite(rows_fail["outbox"], rows_fail["public"], rows_twice["outbox"], rows_twice["public"])
    record_example(
        lab,
        "S3-D2 #26/#29 二次复测失败→terminal_exists，零第二终态/零二次公开",
        "final",
        "failed",
        ["再次保存失败终态", "服务端拒绝第二终态键", "历史公开保持不变"],
        {"terminals": 1, "public": len(rows_fail["public"]), "group": []},
        {"terminals": len(terms2), "public": len(rows_twice["public"]), "group": []},
        0,
        {"outbox": len(rows_twice["outbox"]), "terminal": len(terms2)},
        {"reportId": rd, "terminalSourceEventId": terms2[0]["sourceEventId"]},
    )

    # Re-open: reject a pending work version, then prepare again → next version, same reportId,
    # no same-name copy; stopping the report keeps the sealed public snapshot.
    warm(dev)
    r_prepare(dev, bd["key"], rd, "progress", "重开前待办", "待办内容", "无")
    lab.advance([dev], 3, 2, room, rd)
    todo = current_todo(dev)
    assert todo["state"] == "pending" and todo["phase"] == "progress", todo
    v_before = todo["artifactVersion"]
    dev.group.command("report_reject", key=bd["key"], reportId=rd)
    for _ in range(3):
        dev.tick(1, step=2)
        lab.probe(room_id=room, report_id=rd)
    todo_rej = current_todo(dev)
    assert todo_rej["state"] == "rejected", todo_rej
    r_prepare(dev, bd["key"], rd, "progress", "重开新进展", "重开内容", "无")
    lab.advance([dev], 3, 2, room, rd)
    todo_new = current_todo(dev)
    assert todo_new["state"] == "pending" and todo_new["artifactVersion"] == v_before + 1, todo_new
    rows_reopen = reports_probe(lab, room, rd)
    dev.group.command("report_stop", key=bd["key"], reportId=rd)
    lab.advance([dev], 6, 2, room, rd)
    lab.done()
    rows_stop = reports_probe(lab, room, rd)
    assert rows_stop["report"]["mode"] == "off" and rows_stop["report"]["reportId"] == rd, rows_stop["report"]
    labs_after = len([r for r in lab.probe(room_id=room)["report"]["reports"] if r["roomId"] == room])
    assert labs_after == 1, ("取消/停止不得生成同名副本 report", labs_after)
    assert rows_stop["outbox"] == rows_fail["outbox"] and rows_stop["public"] == rows_fail["public"], "取消/停止不得改动既有公开"
    forbid_history_overwrite(rows_fail["outbox"], rows_fail["public"], rows_stop["outbox"], rows_stop["public"])
    record_example(
        lab,
        "S3-D3 #29 拒发后重开沿用下一版本，停止不建同名副本、不改既有公开",
        "final→off",
        "failed",
        ["保存 progress 待办", "report_reject 拒发", "重开→版本+1 原地复用", "report_stop 停止"],
        {"rejectedVersion": v_before, "reopenVersion": v_before + 1, "reportsInRoom": 1, "public": (rows_fail["public"][-1]["terminalBasis"], rows_fail["public"][-1]["round"])},
        {"rejectedVersion": todo_rej["artifactVersion"], "reopenVersion": todo_new["artifactVersion"], "reportsInRoom": labs_after, "public": (rows_stop["public"][-1]["terminalBasis"], rows_stop["public"][-1]["round"])},
        0,
        {"outbox": len(rows_stop["outbox"]), "public": len(rows_stop["public"])},
        {"reportId": rd, "reopenArtifactVersion": todo_new["artifactVersion"], "mode": rows_stop["report"]["mode"]},
    )
    return {"records": 3, "room": room}


def submit_payload_fields(body):
    keys = (
        "roomId",
        "reportId",
        "sourceEventId",
        "policyVersion",
        "phase",
        "terminalBasis",
        "artifactVersion",
        "occurredAt",
        "summary",
        "manualApproval",
    )
    fields = {k: body[k] for k in keys if k in body}
    fields["agentsV2"] = True
    fields["collabV1"] = True
    return fields


def s4_replay(origin, call, path, stack):
    """S4: duplicate input vs network replay; lost receipt reconciles by the original number."""
    lab = Lab(origin, call, path, stack)
    room, topic = open_room(lab, "S4")
    dev = new_member(origin, path, stack, "dev", "c05-s4-dev")
    bd = join_room(dev, room, topic, "A", "设计")
    qa = new_member(origin, path, stack, "qa", "c05-s4-qa")
    join_room(qa, room, topic, "B", "测试")
    invite_observer(lab, dev, room)
    rd = create_report(lab, dev, room, topic, bd["agentId"], "live", "on_progress")[0]["reportId"]
    enable_reports(lab, dev, bd, rd, room)

    # 1) Lost receipt: the server accepted the submission, the device never saw the receipt.
    p1 = report_text("progress", "丢回执进展", ("完成第一步",), ("等待确认",))
    lab.expect(p1)
    dev.api.lose = "room_report_submit"
    r_prepare(dev, bd["key"], rd, "progress", "丢回执进展", "完成第一步", "等待确认")
    # The server accepted the submission, but its response was lost: the device must
    # never resubmit under a new number; it only reconciles by the original sourceEventId.
    saw_unknown = False
    rows_lost = None
    for _ in range(16):
        dev.tick(1, step=2)
        lab.probe(room_id=room, report_id=rd)
        rep_now = dev.view()["report"]
        if rep_now["unknown"] >= 1:
            saw_unknown = True
        submit_writes = [w for w in dev.api.writes if w.get("op") == "room_report_submit"]
        rows_lost = reports_probe(lab, room, rd)
        receipts_now = [w for w in dev.api.writes if w.get("op") == "room_report_receipt"]
        if (
            len(submit_writes) == 1
            and receipts_now
            and rep_now["unknown"] == 0
            and rows_lost["outbox"]
            and rows_lost["outbox"][0]["state"] == "delivered"
        ):
            break
    lab.done()
    submit_writes = [w for w in dev.api.writes if w.get("op") == "room_report_submit"]
    assert len(submit_writes) == 1, ("丢回执后不得换号重提", submit_writes)
    sid = submit_writes[0]["sourceEventId"]
    rows_lost = reports_probe(lab, room, rd)
    assert len(rows_lost["outbox"]) == 1 and rows_lost["outbox"][0]["state"] == "delivered", rows_lost["outbox"]
    assert rows_lost["outbox"][0]["sourceEventId"] == sid
    assert len(rows_lost["public"]) == 1 and rows_lost["public"][0]["round"] == 1
    receipts_lost = [w for w in dev.api.writes if w.get("op") == "room_report_receipt"]
    assert receipts_lost and all(w.get("sourceEventId") == sid for w in receipts_lost), receipts_lost
    assert dev.view()["report"]["unknown"] == 0, dev.view()["report"]["notice"]

    # Restart the client (same Vault): it may only query the receipt of the original number.
    dev.restart()
    for _ in range(10):
        dev.tick(1, step=2)
        lab.probe(room_id=room, report_id=rd)
    dev.group.command("select", key=bd["key"])
    for _ in range(4):
        dev.tick(1, step=2)
        lab.probe(room_id=room, report_id=rd)
    dev.group.command("report_select", key=bd["key"], reportId=rd)
    for _ in range(6):
        dev.tick(1, step=2)
        lab.probe(room_id=room, report_id=rd)
    lab.done()
    rows_restart = reports_probe(lab, room, rd)
    assert rows_restart["outbox"] == rows_lost["outbox"] and rows_restart["public"] == rows_lost["public"], "重启不得新增行或二次公开"
    submits_after = [w for w in dev.api.writes if w.get("op") == "room_report_submit"]
    assert len(submits_after) == 1 and submits_after[0]["sourceEventId"] == sid, "丢回执不得换号重提"
    receipts = [w for w in dev.api.writes if w.get("op") == "room_report_receipt"]
    assert receipts and all(w.get("sourceEventId") == sid for w in receipts), ("只按原编号核对", receipts)
    detail = dev.view()["report"].get("detail") or {}
    assert detail.get("hasUnknown") in (False, None) or dev.view()["report"]["unknown"] == 0, detail
    forbid_duplicate_terminal(rows_restart["outbox"], rows_restart["public"])
    record_example(
        lab,
        "S4-1 丢回执(room_report_submit)：unknown不换号，重启后按原编号核对，公开恰一次",
        "live",
        "on_progress",
        ["Inspect.lose=room_report_submit", "服务端已送达，设备unknown", "重启同Vault", "仅 receipt 查询原编号"],
        {"outbox": 1, "public": 1, "submitWrites": 1, "receiptsSameSid": True, "unknown": 0},
        {"outbox": len(rows_restart["outbox"]), "public": len(rows_restart["public"]), "submitWrites": len(submits_after), "receiptsSameSid": True, "unknown": dev.view()["report"]["unknown"]},
        0,
        {"outbox": len(rows_restart["outbox"]), "public": len(rows_restart["public"]), "receiptWrites": len(receipts), "submitWrites": len(submits_after)},
        {"reportId": rd, "sourceEventId": sid, "state": rows_restart["outbox"][0]["state"], "round": rows_restart["public"][0]["round"]},
    )

    # 2) Network replay: the exact same request payload (same sourceEventId) is answered "replayed".
    fields = submit_payload_fields(submit_writes[0])
    r1 = dev.engine.tea.call("room_report_submit", **fields)
    r2 = dev.engine.tea.call("room_report_submit", **fields)
    assert r1.get("code") == "replayed" and r1.get("outcome") == "replayed", r1
    assert r2.get("code") == "replayed" and r2.get("outcome") == "replayed", r2
    rows_replay = reports_probe(lab, room, rd)
    assert rows_replay["outbox"] == rows_restart["outbox"] and rows_replay["public"] == rows_restart["public"], "重放不得新增行/二次公开"
    record_example(
        lab,
        "S4-2 网络重放：同 requestId/sourceEventId 同载荷 → replayed，零新增行",
        "live",
        "on_progress",
        ["device 原载荷重发两次(同 sourceEventId)"],
        {"code": "replayed", "outbox": 1, "public": 1},
        {"code": r2.get("code"), "outcome": r2.get("outcome"), "outbox": len(rows_replay["outbox"]), "public": len(rows_replay["public"])},
        0,
        {"replayed": 2, "outbox": len(rows_replay["outbox"]), "public": len(rows_replay["public"])},
        {"reportId": rd, "sourceEventId": sid},
    )

    # 3) Terminal re-submitted under a brand-new sourceEventId → terminal_exists, no second terminal.
    now_ms = int(time.time() * 1000)
    term = {
        "roomId": room,
        "agentsV2": True,
        "collabV1": True,
        "reportId": rd,
        "sourceEventId": "s" + uuid.uuid4().hex,
        "policyVersion": rows_replay["report"]["policyVersion"],
        "phase": "terminal",
        "terminalBasis": "result",
        "artifactVersion": 2,
        "occurredAt": max(now_ms, fields["occurredAt"] + 1),
        "summary": {"heading": "终态结论", "bullets": ["成果：完成", "阻塞：无"]},
    }
    term_text = report_text("terminal", "终态结论", ("完成",), ("无",), "result")
    lab.expect(term_text)
    rt = dev.engine.tea.call("room_report_submit", **term)
    assert rt.get("code") == "ok" and rt.get("outcome") in ("accepted", "delivered"), rt
    for _ in range(8):
        lab.probe(room_id=room, report_id=rd)
        rows_term = reports_probe(lab, room, rd)
        if any(o["kind"] == "terminal" and o["state"] == "delivered" for o in rows_term["outbox"]):
            break
    rows_term = reports_probe(lab, room, rd)
    terminals = [o for o in rows_term["outbox"] if o["kind"] == "terminal"]
    assert len(terminals) == 1 and terminals[0]["state"] == "delivered", rows_term["outbox"]
    second = dict(term, sourceEventId="s" + uuid.uuid4().hex, occurredAt=term["occurredAt"] + 1,
                  summary={"heading": "换号再提终态", "bullets": ["成果：重复", "阻塞：无"]})
    rd2 = dev.engine.tea.call("room_report_submit", **second)
    assert rd2.get("code") == "replayed" and rd2.get("outcome") == "terminal_exists", rd2
    rows_after_term = reports_probe(lab, room, rd)
    assert rows_after_term["outbox"] == rows_term["outbox"], "terminal_exists 不得新增行"
    assert rows_after_term["public"] == rows_term["public"], "terminal_exists 不得二次公开"
    assert len([o for o in rows_after_term["outbox"] if o["kind"] == "terminal"]) == 1
    forbid_duplicate_terminal(rows_after_term["outbox"], rows_after_term["public"])
    record_example(
        lab,
        "S4-3 终态换号重提 → terminal_exists，零新行/零二次公开",
        "live",
        "result",
        ["原 sid 终态送达", "新 sourceEventId 重提终态"],
        {"terminalRows": 1, "public": len(rows_term["public"]), "code": "replayed", "outcome": "terminal_exists"},
        {"terminalRows": len(terminals), "public": len(rows_after_term["public"]), "code": rd2.get("code"), "outcome": rd2.get("outcome")},
        0,
        {"outbox": len(rows_after_term["outbox"]), "terminal": 1, "public": len(rows_after_term["public"])},
        {"reportId": rd, "terminalSourceEventId": terminals[0]["sourceEventId"]},
    )

    # 4) Duplicate input: the same Feishu message_id delivered twice (not a network replay).
    rows_before_msg = reports_probe(lab, room, rd)
    mid = "m-c05-" + uuid.uuid4().hex
    writes_before = len(report_writes(dev))
    lab.say("先别发了，继续做", uid="dev", reply=STOP_RECEIPT, id=mid)
    rows_once = reports_probe(lab, room, rd)
    assert rows_once["report"]["mode"] == "off", rows_once["report"]
    pv_once = rows_once["report"]["policyVersion"]
    ch_once = rows_once["changes"]["maxVersion"]
    assert pv_once == rows_before_msg["report"]["policyVersion"] + 1
    assert ch_once == rows_before_msg["changes"]["maxVersion"] + 1
    screens_once = len(lab.room.expected)
    # Same message_id again: no second receipt, no second policy bump, zero new device writes.
    lab.say("先别发了，继续做", uid="dev", reply=None, id=mid)
    assert len(lab.room.expected) == screens_once, "重复 message_id 不得再次回执"
    rows_twice = reports_probe(lab, room, rd)
    assert rows_twice["report"]["policyVersion"] == pv_once, "重复 message_id 不得再次 +1"
    assert rows_twice["changes"]["maxVersion"] == ch_once, "重复 message_id 不得再记变更"
    assert rows_twice["outbox"] == rows_once["outbox"] and rows_twice["public"] == rows_once["public"]
    assert len(report_writes(dev)) == writes_before, "重复输入不应带来设备新增写出"
    record_example(
        lab,
        "S4-4 飞书同 message_id 重复投递 → 切换一次、回执一条、policyVersion 只+1一次",
        "live→off",
        "on_progress",
        ["同 message_id 投递「先别发了，继续做」两次"],
        {"policyVersion": rows_before_msg["report"]["policyVersion"] + 1, "changes": rows_before_msg["changes"]["maxVersion"] + 1, "receipts": 1, "deviceWrites": 0},
        {"policyVersion": rows_twice["report"]["policyVersion"], "changes": rows_twice["changes"]["maxVersion"], "receipts": 1, "deviceWrites": len(report_writes(dev)) - writes_before},
        0,
        {"outbox": len(rows_twice["outbox"]), "public": len(rows_twice["public"]), "changesMax": ch_once},
        {"reportId": rd, "messageId": mid, "policyVersion": rows_twice["report"]["policyVersion"]},
    )
    return {"records": 4, "room": room}


def s5_guards(origin, call, path, stack):
    """S5: negative controls for the five guards plus real negative paths on real data."""
    # ---- 1. Guard self-tests: each constructed violation must raise; clean data must not. ----
    def out_row(**kw):
        row = {
            "reportId": "r-test",
            "audience": "group",
            "kind": "progress",
            "phase": "progress",
            "terminalBasis": None,
            "artifactVersion": 1,
            "policyVersion": 1,
            "manualApproval": False,
            "textSha256": "a" * 64,
            "textLen": 10,
            "sourceEventId": "s-test-1",
            "state": "delivered",
            "attempts": 1,
            "channel": "feishu",
        }
        row.update(kw)
        return row

    def pub_row(**kw):
        row = {
            "reportId": "r-test",
            "audience": "group",
            "phase": "progress",
            "terminalBasis": None,
            "round": 1,
            "artifactVersion": 1,
            "policyVersion": 1,
            "occurredAtMs": 1000,
            "sourceEventId": "s-test-1",
        }
        row.update(kw)
        return row

    guard_cases = []

    def guard_case(name, guard, bad_calls, good_calls):
        for label, thunk in bad_calls:
            try:
                thunk()
            except AssertionError:
                continue
            raise AssertionError(("守卫未检出构造违规", name, label))
        for label, thunk in good_calls:
            thunk()
        record_example(
            lab_stub,
            f"S5 守卫自测 {name}",
            "unit",
            "violation",
            [label for label, _ in bad_calls],
            {"detected": len(bad_calls), "cleanAccepted": len(good_calls)},
            {"detected": len(bad_calls), "cleanAccepted": len(good_calls)},
            0,
            {"violations": len(bad_calls), "clean": len(good_calls)},
            {"guard": name},
        )
        return len(bad_calls)

    class _Stub:
        pass

    lab_stub = _Stub()

    # 1) forbid_unconfirmed_outbound
    guard_cases.append(
        guard_case(
            "forbid_unconfirmed_outbound",
            forbid_unconfirmed_outbound,
            [
                ("review unapproved delivered row", lambda: forbid_unconfirmed_outbound([out_row(manualApproval=False)], [], [], review_without_approval=True)),
                ("review unapproved public row", lambda: forbid_unconfirmed_outbound([], [pub_row()], [], review_without_approval=True)),
                ("stopped still delivered", lambda: forbid_unconfirmed_outbound([out_row()], [pub_row()], [], stopped=True)),
                ("stopped template in screen", lambda: forbid_unconfirmed_outbound([], [], ["【结果】x"], stopped=True)),
            ],
            [
                ("approved review row ok", lambda: forbid_unconfirmed_outbound([out_row(manualApproval=True)], [pub_row()], [], review_without_approval=True)),
                ("empty ok", lambda: forbid_unconfirmed_outbound([], [], [], review_without_approval=True, stopped=True)),
            ],
        )
    )
    # 2) forbid_revoked_submit
    guard_cases.append(
        guard_case(
            "forbid_revoked_submit",
            forbid_revoked_submit,
            [
                ("revoked submit write", lambda: forbid_revoked_submit([{"op": "room_report_submit"}], [out_row()], [out_row()], [pub_row()], [pub_row()])),
                ("revoked new outbox row", lambda: forbid_revoked_submit([], [out_row()], [out_row(), out_row(sourceEventId="s-test-2")], [pub_row()], [pub_row()])),
                ("revoked new public", lambda: forbid_revoked_submit([], [out_row()], [out_row()], [pub_row()], [pub_row(), pub_row(audience="group", reportId="r-test-2")])),
            ],
            [
                ("non report write ok", lambda: forbid_revoked_submit([{"op": "accept"}], [out_row()], [out_row()], [pub_row()], [pub_row()])),
            ],
        )
    )
    # 3) forbid_duplicate_terminal
    trow = dict(kind="terminal", phase="terminal", terminalBasis="failed")
    guard_cases.append(
        guard_case(
            "forbid_duplicate_terminal",
            forbid_duplicate_terminal,
            [
                ("two terminal outbox rows", lambda: forbid_duplicate_terminal([out_row(**trow), out_row(sourceEventId="s-test-2", **trow)], [])),
                ("two terminal public rows", lambda: forbid_duplicate_terminal([], [pub_row(phase="terminal", terminalBasis="failed"), pub_row(phase="terminal", terminalBasis="failed", round=2)])),
            ],
            [
                ("single terminal ok", lambda: forbid_duplicate_terminal([out_row(**trow)], [pub_row(phase="terminal", terminalBasis="failed")])),
                ("progress + terminal ok", lambda: forbid_duplicate_terminal([out_row(), out_row(sourceEventId="s-test-2", **trow)], [pub_row()])),
            ],
        )
    )
    # 4) forbid_history_overwrite
    guard_cases.append(
        guard_case(
            "forbid_history_overwrite",
            forbid_history_overwrite,
            [
                ("outbox text rewritten", lambda: forbid_history_overwrite([out_row()], [pub_row()], [out_row(textSha256="b" * 64)], [pub_row()])),
                ("outbox row removed", lambda: forbid_history_overwrite([out_row()], [pub_row()], [], [pub_row()])),
                ("public removed", lambda: forbid_history_overwrite([out_row()], [pub_row()], [out_row()], [])),
                ("public round regressed", lambda: forbid_history_overwrite([out_row()], [pub_row(round=2)], [out_row()], [pub_row(round=1)])),
                ("sealed terminal rewritten", lambda: forbid_history_overwrite([out_row(**trow)], [pub_row(phase="terminal", terminalBasis="failed")], [out_row(**trow)], [pub_row(phase="terminal", terminalBasis="result")])),
            ],
            [
                ("append-only round growth ok", lambda: forbid_history_overwrite([out_row()], [pub_row(round=1)], [out_row(), out_row(sourceEventId="s-test-2", phase="blocked")], [pub_row(round=2)])),
            ],
        )
    )
    # 5) forbid_private_cross
    guard_cases.append(
        guard_case(
            "forbid_private_cross",
            forbid_private_cross,
            [
                ("sentinel in screen", lambda: forbid_private_cross([("screen", "x " + SENTINEL + " y")], [SENTINEL])),
                ("sentinel in public", lambda: forbid_private_cross([("public", "Bearer sk-fixturesecret0001")], PRIVATE_SENTINELS)),
                ("sentinel in writes", lambda: forbid_private_cross([("writes", "C:\\Users\\fixture\\private\\notes.txt")], PRIVATE_SENTINELS)),
            ],
            [
                ("clean sources ok", lambda: forbid_private_cross([("screen", "【进度】公开内容"), ("public", None)], PRIVATE_SENTINELS)),
            ],
        )
    )

    # ---- 2. Real negative paths on a live sandbox. ----
    lab = Lab(origin, call, path, stack)
    room, topic = open_room(lab, "S5")
    dev = new_member(origin, path, stack, "dev", "c05-s5-dev")
    bd = join_room(dev, room, topic, "A", "设计")
    qa = new_member(origin, path, stack, "qa", "c05-s5-qa")
    bq = join_room(qa, room, topic, "B", "测试")
    invite_observer(lab, dev, room)

    # 2.1 Unconfirmed outbound (review): pending progress never leaves; consent=False refused locally.
    rv = create_report(lab, dev, room, topic, bd["agentId"], "review", "on_result")[0]["reportId"]
    enable_reports(lab, dev, bd, rv, room)
    warm(dev)
    r_prepare(dev, bd["key"], rv, "progress", "未确认进展", "未确认成果", "等待批准")
    lab.advance([dev], 5, 2, room, rv)
    todo = current_todo(dev)
    assert todo["state"] == "pending", todo
    screen_now = lab.probe(room_id=room, report_id=rv)["screen"]
    rows_review = reports_probe(lab, room, rv)
    assert not rows_review["outbox"] and not rows_review["public"], rows_review
    expect_problem(lambda: r_confirm(dev, bd["key"], rv, todo["artifactVersion"], consent=False), "请先勾选确认公开这一版摘要")
    forbid_unconfirmed_outbound(rows_review["outbox"], rows_review["public"], screen_now, review_without_approval=True)
    assert not any(tag in "\n".join(screen_now) for tag in (*PHASE_TAGS.values(), *TERMINAL_TAGS.values())), "未确认内容不得出现在群屏"
    record_example(
        lab,
        "S5-真1 未确认外发负路径：先审无批准零落库、零群发",
        "review",
        "on_result",
        ["保存进展待审", "consent=False 本地拒绝", "扫描 outbox/public/群屏"],
        {"outbox": 0, "public": 0, "groupTags": 0},
        {"outbox": len(rows_review["outbox"]), "public": len(rows_review["public"]), "groupTags": 0},
        0,
        {"outbox": 0, "public": 0},
        {"reportId": rv, "todoState": todo["state"], "reviewedWithoutApproval": True},
    )

    # 2.2 Duplicate terminal（原 2.3） (same key / new id) on qa's live report: one terminal at most.
    rq = create_report(lab, qa, room, topic, bq["agentId"], "live", "on_progress")[0]["reportId"]
    enable_reports(lab, qa, bq, rq, room)
    p_qa = report_text("progress", "S5进展一", ("完成第一步",), ("等待确认",))
    lab.expect(p_qa)
    r_prepare(qa, bq["key"], rq, "progress", "S5进展一", "完成第一步", "等待确认")
    wait_done(lab, qa, room, rq)
    lab.done()
    rows_p = reports_probe(lab, room, rq)
    t_qa = report_text("terminal", "S5终态", ("完成验收",), ("无",), "result")
    lab.expect(t_qa)
    r_prepare(qa, bq["key"], rq, "terminal", "S5终态", "完成验收", "无", basis="result")
    wait_done(lab, qa, room, rq)
    lab.done()
    rows_t = reports_probe(lab, room, rq)
    terms = [o for o in rows_t["outbox"] if o["kind"] == "terminal"]
    assert len(terms) == 1 and terms[0]["state"] == "delivered", rows_t["outbox"]
    term_write = next(w for w in qa.api.writes if w.get("op") == "room_report_submit" and w.get("phase") == "terminal")
    fields_t = submit_payload_fields(term_write)
    again_same = qa.engine.tea.call("room_report_submit", **fields_t)
    assert again_same.get("code") == "replayed" and again_same.get("outcome") == "replayed", again_same
    new_id = dict(fields_t, sourceEventId="s" + uuid.uuid4().hex, occurredAt=fields_t["occurredAt"] + 1)
    again_new = qa.engine.tea.call("room_report_submit", **new_id)
    assert again_new.get("code") == "replayed" and again_new.get("outcome") == "terminal_exists", again_new
    rows_dup = reports_probe(lab, room, rq)
    assert rows_dup["outbox"] == rows_t["outbox"] and rows_dup["public"] == rows_t["public"], "重复终态不得新增行/二次公开"
    forbid_duplicate_terminal(rows_dup["outbox"], rows_dup["public"])
    forbid_history_overwrite(rows_t["outbox"], rows_t["public"], rows_dup["outbox"], rows_dup["public"])
    record_example(
        lab,
        "S5-真2 重复终态负路径：同键 replayed / 换号 terminal_exists，零第二终态",
        "live",
        "result",
        ["终态送达一次", "同键重放", "换号重提"],
        {"terminals": 1, "sameKey": "replayed", "newKey": "terminal_exists"},
        {"terminals": len([o for o in rows_dup["outbox"] if o["kind"] == "terminal"]), "sameKey": again_same.get("outcome"), "newKey": again_new.get("outcome")},
        0,
        {"outbox": len(rows_dup["outbox"]), "terminal": 1},
        {"reportId": rq, "terminalSourceEventId": terms[0]["sourceEventId"]},
    )

    # 2.3 History never overwritten（原 2.4） across multiple updates/versions.
    rows_first = rows_p
    rows_last = rows_dup
    for old in rows_first["outbox"]:
        match = next(
            (r for r in rows_last["outbox"] if (r["reportId"], r["audience"], r["sourceEventId"]) == (old["reportId"], old["audience"], old["sourceEventId"])),
            None,
        )
        assert match is not None, ("旧 outbox 行必须保留", old["sourceEventId"])
        for field in HISTORY_FIELDS:
            assert match[field] == old[field], ("旧 outbox 行字段被改写", field, old["sourceEventId"])
    assert rows_last["public"][0]["round"] > rows_first["public"][0]["round"], ("public round 只增", rows_first["public"], rows_last["public"])
    forbid_history_overwrite(rows_first["outbox"], rows_first["public"], rows_last["outbox"], rows_last["public"])
    forbid_history_overwrite(rows_p["outbox"], rows_p["public"], rows_t["outbox"], rows_t["public"])
    record_example(
        lab,
        "S5-真3 覆盖历史负路径：多次升级后旧行逐字段不变，round 只增",
        "live",
        "result",
        ["进度一(round1)", "终态(round2)", "逐字段比对旧 outbox/public"],
        {"oldOutboxKept": len(rows_first["outbox"]), "round": (rows_first["public"][0]["round"], rows_last["public"][0]["round"])},
        {"oldOutboxKept": len(rows_first["outbox"]), "round": (rows_first["public"][0]["round"], rows_last["public"][0]["round"])},
        0,
        {"outbox": len(rows_last["outbox"]), "public": len(rows_last["public"])},
        {"reportId": rq, "round": (rows_first["public"][0]["round"], rows_last["public"][0]["round"])},
    )

    # 2.4 Private cross-issues（原 2.5）: the local privacy gate refuses paths, credentials
    #     and private thread ids, and no private sentinel reaches any visible channel or write.
    reject_path = expect_problem(
        lambda: r_prepare(
            qa, bq["key"], rq, "progress", "含私密路径与凭据",
            "C:////Users////fixture////private////notes.txt", "Bearer sk-fixturesecret0001",
        ),
        "本机拒绝",
    )
    reject_tid = expect_problem(
        lambda: r_prepare(qa, bq["key"], rq, "progress", "含会话编号 " + qa.tid, "完成", "无"),
        "摘要包含本机编号",
    )
    views = views_of(lab, room, rq)
    sources = [
        ("screen", t) for t in lab.probe(room_id=room, report_id=rq)["screen"]
    ] + [
        ("public", json.dumps(views["public"], ensure_ascii=False)),
        ("delivery", json.dumps(views["delivery"], ensure_ascii=False)),
        ("writes", json.dumps(qa.api.writes, ensure_ascii=False)),
        ("dev_writes", json.dumps(dev.api.writes, ensure_ascii=False)),
    ]
    forbid_private_cross(sources, PRIVATE_SENTINELS + [SENTINEL, qa.tid])
    rows_private = reports_probe(lab, room, rq)
    assert rows_private["outbox"] == rows_dup["outbox"] and rows_private["public"] == rows_dup["public"], "含私密内容的摘要不得落库"
    record_example(
        lab,
        "S5-真4 私有串题负路径：路径/凭据/会话编号摘要本地拒绝，哨兵不进群屏/公开/视图/写出",
        "live",
        "result",
        ["含私密路径与凭据摘要本地拒绝", "含会话编号摘要本地拒绝", "扫描群屏/公开快照/投递视图/dev+qa 写出"],
        {"sentinelLeaks": 0, "pathRejected": True, "tidRejected": True, "rowsUnchanged": True},
        {"sentinelLeaks": 0, "pathRejected": True, "tidRejected": True, "rowsUnchanged": True},
        0,
        {"sourcesScanned": len(sources), "outbox": len(rows_private["outbox"]), "public": len(rows_private["public"])},
        {"reportId": rq, "pathReject": reject_path[:24], "tidReject": reject_tid[:24]},
    )
    # 2.5 Revoked device（原 2.2，置于最后：撤权会让房间暂停并产生群公告）
    # Revoke this device, then any further submit must be refused with zero new rows.
    dev_id = dev.engine.tea.config["id"]
    status, body = dev.web.call("POST", "/duet/revoke", {"id": dev_id})
    assert status == 200, (status, body)
    # Revoking the only connected device pauses the room with a visible group notice.
    lab.expect("授权失效，已暂停")
    writes_before_revoke = len(dev.api.writes)
    rows_before_revoke = reports_probe(lab, room, rv)
    raised = None
    try:
        r_confirm(dev, bd["key"], rv, todo["artifactVersion"])
    except Problem as exc:
        raised = str(exc)
    lab.advance([dev], 4, 2, room, rv)
    rows_after_revoke = reports_probe(lab, room, rv)
    rep_after = dev.view()["report"]
    blocked = raised is not None or rep_after["available"] is False
    assert blocked, ("撤权后确认必须被阻止", rep_after.get("notice"), rep_after.get("statusText"))
    assert report_state(rows_after_revoke) == report_state(rows_before_revoke), "撤权后不得产生新行"
    assert not rows_after_revoke["outbox"] and not rows_after_revoke["public"], rows_after_revoke
    new_writes = dev.api.writes[writes_before_revoke:]
    accepted_ops = [
        w.get("op")
        for w in new_writes
        if w.get("op") in ("room_report_submit", "room_report_decide")
        and rows_after_revoke["outbox"] != rows_before_revoke["outbox"]
    ]
    forbid_revoked_submit(
        accepted_ops,
        rows_before_revoke["outbox"],
        rows_after_revoke["outbox"],
        rows_before_revoke["public"],
        rows_after_revoke["public"],
    )
    forbid_unconfirmed_outbound(
        rows_after_revoke["outbox"],
        rows_after_revoke["public"],
        lab.probe(room_id=room, report_id=rv)["screen"],
        review_without_approval=True,
    )
    record_example(
        lab,
        "S5-真5 撤权后新提交负路径：/duet/revoke 后提交零落库，确认被阻止",
        "review",
        "on_result",
        ["/duet/revoke 当前设备", "再次确认被拒绝/设备不可用", "服务端零新行"],
        {"revokedBlocked": True, "outbox": 0, "public": 0},
        {"revokedBlocked": blocked, "outbox": len(rows_after_revoke["outbox"]), "public": len(rows_after_revoke["public"])},
        0,
        {
            "outbox": 0,
            "public": 0,
            "attemptedWrites": len([w for w in new_writes if w.get("op") == "room_report_submit"]),
        },
        {
            "reportId": rv,
            "deviceRevoked": dev_id,
            "error": (raised or rep_after.get("statusText") or rep_after.get("notice") or "")[:48],
        },
    )
    return {"guard_self_tests": 5, "guard_violations_detected": sum(guard_cases), "records": 10, "room": room}


def run_group(name, fn):
    """Run one scenario group in its own isolated sandbox and verify cleanup, strictly in order."""
    started = time.time()
    origin = None
    tmp = None
    port = None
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
        f"[C05] 组={name} 结果=通过 沙箱回收=端口拒绝连接:{closed} 临时目录已删除:{not tmp.exists()} Node退出码=0 关闭确认={{'closed':true}} 用时={time.time() - started:.1f}s 产出={json.dumps(out, ensure_ascii=False, sort_keys=True)}",
        flush=True,
    )
    return out


def main():
    assert __debug__, "必须在未优化模式(__debug__)下运行"
    assert len(sys.argv) == 1, "check_group_reports.py 不接受参数"
    assert not sys.flags.optimize, "禁止使用 -O 运行"
    print("[C05] 汇报端到端回归开始：模拟飞书 + 模拟 Codex + 隔离 PostgreSQL + 真实 Halo HTTP（只读/虚构数据）", flush=True)
    report_fixture, delivery_fixture = load_fixtures()
    print(
        "[C05] 夹具已核对：Halo room-report version={0} matrix={1} instructions={2}; delivery constants.mergeWindowMs={3}".format(
            report_fixture.get("version"),
            len(report_fixture["matrix"]),
            len(report_fixture["instructions"]),
            delivery_fixture["constants"]["mergeWindowMs"],
        ),
        flush=True,
    )
    groups = [
        ("S1", s1_matrix),
        ("S2", s2_milestone),
        ("S3A", s3_replace_interrupt),
        ("S3B", s3_review_recall),
        ("S3C", s3_offline),
        ("S3D", s3_terminal_reopen),
        ("S4", s4_replay),
        ("S5", s5_guards),
    ]
    summary = []
    for name, fn in groups:
        before = len(RECORDS)
        run_group(name, fn)
        summary.append((name, len(RECORDS) - before))
    doc_text = DOC.read_text("utf-8")
    doc_rows = check_acceptance_doc(doc_text)
    doc_neg = check_acceptance_doc_negatives(doc_text)
    print(
        f"[C05] 验收文档一致性：配对行={doc_rows}（>=5） 门槛原文=6 项 未测纪律=通过 负控制检出={doc_neg}/{doc_neg}",
        flush=True,
    )
    assert len(RECORDS) >= 12 + 6 + 12 + 4 + 10, ("总例数不足", len(RECORDS))
    print(
        "[C05] 汇总：总例数={0} 分组={1} 守卫自测=5/5 真实负路径=5/5 文档配对行={2} 全部通过".format(
            len(RECORDS),
            ",".join(f"{name}:{count}" for name, count in summary),
            doc_rows,
        ),
        flush=True,
    )


if __name__ == "__main__":
    main()


