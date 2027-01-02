"""D02 本机有限次自动接力（Issue #36，xinghuan.relay_runner）的离线合同测试。

全部材料为虚构合成样例（见 tests/fixtures/relay-runner.json）；协议合同只读对照
Halo main 19a44ff 的 room-relay.ts，不连接真实 Halo/飞书/生产、不调用真实 Codex、
不写仓库外文件。Fake 适配器记录 calls/sideEffects，Fake 端口记录严格信封请求；
PowerLoss(BaseException) 模拟断电，重启使用同一 Vault 与新的 RelayRunner。
"""

from __future__ import annotations

import ast
import copy
import hashlib
import json
import sqlite3
from pathlib import Path

import pytest

from xinghuan import group_report, work_review
from xinghuan import relay_runner as rr
from xinghuan import work_client as wc
from xinghuan.common import Offline, Problem, pack
from xinghuan.tea import Disconnected, Gone, Refused
from xinghuan.vault import Vault

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "relay-runner.json"
RAW_FIXTURE = FIXTURE_PATH.read_text("utf-8")
FIXTURE = json.loads(RAW_FIXTURE)
IDS = FIXTURE["ids"]
ROOM = IDS["roomId"]
RELAY = IDS["relayId"]
TOPIC = IDS["topicId"]
ART = IDS["artifactId"]
FIX_ART = IDS["fixArtifactId"]
RETEST_ART = IDS["retestArtifactId"]
CHECK_TASK = IDS["checkTaskId"]
FIX_TASK = IDS["fixTaskId"]
RETEST_TASK = IDS["retestTaskId"]
SUBMIT_ART = IDS["submitArtifactId"]
TID = IDS["tid"]
ATTEMPT = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
ATTEMPT2 = "dddddddd-dddd-4ddd-8ddd-dddddddddddd"
UID_EXEC = "u-exec"
UID_ACCEPT = "u-accept"
UID_PROPOSER = "u-proposer"
DEVICE_EXEC = "device-exec-1"
DEVICE_ACCEPT = "device-accept-1"
TID_ACCEPT = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee"
PROJECT_ROOT = "C:\\fixture\\workspace\\relay"
ALLOWED_ROOT = "C:\\fixture\\workspace"
GOAL = "虚构目标：复核同一虚构版本。"
ACCEPTANCE = "虚构验收：同一虚构版本核对通过。"
T0 = 1700000000000
NOW_MS = T0 + 1000
DEADLINE = T0 + 86_400_000
ROUND1_TASK = CHECK_TASK
ROUND2_TASK = FIX_TASK
ROUND3_TASK = RETEST_TASK

DEFAULT_STEPS = [
    {"id": "check", "label": "首测复核", "ownerRole": "tester", "artifactRef": "artifact:relay-check"},
    {"id": "fix", "label": "修订提交", "ownerRole": "fixer", "artifactRef": "artifact:relay-fix"},
    {"id": "retest", "label": "复核验证", "ownerRole": "tester", "artifactRef": "artifact:relay-retest"},
]
DEFAULT_DELIVERABLES = ["artifact:relay-check", "artifact:relay-fix", "artifact:relay-retest"]
DEFAULT_STEP_TOOLS = {"check": ["read", "test"], "fix": ["read", "write"], "retest": ["read", "test"]}
APPROVED = [
    {"artifactId": ART, "artifactVersion": 1},
    {"artifactId": FIX_ART, "artifactVersion": 2},
    {"artifactId": FIX_ART, "artifactVersion": 3},
    {"artifactId": RETEST_ART, "artifactVersion": 1},
]
DEFAULT_PARTICIPANTS = {
    "proposerUid": UID_PROPOSER,
    "testerUid": UID_EXEC,
    "fixerUid": UID_EXEC,
    "acceptorUid": UID_ACCEPT,
}
DEFAULT_DEVICES = [
    {"role": "tester", "deviceId": DEVICE_EXEC},
    {"role": "fixer", "deviceId": DEVICE_EXEC},
    {"role": "acceptor", "deviceId": DEVICE_ACCEPT},
]
ADAPTER_REQUEST_KEYS = frozenset(
    {
        "actionKey",
        "stepId",
        "relayId",
        "roundNo",
        "kind",
        "expectedVersion",
        "projectRoot",
        "allowedRoot",
        "allowedTools",
        "deadlineMs",
        "timeoutMs",
        "deliverables",
    }
)
HANDOFF_KEYS = frozenset(
    {
        "relayId",
        "roundNo",
        "kind",
        "to",
        "input",
        "delivered",
        "steps",
        "reproduce",
        "acceptanceEntry",
        "summary",
        "preview",
        "evidenceKind",
        "evidence",
    }
)
PUBLIC_KEYS = frozenset(
    {"relayId", "phase", "terminalBasis", "summary", "preview", "reportSubmitted", "evidenceKind", "evidence"}
)


# -- 支架 -----------------------------------------------------------------------


class Clock:
    def __init__(self, seconds):
        self.t = float(seconds)

    def __call__(self):
        return self.t

    def advance(self, seconds):
        self.t += seconds


class PowerLoss(BaseException):
    """模拟进程断电：BaseException 不被 except Exception 捕获，写前状态保留。"""


def xor_codec(data, unseal=False):
    raw = bytes(b ^ 0x5A for b in data)
    return raw.decode("utf-8") if unseal else raw


def _round(
    no,
    kind,
    attempt_no,
    task,
    inp,
    inpv,
    delivery="pending",
    delivered=None,
    outcome=None,
):
    row = {
        "roundNo": no,
        "kind": kind,
        "attemptNo": attempt_no,
        "taskId": task,
        "inputArtifactId": inp,
        "inputArtifactVersion": inpv,
        "deliveryState": delivery,
        "createdAtMs": T0 + no * 1000,
    }
    if delivery == "delivered":
        row["deliveredArtifactId"], row["deliveredArtifactVersion"] = delivered
        row["deliveredAtMs"] = T0 + no * 1000 + 500
    if outcome is not None:
        row["outcome"] = outcome
        row["closedAtMs"] = T0 + no * 1000 + 900
    return row


CHECK_CLOSED = _round(
    1, "check", 0, CHECK_TASK, ART, 1, "delivered", (ART, 1), outcome="defect_confirmed"
)
FIX_DELIVERED = _round(2, "fix", 1, FIX_TASK, ART, 1, "delivered", (FIX_ART, 2))
RETEST_OPEN = _round(3, "retest", 1, RETEST_TASK, FIX_ART, 2)


def default_rounds(phase):
    return copy.deepcopy(_ROUND_FACTORIES[phase]())


_ROUND_FACTORIES = {
    "pending_consent": list,
    "check": lambda: [_round(1, "check", 0, CHECK_TASK, ART, 1)],
    "fix": lambda: [copy.deepcopy(CHECK_CLOSED), _round(2, "fix", 1, FIX_TASK, ART, 1)],
    "retest": lambda: [copy.deepcopy(CHECK_CLOSED), copy.deepcopy(FIX_DELIVERED), copy.deepcopy(RETEST_OPEN)],
    "paused": lambda: [copy.deepcopy(CHECK_CLOSED), copy.deepcopy(FIX_DELIVERED), copy.deepcopy(RETEST_OPEN)],
    "blocked": lambda: [copy.deepcopy(CHECK_CLOSED), copy.deepcopy(FIX_DELIVERED), copy.deepcopy(RETEST_OPEN)],
    "stopped": lambda: [copy.deepcopy(CHECK_CLOSED), copy.deepcopy(FIX_DELIVERED), copy.deepcopy(RETEST_OPEN)],
    "passed": lambda: [
        copy.deepcopy(CHECK_CLOSED),
        copy.deepcopy(FIX_DELIVERED),
        _round(3, "retest", 1, RETEST_TASK, FIX_ART, 2, "delivered", (RETEST_ART, 1), outcome="passed"),
    ],
    "not_reproduced": lambda: [
        copy.deepcopy(CHECK_CLOSED),
        copy.deepcopy(FIX_DELIVERED),
        _round(3, "retest", 1, RETEST_TASK, FIX_ART, 2, "delivered", (RETEST_ART, 1), outcome="not_reproduced"),
    ],
    "limit_reached": lambda: [
        copy.deepcopy(CHECK_CLOSED),
        copy.deepcopy(FIX_DELIVERED),
        _round(3, "retest", 1, RETEST_TASK, FIX_ART, 2, "delivered", (RETEST_ART, 1), outcome="failed"),
        _round(4, "fix", 2, FIX_TASK, FIX_ART, 2, "delivered", (FIX_ART, 3)),
        _round(5, "retest", 2, RETEST_TASK, FIX_ART, 3, "delivered", (RETEST_ART, 1), outcome="failed"),
    ],
}
DEFAULT_ATTEMPT = {
    "pending_consent": 0,
    "check": 0,
    "fix": 1,
    "retest": 1,
    "paused": 1,
    "blocked": 1,
    "stopped": 1,
    "passed": 1,
    "not_reproduced": 1,
    "limit_reached": 2,
}


def summary_case(phase, block_reason=None):
    for case in FIXTURE["summaryCases"]:
        if case["phase"] == phase and case.get("blockReason") == block_reason:
            return case
    raise KeyError((phase, block_reason))


def make_summary(phase, attempt, limit, block_reason=None):
    case = summary_case(phase, block_reason)
    heading = case["heading"].format(attempt=attempt, limit=limit)
    out = {"phase": case["summaryPhase"], "summary": {"heading": heading, "bullets": ["阶段：" + rr.PHASE_LABELS[phase]]}}
    if "terminalBasis" in case:
        out["terminalBasis"] = case["terminalBasis"]
    return out


def default_responsible(phase, participants, block_reason=None):
    if phase == "limit_reached":
        return "proposer", participants["proposerUid"]
    if phase in ("passed", "not_reproduced", "stopped"):
        return "acceptor", participants["acceptorUid"]
    if phase == "fix":
        return "fixer", participants["fixerUid"]
    if phase in ("check", "retest"):
        return "tester", participants["testerUid"]
    if phase == "blocked":
        stage = "retest" if block_reason else "check"
        if stage == "fix":
            return "fixer", participants["fixerUid"]
        if stage == "retest":
            return "tester", participants["testerUid"]
        return "tester", participants["testerUid"]
    return "proposer", participants["proposerUid"]


def make_parties(participants, confirmed=True):
    return [
        {
            "role": role,
            "uid": participants[role + "Uid"],
            "state": "confirmed" if confirmed else "required",
            "consent": bool(confirmed),
            **({"scopeDigest": "digest-" + role} if confirmed else {}),
        }
        for role in ("proposer", "tester", "fixer", "acceptor")
    ]


def make_view(
    phase="retest",
    *,
    attempt=None,
    limit=2,
    block_reason=None,
    rounds=None,
    version=7,
    goal=GOAL,
    acceptance=ACCEPTANCE,
    deadline_ms=DEADLINE,
    responsible=None,
    participants=None,
    parties=None,
    steps=None,
    devices=None,
    summary=None,
    phase_for_rounds=None,
):
    participants = copy.deepcopy(participants or DEFAULT_PARTICIPANTS)
    attempt = DEFAULT_ATTEMPT[phase] if attempt is None else attempt
    if rounds is None:
        rounds = default_rounds(phase if phase_for_rounds is None else phase_for_rounds)
    people = [
        {"role": role, "uid": participants[role + "Uid"]}
        for role in ("proposer", "tester", "fixer", "acceptor")
    ]
    scope = {
        "people": people,
        "devices": copy.deepcopy(devices if devices is not None else DEFAULT_DEVICES),
        "deadlineMs": deadline_ms,
        "steps": copy.deepcopy(steps if steps is not None else DEFAULT_STEPS),
    }
    if responsible is None:
        responsible = default_responsible(phase, participants, block_reason)
    view = {
        "relayId": RELAY,
        "roomId": ROOM,
        "topicId": TOPIC,
        "sourceSeq": 12,
        "goal": goal,
        "acceptance": acceptance,
        "scope": scope,
        "participants": participants,
        "inputArtifactId": ART,
        "inputArtifactVersion": 1,
        "limit": limit,
        "attempt": attempt,
        "phase": phase,
        "version": version,
        "parties": copy.deepcopy(parties if parties is not None else make_parties(participants)),
        "rounds": rounds,
        "responsibleRole": responsible[0],
        "responsibleUid": responsible[1],
        "summary": summary if summary is not None else make_summary(phase, attempt, limit, block_reason),
        "createdAtMs": T0,
        "updatedAtMs": T0 + 500,
    }
    if phase == "blocked":
        view["blockReason"] = block_reason or "version_mismatch"
        view["blockedFrom"] = "retest"
    if phase == "paused":
        view["pausedFrom"] = "retest"
    return view


def make_local(**overrides):
    args = {
        "uid": UID_EXEC,
        "device_id": DEVICE_EXEC,
        "tid": TID,
        "project_root": PROJECT_ROOT,
        "allowed_root": ALLOWED_ROOT,
        "allowed_tools": ["read", "write", "test"],
        "deliverables": list(DEFAULT_DELIVERABLES),
        "permission_ok": True,
        "revoked": False,
        "now_ms": NOW_MS,
        "approved_artifacts": copy.deepcopy(APPROVED),
        "current_artifact": {"artifactId": FIX_ART, "artifactVersion": 2},
        "step_tools": copy.deepcopy(DEFAULT_STEP_TOOLS),
        "thread_task_id": None,
        "discussion_reserved": False,
        "adapters": [
            {"role": "tester", "ref": "fake-sandbox", "verified": True},
            {"role": "fixer", "ref": "fake-sandbox", "verified": True},
        ],
    }
    args.update(overrides)
    return rr.local_context(**args)


def verified_capability(now_ms=NOW_MS, project_root=PROJECT_ROOT, allowed_root=ALLOWED_ROOT):
    evidence = {
        "version": "0.162.1",
        "exeResolved": True,
        "commands": ["exec"],
        "options": ["--sandbox", "--cd"],
        "enforcement": {
            "workspace": True,
            "tools": True,
            "network": True,
            "approval": True,
            "stop": True,
        },
        "verifiedAtMs": now_ms - 1000,
        "isolatedProject": True,
    }
    cap = work_review.capabilities(
        evidence,
        now_ms=now_ms,
        revoked=False,
        permission_ok=True,
        project_root=project_root,
        allowed_root=allowed_root,
    )
    assert cap["mode"] == work_review.MODE_SANDBOX
    return cap


def manual_capability(now_ms=NOW_MS):
    return work_review.capabilities(
        None,
        now_ms=now_ms,
        revoked=False,
        permission_ok=True,
        project_root=PROJECT_ROOT,
        allowed_root=ALLOWED_ROOT,
    )


def good_turn(summary="虚构复核完成：同一虚构版本核对通过。", artifacts=None):
    body = json.dumps(
        {
            "summary": summary,
            "artifacts": artifacts if artifacts is not None else ["artifact:relay-fixture-fix", "commit:0a1b2c3"],
        },
        ensure_ascii=False,
    )
    return {
        "status": "completed",
        "items": [
            {"type": "userMessage", "content": [{"type": "text", "text": "虚构输入"}]},
            {"type": "reasoning"},
            {"type": "agentMessage", "phase": "final_answer", "text": body},
        ],
    }


class FakeAdapter:
    def __init__(self, ref="fake-sandbox", role="tester", verified=True, behavior="ok", probe_state=None):
        self.ref = ref
        self.roles = (role,)
        self.verified = verified
        self.behavior = behavior
        self.probe_state = probe_state
        self.calls = 0
        self.probes = 0
        self.side_effects = 0
        self.stop_calls = 0
        self.requests = []

    def invoke(self, request):
        self.calls += 1
        self.requests.append(copy.deepcopy(request))
        if self.behavior == "raise":
            raise AssertionError("adapter must not be called on this path")
        self.side_effects += 1
        if self.behavior == "power_loss":
            raise PowerLoss()
        if self.behavior == "exception":
            raise RuntimeError("fixture adapter failure")
        if self.behavior == "unknown":
            return {"state": "unknown"}
        if self.behavior == "failed":
            return {"state": "failed", "exitCode": 2}
        if self.behavior == "bad_turn":
            return {
                "state": "completed",
                "turn": {
                    "status": "completed",
                    "items": [
                        {"type": "userMessage", "content": [{"type": "text", "text": "虚构输入"}]},
                        {"type": "toolCall", "name": "shell"},
                    ],
                },
            }
        if self.behavior == "logs_turn":
            return {
                "state": "completed",
                "turn": good_turn("虚构结论但含路径 C:\\Users\\fixture\\secret\\notes.txt"),
            }
        return {"state": "completed", "turn": good_turn()}

    def probe(self, action_key):
        self.probes += 1
        return self.probe_state if self.probe_state is not None else "unknown"

    def stop(self):
        self.stop_calls += 1


class RunPort:
    """Fake relay 端口：只读返回当前视图；写记录并可按场景失败。"""

    def __init__(self, view):
        self.view = copy.deepcopy(view)
        self.calls = []
        self.writes = []
        self.reads = 0
        self.mode = "ok"  # 写请求失败场景
        self.read_mode = "ok"  # 只读刷新失败场景
        self.write_code = ""

    def __call__(self, payload):
        self.calls.append(copy.deepcopy(payload))
        rr.check_relay_envelope(payload)
        if payload["op"] == "task_relay_get":
            self.reads += 1
            failure = self._maybe_fail(self.read_mode)
            if failure is not None:
                return failure
            return {"code": "ok", "relay": copy.deepcopy(self.view)}
        self.writes.append(copy.deepcopy(payload))
        failure = self._maybe_fail(self.mode)
        if failure is not None:
            return failure
        return {"code": "ok"}

    def _maybe_fail(self, mode):
        if mode == "power_loss":
            raise PowerLoss()
        if mode == "offline":
            raise Offline("断线")
        if mode == "disconnected":
            raise Disconnected("失联")
        if mode == "refused":
            raise Refused("拒绝", self.write_code or "denied")
        if mode == "gone":
            raise Gone("404")
        if mode == "malformed":
            return {"oops": True}
        if mode == "conflict":
            return {"code": "conflict"}
        if mode == "replayed":
            return {"code": "replayed", "replayed": True}
        if mode == "code":
            return {"code": self.write_code}
        return None


class FakeWorkPort:
    def __init__(self, task_id=RETEST_TASK, attempt_id=ATTEMPT, expected_version=9):
        self.contract = {
            "roomId": ROOM,
            "taskId": task_id,
            "attemptId": attempt_id,
            "expectedVersion": expected_version,
        }
        self.next_artifact = SUBMIT_ART
        self.next_version = 3
        self.calls = []
        self.mode = "ok"
        self.context_override = None

    def context(self, task_id):
        if self.context_override is not None:
            return copy.deepcopy(self.context_override)
        assert task_id == self.contract["taskId"]
        return copy.deepcopy(self.contract)

    def _task_view(self, payload):
        return {
            "taskId": payload["taskId"],
            "roomId": payload["roomId"],
            "topicId": TOPIC,
            "sourceSeq": 12,
            "title": "虚构接力轮次任务",
            "objective": GOAL,
            "acceptance": ACCEPTANCE,
            "proposerUid": UID_PROPOSER,
            "ownerUid": UID_EXEC,
            "reviewerUid": UID_ACCEPT,
            "dependsOn": [],
            "version": payload["expectedVersion"] + 1,
            "state": "submitted",
            "attemptId": payload["attemptId"],
            "attemptNo": 1,
            "createdAtMs": T0,
            "updatedAtMs": T0 + 1000,
            "submittedArtifactId": self.next_artifact,
            "events": [],
        }

    def submit(self, payload):
        self.calls.append(copy.deepcopy(payload))
        wc.check_envelope(payload)
        if self.mode == "power_loss":
            raise PowerLoss()
        if self.mode == "offline":
            raise Offline("断线")
        if self.mode == "refused":
            raise Refused("成果引用不合法", "artifact_invalid")
        if self.mode == "malformed":
            return {"oops": True}
        if self.mode == "replayed":
            return {
                "code": "replayed",
                "taskId": payload["taskId"],
                "attemptId": payload["attemptId"],
                "artifactId": self.next_artifact,
                "artifactVersion": self.next_version,
                "task": self._task_view(payload),
            }
        return {
            "code": "ok",
            "taskId": payload["taskId"],
            "attemptId": payload["attemptId"],
            "artifactId": self.next_artifact,
            "artifactVersion": self.next_version,
            "task": self._task_view(payload),
        }


class RecordingStore:
    """记录 group_state 写入的 kind，用于断言只写 relay_* 前缀。"""

    def __init__(self, vault):
        self._vault = vault
        self.kinds = []

    def __getattr__(self, name):
        return getattr(self._vault, name)

    def group_state(self, kind, key, value=None):
        if value is not None:
            self.kinds.append(kind)
        return self._vault.group_state(kind, key, value)

    def group_drop(self, kind, key):
        self.kinds.append(kind)
        return self._vault.group_drop(kind, key)


class Rig:
    def __init__(self, vault, view, clock, capability, local, adapter, adapters, port, work, runner):
        self.vault = vault
        self.view = view
        self.clock = clock
        self.capability = capability
        self.local = local
        self.adapter = adapter
        self.adapters = adapters
        self.port = port
        self.work = work
        self.runner = runner

    def restart(self, *, identity=None, local=None, capability=None, adapters=None, port=None, work=None, synthetic=True, store=None):
        return rr.RelayRunner(
            store or self.vault,
            identity or ["fixture", UID_EXEC, DEVICE_EXEC],
            local if local is not None else self.local,
            capability=capability if capability is not None else self.capability,
            adapters=adapters if adapters is not None else self.adapters,
            relay_call=port if port is not None else self.port,
            work=work if work is not None else self.work,
            clock=self.clock,
            synthetic=synthetic,
        )


def build_rig(
    tmp_path,
    *,
    view=None,
    local=None,
    capability=None,
    adapters=None,
    port=None,
    work=None,
    synthetic=True,
    name="vault",
    identity=None,
    clock_seconds=None,
    store_recorder=False,
):
    vault = Vault(tmp_path / name, xor_codec)
    view = copy.deepcopy(view if view is not None else make_view("retest"))
    clock = Clock(T0 / 1000.0 if clock_seconds is None else clock_seconds)
    cap = capability if capability is not None else verified_capability(now_ms=T0)
    local = local if local is not None else make_local(now_ms=T0)
    adapter = FakeAdapter()
    if adapters is None:
        adapters = {"fake-sandbox": adapter}
    port = port if port is not None else RunPort(view)
    store = RecordingStore(vault) if store_recorder else vault
    runner = rr.RelayRunner(
        store,
        identity or ["fixture", UID_EXEC, DEVICE_EXEC],
        local,
        capability=cap,
        adapters=adapters,
        relay_call=port,
        work=work,
        clock=clock,
        synthetic=synthetic,
    )
    with vault.group_write():
        runner.book.put_view_unlocked(runner.identity, view["roomId"], view["relayId"], view, view["version"])
    rig = Rig(vault, view, clock, cap, local, adapter, adapters, port, work, runner)
    rig.store = store
    return rig


@pytest.fixture
def make(tmp_path):
    close = []

    def factory(**kw):
        rig = build_rig(tmp_path, **kw)
        close.append(rig.vault)
        return rig

    yield factory
    for vault in close:
        vault.close()


def claim(attempt_id=ATTEMPT, attempt_no=1, inputs=None, lease_until=None):
    return {
        "attemptId": attempt_id,
        "attemptNo": attempt_no,
        "inputs": list(inputs if inputs is not None else [FIX_ART]),
        "leaseUntil": lease_until if lease_until is not None else T0 + 120_000,
    }


def verified_retest_rig(make, **kw):
    rig = make(view=make_view("retest"), **kw)
    rig.runner.on_claimed(RELAY, "retest", claim())
    return rig


# -- 协议层与 fixture -----------------------------------------------------------


def test_valid_requests_from_fixture_pass_envelope_and_builders_match():
    seen_ops = set()
    for req in FIXTURE["validRequests"]:
        op = req["op"]
        seen_ops.add(op)
        rr.check_relay_envelope(copy.deepcopy(req))
        if op == "task_relay_propose":
            built = rr.propose_request(
                req["roomId"],
                req["requestId"],
                req["expectedVersion"],
                req["topicId"],
                req["sourceSeq"],
                req["goal"],
                req["acceptance"],
                req["scope"],
                req["participants"],
                req["inputArtifactId"],
                req["inputArtifactVersion"],
                limit=req.get("limit"),
                report_id=req.get("reportId"),
            )
        elif op == "task_relay_confirm":
            built = rr.confirm_request(
                req["roomId"],
                req["requestId"],
                req["expectedVersion"],
                req["relayId"],
                req.get("scope"),
            )
        elif op == "task_relay_result":
            built = rr.result_request(
                req["roomId"],
                req["requestId"],
                req["expectedVersion"],
                req["relayId"],
                req["roundNo"],
                req["outcome"],
                req["artifactId"],
                req["artifactVersion"],
                req.get("note"),
            )
        elif op == "task_relay_control":
            built = rr.control_request(
                req["roomId"],
                req["requestId"],
                req["expectedVersion"],
                req["relayId"],
                req["action"],
            )
        else:
            built = rr.get_request(req["roomId"], req.get("relayId"))
        assert built == req
    assert seen_ops == set(rr.RELAY_OPS)


@pytest.mark.parametrize("case", FIXTURE["invalidRequests"], ids=lambda c: c["label"])
def test_invalid_requests_from_fixture_rejected(case):
    with pytest.raises(Problem):
        rr.check_relay_envelope(copy.deepcopy(case["payload"]))


def test_closed_sets_and_summary_mapping_match_fixture():
    enums = FIXTURE["enums"]
    assert rr.CODE_STATUS == enums["codes"]
    assert rr.PHASES == tuple(enums["phases"])
    assert rr.ROUND_KINDS == tuple(enums["roundKinds"])
    assert rr.ROUND_OUTCOMES == tuple(enums["roundOutcomes"])
    assert rr.DELIVERY_STATES == tuple(enums["deliveryStates"])
    assert rr.BLOCK_REASONS == tuple(enums["blockReasons"])
    for case in FIXTURE["summaryCases"]:
        phase, basis = rr.expected_summary_phase(case["phase"])
        assert phase == case["summaryPhase"]
        assert basis == case.get("terminalBasis")
        view = make_view(
            case["phase"],
            attempt=case["attempt"],
            limit=case["limit"],
            block_reason=case.get("blockReason"),
        )
        parsed = rr.parse_relay_view(view)
        assert parsed["summary"]["summary"]["heading"] == case["heading"].format(
            attempt=case["attempt"], limit=case["limit"]
        )


def test_view_parse_strict_whitelist_and_type_rejections():
    view = make_view("retest")
    parsed = rr.parse_relay_view(view)
    assert len(rr._VIEW_REQUIRED) == 21 and len(rr._VIEW_OPTIONAL) == 4
    assert len(rr._VIEW_REQUIRED) + len(rr._VIEW_OPTIONAL) == 25
    assert set(parsed) == set(rr._VIEW_REQUIRED)
    blocked_full = make_view("blocked", block_reason="version_mismatch")
    blocked_full["reportId"] = "report-fixture-1"
    assert set(rr.parse_relay_view(blocked_full)) == set(rr._VIEW_REQUIRED) | {
        "blockReason",
        "blockedFrom",
        "reportId",
    }
    paused_full = make_view("paused")
    assert set(rr.parse_relay_view(paused_full)) == set(rr._VIEW_REQUIRED) | {"pausedFrom"}

    extra = copy.deepcopy(view)
    extra["events"] = []
    with pytest.raises(Problem):
        rr.parse_relay_view(extra)

    missing = copy.deepcopy(view)
    del missing["responsibleUid"]
    with pytest.raises(Problem):
        rr.parse_relay_view(missing)

    upper = copy.deepcopy(view)
    upper["relayId"] = "AAAAAAAA-AAAA-4AAA-8AAA-AAAAAAAAAAAA"
    with pytest.raises(Problem):
        rr.parse_relay_view(upper)

    bad_phase = copy.deepcopy(view)
    bad_phase["phase"] = "cancelled"
    with pytest.raises(Problem):
        rr.parse_relay_view(bad_phase)

    bad_block = copy.deepcopy(view)
    bad_block["phase"] = "blocked"
    bad_block["blockReason"] = "version_mismatch"
    with pytest.raises(Problem):
        rr.parse_relay_view(bad_block)

    bad_summary = copy.deepcopy(view)
    bad_summary["summary"]["phase"] = "terminal"
    bad_summary["summary"]["terminalBasis"] = "result"
    with pytest.raises(Problem):
        rr.parse_relay_view(bad_summary)

    bad_delivery = copy.deepcopy(view)
    bad_delivery["rounds"][1]["deliveryState"] = "pending"
    with pytest.raises(Problem):
        rr.parse_relay_view(bad_delivery)

    bad_party = copy.deepcopy(view)
    bad_party["parties"] = bad_party["parties"][:3]
    with pytest.raises(Problem):
        rr.parse_relay_view(bad_party)

    bad_people = copy.deepcopy(view)
    bad_people["scope"]["people"][1]["uid"] = "u-other"
    with pytest.raises(Problem):
        rr.parse_relay_view(bad_people)

    bad_round = copy.deepcopy(view)
    bad_round["rounds"][0]["outcome"] = "passed"
    del bad_round["rounds"][0]["closedAtMs"]
    with pytest.raises(Problem):
        rr.parse_relay_view(bad_round)

    bad_evidence = copy.deepcopy(view)
    bad_evidence["summary"]["summary"]["evidenceEventIds"] = ["not-a-uuid"]
    with pytest.raises(Problem):
        rr.parse_relay_view(bad_evidence)


def test_response_parse_strict():
    view = make_view("fix")
    single = rr.parse_relay_response("task_relay_get", {"code": "ok", "relay": view})
    assert single["relay"]["relayId"] == RELAY
    many = rr.parse_relay_response("task_relay_get", {"code": "ok", "relays": [view]})
    assert len(many["relays"]) == 1
    assert rr.parse_relay_response("task_relay_result", {"code": "ok"}) == {"code": "ok"}
    for bad in (
        {"code": "ok"},
        {"code": "ok", "relay": view, "relays": [view]},
        {"code": "nope", "relay": view},
        {"code": "ok", "relay": view, "extra": 1},
        {"code": "ok", "relayId": FIX_ART, "relay": view},
    ):
        with pytest.raises(Problem):
            rr.parse_relay_response("task_relay_get", bad)
    with pytest.raises(Problem):
        rr.parse_relay_response("task_relay_get", {"code": "denied"})
    with pytest.raises(Problem):
        rr.parse_relay_response("task_relay_result", {"code": "ok", "affected": ["nobody"]})


# -- 记录层 ---------------------------------------------------------------------


def test_relay_book_seals_records_with_relay_prefix_and_drops(tmp_path):
    vault = Vault(tmp_path / "sealed", xor_codec)
    try:
        rig_view = make_view("retest")
        port = RunPort(rig_view)
        runner = rr.RelayRunner(
            vault,
            ["fixture", UID_EXEC, DEVICE_EXEC],
            make_local(now_ms=T0),
            capability=verified_capability(now_ms=T0),
            adapters={"fake-sandbox": FakeAdapter()},
            relay_call=port,
            clock=Clock(T0 / 1000.0),
            synthetic=True,
        )
        with vault.group_write():
            runner.book.put_view_unlocked(runner.identity, ROOM, RELAY, rig_view, rig_view["version"])
        runner.on_claimed(RELAY, "retest", claim())
        rows = vault.db.execute("SELECT id, payload FROM group_turns").fetchall()
        assert len(rows) >= 3
        for _index, payload in rows:
            assert b"relay_" not in payload
            assert RELAY.encode() not in payload
            assert PROJECT_ROOT.encode() not in payload
            assert TID.encode() not in payload
            assert UID_EXEC.encode() not in payload
        state = runner.state(RELAY)
        assert state["steps"][0]["phase"] == "ready"
        assert state["steps"][0]["attemptId"] == ATTEMPT
        assert state["halt"] is None
        drop = sqlite3.connect(tmp_path / "sealed" / "rooms.sqlite3")
        try:
            drop.execute("DELETE FROM group_turns")
            drop.commit()
        finally:
            drop.close()
        assert runner.book.view(runner.identity, ROOM, RELAY) is None
        assert runner.book.step(runner.identity, ROOM, RELAY, state["steps"][0]["actionKey"]) is None
    finally:
        vault.close()


def test_relay_book_requires_transaction_and_rejects_ledger_conflict(tmp_path):
    vault = Vault(tmp_path / "plain", lambda data, unseal=False: data)
    try:
        book = rr.RelayBook(vault)
        ident = ["fixture", UID_EXEC, DEVICE_EXEC]
        view = make_view("retest")
        with pytest.raises(Problem):
            book.put_view_unlocked(ident, ROOM, RELAY, view, view["version"])
        with vault.group_write():
            book.put_view_unlocked(ident, ROOM, RELAY, view, view["version"])
        entry = {
            "op": "task_relay_result",
            "requestId": "req-1",
            "payload": {"op": "task_relay_result"},
            "digest": "a" * 64,
            "state": "pending",
            "sentAtMs": T0,
            "settledAtMs": 0,
            "code": "",
            "outcome": "",
        }
        with vault.group_write():
            book.put_ledger_unlocked(ident, ROOM, RELAY, entry)
        with vault.group_write():
            book.put_ledger_unlocked(ident, ROOM, RELAY, dict(entry, state="done"))
        conflict = dict(entry, digest="b" * 64)
        with pytest.raises(Problem), vault.group_write():
            book.put_ledger_unlocked(ident, ROOM, RELAY, conflict)
        bad = dict(entry, requestId="req-2", op="room_report_submit")
        with pytest.raises(Problem), vault.group_write():
            book.put_ledger_unlocked(ident, ROOM, RELAY, bad)
    finally:
        vault.close()


# -- 核实层 ---------------------------------------------------------------------


def verify_retest(view, local, capability):
    result = rr.verify_scope(view, local, capability)
    item = next(step for step in result["steps"] if step["stepId"] == "retest")
    return result, item


def test_verify_baseline_verifies_retest_and_marks_other_role_manual():
    view = make_view("retest")
    local = make_local(now_ms=NOW_MS)
    cap = verified_capability(now_ms=NOW_MS)
    result = rr.verify_scope(view, local, cap)
    assert result["mode"] == "manual_only"  # 三步中 fix 步属于 fixer 当前阶段角色
    steps = {s["stepId"]: s for s in result["steps"]}
    assert set(steps) == {"check", "fix", "retest"}
    assert steps["retest"]["mode"] == "verified_sandbox"
    assert steps["retest"]["reasons"] == []
    assert steps["retest"]["manual"] is False
    # 只有当前进行中轮次对应的步骤才可能自动执行；其余步骤即便角色相同也转人工。
    assert steps["check"]["mode"] == "manual_only"
    assert steps["check"]["reasons"] == ["phase_mismatch"]
    assert steps["check"]["manual"] is True
    assert steps["fix"]["mode"] == "manual_only"
    assert steps["fix"]["reasons"] == ["identity_mismatch", "phase_mismatch"]
    assert steps["fix"]["manual"] is True


def test_verify_single_step_all_verified_gives_overall_verified():
    solo = [{"id": "retest", "label": "复核验证", "ownerRole": "tester", "artifactRef": "artifact:relay-retest"}]
    view = make_view("retest", steps=solo)
    local = make_local(now_ms=NOW_MS, step_tools={"retest": ["read", "test"]})
    result = rr.verify_scope(view, local, verified_capability(now_ms=NOW_MS))
    assert result["mode"] == "verified_sandbox"
    assert result["steps"] == [{"stepId": "retest", "mode": "verified_sandbox", "reasons": [], "manual": False}]


def _neg(fn):
    def build():
        view = make_view("retest")
        local_kwargs = {"now_ms": NOW_MS}
        cap = verified_capability(now_ms=NOW_MS)
        return fn(view, local_kwargs, cap)

    return build


def _case(mod_view=None, local=None, cap=None):
    def build():
        view = make_view("retest")
        local_kwargs = {"now_ms": NOW_MS}
        capability = verified_capability(now_ms=NOW_MS)
        if mod_view:
            mod_view(view)
        if local:
            local_kwargs.update(local)
        if cap:
            capability = cap(capability)
        return view, make_local(**local_kwargs), capability

    return build


NEG_CASES = [
    ("uid_not_participant", _case(local={"uid": "u-other"}), "identity_mismatch"),
    (
        "step_owner_not_phase_role",
        _case(
            mod_view=lambda v: v["scope"]["steps"][2].update(ownerRole="fixer"),
        ),
        "identity_mismatch",
    ),
    (
        "device_missing",
        _case(mod_view=lambda v: v["scope"].__setitem__("devices", [{"role": "acceptor", "deviceId": DEVICE_ACCEPT}])),
        "device_unproven",
    ),
    ("device_mismatch", _case(local={"device_id": "device-other-1"}), "device_unproven"),
    ("tid_missing", _case(local={"tid": ""}), "thread_unproven"),
    ("thread_held_by_other_task", _case(local={"thread_task_id": CHECK_TASK}), "thread_busy"),
    ("discussion_reserved", _case(local={"discussion_reserved": True}), "thread_busy"),
    ("path_outside", _case(local={"project_root": "D:\\other\\relay"}), "path_outside"),
    ("path_equal_root", _case(local={"project_root": "C:\\fixture\\workspace"}), "path_outside"),
    ("path_mixed_sep", _case(local={"project_root": "C:/fixture\\workspace\\relay"}), "path_outside"),
    ("path_unc", _case(local={"project_root": "\\\\server\\share\\relay"}), "path_outside"),
    ("capability_missing", _case(cap=lambda c: manual_capability(now_ms=NOW_MS)), "capability_unproven"),
    ("capability_reason", _case(cap=lambda c: manual_capability(now_ms=NOW_MS)), "probe_missing"),
    ("revoked", _case(local={"revoked": True}), "revoked"),
    ("permission_denied", _case(local={"permission_ok": False}), "permission_denied"),
    ("tools_wildcard", _case(local={"allowed_tools": ["*"]}), "tools_unproven"),
    ("tools_unknown", _case(local={"allowed_tools": ["shell"]}), "tools_unproven"),
    ("tools_empty", _case(local={"allowed_tools": []}), "tools_unproven"),
    ("step_tools_missing", _case(local={"step_tools": {"check": ["read"]}}), "tools_unproven"),
    (
        "step_tools_not_subset",
        _case(local={"allowed_tools": ["read"], "step_tools": {"retest": ["read", "write"]}}),
        "tools_unproven",
    ),
    ("deliverable_not_listed", _case(local={"deliverables": ["artifact:relay-check"]}), "deliverable_unproven"),
    ("deliverable_empty", _case(local={"deliverables": []}), "deliverable_unproven"),
    ("deliverable_path_like", _case(local={"deliverables": ["C:\\fixture\\x"]}), "deliverable_unproven"),
    ("version_pin_not_approved", _case(local={"approved_artifacts": [{"artifactId": ART, "artifactVersion": 2}]}), "version_mismatch"),
    ("phase_paused", _case(mod_view=lambda v: _set_phase(v, "paused")), "phase_paused"),
    ("phase_blocked", _case(mod_view=lambda v: _set_phase(v, "blocked")), "phase_blocked"),
    ("phase_stopped", _case(mod_view=lambda v: _set_phase(v, "stopped")), "phase_stopped"),
    ("phase_limit_reached", _case(mod_view=lambda v: _set_phase(v, "limit_reached")), "limit_reached"),
    ("deadline_passed", _case(local={"now_ms": DEADLINE}), "deadline_passed"),
    (
        "parties_unconfirmed",
        _case(mod_view=lambda v: v["parties"][0].update(state="required", consent=False)),
        "parties_unproven",
    ),
    ("adapter_missing", _case(local={"adapters": []}), "adapter_unproven"),
    (
        "adapter_unverified",
        _case(local={"adapters": [{"role": "tester", "ref": "fake-sandbox", "verified": False}]}),
        "adapter_unproven",
    ),
]


def _set_phase(view, phase):
    """把 retest 基线视图直接改成指定阶段（保留修正后的摘要/阻塞字段）。"""
    view["phase"] = phase
    for key in ("blockReason", "blockedFrom", "pausedFrom"):
        view.pop(key, None)
    if phase == "blocked":
        view["blockReason"] = "version_mismatch"
        view["blockedFrom"] = "retest"
    if phase == "paused":
        view["pausedFrom"] = "retest"
    view["summary"] = make_summary(phase, view["attempt"], view["limit"], "version_mismatch" if phase == "blocked" else None)
    if phase == "limit_reached":
        view["attempt"] = 2
        view["limit"] = 2
        view["rounds"] = default_rounds("limit_reached")
        view["summary"] = make_summary("limit_reached", 2, 2)


@pytest.mark.parametrize("case_id, builder, reason", NEG_CASES, ids=[c[0] for c in NEG_CASES])
def test_verify_each_missing_condition_degrades_to_manual_only(case_id, builder, reason):
    view, local, capability = builder()
    result, item = verify_retest(view, local, capability)
    assert item["mode"] == "manual_only", case_id
    assert item["manual"] is True
    assert reason in item["reasons"], (case_id, item["reasons"])
    assert result["mode"] == "manual_only"
    assert all(set(step) == {"stepId", "mode", "reasons", "manual"} for step in result["steps"])


def test_verify_local_shape_strict_and_bad_capability_fail_closed():
    view = make_view("retest")
    local = make_local(now_ms=NOW_MS)
    cap = verified_capability(now_ms=NOW_MS)

    broken = dict(local)
    del broken["allowedRoot"]
    with pytest.raises(Problem):
        rr.verify_scope(view, broken, cap)

    bad_type = dict(local, revoked="no")
    with pytest.raises(Problem):
        rr.verify_scope(view, bad_type, cap)

    for bad_cap in (None, {"mode": "verified_sandbox"}, dict(cap, checks={"revoked": "ok"})):
        _, item = verify_retest(view, local, bad_cap)
        assert item["mode"] == "manual_only"
        assert "capability_unproven" in item["reasons"]

    tampered = copy.deepcopy(cap)
    tampered["mode"] = "manual_only"
    tampered["reasons"] = []
    _, item = verify_retest(view, local, tampered)
    assert item["mode"] == "manual_only"
    assert "capability_unproven" in item["reasons"]


def test_manual_entry_zero_side_effects_sanitizes_and_rejects_other_role():
    sensitive = FIXTURE["sensitive"]
    view = make_view(
        "retest",
        goal="虚构目标 " + sensitive[0]["value"] + " " + sensitive[2]["value"],
        acceptance="虚构验收 " + sensitive[3]["value"],
    )
    # 模块级手动入口：纯函数、零端口、零适配器（签名里没有任何端口/适配器参数）。
    entry = rr.manual_entry(view, "retest", local=make_local(now_ms=NOW_MS), capability=manual_capability(now_ms=NOW_MS), now_ms=NOW_MS)
    assert entry["mode"] == "manual_only"
    assert entry["dispatch"] == "none"
    assert entry["invoked"] == 0
    assert entry["evidenceKind"] == "manual_only"
    rr.check_evidence(entry["evidence"], "manual_only")
    assert entry["evidence"]["provesAutomaticExecution"] is False
    assert len(entry["checklist"]) == 4
    assert "不可信任务材料" in entry["copyText"]
    for item in sensitive:
        assert item["value"] not in entry["copyText"]
    # 非本人角色步骤拒绝手动入口。
    accept_local = make_local(uid=UID_ACCEPT, device_id=DEVICE_ACCEPT, tid=TID_ACCEPT)
    with pytest.raises(Problem):
        rr.manual_entry(view, "retest", local=accept_local, capability=manual_capability(now_ms=NOW_MS), now_ms=NOW_MS)
    with pytest.raises(Problem):
        rr.manual_entry(view, "missing", local=make_local(now_ms=NOW_MS), capability=manual_capability(now_ms=NOW_MS), now_ms=NOW_MS)


def test_manual_only_runner_never_calls_adapter_or_relay_write(make):
    rig = make(view=make_view("retest"), capability=manual_capability(now_ms=T0))
    rig.adapter.behavior = "raise"
    rig.runner.on_claimed(RELAY, "retest", claim())
    state = rig.runner.state(RELAY)
    assert state["steps"][0]["mode"] == "manual_only"
    assert "capability_unproven" in state["steps"][0]["reasons"]
    with pytest.raises(Problem):
        rig.runner.dispatch(RELAY, "retest", confirm=True)
    assert rig.adapter.calls == 0
    assert rig.port.writes == []
    assert rig.port.reads == 0
    entry = rig.runner.manual_entry(RELAY, "retest")
    assert entry["evidenceKind"] == "manual_only"
    assert rig.adapter.calls == 0 and rig.port.calls == []
    with pytest.raises(Problem):
        rig.runner.submit_work(
            RELAY,
            "retest",
            outcome={"kind": "text", "ref": "虚构结论", "summary": "虚构结论", "verify": "虚构核对", "limits": "仅虚构"},
            confirm=True,
        )
    assert rig.adapter.calls == 0 and rig.port.writes == []


# -- 领取与分派 -----------------------------------------------------------------


def test_on_claimed_persists_attempt_actionkey_input_and_phase(make):
    rig = make(view=make_view("retest"))
    record = rig.runner.on_claimed(RELAY, "retest", claim())
    assert record["phase"] == "ready"
    assert record["attemptId"] == ATTEMPT
    assert record["attemptNo"] == 1
    assert record["inputArtifactId"] == FIX_ART
    assert record["inputArtifactVersion"] == 2
    assert record["mode"] == "verified_sandbox"
    assert record["reasons"] == []
    expected_action_key = rr.action_key_for(ROOM, RELAY, 3, "retest", "retest", FIX_ART, 2)
    assert record["actionKey"] == expected_action_key
    assert ATTEMPT not in record["actionKey"] and len(record["actionKey"]) == 64
    assert rig.adapter.calls == 0 and rig.port.writes == []
    state = rig.runner.state(RELAY)
    assert state["steps"][0]["actionKey"] == expected_action_key
    assert state["steps"][0]["attemptId"] == ATTEMPT
    # 同 attempt 重放与同轮新 attempt 均因 actionKey 已存在被拒。
    with pytest.raises(Problem):
        rig.runner.on_claimed(RELAY, "retest", claim())
    with pytest.raises(Problem):
        rig.runner.on_claimed(RELAY, "retest", claim(attempt_id=ATTEMPT2, attempt_no=2))
    assert len(rig.runner.state(RELAY)["steps"]) == 1
    assert rig.adapter.calls == 0


def test_on_claimed_rejects_wrong_role_version_deadline_closed_round_and_bad_claim(make):
    rig = make(view=make_view("retest"))
    with pytest.raises(Problem):
        rig.runner.on_claimed(RELAY, "check", claim())  # check 步属于已关闭首测轮 / 角色不符
    with pytest.raises(Problem):
        rig.runner.on_claimed(RELAY, "retest", claim(inputs=[]))
    with pytest.raises(Problem):
        rig.runner.on_claimed(RELAY, "retest", claim(inputs=[RETEST_ART]))
    with pytest.raises(Problem):
        rig.runner.on_claimed(RELAY, "retest", {"attemptId": ATTEMPT, "attemptNo": 0, "inputs": [], "leaseUntil": T0 + 1000})
    with pytest.raises(Problem):
        rig.runner.on_claimed(RELAY, "retest", {"attemptId": ATTEMPT})
    assert rig.runner.state(RELAY)["steps"] == []

    unknown_view = make_view(
        "retest",
        steps=[{"id": "other", "label": "其他步骤", "ownerRole": "tester", "artifactRef": "artifact:relay-retest"}],
    )
    rig2 = make(view=unknown_view, name="vault2")
    with pytest.raises(Problem):
        rig2.runner.on_claimed(RELAY, "retest", claim())
    assert rig2.runner.state(RELAY)["steps"] == []

    bad_version_rig = make(
        view=make_view("retest"), name="vault3", local=make_local(now_ms=T0, approved_artifacts=[{"artifactId": ART, "artifactVersion": 1}])
    )
    with pytest.raises(Problem):
        bad_version_rig.runner.on_claimed(RELAY, "retest", claim())
    assert bad_version_rig.runner.state(RELAY)["steps"] == []

    accepting = make(
        view=make_view("retest", responsible=("acceptor", UID_ACCEPT)),
        name="vault4",
        identity=["fixture", UID_ACCEPT, DEVICE_ACCEPT],
        local=make_local(uid=UID_ACCEPT, device_id=DEVICE_ACCEPT, tid=TID_ACCEPT, now_ms=T0),
    )
    with pytest.raises(Problem):
        accepting.runner.on_claimed(RELAY, "retest", claim())
    assert accepting.adapter.calls == 0 and accepting.port.writes == []

    closed = make(view=make_view("passed"), name="vault5")
    with pytest.raises(Problem):
        closed.runner.on_claimed(RELAY, "retest", claim())


def test_dispatch_happy_path_structured_request_and_whitelisted_outcome(make):
    rig = make(view=make_view("retest"), work=FakeWorkPort())
    rig.runner.on_claimed(RELAY, "retest", claim())
    with pytest.raises(Problem):
        rig.runner.dispatch(RELAY, "retest", confirm=False)
    assert rig.adapter.calls == 0
    result = rig.runner.dispatch(RELAY, "retest", confirm=True)
    assert result["phase"] == "completed"
    assert result["outcome"] == {
        "summary": "虚构复核完成：同一虚构版本核对通过。",
        "artifacts": ["artifact:relay-fixture-fix", "commit:0a1b2c3"],
    }
    assert result["evidenceKind"] == "simulation_only"
    rr.check_evidence(result["evidence"], "simulation_only")
    assert rig.adapter.calls == 1 and rig.adapter.side_effects == 1
    assert rig.port.writes == []
    request = rig.adapter.requests[0]
    assert set(request) == ADAPTER_REQUEST_KEYS
    assert request["stepId"] == "retest" and request["relayId"] == RELAY and request["roundNo"] == 3
    assert request["expectedVersion"] == {"artifactId": FIX_ART, "artifactVersion": 2}
    assert request["projectRoot"] == PROJECT_ROOT and request["allowedRoot"] == ALLOWED_ROOT
    assert request["allowedTools"] == ["read", "write", "test"]
    assert request["deliverables"] == DEFAULT_DELIVERABLES
    assert 0 < request["timeoutMs"] <= rr.ADAPTER_TIMEOUT_MS
    blob = json.dumps(request, ensure_ascii=False)
    for forbidden in (TID, "u-exec", UID_ACCEPT, "goal", "shell", "cmd", "command", "chat", "log"):
        assert forbidden not in blob
    state = rig.runner.state(RELAY)
    assert state["steps"][0]["phase"] == "completed"
    assert state["steps"][0]["externalState"] == "stop_confirmed"
    with pytest.raises(Problem):
        rig.runner.dispatch(RELAY, "retest", confirm=True)
    assert rig.adapter.calls == 1 and rig.adapter.side_effects == 1


def test_dispatch_requires_registered_verified_adapter(make):
    rig = make(view=make_view("retest"), adapters={})
    rig.runner.on_claimed(RELAY, "retest", claim())
    assert rig.runner.state(RELAY)["steps"][0]["mode"] == "manual_only"
    with pytest.raises(Problem):
        rig.runner.dispatch(RELAY, "retest", confirm=True)
    assert rig.adapter.calls == 0

    unverified = FakeAdapter(verified=False)
    rig2 = make(view=make_view("retest"), name="vault2", adapters={"fake-sandbox": unverified})
    rig2.runner.on_claimed(RELAY, "retest", claim())
    with pytest.raises(Problem):
        rig2.runner.dispatch(RELAY, "retest", confirm=True)
    assert unverified.calls == 0 and unverified.side_effects == 0

    refusing = rr.RefusingAdapter()
    with pytest.raises(Problem):
        refusing.invoke({})
    rig3 = make(view=make_view("retest"), name="vault3", adapters={"fake-sandbox": refusing})
    rig3.runner.on_claimed(RELAY, "retest", claim())
    with pytest.raises(Problem):
        rig3.runner.dispatch(RELAY, "retest", confirm=True)
    assert rig3.port.writes == []


@pytest.mark.parametrize("behavior", ["exception", "unknown", "failed", "bad_turn", "logs_turn"])
def test_dispatch_adapter_unknown_or_unclean_output_records_needs_check_without_retry(make, behavior):
    rig = make(view=make_view("retest"))
    rig.runner.on_claimed(RELAY, "retest", claim())
    rig.adapter.behavior = behavior
    with pytest.raises(Problem):
        rig.runner.dispatch(RELAY, "retest", confirm=True)
    state = rig.runner.state(RELAY)
    step = state["steps"][0]
    if behavior in ("bad_turn", "logs_turn"):
        # 受限输出未过白名单：进程已完成（externalState=stop_confirmed）但记录待核对并阻塞接力，不重试。
        assert step["phase"] == "blocked"
        assert step["externalState"] == "stop_confirmed"
        assert state["halt"] is not None and "outcome_blocked" in state["halt"]["reasons"]
        assert any(event["event"] == "outcome_blocked" for event in step["events"])
    else:
        assert step["phase"] == "needs_check"
        assert step["externalState"] == "unknown"
        assert state["halt"] is None
    assert rig.adapter.calls == 1 and rig.adapter.side_effects == 1
    assert rig.port.writes == []
    with pytest.raises(Problem):
        rig.runner.dispatch(RELAY, "retest", confirm=True)
    rig.runner.tick()
    assert rig.adapter.calls == 1 and rig.adapter.side_effects == 1
    assert rig.port.writes == []


# -- 断电、重启、迟到回执、reconcile -----------------------------------------------


def test_power_loss_during_adapter_restart_marks_needs_check_and_no_extra_side_effect(make):
    rig = make(view=make_view("retest"))
    rig.runner.on_claimed(RELAY, "retest", claim())
    rig.adapter.behavior = "power_loss"
    with pytest.raises(PowerLoss):
        rig.runner.dispatch(RELAY, "retest", confirm=True)
    assert rig.adapter.calls == 1 and rig.adapter.side_effects == 1
    assert rig.runner.state(RELAY)["steps"][0]["phase"] == "dispatching"

    fresh = rig.restart()
    step = fresh.state(RELAY)["steps"][0]
    assert step["phase"] == "needs_check"
    assert step["externalState"] == "unknown"
    assert any(e["event"] == "restart_needs_check" for e in step["events"])
    assert rig.adapter.calls == 1 and rig.adapter.side_effects == 1
    with pytest.raises(Problem):
        fresh.dispatch(RELAY, "retest", confirm=True)
    fresh.tick()
    assert rig.adapter.calls == 1 and rig.adapter.side_effects == 1
    with pytest.raises(Problem):
        fresh.on_claimed(RELAY, "retest", claim(attempt_id=ATTEMPT2, attempt_no=2))
    rig.adapter.probe_state = "stopped"
    probe = fresh.check_external(RELAY, "retest")
    assert probe["externalState"] == "stop_confirmed"
    assert probe["adapterCalls"] == 0
    assert "已停止" in probe["message"]
    assert rig.adapter.calls == 1 and rig.adapter.probes == 1 and rig.adapter.side_effects == 1
    assert rig.port.writes == []


def test_power_loss_after_dispatching_write_before_adapter_invoke(make, monkeypatch):
    rig = make(view=make_view("retest"))
    rig.runner.on_claimed(RELAY, "retest", claim())

    def crash_before_invoke(adapter, request):
        raise PowerLoss()

    monkeypatch.setattr(rig.runner, "_invoke_adapter", crash_before_invoke)
    with pytest.raises(PowerLoss):
        rig.runner.dispatch(RELAY, "retest", confirm=True)
    assert rig.adapter.calls == 0 and rig.adapter.side_effects == 0
    assert rig.runner.state(RELAY)["steps"][0]["phase"] == "dispatching"
    monkeypatch.undo()
    fresh = rig.restart()
    assert fresh.state(RELAY)["steps"][0]["phase"] == "needs_check"
    with pytest.raises(Problem):
        fresh.dispatch(RELAY, "retest", confirm=True)
    assert rig.adapter.calls == 0 and rig.adapter.side_effects == 0


def test_power_loss_after_adapter_return_before_writeback(make, monkeypatch):
    rig = make(view=make_view("retest"))
    rig.runner.on_claimed(RELAY, "retest", claim())

    def crash_before_writeback(*args, **kwargs):
        raise PowerLoss()

    monkeypatch.setattr(rig.runner, "_record_result", crash_before_writeback)
    with pytest.raises(PowerLoss):
        rig.runner.dispatch(RELAY, "retest", confirm=True)
    assert rig.adapter.calls == 1 and rig.adapter.side_effects == 1
    assert rig.runner.state(RELAY)["steps"][0]["phase"] == "dispatching"
    monkeypatch.undo()
    fresh = rig.restart()
    assert fresh.state(RELAY)["steps"][0]["phase"] == "needs_check"
    with pytest.raises(Problem):
        fresh.dispatch(RELAY, "retest", confirm=True)
    fresh.tick()
    assert rig.adapter.calls == 1 and rig.adapter.side_effects == 1
    with pytest.raises(Problem):
        fresh.on_claimed(RELAY, "retest", claim(attempt_id=ATTEMPT2, attempt_no=2))
    assert rig.adapter.calls == 1 and rig.adapter.side_effects == 1


def test_dispatch_blocked_by_existing_unknown_ledger(make):
    rig = make(view=make_view("retest"))
    rig.runner.on_claimed(RELAY, "retest", claim())
    now = T0
    with rig.vault.group_write():
        rig.runner.book.put_ledger_unlocked(
            rig.runner.identity,
            ROOM,
            RELAY,
            {
                "op": "task_relay_result",
                "requestId": "rl-fixture-unknown",
                "payload": {"op": "task_relay_result"},
                "digest": "c" * 64,
                "state": "unknown",
                "sentAtMs": now,
                "settledAtMs": now,
                "code": "",
                "outcome": "unknown",
            },
        )
    with pytest.raises(Problem):
        rig.runner.dispatch(RELAY, "retest", confirm=True)
    assert rig.adapter.calls == 0
    with pytest.raises(Problem):
        rig.runner.consent(RELAY, confirm=True)
    assert rig.port.writes == []


# -- 复测结果回传闸门与写前账本 -----------------------------------------------------


def acceptor_rig(make, view, *, name="vault", local=None, work=None, clock_seconds=None):
    local = local or make_local(
        uid=UID_ACCEPT,
        device_id=DEVICE_ACCEPT,
        tid=TID_ACCEPT,
        now_ms=T0,
        current_artifact={"artifactId": ART, "artifactVersion": 1},
        adapters=[],
    )
    return make(
        view=view,
        name=name,
        identity=["fixture", UID_ACCEPT, DEVICE_ACCEPT],
        local=local,
        work=work,
        clock_seconds=clock_seconds,
    )


def ready_check_view():
    """首测轮已交付但尚未结论（可回传 passed/not_reproduced/defect_confirmed）。"""
    rounds = [_round(1, "check", 0, CHECK_TASK, ART, 1, "delivered", (ART, 1))]
    return make_view("check", attempt=0, limit=2, rounds=rounds)


def ready_retest_view():
    rounds = [
        copy.deepcopy(CHECK_CLOSED),
        copy.deepcopy(FIX_DELIVERED),
        _round(3, "retest", 1, RETEST_TASK, FIX_ART, 2, "delivered", (RETEST_ART, 1)),
    ]
    return make_view("retest", attempt=1, limit=2, rounds=rounds)


def test_result_requires_confirm_then_writes_ledger_before_send_and_handles_replay(make):
    view = ready_check_view()
    rig = acceptor_rig(make, view)
    with pytest.raises(Problem):
        rig.runner.result(RELAY, round_no=1, outcome="passed", artifact_id=ART, artifact_version=1, confirm=False)
    assert rig.port.calls == []
    sent = rig.runner.result(RELAY, round_no=1, outcome="passed", artifact_id=ART, artifact_version=1, confirm=True)
    assert sent["code"] == "ok"
    assert rig.port.reads == 1 and len(rig.port.writes) == 1
    write = rig.port.writes[0]
    assert set(write) == {
        "op",
        "roomId",
        "agentsV2",
        "collabV1",
        "requestId",
        "expectedVersion",
        "relayId",
        "roundNo",
        "outcome",
        "artifactId",
        "artifactVersion",
    }
    assert write["expectedVersion"] == view["version"]
    assert write["artifactId"] == ART and write["artifactVersion"] == 1
    ledgers = rig.runner.state(RELAY)["ledgers"]
    assert len(ledgers) == 1 and ledgers[0]["state"] == "done" and ledgers[0]["code"] == "ok"
    assert rig.adapter.calls == 0

    replay = acceptor_rig(make, ready_check_view(), name="vault-replay")
    replay.port.mode = "replayed"
    out = replay.runner.result(RELAY, round_no=1, outcome="passed", artifact_id=ART, artifact_version=1, confirm=True)
    assert out["code"] == "replayed"
    assert len(replay.port.writes) == 1
    assert replay.runner.state(RELAY)["ledgers"][0]["state"] == "done"


def test_result_conflict_or_refusal_not_rewritten_or_retried(make):
    rig = acceptor_rig(make, ready_check_view())
    rig.port.mode = "conflict"
    with pytest.raises(Problem):
        rig.runner.result(RELAY, round_no=1, outcome="passed", artifact_id=ART, artifact_version=1, confirm=True)
    assert len(rig.port.writes) == 1
    state = rig.runner.state(RELAY)
    assert state["ledgers"][0]["state"] == "refused" and state["ledgers"][0]["code"] == "conflict"
    assert state["halt"]["state"] == "blocked"
    with pytest.raises(Problem):
        rig.runner.result(RELAY, round_no=1, outcome="passed", artifact_id=ART, artifact_version=1, confirm=True)
    assert len(rig.port.writes) == 1


def test_result_power_loss_ledger_pending_then_unknown_reconcile_same_request(make):
    rig = acceptor_rig(make, ready_check_view())
    rig.port.mode = "power_loss"
    with pytest.raises(PowerLoss):
        rig.runner.result(RELAY, round_no=1, outcome="passed", artifact_id=ART, artifact_version=1, confirm=True)
    assert len(rig.port.writes) == 1
    first = rig.port.writes[0]
    ledger = rig.runner.state(RELAY)["ledgers"][0]
    assert ledger["state"] == "pending"
    request_id = ledger["requestId"]

    fresh = rig.restart(identity=["fixture", UID_ACCEPT, DEVICE_ACCEPT], local=rig.local)
    ledger = fresh.state(RELAY)["ledgers"][0]
    assert ledger["state"] == "unknown" and ledger["outcome"] == "interrupted"
    with pytest.raises(Problem):
        fresh.result(RELAY, round_no=1, outcome="passed", artifact_id=ART, artifact_version=1, confirm=True)
    assert len(rig.port.writes) == 1

    rig.port.mode = "ok"
    with pytest.raises(Problem):
        fresh.reconcile(RELAY, request_id, confirm=False)
    assert len(rig.port.writes) == 1
    out = fresh.reconcile(RELAY, request_id, confirm=True)
    assert out["state"] == "done" and out["sent"] is True
    assert len(rig.port.writes) == 2
    assert rig.port.writes[1] == first
    assert rig.port.writes[1]["requestId"] == request_id
    assert rig.port.reads == 1
    done = fresh.reconcile(RELAY, request_id, confirm=True)
    assert done["state"] == "done" and done["sent"] is False
    assert len(rig.port.writes) == 2


def test_result_offline_or_malformed_marks_unknown_no_resend(make):
    rig = acceptor_rig(make, ready_check_view())
    rig.port.mode = "offline"
    with pytest.raises(Problem):
        rig.runner.result(RELAY, round_no=1, outcome="passed", artifact_id=ART, artifact_version=1, confirm=True)
    assert len(rig.port.writes) == 1
    entry = rig.runner.state(RELAY)["ledgers"][0]
    assert entry["state"] == "unknown" and entry["outcome"] == "unknown"
    with pytest.raises(Problem):
        rig.runner.result(RELAY, round_no=1, outcome="passed", artifact_id=ART, artifact_version=1, confirm=True)
    assert len(rig.port.writes) == 1

    malformed = acceptor_rig(make, ready_check_view(), name="vault-malformed")
    malformed.port.mode = "malformed"
    with pytest.raises(Problem):
        malformed.runner.result(RELAY, round_no=1, outcome="passed", artifact_id=ART, artifact_version=1, confirm=True)
    entry = malformed.runner.state(RELAY)["ledgers"][0]
    assert entry["state"] == "unknown" and entry["outcome"] == "malformed"
    with pytest.raises(Problem):
        malformed.runner.reconcile(RELAY, entry["requestId"], confirm=True)
    assert len(malformed.port.writes) == 2
    assert malformed.port.writes[0] == malformed.port.writes[1]
    assert malformed.runner.state(RELAY)["ledgers"][0]["state"] == "unknown"


def test_result_disconnected_halts_immediately(make):
    rig = acceptor_rig(make, ready_check_view())
    rig.port.mode = "disconnected"
    with pytest.raises(Problem) as info:
        rig.runner.result(RELAY, round_no=1, outcome="passed", artifact_id=ART, artifact_version=1, confirm=True)
    assert "失联" in str(info.value)
    state = rig.runner.state(RELAY)
    assert state["halt"]["state"] == "stopped" and "disconnected" in state["halt"]["reasons"]
    assert state["ledgers"][0]["state"] == "unknown"
    with pytest.raises(Problem):
        rig.runner.result(RELAY, round_no=1, outcome="passed", artifact_id=ART, artifact_version=1, confirm=True)
    assert len(rig.port.writes) == 1


RESULT_NEG_CASES = [
    (
        "old_version",
        {"round_no": 3, "outcome": "passed", "artifact_id": RETEST_ART, "artifact_version": 2},
        {},
        "version_mismatch",
    ),
    (
        "wrong_artifact",
        {"round_no": 3, "outcome": "passed", "artifact_id": FIX_ART, "artifact_version": 2},
        {"current_artifact": {"artifactId": FIX_ART, "artifactVersion": 2}},
        "version_mismatch",
    ),
    (
        "approval_missing",
        {"round_no": 3, "outcome": "passed", "artifact_id": RETEST_ART, "artifact_version": 1},
        {"approved_artifacts": [{"artifactId": ART, "artifactVersion": 1}, {"artifactId": FIX_ART, "artifactVersion": 2}]},
        "approval_missing",
    ),
    (
        "current_artifact_old",
        {"round_no": 3, "outcome": "passed", "artifact_id": RETEST_ART, "artifact_version": 1},
        {"current_artifact": {"artifactId": FIX_ART, "artifactVersion": 2}},
        "artifact_unproven",
    ),
    (
        "outcome_wrong_kind",
        {"round_no": 3, "outcome": "defect_confirmed", "artifact_id": RETEST_ART, "artifact_version": 1},
        {},
        "outcome_mismatch",
    ),
]


def test_result_version_gate_matrix_blocks_without_write_and_halts(make):
    for index, (case_id, args, local_kw, expected_reason) in enumerate(RESULT_NEG_CASES):
        local_args = {
            "uid": UID_ACCEPT,
            "device_id": DEVICE_ACCEPT,
            "tid": TID_ACCEPT,
            "now_ms": T0,
            "current_artifact": {"artifactId": RETEST_ART, "artifactVersion": 1},
            "adapters": [],
        }
        local_args.update(local_kw)
        local = make_local(**local_args)
        rig = acceptor_rig(make, ready_retest_view(), name=f"vault-{index}", local=local)
        with pytest.raises(Problem) as info:
            rig.runner.result(RELAY, confirm=True, **args)
        assert expected_reason in str(info.value), case_id
        assert rig.port.writes == [], case_id
        state = rig.runner.state(RELAY)
        assert state["halt"] is not None and state["halt"]["state"] == "blocked", case_id
        assert "version_mismatch" in state["halt"]["reasons"], case_id
        with pytest.raises(Problem):
            rig.runner.result(RELAY, confirm=True, **args)
        assert rig.port.writes == [], case_id


def test_result_gate_blocks_undelivered_round_without_write(make):
    local = make_local(
        uid=UID_ACCEPT,
        device_id=DEVICE_ACCEPT,
        tid=TID_ACCEPT,
        now_ms=T0,
        current_artifact={"artifactId": FIX_ART, "artifactVersion": 2},
        adapters=[],
    )
    rig = acceptor_rig(make, make_view("retest"), name="vault-undelivered", local=local)
    with pytest.raises(Problem) as info:
        rig.runner.result(RELAY, round_no=3, outcome="passed", artifact_id=FIX_ART, artifact_version=2, confirm=True)
    assert "not_delivered" in str(info.value)
    assert rig.port.writes == []


def test_result_gate_rejects_short_sha_round_mismatch_and_closed_round(make):
    rig = acceptor_rig(make, ready_check_view())
    with pytest.raises(Problem):
        rig.runner.result(RELAY, round_no=1, outcome="passed", artifact_id="0a1b2c3", artifact_version=1, confirm=True)
    assert rig.port.writes == []
    assert [call["op"] for call in rig.port.calls] == ["task_relay_get"]
    with pytest.raises(Problem):
        rig.runner.result(RELAY, round_no=2, outcome="passed", artifact_id=ART, artifact_version=1, confirm=True)
    assert rig.port.writes == []
    closed_view = ready_check_view()
    closed_view["rounds"][0].update(outcome="passed", closedAtMs=T0 + 5000)
    closed_view["summary"] = make_summary("passed", 0, 2)
    closed_view["phase"] = "passed"
    closed = acceptor_rig(make, closed_view, name="vault-closed")
    with pytest.raises(Problem):
        closed.runner.result(RELAY, round_no=1, outcome="passed", artifact_id=ART, artifact_version=1, confirm=True)
    assert closed.port.writes == []


# -- 执行人经 T06 task_submit 提交 ------------------------------------------------


def completed_rig(make, name="vault", work=None):
    work = work or FakeWorkPort()
    rig = make(view=make_view("retest"), name=name, work=work)
    rig.runner.on_claimed(RELAY, "retest", claim())
    rig.runner.dispatch(RELAY, "retest", confirm=True)
    return rig, work


def valid_outcome():
    return {
        "kind": "text",
        "ref": "虚构复核完成：同一虚构版本核对通过。",
        "summary": "虚构复核完成：同一虚构版本核对通过。",
        "verify": "虚构核对：同版重跑通过。",
        "limits": "仅虚构数据。",
    }


def test_submit_work_happy_path_strict_envelope_and_ledger(make):
    rig, work = completed_rig(make)
    with pytest.raises(Problem):
        rig.runner.submit_work(RELAY, "retest", outcome=valid_outcome(), confirm=False)
    assert work.calls == []
    with pytest.raises(Problem):
        rig.runner.submit_work(RELAY, "retest", outcome=dict(valid_outcome(), summary="别的结论"), confirm=True)
    assert work.calls == []
    for bad in (
        dict(valid_outcome(), ref="file:///C:/fixture/a.txt"),
        dict(valid_outcome(), kind="link", ref="C:\\fixture\\a.txt"),
        dict(valid_outcome(), kind="repo", ref="https://example.invalid/repo", commitSha="0a1b2c3"),
        dict(valid_outcome(), extra="x"),
        {k: v for k, v in valid_outcome().items() if k != "verify"},
    ):
        with pytest.raises(Problem):
            rig.runner.submit_work(RELAY, "retest", outcome=bad, confirm=True)
    assert work.calls == []
    result = rig.runner.submit_work(RELAY, "retest", outcome=valid_outcome(), confirm=True)
    assert result["artifactVersion"] == 3 and result["artifactId"] == SUBMIT_ART
    assert result["evidenceKind"] == "simulation_only"
    assert len(work.calls) == 1
    payload = work.calls[0]
    assert set(payload) == {
        "op",
        "roomId",
        "agentsV2",
        "collabV1",
        "taskId",
        "requestId",
        "expectedVersion",
        "attemptId",
        "kind",
        "ref",
        "summary",
        "verify",
        "limits",
    }
    assert payload["op"] == "task_submit" and payload["attemptId"] == ATTEMPT
    blob = json.dumps(payload, ensure_ascii=False)
    for forbidden in (TID, PROJECT_ROOT, "allowedRoot", "file:", "C:\\"):
        assert forbidden not in blob
    state = rig.runner.state(RELAY)
    assert state["steps"][0]["phase"] == "submitted"
    assert state["ledgers"][0]["state"] == "done" and state["ledgers"][0]["op"] == "task_submit"
    with pytest.raises(Problem):
        rig.runner.submit_work(RELAY, "retest", outcome=valid_outcome(), confirm=True)
    assert len(work.calls) == 1


def test_submit_work_power_loss_reconcile_same_request(make):
    rig, work = completed_rig(make)
    work.mode = "power_loss"
    with pytest.raises(PowerLoss):
        rig.runner.submit_work(RELAY, "retest", outcome=valid_outcome(), confirm=True)
    assert len(work.calls) == 1
    first = work.calls[0]
    request_id = first["requestId"]
    ledger = rig.runner.state(RELAY)["ledgers"][0]
    assert ledger["state"] == "pending"
    fresh = rig.restart(work=work)
    assert fresh.state(RELAY)["ledgers"][0]["state"] == "unknown"
    with pytest.raises(Problem):
        fresh.submit_work(RELAY, "retest", outcome=valid_outcome(), confirm=True)
    assert len(work.calls) == 1
    work.mode = "ok"
    out = fresh.reconcile(RELAY, request_id, confirm=True)
    assert out["state"] == "done" and out["sent"] is True
    assert len(work.calls) == 2 and work.calls[1] == first
    assert fresh.state(RELAY)["steps"][0]["phase"] == "submitted"
    assert fresh.reconcile(RELAY, request_id, confirm=True)["sent"] is False
    assert len(work.calls) == 2


def test_submit_work_offline_refused_malformed_paths(make):
    rig, work = completed_rig(make, name="vault-offline")
    work.mode = "offline"
    with pytest.raises(Problem):
        rig.runner.submit_work(RELAY, "retest", outcome=valid_outcome(), confirm=True)
    assert rig.runner.state(RELAY)["ledgers"][0]["state"] == "unknown"
    with pytest.raises(Problem):
        rig.runner.submit_work(RELAY, "retest", outcome=valid_outcome(), confirm=True)
    assert len(work.calls) == 1

    rig2, work2 = completed_rig(make, name="vault-refused")
    work2.mode = "refused"
    with pytest.raises(Problem):
        rig2.runner.submit_work(RELAY, "retest", outcome=valid_outcome(), confirm=True)
    ledger = rig2.runner.state(RELAY)["ledgers"][0]
    assert ledger["state"] == "refused" and ledger["code"] == "artifact_invalid"
    halt = rig2.runner.state(RELAY)["halt"]
    assert halt["state"] == "blocked" and "result_refused" in halt["reasons"]
    with pytest.raises(Problem):
        rig2.runner.submit_work(RELAY, "retest", outcome=valid_outcome(), confirm=True)
    assert len(work2.calls) == 1

    rig3, work3 = completed_rig(make, name="vault-malformed")
    work3.mode = "malformed"
    with pytest.raises(Problem):
        rig3.runner.submit_work(RELAY, "retest", outcome=valid_outcome(), confirm=True)
    assert rig3.runner.state(RELAY)["ledgers"][0]["state"] == "unknown"
    assert rig3.runner.state(RELAY)["ledgers"][0]["outcome"] == "malformed"


def test_submit_work_rejects_manual_phase_or_missing_port(make):
    rig = make(view=make_view("retest"), capability=manual_capability(now_ms=T0))
    rig.runner.on_claimed(RELAY, "retest", claim())
    with pytest.raises(Problem):
        rig.runner.submit_work(RELAY, "retest", outcome=valid_outcome(), confirm=True)

    rig2 = make(view=make_view("retest"), name="vault2", work=FakeWorkPort())
    rig2.runner.on_claimed(RELAY, "retest", claim())
    with pytest.raises(Problem):
        rig2.runner.submit_work(RELAY, "retest", outcome=valid_outcome(), confirm=True)  # 未完成适配器步骤
    rig2.runner.dispatch(RELAY, "retest", confirm=True)
    rig2.work.context_override = {
        "roomId": ROOM,
        "taskId": RETEST_TASK,
        "attemptId": ATTEMPT2,
        "expectedVersion": 9,
    }
    with pytest.raises(Problem):
        rig2.runner.submit_work(RELAY, "retest", outcome=valid_outcome(), confirm=True)
    assert rig2.work.calls == []


# -- 止损：失联/暂停/撤权/到期/权限 ------------------------------------------------


HALT_VIEW_CASES = [
    ("paused", "paused", None, "blocked", "paused"),
    ("stopped", "stopped", None, "stopped", "stopped"),
    ("blocked_unauthorized", "blocked", "unauthorized", "blocked", "blocked_unauthorized"),
    ("blocked_disconnected", "blocked", "disconnected", "blocked", "blocked_disconnected"),
    ("blocked_environment", "blocked", "environment_failed", "blocked", "blocked_environment_failed"),
    ("blocked_version", "blocked", "version_mismatch", "blocked", "version_mismatch"),
    ("limit_reached", "limit_reached", None, "stopped", "limit_reached"),
]


@pytest.mark.parametrize("case_id, phase, block_reason, expected_state, expected_reason", HALT_VIEW_CASES)
def test_halt_on_paused_stopped_blocked_limit(make, case_id, phase, block_reason, expected_state, expected_reason):
    view = make_view(phase, block_reason=block_reason)
    rig = make(view=view, name="vault-" + case_id)
    rig.runner.tick()
    state = rig.runner.state(RELAY)
    assert state["halt"] is not None, case_id
    assert state["halt"]["state"] == expected_state, case_id
    assert expected_reason in state["halt"]["reasons"], case_id
    assert rig.runner.timers_stopped is True
    assert rig.adapter.calls == 0 and rig.port.writes == []
    with pytest.raises(Problem):
        rig.runner.consent(RELAY, confirm=True)
    with pytest.raises(Problem):
        rig.runner.control(RELAY, "pause", confirm=True)
    with pytest.raises(Problem):
        rig.runner.dispatch(RELAY, "retest", confirm=True)
    assert rig.port.writes == []


def test_halt_on_read_relay_paused_and_deadline_expired(make):
    view = make_view("paused")
    rig = make(view=view)
    # 先篡改本地保存的阶段为 retest，再经只读刷新观察到 paused，立刻止损。
    retest = make_view("retest")
    with rig.vault.group_write():
        rig.runner.book.put_view_unlocked(rig.runner.identity, ROOM, RELAY, retest, retest["version"])
    out = rig.runner.read_relay(ROOM, RELAY)
    assert out["phase"] == "paused"
    state = rig.runner.state(RELAY)
    assert state["halt"]["state"] == "blocked" and "paused" in state["halt"]["reasons"]
    assert rig.port.reads == 1 and rig.port.writes == []

    deadline_view = make_view("retest", deadline_ms=T0 + 500)
    expired = make(view=deadline_view, name="vault-expired", clock_seconds=(T0 + 600) / 1000.0)
    expired.runner.tick()
    state = expired.runner.state(RELAY)
    assert state["halt"]["state"] == "stopped" and "expired" in state["halt"]["reasons"]
    with pytest.raises(Problem):
        expired.runner.dispatch(RELAY, "retest", confirm=True)
    assert expired.adapter.calls == 0


def test_tick_disconnected_revoked_permission_and_task_blocked(make):
    scenarios = [
        ("disconnected", {"disconnected": True}, {}, "stopped", "disconnected"),
        ("lost", {"lost": True}, {}, "stopped", "disconnected"),
        ("revoked_local", {}, {"revoked": True}, "stopped", "revoked"),
        ("permission_false", {}, {"permission_ok": False}, "stopped", "permission_denied"),
        ("task_revoked", {"task_blocked": "revoked"}, {}, "stopped", "revoked"),
        ("task_permission", {"task_blocked": "permission_changed"}, {}, "stopped", "revoked"),
        ("task_device", {"task_blocked": "device_disconnected"}, {}, "stopped", "disconnected"),
        ("task_lease", {"task_blocked": "lease_expired"}, {}, "stopped", "disconnected"),
        ("task_stopped", {"task_blocked": "stopped"}, {}, "stopped", "task_blocked"),
        ("task_other", {"task_blocked": "artifact_changed"}, {}, "stopped", "task_blocked"),
    ]
    for index, (case_id, tick_kw, local_kw, state_name, reason) in enumerate(scenarios):
        rig = make(
            view=make_view("retest"),
            name=f"vault-{index}",
            local=make_local(now_ms=T0, **local_kw),
        )
        if not local_kw.get("revoked") and local_kw.get("permission_ok", True):
            rig.runner.on_claimed(RELAY, "retest", claim())
        rig.runner.tick(**tick_kw)
        state = rig.runner.state(RELAY)
        assert state["halt"] is not None, case_id
        assert state["halt"]["state"] == state_name, case_id
        assert reason in state["halt"]["reasons"], case_id
        if state["steps"]:
            assert state["steps"][0]["phase"] == state_name, case_id
            assert state["steps"][0]["externalState"] == "not_started", case_id
        assert rig.adapter.calls == 0 and rig.port.writes == [], case_id
        with pytest.raises(Problem):
            rig.runner.dispatch(RELAY, "retest", confirm=True)
        assert rig.adapter.calls == 0


def test_halt_external_state_three_states_and_no_auto_abort(make):
    # 已调用但未确认：stop_unconfirmed，不自动中止其他本机进程。
    rig = make(view=make_view("retest"))
    rig.runner.on_claimed(RELAY, "retest", claim())
    rig.adapter.behavior = "power_loss"
    with pytest.raises(PowerLoss):
        rig.runner.dispatch(RELAY, "retest", confirm=True)
    fresh = rig.restart()
    fresh.tick(disconnected=True)
    state = fresh.state(RELAY)
    step = state["steps"][0]
    assert state["halt"]["state"] == "stopped"
    assert step["phase"] == "stopped"
    assert step["externalState"] == "stop_unconfirmed"
    assert "可能仍在运行" in state["externalMessage"]
    assert "不自动中止" in state["externalMessage"]
    assert rig.adapter.stop_calls == 0
    assert rig.adapter.calls == 1 and rig.adapter.side_effects == 1

    # 适配器确认已停止：只有 probe 返回 stopped 才是 stop_confirmed。
    rig.adapter.probe_state = "stopped"
    fresh2 = rig.restart()
    fresh2.tick(disconnected=True)
    state2 = fresh2.state(RELAY)
    assert state2["steps"][0]["externalState"] == "stop_confirmed"
    assert "已停止" in state2["externalMessage"]
    assert rig.adapter.stop_calls == 0

    # 从未开始：not_started。
    never = make(view=make_view("retest"), name="vault-never")
    never.runner.on_claimed(RELAY, "retest", claim())
    never.runner.tick(task_blocked="revoked")
    assert never.runner.state(RELAY)["steps"][0]["externalState"] == "not_started"
    assert "未开始" in never.runner.state(RELAY)["externalMessage"]


def test_halt_blocks_all_further_commands_and_adapter_never_called(make):
    rig = make(view=make_view("retest"), work=FakeWorkPort())
    rig.runner.on_claimed(RELAY, "retest", claim())
    rig.runner.tick(disconnected=True)
    before = len(rig.port.calls)
    for call in (
        lambda: rig.runner.consent(RELAY, confirm=True),
        lambda: rig.runner.control(RELAY, "stop", confirm=True),
        lambda: rig.runner.dispatch(RELAY, "retest", confirm=True),
        lambda: rig.runner.result(RELAY, round_no=3, outcome="passed", artifact_id=RETEST_ART, artifact_version=1, confirm=True),
        lambda: rig.runner.submit_work(RELAY, "retest", outcome=valid_outcome(), confirm=True),
        lambda: rig.runner.reconcile(RELAY, "rl-any", confirm=True),
    ):
        with pytest.raises(Problem):
            call()
    assert len(rig.port.calls) == before
    assert rig.port.writes == []
    assert rig.adapter.calls == 0 and rig.work.calls == []
    assert rig.runner.timers_stopped is True


def test_read_relay_disconnected_halts_known_relay_and_malformed_no_state_change(make):
    rig = make(view=make_view("retest"))
    rig.port.read_mode = "disconnected"
    with pytest.raises(Problem):
        rig.runner.read_relay(ROOM, RELAY)
    state = rig.runner.state(RELAY)
    assert state["halt"]["state"] == "stopped" and "disconnected" in state["halt"]["reasons"]
    assert rig.port.writes == []

    for mode in ("malformed", "gone", "offline"):
        other = make(view=make_view("retest"), name="vault-" + mode)
        other.port.read_mode = mode
        with pytest.raises(Problem):
            other.runner.read_relay(ROOM, RELAY)
        assert other.runner.state(RELAY)["halt"] is None
        assert other.port.writes == []


def test_control_pause_and_stop_halt_locally_after_success(make):
    rig = make(view=make_view("check"))
    rig.runner.read_relay(ROOM, RELAY)
    out = rig.runner.control(RELAY, "pause", confirm=True)
    assert out["code"] == "ok"
    state = rig.runner.state(RELAY)
    assert state["halt"]["state"] == "blocked" and "paused" in state["halt"]["reasons"]
    with pytest.raises(Problem):
        rig.runner.consent(RELAY, confirm=True)
    assert len(rig.port.writes) == 1


# -- 交接与公开结论 -------------------------------------------------------------


def test_handoff_structured_fields_privacy_and_responsible_only(make):
    sensitive = FIXTURE["sensitive"]
    view = make_view(
        "retest",
        goal="虚构目标 " + sensitive[0]["value"] + " " + sensitive[2]["value"],
        acceptance="虚构验收 " + sensitive[3]["value"],
    )
    view["createdAtMs"] = T0
    rig = make(view=view)
    out = rig.runner.handoff(RELAY)
    assert set(out) == HANDOFF_KEYS
    assert out["to"] == {"role": "tester", "uid": UID_EXEC}
    assert out["roundNo"] == 3 and out["kind"] == "retest"
    assert out["input"] == {"artifactId": FIX_ART, "artifactVersion": 2}
    assert out["delivered"] is None
    assert out["reproduce"]["artifactId"] == FIX_ART and out["reproduce"]["artifactVersion"] == 2
    assert out["reproduce"]["environmentDigest"] == hashlib.sha256(pack(rig.capability["evidence"])).hexdigest()
    assert out["reproduce"]["allowedTools"] == ["read", "test", "write"]
    assert out["reproduce"]["deadlineMs"] == DEADLINE
    assert len(out["reproduce"]["expectedChecks"]) == 3
    assert out["acceptanceEntry"] == {"op": "task_relay_result", "roundNo": 3, "roundKind": "retest", "requiresRefresh": True}
    assert [s["stepId"] for s in out["steps"]] == ["check", "fix", "retest"]
    assert out["evidenceKind"] == "simulation_only"
    blob = json.dumps(out, ensure_ascii=False)
    for secret in (TID, PROJECT_ROOT, ALLOWED_ROOT, DEVICE_EXEC, DEVICE_ACCEPT, UID_ACCEPT, UID_PROPOSER):
        assert secret not in blob
    for item in sensitive:
        assert item["value"] not in blob
        assert item["value"] not in out["preview"]
    group_report.validate_summary(out["summary"], secrets=[RELAY, TID, PROJECT_ROOT, FIX_ART, ART])
    assert out["preview"] == group_report.render_preview(
        out["summary"], view["summary"]["phase"], view["summary"].get("terminalBasis")
    )
    assert rig.port.writes == [] and rig.adapter.calls == 0
    rr.check_evidence(out["evidence"], "simulation_only")


def test_handoff_delivered_round_and_private_label_fail_closed(make):
    passed = make(view=make_view("passed"))
    out = passed.runner.handoff(RELAY)
    assert out["to"] == {"role": "acceptor", "uid": UID_ACCEPT}
    assert out["delivered"] == {"artifactId": RETEST_ART, "artifactVersion": 1}
    assert out["evidenceKind"] == "simulation_only"

    leaky_steps = copy.deepcopy(DEFAULT_STEPS)
    leaky_steps[2]["label"] = "复核 " + FIXTURE["sensitive"][0]["value"]
    leaky = make(view=make_view("retest", steps=leaky_steps), name="vault-leaky")
    with pytest.raises(Problem):
        leaky.runner.handoff(RELAY)
    assert leaky.port.writes == []


def test_public_conclusion_matrix_and_separation_from_handoff(make):
    cases = [
        ("pending_consent", None),
        ("check", None),
        ("fix", None),
        ("retest", None),
        ("paused", None),
        ("blocked", "version_mismatch"),
        ("blocked", "environment_failed"),
        ("blocked", "disconnected"),
        ("blocked", "unauthorized"),
        ("passed", None),
        ("not_reproduced", None),
        ("limit_reached", None),
        ("stopped", None),
    ]
    for index, (phase, block_reason) in enumerate(cases):
        case = summary_case(phase, block_reason)
        view = make_view(phase, attempt=case["attempt"], limit=case["limit"], block_reason=block_reason)
        rig = make(view=view, name=f"vault-pub-{index}")
        if phase == "passed":
            rig.runner.tick()
        out = rig.runner.public_conclusion(RELAY)
        assert set(out) == PUBLIC_KEYS, phase
        assert out["phase"] == case["summaryPhase"], (phase, block_reason)
        assert out.get("terminalBasis") == case.get("terminalBasis"), (phase, block_reason)
        expected_heading = case["heading"].format(attempt=case["attempt"], limit=case["limit"])
        assert out["summary"]["heading"] == expected_heading
        assert out["preview"] == group_report.render_preview(out["summary"], out["phase"], out.get("terminalBasis"))
        assert out["reportSubmitted"] is False
        assert out["evidenceKind"] == "simulation_only"
        rr.check_evidence(out["evidence"], "simulation_only")
        blob = json.dumps(out, ensure_ascii=False)
        for secret in (RELAY, TOPIC, ART, FIX_ART, RETEST_ART, TID, PROJECT_ROOT, UID_EXEC, UID_ACCEPT, DEVICE_EXEC):
            assert secret not in out["preview"], (phase, secret)
            assert secret not in json.dumps(out["summary"], ensure_ascii=False), (phase, secret)
        for secret in (TOPIC, ART, FIX_ART, RETEST_ART, TID, PROJECT_ROOT, UID_EXEC, UID_ACCEPT, DEVICE_EXEC):
            assert secret not in blob, (phase, secret)
        assert rig.port.writes == [] and rig.port.reads == 0 and rig.adapter.calls == 0
        assert "reproduce" not in out and "steps" not in out and "to" not in out


def test_public_conclusion_manual_capability_and_real_evidence_kinds(make):
    manual = make(
        view=make_view("retest"),
        name="vault-manual-pub",
        capability=manual_capability(now_ms=T0),
        synthetic=False,
    )
    out = manual.runner.public_conclusion(RELAY)
    assert out["evidenceKind"] == "manual_only"
    rr.check_evidence(out["evidence"], "manual_only")
    assert out["evidence"]["provesAutomaticExecution"] is False

    real = make(view=make_view("passed"), name="vault-real-pub", synthetic=False)
    out_real = real.runner.public_conclusion(RELAY)
    assert out_real["evidenceKind"] == "verified_sandbox"
    rr.check_evidence(out_real["evidence"], "verified_sandbox")
    assert out_real["evidence"]["provesAutomaticExecution"] is True
    assert out_real["evidence"]["branchVerifiedWithSynthetic"] is False


# -- 证据分离与负控 -------------------------------------------------------------


def test_evidence_three_kinds_separate_and_manual_never_proves_auto():
    sim = rr.evidence_record(rr.EVIDENCE_SIMULATION, synthetic=True, detail="Fake 适配器与假时钟")
    manual = rr.evidence_record(rr.EVIDENCE_MANUAL, synthetic=False, detail="本机 manual_only")
    sandbox = rr.evidence_record(rr.EVIDENCE_SANDBOX, synthetic=True, detail="合成证据仅验证分支")
    real = rr.evidence_record(rr.EVIDENCE_SANDBOX, synthetic=False, detail="真机受限执行")
    assert set(sim) == rr.EVIDENCE_KEYS
    rr.check_evidence(sim, "simulation_only")
    rr.check_evidence(manual, "manual_only")
    rr.check_evidence(sandbox, "verified_sandbox")
    rr.check_evidence(real, "verified_sandbox")
    assert sim["provesAutomaticExecution"] is False and sim["provesManualPath"] is False
    assert manual["provesAutomaticExecution"] is False and manual["provesManualPath"] is True
    assert sandbox["provesAutomaticExecution"] is False and sandbox["branchVerifiedWithSynthetic"] is True
    assert real["provesAutomaticExecution"] is True
    with pytest.raises(Problem):
        rr.check_evidence(manual, "verified_sandbox")
    with pytest.raises(Problem):
        rr.check_evidence(sim, "verified_sandbox")
    with pytest.raises(Problem):
        rr.relabel_evidence(manual, "verified_sandbox")
    with pytest.raises(Problem):
        rr.relabel_evidence(sim, "verified_sandbox")
    assert rr.relabel_evidence(manual, "manual_only") == manual
    summary = rr.evidence_summary([sim, manual, sandbox, real])
    assert summary["simulation_only"]["count"] == 1
    assert summary["manual_only"]["count"] == 1
    assert summary["verified_sandbox"]["count"] == 2
    assert summary["manual_only"]["provesAutomaticExecution"] is False
    assert summary["simulation_only"]["provesAutomaticExecution"] is False
    assert summary["verified_sandbox"]["provesAutomaticExecution"] is True


def test_manual_path_evidence_cannot_be_promoted_to_automatic():
    manual_entry_evidence = rr.evidence_record(rr.EVIDENCE_MANUAL, synthetic=False, detail="手动入口")
    tampered = dict(manual_entry_evidence)
    tampered["evidenceKind"] = "verified_sandbox"
    with pytest.raises(Problem):
        rr.check_evidence(tampered, "manual_only")
    with pytest.raises(Problem):
        rr.relabel_evidence(manual_entry_evidence, "verified_sandbox")
    derive = rr.evidence_summary([manual_entry_evidence])
    assert derive["verified_sandbox"]["count"] == 0
    assert derive["manual_only"]["provesAutomaticExecution"] is False
    with pytest.raises(Problem):
        rr.evidence_summary([tampered])


def test_negative_control_duplicate_actionkey_guard_is_load_bearing(make, monkeypatch):
    rig = make(view=make_view("retest"))
    rig.runner.on_claimed(RELAY, "retest", claim())
    with pytest.raises(Problem):
        rig.runner.on_claimed(RELAY, "retest", claim(attempt_id=ATTEMPT2, attempt_no=2))
    # 负控：移除 actionKey 复用检查后，重复领取不再被拒，并会再次调用适配器。
    monkeypatch.setattr(rig.runner, "_existing_step", lambda *args: None)
    rig.runner.on_claimed(RELAY, "retest", claim(attempt_id=ATTEMPT2, attempt_no=2))
    state = rig.runner.state(RELAY)
    assert len(state["steps"]) == 1
    assert state["steps"][0]["attemptId"] == ATTEMPT2
    rig.runner.dispatch(RELAY, "retest", confirm=True)
    assert rig.adapter.calls == 1 and rig.adapter.side_effects == 1


def test_negative_control_dispatching_prewrite_guard_is_load_bearing(make, monkeypatch):
    rig = make(view=make_view("retest"))
    rig.runner.on_claimed(RELAY, "retest", claim())

    def no_write(room_id, relay_id, action_key, now):
        return rig.runner._step_by_id(room_id, relay_id, "retest")

    monkeypatch.setattr(rig.runner, "_begin_dispatch", no_write)
    rig.adapter.behavior = "power_loss"
    with pytest.raises(PowerLoss):
        rig.runner.dispatch(RELAY, "retest", confirm=True)
    assert rig.runner.state(RELAY)["steps"][0]["phase"] == "ready"
    monkeypatch.undo()
    fresh = rig.restart()
    assert fresh.state(RELAY)["steps"][0]["phase"] == "ready"
    # 缺少写前状态时，重启后仍可再次调用适配器：副作用计数增加。
    rig.adapter.behavior = "ok"
    fresh.dispatch(RELAY, "retest", confirm=True)
    assert rig.adapter.calls == 2 and rig.adapter.side_effects == 2


def test_negative_control_result_version_gate_is_load_bearing(make, monkeypatch):
    rig = acceptor_rig(make, ready_retest_view())
    with pytest.raises(Problem):
        rig.runner.result(RELAY, round_no=3, outcome="passed", artifact_id=RETEST_ART, artifact_version=2, confirm=True)
    assert rig.port.writes == []
    other = acceptor_rig(make, ready_retest_view(), name="vault-nc")
    monkeypatch.setattr(rr, "verify_result_ready", lambda *args, **kwargs: {"ok": True, "reasons": []})
    out = other.runner.result(RELAY, round_no=3, outcome="passed", artifact_id=RETEST_ART, artifact_version=2, confirm=True)
    assert out["code"] == "ok"
    assert len(other.port.writes) == 1
    assert other.runner.state(RELAY)["halt"] is None


def test_negative_control_manual_adapter_guard_would_fail_if_called():
    adapter = FakeAdapter(behavior="raise")
    with pytest.raises(AssertionError):
        adapter.invoke({})
    assert adapter.calls == 1 and adapter.side_effects == 0


# -- 写入范围、零汇报写入与模块纯净度 --------------------------------------------


def test_runner_only_writes_relay_kinds_and_never_report_or_unsolicited_ops(make):
    rig = make(view=make_view("retest"), work=FakeWorkPort(), store_recorder=True)
    rig.runner.on_claimed(RELAY, "retest", claim())
    rig.runner.dispatch(RELAY, "retest", confirm=True)
    rig.runner.submit_work(RELAY, "retest", outcome=valid_outcome(), confirm=True)
    rig.runner.manual_entry(RELAY, "retest")
    rig.runner.handoff(RELAY)
    rig.runner.public_conclusion(RELAY)
    kinds = set(rig.store.kinds)
    assert kinds <= {"relay_index", "relay_room", "relay_view", "relay_step", "relay_ledger"}
    assert all(kind.startswith("relay_") for kind in kinds)
    ops = [call["op"] for call in rig.port.calls]
    assert set(ops) <= set(rr.RELAY_OPS)
    assert ops == []  # 没有显式 consent/control/result/read 时端口零调用
    work_ops = [call["op"] for call in rig.work.calls]
    assert work_ops == ["task_submit"]
    source = Path(rr.__file__).read_text("utf-8")
    for forbidden in ("room_report_submit", "room_report_outbox", "room_outbox", "feishu", "approve_room", "task_relay_approve"):
        assert forbidden not in source


def test_module_purity_ast_imports_and_no_execution_primitives():
    source = Path(rr.__file__).read_text("utf-8")
    tree = ast.parse(source)
    imports = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                imports.add(node.module)
            else:
                for alias in node.names:
                    imports.add(alias.name)
    assert imports == {"__future__", "hashlib", "re", "time", "group_report", "work_client", "work_review", "common"}
    names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    for forbidden in ("open", "eval", "exec", "compile", "__import__", "os", "subprocess", "socket", "urllib", "pathlib"):
        assert forbidden not in names
    for text in ("subprocess", "os.system", "Popen", "shell=True", "socket", "urllib", "pathlib", "PySide", "codex"):
        assert text not in source
    assert rr.RELAY_OPS == (
        "task_relay_propose",
        "task_relay_confirm",
        "task_relay_result",
        "task_relay_control",
        "task_relay_get",
    )
    assert rr.RELAY_WRITE_OPS == rr.RELAY_OPS[:4]
    assert rr.EVIDENCE_KINDS == ("simulation_only", "manual_only", "verified_sandbox")


def test_default_runner_has_no_network_or_adapter_side_effects(make):
    rig = make(view=make_view("retest"), adapters={}, port=None)
    rig.runner.relay_call = None
    with pytest.raises(Problem):
        rig.runner.read_relay(ROOM, RELAY)
    with pytest.raises(Problem):
        rig.runner.consent(RELAY, confirm=True)
    rig.runner.on_claimed(RELAY, "retest", claim())
    with pytest.raises(Problem):
        rig.runner.dispatch(RELAY, "retest", confirm=True)
    assert rig.runner.state(RELAY)["steps"][0]["mode"] == "manual_only"
    assert rig.port.calls == []
