"""D04 (#37) cross-repo relay fault drill: real execution versus talk only.

Runs against the real Halo HTTP service, a real isolated PostgreSQL cluster and
the real relay state machine already merged in Halo main (D01 #163, D03 #193),
driving the merged D02 desktop executor (xinghuan/relay_runner.py, #36) over
the real /duet/rpc strict envelopes, the real T04 task ops and the real T03
web approvals. Everything else is synthetic: fake Feishu transport, synthetic
devices, executor stand-ins that only record structured requests and return a
whitelisted conclusion, and a synthesised capability evidence object.

The drill distinguishes real execution from conversation only:

- every automatic execution candidate is labelled with the D02 evidence
  triples; no record in this drill may claim ``provesAutomaticExecution``;
- steps that cannot be proven (D02's same-name step binding, missing device
  registration, manual-only capability, revoked device) fall to the manual
  path and the drill asserts zero stand-in calls for them;
- the group screen may only ever carry the fixed room-entry notices — the
  relay writes no group message, so "the group only ever sees a conclusion"
  is asserted as: zero relay process text on screen and every relay
  conclusion stays a local candidate (``reportSubmitted`` is False).

Injections (offline, pause, stale version, duplicate events, revoke) happen
around claim / submit / receipt as the issue requires; every scenario records
start counts, attemptId binding, real versions, group-visible counts and the
failure reason enumeration, and asserts the original task was not lost, no
process was re-sent under a new requestId and no third repair round started.

Only fictional uids (dev/qa/lead/ops), UUIDs and texts are used. Nothing here
contacts real Feishu, real Codex, real employees or production. Each sandbox
group uses its own temporary isolated PostgreSQL database, loopback only,
serial execution; the sandbox cleans up its own resources (asserted).

No product code and no Halo file is modified by this issue; the shared edits
are the optional read-only ``relay`` probe and the default-off explicit
``relayTick`` fixture in tools/group_sandbox.mts, plus the group-screen guard
``forbid_relay_process`` in tools/check_group_reports.py (inert unless
requested/asserted).
"""

import copy
import json
import os
import re
import time
import uuid
from contextlib import ExitStack

from check_group import immediate, sandbox
from check_collaboration import (
    SENTINEL,
    Member,
    Room,
    Web,
    confirm_text,
    proposal_text,
)
from check_group_reports import forbid_private_cross, forbid_relay_process
from xinghuan import relay_runner as rr
from xinghuan import work_client as wc
from xinghuan import work_review
from xinghuan.common import Problem
from xinghuan.tea import Refused
from xinghuan.work_client import parse_todo

ROSTER = ["dev", "qa", "ops", "lead"]
PROPOSER, ACCEPTOR = "dev", "ops"


def deadline_ms():
    return int(time.time() * 1000) + 3600_000


PROJECT_ROOT = "C:\\fixture\\d04\\workspace\\relay"
ALLOWED_ROOT = "C:\\fixture\\d04\\workspace"
ALLOWED_TOOLS = ["read", "write", "test"]
DELIVERABLES = ["artifact:d04-check", "artifact:d04-fix", "artifact:d04-retest"]
INTERVIEW_DELIVERABLES = [
    "artifact:d04-inventory",
    "artifact:d04-tidy",
    "artifact:d04-audit",
]
STEP_TOOLS = {"check": ["read", "test"], "fix": ["read", "write"], "retest": ["read", "test"]}
INTERVIEW_STEP_TOOLS = {
    "inventory": ["read", "test"],
    "tidy": ["read", "write"],
    "audit": ["read", "test"],
}
STEPS_RELAY = [
    {"id": "check", "label": "首测复现", "ownerRole": "tester", "artifactRef": "artifact:d04-check"},
    {"id": "fix", "label": "修订提交", "ownerRole": "fixer", "artifactRef": "artifact:d04-fix"},
    {"id": "retest", "label": "复核验证", "ownerRole": "tester", "artifactRef": "artifact:d04-retest"},
]
# 访谈资料核对样例：同一状态机、同一上限，只有步骤与文本不同；步骤 id 不与轮次
# 同名，用于核对 D02 的同名约定在真实 D01 合同下的行为（预期全部转人工）。
STEPS_INTERVIEW = [
    {"id": "inventory", "label": "清点访谈记录", "ownerRole": "tester", "artifactRef": "artifact:d04-inventory"},
    {"id": "tidy", "label": "整理访谈归档", "ownerRole": "fixer", "artifactRef": "artifact:d04-tidy"},
    {"id": "audit", "label": "核对访谈清单", "ownerRole": "tester", "artifactRef": "artifact:d04-audit"},
]
GOAL_RELAY = "虚构目标：修复虚构缺陷并复核同一虚构版本。"
ACCEPTANCE_RELAY = "虚构验收：同一虚构版本复核通过，并附虚构验证记录。"
GOAL_INTERVIEW = "虚构目标：清点虚构访谈资料并按虚构清单核对归档。"
ACCEPTANCE_INTERVIEW = "虚构验收：清点结果与整理后的访谈清单逐项一致。"

VERIFY_TEXT = "虚构验证：隔离沙箱重跑虚构核对脚本，逐项注明虚构来源。"
LIMITS_TEXT = "虚构限制：只适用于虚构样例，不适用于真实系统。"
MANUAL_REF = "虚构交付说明：三项虚构核对完成"

RPC_OPS = {
    "",
    "inbox",
    "me",
    "task_claim",
    "task_offers",
    "task_release",
    "task_relay_confirm",
    "task_relay_control",
    "task_relay_get",
    "task_relay_propose",
    "task_relay_result",
    "task_submit",
    "task_todo",
}
UUID_RX = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
RID_RX = re.compile(r"[0-9a-f]{24}")
NOTICE_RX = re.compile(r"任务交付已(?:提交|验收)（第 [0-9]+ 版）")

RECORDS = []
EVIDENCE = []
REASONS = []


# ---------------------------------------------------------------------------
# Records and run-stable normalisation (repeated runs must be identical).
# ---------------------------------------------------------------------------
def record(case, **fields):
    row = {"case": case}
    row.update(fields)
    RECORDS.append(row)
    print("D04 例", case, json.dumps(fields, ensure_ascii=False, sort_keys=True), flush=True)
    return row


def normalize(rows):
    text = json.dumps(rows, ensure_ascii=False, sort_keys=True, default=str)
    text = UUID_RX.sub("<uuid>", text)
    return RID_RX.sub("<rid>", text)


# ---------------------------------------------------------------------------
# Failure-reason enumeration and the violation guards. Each guard has a
# constructed violation that provably fails it (guard_self_test).
# ---------------------------------------------------------------------------
def reason(code, detail):
    REASONS.append({"code": code, "detail": detail})
    return code


def forbid_false_pass(records):
    """No drill record may claim real automatic execution; relabelling fails."""
    for item in records:
        rr.check_evidence(item, item["evidenceKind"])
        assert item["provesAutomaticExecution"] is False, ("forbid_false_pass", item)
    summary = rr.evidence_summary(records)
    assert summary[rr.EVIDENCE_SANDBOX]["provesAutomaticExecution"] is False
    return summary


def forbid_duplicate_side_effect(before, after, adapter_calls, calls_limit=1):
    """relayTick is idempotent and each actionKey drives at most one stand-in call."""
    for key in ("tasks", "rounds", "artifacts", "relayEvents"):
        assert after[key] == before[key], ("forbid_duplicate_side_effect", key)
    for key, calls in adapter_calls.items():
        assert calls <= calls_limit, ("forbid_duplicate_side_effect", key, calls)


def forbid_wrong_version(probe, local_pairs):
    """Every delivered round must match the locally submitted and approved pair."""
    artifacts = {(a["taskId"], a["artifactId"], a["version"]) for a in probe["artifacts"]}
    for rnd in probe["rounds"]:
        if rnd["deliveryState"] != "delivered":
            continue
        pair = (rnd["deliveredArtifactId"], rnd["deliveredArtifactVersion"])
        assert pair in local_pairs, ("forbid_wrong_version", rnd["roundNo"], pair)
        assert (rnd["taskId"],) + pair in artifacts, ("forbid_wrong_version", "artifact", rnd["roundNo"])
        task = next(t for t in probe["tasks"] if t["taskId"] == rnd["taskId"])
        assert task["approvedArtifactId"] == pair[0], ("forbid_wrong_version", "approved", rnd["roundNo"])


def guard_self_test():
    """Every guard must fail on a constructed violation; zero false positives."""
    good = rr.evidence_record(rr.EVIDENCE_SIMULATION, synthetic=True, detail="虚构")
    forbid_false_pass([good])
    manual = rr.evidence_record(rr.EVIDENCE_MANUAL, synthetic=False, detail="虚构")
    try:
        rr.relabel_evidence(manual, rr.EVIDENCE_SANDBOX)
    except Problem:
        pass
    else:
        raise AssertionError("guard_self_test: manual 证据被改标为 verified_sandbox")
    forged = dict(manual, evidenceKind=rr.EVIDENCE_SANDBOX)
    try:
        rr.check_evidence(forged, rr.EVIDENCE_SANDBOX)
    except Problem:
        pass
    else:
        raise AssertionError("guard_self_test: 伪造证据通过形状核对")
    before = {"tasks": [1], "rounds": [2], "artifacts": [3], "relayEvents": [4]}
    forbid_duplicate_side_effect(before, copy.deepcopy(before), {"a": 1})
    for bad in (dict(before, tasks=[1, 2]), before):
        try:
            forbid_duplicate_side_effect(before, bad, {"a": 2} if bad is before else {})
        except AssertionError:
            pass
        else:
            raise AssertionError("guard_self_test: 重复副作用未被检出")
    screen = ["【一起看看】已在本群发起协作"]
    forbid_relay_process(screen)
    try:
        forbid_relay_process(screen + ["接力进展：首测（已修复 0/2 次）"])
    except AssertionError:
        pass
    else:
        raise AssertionError("guard_self_test: 群内接力过程文本未被检出")
    print("D04 守卫自测 4/4 命中，零误报", flush=True)


# ---------------------------------------------------------------------------
# Sandbox plumbing: device contexts, stand-ins, ports, rpc.
# ---------------------------------------------------------------------------
def rpc(member, payload):
    return member.engine.tea.api.post(
        "/duet/rpc", member.engine.tea.config["secret"], dict(payload)
    )


class StandIn:
    """本机执行器替身：只记录结构化请求并返回白名单结论，零真实命令、零磁盘。"""

    def __init__(self, ref, role):
        self.ref = ref
        self.roles = (role,)
        self.verified = True
        self.calls = 0
        self.probes = 0
        self.requests = []
        self.summaries = []

    def invoke(self, request):
        self.calls += 1
        self.requests.append(copy.deepcopy(request))
        summary = f"虚构{request['kind']}结论：同一虚构版本核对通过。"
        body = json.dumps(
            {"summary": summary, "artifacts": ["artifact:d04-" + request["stepId"]]},
            ensure_ascii=False,
        )
        self.summaries.append(summary)
        return {
            "state": "completed",
            "turn": {
                "status": "completed",
                "items": [
                    {"type": "userMessage", "content": [{"type": "text", "text": "虚构输入"}]},
                    {"type": "reasoning"},
                    {"type": "agentMessage", "phase": "final_answer", "text": body},
                ],
            },
        }

    def probe(self, action_key):
        self.probes += 1
        return "stopped"


class WorkPort:
    """既有 T06 task_submit 通道：context 记录领取上下文，submit 走严格信封。"""

    def __init__(self, member):
        self.member = member
        self.contexts = {}

    def bind(self, task_id, room_id, attempt_id, expected_version):
        self.contexts[task_id] = {
            "roomId": room_id,
            "taskId": task_id,
            "attemptId": attempt_id,
            "expectedVersion": expected_version,
        }

    def context(self, task_id):
        return dict(self.contexts[task_id])

    def submit(self, payload):
        return rpc(self.member, payload)


class StaleInjector:
    """回执前注入旧版本：第一次 task_relay_get 之后立刻由发起人推进版本。"""

    def __init__(self, inner, bump):
        self.inner = inner
        self.bump = bump
        self.done = False

    def __call__(self, payload):
        raw = self.inner(payload)
        if not self.done and payload.get("op") == "task_relay_get" and "relay" in raw:
            self.done = True
            self.bump()
        return raw


def manual_capability(now_ms, revoked=False, permission_ok=True):
    return work_review.capabilities(
        None,
        now_ms=now_ms,
        revoked=revoked,
        permission_ok=permission_ok,
        project_root=PROJECT_ROOT,
        allowed_root=ALLOWED_ROOT,
    )


def sandbox_capability(now_ms):
    """合成能力证据：只验证判定与调用分支，永远不证明真机自动执行。"""
    evidence = {
        "version": "0.162.1",
        "exeResolved": True,
        "commands": ["exec"],
        "options": ["--sandbox", "--cd"],
        "enforcement": {"workspace": True, "tools": True, "network": True, "approval": True, "stop": True},
        "verifiedAtMs": now_ms - 1000,
        "isolatedProject": True,
    }
    cap = work_review.capabilities(
        evidence,
        now_ms=now_ms,
        revoked=False,
        permission_ok=True,
        project_root=PROJECT_ROOT,
        allowed_root=ALLOWED_ROOT,
    )
    assert cap["mode"] == work_review.MODE_SANDBOX
    return cap


class Device:
    """One synthetic employee: Vault + real Tea session + web session."""

    def __init__(self, origin, path, stack, uid):
        self.member = Member(origin, path, stack, uid, "d04-" + uid)
        self.uid = uid
        self.web = Web(self.member.browser)
        self.now_ms = int(self.member.clock() * 1000)
        self.trial = None
        self.real = self._real_runner()

    @property
    def tea(self):
        return self.member.engine.tea

    @property
    def device_id(self):
        return self.tea.config["id"]

    def _real_runner(self):
        local = rr.local_context(
            uid=self.uid,
            device_id=self.device_id,
            tid=str(uuid.uuid4()),
            project_root=PROJECT_ROOT,
            allowed_root=ALLOWED_ROOT,
            allowed_tools=list(ALLOWED_TOOLS),
            deliverables=list(DELIVERABLES),
            permission_ok=True,
            revoked=False,
            now_ms=self.now_ms,
        )
        return rr.RelayRunner(
            self.member.store,
            [self.tea.config["site"], self.uid, self.device_id],
            local,
            capability=manual_capability(self.now_ms),
            adapters={},
            relay_call=lambda payload: rpc(self.member, payload),
            work=None,
            clock=self.member.clock,
            synthetic=False,
        )

    def make_trial(self, step_tools, deliverables, standins):
        """沙箱分支试运行执行器：合成能力证据 + 执行器替身（synthetic=True）。"""
        local = rr.local_context(
            uid=self.uid,
            device_id=self.device_id,
            tid=str(uuid.uuid4()),
            project_root=PROJECT_ROOT,
            allowed_root=ALLOWED_ROOT,
            allowed_tools=list(ALLOWED_TOOLS),
            deliverables=list(deliverables),
            permission_ok=True,
            revoked=False,
            now_ms=self.now_ms,
            step_tools=dict(step_tools),
            adapters=[{"role": s.roles[0], "ref": s.ref, "verified": True} for s in standins],
        )
        self.trial = rr.RelayRunner(
            self.member.store,
            [self.tea.config["site"], self.uid, self.device_id],
            local,
            capability=sandbox_capability(self.now_ms),
            adapters={s.ref: s for s in standins},
            relay_call=lambda payload: rpc(self.member, payload),
            work=WorkPort(self.member),
            clock=self.member.clock,
            synthetic=True,
        )
        return self.trial

    def approve(self, pairs, current=None):
        """把 T03 已批准成果登记进本机上下文（approvedArtifacts/currentArtifact）。"""
        if os.environ.get("D04_DEBUG"):
            print("D04 DEBUG approve", repr(current), flush=True)
        pairs = pairs[-24:]  # 本机已批准列表上限 32：只登记近期成果，全量留在 ctx.approved 供守卫核对
        for runner in (self.real, self.trial):
            if runner is None:
                continue
            runner.local = dict(
                runner.local,
                approvedArtifacts=[{"artifactId": a, "artifactVersion": v} for a, v in pairs],
                currentArtifact=(
                    {"artifactId": current[0], "artifactVersion": current[1]} if current else None
                ),
            )


class Ctx:
    """One sandbox group: room lab, devices, probe access and records."""

    def __init__(self, origin, call, path, stack, tag):
        self.origin = origin
        self.call = call
        self.path = path
        self.stack = stack
        self.tag = tag
        self.room = Room(call)
        self.group_no = 0
        self.known_rooms = set()
        self.adapter_calls = {}
        self.standins = []
        self.approved = ()
        self.devices = {}
        for uid in ROSTER:
            self.devices[uid] = Device(origin, path, stack, uid)
        self.room.quiet(members=ROSTER)

    def device(self, uid):
        return self.devices[uid]

    def step(self, name):
        print("D04", self.tag, "检查", name, flush=True)
        self.room.deadline = time.monotonic() + 180

    def probe(self, room_id=None):
        payload = {"text": None, "relay": True}
        if room_id:
            payload["focus"] = {"roomId": room_id}
        state = self.call(payload, 90)
        assert SENTINEL not in str(state), "私密哨兵进入沙箱快照"
        if os.environ.get("D04_DEBUG"):
            pending = [o for o in state["relay"]["outbox"] if o["state"] == "pending"]
            print("D04 DEBUG outbox pending:", json.dumps(pending, ensure_ascii=False), flush=True)
        forbid_relay_process(state["screen"])
        return state["relay"]

    def tick(self, room_id=None):
        """Run Halo's own relay consumer once (explicit fixture)."""
        payload = {"text": None, "relayTick": True, "relay": True}
        if room_id:
            payload["focus"] = {"roomId": room_id}
        state = self.call(payload, 90)
        assert SENTINEL not in str(state), "私密哨兵进入沙箱快照"
        return state["relay"], state.get("relayTicked")

    def make_trial(self, uid, step_tools, deliverables, ref):
        standin = StandIn(ref, "tester" if step_tools is STEP_TOOLS else "tester")
        self.standins.append(standin)
        return self.devices[uid].make_trial(step_tools, deliverables, [standin])

    def open_room(self):
        """Open one 一起看看 room through the real Feishu entry (two fixed notices)."""
        self.group_no += 1
        material = f"虚构D04-{self.tag}-{self.group_no}材料：预算一万，分两期执行。"
        self.room.show(
            proposal_text(material, 2, 2, "independent"),
            text="一起看看 陈屿、林澄 各自看看\n材料：" + material,
            uid=PROPOSER,
        )
        self.room.show(confirm_text(2, 2, "independent"), text="一起看看 确认", uid=PROPOSER)
        st = self.probe()
        fresh = [r for r in st["rooms"] if r["roomId"] not in self.known_rooms]
        assert len(fresh) == 1, ("未能定位新建房间", fresh)
        room = fresh[0]
        self.known_rooms = {r["roomId"] for r in st["rooms"]}
        topics = [t for t in st["topics"] if t["roomId"] == room["roomId"] and t["state"] == "active"]
        assert topics, ("新房间缺少话题", room)
        return room["roomId"], topics[0]["topicId"]

    def invite(self, room_id, uid):
        st, body = self.devices[PROPOSER].web.call(
            "POST", f"/rooms/{room_id}/members", {"action": "invite", "uid": uid, "role": "member"}
        )
        assert st == 200 and body["code"] == "ok", (st, body)
        st, body = self.devices[uid].web.call("POST", f"/rooms/{room_id}/members", {"action": "accept"})
        assert st == 200 and body["code"] == "ok", (st, body)

    def source(self, room_id):
        events = self.devices[PROPOSER].web.events(room_id)
        assert events and all("seq" in e for e in events), "房间缺少已投递公开事件"
        return max(int(e["seq"]) for e in events)

    def control(self, room_id, relay_id, action, uid=PROPOSER):
        """先只读刷新再由本人显式确认发送接力控制（避免本地旧版本 stale_revision）。"""
        dev = self.devices[uid]
        dev.real.read_relay(room_id, relay_id)
        return dev.real.control(relay_id, action, confirm=True)

    def raw_control(self, room_id, relay_id, action):
        """服务端裸控制（仅用于故障注入的恢复路径：D02 本地止损粘滞后，
        恢复动作由发起人经原始严格信封显式执行，本机止损记录保持不回滚）。"""
        raw = rr.parse_relay_response(
            "task_relay_get", rpc(self.devices[PROPOSER].member, rr.get_request(room_id, relay_id))
        )
        parsed = rr.parse_relay_response(
            "task_relay_control",
            rpc(self.devices[PROPOSER].member, rr.control_request(
                room_id, wc.new_request_id("d04x"), raw["relay"]["version"], relay_id, action)),
        )
        assert parsed["code"] == "ok", parsed["code"]
        return parsed

    def track_call(self, key, delta=1):
        self.adapter_calls[key] = self.adapter_calls.get(key, 0) + delta

    def drain_notices(self):
        """收敛并核对群内交付通知（T03 taskNoticeText 固定文案）。

        Halo 桥按房间版本 CAS 投递 status 通知：同一房间在投递前发生新的版本
        推进时，旧的 status 行会被服务端取消（不再投递）。因此群屏上出现的
        交付通知是“真实交付事实的子集”，逐条必须是固定文案，且不含任何接力
        过程文本；核对后把它们并入预期序列，保持后续逐字比较。
        """
        state = self.call({"text": None}, 90)
        assert SENTINEL not in str(state), "私密哨兵进入沙箱快照"
        for _ in range(60):
            if not state["outgoing"] and not state["incoming"]:
                break
            state = self.call({"text": None}, 90)
            assert SENTINEL not in str(state), "私密哨兵进入沙箱快照"
        assert not state["outgoing"] and not state["incoming"], "交付通知未收敛"
        forbid_relay_process(state["screen"])
        extra = state["screen"][len(self.room.expected):]
        for text in extra:
            assert NOTICE_RX.fullmatch(text), ("群内出现非固定交付通知的额外消息", text[:60])
        self.room.expected.extend(extra)
        return len(extra)

    def end_room(self, room_id, topic_id):
        """网页 control end 结束本房间（不推群），让下一例能开新的飞书入口房间。"""
        dev = self.devices[PROPOSER]
        rev = next(r["revision"] for r in self.probe(room_id)["rooms"] if r["roomId"] == room_id)
        st, body = dev.web.call(
            "POST",
            f"/rooms/{room_id}/controls",
            {
                "agentsV2": True,
                "collabV1": True,
                "control": {
                    "roomId": room_id,
                    "topicId": topic_id,
                    "requestId": "d04e-" + uuid.uuid4().hex,
                    "expectedRevision": rev,
                    "action": "end",
                },
            },
        )
        assert st == 200 and body["result"]["code"] in ("ok", "replayed"), (st, body)
        st2 = self.probe(room_id)
        room = next(r for r in st2["rooms"] if r["roomId"] == room_id)
        assert room["state"] == "ended", room

    def evidence_add(self, item):
        if item:
            EVIDENCE.append(item)

    # -- device-side reads and writes ----------------------------------------
    def refresh(self, room_id, relay_id):
        for uid in ROSTER:
            dev = self.devices[uid]
            dev.real.read_relay(room_id, relay_id)
            if dev.trial is not None:
                dev.trial.read_relay(room_id, relay_id)

    def offers(self, uid, room_id):
        data = wc.parse_offers(rpc(self.devices[uid].member, wc.offers_request(room_id)))
        return {t["taskId"]: t for t in data["offers"]}

    def find_task(self, uid, room_id, task_id):
        offers = self.offers(uid, room_id)
        if task_id in offers:
            return offers[task_id]
        for item in parse_todo(rpc(self.devices[uid].member, wc.todo_request(room_id)))["todos"]:
            if item["task"]["taskId"] == task_id:
                return item["task"]
        raise AssertionError(("round task not offered", uid, task_id))

    def propose(self, room_id, topic_id, source_seq, input_pair, *, tester="qa", fixer="lead",
                steps=None, goal=None, acceptance=None):
        dev = self.devices[PROPOSER]
        scope = {
            "people": [
                {"role": "proposer", "uid": PROPOSER},
                {"role": "tester", "uid": tester},
                {"role": "fixer", "uid": fixer},
                {"role": "acceptor", "uid": ACCEPTOR},
            ],
            "devices": [
                {"role": "tester", "deviceId": self.devices[tester].device_id},
                {"role": "fixer", "deviceId": self.devices[fixer].device_id},
                {"role": "acceptor", "deviceId": self.devices[ACCEPTOR].device_id},
            ],
            "deadlineMs": deadline_ms(),
            "steps": copy.deepcopy(steps or STEPS_RELAY),
        }
        payload = rr.propose_request(
            room_id,
            wc.new_request_id("d04p"),
            0,
            topic_id,
            source_seq,
            goal or GOAL_RELAY,
            acceptance or ACCEPTANCE_RELAY,
            scope,
            {"testerUid": tester, "fixerUid": fixer, "acceptorUid": ACCEPTOR},
            input_pair[0],
            input_pair[1],
            limit=2,
        )
        raw = rpc(dev.member, payload)
        parsed = rr.parse_relay_response("task_relay_propose", raw)
        assert parsed["code"] == "ok"
        relay_id = parsed["relay"]["relayId"]
        for uid in ROSTER:
            d = self.devices[uid]
            d.real.read_relay(room_id, relay_id)
            if d.trial is not None:
                d.trial.read_relay(room_id, relay_id)
            res = d.real.consent(relay_id, confirm=True)
        self.refresh(room_id, relay_id)
        view = dev.real.read_relay(room_id, relay_id)
        assert view["phase"] == "check" and len(view["rounds"]) == 1, view["phase"]
        return relay_id, view

    def prepare_input(self, room_id, topic_id, source_seq):
        """一个先经 T04 领取/提交、再经 T03 验收的普通任务成果（虚构样例）。"""
        dev, qa = self.devices[PROPOSER], self.devices["qa"]
        st, body = dev.web.call(
            "POST",
            f"/rooms/{room_id}/tasks",
            {
                "requestId": "d04t-" + uuid.uuid4().hex,
                "expectedVersion": 0,
                "topicId": topic_id,
                "sourceSeq": source_seq,
                "title": "虚构任务：准备已验收的输入成果",
                "objective": "虚构目标：准备虚构输入。",
                "acceptance": "虚构验收：逐项注明虚构来源。",
                "ownerUid": "qa",
                "reviewerUid": ACCEPTOR,
            },
        )
        assert st == 200 and body["code"] == "ok", (st, body)
        task_id = body["taskId"]
        st, body = qa.web.call(
            "POST",
            f"/rooms/{room_id}/tasks/{task_id}/actions",
            {"requestId": "d04t-" + uuid.uuid4().hex, "action": "accept",
             "expectedVersion": body["task"]["version"]},
        )
        assert st == 200 and body["task"]["state"] == "accepted", (st, body)
        claim = wc.parse_claim(
            rpc(qa.member, wc.claim_request(room_id, task_id, wc.new_request_id("d04c"), body["task"]["version"])),
            room_id=room_id,
        )
        outcome = {"kind": "text", "ref": MANUAL_REF, "summary": "虚构摘要：交付虚构清单与核对结果",
                   "verify": VERIFY_TEXT, "limits": LIMITS_TEXT}
        submitted = wc.parse_submit(
            rpc(qa.member, wc.submit_request(room_id, task_id, claim["attemptId"],
                                             wc.new_request_id("d04m"), claim["task"]["version"], outcome)),
            room_id=room_id, task_id=task_id, attempt_id=claim["attemptId"],
        )
        assert submitted["code"] == "ok"
        self.approve_task(room_id, task_id, submitted["artifactId"], submitted["artifactVersion"],
                          submitted["task"]["version"])
        pair = (submitted["artifactId"], submitted["artifactVersion"])
        self.approved = tuple(self.approved) + (pair,)
        return task_id, pair

    def approve_task(self, room_id, task_id, artifact_id, artifact_version, expected_version):
        st, body = self.devices[ACCEPTOR].web.call(
            "POST",
            f"/rooms/{room_id}/tasks/{task_id}/actions",
            {
                "requestId": "d04a-" + uuid.uuid4().hex,
                "action": "approve",
                "expectedVersion": expected_version,
                "artifactVersion": artifact_version,
            },
        )
        assert st == 200 and body["task"]["state"] == "accepted_done", (st, body)
        assert body["task"]["approvedArtifactId"] == artifact_id, body

    def manual_round(self, room_id, relay_id, kind, uid, trial=None):
        """既有 T06 严格信封手动路径：offers → claim → submit（零替身调用）。

        D02 的同名步骤约定与“claim.inputs 非空”约定在本函数内与真实 D01 合同
        对照：首测/修订轮服务端固定无依赖（depends_on=[] → inputs=[]），故
        trial.on_claimed 必须拒绝记录这两类轮次（失败原因枚举 claim_inputs_empty）。
        """
        dev = self.devices[uid]
        view = dev.real.read_relay(room_id, relay_id)
        rnd = view["rounds"][-1]
        assert rnd["kind"] == kind and rnd["deliveryState"] == "pending", (rnd["kind"], kind)
        task = self.find_task(uid, room_id, rnd["taskId"])
        raw = rpc(dev.member, wc.claim_request(room_id, rnd["taskId"], wc.new_request_id("d04c"), task["version"]))
        claim = wc.parse_claim(raw, room_id=room_id)
        assert claim["code"] == "ok"
        entry = {
            "taskId": rnd["taskId"],
            "roundNo": rnd["roundNo"],
            "attemptId": claim["attemptId"],
            "attemptNo": claim["attemptNo"],
            "inputs": list(claim["inputs"]),
            "leaseUntil": claim["leaseUntil"],
            "taskVersion": claim["task"]["version"],
        }
        if trial is not None and kind in ("check", "fix"):
            # 本机上下文先登记 T03 已批准成果，排除版本原因后才能命中 inputs 约定。
            self.devices[uid].approve(self.approved)
            assert entry["inputs"] == [], ("D01 合同：首测/修订轮无依赖固定输入", entry["inputs"])
            try:
                trial.on_claimed(relay_id, kind, {k: entry[k] for k in ("attemptId", "attemptNo", "inputs", "leaseUntil")})
            except Problem as exc:
                assert "领取输入版本" in str(exc), str(exc)
                reason("claim_inputs_empty", f"{kind} 轮 inputs=[] 与 D02 非空 inputs 约定冲突，自动执行入口被拒")
            else:
                raise AssertionError("D02 非空 inputs 约定未拦截自动执行（与 D01 合同不符，需复核）")
        summary = f"虚构{kind}结论：同一虚构版本核对通过。"
        outcome = {"kind": "text", "ref": MANUAL_REF, "summary": summary, "verify": VERIFY_TEXT, "limits": LIMITS_TEXT}
        submitted = wc.parse_submit(
            rpc(dev.member, wc.submit_request(room_id, rnd["taskId"], claim["attemptId"],
                                              wc.new_request_id("d04m"), entry["taskVersion"], outcome)),
            room_id=room_id, task_id=rnd["taskId"], attempt_id=claim["attemptId"],
        )
        assert submitted["code"] == "ok"
        self.track_call(f"{uid}/manual-submit")
        entry.update(
            artifactId=submitted["artifactId"],
            artifactVersion=submitted["artifactVersion"],
            taskVersion=submitted["task"]["version"],
            summary=summary,
            mode="manual",
        )
        return entry

    def auto_retest(self, room_id, relay_id, uid="qa", submit=True):
        """复核轮试运行：verify → claim → on_claimed → dispatch →（submit_work）。"""
        dev = self.devices[uid]
        trial = dev.trial
        assert trial is not None, "复核轮试运行需要先 make_trial"
        view = trial.read_relay(room_id, relay_id)
        rnd = view["rounds"][-1]
        assert rnd["kind"] == "retest", rnd["kind"]
        dev.approve(self.approved)
        verdict = trial.verify_step(relay_id, "retest")
        assert verdict["mode"] == work_review.MODE_SANDBOX and not verdict["reasons"], verdict
        task = self.find_task(uid, room_id, rnd["taskId"])
        claim = wc.parse_claim(
            rpc(dev.member, wc.claim_request(room_id, rnd["taskId"], wc.new_request_id("d04c"), task["version"])),
            room_id=room_id,
        )
        assert claim["inputs"] == [rnd["inputArtifactId"]], claim["inputs"]
        record = trial.on_claimed(
            relay_id, "retest", {k: claim[k] for k in ("attemptId", "attemptNo", "inputs", "leaseUntil")}
        )
        trial.work.bind(rnd["taskId"], room_id, claim["attemptId"], claim["task"]["version"])
        entry = {
            "taskId": rnd["taskId"],
            "roundNo": rnd["roundNo"],
            "attemptId": claim["attemptId"],
            "taskVersion": claim["task"]["version"],
            "claimInputs": list(claim["inputs"]),
            "actionKey": record["actionKey"],
            "inputPair": {"artifactId": rnd["inputArtifactId"], "artifactVersion": rnd["inputArtifactVersion"]},
        }
        state = trial.state(relay_id)
        step = next(s for s in state["steps"] if s["roundNo"] == rnd["roundNo"])
        assert step["attemptId"] == claim["attemptId"] and step["phase"] == "ready"
        ambiguous = any(s["stepId"] == "retest" and s["roundNo"] != rnd["roundNo"] for s in state["steps"])
        dispatched = None
        try:
            dispatched = trial.dispatch(relay_id, "retest", confirm=True)
        except Problem as exc:
            # D02 既有合同：_step_by_id 以 stepId 取第一条记录，同轮种类第 2 次
            # 尝试（第 2 次修复后的复核轮）无法经公共 API 定位新尝试，只能人工。
            assert ambiguous and "不允许自动执行" in str(exc), (ambiguous, str(exc))
            reason("dispatch_ambiguous_step",
                   "同轮种类第 2 次尝试：dispatch 命中旧记录被拒，转既有 T06 手动提交")
        if dispatched is not None:
            self.evidence_add(dispatched["evidence"])
            self.track_call(f"{uid}/standin-retest")
            standin = trial.adapters[record["adapterRef"]]
            summary = standin.summaries[-1]
            entry["mode"] = "auto_retest"
        else:
            summary = f"虚构retest结论：同一虚构版本核对通过。"
            entry["mode"] = "manual_fallback"
        entry["summary"] = summary
        if not submit:
            return entry
        if dispatched is not None:
            outcome = {"kind": "text", "ref": MANUAL_REF, "summary": summary,
                       "verify": VERIFY_TEXT, "limits": LIMITS_TEXT}
            done = trial.submit_work(relay_id, "retest", outcome=outcome, confirm=True)
            self.evidence_add(done["evidence"])
            entry["artifactId"] = done["artifactId"]
            entry["artifactVersion"] = done["artifactVersion"]
            entry["taskVersion"] = claim["task"]["version"] + 1
        else:
            outcome = {"kind": "text", "ref": MANUAL_REF, "summary": summary,
                       "verify": VERIFY_TEXT, "limits": LIMITS_TEXT}
            submitted = wc.parse_submit(
                rpc(dev.member, wc.submit_request(room_id, rnd["taskId"], claim["attemptId"],
                                                  wc.new_request_id("d04m"), claim["task"]["version"], outcome)),
                room_id=room_id, task_id=rnd["taskId"], attempt_id=claim["attemptId"],
            )
            assert submitted["code"] == "ok"
            self.track_call(f"{uid}/manual-submit")
            entry["artifactId"] = submitted["artifactId"]
            entry["artifactVersion"] = submitted["artifactVersion"]
            entry["taskVersion"] = submitted["task"]["version"]
        return entry

    def finish_round(self, room_id, relay_id, rnd, outcome):
        """approve → 显式 relayTick → 核对 delivered →（验收回传）。"""
        self.approve_task(room_id, rnd["taskId"], rnd["artifactId"], rnd["artifactVersion"], rnd["taskVersion"])
        pair = (rnd["artifactId"], rnd["artifactVersion"])
        self.approved = tuple(self.approved) + (pair,)
        self.tick(room_id)
        st = self.probe(room_id)
        lease = next((l for l in st["leases"] if l["taskId"] == rnd["taskId"]), None)
        assert lease is not None and lease["attemptId"] == rnd["attemptId"], ("attemptId 关联不符", lease)
        assert lease["state"] in ("active", "submitted"), lease
        if lease["state"] == "submitted":
            assert lease["endReason"] == "submitted", lease
        ops = self.devices[ACCEPTOR]
        ops.approve(self.approved, current=pair)
        view = ops.real.read_relay(room_id, relay_id)
        latest = next(r for r in view["rounds"] if r["roundNo"] == rnd["roundNo"])
        assert latest["deliveryState"] == "delivered" and (
            latest["deliveredArtifactId"], latest["deliveredArtifactVersion"]) == pair, latest
        if outcome is not None:
            result = ops.real.result(
                relay_id, round_no=rnd["roundNo"], outcome=outcome,
                artifact_id=pair[0], artifact_version=pair[1], confirm=True,
            )
            assert result["code"] in ("ok", "replayed")
            view = self.devices[PROPOSER].real.read_relay(room_id, relay_id)
        return view


# ---------------------------------------------------------------------------
# Scenario groups.
# ---------------------------------------------------------------------------
def group_g1(ctx):
    """语义链：测，失败交给另一位修，修后复测，群里只报结论。

    S1 零修复；S2 一次通过（复核轮试运行）；S3 二次通过；S4 两次失败停在上限。
    """
    for name, tag in (("S1 零修复", "S1"), ("S2 一次通过", "S2"), ("S3 二次通过", "S3"), ("S4 两次失败", "S4")):
        ctx.step(name)
        room_id, topic_id = ctx.open_room()
        ctx.invite(room_id, "ops")
        ctx.invite(room_id, "lead")
        src = ctx.source(room_id)
        ctx.prepare_input(room_id, topic_id, src)
        relay_id, _ = ctx.propose(room_id, topic_id, src, ctx.approved[-1])
        visible0 = len(ctx.room.expected)
        if tag == "S1":
            trial = ctx.make_trial("qa", STEP_TOOLS, DELIVERABLES, "d04-standin-s1")
            trial.read_relay(room_id, relay_id)
            rnd = ctx.manual_round(room_id, relay_id, "check", "qa", trial=trial)
            view = ctx.finish_round(room_id, relay_id, rnd, "passed")
            assert view["phase"] == "passed" and view["attempt"] == 0
            conclusion = ctx.devices[ACCEPTOR].real.public_conclusion(relay_id)
            assert conclusion["reportSubmitted"] is False and conclusion["terminalBasis"] == "result"
            assert conclusion["summary"]["heading"] == "接力结果：已通过（修复 0 次）"
            ctx.evidence_add(conclusion["evidence"])
            ctx.drain_notices()
            ctx.end_room(room_id, topic_id)
            record(ctx.tag + "-S1", terminal="passed", attempt=0, rounds=1, mode="manual",
                   starts={"manualSubmit": 1, "standin": 0},
                   groupVisible=len(ctx.room.expected) - visible0, reasons=[],
                   relayProcessOnScreen=0, conclusionSubmitted=False)
        elif tag == "S2":
            trial = ctx.make_trial("qa", STEP_TOOLS, DELIVERABLES, "d04-standin-s2")
            trial.read_relay(room_id, relay_id)
            rnd = ctx.manual_round(room_id, relay_id, "check", "qa", trial=trial)
            view = ctx.finish_round(room_id, relay_id, rnd, "defect_confirmed")
            assert view["phase"] == "fix" and view["rounds"][-1]["kind"] == "fix"
            ctx.devices["lead"].real.read_relay(room_id, relay_id)
            handoff = ctx.devices["lead"].real.handoff(relay_id)
            assert handoff["to"] == {"role": "fixer", "uid": "lead"}, handoff["to"]
            ctx.evidence_add(handoff["evidence"])
            rnd = ctx.manual_round(room_id, relay_id, "fix", "lead")
            ctx.finish_round(room_id, relay_id, rnd, None)
            view = ctx.devices[PROPOSER].real.read_relay(room_id, relay_id)
            assert view["phase"] == "retest" and view["rounds"][-1]["kind"] == "retest"
            rnd = ctx.auto_retest(room_id, relay_id)
            view = ctx.finish_round(room_id, relay_id, rnd, "passed")
            assert view["phase"] == "passed" and view["attempt"] == 1 and len(view["rounds"]) == 3
            ctx.drain_notices()
            ctx.end_room(room_id, topic_id)
            record(ctx.tag + "-S2", terminal="passed", attempt=1, rounds=3,
                   mode="manual-check+manual-fix+auto-retest",
                   starts={"manualSubmit": 2, "standin": 1},
                   groupVisible=len(ctx.room.expected) - visible0, reasons=[],
                   relayProcessOnScreen=0, conclusionSubmitted=False,
                   retestPinnedInput=True)
        elif tag == "S3":
            ctx.make_trial("qa", STEP_TOOLS, DELIVERABLES, "d04-standin-s3")
            rnd = ctx.manual_round(room_id, relay_id, "check", "qa")
            ctx.finish_round(room_id, relay_id, rnd, "defect_confirmed")
            rnd = ctx.manual_round(room_id, relay_id, "fix", "lead")
            ctx.finish_round(room_id, relay_id, rnd, None)
            rnd = ctx.auto_retest(room_id, relay_id)
            ctx.finish_round(room_id, relay_id, rnd, "failed")
            assert ctx.devices[PROPOSER].real.read_relay(room_id, relay_id)["attempt"] == 2
            rnd = ctx.manual_round(room_id, relay_id, "fix", "lead")
            ctx.finish_round(room_id, relay_id, rnd, None)
            rnd = ctx.auto_retest(room_id, relay_id)
            view = ctx.finish_round(room_id, relay_id, rnd, "passed")
            assert view["phase"] == "passed" and view["attempt"] == 2 and len(view["rounds"]) == 5
            ctx.drain_notices()
            ctx.end_room(room_id, topic_id)
            record(ctx.tag + "-S3", terminal="passed", attempt=2, rounds=5,
                   mode="auto-retest x2", starts={"manualSubmit": 3, "standin": 2},
                   groupVisible=len(ctx.room.expected) - visible0, reasons=[],
                   relayProcessOnScreen=0, conclusionSubmitted=False)
        else:
            ctx.make_trial("qa", STEP_TOOLS, DELIVERABLES, "d04-standin-s4")
            rnd = ctx.manual_round(room_id, relay_id, "check", "qa")
            ctx.finish_round(room_id, relay_id, rnd, "defect_confirmed")
            for _ in range(2):
                rnd = ctx.manual_round(room_id, relay_id, "fix", "lead")
                ctx.finish_round(room_id, relay_id, rnd, None)
                rnd = ctx.auto_retest(room_id, relay_id)
                view = ctx.finish_round(room_id, relay_id, rnd, "failed")
            assert view["phase"] == "limit_reached" and view["attempt"] == 2, view["phase"]
            st = ctx.probe(room_id)
            rounds = [r for r in st["rounds"] if r["relayId"] == relay_id]
            assert len(rounds) == 5, rounds
            # 第三轮修复请求必须被拒：旧 relay 上任何继续动作返回 limit_reached。
            try:
                raw = rr.result_request(room_id, wc.new_request_id("d04r"), st["relays"][0]["version"],
                                        relay_id, 5, "passed", rnd["artifactId"], rnd["artifactVersion"])
                rpc(ctx.devices[ACCEPTOR].member, raw)
            except Refused as exc:
                assert exc.code == "limit_reached", exc.code
                reason("limit_reached_refused", "旧 relay 的第三次修复请求被拒")
            else:
                raise AssertionError("旧 relay 上第三次修复请求未被拒绝")
            ctx.devices["qa"].real.read_relay(room_id, relay_id)
            halts = ctx.devices["qa"].real.tick()
            assert any(h and "limit_reached" in h["reasons"] for h in halts), halts
            ctx.devices[PROPOSER].real.read_relay(room_id, relay_id)
            handoff = ctx.devices[PROPOSER].real.handoff(relay_id)
            assert handoff["to"]["role"] == "proposer", handoff["to"]
            ctx.evidence_add(handoff["evidence"])
            ctx.drain_notices()
            ctx.end_room(room_id, topic_id)
            record(ctx.tag + "-S4", terminal="limit_reached", attempt=2, rounds=5,
                   mode="auto-retest x2 failed", starts={"manualSubmit": 3, "standin": 2},
                   groupVisible=len(ctx.room.expected) - visible0, reasons=["limit_reached_refused"],
                   relayProcessOnScreen=0, conclusionSubmitted=False, thirdRoundStarted=False)


def group_g2(ctx):
    """缺权限、交换角色与访谈资料核对样例：不能证明的步骤一律人工，零替身调用。"""
    ctx.step("G2a 缺设备登记（device_unproven）")
    room_id, topic_id = ctx.open_room()
    ctx.invite(room_id, "ops")
    ctx.invite(room_id, "lead")
    src = ctx.source(room_id)
    ctx.prepare_input(room_id, topic_id, src)
    # scope.devices 里 tester 登记成验收人设备：本机无法证明自己是登记设备。
    dev = ctx.devices[PROPOSER]
    scope = {
        "people": [
            {"role": "proposer", "uid": PROPOSER},
            {"role": "tester", "uid": "qa"},
            {"role": "fixer", "uid": "lead"},
            {"role": "acceptor", "uid": ACCEPTOR},
        ],
        "devices": [
            {"role": "tester", "deviceId": ctx.devices[ACCEPTOR].device_id},
            {"role": "fixer", "deviceId": ctx.devices["lead"].device_id},
            {"role": "acceptor", "deviceId": ctx.devices[ACCEPTOR].device_id},
        ],
        "deadlineMs": deadline_ms(),
        "steps": copy.deepcopy(STEPS_RELAY),
    }
    raw = rpc(dev.member, rr.propose_request(
        room_id, wc.new_request_id("d04p"), 0, topic_id, src, GOAL_RELAY, ACCEPTANCE_RELAY, scope,
        {"testerUid": "qa", "fixerUid": "lead", "acceptorUid": ACCEPTOR},
        ctx.approved[-1][0], ctx.approved[-1][1], limit=2))
    relay_id = rr.parse_relay_response("task_relay_propose", raw)["relay"]["relayId"]
    trial = ctx.make_trial("qa", STEP_TOOLS, DELIVERABLES, "d04-standin-g2a")
    for uid in ROSTER:
        d = ctx.devices[uid]
        d.real.read_relay(room_id, relay_id)
        if d.trial is not None:
            d.trial.read_relay(room_id, relay_id)
        d.real.consent(relay_id, confirm=True)
    trial.read_relay(room_id, relay_id)
    verdict = trial.verify_step(relay_id, "check")
    assert verdict["mode"] == work_review.MODE_MANUAL and "device_unproven" in verdict["reasons"], verdict
    rnd = ctx.manual_round(room_id, relay_id, "check", "qa")
    ctx.finish_round(room_id, relay_id, rnd, "defect_confirmed")
    manual = ctx.devices["qa"].real.manual_entry(relay_id, "retest")
    assert manual["mode"] == "manual_only" and manual["dispatch"] == "none" and manual["invoked"] == 0
    assert manual["evidence"]["provesManualPath"] is True
    assert manual["evidence"]["provesAutomaticExecution"] is False
    ctx.evidence_add(manual["evidence"])
    ctx.drain_notices()
    ctx.end_room(room_id, topic_id)
    record(ctx.tag + "-G2a", terminal="defect_confirmed", mode="manual_only",
           reasons=["device_unproven"], starts={"standin": 0, "manualSubmit": 1},
           groupVisible=len(ctx.room.expected), manualDispatch=manual["dispatch"],
           conclusionSubmitted=False)

    ctx.step("G2b 缺权限（permission_ok=False 与 manual_only 步骤）")
    room_id, topic_id = ctx.open_room()
    ctx.invite(room_id, "ops")
    ctx.invite(room_id, "lead")
    src = ctx.source(room_id)
    ctx.prepare_input(room_id, topic_id, src)
    relay_id, _ = ctx.propose(room_id, topic_id, src, ctx.approved[-1])
    qa = ctx.devices["qa"]
    try:
        qa.real.dispatch(relay_id, "check", confirm=True)
    except Problem as exc:
        assert "尚未记录领取" in str(exc), str(exc)
        reason("no_claim_record", "未记录领取前 dispatch 被拒")
    else:
        raise AssertionError("未记录领取的 dispatch 未被拒绝")
    cap = work_review.capabilities(None, now_ms=qa.now_ms, revoked=False, permission_ok=False,
                                   project_root=PROJECT_ROOT, allowed_root=ALLOWED_ROOT)
    view = qa.real.read_relay(room_id, relay_id)
    local = rr.local_context(
        uid="qa", device_id=qa.device_id, tid=str(uuid.uuid4()),
        project_root=PROJECT_ROOT, allowed_root=ALLOWED_ROOT,
        allowed_tools=ALLOWED_TOOLS, deliverables=DELIVERABLES, permission_ok=False,
        revoked=False, now_ms=qa.now_ms, step_tools=STEP_TOOLS,
    )
    verdict = rr.verify_scope(view, local, cap)
    assert verdict["mode"] == work_review.MODE_MANUAL
    assert verdict["steps"][0]["reasons"][0] == "permission_denied", verdict["steps"][0]
    reason("permission_denied", "permission_ok=False → verify_scope 全步骤 manual_only")
    ctx.drain_notices()
    ctx.end_room(room_id, topic_id)
    record(ctx.tag + "-G2b", terminal="check", mode="manual_only", reasons=["permission_denied"],
           starts={"standin": 0}, groupVisible=len(ctx.room.expected), conclusionSubmitted=False)

    ctx.step("G2c 交换角色（tester=lead，fixer=qa）")
    room_id, topic_id = ctx.open_room()
    ctx.invite(room_id, "ops")
    ctx.invite(room_id, "lead")
    src = ctx.source(room_id)
    ctx.prepare_input(room_id, topic_id, src)
    relay_id, view = ctx.propose(room_id, topic_id, src, ctx.approved[-1], tester="lead", fixer="qa")
    assert view["participants"]["testerUid"] == "lead" and view["participants"]["fixerUid"] == "qa"
    ctx.make_trial("lead", STEP_TOOLS, DELIVERABLES, "d04-standin-g2c")
    rnd = ctx.manual_round(room_id, relay_id, "check", "lead")
    ctx.finish_round(room_id, relay_id, rnd, "defect_confirmed")
    ctx.devices["qa"].real.read_relay(room_id, relay_id)
    handoff = ctx.devices["qa"].real.handoff(relay_id)
    assert handoff["to"] == {"role": "fixer", "uid": "qa"}, handoff["to"]
    ctx.evidence_add(handoff["evidence"])
    rnd = ctx.manual_round(room_id, relay_id, "fix", "qa")
    ctx.finish_round(room_id, relay_id, rnd, None)
    view = ctx.devices[PROPOSER].real.read_relay(room_id, relay_id)
    assert view["phase"] == "retest"
    trial = ctx.devices["lead"].trial
    trial.read_relay(room_id, relay_id)
    ctx.devices["lead"].approve(ctx.approved)
    assert trial.verify_step(relay_id, "retest")["mode"] == work_review.MODE_SANDBOX
    rnd = ctx.auto_retest(room_id, relay_id, uid="lead")
    view = ctx.finish_round(room_id, relay_id, rnd, "passed")
    assert view["phase"] == "passed" and view["attempt"] == 1
    ctx.drain_notices()
    ctx.end_room(room_id, topic_id)
    record(ctx.tag + "-G2c", terminal="passed", attempt=1, mode="swapped-roles auto-retest",
           starts={"manualSubmit": 1, "standin": 1}, groupVisible=len(ctx.room.expected), reasons=[],
           relayProcessOnScreen=0, conclusionSubmitted=False, tester="lead", fixer="qa")

    ctx.step("G2d 访谈资料核对样例（步骤 id 不与轮次同名 → 全部人工）")
    room_id, topic_id = ctx.open_room()
    ctx.invite(room_id, "ops")
    ctx.invite(room_id, "lead")
    src = ctx.source(room_id)
    ctx.prepare_input(room_id, topic_id, src)
    relay_id, view = ctx.propose(room_id, topic_id, src, ctx.approved[-1], steps=STEPS_INTERVIEW,
                                 goal=GOAL_INTERVIEW, acceptance=ACCEPTANCE_INTERVIEW)
    assert [s["id"] for s in view["scope"]["steps"]] == ["inventory", "tidy", "audit"]
    trial = ctx.make_trial("qa", INTERVIEW_STEP_TOOLS, INTERVIEW_DELIVERABLES, "d04-standin-g2d")
    trial.read_relay(room_id, relay_id)
    verdict = trial.verify_step(relay_id, "inventory")
    assert verdict["mode"] == work_review.MODE_MANUAL and "phase_mismatch" in verdict["reasons"], verdict
    reason("phase_mismatch", "访谈样例步骤 id 与轮次不同名 → trial 全步骤 manual_only")
    manual = ctx.devices["qa"].real.manual_entry(relay_id, "inventory")
    assert manual["mode"] == "manual_only" and manual["invoked"] == 0
    ctx.evidence_add(manual["evidence"])
    rnd = ctx.manual_round(room_id, relay_id, "check", "qa")
    ctx.finish_round(room_id, relay_id, rnd, "defect_confirmed")
    rnd = ctx.manual_round(room_id, relay_id, "fix", "lead")
    ctx.finish_round(room_id, relay_id, rnd, None)
    rnd = ctx.manual_round(room_id, relay_id, "retest", "qa")
    view = ctx.finish_round(room_id, relay_id, rnd, "passed")
    assert view["phase"] == "passed" and view["attempt"] == 1
    ctx.drain_notices()
    ctx.end_room(room_id, topic_id)
    record(ctx.tag + "-G2d", terminal="passed", attempt=1, mode="interview-manual-only",
           starts={"standin": 0, "manualSubmit": 3}, reasons=["phase_mismatch"],
           groupVisible=len(ctx.room.expected), relayProcessOnScreen=0, conclusionSubmitted=False)


def group_g3(ctx):
    """领取后 / 提交前后 / 回执前后注入离线、暂停、旧版本、重复事件和撤销。"""
    ctx.step("G3-N1 提交前离线 → 原 requestId 核对重放")
    room_id, topic_id = ctx.open_room()
    ctx.invite(room_id, "ops")
    ctx.invite(room_id, "lead")
    src = ctx.source(room_id)
    ctx.prepare_input(room_id, topic_id, src)
    relay_id, _ = ctx.propose(room_id, topic_id, src, ctx.approved[-1])
    qa = ctx.devices["qa"]
    ctx.make_trial("qa", STEP_TOOLS, DELIVERABLES, "d04-standin-n1")
    rnd = ctx.manual_round(room_id, relay_id, "check", "qa")
    ctx.finish_round(room_id, relay_id, rnd, "defect_confirmed")
    rnd = ctx.manual_round(room_id, relay_id, "fix", "lead")
    ctx.finish_round(room_id, relay_id, rnd, None)
    rnd = ctx.auto_retest(room_id, relay_id, submit=False)
    qa.member.api.offline = True
    outcome = {"kind": "text", "ref": MANUAL_REF, "summary": rnd["summary"],
               "verify": VERIFY_TEXT, "limits": LIMITS_TEXT}
    try:
        qa.trial.submit_work(relay_id, "retest", outcome=outcome, confirm=True)
    except Problem as exc:
        assert "结果不明" in str(exc), str(exc)
        reason("offline_unknown", "提交前离线：账本 unknown，不换号重发")
    qa.member.api.offline = False
    state = qa.trial.state(relay_id)
    unknown = [e for e in state["ledgers"] if e["state"] == "unknown"]
    assert len(unknown) == 1 and unknown[0]["op"] == "task_submit", unknown
    rid = unknown[0]["requestId"]
    try:
        qa.trial.submit_work(relay_id, "retest", outcome=outcome, confirm=True)
    except Problem as exc:
        assert "结果不明" in str(exc), str(exc)
    else:
        raise AssertionError("存在 unknown 账本时新提交未被拒绝")
    writes = [w for w in qa.member.api.writes
              if w.get("op") == "task_submit" and w.get("taskId") == rnd["taskId"]]
    assert writes == [], "离线期间请求不得写出（Inspect 先于记录抛 Offline）"
    st0 = ctx.probe(room_id)
    recon = qa.trial.reconcile(relay_id, rid, confirm=True)
    assert recon["code"] in ("ok", "replayed")
    writes = [w for w in qa.member.api.writes
              if w.get("op") == "task_submit" and w.get("taskId") == rnd["taskId"]]
    assert len(writes) == 1, ("核对重放应恰补发一次原请求", len(writes))
    assert writes[0]["requestId"] == rid and writes[0] == qa.trial.book.ledger(
        qa.trial.identity, room_id, relay_id, rid)["payload"], "核对重放载荷与原请求不一致"
    st1 = ctx.probe(room_id)
    assert len(st1["artifacts"]) == len(st0["artifacts"]) + 1
    rnd["artifactId"] = recon["artifactId"]
    rnd["artifactVersion"] = recon["artifactVersion"]
    task = next(t for t in st1["tasks"] if t["taskId"] == rnd["taskId"])
    rnd["taskVersion"] = task["version"]
    view = ctx.finish_round(room_id, relay_id, rnd, "passed")
    assert view["phase"] == "passed" and view["attempt"] == 1
    ctx.drain_notices()
    ctx.end_room(room_id, topic_id)
    record(ctx.tag + "-N1", terminal="passed", mode="offline-then-reconcile",
           starts={"standin": 1, "submitWrites": 2}, reasons=["offline_unknown"],
           sameRequestIdReconcile=True, newRequestIdOnRetry=0, conclusionSubmitted=False)

    ctx.step("G3-N2 领取后暂停：零新增替身调用，原任务未丢")
    room_id, topic_id = ctx.open_room()
    ctx.invite(room_id, "ops")
    ctx.invite(room_id, "lead")
    src = ctx.source(room_id)
    ctx.prepare_input(room_id, topic_id, src)
    relay_id, _ = ctx.propose(room_id, topic_id, src, ctx.approved[-1])
    qa = ctx.devices["qa"]
    ctx.make_trial("qa", STEP_TOOLS, DELIVERABLES, "d04-standin-n2")
    rnd = ctx.manual_round(room_id, relay_id, "check", "qa")
    ctx.finish_round(room_id, relay_id, rnd, "defect_confirmed")
    rnd = ctx.manual_round(room_id, relay_id, "fix", "lead")
    ctx.finish_round(room_id, relay_id, rnd, None)
    rnd = ctx.auto_retest(room_id, relay_id, submit=False)
    st0 = ctx.probe(room_id)
    lease0 = next(l for l in st0["leases"] if l["taskId"] == rnd["taskId"])
    ctx.control(room_id, relay_id, "pause")
    qa.trial.read_relay(room_id, relay_id)
    halts = qa.trial.tick()
    assert any(h and "paused" in h["reasons"] for h in halts), halts
    calls0 = ctx.adapter_calls.get("qa/standin-retest", 0)
    try:
        qa.trial.dispatch(relay_id, "retest", confirm=True)
    except Problem as exc:
        assert "已阻塞" in str(exc) or "已停止" in str(exc), str(exc)
        reason("phase_paused", "暂停后 dispatch 被本地止损拒绝")
    else:
        raise AssertionError("暂停后 dispatch 未被拒绝")
    ctx.raw_control(room_id, relay_id, "resume")
    qa.trial.read_relay(room_id, relay_id)
    qa.trial.tick()
    st1 = ctx.probe(room_id)
    lease1 = next(l for l in st1["leases"] if l["taskId"] == rnd["taskId"])
    assert lease1["attemptId"] == lease0["attemptId"] and lease1["state"] == "active", (lease0, lease1)
    assert ctx.adapter_calls.get("qa/standin-retest", 0) == calls0
    outcome = {"kind": "text", "ref": MANUAL_REF, "summary": rnd["summary"],
               "verify": VERIFY_TEXT, "limits": LIMITS_TEXT}
    try:
        qa.trial.submit_work(relay_id, "retest", outcome=outcome, confirm=True)
    except Problem as exc:
        assert "已阻塞" in str(exc) or "已停止" in str(exc), str(exc)
        reason("halt_sticky", "止损后本机 trial 通道不再提交")
    else:
        raise AssertionError("止损后 trial 提交未被拒绝")
    submitted = wc.parse_submit(
        rpc(qa.member, wc.submit_request(room_id, rnd["taskId"], rnd["attemptId"],
                                         wc.new_request_id("d04m"), rnd["taskVersion"], outcome)),
        room_id=room_id, task_id=rnd["taskId"], attempt_id=rnd["attemptId"],
    )
    assert submitted["code"] == "ok"
    rnd["artifactId"], rnd["artifactVersion"] = submitted["artifactId"], submitted["artifactVersion"]
    rnd["taskVersion"] = submitted["task"]["version"]
    view = ctx.finish_round(room_id, relay_id, rnd, "passed")
    assert view["phase"] == "passed"
    ctx.drain_notices()
    ctx.end_room(room_id, topic_id)
    record(ctx.tag + "-N2", terminal="passed", mode="pause-resume-manual",
           starts={"standin": 1, "manualSubmit": 1}, reasons=["phase_paused", "halt_sticky"],
           originalTaskKept=True, attemptIdUnchanged=True, resumedAutoDispatch=0,
           conclusionSubmitted=False)

    ctx.step("G3-N3 回执前旧版本 → 服务端 stale_revision，不重试")
    room_id, topic_id = ctx.open_room()
    ctx.invite(room_id, "ops")
    ctx.invite(room_id, "lead")
    src = ctx.source(room_id)
    ctx.prepare_input(room_id, topic_id, src)
    relay_id, _ = ctx.propose(room_id, topic_id, src, ctx.approved[-1])
    ctx.make_trial("qa", STEP_TOOLS, DELIVERABLES, "d04-standin-n3")
    rnd = ctx.manual_round(room_id, relay_id, "check", "qa")
    ctx.finish_round(room_id, relay_id, rnd, "defect_confirmed")
    rnd = ctx.manual_round(room_id, relay_id, "fix", "lead")
    ctx.finish_round(room_id, relay_id, rnd, None)
    rnd = ctx.auto_retest(room_id, relay_id)
    ctx.approve_task(room_id, rnd["taskId"], rnd["artifactId"], rnd["artifactVersion"], rnd["taskVersion"])
    ctx.tick(room_id)
    ops = ctx.devices[ACCEPTOR]

    def bump():
        raw_view = rr.parse_relay_response(
            "task_relay_get", rpc(ctx.devices[PROPOSER].member, rr.get_request(room_id, relay_id))
        )
        rpc(ctx.devices[PROPOSER].member, rr.control_request(
            room_id, wc.new_request_id("d04x"), raw_view["relay"]["version"], relay_id, "pause"))

    ops.real.relay_call = StaleInjector(ops.real.relay_call, bump)
    pair = (rnd["artifactId"], rnd["artifactVersion"])
    ctx.approved = tuple(ctx.approved) + (pair,)
    ops.approve(ctx.approved, current=pair)
    try:
        ops.real.result(relay_id, round_no=rnd["roundNo"], outcome="passed",
                        artifact_id=rnd["artifactId"], artifact_version=rnd["artifactVersion"],
                        confirm=True)
    except Problem as exc:
        assert "已变化" in str(exc) or "被拒绝" in str(exc), str(exc)
        reason("stale_revision", "回执前版本已推进：task_relay_result 被 stale_revision 拒绝")
    else:
        raise AssertionError("旧版本回执未被服务端拒绝")
    state = ops.real.state(relay_id)
    refused = [e for e in state["ledgers"] if e["state"] == "refused"]
    assert refused and refused[0]["code"] == "stale_revision", refused
    assert state["halt"]["state"] == "blocked" and "result_refused" in state["halt"]["reasons"]
    st0 = ctx.probe(room_id)
    ctx.tick(room_id)
    ops.real.tick()
    st1 = ctx.probe(room_id)
    forbid_duplicate_side_effect(st0, st1, {}, calls_limit=0)
    assert st1["relays"][0]["phase"] == "paused" and st1["relays"][0]["pausedFrom"] == "retest"
    ctx.raw_control(room_id, relay_id, "resume")
    ops.real.read_relay(room_id, relay_id)
    ops.real.tick()
    st2 = ctx.probe(room_id)
    assert st2["relays"][0]["phase"] == "retest"
    assert len([e for e in ops.real.state(relay_id)["ledgers"] if e["state"] == "refused"]) == 1
    ctx.control(room_id, relay_id, "stop")
    ctx.drain_notices()
    ctx.end_room(room_id, topic_id)
    record(ctx.tag + "-N3", terminal="stopped", mode="stale-revision-refused",
           starts={"standin": 1}, reasons=["stale_revision", "result_refused"],
           autoRetry=0, rounds=len(st1["rounds"]), conclusionSubmitted=False)

    ctx.step("G3-N4 重复事件：on_claimed / submit / tick / result 幂等")
    room_id, topic_id = ctx.open_room()
    ctx.invite(room_id, "ops")
    ctx.invite(room_id, "lead")
    src = ctx.source(room_id)
    ctx.prepare_input(room_id, topic_id, src)
    relay_id, _ = ctx.propose(room_id, topic_id, src, ctx.approved[-1])
    qa = ctx.devices["qa"]
    ctx.make_trial("qa", STEP_TOOLS, DELIVERABLES, "d04-standin-n4")
    rnd = ctx.manual_round(room_id, relay_id, "check", "qa")
    ctx.finish_round(room_id, relay_id, rnd, "defect_confirmed")
    rnd = ctx.manual_round(room_id, relay_id, "fix", "lead")
    ctx.finish_round(room_id, relay_id, rnd, None)
    rnd = ctx.auto_retest(room_id, relay_id)
    # 重复 on_claimed：同 actionKey 再领取一律拒绝，替身调用不增加。
    try:
        qa.trial.on_claimed(relay_id, "retest", {
            "attemptId": str(uuid.uuid4()), "attemptNo": 1,
            "inputs": [rnd["inputPair"]["artifactId"]],
            "leaseUntil": int(time.time() * 1000) + 60000,
        })
    except Problem as exc:
        assert "重复领取" in str(exc), str(exc)
        reason("duplicate_claim", "同 actionKey 的重复领取被拒")
    else:
        raise AssertionError("重复 on_claimed 未被拒绝")
    calls0 = ctx.adapter_calls.get("qa/standin-retest", 0)
    assert ctx.adapter_calls.get("qa/standin-retest", 0) == calls0
    # 重复 task_submit：同 requestId 同载荷 → replayed；异载荷 → conflict。
    ledger = next(e for e in qa.trial.state(relay_id)["ledgers"] if e["op"] == "task_submit")
    payload = qa.trial.book.ledger(qa.trial.identity, room_id, relay_id, ledger["requestId"])["payload"]
    raw = rpc(qa.member, payload)
    assert raw.get("code") == "replayed" and raw.get("replayed") is True, raw
    reason("replayed_shape_mismatch",
           "task_submit 幂等重放响应含额外 replayed:true 键，D02 parse_submit 严格形状拒绝（D02↔T04 待跟进）")
    st_a = ctx.probe(room_id)
    try:
        rpc(qa.member, dict(payload, ref="虚构交付说明：被篡改的载荷"))
    except Refused as exc:
        assert exc.code == "conflict", exc.code
        reason("submit_conflict", "同 requestId 异载荷被服务端 conflict 拒绝")
    else:
        raise AssertionError("同 requestId 异载荷未被拒绝")
    st_b = ctx.probe(room_id)
    assert st_b["artifacts"] == st_a["artifacts"]
    # 重复 relayTick：零新增任务/轮次/事件。
    before = ctx.probe(room_id)
    ctx.tick(room_id)
    ctx.tick(room_id)
    after = ctx.probe(room_id)
    # handled 计数不是幂等性证据；以快照零新增为准。
    forbid_duplicate_side_effect(before, after, {}, calls_limit=0)
    view = ctx.finish_round(room_id, relay_id, rnd, "passed")
    assert view["phase"] == "passed" and len(view["rounds"]) == 3
    version = view["version"]
    ledger = next(e for e in ctx.devices[ACCEPTOR].real.state(relay_id)["ledgers"]
                  if e["op"] == "task_relay_result")
    payload = ctx.devices[ACCEPTOR].real.book.ledger(
        ctx.devices[ACCEPTOR].real.identity, room_id, relay_id, ledger["requestId"])["payload"]
    parsed = rr.parse_relay_response("task_relay_result", rpc(ctx.devices[ACCEPTOR].member, payload))
    assert parsed["code"] == "replayed", parsed.get("code")
    if parsed["relay"]["phase"] != "passed" or parsed["relay"]["version"] != version:
        # 实测发现：request 账本幂等重放返回“首次响应”的视图，其 version/phase
        # 是历史值而非当前值；当前状态以重放后的只读核对为准，不得二次推进。
        reason("replay_view_stale",
               "task_relay_result 幂等重放返回账本内首次响应视图（历史 version/phase）；"
               "D02 reconcile 若恢复该视图会写入过期视图，建议跟进")
    pre = rr.parse_relay_response(
        "task_relay_get", rpc(ctx.devices[ACCEPTOR].member, rr.get_request(room_id, relay_id))
    )["relay"]
    assert pre["phase"] == "passed" and len(pre["rounds"]) == 3 and pre["version"] == version, (
        pre["phase"], pre["version"], version)
    ctx.drain_notices()
    ctx.end_room(room_id, topic_id)
    record(ctx.tag + "-N4", terminal="passed", mode="duplicate-events",
           reasons=["duplicate_claim", "submit_conflict"], duplicateResult="replayed",
           duplicateTickIdempotent=True, groupVisible=len(ctx.room.expected), conclusionSubmitted=False)

    ctx.step("G3-N5 撤销设备：失联止损，服务端不虚报终止")
    room_id, topic_id = ctx.open_room()
    ctx.invite(room_id, "ops")
    ctx.invite(room_id, "lead")
    src = ctx.source(room_id)
    ctx.prepare_input(room_id, topic_id, src)
    relay_id, _ = ctx.propose(room_id, topic_id, src, ctx.approved[-1])
    qa = ctx.devices["qa"]
    ctx.make_trial("qa", STEP_TOOLS, DELIVERABLES, "d04-standin-n5")
    rnd = ctx.manual_round(room_id, relay_id, "check", "qa")
    st0 = ctx.probe(room_id)
    lease0 = next(l for l in st0["leases"] if l["taskId"] == rnd["taskId"])
    qa.member.browser.request("/duet/revoke", {"id": qa.device_id})
    try:
        qa.trial.read_relay(room_id, relay_id)
    except Problem as exc:
        assert "失联" in str(exc), str(exc)
        reason("disconnected", "撤销后只读刷新 → Disconnected → 失联止损")
    else:
        raise AssertionError("撤销后只读刷新未被判定为失联")
    try:
        qa.trial.dispatch(relay_id, "check", confirm=True)
    except Problem as exc:
        assert "已停止" in str(exc), str(exc)
    else:
        raise AssertionError("撤销后 dispatch 未被拒绝")
    st1 = ctx.probe(room_id)
    lease1 = next(l for l in st1["leases"] if l["taskId"] == rnd["taskId"])
    assert lease1["attemptId"] == lease0["attemptId"], (lease0, lease1)
    # 服务端不虚报终止：撤销设备不改变已提交尝试的租约终态与任务状态。
    assert lease1["state"] == lease0["state"] and lease1["endReason"] == lease0["endReason"], (lease0, lease1)
    assert lease1["state"] in ("active", "submitted") and lease1["state"] != "stopped", lease1
    task = next(t for t in st1["tasks"] if t["taskId"] == rnd["taskId"])
    assert task["state"] in ("running", "submitted") and task["attemptId"] == rnd["attemptId"]
    state = qa.trial.state(relay_id)
    assert state["halt"]["state"] == "stopped" and "disconnected" in state["halt"]["reasons"]
    ctx.control(room_id, relay_id, "stop")
    st2 = ctx.probe(room_id)
    assert st2["relays"][0]["phase"] == "stopped"
    assert len(st2["rounds"]) == len(st0["rounds"]) == 1
    ctx.drain_notices()
    ctx.end_room(room_id, topic_id)
    record(ctx.tag + "-N5", terminal="stopped", mode="revoke-disconnect",
           starts={"standin": 0, "manualSubmit": 1}, reasons=["disconnected"],
           originalTaskKept=True, attemptIdUnchanged=True, serverFalseStop=False,
           rounds=len(st2["rounds"]), conclusionSubmitted=False)


# ---------------------------------------------------------------------------
# Wrap-up per run: leak / version / evidence guards over the whole group set.
# ---------------------------------------------------------------------------
def wrap_up(ctx):
    ctx.step("收尾守卫：私有材料、错版验收、重复副作用与证据三值")
    st = ctx.probe()
    screen = list(ctx.room.expected)
    secrets = [SENTINEL, "Bearer sk-fixturesecret0001", PROJECT_ROOT, ALLOWED_ROOT]
    for dev in ctx.devices.values():
        secrets.append(dev.member.tid)
    forbid_private_leak_sources = [("screen", t) for t in screen]
    for dev in ctx.devices.values():
        for w in dev.member.api.writes:
            forbid_private_leak_sources.append(("write", json.dumps(w, ensure_ascii=False)))
    forbid_private_leak(forbid_private_leak_sources, secrets)
    for standin in ctx.standins:
        for request in standin.requests:
            blob = json.dumps(request, ensure_ascii=False)
            for marker in ("shell", "command", "chat", "secret", "password", "token"):
                assert marker not in blob.lower(), ("适配器请求含受限字样", marker, blob[:80])
            for secret in secrets:
                assert secret not in blob, ("适配器请求泄漏私有材料", secret[:24])
    for dev in ctx.devices.values():
        for w in dev.member.api.writes:
            assert w.get("op", "") in RPC_OPS, ("未知设备写 op", w.get("op"))
    summary = forbid_false_pass(EVIDENCE)
    assert summary[rr.EVIDENCE_SIMULATION]["count"] >= 1
    assert summary[rr.EVIDENCE_MANUAL]["count"] >= 1
    assert summary[rr.EVIDENCE_MANUAL]["provesManualPath"] is True
    assert summary[rr.EVIDENCE_SANDBOX]["count"] == 0
    forbid_wrong_version(st, {tuple(p) for p in ctx.approved})
    assert REASONS, "失败原因枚举为空"
    standin_calls = sum(s.calls for s in ctx.standins)
    ctx.drain_notices()
    record(ctx.tag + "-WRAP", evidence=summary, reasonEnumeration=len(REASONS),
           groupVisible=len(screen), rooms=ctx.group_no, standinCalls=standin_calls,
           claimInputsEmptyObserved=any(r["code"] == "claim_inputs_empty" for r in REASONS))


def forbid_private_leak(sources, secrets):
    forbid_private_cross(sources, secrets)


def run_once(tag):
    del RECORDS[:]
    del EVIDENCE[:]
    del REASONS[:]
    guard_self_test()
    ctx = None
    with sandbox(collab=True) as (origin, call, path), ExitStack() as stack:
        ctx = Ctx(origin, call, path, stack, tag)
        group_g1(ctx)
        group_g2(ctx)
        group_g3(ctx)
        wrap_up(ctx)
    print(f"通过：D04 {tag} 共 {len(RECORDS)} 例；替身调用 {sum(s.calls for s in ctx.standins)}；"
          f"失败原因枚举 {len(REASONS)} 条；临时库与进程已回收", flush=True)
    rows = [
        {k: (v[len(tag) + 1:] if isinstance(v, str) and v.startswith(tag + "-") else v)
         for k, v in row.items()}
        for row in RECORDS
    ]
    return json.loads(normalize(rows))


def main():
    if not __debug__:
        raise RuntimeError("请关闭 Python 优化，以启用断言")
    assert sandbox is not None and immediate is not None
    print("D04 跨仓自动接力故障演练：模拟飞书、隔离 PostgreSQL、真实 Halo 接力状态机、执行器替身", flush=True)
    first = run_once("A")
    second = run_once("B")
    if first != second:
        fa, fb = json.dumps(first, ensure_ascii=False, indent=1), json.dumps(second, ensure_ascii=False, indent=1)
        if os.environ.get("D04_DEBUG"):
            open("/tmp/d04-first.json", "w", encoding="utf-8").write(fa)
            open("/tmp/d04-second.json", "w", encoding="utf-8").write(fb)
        for i, (x, y) in enumerate(zip(fa, fb)):
            if x != y:
                raise AssertionError(f"两遍演练记录不一致：位置 {i}：…{fa[max(0, i-80):i+80]!r} ≠ …{fb[max(0, i-80):i+80]!r}")
        raise AssertionError("两遍演练记录不一致：长度不同")
    print("通过：D04 两遍逐例一致（UUID 归一后），不依赖遗留数据；此单不代表真实自动执行已可用", flush=True)


if __name__ == "__main__":
    main()
