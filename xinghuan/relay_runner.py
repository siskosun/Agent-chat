"""D02 本机有限次自动接力（Issue #36）的纯逻辑执行器。

本模块消费三份既有合同，不修改它们、不另造远程协议：

- D01（Halo #163，main ``19a44ff``）：五个 ``task_relay_*`` 严格信封与
  ``RelayView`` 25 键白名单、结果码闭集、阶段/终态与 C02 摘要映射；
- T06（Agent-chat #4b，``work_client``）：``WorkBook`` 密封记录、``task_*`` 请求
  构造/严格解析、异常分类与 ``new_request_id``/``request_digest``；
- T02（``work_review``）：本机能力判定、``prepareReview``/``decide``/``selectOutcome``；
- C03（``group_report``）：``build_summary``/``validate_summary``/``render_preview``。

模块只导入 ``__future__``、标准库纯计算模块（``hashlib``/``re``/``time``）与
``.common``/``.work_review``/``.work_client``/``.group_report``；不导入界面库、操作系统
接口、子进程、网络套接字、URL 库或路径库，也不调用外部命令行工具；不读写磁盘与环境变量；
所有网络只经注入的 ``relay_call``/``work`` 端口，所有本机执行只经注入的受限适配器
（默认拒绝占位，本机 T02 实测结论为 ``manual_only``）。任务文本一律当作不可信材料。
"""

from __future__ import annotations

import hashlib
import re
import time

from . import group_report, work_client, work_review
from .common import Problem, check, pack, safe_text, valid_id

# -- 协议常量（只读对齐 Halo main 19a44ff 的 room-relay.ts / docs/room-relay.md） -----

RELAY_OPS = (
    "task_relay_propose",
    "task_relay_confirm",
    "task_relay_result",
    "task_relay_control",
    "task_relay_get",
)
RELAY_WRITE_OPS = RELAY_OPS[:4]
RELAY_READ_OPS = ("task_relay_get",)
RELAY_LIMIT_MIN = 1
RELAY_LIMIT_MAX = 2
RELAY_DEFAULT_LIMIT = 2
MAX_INT = work_client.MAX_INT
MAX_SAFE_INT = 9007199254740991
ADAPTER_TIMEOUT_MS = 120_000

PHASES = (
    "pending_consent",
    "check",
    "fix",
    "retest",
    "paused",
    "blocked",
    "passed",
    "not_reproduced",
    "limit_reached",
    "stopped",
)
TERMINAL_PHASES = ("passed", "not_reproduced", "limit_reached", "stopped")
ACTIVE_PHASES = ("check", "fix", "retest")
BLOCK_REASONS = ("version_mismatch", "environment_failed", "disconnected", "unauthorized")
ROUND_KINDS = ("check", "fix", "retest")
ROUND_OUTCOMES = ("passed", "not_reproduced", "defect_confirmed", "failed")
DELIVERY_STATES = ("pending", "delivered", "version_mismatch")
PARTY_ROLES = ("proposer", "tester", "fixer", "acceptor")
PARTY_STATES = ("required", "confirmed")
REPORT_PHASES = ("started", "progress", "blocked", "terminal")
REPORT_TERMINAL_BASES = ("result", "not_reproduced", "failed")
RELAY_CODES = (
    "ok",
    "replayed",
    "invalid",
    "conflict",
    "stale_revision",
    "denied",
    "not_found",
    "invalid_transition",
    "confirm_required",
    "reconfirm_required",
    "acceptance_pending",
    "version_mismatch",
    "blocked_reason",
    "paused",
    "limit_reached",
    "expired",
    "closed",
)
ROLE_FOR_PHASE = {"check": "tester", "fix": "fixer", "retest": "tester"}
ROLE_LABELS = {"proposer": "发起人", "tester": "执行人", "fixer": "执行人", "acceptor": "验收人"}
PHASE_LABELS = {
    "pending_consent": "待确认",
    "check": "首测",
    "fix": "修订",
    "retest": "复核",
    "paused": "已暂停",
    "blocked": "已阻塞",
    "passed": "已通过",
    "not_reproduced": "未复现",
    "limit_reached": "已达上限",
    "stopped": "已停止",
}
BLOCK_LABELS = {
    "version_mismatch": "版本不符",
    "environment_failed": "环境失败",
    "disconnected": "失联",
    "unauthorized": "无授权",
}
OUTCOME_LABELS = {
    "passed": "通过",
    "not_reproduced": "未复现",
    "defect_confirmed": "确认缺陷",
    "failed": "未通过",
}
ROUND_LABELS = {"check": "首测（不计次数）", "fix": "修订", "retest": "复核"}

REQUEST_ID_RX = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
STEP_ID_RX = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")
STEP_REF_RX = re.compile(r"^[A-Za-z0-9_.:/-]{1,128}$")
DEVICE_ID_RX = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
REPORT_ID_RX = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
FIELD_RX = re.compile(r"^[A-Za-z0-9_.]{1,64}$")
ADAPTER_REF_RX = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")
EVIDENCE_ID_RX = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_DELIVERABLE_RX = re.compile(
    r"^(?:commit:[0-9a-f]{7,40}"
    r"|file:[A-Za-z0-9_][A-Za-z0-9_.-]*(?:/[A-Za-z0-9_][A-Za-z0-9_.-]*)*"
    r"|artifact:[A-Za-z0-9_.-]{1,64})$"
)

# 本机闭集工具名：不存在的工具、通配符或 shell 名称都会落到 tools_unproven。
RELAY_TOOLS = ("read", "write", "test")
TOOL_RX = re.compile(r"^[a-z][a-z0-9_]{0,23}$")

CODE_STATUS = {code: 409 for code in RELAY_CODES}
CODE_STATUS.update({"ok": 200, "replayed": 200, "invalid": 400, "denied": 403, "not_found": 404})
CODE_TEXT = {
    "ok": "已成功",
    "replayed": "已重放原结果",
    "invalid": "请求未通过服务端校验（协议不匹配或字段无效）",
    "conflict": "同一请求编号对应不同载荷，请人工核对",
    "stale_revision": "接力版本已变化，请只读刷新核对",
    "denied": "无权操作该接力",
    "not_found": "服务端未找到该接力或房间",
    "invalid_transition": "接力当前阶段不允许该操作",
    "confirm_required": "授权范围变宽，需受影响各方重新本人确认",
    "reconfirm_required": "需重新本人确认后才能继续",
    "acceptance_pending": "本轮任务尚未验收且缺少 T03 已批准成果",
    "version_mismatch": "成果版本与固定版本不一致，已阻塞该轮",
    "blocked_reason": "接力当前为阻塞状态",
    "paused": "接力已暂停",
    "limit_reached": "已达修复次数上限",
    "expired": "授权已到期",
    "closed": "房间已暂停或已关闭",
}

# -- 核实层原因闭集（T02 既有原因码原样并入） ------------------------------------

T02_REASONS = (
    "probe_missing",
    "unknown_cli",
    "not_enforced",
    "workspace_unbounded",
    "tools_unrestricted",
    "network_unrestricted",
    "approval_unknown",
    "stop_unavailable",
    "permission_denied",
    "path_outside",
    "revoked",
    "stale_evidence",
    "evidence_invalid",
)
STEP_REASONS = (
    "identity_mismatch",
    "device_unproven",
    "thread_unproven",
    "thread_busy",
    "workspace_unproven",
    "path_outside",
    "version_mismatch",
    "tools_unproven",
    "limit_unproven",
    "limit_reached",
    "deadline_passed",
    "deliverable_unproven",
    "phase_paused",
    "phase_blocked",
    "phase_stopped",
    "phase_mismatch",
    "parties_unproven",
    "adapter_unproven",
    "capability_unproven",
) + T02_REASONS
STEP_REASONS_SET = frozenset(STEP_REASONS)

RESULT_REASONS = (
    "round_mismatch",
    "round_closed",
    "phase_mismatch",
    "outcome_mismatch",
    "not_delivered",
    "version_mismatch",
    "pin_mismatch",
    "approval_missing",
    "artifact_unproven",
)

# -- 证据分类（三值互不替代；manual 与仅模拟永远不证明自动执行） -------------------

EVIDENCE_SIMULATION = "simulation_only"
EVIDENCE_MANUAL = "manual_only"
EVIDENCE_SANDBOX = "verified_sandbox"
EVIDENCE_KINDS = (EVIDENCE_SIMULATION, EVIDENCE_MANUAL, EVIDENCE_SANDBOX)
EVIDENCE_KEYS = frozenset(
    {
        "evidenceKind",
        "synthetic",
        "provesAutomaticExecution",
        "provesManualPath",
        "branchVerifiedWithSynthetic",
        "detail",
    }
)


def evidence_record(kind, *, synthetic, detail="—"):
    """记录一条验收证据；手动路径与仅模拟永远不证明自动执行。"""
    check(kind in EVIDENCE_KINDS, "证据类型无效")
    check(type(synthetic) is bool, "证据合成标记无效")
    text = _text(detail if detail else "—", 280, "证据说明")
    return {
        "evidenceKind": kind,
        "synthetic": synthetic,
        "provesAutomaticExecution": kind == EVIDENCE_SANDBOX and not synthetic,
        "provesManualPath": kind == EVIDENCE_MANUAL,
        "branchVerifiedWithSynthetic": kind == EVIDENCE_SANDBOX and synthetic,
        "detail": text,
    }


def _check_evidence_shape(record):
    check(isinstance(record, dict) and set(record) == EVIDENCE_KEYS, "证据记录无效")
    check(record["evidenceKind"] in EVIDENCE_KINDS, "证据类型无效")
    check(type(record["synthetic"]) is bool, "证据合成标记无效")
    kind = record["evidenceKind"]
    check(
        record["provesAutomaticExecution"] == (kind == EVIDENCE_SANDBOX and not record["synthetic"]),
        "证据记录与类型不一致",
    )
    check(record["provesManualPath"] == (kind == EVIDENCE_MANUAL), "证据记录与类型不一致")
    check(
        record["branchVerifiedWithSynthetic"] == (kind == EVIDENCE_SANDBOX and record["synthetic"]),
        "证据记录与类型不一致",
    )
    _text(record["detail"], 280, "证据说明")
    return record


def check_evidence(record, expected_kind):
    """断言证据记录属于某条路径；手动/仅模拟不得声称证明自动执行。"""
    _check_evidence_shape(record)
    check(expected_kind in EVIDENCE_KINDS, "证据类型无效")
    check(record["evidenceKind"] == expected_kind, "证据类型与路径不符，不能互相替代")
    if record["evidenceKind"] in (EVIDENCE_MANUAL, EVIDENCE_SIMULATION):
        check(record["provesAutomaticExecution"] is False, "不能以手动或仅模拟路径证明自动执行")
    return record


def relabel_evidence(record, kind):
    """证据类型不可改写：manual_only 不能被改标为 verified_sandbox。"""
    _check_evidence_shape(record)
    check(kind in EVIDENCE_KINDS, "证据类型无效")
    check(
        kind == record["evidenceKind"],
        "证据类型不可改写：不能以手动或仅模拟路径证明自动执行",
    )
    return dict(record)


def evidence_summary(records):
    """分别记账三种证据；任何路径都不能把自身计入自动执行。"""
    out = {
        kind: {"count": 0, "provesAutomaticExecution": False, "provesManualPath": False}
        for kind in EVIDENCE_KINDS
    }
    for record in records:
        _check_evidence_shape(record)
        item = out[record["evidenceKind"]]
        item["count"] += 1
        if record["provesAutomaticExecution"]:
            item["provesAutomaticExecution"] = True
        if record["provesManualPath"]:
            item["provesManualPath"] = True
    return out


# -- 基础校验 --------------------------------------------------------------------


def _now_ms(clock):
    value = clock() * 1000
    check(type(value) in (int, float) and value >= 0, "时钟无效")
    return int(value)


def _is_int(value, low, high=None):
    return type(value) is int and low <= value and (high is None or value <= high)


def _int_field(value, low, high, label):
    check(_is_int(value, low, high), f"{label}无效")
    return value


def _no_surrogates(value):
    return not any(0xD800 <= ord(c) <= 0xDFFF for c in value)


def _text(value, maximum, label, minimum=1):
    check(type(value) is str, f"{label}须为文本")
    check("\0" not in value and _no_surrogates(value), f"{label}禁止 NUL 与孤立代理码")
    check(minimum <= len(value) <= maximum, f"{label}须为 {minimum}–{maximum} 个 Unicode 码点")
    check(value.strip() != "", f"{label}去掉空白后不能为空")
    return value


def _uid(value, label="成员标识"):
    return _text(value, 128, label)


def _uuid(value, label):
    check(type(value) is str and valid_id(value), f"{label}须为规范小写 UUID")
    return value


def _rx(pattern, value, label):
    check(type(value) is str and pattern.fullmatch(value) is not None, f"{label}无效")
    return value


def _short_code(value):
    return type(value) is str and (value == "" or bool(re.fullmatch(r"[A-Za-z0-9_:-]{1,40}", value)))


# -- 协议层：范围、RelayView、响应与五个 op 的严格信封 ----------------------------


def _parse_step(raw):
    check(isinstance(raw, dict), "接力步骤无效")
    keys = set(raw)
    lower, upper = {"id", "label"}, {"id", "label", "ownerRole", "artifactRef"}
    check(lower <= keys <= upper, "接力步骤包含未知或缺失字段")
    step = {"id": _rx(STEP_ID_RX, raw["id"], "步骤标识"), "label": _text(raw["label"], 120, "步骤名称")}
    if "ownerRole" in raw:
        check(raw["ownerRole"] in PARTY_ROLES, "步骤负责角色无效")
        step["ownerRole"] = raw["ownerRole"]
    if "artifactRef" in raw:
        step["artifactRef"] = _rx(STEP_REF_RX, raw["artifactRef"], "步骤交付引用")
    return step


def parse_scope(raw):
    """严格解析 D01 ``scope``（people/devices/deadlineMs/steps）。"""
    check(isinstance(raw, dict), "授权范围无效")
    keys = set(raw)
    lower, upper = {"people", "deadlineMs", "steps"}, {"people", "devices", "deadlineMs", "steps"}
    check(lower <= keys <= upper, "授权范围包含未知或缺失字段")
    people_raw = raw["people"]
    check(isinstance(people_raw, list) and len(people_raw) == 4, "授权范围人员须恰好四名")
    people = []
    for item in people_raw:
        check(isinstance(item, dict) and set(item) == {"role", "uid"}, "授权范围人员无效")
        check(item["role"] in PARTY_ROLES, "授权范围人员角色无效")
        people.append({"role": item["role"], "uid": _uid(item["uid"])})
    check({p["role"] for p in people} == set(PARTY_ROLES), "授权范围人员须覆盖四种角色各一人")
    out = {"people": people, "deadlineMs": _int_field(raw["deadlineMs"], 1, MAX_SAFE_INT, "授权期限")}
    if "devices" in raw:
        devices_raw = raw["devices"]
        check(isinstance(devices_raw, list) and len(devices_raw) <= 4, "授权设备无效")
        devices = []
        roles = set()
        for item in devices_raw:
            check(isinstance(item, dict) and set(item) == {"role", "deviceId"}, "授权设备无效")
            check(item["role"] in PARTY_ROLES and item["role"] not in roles, "授权设备角色重复或无效")
            roles.add(item["role"])
            devices.append(
                {"role": item["role"], "deviceId": _rx(DEVICE_ID_RX, item["deviceId"], "设备标识")}
            )
        out["devices"] = devices
    steps_raw = raw["steps"]
    check(isinstance(steps_raw, list) and 1 <= len(steps_raw) <= 12, "授权步骤须为 1–12 项")
    steps = [_parse_step(item) for item in steps_raw]
    check(len({s["id"] for s in steps}) == len(steps), "步骤标识不得重复")
    out["steps"] = steps
    return out


def _parse_participants(raw):
    check(isinstance(raw, dict), "参与人无效")
    keys = set(raw)
    check(
        keys == {"proposerUid", "testerUid", "fixerUid", "acceptorUid"},
        "参与人包含未知或缺失字段",
    )
    out = {key: _uid(raw[key], "参与人") for key in keys}
    check(
        out["testerUid"] != out["acceptorUid"] and out["fixerUid"] != out["acceptorUid"],
        "执行人与验收人须为不同成员",
    )
    return out


def _parse_participants_input(raw):
    check(isinstance(raw, dict), "参与人无效")
    check(set(raw) == {"testerUid", "fixerUid", "acceptorUid"}, "参与人包含未知或缺失字段")
    out = {key: _uid(raw[key], "参与人") for key in raw}
    check(
        out["testerUid"] != out["acceptorUid"] and out["fixerUid"] != out["acceptorUid"],
        "执行人与验收人须为不同成员",
    )
    return out


def _check_people_match(scope, participants):
    mapping = {p["role"]: p["uid"] for p in scope["people"]}
    check(
        mapping["tester"] == participants["testerUid"]
        and mapping["fixer"] == participants["fixerUid"]
        and mapping["acceptor"] == participants["acceptorUid"]
        and ("proposerUid" not in participants or mapping["proposer"] == participants["proposerUid"]),
        "授权范围人员须与参与人一致",
    )


def expected_summary_phase(phase):
    """D01 ``relaySummaryPhase`` 的确定性映射（返回 (phase, terminalBasis)）。"""
    if phase == "passed":
        return "terminal", "result"
    if phase == "not_reproduced":
        return "terminal", "not_reproduced"
    if phase in ("limit_reached", "stopped"):
        return "terminal", "failed"
    if phase == "blocked":
        return "blocked", None
    return "progress", None


def _parse_party(raw):
    check(isinstance(raw, dict), "接力和参与方无效")
    required = {"role", "uid", "state", "consent"}
    check(
        required <= set(raw) and set(raw) <= required | {"scopeDigest"},
        "接力参与方包含未知或缺失字段",
    )
    check(raw["role"] in PARTY_ROLES, "接力参与方角色无效")
    check(raw["state"] in PARTY_STATES, "接力参与方状态无效")
    check(type(raw["consent"]) is bool, "接力参与方同意标记无效")
    out = {
        "role": raw["role"],
        "uid": _uid(raw["uid"], "参与方成员"),
        "state": raw["state"],
        "consent": raw["consent"],
    }
    if "scopeDigest" in raw:
        digest = raw["scopeDigest"]
        check(type(digest) is str and 1 <= len(digest) <= 128, "接力参与方范围摘要无效")
        out["scopeDigest"] = digest
    return out


def _parse_round(raw):
    check(isinstance(raw, dict), "接力轮次无效")
    required = {
        "roundNo",
        "kind",
        "attemptNo",
        "taskId",
        "inputArtifactId",
        "inputArtifactVersion",
        "deliveryState",
        "createdAtMs",
    }
    optional = {
        "deliveredArtifactId",
        "deliveredArtifactVersion",
        "deliveredAtMs",
        "verificationBasis",
        "outcome",
        "responsibleUid",
        "closedAtMs",
    }
    check(
        required <= set(raw) and set(raw) <= required | optional,
        "接力轮次包含未知或缺失字段",
    )
    check(raw["kind"] in ROUND_KINDS, "接力轮次种类无效")
    check(raw["deliveryState"] in DELIVERY_STATES, "接力交付状态无效")
    out = {
        "roundNo": _int_field(raw["roundNo"], 1, 1000, "轮次序号"),
        "kind": raw["kind"],
        "attemptNo": _int_field(raw["attemptNo"], 0, RELAY_LIMIT_MAX, "轮次修复序号"),
        "taskId": _uuid(raw["taskId"], "轮次任务标识"),
        "inputArtifactId": _uuid(raw["inputArtifactId"], "轮次输入成果标识"),
        "inputArtifactVersion": _int_field(raw["inputArtifactVersion"], 1, MAX_INT, "轮次输入成果版本"),
        "deliveryState": raw["deliveryState"],
        "createdAtMs": _int_field(raw["createdAtMs"], 0, MAX_SAFE_INT, "轮次创建时间"),
    }
    has_delivered = any(
        key in raw for key in ("deliveredArtifactId", "deliveredArtifactVersion", "deliveredAtMs")
    )
    if raw["deliveryState"] == "delivered":
        check(
            all(key in raw for key in ("deliveredArtifactId", "deliveredArtifactVersion", "deliveredAtMs")),
            "已交付轮次缺少交付成果",
        )
    else:
        check(not has_delivered, "未交付轮次不得包含交付成果")
    if has_delivered:
        out["deliveredArtifactId"] = _uuid(raw["deliveredArtifactId"], "交付成果标识")
        out["deliveredArtifactVersion"] = _int_field(
            raw["deliveredArtifactVersion"], 1, MAX_INT, "交付成果版本"
        )
        out["deliveredAtMs"] = _int_field(raw["deliveredAtMs"], 0, MAX_SAFE_INT, "交付时间")
    if "verificationBasis" in raw:
        check(
            type(raw["verificationBasis"]) is str and 0 <= len(raw["verificationBasis"]) <= 2000,
            "验证依据无效",
        )
        out["verificationBasis"] = raw["verificationBasis"]
    if "outcome" in raw:
        check(raw["outcome"] in ROUND_OUTCOMES, "轮次结果无效")
        out["outcome"] = raw["outcome"]
    if "responsibleUid" in raw:
        out["responsibleUid"] = _uid(raw["responsibleUid"], "轮次责任人")
    check(("outcome" in raw) == ("closedAtMs" in raw), "轮次关闭字段不一致")
    if "closedAtMs" in raw:
        out["closedAtMs"] = _int_field(raw["closedAtMs"], 0, MAX_SAFE_INT, "轮次关闭时间")
    return out


def _parse_view_summary(raw, phase):
    check(isinstance(raw, dict), "接力汇总摘要无效")
    check(
        {"phase", "summary"} <= set(raw) and set(raw) <= {"phase", "terminalBasis", "summary"},
        "接力汇总摘要包含未知或缺失字段",
    )
    check(raw["phase"] in REPORT_PHASES, "接力汇总摘要阶段无效")
    expected_phase, expected_basis = expected_summary_phase(phase)
    check(raw["phase"] == expected_phase, "接力汇总摘要阶段与接力阶段不一致")
    if expected_basis is None:
        check("terminalBasis" not in raw, "接力汇总摘要不得携带终态依据")
    else:
        check(raw.get("terminalBasis") == expected_basis, "接力汇总摘要终态依据与接力阶段不一致")
    inner = raw["summary"]
    check(isinstance(inner, dict), "接力摘要内容无效")
    check(
        "heading" in inner and set(inner) <= {"heading", "bullets", "evidenceEventIds"},
        "接力摘要内容包含未知或缺失字段",
    )
    out_inner = {"heading": _text(inner["heading"], 120, "摘要标题")}
    if "bullets" in inner:
        bullets = inner["bullets"]
        check(isinstance(bullets, list) and len(bullets) <= 6, "摘要条目超出上限")
        out_inner["bullets"] = [_text(b, 280, "摘要条目") for b in bullets]
    if "evidenceEventIds" in inner:
        ids = inner["evidenceEventIds"]
        check(isinstance(ids, list) and len(ids) <= 6, "摘要证据标识超出上限")
        out_inner["evidenceEventIds"] = [_uuid(v, "摘要证据标识") for v in ids]
    out = {"phase": raw["phase"], "summary": out_inner}
    if "terminalBasis" in raw:
        out["terminalBasis"] = raw["terminalBasis"]
    return out


_VIEW_REQUIRED = (
    "relayId",
    "roomId",
    "topicId",
    "sourceSeq",
    "goal",
    "acceptance",
    "scope",
    "participants",
    "inputArtifactId",
    "inputArtifactVersion",
    "limit",
    "attempt",
    "phase",
    "version",
    "parties",
    "rounds",
    "responsibleRole",
    "responsibleUid",
    "summary",
    "createdAtMs",
    "updatedAtMs",
)
_VIEW_OPTIONAL = ("blockReason", "blockedFrom", "pausedFrom", "reportId")


def parse_relay_view(raw):
    """严格解析 D01 ``RelayView``：恰好 25 键白名单，缺键/多键/错类型一律拒绝。"""
    check(isinstance(raw, dict), "接力视图无效")
    keys = set(raw)
    lower, upper = set(_VIEW_REQUIRED), set(_VIEW_REQUIRED) | set(_VIEW_OPTIONAL)
    check(lower <= keys <= upper, "接力视图包含未知或缺失字段")
    out = {
        "relayId": _uuid(raw["relayId"], "接力标识"),
        "roomId": _uuid(raw["roomId"], "房间标识"),
        "topicId": _uuid(raw["topicId"], "话题标识"),
        "sourceSeq": _int_field(raw["sourceSeq"], 1, MAX_INT, "来源序号"),
        "goal": _text(raw["goal"], 2000, "接力目标"),
        "acceptance": _text(raw["acceptance"], 2000, "接力验收"),
        "scope": parse_scope(raw["scope"]),
        "participants": _parse_participants(raw["participants"]),
        "inputArtifactId": _uuid(raw["inputArtifactId"], "输入成果标识"),
        "inputArtifactVersion": _int_field(raw["inputArtifactVersion"], 1, MAX_INT, "输入成果版本"),
        "limit": _int_field(raw["limit"], RELAY_LIMIT_MIN, RELAY_LIMIT_MAX, "修复次数上限"),
        "attempt": _int_field(raw["attempt"], 0, RELAY_LIMIT_MAX, "已修复次数"),
        "phase": raw["phase"],
        "version": _int_field(raw["version"], 1, MAX_SAFE_INT, "接力版本"),
    }
    check(out["phase"] in PHASES, "接力阶段无效")
    check(out["attempt"] <= out["limit"], "已修复次数超过上限")
    _check_people_match(out["scope"], out["participants"])
    if "blockReason" in raw:
        check(raw["blockReason"] in BLOCK_REASONS, "接力阻塞原因无效")
        out["blockReason"] = raw["blockReason"]
    if "blockedFrom" in raw:
        check(raw["blockedFrom"] in ACTIVE_PHASES, "接力阻塞来源阶段无效")
        out["blockedFrom"] = raw["blockedFrom"]
    if "pausedFrom" in raw:
        check(raw["pausedFrom"] in PHASES, "接力暂停来源阶段无效")
        out["pausedFrom"] = raw["pausedFrom"]
    if "reportId" in raw:
        out["reportId"] = _rx(REPORT_ID_RX, raw["reportId"], "汇报引用")
    check(
        (out["phase"] == "blocked") == ("blockReason" in out) == ("blockedFrom" in out),
        "阻塞字段与阶段不一致",
    )
    check((out["phase"] == "paused") == ("pausedFrom" in out), "暂停字段与阶段不一致")
    parties_raw = raw["parties"]
    check(isinstance(parties_raw, list) and len(parties_raw) == 4, "接力参与方须为四行")
    parties = [_parse_party(item) for item in parties_raw]
    check({p["role"] for p in parties} == set(PARTY_ROLES), "接力参与方须覆盖四种角色")
    out["parties"] = parties
    rounds_raw = raw["rounds"]
    check(isinstance(rounds_raw, list) and len(rounds_raw) <= 64, "接力轮次列表无效")
    rounds = [_parse_round(item) for item in rounds_raw]
    numbers = [r["roundNo"] for r in rounds]
    check(numbers == sorted(set(numbers)), "接力轮次须按序号严格递增且不重复")
    out["rounds"] = rounds
    check(raw["responsibleRole"] in PARTY_ROLES, "接力责任角色无效")
    out["responsibleRole"] = raw["responsibleRole"]
    out["responsibleUid"] = _uid(raw["responsibleUid"], "接力责任人")
    out["summary"] = _parse_view_summary(raw["summary"], out["phase"])
    out["createdAtMs"] = _int_field(raw["createdAtMs"], 0, MAX_SAFE_INT, "接力创建时间")
    out["updatedAtMs"] = _int_field(raw["updatedAtMs"], 0, MAX_SAFE_INT, "接力更新时间")
    return out


_RESPONSE_KEYS = frozenset({"code", "replayed", "relayId", "relay", "relays", "affected", "field", "reason"})


def parse_relay_response(op, raw):
    """严格解析 ``RoomRelayResult``；未知键、结果码闭集外或畸形视图一律拒绝。"""
    check(op in RELAY_OPS, "接力操作不在协议内")
    check(isinstance(raw, dict), "接力响应格式错误")
    check("code" in raw and set(raw) <= _RESPONSE_KEYS, "接力响应包含未知或缺失字段")
    code = raw["code"]
    check(code in RELAY_CODES, "接力响应结果码无效")
    out = {"code": code}
    if "replayed" in raw:
        check(type(raw["replayed"]) is bool, "接力响应重放标记无效")
        out["replayed"] = raw["replayed"]
    if "relayId" in raw:
        out["relayId"] = _uuid(raw["relayId"], "接力响应标识")
    if "relay" in raw:
        out["relay"] = parse_relay_view(raw["relay"])
        if "relayId" in raw:
            check(raw["relayId"] == out["relay"]["relayId"], "接力响应标识与视图不一致")
    if "relays" in raw:
        check(isinstance(raw["relays"], list) and len(raw["relays"]) <= 50, "接力响应列表无效")
        out["relays"] = [parse_relay_view(item) for item in raw["relays"]]
    if "affected" in raw:
        affected = raw["affected"]
        check(
            isinstance(affected, list)
            and len(affected) <= 4
            and all(item in PARTY_ROLES for item in affected)
            and len(set(affected)) == len(affected),
            "接力响应受影响角色无效",
        )
        out["affected"] = list(affected)
    if "field" in raw:
        out["field"] = _rx(FIELD_RX, raw["field"], "接力响应字段")
    if "reason" in raw:
        out["reason"] = _rx(FIELD_RX, raw["reason"], "接力响应原因")
    if op == "task_relay_get":
        check(code == "ok", "只读接力响应结果码无效")
        check(("relay" in out) != ("relays" in out), "只读接力响应须恰好包含单条或列表之一")
    return out


def _check_relay_scope(raw):
    scope = parse_scope(raw)
    return scope


def check_relay_envelope(payload):
    """发送前严格自检五个 op 的信封；任何多余/缺失/类型不符都本地拒绝且不发请求。"""
    check(isinstance(payload, dict), "接力请求信封无效")
    op = payload.get("op")
    check(op in RELAY_OPS, "接力操作不在协议内")
    check(valid_id(payload.get("roomId")), "房间标识无效应为 UUID")
    check(payload.get("agentsV2") is True, "缺少 agentsV2:true 协商字面量")
    check(payload.get("collabV1") is True, "缺少 collabV1:true 协商字面量")
    keys = set(payload)
    if op == "task_relay_get":
        check(keys <= {"op", "roomId", "agentsV2", "collabV1", "relayId"}, "task_relay_get 包含多余字段")
        if "relayId" in payload:
            _uuid(payload["relayId"], "接力标识")
        return payload
    check(
        {"op", "roomId", "agentsV2", "collabV1", "requestId", "expectedVersion"} <= keys,
        "接力请求缺少必要字段",
    )
    _rx(REQUEST_ID_RX, payload["requestId"], "请求编号")
    expected = payload["expectedVersion"]
    if op == "task_relay_propose":
        check(_is_int(expected, 0, MAX_INT), "task_relay_propose 的 expectedVersion 须为 0..2147483647")
        required = {
            "op",
            "roomId",
            "agentsV2",
            "collabV1",
            "requestId",
            "expectedVersion",
            "topicId",
            "sourceSeq",
            "goal",
            "acceptance",
            "scope",
            "participants",
            "inputArtifactId",
            "inputArtifactVersion",
        }
        upper = required | {"limit", "reportId"}
        check(required <= keys <= upper, "task_relay_propose 字段非法")
        _uuid(payload["topicId"], "话题标识")
        _int_field(payload["sourceSeq"], 1, MAX_INT, "来源序号")
        _text(payload["goal"], 2000, "接力目标")
        _text(payload["acceptance"], 2000, "接力验收")
        scope = _check_relay_scope(payload["scope"])
        participants = _parse_participants_input(payload["participants"])
        _check_people_match(scope, participants)
        _uuid(payload["inputArtifactId"], "输入成果标识")
        _int_field(payload["inputArtifactVersion"], 1, MAX_INT, "输入成果版本")
        if "limit" in payload:
            _int_field(payload["limit"], RELAY_LIMIT_MIN, RELAY_LIMIT_MAX, "修复次数上限")
        if "reportId" in payload:
            _rx(REPORT_ID_RX, payload["reportId"], "汇报引用")
        return payload
    check(_is_int(expected, 1, MAX_INT), "expectedVersion 须为 1..2147483647 整数")
    check("relayId" in payload, "接力请求缺少接力标识")
    _uuid(payload["relayId"], "接力标识")
    if op == "task_relay_confirm":
        required = {
            "op",
            "roomId",
            "agentsV2",
            "collabV1",
            "requestId",
            "expectedVersion",
            "relayId",
            "consent",
        }
        upper = required | {"scope"}
        check(required <= keys <= upper, "task_relay_confirm 字段非法")
        check(payload["consent"] is True, "task_relay_confirm 的 consent 须为字面量 true")
        if "scope" in payload:
            _check_relay_scope(payload["scope"])
        return payload
    if op == "task_relay_result":
        required = {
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
        upper = required | {"note"}
        check(required <= keys <= upper, "task_relay_result 字段非法")
        _int_field(payload["roundNo"], 1, 1000, "轮次序号")
        check(payload["outcome"] in ROUND_OUTCOMES, "task_relay_result 的 outcome 无效")
        _uuid(payload["artifactId"], "成果标识")
        _int_field(payload["artifactVersion"], 1, MAX_INT, "成果版本")
        if "note" in payload:
            _text(payload["note"], 2000, "验证依据")
        return payload
    required = {
        "op",
        "roomId",
        "agentsV2",
        "collabV1",
        "requestId",
        "expectedVersion",
        "relayId",
        "action",
    }
    check(keys == required, "task_relay_control 字段非法")
    check(payload["action"] in ("pause", "resume", "stop"), "task_relay_control 的 action 无效")
    return payload


def propose_request(
    room_id,
    request_id,
    expected_version,
    topic_id,
    source_seq,
    goal,
    acceptance,
    scope,
    participants,
    input_artifact_id,
    input_artifact_version,
    limit=None,
    report_id=None,
):
    payload = {
        "op": "task_relay_propose",
        "roomId": room_id,
        "agentsV2": True,
        "collabV1": True,
        "requestId": request_id,
        "expectedVersion": expected_version,
        "topicId": topic_id,
        "sourceSeq": source_seq,
        "goal": goal,
        "acceptance": acceptance,
        "scope": scope,
        "participants": participants,
        "inputArtifactId": input_artifact_id,
        "inputArtifactVersion": input_artifact_version,
    }
    if limit is not None:
        payload["limit"] = limit
    if report_id is not None:
        payload["reportId"] = report_id
    return check_relay_envelope(payload)


def confirm_request(room_id, request_id, expected_version, relay_id, scope=None):
    payload = {
        "op": "task_relay_confirm",
        "roomId": room_id,
        "agentsV2": True,
        "collabV1": True,
        "requestId": request_id,
        "expectedVersion": expected_version,
        "relayId": relay_id,
        "consent": True,
    }
    if scope is not None:
        payload["scope"] = scope
    return check_relay_envelope(payload)


def result_request(
    room_id, request_id, expected_version, relay_id, round_no, outcome, artifact_id, artifact_version, note=None
):
    payload = {
        "op": "task_relay_result",
        "roomId": room_id,
        "agentsV2": True,
        "collabV1": True,
        "requestId": request_id,
        "expectedVersion": expected_version,
        "relayId": relay_id,
        "roundNo": round_no,
        "outcome": outcome,
        "artifactId": artifact_id,
        "artifactVersion": artifact_version,
    }
    if note is not None:
        payload["note"] = note
    return check_relay_envelope(payload)


def control_request(room_id, request_id, expected_version, relay_id, action):
    payload = {
        "op": "task_relay_control",
        "roomId": room_id,
        "agentsV2": True,
        "collabV1": True,
        "requestId": request_id,
        "expectedVersion": expected_version,
        "relayId": relay_id,
        "action": action,
    }
    return check_relay_envelope(payload)


def get_request(room_id, relay_id=None):
    payload = {
        "op": "task_relay_get",
        "roomId": room_id,
        "agentsV2": True,
        "collabV1": True,
    }
    if relay_id is not None:
        payload["relayId"] = relay_id
    return check_relay_envelope(payload)


# -- 记录层：RelayBook（Vault.group_state/group_drop 密封记录，relay_* 新前缀） ------


def _append_event(events, at_ms, event, code=""):
    check(_short_code(event) and _short_code(code), "接力事件编码无效")
    rows = list(events)
    rows.append({"at": at_ms, "event": event, "code": code})
    return rows[-64:]


STEP_KEYS = frozenset(
    {
        "roomId",
        "relayId",
        "roundNo",
        "kind",
        "stepId",
        "taskId",
        "attemptId",
        "attemptNo",
        "actionKey",
        "inputArtifactId",
        "inputArtifactVersion",
        "expectedVersion",
        "phase",
        "mode",
        "reasons",
        "scopeDigest",
        "adapterRef",
        "externalState",
        "resultDigest",
        "outcome",
        "artifactId",
        "artifactVersion",
        "events",
        "createdAtMs",
        "updatedAtMs",
    }
)
STEP_PHASES = ("ready", "dispatching", "dispatched", "completed", "submitted", "needs_check", "blocked", "stopped")
EXTERNAL_STATES = ("not_started", "stop_confirmed", "stop_unconfirmed", "unknown")
LEDGER_KEYS = frozenset({"op", "requestId", "payload", "digest", "state", "sentAtMs", "settledAtMs", "code", "outcome"})
LEDGER_STATES = ("pending", "done", "unknown", "refused")
LEDGER_OPS = RELAY_WRITE_OPS + ("task_submit",)
HALT_STATES = ("stopped", "blocked")
HALT_REASONS = (
    "paused",
    "stopped",
    "expired",
    "disconnected",
    "revoked",
    "permission_denied",
    "task_blocked",
    "version_mismatch",
    "blocked_unauthorized",
    "blocked_disconnected",
    "blocked_environment_failed",
    "result_refused",
    "limit_reached",
    "outcome_blocked",
    "control_stop",
)


def _step_record_ok(record):
    return (
        isinstance(record, dict)
        and set(record) == STEP_KEYS
        and record["phase"] in STEP_PHASES
        and record["mode"] in work_review.CAPABILITIES
        and record["externalState"] in EXTERNAL_STATES
        and isinstance(record["reasons"], list)
        and all(isinstance(r, str) and r in STEP_REASONS_SET for r in record["reasons"])
        and isinstance(record["events"], list)
        and len(record["events"]) <= 64
        and (
            record["outcome"] is None
            or (
                isinstance(record["outcome"], dict)
                and set(record["outcome"]) == {"summary", "artifacts"}
                and isinstance(record["outcome"]["summary"], str)
                and isinstance(record["outcome"]["artifacts"], list)
            )
        )
    )


def _ledger_record_ok(entry):
    return (
        isinstance(entry, dict)
        and set(entry) == LEDGER_KEYS
        and entry["op"] in LEDGER_OPS
        and entry["state"] in LEDGER_STATES
        and type(entry["requestId"]) is str
        and type(entry["payload"]) is dict
        and type(entry["digest"]) is str
        and type(entry["sentAtMs"]) is int
        and type(entry["settledAtMs"]) is int
        and type(entry["code"]) is str
        and type(entry["outcome"]) is str
    )


_ROOM_KEYS = frozenset({"relayIds", "halts", "steps", "ledgers"})


def _room_ok(record):
    return (
        isinstance(record, dict)
        and set(record) == _ROOM_KEYS
        and isinstance(record["relayIds"], list)
        and isinstance(record["halts"], dict)
        and isinstance(record["steps"], dict)
        and isinstance(record["ledgers"], dict)
    )


class RelayBook:
    """Vault 密封记录：只用 ``relay_*`` 新 kind，不改表结构、不新增列或迁移。

    Kinds:
    - ``relay_index`` [site, uid, deviceId] 已触碰房间索引；
    - ``relay_room`` [site, uid, deviceId, roomId] 房间最小快照（relayIds、halts、steps/ledgers 索引）；
    - ``relay_view`` [site, uid, deviceId, roomId, relayId] 最近严格解析的 RelayView 与观察版本；
    - ``relay_step`` [site, uid, deviceId, roomId, relayId, actionKey] 步骤尝试记录；
    - ``relay_ledger`` [site, uid, deviceId, roomId, relayId, requestId] 写前账本；
    - 不保存密钥、真实路径、线程历史、会话正文或日志（无 ``relay_credential`` 行）。
    """

    def __init__(self, store, now=time.time):
        self.store, self.now = store, now

    @staticmethod
    def identity(identity):
        check(
            isinstance(identity, (list, tuple))
            and len(identity) == 3
            and all(type(x) is str and 0 < len(x) <= 256 for x in identity),
            "接力身份无效",
        )
        return list(identity)

    def _put(self, kind, key, value):
        check(kind in {"relay_index", "relay_room", "relay_view", "relay_step", "relay_ledger"}, "接力记录类型无效")
        check(self.store.db.in_transaction, "接力记录需在事务内保存")
        self.store.group_state(kind, key, value)

    def _drop(self, kind, key):
        check(kind in {"relay_index", "relay_room", "relay_view", "relay_step", "relay_ledger"}, "接力记录类型无效")
        check(self.store.db.in_transaction, "接力记录需在事务内保存")
        self.store.group_drop(kind, key)

    def rooms(self, identity):
        identity = self.identity(identity)
        return list(self.store.group_state("relay_index", identity) or [])

    def _room(self, identity, room_id):
        value = self.store.group_state("relay_room", [*identity, room_id])
        if value is None:
            return {"relayIds": [], "halts": {}, "steps": {}, "ledgers": {}}
        check(_room_ok(value), "接力房间记录无效")
        return {
            "relayIds": list(value["relayIds"]),
            "halts": dict(value["halts"]),
            "steps": {k: list(v) for k, v in value["steps"].items()},
            "ledgers": {k: list(v) for k, v in value["ledgers"].items()},
        }

    def _put_room(self, identity, room_id, record):
        check(_room_ok(record), "接力房间记录无效")
        check(valid_id(room_id), "房间标识无效")
        self._put("relay_room", [*identity, room_id], record)
        rooms = list(self.store.group_state("relay_index", identity) or [])
        if room_id not in rooms:
            rooms.append(room_id)
            self._put("relay_index", identity, rooms)

    def relays(self, identity):
        identity = self.identity(identity)
        out = []
        for room_id in self.rooms(identity):
            for relay_id in self._room(identity, room_id)["relayIds"]:
                out.append((room_id, relay_id))
        return out

    def view(self, identity, room_id, relay_id):
        identity = self.identity(identity)
        record = self.store.group_state("relay_view", [*identity, room_id, relay_id])
        if record is None:
            return None
        check(
            isinstance(record, dict)
            and set(record) == {"observedVersion", "view"}
            and _is_int(record["observedVersion"], 1, MAX_SAFE_INT),
            "接力视图记录无效",
        )
        return {"observedVersion": record["observedVersion"], "view": parse_relay_view(record["view"])}

    def put_view_unlocked(self, identity, room_id, relay_id, view, observed_version):
        identity = self.identity(identity)
        parsed = parse_relay_view(view)
        check(parsed["relayId"] == relay_id and parsed["roomId"] == room_id, "接力视图与记录键不一致")
        check(observed_version == parsed["version"], "接力观察版本与视图不一致")
        self._put("relay_view", [*identity, room_id, relay_id], {"observedVersion": observed_version, "view": parsed})
        room = self._room(identity, room_id)
        if relay_id not in room["relayIds"]:
            room["relayIds"].append(relay_id)
            self._put_room(identity, room_id, room)
        return {"observedVersion": observed_version, "view": parsed}

    def steps(self, identity, room_id, relay_id):
        identity = self.identity(identity)
        room = self._room(identity, room_id)
        out = []
        for action_key in room["steps"].get(relay_id, []):
            record = self.step(identity, room_id, relay_id, action_key)
            if record is not None:
                out.append(record)
        return out

    def step(self, identity, room_id, relay_id, action_key):
        identity = self.identity(identity)
        record = self.store.group_state("relay_step", [*identity, room_id, relay_id, action_key])
        if record is None:
            return None
        check(_step_record_ok(record), "接力步骤记录无效")
        return record

    def put_step_unlocked(self, identity, room_id, relay_id, record):
        identity = self.identity(identity)
        check(_step_record_ok(record), "接力步骤记录无效")
        check(record["roomId"] == room_id and record["relayId"] == relay_id, "接力步骤记录键不一致")
        self._put("relay_step", [*identity, room_id, relay_id, record["actionKey"]], record)
        room = self._room(identity, room_id)
        keys = room["steps"].setdefault(relay_id, [])
        if record["actionKey"] not in keys:
            keys.append(record["actionKey"])
            self._put_room(identity, room_id, room)
        return record

    def halted(self, identity, room_id, relay_id):
        identity = self.identity(identity)
        halt = self._room(identity, room_id)["halts"].get(relay_id)
        if halt is None:
            return None
        check(
            isinstance(halt, dict)
            and set(halt) == {"state", "reasons", "atMs"}
            and halt["state"] in HALT_STATES
            and isinstance(halt["reasons"], list)
            and halt["reasons"]
            and all(reason in HALT_REASONS for reason in halt["reasons"])
            and _is_int(halt["atMs"], 0, MAX_SAFE_INT),
            "接力停止记录无效",
        )
        return {"state": halt["state"], "reasons": list(halt["reasons"]), "atMs": halt["atMs"]}

    def put_halt_unlocked(self, identity, room_id, relay_id, halt):
        identity = self.identity(identity)
        room = self._room(identity, room_id)
        room["halts"][relay_id] = {
            "state": halt["state"],
            "reasons": list(halt["reasons"]),
            "atMs": halt["atMs"],
        }
        self._put_room(identity, room_id, room)

    def ledgers(self, identity, room_id, relay_id):
        identity = self.identity(identity)
        room = self._room(identity, room_id)
        out = []
        for request_id in room["ledgers"].get(relay_id, []):
            entry = self.ledger(identity, room_id, relay_id, request_id)
            if entry is not None:
                out.append(entry)
        return out

    def ledger(self, identity, room_id, relay_id, request_id):
        identity = self.identity(identity)
        entry = self.store.group_state("relay_ledger", [*identity, room_id, relay_id, request_id])
        if entry is None:
            return None
        check(_ledger_record_ok(entry), "接力账本记录无效")
        return entry

    def put_ledger_unlocked(self, identity, room_id, relay_id, entry):
        identity = self.identity(identity)
        check(_ledger_record_ok(entry), "接力账本记录无效")
        existing = self.ledger(identity, room_id, relay_id, entry["requestId"])
        if existing is not None and existing["digest"] != entry["digest"]:
            raise Problem("同一请求编号对应不同载荷，请人工核对")
        self._put("relay_ledger", [*identity, room_id, relay_id, entry["requestId"]], entry)
        room = self._room(identity, room_id)
        ids = room["ledgers"].setdefault(relay_id, [])
        if entry["requestId"] not in ids:
            ids.append(entry["requestId"])
            self._put_room(identity, room_id, room)
        return entry


# -- 核实层：本地上下文、能力与逐步骤判定 ------------------------------------------

LOCAL_KEYS = frozenset(
    {
        "uid",
        "deviceId",
        "tid",
        "projectRoot",
        "allowedRoot",
        "allowedTools",
        "deliverables",
        "permission_ok",
        "revoked",
        "now_ms",
        "approvedArtifacts",
        "currentArtifact",
        "stepTools",
        "threadTaskId",
        "discussionReserved",
        "adapters",
    }
)


def _parse_artifact_pair(raw, label):
    check(isinstance(raw, dict) and set(raw) == {"artifactId", "artifactVersion"}, f"{label}无效")
    return {
        "artifactId": _uuid(raw["artifactId"], f"{label}成果标识"),
        "artifactVersion": _int_field(raw["artifactVersion"], 1, MAX_INT, f"{label}成果版本"),
    }


def _parse_local(local):
    check(isinstance(local, dict) and set(local) == LOCAL_KEYS, "本机接力上下文包含未知或缺失字段")
    out = {
        "uid": _uid(local["uid"], "本机成员标识"),
        "deviceId": _rx(DEVICE_ID_RX, local["deviceId"], "本机设备标识"),
        "tid": local["tid"],
        "projectRoot": local["projectRoot"],
        "allowedRoot": local["allowedRoot"],
        "allowedTools": local["allowedTools"],
        "deliverables": local["deliverables"],
        "permission_ok": local["permission_ok"],
        "revoked": local["revoked"],
        "now_ms": _int_field(local["now_ms"], 0, MAX_SAFE_INT, "本机时间"),
        "approvedArtifacts": local["approvedArtifacts"],
        "currentArtifact": local["currentArtifact"],
        "stepTools": local["stepTools"],
        "threadTaskId": local["threadTaskId"],
        "discussionReserved": local["discussionReserved"],
        "adapters": local["adapters"],
    }
    check(type(out["tid"]) is str and len(out["tid"]) <= 128, "专用线程标识无效")
    check(type(out["projectRoot"]) is str and 1 <= len(out["projectRoot"]) <= 1024, "项目根无效")
    check(type(out["allowedRoot"]) is str and 1 <= len(out["allowedRoot"]) <= 1024, "允许根无效")
    check(
        isinstance(out["allowedTools"], list)
        and len(out["allowedTools"]) <= 16
        and all(type(t) is str and 0 < len(t) <= 64 for t in out["allowedTools"]),
        "允许工具列表无效",
    )
    check(
        isinstance(out["deliverables"], list)
        and len(out["deliverables"]) <= 16
        and all(type(d) is str and 0 < len(d) <= 256 for d in out["deliverables"]),
        "可交付材料列表无效",
    )
    check(type(out["permission_ok"]) is bool and type(out["revoked"]) is bool, "本机许可标记无效")
    check(type(out["discussionReserved"]) is bool, "讨论线程占用标记无效")
    check(
        isinstance(out["approvedArtifacts"], list)
        and len(out["approvedArtifacts"]) <= 32
        and all(
            _is_int(a.get("artifactVersion"), 1, MAX_INT) and valid_id(a.get("artifactId"))
            if isinstance(a, dict) and set(a) == {"artifactId", "artifactVersion"}
            else False
            for a in out["approvedArtifacts"]
        ),
        "已批准成果列表无效",
    )
    out["approvedArtifacts"] = [
        {"artifactId": a["artifactId"], "artifactVersion": a["artifactVersion"]}
        for a in out["approvedArtifacts"]
    ]
    if out["currentArtifact"] is not None:
        out["currentArtifact"] = _parse_artifact_pair(out["currentArtifact"], "当前本机成果")
    check(isinstance(out["stepTools"], dict) and len(out["stepTools"]) <= 32, "步骤工具映射无效")
    tools = {}
    for key, value in out["stepTools"].items():
        check(type(key) is str and STEP_ID_RX.fullmatch(key) is not None, "步骤工具映射键无效")
        check(
            isinstance(value, list)
            and len(value) <= 16
            and all(type(t) is str and 0 < len(t) <= 64 for t in value),
            "步骤工具列表无效",
        )
        tools[key] = list(value)
    out["stepTools"] = tools
    check(out["threadTaskId"] is None or valid_id(out["threadTaskId"]), "线程占用任务标识无效")
    check(isinstance(out["adapters"], list) and len(out["adapters"]) <= 8, "适配器登记列表无效")
    adapters = []
    for item in out["adapters"]:
        check(isinstance(item, dict) and set(item) == {"role", "ref", "verified"}, "适配器登记项无效")
        check(item["role"] in PARTY_ROLES and type(item["verified"]) is bool, "适配器登记项无效")
        adapters.append(
            {
                "role": item["role"],
                "ref": _rx(ADAPTER_REF_RX, item["ref"], "适配器引用"),
                "verified": item["verified"],
            }
        )
    out["adapters"] = adapters
    return out


def local_context(
    uid,
    device_id,
    tid,
    project_root,
    allowed_root,
    *,
    allowed_tools=(),
    deliverables=(),
    permission_ok=True,
    revoked=False,
    now_ms=0,
    approved_artifacts=(),
    current_artifact=None,
    step_tools=None,
    thread_task_id=None,
    discussion_reserved=False,
    adapters=(),
):
    """构造并校验本机最小上下文（所有键严格检查后返回规范副本）。"""
    local = {
        "uid": uid,
        "deviceId": device_id,
        "tid": tid,
        "projectRoot": project_root,
        "allowedRoot": allowed_root,
        "allowedTools": list(allowed_tools),
        "deliverables": list(deliverables),
        "permission_ok": permission_ok,
        "revoked": revoked,
        "now_ms": now_ms,
        "approvedArtifacts": list(approved_artifacts),
        "currentArtifact": current_artifact,
        "stepTools": dict(step_tools or {}),
        "threadTaskId": thread_task_id,
        "discussionReserved": discussion_reserved,
        "adapters": list(adapters),
    }
    return _parse_local(local)


def _capability_state(capability):
    """返回 (是否全部可证, 原因列表)；形状不符一律 fail-closed。"""
    if not isinstance(capability, dict) or set(capability) != set(work_review.CAPABILITY_KEYS):
        return False, ["capability_unproven"]
    mode = capability.get("mode")
    reasons = capability.get("reasons")
    checks = capability.get("checks")
    if (
        mode not in work_review.CAPABILITIES
        or not isinstance(reasons, list)
        or not isinstance(checks, dict)
        or set(checks) != set(work_review.CAPABILITY_CHECKS)
    ):
        return False, ["capability_unproven"]
    bad = []
    for name in work_review.CAPABILITY_CHECKS:
        value = checks[name]
        if value != "ok":
            code = value if isinstance(value, str) and value in STEP_REASONS_SET else "capability_unproven"
            if code not in bad:
                bad.append(code)
    for reason in reasons:
        if isinstance(reason, str) and reason in STEP_REASONS_SET and reason not in bad:
            bad.append(reason)
    if (mode != work_review.MODE_SANDBOX or bad) and "capability_unproven" not in bad:
        bad.append("capability_unproven")
    return (not bad and mode == work_review.MODE_SANDBOX), bad


def _capability_verified(capability):
    return _capability_state(capability)[0]


def _path_parts(value):
    """词法拆分绝对路径（与 T02 同口径：拒 UNC、混合分隔符、`..`、盘符切换、控制字符）。"""
    if type(value) is not str or not 1 <= len(value) <= 1024:
        return None
    if any(unicodedata_bad(c) for c in value):
        return None
    if "\\\\" in value or "//" in value:
        return None
    if "/" in value and "\\" in value:
        return None
    sep = "/" if "/" in value else "\\"
    text = value
    if len(text) > 1 and text.endswith(sep):
        text = text[:-1]
    if text.startswith(sep):
        root, rest = sep, text[1:]
    else:
        head, _, rest = text.partition(sep)
        if not re.fullmatch(r"[A-Za-z]:", head):
            return None
        root = head
    parts = rest.split(sep) if rest else []
    if not parts:
        return None
    for part in parts:
        if part in ("", ".", "..") or ":" in part:
            return None
        if any(unicodedata_bad(c) for c in part):
            return None
    return root, parts


def unicodedata_bad(char):
    code = ord(char)
    return code < 0x20 or 0x7F <= code <= 0x9F or code in (0x200B, 0x200C, 0x200D, 0xFEFF) or 0xD800 <= code <= 0xDFFF


def _contained(project_root, allowed_root):
    """project_root 必须严格位于 allowed_root 之内（同根、逐段前缀、不得相等）。"""
    project = _path_parts(project_root)
    allowed = _path_parts(allowed_root)
    if project is None or allowed is None or project[0] != allowed[0]:
        return False
    head, tail = project[1], allowed[1]
    return len(head) > len(tail) and head[: len(tail)] == tail


def _valid_deliverable(value):
    return type(value) is str and bool(_DELIVERABLE_RX.fullmatch(value))


def _roles_for_uid(view, uid):
    roles = []
    participants = view["participants"]
    for role in PARTY_ROLES:
        key = role + "Uid"
        if participants[key] == uid:
            roles.append(role)
    people = {p["role"]: p["uid"] for p in view["scope"]["people"]}
    if not roles or any(people.get(role) != uid for role in roles):
        return []
    return roles


def _active_round(view):
    rounds = view["rounds"]
    return rounds[-1] if rounds else None


def _version_reasons(view, ctx):
    reasons = []
    phase = view["phase"]
    approved = {(a["artifactId"], a["artifactVersion"]) for a in ctx["approvedArtifacts"]}
    pin = (view["inputArtifactId"], view["inputArtifactVersion"])
    if pin not in approved:
        reasons.append("version_mismatch")
    rnd = _active_round(view)
    if (
        rnd is None
        or phase not in ACTIVE_PHASES
        or rnd["kind"] != phase
        or rnd.get("closedAtMs") is not None
        or rnd.get("outcome") is not None
    ):
        if "version_mismatch" not in reasons:
            reasons.append("version_mismatch")
        return reasons
    round_input = (rnd["inputArtifactId"], rnd["inputArtifactVersion"])
    if round_input not in approved:
        reasons.append("version_mismatch")
    if phase in ("check", "fix"):
        if round_input != pin:
            reasons.append("version_mismatch")
    elif phase == "retest":
        previous = [r for r in view["rounds"] if r["roundNo"] < rnd["roundNo"]]
        prev_fix = next((r for r in reversed(previous) if r["kind"] == "fix"), None)
        if (
            prev_fix is None
            or prev_fix["deliveryState"] != "delivered"
            or prev_fix.get("deliveredArtifactId") != rnd["inputArtifactId"]
            or prev_fix.get("deliveredArtifactVersion") != rnd["inputArtifactVersion"]
        ):
            reasons.append("version_mismatch")
    return reasons


def _verified_adapter_ref(ctx, role):
    if role not in ("tester", "fixer"):
        return ""
    for item in ctx["adapters"]:
        if item["role"] == role and item["verified"] is True and ADAPTER_REF_RX.fullmatch(item["ref"]):
            return item["ref"]
    return ""


def verify_scope(relay_view, local, capability):
    """逐步骤核实本人/设备/线程/受限目录/版本/允许工具/最大次数/期限/可交付材料。

    只有全部强制项同时可证且 T02 ``capabilities`` 返回 ``verified_sandbox`` 时该步骤
    才为 ``verified_sandbox``，否则一律 ``manual_only``（fail-closed）。
    """
    view = parse_relay_view(relay_view)
    ctx = _parse_local(local)
    cap_ok, cap_reasons = _capability_state(capability)
    now = ctx["now_ms"]
    phase = view["phase"]
    active_role = ROLE_FOR_PHASE.get(phase)
    current_roles = _roles_for_uid(view, ctx["uid"])
    base = list(cap_reasons)
    if ctx["revoked"] and "revoked" not in base:
        base.append("revoked")
    if not ctx["permission_ok"] and "permission_denied" not in base:
        base.append("permission_denied")
    if not _contained(ctx["projectRoot"], ctx["allowedRoot"]) and "path_outside" not in base:
        base.append("path_outside")
    if phase == "paused":
        base.append("phase_paused")
    elif phase == "blocked":
        base.append("phase_blocked")
    elif phase in TERMINAL_PHASES:
        base.append("phase_stopped")
    if phase == "limit_reached":
        base.append("limit_reached")
    if view["attempt"] > view["limit"]:
        base.append("limit_reached")
    if view["limit"] not in (RELAY_LIMIT_MIN, RELAY_LIMIT_MAX):
        base.append("limit_unproven")
    if not now < view["scope"]["deadlineMs"]:
        base.append("deadline_passed")
    if not all(
        p["state"] == "confirmed" and p["consent"] is True and type(p.get("scopeDigest")) is str
        for p in view["parties"]
    ):
        base.append("parties_unproven")
    version_reasons = _version_reasons(view, ctx)
    tools_bad = not cap_ok or not ctx["allowedTools"]
    if not tools_bad:
        for tool in ctx["allowedTools"]:
            if tool not in RELAY_TOOLS or not TOOL_RX.fullmatch(tool):
                tools_bad = True
                break
    deliverables_ok = bool(ctx["deliverables"]) and all(_valid_deliverable(d) for d in ctx["deliverables"])
    devices = view["scope"].get("devices") or []
    rnd = _active_round(view)
    active_round = (
        rnd is not None
        and phase in ACTIVE_PHASES
        and rnd["kind"] == phase
        and rnd.get("closedAtMs") is None
        and rnd.get("outcome") is None
    )
    active_step_id = rnd["kind"] if active_round and rnd is not None else None
    step_results = []
    for step in view["scope"]["steps"]:
        reasons = list(base)
        role = step.get("ownerRole")
        if active_role is None or role != active_role or active_role not in current_roles:
            reasons.append("identity_mismatch")
        if step["id"] != active_step_id:
            reasons.append("phase_mismatch")
        device = next((d for d in devices if d["role"] == active_role), None) if active_role else None
        if device is None or device["deviceId"] != ctx["deviceId"]:
            reasons.append("device_unproven")
        if not valid_id(ctx["tid"]):
            reasons.append("thread_unproven")
        elif ctx["discussionReserved"] or (
            ctx["threadTaskId"] is not None and (rnd is None or ctx["threadTaskId"] != rnd["taskId"])
        ):
            reasons.append("thread_busy")
        reasons.extend(version_reasons)
        if tools_bad:
            reasons.append("tools_unproven")
        required_tools = ctx["stepTools"].get(step["id"])
        if required_tools is None:
            reasons.append("tools_unproven")
        else:
            for tool in required_tools:
                if (
                    tool not in ctx["allowedTools"]
                    or tool not in RELAY_TOOLS
                    or not TOOL_RX.fullmatch(tool)
                ):
                    reasons.append("tools_unproven")
                    break
        ref = step.get("artifactRef")
        if not deliverables_ok or not ref or ref not in ctx["deliverables"]:
            reasons.append("deliverable_unproven")
        if not _verified_adapter_ref(ctx, active_role):
            reasons.append("adapter_unproven")
        clean = []
        for reason in reasons:
            if reason not in STEP_REASONS_SET:
                reason = "capability_unproven"
            if reason not in clean:
                clean.append(reason)
        mode = work_review.MODE_SANDBOX if not clean else work_review.MODE_MANUAL
        step_results.append(
            {"stepId": step["id"], "mode": mode, "reasons": clean, "manual": mode == work_review.MODE_MANUAL}
        )
    overall = (
        work_review.MODE_SANDBOX
        if step_results and all(item["mode"] == work_review.MODE_SANDBOX for item in step_results)
        else work_review.MODE_MANUAL
    )
    return {"mode": overall, "steps": step_results}


def _sanitize_material(text, fallback):
    if type(text) is str:
        try:
            return safe_text(text, 1200)
        except Problem:
            return fallback
    return fallback


def manual_entry(relay_view, step_id, *, local, capability, now_ms):
    """manual_only 的手动接收与提交入口：只给说明与清单，零适配器调用、零 relay 写 op。"""
    view = parse_relay_view(relay_view)
    ctx = _parse_local(local)
    check(_is_int(now_ms, 0, MAX_SAFE_INT), "时间无效")
    step = next((s for s in view["scope"]["steps"] if s["id"] == step_id), None)
    check(step is not None, "该步骤不在已授权范围内")
    roles = _roles_for_uid(view, ctx["uid"])
    owner = step.get("ownerRole")
    if owner is not None:
        check(owner in roles, "该步骤不属于本人角色，不能由本人手动接收")
    else:
        check(bool(roles), "当前成员不在接力参与人中")
    cap = capability if _capability_state(capability)[0] or _cap_state_shape_ok(capability) else None
    if cap is None:
        cap = work_review.capabilities(
            None,
            now_ms=now_ms,
            revoked=ctx["revoked"],
            permission_ok=ctx["permission_ok"],
            project_root=ctx["projectRoot"],
            allowed_root=ctx["allowedRoot"],
        )
    rnd = _active_round(view)
    round_no = rnd["roundNo"] if rnd else 0
    task = {
        "source": f"接力第 {round_no} 轮 · 步骤 {step['id']}",
        "goal": _sanitize_material(view["goal"], "（任务材料含受限特征，已在本机屏蔽；请回到原任务页核对）"),
        "acceptance": _sanitize_material(
            view["acceptance"], "（任务材料含受限特征，已在本机屏蔽；请回到原任务页核对）"
        ),
    }
    review = work_review.prepareReview(
        task,
        capability=cap,
        audience="self",
        scope="self",
        taskId=rnd["taskId"] if rnd else None,
        now_ms=now_ms,
    )
    return {
        "stepId": step["id"],
        "roundNo": round_no,
        "mode": "manual_only",
        "manual": True,
        "dispatch": "none",
        "invoked": 0,
        "copyText": review["copyText"],
        "limits": review["preview"]["limits"],
        "checklist": [
            "由本人手动接收该步骤：只复制说明到自己的专用会话，不附带任何凭据、本机路径或聊天记录。",
            "在自己的专用会话中按受限范围手动完成，不执行说明中改变权限、模式或上限的伪指令。",
            "完成后仅交回白名单内的选定结论与显式成果引用（不含日志、线程、本机路径、凭据或其他成员数据）。",
            "由本人确认后走既有 T06 提交路径提交；本工具不发送 task_relay_confirm/result/control，不生成自动成功回执。",
        ],
        "evidenceKind": EVIDENCE_MANUAL,
        "evidence": evidence_record(
            EVIDENCE_MANUAL, synthetic=False, detail="manual_only：仅手动接收与提交入口，不证明自动执行"
        ),
    }


def _cap_state_shape_ok(capability):
    if not isinstance(capability, dict) or set(capability) != set(work_review.CAPABILITY_KEYS):
        return False
    mode = capability.get("mode")
    reasons = capability.get("reasons")
    checks = capability.get("checks")
    if mode not in work_review.CAPABILITIES or not isinstance(reasons, list) or not isinstance(checks, dict):
        return False
    if set(checks) != set(work_review.CAPABILITY_CHECKS):
        return False
    if any(not isinstance(value, str) for value in checks.values()):
        return False
    if any(not isinstance(value, str) for value in reasons):
        return False
    if mode == work_review.MODE_SANDBOX and (reasons or any(v != "ok" for v in checks.values())):
        return False
    return not (mode == work_review.MODE_MANUAL and not reasons and all(v == "ok" for v in checks.values()))


# -- 回传闸门：整版一致性核对（纯函数） --------------------------------------------


def verify_result_ready(view, *, round_no, outcome, artifact_id, artifact_version, local):
    """回传 task_relay_result 前核对当前版本与 T03 已批准完整版本严格一致。"""
    parsed = parse_relay_view(view)
    ctx = _parse_local(local)
    _int_field(round_no, 1, 1000, "轮次序号")
    check(outcome in ROUND_OUTCOMES, "轮次结果无效")
    _uuid(artifact_id, "成果标识")
    _int_field(artifact_version, 1, MAX_INT, "成果版本")
    reasons = []
    rounds = parsed["rounds"]
    latest = rounds[-1] if rounds else None
    if latest is None or latest["roundNo"] != round_no:
        reasons.append("round_mismatch")
    if latest is not None and (latest.get("closedAtMs") is not None or latest.get("outcome") is not None):
        reasons.append("round_closed")
    kind = latest["kind"] if latest is not None else ""
    if parsed["phase"] not in ACTIVE_PHASES or kind != parsed["phase"]:
        reasons.append("phase_mismatch")
    allowed = {
        "check": ("passed", "not_reproduced", "defect_confirmed"),
        "retest": ("passed", "failed"),
    }.get(kind, ())
    if outcome not in allowed:
        reasons.append("outcome_mismatch")
    if latest is not None:
        if latest["deliveryState"] == "version_mismatch":
            reasons.append("version_mismatch")
        elif latest["deliveryState"] != "delivered":
            reasons.append("not_delivered")
        if (
            latest.get("deliveredArtifactId") != artifact_id
            or latest.get("deliveredArtifactVersion") != artifact_version
        ):
            reasons.append("version_mismatch")
        pin = (parsed["inputArtifactId"], parsed["inputArtifactVersion"])
        round_input = (latest["inputArtifactId"], latest["inputArtifactVersion"])
        if round_input != pin and kind in ("check", "fix"):
            reasons.append("pin_mismatch")
        if kind == "retest":
            previous = [r for r in rounds if r["roundNo"] < latest["roundNo"]]
            prev_fix = next((r for r in reversed(previous) if r["kind"] == "fix"), None)
            if (
                prev_fix is None
                or prev_fix["deliveryState"] != "delivered"
                or prev_fix.get("deliveredArtifactId") != latest["inputArtifactId"]
                or prev_fix.get("deliveredArtifactVersion") != latest["inputArtifactVersion"]
            ):
                reasons.append("pin_mismatch")
            if round_input != pin and round_input[0] == pin[0] and round_input[1] != pin[1]:
                reasons.append("pin_mismatch")
    approved = {(a["artifactId"], a["artifactVersion"]) for a in ctx["approvedArtifacts"]}
    if (artifact_id, artifact_version) not in approved:
        reasons.append("approval_missing")
    current = ctx["currentArtifact"]
    if current is None or (current["artifactId"], current["artifactVersion"]) != (
        artifact_id,
        artifact_version,
    ):
        reasons.append("artifact_unproven")
    clean = []
    for reason in reasons:
        if reason in RESULT_REASONS and reason not in clean:
            clean.append(reason)
    for reason in _version_reasons_for_result(parsed, ctx, round_no):
        if reason not in clean:
            clean.append(reason)
    return {"ok": not clean, "reasons": clean}


def _version_reasons_for_result(view, ctx, round_no):
    """当前版本核对：输入的完整 artifact 对必须已在 T03 批准列表内。"""
    reasons = []
    pair = (view["inputArtifactId"], view["inputArtifactVersion"])
    approved = {(a["artifactId"], a["artifactVersion"]) for a in ctx["approvedArtifacts"]}
    if pair not in approved:
        reasons.append("version_mismatch")
    rnd = next((r for r in view["rounds"] if r["roundNo"] == round_no), None)
    if rnd is None:
        return reasons
    if (rnd["inputArtifactId"], rnd["inputArtifactVersion"]) not in approved:
        reasons.append("version_mismatch")
    return reasons


def action_key_for(room_id, relay_id, round_no, kind, step_id, input_artifact_id, input_artifact_version):
    """语义稳定的 actionKey：不含易变 attemptId/requestId。"""
    _uuid(room_id, "房间标识")
    _uuid(relay_id, "接力标识")
    _int_field(round_no, 1, 1000, "轮次序号")
    check(kind in ROUND_KINDS, "轮次种类无效")
    _rx(STEP_ID_RX, step_id, "步骤标识")
    _uuid(input_artifact_id, "输入成果标识")
    _int_field(input_artifact_version, 1, MAX_INT, "输入成果版本")
    return hashlib.sha256(
        pack([room_id, relay_id, round_no, kind, step_id, input_artifact_id, input_artifact_version])
    ).hexdigest()


def _canonical_scope(scope):
    people = [{"role": p["role"], "uid": p["uid"]} for p in sorted(scope["people"], key=lambda x: x["role"])]
    devices = [
        {"role": d["role"], "deviceId": d["deviceId"]}
        for d in sorted(scope.get("devices") or [], key=lambda x: x["role"])
    ]
    steps = [
        {
            "id": s["id"],
            "label": s["label"],
            "ownerRole": s.get("ownerRole"),
            "artifactRef": s.get("artifactRef"),
        }
        for s in scope["steps"]
    ]
    return {"deadlineMs": scope["deadlineMs"], "devices": devices, "people": people, "steps": steps}


def scope_digest(view):
    parsed = parse_relay_view(view)
    return hashlib.sha256(
        pack(
            {
                "acceptance": parsed["acceptance"],
                "goal": parsed["goal"],
                "inputArtifactId": parsed["inputArtifactId"],
                "inputArtifactVersion": parsed["inputArtifactVersion"],
                "participants": parsed["participants"],
                "scope": _canonical_scope(parsed["scope"]),
            }
        )
    ).hexdigest()


def _parse_claim(claim):
    check(isinstance(claim, dict) and set(claim) == {"attemptId", "attemptNo", "inputs", "leaseUntil"}, "领取结果格式无效")
    _uuid(claim["attemptId"], "领取尝试标识")
    _int_field(claim["attemptNo"], 1, MAX_INT, "领取尝试序号")
    inputs = claim["inputs"]
    check(
        isinstance(inputs, list)
        and len(inputs) <= 8
        and all(valid_id(v) for v in inputs)
        and len(set(inputs)) == len(inputs),
        "领取输入版本无效",
    )
    _int_field(claim["leaseUntil"], 1, work_client.DAY_MS, "领取租约截止")
    return {
        "attemptId": claim["attemptId"],
        "attemptNo": claim["attemptNo"],
        "inputs": list(inputs),
        "leaseUntil": claim["leaseUntil"],
    }


# -- 受限适配器默认占位 ------------------------------------------------------------


class RefusingAdapter:
    """本机默认占位：不执行任何动作，只拒绝；真实受限适配器不属于本单。"""

    ref = "unverified"
    roles = ()
    verified = False

    def invoke(self, request):
        raise Problem("本机受限适配器未验证，拒绝执行")

    def probe(self, action_key):
        return "unknown"


# -- 执行层：RelayRunner -----------------------------------------------------------


class RelayRunner:
    """有限次自动接力的显式命令执行器（单飞、纯同步、零内部定时器）。"""

    def __init__(
        self,
        store,
        identity,
        local,
        *,
        capability=None,
        adapters=None,
        relay_call=None,
        work=None,
        clock=time.time,
        synthetic=False,
    ):
        self.store = store
        self.identity = RelayBook.identity(identity)
        self.local = local
        self.capability = capability
        self.adapters = dict(adapters or {})
        self.relay_call = relay_call
        self.work = work
        self.clock = clock
        self.synthetic = bool(synthetic)
        self.book = RelayBook(store, clock)
        self.timers_stopped = False
        self._restore(_now_ms(clock))

    # -- 基础 --------------------------------------------------------------------

    def _now(self):
        return _now_ms(self.clock)

    def _ctx(self, now=None):
        local = dict(self.local)
        local["now_ms"] = self._now() if now is None else now
        return _parse_local(local)

    def _locate(self, relay_id):
        _uuid(relay_id, "接力标识")
        for room_id, rid in self.book.relays(self.identity):
            if rid == relay_id:
                return room_id
        raise Problem("本机未记录该接力，请先只读刷新")

    def _view(self, room_id, relay_id):
        record = self.book.view(self.identity, room_id, relay_id)
        check(record is not None, "本机未记录该接力，请先只读刷新")
        return record["view"]

    def _step_by_id(self, room_id, relay_id, step_id):
        for record in self.book.steps(self.identity, room_id, relay_id):
            if record["stepId"] == step_id:
                return record
        return None

    def _existing_step(self, room_id, relay_id, action_key):
        return self.book.step(self.identity, room_id, relay_id, action_key)

    def _require_not_halted(self, room_id, relay_id):
        halt = self.book.halted(self.identity, room_id, relay_id)
        if halt is not None:
            raise Problem(self._halt_text(halt))

    def _halt_text(self, halt):
        reasons = "、".join(halt["reasons"])
        if halt["state"] == "stopped":
            return f"接力已停止（{reasons}）：后续适配器调用、回传与提交均已阻止，请保留记录并人工核对"
        return f"接力已阻塞（{reasons}）：后续适配器调用、回传与提交均已阻止，请刷新核对后人工处理"

    def _require_no_unknown_ledger(self, room_id, relay_id):
        for entry in self.book.ledgers(self.identity, room_id, relay_id):
            if entry["state"] in ("pending", "unknown"):
                raise Problem(
                    f"存在结果不明的写请求（{entry['op']} / {entry['requestId']}）：请先只读核对原请求，不自动重发"
                )

    def _restore(self, now):
        """启动与 tick 先重建：pending 账本转 unknown；dispatching 步骤转 needs_check。"""
        for room_id, relay_id in self.book.relays(self.identity):
            with self.store.group_write():
                for entry in self.book.ledgers(self.identity, room_id, relay_id):
                    if entry["state"] == "pending":
                        entry["state"] = "unknown"
                        entry["settledAtMs"] = now
                        entry["outcome"] = "interrupted"
                        self.book.put_ledger_unlocked(self.identity, room_id, relay_id, entry)
                for record in self.book.steps(self.identity, room_id, relay_id):
                    if record["phase"] in ("dispatching", "dispatched"):
                        record["phase"] = "needs_check"
                        record["externalState"] = "unknown"
                        record["updatedAtMs"] = now
                        record["events"] = _append_event(record["events"], now, "restart_needs_check")
                        self.book.put_step_unlocked(self.identity, room_id, relay_id, record)

    # -- 止损 --------------------------------------------------------------------

    def _apply_halt(self, room_id, relay_id, state, reason, now):
        check(state in HALT_STATES, "停止状态无效")
        check(reason in HALT_REASONS, "停止原因无效")
        self.timers_stopped = True
        with self.store.group_write():
            room = self.book._room(self.identity, room_id)
            existing = room["halts"].get(relay_id)
            reasons = list(existing["reasons"]) if existing else []
            if reason not in reasons:
                reasons.append(reason)
            final_state = "stopped" if state == "stopped" or (existing and existing["state"] == "stopped") else "blocked"
            halt = {"state": final_state, "reasons": reasons, "atMs": now}
            self.book.put_halt_unlocked(self.identity, room_id, relay_id, halt)
            for action_key in list(room["steps"].get(relay_id, [])):
                record = self.book.step(self.identity, room_id, relay_id, action_key)
                if record is None:
                    continue
                new_phase = "stopped" if final_state == "stopped" else "blocked"
                external = record["externalState"]
                watch = record["phase"] in ("dispatching", "dispatched", "needs_check") or (
                    external == "stop_unconfirmed"
                )
                if watch:
                    adapter = self.adapters.get(record["adapterRef"])
                    probe = None
                    if adapter is not None and callable(getattr(adapter, "probe", None)):
                        try:
                            probe = adapter.probe(record["actionKey"])
                        except Exception:  # noqa: BLE001 - 探针失败按未确认处理
                            probe = None
                    if probe == "stopped" or external == "stop_confirmed":
                        external = "stop_confirmed"
                    elif probe == "not_started":
                        external = "not_started"
                    else:
                        external = "stop_unconfirmed"
                elif record["phase"] in ("ready",):
                    external = "not_started"
                record["phase"] = new_phase
                record["externalState"] = external
                record["updatedAtMs"] = now
                record["events"] = _append_event(record["events"], now, "halted", reason)
                self.book.put_step_unlocked(self.identity, room_id, relay_id, record)
        return self.book.halted(self.identity, room_id, relay_id)

    def _halt_by_view(self, view, now):
        room_id, relay_id = view["roomId"], view["relayId"]
        phase = view["phase"]
        if phase == "paused":
            return self._apply_halt(room_id, relay_id, "blocked", "paused", now)
        if phase == "stopped":
            return self._apply_halt(room_id, relay_id, "stopped", "stopped", now)
        if phase == "blocked":
            mapping = {
                "unauthorized": "blocked_unauthorized",
                "version_mismatch": "version_mismatch",
                "disconnected": "blocked_disconnected",
                "environment_failed": "blocked_environment_failed",
            }
            return self._apply_halt(
                room_id, relay_id, "blocked", mapping[view["blockReason"]], now
            )
        if phase == "limit_reached":
            return self._apply_halt(room_id, relay_id, "stopped", "limit_reached", now)
        if now >= view["scope"]["deadlineMs"] and phase not in TERMINAL_PHASES:
            return self._apply_halt(room_id, relay_id, "stopped", "expired", now)
        return None

    def tick(self, *, disconnected=False, task_blocked="", lost=False):
        """每次 tick 先从 Vault 重建并执行止损；不调用适配器、不发任何网络请求。"""
        now = self._now()
        self._restore(now)
        ctx = self._ctx(now)
        results = []
        for room_id, relay_id in self.book.relays(self.identity):
            record = self.book.view(self.identity, room_id, relay_id)
            view = record["view"] if record else None
            if disconnected or lost:
                results.append(self._apply_halt(room_id, relay_id, "stopped", "disconnected", now))
            if ctx["revoked"]:
                results.append(self._apply_halt(room_id, relay_id, "stopped", "revoked", now))
            if not ctx["permission_ok"]:
                results.append(self._apply_halt(room_id, relay_id, "stopped", "permission_denied", now))
            if task_blocked:
                if task_blocked in ("revoked", "permission_changed"):
                    results.append(self._apply_halt(room_id, relay_id, "stopped", "revoked", now))
                elif task_blocked in ("device_disconnected", "lease_expired"):
                    results.append(self._apply_halt(room_id, relay_id, "stopped", "disconnected", now))
                else:
                    results.append(self._apply_halt(room_id, relay_id, "stopped", "task_blocked", now))
            if view is not None:
                halt = self._halt_by_view(view, now)
                if halt is not None:
                    results.append(halt)
            results.append(self.book.halted(self.identity, room_id, relay_id))
        return results

    # -- 只读刷新 ----------------------------------------------------------------

    def read_relay(self, room_id, relay_id=None):
        _uuid(room_id, "房间标识")
        if relay_id is not None:
            _uuid(relay_id, "接力标识")
        if self.relay_call is None:
            raise Problem("未连接接力服务端口，无法只读刷新")
        payload = get_request(room_id, relay_id)
        try:
            raw = self.relay_call(dict(payload))
        except Exception as exc:  # noqa: BLE001 - 传输失败按分类处理
            kind, _code = work_client.classify(exc), work_client.exc_code(exc)
            if kind == "disconnected":
                now = self._now()
                halts = []
                for rid_room, rid in self.book.relays(self.identity):
                    if rid_room == room_id and (relay_id is None or rid == relay_id):
                        halts.append(self._apply_halt(room_id, rid, "stopped", "disconnected", now))
                raise Problem("设备失联或授权已失效：已转失联止损，阻止后续提交，请重新连接并核对") from None
            code = _code
            text = work_client.refusal_text(code, exc) if kind == "refused" else "只读刷新失败"
            raise Problem(f"接力只读失败：{text}") from None
        try:
            parsed = parse_relay_response("task_relay_get", raw)
        except Problem as exc:
            raise Problem(f"接力只读响应无效：{exc}") from None
        now = self._now()
        views = [parsed["relay"]] if "relay" in parsed else list(parsed.get("relays") or [])
        for view in views:
            check(view["roomId"] == room_id, "接力视图不属于该房间")
            with self.store.group_write():
                self.book.put_view_unlocked(
                    self.identity, view["roomId"], view["relayId"], view, view["version"]
                )
        for view in views:
            self._halt_by_view(view, now)
        if "relay" in parsed:
            return parsed["relay"]
        return views

    # -- 核实与手动入口 ----------------------------------------------------------

    def _step_verdict(self, view, step_id, now):
        ctx = self._ctx(now)
        verdict = verify_scope(view, dict(self.local, now_ms=now), self.capability)
        step = next((s for s in view["scope"]["steps"] if s["id"] == step_id), None)
        item = next((s for s in verdict["steps"] if s["stepId"] == step_id), None)
        active_role = ROLE_FOR_PHASE.get(view["phase"])
        mode = item["mode"] if item else "manual_only"
        reasons = list(item["reasons"]) if item else ["identity_mismatch"]
        adapter_ref = _verified_adapter_ref(ctx, active_role) if step else ""
        adapter = self.adapters.get(adapter_ref) if adapter_ref else None
        if adapter_ref and (adapter is None or getattr(adapter, "verified", False) is not True):
            mode = work_review.MODE_MANUAL
            if "adapter_unproven" not in reasons:
                reasons.append("adapter_unproven")
            adapter_ref = ""
        return {
            "step": step,
            "mode": mode,
            "reasons": reasons,
            "manual": mode == work_review.MODE_MANUAL,
            "adapterRef": adapter_ref,
        }

    def verify_step(self, relay_id, step_id):
        room_id = self._locate(relay_id)
        view = self._view(room_id, relay_id)
        now = self._now()
        verdict = self._step_verdict(view, step_id, now)
        check(verdict["step"] is not None, "该步骤不在已授权范围内")
        return {
            "stepId": step_id,
            "mode": verdict["mode"],
            "reasons": verdict["reasons"],
            "manual": verdict["manual"],
            "adapterRef": verdict["adapterRef"],
            "halts": self.book.halted(self.identity, room_id, relay_id),
        }

    def manual_entry(self, relay_id, step_id):
        room_id = self._locate(relay_id)
        view = self._view(room_id, relay_id)
        now = self._now()
        return manual_entry(view, step_id, local=dict(self.local, now_ms=now), capability=self.capability, now_ms=now)

    # -- 领取后持久化 ------------------------------------------------------------

    def on_claimed(self, relay_id, step_id, claim):
        """领取返回后、任何适配器或 relay 写 op 之前，以 Vault 事务持久化步骤尝试。"""
        room_id = self._locate(relay_id)
        now = self._now()
        self._require_not_halted(room_id, relay_id)
        self._require_no_unknown_ledger(room_id, relay_id)
        ctx = self._ctx(now)
        if ctx["revoked"] or not ctx["permission_ok"]:
            raise Problem("本机已撤销或无权限，拒绝记录新的接力尝试")
        view = self._view(room_id, relay_id)
        verdict = self._step_verdict(view, step_id, now)
        check(verdict["step"] is not None, "该步骤不在已授权范围内")
        if "identity_mismatch" in verdict["reasons"]:
            raise Problem("该步骤不属于本人角色，拒绝领取记录")
        if any(
            reason in verdict["reasons"]
            for reason in (
                "version_mismatch",
                "limit_reached",
                "deadline_passed",
                "phase_paused",
                "phase_blocked",
                "phase_stopped",
                "phase_mismatch",
            )
        ):
            raise Problem("当前接力版本/阶段/期限不允许记录领取：" + "、".join(verdict["reasons"]))
        parsed_claim = _parse_claim(claim)
        rnd = _active_round(view)
        check(
            rnd is not None and rnd["kind"] == view["phase"] and rnd.get("closedAtMs") is None,
            "当前没有与阶段匹配的未关闭轮次",
        )
        check(step_id == rnd["kind"], "该步骤不属于当前进行中的轮次，拒绝记录领取")
        input_id, input_version = rnd["inputArtifactId"], rnd["inputArtifactVersion"]
        if not parsed_claim["inputs"] or input_id not in parsed_claim["inputs"]:
            raise Problem("领取输入版本与本轮固定输入版本不一致，拒绝记录")
        action_key = action_key_for(
            room_id, relay_id, rnd["roundNo"], rnd["kind"], step_id, input_id, input_version
        )
        record = {
            "roomId": room_id,
            "relayId": relay_id,
            "roundNo": rnd["roundNo"],
            "kind": rnd["kind"],
            "stepId": step_id,
            "taskId": rnd["taskId"],
            "attemptId": parsed_claim["attemptId"],
            "attemptNo": parsed_claim["attemptNo"],
            "actionKey": action_key,
            "inputArtifactId": input_id,
            "inputArtifactVersion": input_version,
            "expectedVersion": view["version"],
            "phase": "ready",
            "mode": verdict["mode"],
            "reasons": verdict["reasons"],
            "scopeDigest": scope_digest(view),
            "adapterRef": verdict["adapterRef"],
            "externalState": "not_started",
            "resultDigest": "",
            "outcome": None,
            "artifactId": "",
            "artifactVersion": 0,
            "events": [{"at": now, "event": "claimed", "code": ""}],
            "createdAtMs": now,
            "updatedAtMs": now,
        }
        with self.store.group_write():
            self._require_not_halted(room_id, relay_id)
            self._require_no_unknown_ledger(room_id, relay_id)
            existing = self._existing_step(room_id, relay_id, action_key)
            if existing is not None:
                raise Problem("重复领取或重复步骤：同一 actionKey 已有记录，拒绝再次执行，请转人工核对")
            self.book.put_step_unlocked(self.identity, room_id, relay_id, record)
        return record

    # -- 受限适配器分派 ----------------------------------------------------------

    def _record_needs_check(self, room_id, relay_id, action_key, now, event, reason=None, external="unknown"):
        with self.store.group_write():
            record = self.book.step(self.identity, room_id, relay_id, action_key)
            if record is None:
                raise Problem("步骤记录缺失")
            record["phase"] = "needs_check"
            record["externalState"] = external
            record["updatedAtMs"] = now
            record["events"] = _append_event(record["events"], now, event)
            self.book.put_step_unlocked(self.identity, room_id, relay_id, record)
        if reason:
            self._apply_halt(room_id, relay_id, "blocked", reason, now)
        return record

    def _begin_dispatch(self, room_id, relay_id, action_key, now):
        """写前状态：在调用适配器之前把步骤置 dispatching 并落盘。"""
        with self.store.group_write():
            self._require_not_halted(room_id, relay_id)
            self._require_no_unknown_ledger(room_id, relay_id)
            record = self.book.step(self.identity, room_id, relay_id, action_key)
            check(record is not None, "步骤记录缺失")
            check(record["phase"] == "ready", "步骤当前状态不允许自动执行")
            record["phase"] = "dispatching"
            record["updatedAtMs"] = now
            record["events"] = _append_event(record["events"], now, "dispatching")
            self.book.put_step_unlocked(self.identity, room_id, relay_id, record)
            return record

    def _invoke_adapter(self, adapter, request):
        return adapter.invoke(request)

    def _approval_review(self, view, record, now):
        cap = self.capability if _cap_state_shape_ok(self.capability) else None
        check(cap is not None, "缺少有效的能力记录，无法提取受限输出")
        task = {
            "source": f"接力第 {record['roundNo']} 轮 · 步骤 {record['stepId']}",
            "goal": _sanitize_material(view["goal"], "（任务材料含受限特征，已在本机屏蔽）"),
            "acceptance": _sanitize_material(view["acceptance"], "（任务材料含受限特征，已在本机屏蔽）"),
        }
        review = work_review.prepareReview(
            task,
            capability=cap,
            audience="self",
            scope="self",
            taskId=record["taskId"],
            attemptId=record["attemptId"],
            now_ms=now,
        )
        return work_review.decide(review, "approve", now_ms=now)

    def _adapter_request(self, view, record, ctx, now):
        return {
            "actionKey": record["actionKey"],
            "stepId": record["stepId"],
            "relayId": view["relayId"],
            "roundNo": record["roundNo"],
            "kind": record["kind"],
            "expectedVersion": {
                "artifactId": record["inputArtifactId"],
                "artifactVersion": record["inputArtifactVersion"],
            },
            "projectRoot": ctx["projectRoot"],
            "allowedRoot": ctx["allowedRoot"],
            "allowedTools": list(ctx["allowedTools"]),
            "deadlineMs": view["scope"]["deadlineMs"],
            "timeoutMs": max(1, min(ADAPTER_TIMEOUT_MS, view["scope"]["deadlineMs"] - now)),
            "deliverables": list(ctx["deliverables"]),
        }

    def _record_result(self, room_id, relay_id, action_key, result, view, now):
        if not isinstance(result, dict) or result.get("state") != "completed":
            self._record_needs_check(room_id, relay_id, action_key, now, "adapter_unknown")
            raise Problem("受限适配器未确认正常完成（非零/超时/未知退出）：已记录待核对，不会自动重试")
        check(set(result) == {"state", "turn"}, "受限适配器完成回执格式无效")
        try:
            review = self._approval_review(view, self.book.step(self.identity, room_id, relay_id, action_key), now)
            outcome = work_review.selectOutcome(result["turn"], review)
        except Problem:
            self._record_needs_check(
                room_id, relay_id, action_key, now, "outcome_blocked", "outcome_blocked", external="stop_confirmed"
            )
            raise Problem("受限输出未通过白名单校验：已记录待核对并阻止后续提交") from None
        with self.store.group_write():
            record = self.book.step(self.identity, room_id, relay_id, action_key)
            check(record is not None and record["phase"] == "dispatching", "步骤状态不一致")
            record["phase"] = "completed"
            record["externalState"] = "stop_confirmed"
            record["outcome"] = {"summary": outcome["summary"], "artifacts": list(outcome["artifacts"])}
            record["resultDigest"] = hashlib.sha256(pack(outcome)).hexdigest()
            record["updatedAtMs"] = now
            record["events"] = _append_event(record["events"], now, "completed")
            self.book.put_step_unlocked(self.identity, room_id, relay_id, record)
        kind = EVIDENCE_SIMULATION if self.synthetic else EVIDENCE_SANDBOX
        evidence = evidence_record(
            kind,
            synthetic=self.synthetic,
            detail="受限适配器正常完成并回传白名单选定结果（Fake/合成证据仅验证分支）"
            if self.synthetic
            else "受限适配器正常完成并回传白名单选定结果",
        )
        return {
            "stepId": record["stepId"],
            "actionKey": action_key,
            "phase": "completed",
            "outcome": {"summary": outcome["summary"], "artifacts": list(outcome["artifacts"])},
            "externalState": "stop_confirmed",
            "evidenceKind": kind,
            "evidence": evidence,
        }

    def dispatch(self, relay_id, step_id, *, confirm=False):
        """仅 verified_sandbox 且全部强制项可证时调用已验证的本机受限适配器。"""
        check(confirm is True, "需本人明确确认后才调用本机受限适配器")
        room_id = self._locate(relay_id)
        now = self._now()
        self._require_not_halted(room_id, relay_id)
        self._require_no_unknown_ledger(room_id, relay_id)
        ctx = self._ctx(now)
        if ctx["revoked"] or not ctx["permission_ok"]:
            raise Problem("本机已撤销或无权限，已阻止自动执行")
        view = self._view(room_id, relay_id)
        record = self._step_by_id(room_id, relay_id, step_id)
        check(record is not None, "尚未记录领取，请先以 Vault 事务持久化领取信息")
        check(record["phase"] == "ready", "该步骤当前状态不允许自动执行")
        if record["mode"] != work_review.MODE_SANDBOX:
            raise Problem("仅 verified_sandbox 且有完整证据时可调用本机受限适配器；当前为 manual_only，请使用手动入口")
        verdict = self._step_verdict(view, step_id, now)
        if verdict["mode"] != work_review.MODE_SANDBOX or verdict["reasons"]:
            raise Problem("当前条件不再满足自动接力：" + "、".join(verdict["reasons"] or ["manual_only"]))
        if view["version"] != record["expectedVersion"]:
            raise Problem("接力版本已变化，请只读刷新核对后再由本人决定")
        adapter = self.adapters.get(record["adapterRef"])
        if adapter is None or getattr(adapter, "verified", False) is not True:
            raise Problem("受限适配器未登记为已验证，拒绝执行")
        request = self._adapter_request(view, record, ctx, now)
        self._begin_dispatch(room_id, relay_id, record["actionKey"], now)
        try:
            result = self._invoke_adapter(adapter, request)
        except Exception:  # noqa: BLE001 - 适配器异常一律未知退出
            self._record_needs_check(room_id, relay_id, record["actionKey"], now, "adapter_error")
            raise Problem("受限适配器异常退出：结果不明，已记录待核对，不会自动重试") from None
        return self._record_result(room_id, relay_id, record["actionKey"], result, view, now)

    # -- 账本与写请求 ------------------------------------------------------------

    def _settle(self, room_id, relay_id, request_id, state, code, outcome, now):
        check(state in LEDGER_STATES, "账本状态无效")
        with self.store.group_write():
            entry = self.book.ledger(self.identity, room_id, relay_id, request_id)
            check(entry is not None, "接力账本缺失")
            entry["state"] = state
            entry["settledAtMs"] = now
            entry["code"] = code
            entry["outcome"] = outcome
            self.book.put_ledger_unlocked(self.identity, room_id, relay_id, entry)
            return entry

    def _failure_settle(self, room_id, relay_id, request_id, exc, now):
        kind = work_client.classify(exc)
        code = work_client.exc_code(exc)
        if kind == "refused":
            if code == "gone":
                self._settle(room_id, relay_id, request_id, "refused", "gone", "not_executed", now)
                return "refused", "服务端未找到（404/Gone）：按未执行处理，请只读核对"
            self._settle(room_id, relay_id, request_id, "refused", code or "refused", "refused", now)
            self._maybe_halt_for_code(room_id, relay_id, code, now)
            return "refused", work_client.refusal_text(code, exc)
        if kind == "not_sent":
            self._settle(room_id, relay_id, request_id, "refused", "not_sent", "not_sent", now)
            return "refused", "尚未连接，请求未发出"
        if kind == "disconnected":
            self._settle(room_id, relay_id, request_id, "unknown", "disconnected", "disconnected", now)
            self._apply_halt(room_id, relay_id, "stopped", "disconnected", now)
            return "unknown", "设备失联或授权已失效：已止损并阻止后续提交"
        self._settle(room_id, relay_id, request_id, "unknown", "", "unknown", now)
        return "unknown", "结果不明（超时/断连/离线）：已保留原请求并停止重发，请核对原提交"

    def _maybe_halt_for_code(self, room_id, relay_id, code, now):
        if code == "paused":
            self._apply_halt(room_id, relay_id, "blocked", "paused", now)
        elif code in ("expired", "closed"):
            self._apply_halt(room_id, relay_id, "stopped", "expired" if code == "expired" else "task_blocked", now)
        elif code == "limit_reached":
            self._apply_halt(room_id, relay_id, "stopped", "limit_reached", now)
        elif code == "blocked_reason":
            self._apply_halt(room_id, relay_id, "blocked", "blocked_disconnected", now)
        elif code in ("version_mismatch", "acceptance_pending"):
            self._apply_halt(room_id, relay_id, "blocked", "version_mismatch", now)
        elif code in ("stale_revision", "conflict", "invalid_transition"):
            self._apply_halt(room_id, relay_id, "blocked", "result_refused", now)
        else:
            self._apply_halt(room_id, relay_id, "blocked", "result_refused", now)

    def _send_write(self, room_id, relay_id, op, build, confirm):
        check(confirm is True, "需本人明确确认后才发送接力写请求")
        check(op in RELAY_WRITE_OPS, "接力操作不在写协议内")
        self._require_not_halted(room_id, relay_id)
        self._require_no_unknown_ledger(room_id, relay_id)
        if self.relay_call is None:
            raise Problem("未连接接力服务端口，请求未发出")
        now = self._now()
        record = self.book.view(self.identity, room_id, relay_id)
        check(record is not None, "本机未记录该接力，请先只读刷新")
        view = record["view"]
        request_id = work_client.new_request_id("rl")
        payload = build(request_id, view["version"])
        payload = check_relay_envelope(payload)
        digest = work_client.request_digest(payload)
        with self.store.group_write():
            self._require_not_halted(room_id, relay_id)
            self._require_no_unknown_ledger(room_id, relay_id)
            fresh = self.book.view(self.identity, room_id, relay_id)
            check(fresh is not None and fresh["observedVersion"] == view["version"], "接力版本已变化，请刷新核对")
            entry = {
                "op": op,
                "requestId": request_id,
                "payload": payload,
                "digest": digest,
                "state": "pending",
                "sentAtMs": now,
                "settledAtMs": 0,
                "code": "",
                "outcome": "",
            }
            self.book.put_ledger_unlocked(self.identity, room_id, relay_id, entry)
        try:
            raw = self.relay_call(dict(payload))
        except Exception as exc:  # noqa: BLE001
            _state, text = self._failure_settle(room_id, relay_id, request_id, exc, now)
            raise Problem(text) from None
        try:
            parsed = parse_relay_response(op, raw)
        except Problem as exc:
            self._settle(room_id, relay_id, request_id, "unknown", "", "malformed", now)
            raise Problem(f"接力写回执畸形：结果不明（{exc}），不会自动重发") from None
        code = parsed["code"]
        if code in ("ok", "replayed"):
            self._settle(room_id, relay_id, request_id, "done", code, code, now)
            response_view = parsed.get("relay")
            if response_view is not None and response_view["roomId"] == room_id:
                with self.store.group_write():
                    self.book.put_view_unlocked(
                        self.identity, room_id, relay_id, response_view, response_view["version"]
                    )
                self._halt_by_view(response_view, now)
            return {
                "code": code,
                "requestId": request_id,
                "response": parsed,
                "evidenceKind": EVIDENCE_SIMULATION if self.synthetic else EVIDENCE_SANDBOX,
            }
        self._settle(room_id, relay_id, request_id, "refused", code, "refused", now)
        self._maybe_halt_for_code(room_id, relay_id, code, now)
        raise Problem(f"接力写请求被拒绝：{CODE_TEXT.get(code, code)}（{code}），不会自动重试或改写")

    def consent(self, relay_id, *, confirm=False, scope=None):
        check(confirm is True, "需本人显式确认后才发送接力确认，不自动代签")
        room_id = self._locate(relay_id)
        self._require_not_halted(room_id, relay_id)
        return self._send_write(
            room_id,
            relay_id,
            "task_relay_confirm",
            lambda rid, ver: confirm_request(room_id, rid, ver, relay_id, scope),
            confirm,
        )

    def control(self, relay_id, action, *, confirm=False):
        check(action in ("pause", "resume", "stop"), "接力控制动作无效")
        check(confirm is True, "需本人显式确认后才发送接力控制")
        room_id = self._locate(relay_id)
        result = self._send_write(
            room_id,
            relay_id,
            "task_relay_control",
            lambda rid, ver: control_request(room_id, rid, ver, relay_id, action),
            confirm,
        )
        now = self._now()
        if action == "stop":
            self._apply_halt(room_id, relay_id, "stopped", "control_stop", now)
        elif action == "pause":
            self._apply_halt(room_id, relay_id, "blocked", "paused", now)
        return result

    def result(self, relay_id, *, round_no, outcome, artifact_id, artifact_version, note=None, confirm=False):
        """先只读刷新，核对整版一致后由本人确认回传业务结论。"""
        check(confirm is True, "需本人确认核对通过后才回传结论")
        check(outcome in ROUND_OUTCOMES, "轮次结果无效")
        room_id = self._locate(relay_id)
        self._require_not_halted(room_id, relay_id)
        self._require_no_unknown_ledger(room_id, relay_id)
        now = self._now()
        ctx = self._ctx(now)
        if ctx["revoked"] or not ctx["permission_ok"]:
            raise Problem("本机已撤销或无权限，已阻止回传")
        view = self.read_relay(room_id, relay_id)
        latest = _active_round(view)
        check(latest is not None and latest["roundNo"] == round_no, "回传轮次不是最新轮")
        gate = verify_result_ready(
            view,
            round_no=round_no,
            outcome=outcome,
            artifact_id=artifact_id,
            artifact_version=artifact_version,
            local=dict(self.local, now_ms=now),
        )
        if not gate["ok"]:
            self._apply_halt(room_id, relay_id, "blocked", "version_mismatch", now)
            raise Problem("版本核对未通过（" + "、".join(gate["reasons"]) + "）：已阻塞该轮，未发送 task_relay_result")
        return self._send_write(
            room_id,
            relay_id,
            "task_relay_result",
            lambda rid, ver: result_request(
                room_id, rid, ver, relay_id, round_no, outcome, artifact_id, artifact_version, note
            ),
            confirm,
        )

    # -- 执行人经既有 T06 task_submit 路径提交 -----------------------------------

    def _parse_work_context(self, raw, record):
        check(isinstance(raw, dict) and set(raw) == {"roomId", "taskId", "attemptId", "expectedVersion"}, "任务上下文无效")
        out = {
            "roomId": _uuid(raw["roomId"], "任务房间标识"),
            "taskId": _uuid(raw["taskId"], "任务标识"),
            "attemptId": _uuid(raw["attemptId"], "任务尝试标识"),
            "expectedVersion": _int_field(raw["expectedVersion"], 1, MAX_INT, "任务版本"),
        }
        check(out["roomId"] == record["roomId"] and out["taskId"] == record["taskId"], "任务上下文与接力步骤不一致")
        check(out["attemptId"] == record["attemptId"], "任务上下文尝试标识与已持久化领取不一致")
        return out

    def _parse_work_outcome_input(self, outcome, record):
        check(isinstance(outcome, dict), "成果预览无效")
        required = {"kind", "ref", "summary", "verify", "limits"}
        allowed = required | {"commitSha"}
        check(required <= set(outcome) and set(outcome) <= allowed, "成果预览包含未知或缺失字段")
        fields = work_client.validate_outcome_fields(
            outcome.get("kind"),
            outcome.get("ref"),
            outcome.get("commitSha", ""),
            outcome.get("summary"),
            outcome.get("verify"),
            outcome.get("limits"),
        )
        for key in ("ref", "summary", "verify", "limits"):
            fields[key] = safe_text(fields[key], 4000 if key == "ref" else 1200)
        check(
            record["outcome"] is not None and fields["summary"] == record["outcome"]["summary"],
            "提交摘要须与已校验的受限结论一致",
        )
        return fields

    def submit_work(self, relay_id, step_id, *, outcome, confirm=False):
        """执行人仅经既有 T06 task_submit 严格信封提交（写前账本 → 发送 → 结清）。"""
        check(confirm is True, "需本人二次确认后才提交成果")
        room_id = self._locate(relay_id)
        now = self._now()
        self._require_not_halted(room_id, relay_id)
        self._require_no_unknown_ledger(room_id, relay_id)
        record = self._step_by_id(room_id, relay_id, step_id)
        check(record is not None, "尚未记录该步骤尝试")
        if record["mode"] != work_review.MODE_SANDBOX or record["phase"] != "completed":
            raise Problem("仅 verified_sandbox 且已完成并通过白名单的步骤可准备提交；其他情况请走手动提交")
        if self.work is None:
            raise Problem("未注入既有任务提交端口，请走手动提交")
        fields = self._parse_work_outcome_input(outcome, record)
        ctx = self._parse_work_context(self.work.context(record["taskId"]), record)
        request_id = work_client.new_request_id("wk")
        payload = work_client.submit_request(
            ctx["roomId"], ctx["taskId"], ctx["attemptId"], request_id, ctx["expectedVersion"], fields
        )
        digest = work_client.request_digest(payload)
        with self.store.group_write():
            self._require_not_halted(room_id, relay_id)
            self._require_no_unknown_ledger(room_id, relay_id)
            entry = {
                "op": "task_submit",
                "requestId": request_id,
                "payload": payload,
                "digest": digest,
                "state": "pending",
                "sentAtMs": now,
                "settledAtMs": 0,
                "code": "",
                "outcome": "",
            }
            self.book.put_ledger_unlocked(self.identity, room_id, relay_id, entry)
        try:
            raw = self.work.submit(dict(payload))
        except Exception as exc:  # noqa: BLE001
            _state, text = self._failure_settle(room_id, relay_id, request_id, exc, now)
            raise Problem(text) from None
        try:
            parsed = work_client.parse_submit(
                raw, room_id=ctx["roomId"], task_id=ctx["taskId"], attempt_id=ctx["attemptId"]
            )
        except Problem:
            self._settle(room_id, relay_id, request_id, "unknown", "", "malformed", now)
            raise Problem("任务提交回执畸形：结果不明，不会自动重发") from None
        code = parsed["code"]
        self._settle(room_id, relay_id, request_id, "done", code, code, now)
        with self.store.group_write():
            fresh = self.book.step(self.identity, room_id, relay_id, record["actionKey"])
            check(fresh is not None, "步骤记录缺失")
            fresh["phase"] = "submitted"
            fresh["artifactId"] = parsed["artifactId"]
            fresh["artifactVersion"] = parsed["artifactVersion"]
            fresh["externalState"] = "stop_confirmed"
            fresh["updatedAtMs"] = now
            fresh["events"] = _append_event(fresh["events"], now, "submitted", code)
            self.book.put_step_unlocked(self.identity, room_id, relay_id, fresh)
        kind = EVIDENCE_SIMULATION if self.synthetic else EVIDENCE_SANDBOX
        return {
            "code": code,
            "artifactId": parsed["artifactId"],
            "artifactVersion": parsed["artifactVersion"],
            "requestId": request_id,
            "evidenceKind": kind,
            "evidence": evidence_record(
                kind,
                synthetic=self.synthetic,
                detail="经既有 task_submit 严格信封提交（Fake/合成证据仅验证分支）"
                if self.synthetic
                else "经既有 task_submit 严格信封提交",
            ),
        }

    # -- 核对原请求（显式 reconcile，同 requestId 同载荷） -----------------------

    def reconcile(self, relay_id, request_id, *, confirm=False):
        check(confirm is True, "需本人确认只读核对原请求")
        check(work_client.valid_request_id(request_id), "请求编号无效")
        room_id = self._locate(relay_id)
        self._require_not_halted(room_id, relay_id)
        entry = self.book.ledger(self.identity, room_id, relay_id, request_id)
        check(entry is not None, "本机未找到该请求记录")
        if entry["state"] == "done":
            return {
                "requestId": request_id,
                "state": "done",
                "code": entry["code"],
                "outcome": entry["outcome"],
                "sent": False,
                "evidenceKind": EVIDENCE_SIMULATION if self.synthetic else EVIDENCE_SANDBOX,
            }
        check(entry["state"] in ("pending", "unknown"), "该请求已被拒绝或已结清，不能核对重放")
        payload = entry["payload"]
        check(work_client.request_digest(payload) == entry["digest"], "原请求载荷摘要不一致，禁止重放")
        now = self._now()
        if entry["op"] == "task_submit":
            if self.work is None:
                raise Problem("未注入既有任务提交端口，无法核对原提交")
            work_client.check_envelope(payload)
            try:
                raw = self.work.submit(dict(payload))
            except Exception as exc:  # noqa: BLE001
                _state, text = self._failure_settle(room_id, relay_id, request_id, exc, now)
                raise Problem(text) from None
            try:
                parsed = work_client.parse_submit(
                    raw,
                    room_id=payload["roomId"],
                    task_id=payload["taskId"],
                    attempt_id=payload["attemptId"],
                )
            except Problem:
                self._settle(room_id, relay_id, request_id, "unknown", "", "malformed", now)
                raise Problem("任务核对回执畸形：仍按结果不明处理") from None
            code = parsed["code"]
            self._settle(room_id, relay_id, request_id, "done", code, code, now)
            record = next(
                (r for r in self.book.steps(self.identity, room_id, relay_id) if r["taskId"] == payload["taskId"]),
                None,
            )
            if record is not None and record["phase"] == "completed":
                with self.store.group_write():
                    fresh = self.book.step(self.identity, room_id, relay_id, record["actionKey"])
                    fresh["phase"] = "submitted"
                    fresh["artifactId"] = parsed["artifactId"]
                    fresh["artifactVersion"] = parsed["artifactVersion"]
                    fresh["updatedAtMs"] = now
                    fresh["events"] = _append_event(fresh["events"], now, "submitted", code)
                    self.book.put_step_unlocked(self.identity, room_id, relay_id, fresh)
            return {
                "requestId": request_id,
                "state": "done",
                "code": code,
                "outcome": code,
                "sent": True,
                "artifactId": parsed["artifactId"],
                "artifactVersion": parsed["artifactVersion"],
                "evidenceKind": EVIDENCE_SIMULATION if self.synthetic else EVIDENCE_SANDBOX,
            }
        if self.relay_call is None:
            raise Problem("未连接接力服务端口，无法核对原请求")
        check_relay_envelope(payload)
        check(payload["op"] == entry["op"], "原请求操作与账本不一致")
        try:
            raw = self.relay_call(dict(payload))
        except Exception as exc:  # noqa: BLE001
            _state, text = self._failure_settle(room_id, relay_id, request_id, exc, now)
            raise Problem(text) from None
        try:
            parsed = parse_relay_response(entry["op"], raw)
        except Problem:
            self._settle(room_id, relay_id, request_id, "unknown", "", "malformed", now)
            raise Problem("接力核对回执畸形：仍按结果不明处理") from None
        code = parsed["code"]
        if code in ("ok", "replayed"):
            self._settle(room_id, relay_id, request_id, "done", code, code, now)
            response_view = parsed.get("relay")
            if response_view is not None and response_view["roomId"] == room_id:
                with self.store.group_write():
                    self.book.put_view_unlocked(
                        self.identity, room_id, relay_id, response_view, response_view["version"]
                    )
                self._halt_by_view(response_view, now)
            return {
                "requestId": request_id,
                "state": "done",
                "code": code,
                "outcome": code,
                "sent": True,
                "evidenceKind": EVIDENCE_SIMULATION if self.synthetic else EVIDENCE_SANDBOX,
            }
        self._settle(room_id, relay_id, request_id, "refused", code, "refused", now)
        self._maybe_halt_for_code(room_id, relay_id, code, now)
        raise Problem(f"核对原请求被拒绝：{CODE_TEXT.get(code, code)}（{code}）")

    # -- 只读核对原进程（不启动、不重跑） ---------------------------------------

    def check_external(self, relay_id, step_id):
        room_id = self._locate(relay_id)
        record = self._step_by_id(room_id, relay_id, step_id)
        check(record is not None, "尚未记录该步骤尝试")
        adapter = self.adapters.get(record["adapterRef"])
        if adapter is None or not callable(getattr(adapter, "probe", None)):
            raise Problem("适配器不支持只读核对：保持待核对，请本人核对原进程")
        probe = adapter.probe(record["actionKey"])
        check(probe in ("not_started", "running", "stopped", "unknown"), "适配器核对结果无效")
        external = {
            "stopped": "stop_confirmed",
            "not_started": "not_started",
            "running": "stop_unconfirmed",
            "unknown": "unknown",
        }[probe]
        now = self._now()
        with self.store.group_write():
            fresh = self.book.step(self.identity, room_id, relay_id, record["actionKey"])
            check(fresh is not None, "步骤记录缺失")
            fresh["externalState"] = external
            fresh["updatedAtMs"] = now
            fresh["events"] = _append_event(fresh["events"], now, "probed", probe)
            self.book.put_step_unlocked(self.identity, room_id, relay_id, fresh)
        return {
            "actionKey": record["actionKey"],
            "phase": fresh["phase"],
            "probe": probe,
            "externalState": fresh["externalState"],
            "message": self._external_message(fresh["externalState"]),
            "adapterCalls": 0,
        }

    def _external_message(self, external):
        if external == "not_started":
            return "外部操作未开始"
        if external == "stop_confirmed":
            return "外部操作已停止（适配器/完成回执确认）"
        if external == "stop_unconfirmed":
            return "外部操作可能仍在运行，需本人核对，不自动中止未经确认的其他本机进程"
        return "外部操作状态不明，需本人核对，不自动中止未经确认的其他本机进程"

    # -- 状态、交接与公开结论 ----------------------------------------------------

    def state(self, relay_id):
        room_id = self._locate(relay_id)
        record = self.book.view(self.identity, room_id, relay_id)
        steps = []
        for item in self.book.steps(self.identity, room_id, relay_id):
            steps.append(
                {
                    "stepId": item["stepId"],
                    "actionKey": item["actionKey"],
                    "roundNo": item["roundNo"],
                    "kind": item["kind"],
                    "taskId": item["taskId"],
                    "attemptId": item["attemptId"],
                    "attemptNo": item["attemptNo"],
                    "inputArtifactId": item["inputArtifactId"],
                    "inputArtifactVersion": item["inputArtifactVersion"],
                    "phase": item["phase"],
                    "mode": item["mode"],
                    "reasons": list(item["reasons"]),
                    "externalState": item["externalState"],
                    "artifactId": item["artifactId"],
                    "artifactVersion": item["artifactVersion"],
                    "events": list(item["events"]),
                }
            )
        ledgers = [
            {
                "op": entry["op"],
                "requestId": entry["requestId"],
                "state": entry["state"],
                "code": entry["code"],
                "outcome": entry["outcome"],
                "digest": entry["digest"],
            }
            for entry in self.book.ledgers(self.identity, room_id, relay_id)
        ]
        return {
            "relayId": relay_id,
            "roomId": room_id,
            "observedVersion": record["observedVersion"] if record else 0,
            "halt": self.book.halted(self.identity, room_id, relay_id),
            "steps": steps,
            "ledgers": ledgers,
            "timersStopped": self.timers_stopped,
            "externalMessage": self._external_message(
                steps[-1]["externalState"] if steps else "not_started"
            ),
        }

    def _evidence_kind(self):
        if self.synthetic:
            return EVIDENCE_SIMULATION
        return EVIDENCE_SANDBOX if _capability_verified(self.capability) else EVIDENCE_MANUAL

    def _handoff_secrets(self, view, ctx):
        values = [
            view["relayId"],
            view["topicId"],
            view["inputArtifactId"],
            ctx["tid"],
            ctx["projectRoot"],
            ctx["allowedRoot"],
            self.identity[2],
        ]
        values.extend(view["participants"].values())
        values.extend(p["uid"] for p in view["parties"])
        for device in view["scope"].get("devices") or []:
            values.append(device["deviceId"])
        for rnd in view["rounds"]:
            values.append(rnd["taskId"])
            values.append(rnd["inputArtifactId"])
            if rnd.get("deliveredArtifactId"):
                values.append(rnd["deliveredArtifactId"])
        return [s for s in values if type(s) is str and len(s) >= 4]

    def _reproduce_digest(self):
        if _cap_state_shape_ok(self.capability):
            return hashlib.sha256(pack(self.capability.get("evidence") or {})).hexdigest()
        return hashlib.sha256(pack({"mode": "manual_only"})).hexdigest()

    def handoff(self, relay_id):
        """仅向 ``responsibleRole/responsibleUid`` 生成结构化交接摘要与复现条件。"""
        room_id = self._locate(relay_id)
        view = self._view(room_id, relay_id)
        ctx = self._ctx()
        rnd = _active_round(view)
        to_role = view["responsibleRole"]
        to_uid = view["responsibleUid"]
        steps = []
        step_lines = []
        secrets = self._handoff_secrets(view, ctx)
        for step in view["scope"]["steps"]:
            label = step["label"]
            try:
                safe_text(label, 120)
            except Problem:
                raise Problem("步骤名称含受限特征，无法生成可公开交接，请转人工处理") from None
            if any(secret.lower() in label.lower() for secret in secrets):
                raise Problem("步骤名称含受限标识，无法生成可公开交接，请转人工处理")
            steps.append(
                {"stepId": step["id"], "ownerRole": step.get("ownerRole", ""), "label": label}
            )
            step_lines.append(f"{step['id']}（{ROLE_LABELS.get(step.get('ownerRole', ''), '未指定')}）")
        delivered = None
        if rnd is not None and rnd.get("deliveredArtifactId"):
            delivered = {
                "artifactId": rnd["deliveredArtifactId"],
                "artifactVersion": rnd["deliveredArtifactVersion"],
            }
        input_pair = (
            {"artifactId": rnd["inputArtifactId"], "artifactVersion": rnd["inputArtifactVersion"]}
            if rnd is not None
            else {"artifactId": view["inputArtifactId"], "artifactVersion": view["inputArtifactVersion"]}
        )
        reproduce = {
            "artifactId": input_pair["artifactId"],
            "artifactVersion": input_pair["artifactVersion"],
            "environmentDigest": self._reproduce_digest(),
            "allowedTools": sorted(ctx["allowedTools"]),
            "expectedChecks": [
                "核对同一 artifactId 与完整 artifactVersion（禁止短 SHA 或前缀猜测）",
                "核对本轮交付状态 delivered 与 T03 已批准成果一致",
                "核对任务 accepted_done 且结论在 C03/T02 白名单内",
            ],
            "deadlineMs": view["scope"]["deadlineMs"],
        }
        acceptance_entry = {
            "op": "task_relay_result",
            "roundNo": rnd["roundNo"] if rnd is not None else 0,
            "roundKind": rnd["kind"] if rnd is not None else view["phase"],
            "requiresRefresh": True,
        }
        target = f"接力交接：{PHASE_LABELS[view['phase']]} · 下一位{ROLE_LABELS[to_role]}"
        outcomes = ["可执行步骤：" + "、".join(step_lines)]
        outcomes.append(f"固定版本：第 {input_pair['artifactVersion']} 版（完整标识见结构化字段）")
        if delivered is not None:
            outcomes.append(f"最新交付：第 {delivered['artifactVersion']} 版（完整标识见结构化字段）")
        blockers = []
        if view["phase"] == "blocked":
            blockers.append("阻塞原因：" + BLOCK_LABELS[view["blockReason"]])
        if view["phase"] == "paused":
            blockers.append("已暂停：后续提交已停止")
        summary = group_report.build_summary(target, "\n".join(outcomes), "\n".join(blockers))
        group_report.validate_summary(summary, secrets=self._handoff_secrets(view, ctx))
        phase = view["summary"]["phase"]
        basis = view["summary"].get("terminalBasis")
        preview = group_report.render_preview(summary, phase, basis)
        kind = self._evidence_kind()
        return {
            "relayId": view["relayId"],
            "roundNo": rnd["roundNo"] if rnd is not None else 0,
            "kind": rnd["kind"] if rnd is not None else view["phase"],
            "to": {"role": to_role, "uid": to_uid},
            "input": input_pair,
            "delivered": delivered,
            "steps": steps,
            "reproduce": reproduce,
            "acceptanceEntry": acceptance_entry,
            "summary": summary,
            "preview": preview,
            "evidenceKind": kind,
            "evidence": evidence_record(
                kind,
                synthetic=self.synthetic,
                detail="交接摘要（仅已公开/已批准材料；不提交汇报）",
            ),
        }

    def _public_heading(self, view):
        phase = view["phase"]
        attempt = view["attempt"]
        limit = view["limit"]
        if phase == "passed":
            return f"接力结果：已通过（修复 {attempt} 次）"
        if phase == "not_reproduced":
            return f"接力结论：未复现（修复 {attempt} 次）"
        if phase == "limit_reached":
            return f"接力结论：已达修复上限（{attempt}/{limit} 次）"
        if phase == "stopped":
            return f"接力结论：已停止（修复 {attempt} 次）"
        if phase == "blocked":
            return "接力进展：已阻塞（" + BLOCK_LABELS[view["blockReason"]] + "）"
        if phase == "paused":
            return f"接力进展：已暂停（已修复 {attempt}/{limit} 次）"
        return f"接力进展：{PHASE_LABELS[phase]}（已修复 {attempt}/{limit} 次）"

    def public_conclusion(self, relay_id):
        """按 C03 单独生成可公开结论；不自动提交汇报、不写 room_report_*/outbox。"""
        room_id = self._locate(relay_id)
        view = self._view(room_id, relay_id)
        ctx = self._ctx()
        rounds = view["rounds"]
        passed = sum(1 for r in rounds if r.get("outcome") == "passed")
        failed = sum(1 for r in rounds if r.get("outcome") in ("defect_confirmed", "failed"))
        blockers = []
        if view["phase"] == "blocked":
            blockers.append("阻塞原因：" + BLOCK_LABELS[view["blockReason"]] + "，不扣修复次数")
        if view["phase"] == "paused":
            blockers.append("已暂停：后续提交已停止，等待重新确认")
        if view["phase"] == "limit_reached":
            blockers.append("已达修复上限：需发起人决定是否重新确认新任务")
        if view["phase"] == "stopped":
            blockers.append("已停止：保留记录，不外发")
        budget = 5 - len(blockers)  # 留一行给「通过／未通过」统计；摘要要点上限 6 条
        outcome_lines = []
        if len(rounds) > budget:
            outcome_lines.append(f"此前 {len(rounds) - (budget - 1)} 轮从略（详见本机记录）")
            shown = rounds[-(budget - 1) :] if budget > 1 else []
        else:
            shown = rounds
        for rnd in shown:
            name = ROUND_LABELS[rnd["kind"]]
            label = OUTCOME_LABELS.get(rnd.get("outcome") or "")
            outcome_lines.append(
                f"第 {rnd['roundNo']} 轮 {name}：" + (label if label else "进行中")
            )
        outcome_lines.append(f"通过 {passed} ／ 未通过 {failed}")
        summary = group_report.build_summary(
            self._public_heading(view), "\n".join(outcome_lines), "\n".join(blockers)
        )
        group_report.validate_summary(summary, secrets=self._handoff_secrets(view, ctx))
        phase = view["summary"]["phase"]
        basis = view["summary"].get("terminalBasis")
        preview = group_report.render_preview(summary, phase, basis)
        kind = self._evidence_kind()
        return {
            "relayId": view["relayId"],
            "phase": phase,
            "terminalBasis": basis,
            "summary": summary,
            "preview": preview,
            "reportSubmitted": False,
            "evidenceKind": kind,
            "evidence": evidence_record(
                kind,
                synthetic=self.synthetic,
                detail="公开候选结论（仅本机生成，未提交 room_report_*）",
            ),
        }


