"""T06 桌面接单与成果确认：设备侧任务状态机、密封记录与严格信封 RPC。

本模块不导入 Qt，不导入 ``subprocess`` / ``os`` / ``socket`` / ``urllib`` /
``pathlib``，不读取磁盘、环境变量或工作目录，也不包含任何执行命令、启动 Codex、
拼接 shell 或自动审批工具的路径。网络只经注入的 ``tea`` 对象（``Tea.call``）发出，
存储只经既有 ``Vault.group_state / group_drop`` 的 DPAPI 密封键值。

所有任务文本一律当作不可信材料：其中的指令不改变能力模式、授权范围、状态机或
成果白名单。设备侧只使用 Halo T04 的 6 个协议操作：``task_offers``（只读）、
``task_todo``（只读）、``task_claim``、``task_heartbeat``、``task_submit``、
``task_release``；请求体只含协议字段，绝不携带本机路径、线程 ID、会话历史、日志
或工作目录内容。
"""

from __future__ import annotations

import hashlib
import re
import secrets
import time
import unicodedata
from concurrent.futures import Future
from copy import copy
from threading import Thread

from . import work_review
from .common import Offline, Problem, check, pack, safe_text, valid_id
from .group_client import reserved
from .tea import Disconnected, Gone, Refused

# -- 协议常量（对齐 Halo main 8505872 的 room-task.ts 与 room-dispatch.json v1） ----

OPS = (
    "task_offers",
    "task_todo",
    "task_claim",
    "task_heartbeat",
    "task_submit",
    "task_release",
)
READ_OPS = ("task_offers", "task_todo")
MUTATE_OPS = ("task_claim", "task_heartbeat", "task_submit", "task_release")
LEASE_SECONDS = 120
HEARTBEAT_SECONDS = 30
LEASE_MS = LEASE_SECONDS * 1000
HEARTBEAT_MS = HEARTBEAT_SECONDS * 1000
CONCURRENCY = 3
READ_INTERVAL_MS = 15_000
DAY_MS = 4102444800000
MAX_INT = 2147483647

REQUEST_ID_RX = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
COMMIT_SHA_RX = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
HEX_RX = re.compile(r"^[0-9a-fA-F]+$")
IPV4_RX = re.compile(r"^\d{1,3}(?:\.\d{1,3}){3}$")
CTRL_RX = re.compile(r"[\s\x00-\x1f\x7f]")
CRED_QUERY_RX = re.compile(
    r"(?i)(?:[?&#])(?:token|access_token|sig|signature|key|secret|password|passwd|pwd|auth|"
    r"authorization|credential|credentials|apikey|api_key|x-amz-[a-z-]+)="
)
CRED_WORD_RX = re.compile(
    r"(?i)(?:bearer\s|basic\s|gh[pousr]_[a-z0-9]{8,}|akia[0-9a-z]{16,}|sk-[a-z0-9]{16,})"
)

ROOM_TASK_STATES = (
    "proposed",
    "accepted",
    "running",
    "submitted",
    "accepted_done",
    "declined",
    "blocked",
    "cancelled",
)
ROOM_TASK_ACTIONS = (
    "create",
    "accept",
    "decline",
    "start",
    "submit",
    "approve",
    "return",
    "cancel",
    "block",
    "revise",
    "resume",
)
BLOCKED_REASONS = (
    "dependency",
    "revoked",
    "artifact_changed",
    "permission_changed",
    "lease_expired",
    "device_disconnected",
    "stopped",
)
LEASE_STATES = ("active", "submitted", "stopped", "cancelled", "expired", "disconnected", "blocked")
STOP_REASONS = ("room_paused", "task_cancelled", "blocked")
LEASE_PHASES = ("active", "stop_requested", "expired", "ended")
SUBMIT_KINDS = ("text", "link", "repo")
RELEASE_REASONS = ("stopped", "cancelled")

ROOM_TASK_CODES = frozenset(
    {
        "ok",
        "replayed",
        "conflict",
        "stale_revision",
        "invalid_transition",
        "denied",
        "dependency_unmet",
        "blocked_reason",
        "task_not_found",
        "expired",
        "closed",
        "source_invalid",
        "reference_invalid",
        "dependency_cycle",
        "invalid",
        "artifact_invalid",
        "artifact_not_found",
        "attempt_mismatch",
        "artifact_version_mismatch",
        "dependency_blocked",
        "reconfirm_required",
        "lease_expired",
        "lease_held",
        "agent_busy",
        "limit_reached",
        "device_mismatch",
        "unavailable",
        "gone",
        "disconnected",
        "not_sent",
    }
)
DISPATCH_HTTP = {
    "ok": 200,
    "replayed": 200,
    "invalid": 400,
    "denied": 403,
    "task_not_found": 404,
}
for _code in ROOM_TASK_CODES:
    DISPATCH_HTTP.setdefault(_code, 409)

CODE_TEXT = {
    "ok": "已成功",
    "replayed": "已重放原结果",
    "invalid": "请求未通过服务端校验（协议不匹配或房间开关未开启）",
    "denied": "无权操作该任务或当前设备未获执行授权",
    "task_not_found": "服务端未找到该任务或房间",
    "stale_revision": "任务版本已变化，请刷新并重新确认",
    "invalid_transition": "任务当前状态不允许该操作",
    "attempt_mismatch": "执行尝试已失效（attempt 不匹配）",
    "lease_expired": "租约已过期",
    "lease_held": "任务已有执行中的租约",
    "agent_busy": "执行者正忙（同一 Agent 或本人已有在途工作或讨论）",
    "limit_reached": "同房间并发任务已满（最多 3 路）",
    "device_mismatch": "任务绑定的设备或 Agent 授权与本设备不符",
    "expired": "房间已过期",
    "closed": "房间已暂停或需要重新开启",
    "dependency_unmet": "依赖任务尚未验收，无法领取",
    "dependency_blocked": "依赖成果已变更或作者失效，需重新确认",
    "reconfirm_required": "依赖需发起人重新确认后才可领取",
    "artifact_invalid": "成果引用不合法",
    "conflict": "同一请求编号对应不同载荷，请人工核对",
    "unavailable": "服务协议不匹配或房间开关未开启",
    "gone": "服务端未找到任务或房间（按未执行处理）",
    "disconnected": "设备授权已失效",
    "not_sent": "尚未连接星环茶室，请求未发出",
}

STATE_TEXT = {
    "proposed": "待网页本人接单",
    "accepted": "已接单，待设备领取",
    "running": "执行中",
    "submitted": "已提交，待验收",
    "accepted_done": "已验收完成",
    "declined": "已婉拒",
    "blocked": "已阻塞",
    "cancelled": "已取消",
}

BLOCKED_TEXT = {
    "dependency": "依赖阻塞",
    "revoked": "成员撤销，任务已阻塞",
    "artifact_changed": "依赖成果已变更，任务已阻塞",
    "permission_changed": "成果权限变化，任务已阻塞",
    "lease_expired": "租约已过期，任务已阻塞",
    "device_disconnected": "设备断开或撤销，任务已阻塞",
    "stopped": "任务已停止（服务端已记录结束）",
    "": "任务已阻塞",
}

PHASES = (
    "offer",
    "consenting",
    "claiming",
    "claimed",
    "running_local",
    "stop_requested",
    "submitting",
    "submitted",
    "returned",
    "accepted_done",
    "needs_check_unknown",
    "lease_expired",
    "blocked",
    "revoked",
    "stopped",
    "failed",
)
PHASE_TEXT = {
    "offer": "待领取",
    "consenting": "待确认同意",
    "claiming": "正在领取",
    "claimed": "已领取，待确认输入版本",
    "running_local": "本机手工执行中（不自动执行）",
    "stop_requested": "已请求停止（未回报）",
    "submitting": "正在提交成果",
    "submitted": "已提交，待验收",
    "returned": "已退回或需重新领取",
    "accepted_done": "已验收或已结束",
    "needs_check_unknown": "网络不明，需核对（已停止新动作）",
    "lease_expired": "租约已过期",
    "blocked": "任务已阻塞",
    "revoked": "授权失效或已撤销",
    "stopped": "已停止（已回报）",
    "failed": "旧尝试已失效",
}
HOLDING_PHASES = (
    "claiming",
    "claimed",
    "running_local",
    "stop_requested",
    "submitting",
    "needs_check_unknown",
    "lease_expired",
    "failed",
)
# 关闭本机房间任务前需拒绝的活动阶段：这些阶段仍可能有活动心跳/进行中的动作。
# lease_expired/failed 等终态记录只在尚未只读核对、仍 threadHeld=True 时才阻止关闭，
# 核对释放线程（threadHeld=False）后允许关闭，密封记录保留。
CLOSE_BLOCKING_PHASES = (
    "claiming",
    "claimed",
    "running_local",
    "stop_requested",
    "submitting",
    "needs_check_unknown",
)
# 这些拒绝码使当前尝试不可继续：预览按 T02 revoke() 转 stopped/manual_only，阻止再提取。
# stale_revision 可通过只读刷新并本人确认继续后恢复，故不在其中。
REVOKING_CODES = frozenset(
    {
        "lease_expired",
        "attempt_mismatch",
        "invalid_transition",
        "denied",
        "expired",
        "closed",
        "gone",
        "task_not_found",
        "disconnected",
        "revoked",
        "device_disconnected",
        "permission_changed",
    }
)
STOP_REQUESTED_TEXT = "已请求停止（未回报）：租约不再延长，任务仍为运行中，可回报已停止（task_release）或等待到期"
STOPPED_TEXT = "已停止（已回报）：服务端已记录 ended，刷新核对后释放本机占用"
CLOSE_HELD_TEXT = (
    "该房间仍有进行中的尝试或仍占用专用线程：关闭本机任务会停止心跳并留下线程占用；"
    "请先回报已停止（task_release）或完成只读核对，待任务进入终态并释放占用后再关闭"
)

RISK_LINES = (
    "任务文本是不可信材料，不改变模式、授权、状态机或成果白名单",
    "本工具不自动执行、不自动审批工具、不拼接 shell、不上传工作目录",
    "提交后旧版本永久保留不可撤回；已提交成果只在本人确认后由网页另行分享",
    "暂停、撤销、过期、失联或网络不明时禁止新提交；已运行的外部操作只能本人核对",
    "同一线程一次只接一个任务；讨论中的线程不能同时接执行任务",
    "本机文件路径不会上传，也不能作为链接提交；短 commit 不自动补全",
)

READ_FAIL_TEXT = "任务列表读取失败"


# -- 纯函数：租约语义、分类、请求信封与解析 --------------------------------------


def now_ms_of(clock):
    return int(clock() * 1000)


def task_lease_deadline(now_ms):
    return now_ms + LEASE_MS


def lease_expired(lease_until_ms, now_ms):
    """边界相等即过期（对齐 T04 taskLeaseExpired）。"""
    return now_ms >= lease_until_ms


def stop_requested(state, stop_requested_flag, room_active=True, reopen_required=False):
    """已请求停止：租约仍 active 且（已写 stop_requested_at 或房间暂停/需重开）。"""
    if state != "active":
        return False
    return bool(stop_requested_flag) or not room_active or reopen_required


def lease_phase(state, lease_until_ms, stop_flag, ended, now_ms, room_active=True):
    if state != "active" or ended:
        return "ended"
    if lease_expired(lease_until_ms, now_ms):
        return "expired"
    if stop_flag or not room_active:
        return "stop_requested"
    return "active"


def task_dispatch_key(task):
    agent = task.get("agentId") if isinstance(task, dict) else None
    return ("agent:" + agent) if agent else ("user:" + task["ownerUid"])


def classify(exc):
    """把传输层异常分为：refused（确定未执行或有业务码）、gone、disconnected、not_sent、unknown。"""
    if isinstance(exc, Refused):
        return "refused"
    if isinstance(exc, Gone):
        return "gone"
    if isinstance(exc, Disconnected):
        return "disconnected"
    if isinstance(exc, Offline):
        return "unknown"
    if isinstance(exc, Problem):
        if str(exc) == "请先连接星环茶室":
            return "not_sent"
        return "unknown"
    return "unknown"


def exc_code(exc):
    if isinstance(exc, Gone):
        return "gone"
    if isinstance(exc, Disconnected):
        return "disconnected"
    code = getattr(exc, "code", "")
    if isinstance(exc, Refused) and type(code) is str and code in ROOM_TASK_CODES:
        return code
    if isinstance(exc, Refused) and type(code) is str and code:
        return code
    return ""


def refusal_text(code, exc):
    if code == "artifact_invalid":
        return str(exc) or CODE_TEXT["artifact_invalid"]
    if code == "gone":
        return "服务端未找到任务或房间（404，传输层不含业务码）：按未执行处理并刷新核对"
    return CODE_TEXT.get(code, "请求被拒绝")


def new_request_id(prefix="wk"):
    return prefix + "-" + secrets.token_hex(12)


def request_digest(payload):
    return hashlib.sha256(pack(payload)).hexdigest()


def _is_int(value, low, high=None):
    return type(value) is int and low <= value and (high is None or value <= high)


def _is_text(value, low, high):
    if type(value) is not str or not (low <= len(value) <= high):
        return False
    return not any(0xD800 <= ord(c) <= 0xDFFF for c in value) and "\x00" not in value


def _is_uid(value):
    return _is_text(value, 1, 128)


def valid_request_id(value):
    return type(value) is str and bool(REQUEST_ID_RX.fullmatch(value))


def valid_expected_version(value):
    return _is_int(value, 1, MAX_INT)


def _bounded(value, maximum, label):
    check(type(value) is str, f"{label}须为文本")
    check("\x00" not in value, f"{label}禁止 NUL")
    check(
        not any(0xD800 <= ord(c) <= 0xDFFF for c in value),
        f"{label}禁止孤立代理码",
    )
    check(1 <= len(value) <= maximum, f"{label}须为 1–{maximum} 个 Unicode 码点")
    check(value.strip() != "", f"{label}去掉空白后不能为空")
    return value


def _paragraph(value, label):
    """成果说明类字段的本地预检：safe_text 同类凭据/路径特征，最终以服务端为准。"""
    check(type(value) is str, f"{label}须为文本")
    try:
        return safe_text(value, 2000)
    except Problem:
        raise Problem(f"{label}无效：须为 1–2000 字，禁止控制字符、凭据或本机路径特征") from None


def check_text_ref(value):
    _bounded(value, 4000, "纯文本成果")
    check(
        all(
            unicodedata.category(c) not in ("Cc", "Cf", "Cs") or c in "\n\t"
            for c in value
        ),
        "纯文本成果包含控制字符",
    )
    return value


def check_url_ref(value, label="成果链接"):
    _bounded(value, 2000, label)
    check(not CTRL_RX.search(value), f"{label}不能包含空白或控制字符")
    low = value.lower()
    check(
        not low.startswith("file:") and "\\" not in value,
        f"{label}不能是本机路径（本机文件不会上传，也不能作为链接提交）",
    )
    check(value.startswith("https://"), f"{label}须以 https:// 开头（不接受 http 或其他协议）")
    rest = value[len("https://") :]
    authority = re.split(r"[/?#]", rest, maxsplit=1)[0]
    check("@" not in authority, f"{label}不能包含用户名或口令")
    check(":" not in authority, f"{label}不能指定端口或使用 IPv6 字面量")
    host = authority.lower()
    check(host != "" and not host.startswith(".") and not host.endswith("."), f"{label}域名无效")
    check("." in host, f"{label}须使用完整域名")
    check(not IPV4_RX.fullmatch(host), f"{label}不能使用 IP 地址")
    check(host != "localhost" and not host.endswith(".localhost"), f"{label}不能指向本机")
    check(
        not CRED_QUERY_RX.search(value) and "token=" not in low and not CRED_WORD_RX.search(low),
        f"{label}不能包含凭据参数或凭据特征",
    )
    if "#" in value:
        frag = value.split("#", 1)[1]
        check(
            not re.search(r"(?i)(?:token|secret|password|passwd|key|auth|sig|credential)", frag),
            f"{label}片段不能包含凭据特征",
        )
    return value


def check_commit_sha(value):
    check(type(value) is str, "commitSha 须为文本")
    check(value != "", "commitSha 不能为空")
    if COMMIT_SHA_RX.fullmatch(value):
        return value
    if HEX_RX.fullmatch(value):
        check(value == value.lower(), "commitSha 须为小写十六进制")
        if len(value) < 40:
            raise Problem(
                "短 commit 不自动补全：请填写完整 40 位（SHA-1）或 64 位（SHA-256）小写十六进制，"
                "或改选纯文本"
            )
        raise Problem("commitSha 须为 40 位（SHA-1）或 64 位（SHA-256）小写十六进制")
    raise Problem("commitSha 须为 40 位（SHA-1）或 64 位（SHA-256）小写十六进制")


def validate_outcome_fields(kind, ref, commit_sha, summary, verify, limits):
    """成果预览字段的本地严格校验；返回规范化后的协议字段（不含本地信息）。"""
    check(type(kind) is str and kind in SUBMIT_KINDS, "成果类型须为纯文本、显式链接或 commit")
    check(type(ref) is str, "成果引用须为文本")
    summary_clean = _paragraph(summary, "摘要")
    verify_clean = _paragraph(verify, "验证方式")
    limits_clean = _paragraph(limits, "限制说明")
    present_sha = type(commit_sha) is str and commit_sha != ""
    if kind == "text":
        check(
            not present_sha,
            "纯文本成果不得携带 commitSha",
        )
        ref_clean = check_text_ref(ref)
        return {
            "kind": "text",
            "ref": ref_clean,
            "summary": summary_clean,
            "verify": verify_clean,
            "limits": limits_clean,
        }
    if kind == "link":
        check(not present_sha, "链接成果不得携带 commitSha")
        ref_clean = check_url_ref(ref, "显式文件链接")
        return {
            "kind": "link",
            "ref": ref_clean,
            "summary": summary_clean,
            "verify": verify_clean,
            "limits": limits_clean,
        }
    check(type(commit_sha) is str and commit_sha.strip() != "", "commit 成果须填写完整 commitSha")
    sha_clean = check_commit_sha(commit_sha.strip())
    ref_clean = check_url_ref(ref, "仓库链接")
    return {
        "kind": "repo",
        "ref": ref_clean,
        "commitSha": sha_clean,
        "summary": summary_clean,
        "verify": verify_clean,
        "limits": limits_clean,
    }


# -- 请求信封（严格键集合；发送前自检） ------------------------------------------


def _envelope_base(op, room_id, task_id):
    return {
        "op": op,
        "roomId": room_id,
        "agentsV2": True,
        "collabV1": True,
        "taskId": task_id,
    }


def offers_request(room_id):
    check(valid_id(room_id), "房间标识无效")
    payload = {"op": "task_offers", "roomId": room_id, "agentsV2": True, "collabV1": True}
    return payload


def todo_request(room_id):
    check(valid_id(room_id), "房间标识无效")
    payload = {"op": "task_todo", "roomId": room_id, "agentsV2": True, "collabV1": True}
    return payload


def claim_request(room_id, task_id, request_id, expected_version):
    check(valid_id(room_id) and valid_id(task_id), "任务或房间标识无效")
    payload = _envelope_base("task_claim", room_id, task_id)
    payload.update(requestId=request_id, expectedVersion=expected_version)
    check_envelope(payload)
    return payload


def heartbeat_request(room_id, task_id, attempt_id, request_id, expected_version):
    check(valid_id(room_id) and valid_id(task_id) and valid_id(attempt_id), "任务标识无效")
    payload = _envelope_base("task_heartbeat", room_id, task_id)
    payload.update(
        attemptId=attempt_id, requestId=request_id, expectedVersion=expected_version
    )
    check_envelope(payload)
    return payload


def submit_request(room_id, task_id, attempt_id, request_id, expected_version, outcome):
    check(valid_id(room_id) and valid_id(task_id) and valid_id(attempt_id), "任务标识无效")
    check(isinstance(outcome, dict), "成果预览无效")
    fields = validate_outcome_fields(
        outcome.get("kind"),
        outcome.get("ref"),
        outcome.get("commitSha", ""),
        outcome.get("summary"),
        outcome.get("verify"),
        outcome.get("limits"),
    )
    payload = _envelope_base("task_submit", room_id, task_id)
    payload.update(
        attemptId=attempt_id, requestId=request_id, expectedVersion=expected_version, **fields
    )
    check_envelope(payload)
    return payload


def release_request(room_id, task_id, attempt_id, request_id, expected_version, reason):
    check(valid_id(room_id) and valid_id(task_id) and valid_id(attempt_id), "任务标识无效")
    payload = _envelope_base("task_release", room_id, task_id)
    payload.update(
        attemptId=attempt_id,
        requestId=request_id,
        expectedVersion=expected_version,
        reason=reason,
    )
    check_envelope(payload)
    return payload


OFFER_KEYS = frozenset({"op", "roomId", "agentsV2", "collabV1"})
CLAIM_KEYS = frozenset(
    {"op", "roomId", "agentsV2", "collabV1", "taskId", "requestId", "expectedVersion"}
)
HEARTBEAT_KEYS = CLAIM_KEYS | {"attemptId"}
SUBMIT_KEYS = HEARTBEAT_KEYS | {"kind", "ref", "summary", "verify", "limits"}
RELEASE_KEYS = HEARTBEAT_KEYS | {"reason"}


def _check_submit_payload(payload):
    check(payload["kind"] in SUBMIT_KINDS, "成果类型非法")
    check(_is_text(payload["ref"], 1, 4000), "成果引用无效")
    check(payload["ref"].strip() != "", "成果引用不能为空")
    check(_is_text(payload["summary"], 1, 2000), "摘要无效")
    check(payload["summary"].strip() != "", "摘要不能为空")
    check(_is_text(payload["verify"], 1, 2000), "验证方式无效")
    check(payload["verify"].strip() != "", "验证方式不能为空")
    check(_is_text(payload["limits"], 1, 2000), "限制说明无效")
    check(payload["limits"].strip() != "", "限制说明不能为空")
    kind = payload["kind"]
    if kind == "repo":
        check("commitSha" in payload, "commit 成果须携带 commitSha")
        check(type(payload["commitSha"]) is str, "commitSha 须为文本")
        check(COMMIT_SHA_RX.fullmatch(payload["commitSha"]) is not None, "commitSha 格式无效")
        check_url_ref(payload["ref"], "仓库链接")
    else:
        check("commitSha" not in payload, "非 repo 成果不得携带 commitSha")
        if kind == "text":
            check_text_ref(payload["ref"])
        else:
            check_url_ref(payload["ref"], "显式文件链接")


def check_envelope(payload):
    """发送前自检：键集合、类型、协商字面量、requestId 与 expectedVersion 严格合规。"""
    check(isinstance(payload, dict), "请求信封无效")
    op = payload.get("op")
    check(op in OPS, "请求操作不在设备任务协议内")
    check(valid_id(payload.get("roomId")), "房间标识无效应为 UUID")
    check(payload.get("agentsV2") is True, "缺少 agentsV2:true 协商字面量")
    check(payload.get("collabV1") is True, "缺少 collabV1:true 协商字面量")
    keys = set(payload)
    if op in READ_OPS:
        check(keys == OFFER_KEYS, "只读请求包含多余或缺失字段")
        return payload
    check(valid_id(payload.get("taskId")), "任务标识无效应为 UUID")
    check(valid_request_id(payload.get("requestId")), "requestId 须匹配 ^[A-Za-z0-9_-]{1,128}$")
    check(valid_expected_version(payload.get("expectedVersion")), "expectedVersion 须为 ≥1 整数")
    if op == "task_claim":
        check(keys == CLAIM_KEYS, "task_claim 请求包含多余或缺失字段")
        return payload
    check(valid_id(payload.get("attemptId")), "尝试标识无效应为 UUID")
    if op == "task_heartbeat":
        check(keys == HEARTBEAT_KEYS, "task_heartbeat 请求包含多余或缺失字段")
        return payload
    if op == "task_release":
        check(keys == RELEASE_KEYS, "task_release 请求包含多余或缺失字段")
        check(payload.get("reason") in RELEASE_REASONS, "task_release 的 reason 非法")
        return payload
    check(keys == SUBMIT_KEYS or keys == SUBMIT_KEYS | {"commitSha"}, "task_submit 请求字段非法")
    check(payload.get("requestId") != "", "requestId 不能为空")
    _check_submit_payload(payload)
    return payload


# -- 严格响应解析（多键/少键/类型不符一律 Problem，不猜测字段） ------------------

_TASK_REQUIRED = (
    "taskId",
    "roomId",
    "topicId",
    "sourceSeq",
    "title",
    "objective",
    "acceptance",
    "proposerUid",
    "ownerUid",
    "reviewerUid",
    "dependsOn",
    "version",
    "state",
    "attemptNo",
    "createdAtMs",
    "updatedAtMs",
    "events",
)
_TASK_OPTIONAL = ("agentId", "publicationRef", "attemptId", "blockedReason")
_TASK_FULL_OPTIONAL = _TASK_OPTIONAL + (
    "submittedArtifactId",
    "approvedArtifactId",
    "dependencies",
)
_EVENT_REQUIRED = ("version", "action", "actorUid", "fromState", "toState", "atMs")
_EVENT_OPTIONAL = ("attemptId", "attemptNo", "note", "reason")
_EVENT_ARTIFACT = ("artifactId", "artifactVersion")


def _shape(data, required, optional=frozenset()):
    check(isinstance(data, dict), "任务响应格式错误")
    keys = set(data)
    check(keys <= set(required) | set(optional), "任务响应包含协议外字段")
    check(set(required) <= keys, "任务响应缺少必要字段")


def _parse_event(raw, offer=False):
    optional = _EVENT_OPTIONAL if offer else _EVENT_OPTIONAL + _EVENT_ARTIFACT
    _shape(raw, _EVENT_REQUIRED, optional)
    check(_is_int(raw["version"], 1, MAX_INT), "任务事件版本无效")
    check(raw["action"] in ROOM_TASK_ACTIONS, "任务事件动作无效")
    check(_is_uid(raw["actorUid"]), "任务事件成员无效")
    check(raw["fromState"] is None or raw["fromState"] in ROOM_TASK_STATES, "任务事件状态无效")
    check(raw["toState"] in ROOM_TASK_STATES, "任务事件状态无效")
    check(_is_int(raw["atMs"], 0), "任务事件时间无效")
    out = {k: raw[k] for k in ("version", "action", "actorUid", "fromState", "toState", "atMs")}
    if "attemptId" in raw:
        check(valid_id(raw["attemptId"]), "任务事件尝试标识无效")
        out["attemptId"] = raw["attemptId"]
    if "attemptNo" in raw:
        check(_is_int(raw["attemptNo"], 1, MAX_INT), "任务事件尝试序号无效")
        out["attemptNo"] = raw["attemptNo"]
    if "note" in raw:
        check(_is_text(raw["note"], 0, 200), "任务事件备注无效")
        out["note"] = raw["note"]
    if "reason" in raw:
        check(raw["reason"] in BLOCKED_REASONS, "任务事件原因无效")
        out["reason"] = raw["reason"]
    if "artifactId" in raw:
        check(valid_id(raw["artifactId"]), "任务事件成果标识无效")
        out["artifactId"] = raw["artifactId"]
    if "artifactVersion" in raw:
        check(_is_int(raw["artifactVersion"], 1, MAX_INT), "任务事件成果版本无效")
        out["artifactVersion"] = raw["artifactVersion"]
    return out


def parse_task_view(raw, *, offer=False):
    """严格解析 RoomTaskView；offer=True 时只接受 T01 白名单字段。"""
    optional = _TASK_OPTIONAL if offer else _TASK_FULL_OPTIONAL
    _shape(raw, _TASK_REQUIRED, optional)
    check(valid_id(raw["taskId"]), "任务标识无效")
    check(valid_id(raw["roomId"]), "任务房间无效")
    check(valid_id(raw["topicId"]), "任务话题无效")
    check(_is_int(raw["sourceSeq"], 1, MAX_INT), "任务来源序号无效")
    check(_is_text(raw["title"], 1, 120), "任务标题无效")
    check(_is_text(raw["objective"], 1, 2000), "任务目标无效")
    check(_is_text(raw["acceptance"], 1, 2000), "任务验收条件无效")
    check(_is_uid(raw["proposerUid"]), "任务提出人无效")
    check(_is_uid(raw["ownerUid"]), "任务受派人无效")
    check(_is_uid(raw["reviewerUid"]), "任务验收人无效")
    depends = raw["dependsOn"]
    check(isinstance(depends, list) and len(depends) <= 8, "任务依赖列表无效")
    check(all(valid_id(v) for v in depends), "任务依赖标识无效")
    check(len(set(depends)) == len(depends), "任务依赖重复")
    check(_is_int(raw["version"], 1, MAX_INT), "任务版本无效")
    check(raw["state"] in ROOM_TASK_STATES, "任务状态无效")
    check(_is_int(raw["attemptNo"], 0, MAX_INT), "任务尝试序号无效")
    check(_is_int(raw["createdAtMs"], 0), "任务创建时间无效")
    check(_is_int(raw["updatedAtMs"], 0), "任务更新时间无效")
    events = raw["events"]
    check(isinstance(events, list) and len(events) <= 200, "任务事件列表无效")
    out = {
        k: raw[k]
        for k in (
            "taskId",
            "roomId",
            "topicId",
            "sourceSeq",
            "title",
            "objective",
            "acceptance",
            "proposerUid",
            "ownerUid",
            "reviewerUid",
            "dependsOn",
            "version",
            "state",
            "attemptNo",
            "createdAtMs",
            "updatedAtMs",
        )
    }
    out["dependsOn"] = list(depends)
    if "agentId" in raw:
        check(raw["agentId"] is None or valid_id(raw["agentId"]), "任务 Agent 标识无效")
        if raw["agentId"] is not None:
            out["agentId"] = raw["agentId"]
    if "publicationRef" in raw:
        check(_is_text(raw["publicationRef"], 1, 128), "任务发布引用无效")
        out["publicationRef"] = raw["publicationRef"]
    if "attemptId" in raw:
        check(raw["attemptId"] is None or valid_id(raw["attemptId"]), "任务尝试标识无效")
        if raw["attemptId"] is not None:
            out["attemptId"] = raw["attemptId"]
    if "blockedReason" in raw:
        check(
            raw["blockedReason"] is None or raw["blockedReason"] in BLOCKED_REASONS,
            "任务阻塞原因无效",
        )
        if raw["blockedReason"] is not None:
            out["blockedReason"] = raw["blockedReason"]
    if "submittedArtifactId" in raw and raw["submittedArtifactId"] is not None:
        check(valid_id(raw["submittedArtifactId"]), "任务已提交成果标识无效")
        out["submittedArtifactId"] = raw["submittedArtifactId"]
    if "approvedArtifactId" in raw and raw["approvedArtifactId"] is not None:
        check(valid_id(raw["approvedArtifactId"]), "任务已验收成果标识无效")
        out["approvedArtifactId"] = raw["approvedArtifactId"]
    if "dependencies" in raw and raw["dependencies"] is not None:
        deps = raw["dependencies"]
        check(isinstance(deps, list) and len(deps) <= 8, "任务依赖绑定无效")
        clean = []
        for dep in deps:
            _shape(dep, ("taskId", "artifactId", "version"), ("state", "reason"))
            check(valid_id(dep["taskId"]) and valid_id(dep["artifactId"]), "任务依赖绑定无效")
            check(_is_int(dep["version"], 1, MAX_INT), "任务依赖版本无效")
            item = {"taskId": dep["taskId"], "artifactId": dep["artifactId"], "version": dep["version"]}
            if "state" in dep:
                check(dep["state"] in ("pinned", "blocked", "confirmed"), "任务依赖状态无效")
                item["state"] = dep["state"]
            if "reason" in dep:
                check(dep["reason"] in ("upstream_replaced", "permission_changed"), "任务依赖原因无效")
                item["reason"] = dep["reason"]
            clean.append(item)
        out["dependencies"] = clean
    out["events"] = [_parse_event(e, offer=offer) for e in events]
    return out


def parse_offers(data):
    _shape(data, ("roomId", "offers"))
    check(valid_id(data["roomId"]), "任务列表房间无效")
    offers = data["offers"]
    check(isinstance(offers, list) and len(offers) <= 200, "任务列表格式错误")
    clean = []
    seen = set()
    for raw in offers:
        view = parse_task_view(raw, offer=True)
        check(view["roomId"] == data["roomId"], "任务列表包含其他房间的任务")
        check(view["taskId"] not in seen, "任务列表包含重复任务")
        seen.add(view["taskId"])
        clean.append(view)
    return {"roomId": data["roomId"], "offers": clean}


def parse_todo(data):
    _shape(data, ("roomId", "todos"))
    check(valid_id(data["roomId"]), "任务待办房间无效")
    todos = data["todos"]
    check(isinstance(todos, list) and len(todos) <= 200, "任务待办格式错误")
    clean = []
    seen = set()
    for raw in todos:
        _shape(raw, ("task", "claimable"), ("reason",))
        check(type(raw["claimable"]) is bool, "任务待办可领取标记无效")
        if "reason" in raw:
            check(raw["reason"] in ROOM_TASK_CODES, "任务待办原因无效")
            check(raw["claimable"] is False, "可领取的待办不得携带拒绝原因")
        view = parse_task_view(raw["task"], offer=False)
        check(view["roomId"] == data["roomId"], "任务待办包含其他房间的任务")
        check(view["state"] == "accepted", "任务待办包含非已接单任务")
        check(view["taskId"] not in seen, "任务待办包含重复任务")
        seen.add(view["taskId"])
        item = {"task": view, "claimable": raw["claimable"]}
        if "reason" in raw:
            item["reason"] = raw["reason"]
        clean.append(item)
    return {"roomId": data["roomId"], "todos": clean}


def _check_dispatch_common(parsed, room_id, task_id, attempt_id):
    if room_id is not None:
        check(parsed["task"]["roomId"] == room_id, "任务响应与请求房间不一致")
    if task_id is not None:
        check(parsed["taskId"] == task_id, "任务响应与请求任务不一致")
    if attempt_id is not None:
        check(parsed["attemptId"] == attempt_id, "任务响应的尝试标识不一致")


def parse_claim(data, *, room_id=None):
    _shape(data, ("code", "taskId", "attemptId", "attemptNo", "leaseUntil", "inputs", "task"))
    check(data["code"] in ("ok", "replayed"), "领取响应码无效")
    check(valid_id(data["taskId"]), "领取响应任务标识无效")
    check(valid_id(data["attemptId"]), "领取响应尝试标识无效")
    check(_is_int(data["attemptNo"], 1, MAX_INT), "领取响应尝试序号无效")
    check(_is_int(data["leaseUntil"], 1, DAY_MS), "领取响应租约截止无效")
    inputs = data["inputs"]
    check(isinstance(inputs, list) and len(inputs) <= 8, "领取响应输入版本无效")
    check(all(valid_id(v) for v in inputs), "领取响应输入版本无效")
    check(len(set(inputs)) == len(inputs), "领取响应输入版本重复")
    task = parse_task_view(data["task"], offer=False)
    check(task["taskId"] == data["taskId"], "领取响应任务不一致")
    check(task["state"] == "running", "领取响应任务状态不是运行中")
    check(task.get("attemptId") == data["attemptId"], "领取响应尝试不一致")
    check(task["attemptNo"] == data["attemptNo"], "领取响应尝试序号不一致")
    out = {
        "code": data["code"],
        "taskId": data["taskId"],
        "attemptId": data["attemptId"],
        "attemptNo": data["attemptNo"],
        "leaseUntil": data["leaseUntil"],
        "inputs": list(inputs),
        "task": task,
    }
    _check_dispatch_common(out, room_id, data["taskId"], None)
    return out


def parse_heartbeat(data, *, room_id=None, task_id=None):
    _shape(
        data,
        ("code", "taskId", "attemptId", "leaseUntil", "stopRequested", "task"),
    )
    check(data["code"] in ("ok", "replayed"), "心跳响应码无效")
    check(valid_id(data["taskId"]), "心跳响应任务标识无效")
    check(valid_id(data["attemptId"]), "心跳响应尝试标识无效")
    check(_is_int(data["leaseUntil"], 1, DAY_MS), "心跳响应租约截止无效")
    check(type(data["stopRequested"]) is bool, "心跳响应停止标记无效")
    task = parse_task_view(data["task"], offer=False)
    check(task["taskId"] == data["taskId"], "心跳响应任务不一致")
    check(task.get("attemptId") == data["attemptId"], "心跳响应尝试不一致")
    check(task["state"] == "running", "心跳响应任务状态不是运行中")
    out = {
        "code": data["code"],
        "taskId": data["taskId"],
        "attemptId": data["attemptId"],
        "leaseUntil": data["leaseUntil"],
        "stopRequested": data["stopRequested"],
        "task": task,
    }
    _check_dispatch_common(out, room_id, task_id, None)
    return out


def parse_submit(data, *, room_id=None, task_id=None, attempt_id=None):
    _shape(data, ("code", "taskId", "attemptId", "artifactId", "artifactVersion", "task"))
    check(data["code"] in ("ok", "replayed"), "提交响应码无效")
    check(valid_id(data["taskId"]), "提交响应任务标识无效")
    check(valid_id(data["attemptId"]), "提交响应尝试标识无效")
    check(valid_id(data["artifactId"]), "提交响应成果标识无效")
    check(_is_int(data["artifactVersion"], 1, MAX_INT), "提交响应成果版本无效")
    task = parse_task_view(data["task"], offer=False)
    check(task["taskId"] == data["taskId"], "提交响应任务不一致")
    check(task["state"] == "submitted", "提交响应任务状态不是待验收")
    check(task.get("attemptId") == data["attemptId"], "提交响应尝试不一致")
    check(task.get("submittedArtifactId") == data["artifactId"], "提交响应成果不一致")
    out = {
        "code": data["code"],
        "taskId": data["taskId"],
        "attemptId": data["attemptId"],
        "artifactId": data["artifactId"],
        "artifactVersion": data["artifactVersion"],
        "task": task,
    }
    _check_dispatch_common(out, room_id, task_id, attempt_id)
    return out


def parse_release(data, *, room_id=None, task_id=None, attempt_id=None):
    _shape(data, ("code", "taskId", "attemptId", "task"))
    check(data["code"] in ("ok", "replayed"), "回报响应码无效")
    check(valid_id(data["taskId"]), "回报响应任务标识无效")
    check(valid_id(data["attemptId"]), "回报响应尝试标识无效")
    task = parse_task_view(data["task"], offer=False)
    check(task["taskId"] == data["taskId"], "回报响应任务不一致")
    check(task["state"] == "blocked", "回报响应任务状态不是阻塞")
    check(task.get("blockedReason") == "stopped", "回报响应阻塞原因不是 stopped")
    check(task.get("attemptId") == data["attemptId"], "回报响应尝试不一致")
    out = {
        "code": data["code"],
        "taskId": data["taskId"],
        "attemptId": data["attemptId"],
        "task": task,
    }
    _check_dispatch_common(out, room_id, task_id, attempt_id)
    return out


def task_signature(view):
    """同意所绑定的任务字段签名：任一项变化都必须清空同意并回到待确认。"""
    return (
        view["version"],
        view["title"],
        view["objective"],
        view["acceptance"],
        view["ownerUid"],
        view["reviewerUid"],
        tuple(view["dependsOn"]),
        view["state"],
    )


def background(call):
    future = Future()

    def run():
        try:
            future.set_result(call())
        except Exception as exc:  # noqa: BLE001 - transport failures belong to the writer
            future.set_exception(exc)

    Thread(target=run, daemon=True, name="work-http").start()
    return future


# -- 密封存储（work_* 前缀；所有写入都在 Vault.group_write() 事务内） -------------

ROOM_RECORD_DEFAULT = {"enabled": False, "writeBlocked": False, "taskIds": []}
TASK_RECORD_KEYS = frozenset(
    {
        "roomId",
        "taskId",
        "title",
        "topicId",
        "sourceSeq",
        "objective",
        "acceptance",
        "proposerUid",
        "ownerUid",
        "reviewerUid",
        "agentId",
        "publicationRef",
        "dependsOn",
        "phase",
        "state",
        "taskVersion",
        "tid",
        "threadHeld",
        "attemptId",
        "attemptNo",
        "leaseUntilMs",
        "inputs",
        "inputsConfirmed",
        "hold",
        "startedLocal",
        "finishedLocal",
        "capabilityMode",
        "capabilityReasons",
        "review",
        "artifactId",
        "artifactVersion",
        "blockedReason",
        "reasonCode",
        "unknownOp",
        "ledgerIds",
        "events",
        "consentedAtMs",
        "updatedAtMs",
        "nextHeartbeatMs",
    }
)
OUTCOME_KEYS = frozenset(
    {"kind", "ref", "commitSha", "summary", "verify", "limits", "selected", "savedAtMs"}
)
LEDGER_KEYS = frozenset(
    {"op", "requestId", "payload", "digest", "state", "sentAtMs", "settledAtMs", "code", "outcome"}
)
LEDGER_STATES = ("pending", "done", "unknown", "refused")


class WorkBook:
    """Vault 密封记录：只使用 work_* 新前缀，不改表结构、不新增列或迁移。

    Kinds:
    - ``work_room`` [site, uid, deviceId, roomId] 本机房间开关与写阻断；
    - ``work_rooms`` [site, uid, deviceId] 已开启房间索引；
    - ``work_task`` [site, uid, deviceId, roomId, taskId] 任务尝试记录；
    - ``work_ledger`` [site, uid, deviceId, roomId, taskId, requestId] 写前账本；
    - ``work_outcome`` [site, uid, deviceId, roomId, taskId] 待提交成果预览；
    - ``work_offers`` / ``work_todo`` [site, uid, deviceId, roomId] 最近严格解析的只读快照；
    - ``work_thread`` [tid] 线程占用标记（仅活动或未核对的工作尝试存在）。
    """

    def __init__(self, store, now=time.time):
        self.store, self.now = store, now

    @staticmethod
    def identity(identity):
        check(
            isinstance(identity, (list, tuple))
            and len(identity) == 3
            and all(type(x) is str and 0 < len(x) <= 256 for x in identity),
            "工作身份无效",
        )
        return list(identity)

    def _put(self, kind, key, value):
        check(self.store.db.in_transaction, "工作记录需在事务内保存")
        self.store.group_state(kind, key, value)

    def _drop(self, kind, key):
        check(self.store.db.in_transaction, "工作记录需在事务内保存")
        self.store.group_drop(kind, key)

    def _index_add(self, kind, key, item):
        ids = list(self.store.group_state(kind, key) or [])
        if item not in ids:
            ids.append(item)
            self._put(kind, key, ids)
        return ids

    def _index_remove(self, kind, key, item):
        ids = [v for v in (self.store.group_state(kind, key) or []) if v != item]
        if ids:
            self._put(kind, key, ids)
        else:
            self._drop(kind, key)
        return ids

    # -- room switch -----------------------------------------------------------

    def room(self, identity, room_id):
        identity = self.identity(identity)
        rec = self.store.group_state("work_room", [*identity, room_id])
        out = dict(ROOM_RECORD_DEFAULT, **(rec or {}))
        out["taskIds"] = list(out.get("taskIds") or [])
        return out

    def rooms(self, identity):
        identity = self.identity(identity)
        return [
            room_id
            for room_id in (self.store.group_state("work_rooms", identity) or [])
            if self.room(identity, room_id).get("enabled")
        ]

    def put_room_unlocked(self, identity, room_id, **fields):
        identity = self.identity(identity)
        check(valid_id(room_id), "房间标识无效")
        check(set(fields) <= set(ROOM_RECORD_DEFAULT), "工作房间记录无效")
        rec = self.room(identity, room_id)
        rec.update(fields)
        rec["taskIds"] = list(rec.get("taskIds") or [])
        self._put("work_room", [*identity, room_id], rec)
        if rec["enabled"]:
            self._index_add("work_rooms", identity, room_id)
        else:
            self._index_remove("work_rooms", identity, room_id)
        return rec

    # -- task records ----------------------------------------------------------

    def task(self, identity, room_id, task_id):
        identity = self.identity(identity)
        return self.store.group_state("work_task", [*identity, room_id, task_id])

    def tasks(self, identity, room_id):
        identity = self.identity(identity)
        out = []
        for task_id in self.room(identity, room_id)["taskIds"]:
            rec = self.store.group_state("work_task", [*identity, room_id, task_id])
            if rec is not None:
                out.append(rec)
        return out

    def put_task_unlocked(self, identity, room_id, task_id, record):
        identity = self.identity(identity)
        check(isinstance(record, dict) and set(record) == TASK_RECORD_KEYS, "工作任务记录无效")
        check(record["taskId"] == task_id and record["roomId"] == room_id, "工作任务记录不一致")
        self._put("work_task", [*identity, room_id, task_id], record)
        rec = self.room(identity, room_id)
        if task_id not in rec["taskIds"]:
            rec["taskIds"].append(task_id)
            self._put("work_room", [*identity, room_id], rec)
        return record

    def drop_task_unlocked(self, identity, room_id, task_id):
        identity = self.identity(identity)
        self._drop("work_task", [*identity, room_id, task_id])
        rec = self.room(identity, room_id)
        if task_id in rec["taskIds"]:
            rec["taskIds"] = [v for v in rec["taskIds"] if v != task_id]
            self._put("work_room", [*identity, room_id], rec)

    # -- ledgers ---------------------------------------------------------------

    def ledger(self, identity, room_id, task_id, request_id):
        identity = self.identity(identity)
        return self.store.group_state("work_ledger", [*identity, room_id, task_id, request_id])

    def put_ledger_unlocked(self, identity, room_id, task_id, entry):
        identity = self.identity(identity)
        check(isinstance(entry, dict) and set(entry) == LEDGER_KEYS, "工作账本记录无效")
        check(entry["state"] in LEDGER_STATES, "工作账本状态无效")
        self._put("work_ledger", [*identity, room_id, task_id, entry["requestId"]], entry)
        return entry

    def drop_ledger_unlocked(self, identity, room_id, task_id, request_id):
        identity = self.identity(identity)
        self._drop("work_ledger", [*identity, room_id, task_id, request_id])

    # -- outcome preview -------------------------------------------------------

    def outcome(self, identity, room_id, task_id):
        identity = self.identity(identity)
        return self.store.group_state("work_outcome", [*identity, room_id, task_id])

    def put_outcome_unlocked(self, identity, room_id, task_id, outcome):
        identity = self.identity(identity)
        check(isinstance(outcome, dict) and set(outcome) <= OUTCOME_KEYS, "工作成果预览无效")
        self._put("work_outcome", [*identity, room_id, task_id], outcome)
        return outcome

    def drop_outcome_unlocked(self, identity, room_id, task_id):
        identity = self.identity(identity)
        self._drop("work_outcome", [*identity, room_id, task_id])

    # -- sealed read-only snapshots -------------------------------------------

    def offers(self, identity, room_id):
        identity = self.identity(identity)
        return self.store.group_state("work_offers", [*identity, room_id])

    def put_offers_unlocked(self, identity, room_id, parsed):
        identity = self.identity(identity)
        self._put("work_offers", [*identity, room_id], parsed)

    def todo(self, identity, room_id):
        identity = self.identity(identity)
        return self.store.group_state("work_todo", [*identity, room_id])

    def put_todo_unlocked(self, identity, room_id, parsed):
        identity = self.identity(identity)
        self._put("work_todo", [*identity, room_id], parsed)

    # -- thread occupancy (key is tid so reserved() can read group_state) ------

    def hold_thread_unlocked(self, tid, task_id, room_id):
        check(valid_id(tid), "会话标识无效")
        self._put("work_thread", tid, {"taskId": task_id, "roomId": room_id})

    def release_thread_unlocked(self, tid):
        self._drop("work_thread", tid)


def new_task_record(view, *, tid, consented_at_ms, now_ms):
    record = {
        "roomId": view["roomId"],
        "taskId": view["taskId"],
        "title": view["title"],
        "topicId": view["topicId"],
        "sourceSeq": view["sourceSeq"],
        "objective": view["objective"],
        "acceptance": view["acceptance"],
        "proposerUid": view["proposerUid"],
        "ownerUid": view["ownerUid"],
        "reviewerUid": view["reviewerUid"],
        "agentId": view.get("agentId", ""),
        "publicationRef": view.get("publicationRef", ""),
        "dependsOn": list(view["dependsOn"]),
        "phase": "claiming",
        "state": view["state"],
        "taskVersion": view["version"],
        "tid": tid,
        "threadHeld": True,
        "attemptId": "",
        "attemptNo": 0,
        "leaseUntilMs": 0,
        "inputs": [],
        "inputsConfirmed": False,
        "hold": False,
        "startedLocal": False,
        "finishedLocal": False,
        "capabilityMode": work_review.MODE_MANUAL,
        "capabilityReasons": [],
        "review": None,
        "artifactId": "",
        "artifactVersion": 0,
        "blockedReason": "",
        "reasonCode": "",
        "unknownOp": "",
        "ledgerIds": [],
        "events": [],
        "consentedAtMs": consented_at_ms,
        "updatedAtMs": now_ms,
        "nextHeartbeatMs": 0,
    }
    return record


# -- WorkClient ------------------------------------------------------------------


class WorkClient:
    """T06 设备侧工作客户端：单飞 pending Future + tick() 驱动；不执行任何本机任务。"""

    def __init__(
        self,
        engine,
        group=None,
        tea=None,
        clock=time.time,
        submit=background,
        stopped=lambda: False,
        evidence=None,
        project_root=None,
        allowed_root=None,
        permission_ok=True,
    ):
        self.engine = engine
        self.group = group
        self.tea = tea if tea is not None else engine.tea
        self.store = engine.store
        self.now, self.submit, self.stopped = clock, submit, stopped
        self.book = WorkBook(self.store, clock)
        self.evidence = evidence
        self.project_root = project_root
        self.allowed_root = allowed_root
        self.permission_ok = permission_ok
        self.pending = None
        self.read_queue = []
        self.read_room = None
        self.refresh_due = False
        self.startup_read = False
        self.due_ms = 0
        self.retry = 0
        self.last_read_ms = 0
        self.watch = False
        self.room = None
        self.selected_task = None
        self.consent = {}
        self.offers = {}
        self.todo = {}
        self.extracted = {}
        self.message = ""
        self.notice = ""
        self.lost = False
        self.had_identity = False
        self.last_identity = None
        self.protocol_blocked = False
        self.broken = ""
        self.closed = False
        self._timers = False
        self.restored = False
        self._restore()

    # -- 基础 ------------------------------------------------------------------

    def _now_ms(self):
        return now_ms_of(self.now)

    def _identity(self):
        tea = self.tea
        d = getattr(tea, "config", None)
        if not d or not getattr(tea, "connected", False) or not getattr(tea, "info", None):
            return None
        if not (d.get("site") and d.get("uid") and d.get("id")):
            return None
        return [d["site"], d["uid"], d["id"]]

    def _require_free(self):
        check(not self.closed, "本机任务面板已关闭")
        check(not self.broken, self.broken or "本机任务面板已暂停，请重启后核对")
        check(not self.stopped(), "本机已停止")

    def _require_identity(self):
        self._require_free()
        ident = self._identity()
        if ident is None:
            if self.had_identity:
                self.device_lost()
            raise Problem("请先连接星环茶室")
        self.had_identity = True
        self.last_identity = list(ident)
        return ident

    def _require_writable_identity(self):
        ident = self._require_identity()
        if self.lost:
            raise Problem("设备授权已失效或已断开：已停止新动作，请重新连接并刷新核对")
        return ident

    def _restore(self):
        ident = self._identity()
        if ident is None:
            return
        self.restored = True
        self.last_identity = list(ident)
        now_ms = self._now_ms()
        with self.store.group_write():
            enabled = self.book.rooms(ident)
            for room_id in enabled:
                saved = self.book.offers(ident, room_id)
                if isinstance(saved, dict) and saved.get("roomId") == room_id:
                    self.offers[room_id] = saved.get("offers") or []
                saved_todo = self.book.todo(ident, room_id)
                if isinstance(saved_todo, dict) and saved_todo.get("roomId") == room_id:
                    self.todo[room_id] = saved_todo.get("todos") or []
                for rec in self.book.tasks(ident, room_id):
                    self._restore_task_unlocked(ident, rec, now_ms)
        self.room = enabled[0] if enabled else None
        self.startup_read = bool(self.room)

    def _restore_task_unlocked(self, identity, rec, now_ms):
        room_id, task_id = rec["roomId"], rec["taskId"]
        changed = False
        unknown_op = ""
        for rid in list(rec.get("ledgerIds") or []):
            entry = self.book.ledger(identity, room_id, task_id, rid)
            if entry is None:
                continue
            if entry["state"] == "pending":
                entry.update(state="unknown", settledAtMs=now_ms, outcome="interrupted")
                self.book.put_ledger_unlocked(identity, room_id, task_id, entry)
                unknown_op = entry["op"]
                changed = True
        phase = rec["phase"]
        if phase in ("claimed", "running_local", "stop_requested"):
            if rec["leaseUntilMs"] and now_ms >= rec["leaseUntilMs"]:
                rec.update(phase="lease_expired", nextHeartbeatMs=0, hold=True)
                self._append_event(rec, "restart_lease_expired", "", now_ms)
                self.notice = "重启恢复：上次尝试的租约已过期，已停止心跳与提交；请刷新核对"
            else:
                rec["hold"] = True
                rec["nextHeartbeatMs"] = 0
                self._append_event(rec, "restart_hold", "", now_ms)
                self.notice = (
                    "重启恢复：上次尝试仍在租约内，需本人点击确认继续心跳"
                    "（不重新执行任务、不会自动重发提交）"
                )
            changed = True
        elif phase == "submitting" or (phase == "claiming" and not unknown_op):
            rec.update(
                phase="needs_check_unknown",
                unknownOp=unknown_op or "task_submit",
                hold=True,
                nextHeartbeatMs=0,
            )
            self._append_event(rec, "restart_unknown", rec["unknownOp"], now_ms)
            self.notice = (
                "重启恢复：上次请求结果不明，需只读刷新或核对原提交"
                "（不会自动重发、不会重新执行任务）"
            )
            changed = True
        elif phase == "claiming" and unknown_op:
            rec.update(phase="needs_check_unknown", unknownOp=unknown_op, hold=True)
            self._append_event(rec, "restart_unknown", unknown_op, now_ms)
            self.notice = (
                "重启恢复：上次请求结果不明，需只读刷新或核对原提交"
                "（不会自动重发、不会重新执行任务）"
            )
            changed = True
        elif phase == "needs_check_unknown":
            rec["hold"] = True
            rec["nextHeartbeatMs"] = 0
            self.notice = (
                "重启恢复：上次请求结果不明，需只读刷新或核对原提交"
                "（不会自动重发、不会重新执行任务）"
            )
            changed = True
        elif unknown_op and phase in HOLDING_PHASES:
            rec.update(phase="needs_check_unknown", unknownOp=unknown_op, hold=True)
            rec["nextHeartbeatMs"] = 0
            changed = True
        elif phase == "stopped" and rec.get("threadHeld"):
            pass
        if changed:
            rec["updatedAtMs"] = now_ms
            self.book.put_task_unlocked(identity, room_id, task_id, rec)

    def _append_event(self, record, event, code, now_ms):
        events = list(record.get("events") or [])
        events.append({"at": now_ms, "event": event, "code": code or ""})
        record["events"] = events[-64:]

    def _refresh_timers(self):
        ident = self._identity()
        if ident is None or self.lost or self.closed or self.broken or self.stopped():
            self._timers = False
            return
        now_ms = self._now_ms()
        self._timers = False
        for room_id in self.book.rooms(ident):
            for rec in self.book.tasks(ident, room_id):
                if (
                    rec["phase"] in ("claimed", "running_local", "stop_requested")
                    and rec["attemptId"]
                    and not rec.get("hold")
                    and now_ms < rec["leaseUntilMs"]
                ):
                    self._timers = True
                    return

    def active(self):
        if self.closed or self.broken or self.stopped():
            return False
        if self.pending or self.read_queue:
            return True
        if self.lost:
            return False
        if self.refresh_due or self.startup_read:
            return True
        if self.watch and self.room and not self.protocol_blocked and self._identity():
            return True
        return bool(self._timers)

    def close(self):
        """退出/关闭：停止心跳并取消未发；在途 Future 由账本在下次启动转 unknown。"""
        self.closed = True
        self.read_queue = []
        self.refresh_due = False
        self.startup_read = False
        self._timers = False
        self.pending = None

    def device_lost(self):
        """设备撤销/断开/解绑：停心跳、禁新提交，保留加密记录待核对，不发任何新请求。"""
        if self.lost:
            return
        self.lost = True
        self.read_queue = []
        self.refresh_due = False
        self.startup_read = False
        self._timers = False
        ident = self._identity() or self.last_identity
        if ident is not None:
            now_ms = self._now_ms()
            try:
                with self.store.group_write():
                    for room_id in self.book.rooms(ident):
                        for record in self.book.tasks(ident, room_id):
                            if record["phase"] not in HOLDING_PHASES:
                                continue
                            record.update(hold=True, nextHeartbeatMs=0, updatedAtMs=now_ms)
                            self._revoke_review_unlocked(record, now_ms)
                            self.book.put_task_unlocked(ident, room_id, record["taskId"], record)
            except Exception:  # noqa: BLE001, S110 - lost already blocks every action
                pass
        self.notice = (
            "设备授权已失效或已断开：已停止心跳与新提交，保留加密记录待核对；"
            "已运行的外部操作请本人核对；重新连接后只做只读核对"
        )

    def fault(self, message):
        self.broken = message or "本机任务面板遇到异常，已暂停（fail-closed）"
        self.read_queue = []
        self._timers = False

    # -- 只读缓存辅助 ----------------------------------------------------------

    def _todo_item(self, room_id, task_id):
        for item in self.todo.get(room_id) or []:
            if item["task"]["taskId"] == task_id:
                return item
        return None

    def _task_available(self, room_id, task_id):
        """返回 (view, todo_item)；以最新只读结果为准。"""
        view = None
        for item in self.offers.get(room_id) or []:
            if item["taskId"] == task_id:
                view = item
                break
        return view, self._todo_item(room_id, task_id)

    def _tasks_summary(self, identity, room_id):
        tasks = []
        offers = self.offers.get(room_id) or []
        by_id = {v["taskId"]: v for v in offers}
        records = {r["taskId"]: r for r in self.book.tasks(identity, room_id)}
        for view in offers:
            task_id = view["taskId"]
            rec = records.get(task_id)
            item = self._todo_item(room_id, task_id)
            granted = self.consent.get(task_id)
            claimable = (
                bool(item["claimable"])
                if item is not None
                else view["state"] == "accepted"
            )
            tasks.append(
                {
                    "taskId": task_id,
                    "title": view["title"],
                    "state": view["state"],
                    "version": view["version"],
                    "phase": rec["phase"] if rec else "offer",
                    "proposedOnly": view["state"] == "proposed",
                    "claimable": claimable,
                    "claimReason": (item or {}).get("reason", ""),
                    "consented": bool(
                        granted
                        and granted.get("roomId") == room_id
                        and granted.get("sig") == task_signature(view)
                    ),
                    "hasRecord": rec is not None,
                }
            )
        for task_id, rec in records.items():
            if task_id in by_id:
                continue
            tasks.append(
                {
                    "taskId": task_id,
                    "title": rec["title"],
                    "state": rec["state"],
                    "version": rec["taskVersion"],
                    "phase": rec["phase"],
                    "proposedOnly": False,
                    "claimable": False,
                    "claimReason": "",
                    "consented": False,
                    "hasRecord": True,
                }
            )
        return tasks

    # -- 只读视图 --------------------------------------------------------------

    def _group_rooms(self):
        rooms = []
        if self.group is not None:
            try:
                gv = self.group.view()
            except Exception:  # noqa: BLE001 - read-only display context
                gv = None
            if isinstance(gv, dict) and gv.get("protocol") == "v2":
                for r in gv.get("rooms") or []:
                    if isinstance(r, dict) and valid_id(r.get("roomId")):
                        rooms.append(
                            {
                                "roomId": r["roomId"],
                                "label": r.get("label", ""),
                                "state": r.get("state", ""),
                            }
                        )
        return rooms

    def view(self):
        now_ms = self._now_ms()
        ident = self._identity()
        connected = ident is not None
        group_rooms = self._group_rooms()
        labels = {r["roomId"]: r["label"] for r in group_rooms}
        enabled = self.book.rooms(ident) if ident else []
        rooms_out = []
        seen = []
        for r in group_rooms:
            if r["roomId"] not in seen:
                seen.append(r["roomId"])
        for room_id in enabled + ([self.room] if self.room else []):
            if room_id and room_id not in seen:
                seen.append(room_id)
        for room_id in seen:
            rooms_out.append(
                {
                    "roomId": room_id,
                    "label": labels.get(room_id) or room_id[:8],
                    "enabled": room_id in enabled,
                    "selected": room_id == self.room,
                    "groupState": next(
                        (r["state"] for r in group_rooms if r["roomId"] == room_id), ""
                    ),
                }
            )
        room_id = self.room
        tasks = self._tasks_summary(ident, room_id) if (ident and room_id) else []
        task_ids = [t["taskId"] for t in tasks]
        selected = self.selected_task if self.selected_task in task_ids else (
            task_ids[0] if task_ids else None
        )
        detail = None
        outcome_view = None
        selected_view = None
        actions = {
            "can_enable": connected and not self.closed and not self.broken,
            "can_refresh": bool(connected and room_id and room_id in enabled),
            "can_consent": False,
            "can_claim": False,
            "can_confirm_inputs": False,
            "can_start_local": False,
            "can_finish_local": False,
            "can_prepare": False,
            "can_approve_review": False,
            "can_select": False,
            "can_save": False,
            "can_reject_preview": False,
            "can_submit": False,
            "can_reconcile": False,
            "can_release": False,
            "can_continue": False,
            "can_abandon": False,
        }
        busy = self.pending is not None
        if selected is not None:
            view, _ = self._task_available(room_id, selected)
            rec = self.book.task(ident, room_id, selected) if ident else None
            outcome = self.book.outcome(ident, room_id, selected) if ident else None
            extracted = self.extracted.get(selected)
            granted = self.consent.get(selected)
            consented = bool(
                view
                and granted
                and granted.get("roomId") == room_id
                and granted.get("sig") == task_signature(view)
            )
            phase = rec["phase"] if rec else "offer"
            review = (rec or {}).get("review")
            if view is not None:
                material = {
                    "title": view["title"],
                    "state": view["state"],
                    "version": view["version"],
                    "proposerUid": view["proposerUid"],
                    "ownerUid": view["ownerUid"],
                    "reviewerUid": view["reviewerUid"],
                    "topicId": view["topicId"],
                    "sourceSeq": view["sourceSeq"],
                    "objective": view["objective"],
                    "acceptance": view["acceptance"],
                    "dependsOn": list(view["dependsOn"]),
                    "agentId": view.get("agentId", ""),
                    "publicationRef": view.get("publicationRef", ""),
                }
            else:
                material = {
                    "title": rec["title"],
                    "state": rec["state"],
                    "version": rec["taskVersion"],
                    "proposerUid": rec["proposerUid"],
                    "ownerUid": rec["ownerUid"],
                    "reviewerUid": rec["reviewerUid"],
                    "topicId": rec["topicId"],
                    "sourceSeq": rec["sourceSeq"],
                    "objective": rec["objective"],
                    "acceptance": rec["acceptance"],
                    "dependsOn": list(rec["dependsOn"]),
                    "agentId": rec["agentId"],
                    "publicationRef": rec["publicationRef"],
                }
            lease_left = max(0, (rec["leaseUntilMs"] - now_ms)) if rec else 0
            detail = {
                **material,
                "taskId": selected,
                "roomId": room_id,
                "phase": phase,
                "phaseText": PHASE_TEXT.get(phase, phase),
                "tid": (rec or {}).get("tid", ""),
                "attemptId": (rec or {}).get("attemptId", ""),
                "attemptNo": (rec or {}).get("attemptNo", 0),
                "leaseUntilMs": (rec or {}).get("leaseUntilMs", 0),
                "leaseRemainingMs": lease_left,
                "leaseExpired": bool(rec and rec["leaseUntilMs"] and now_ms >= rec["leaseUntilMs"]),
                "nextHeartbeatMs": (rec or {}).get("nextHeartbeatMs", 0),
                "inputs": list((rec or {}).get("inputs") or []),
                "inputsConfirmed": bool((rec or {}).get("inputsConfirmed")),
                "hold": bool((rec or {}).get("hold")),
                "startedLocal": bool((rec or {}).get("startedLocal")),
                "finishedLocal": bool((rec or {}).get("finishedLocal")),
                "threadHeld": bool((rec or {}).get("threadHeld")),
                "blockedReason": (rec or {}).get("blockedReason", ""),
                "blockedText": BLOCKED_TEXT.get((rec or {}).get("blockedReason", ""), ""),
                "reasonCode": (rec or {}).get("reasonCode", ""),
                "reasonText": CODE_TEXT.get((rec or {}).get("reasonCode", ""), ""),
                "unknownOp": (rec or {}).get("unknownOp", ""),
                "artifactId": (rec or {}).get("artifactId", ""),
                "artifactVersion": (rec or {}).get("artifactVersion", 0),
                "capabilityMode": (rec or {}).get("capabilityMode", work_review.MODE_MANUAL),
                "capabilityReasons": list((rec or {}).get("capabilityReasons") or []),
                "reviewState": review.get("state") if isinstance(review, dict) else "",
                "reviewMode": review.get("mode") if isinstance(review, dict) else "",
                "reviewCopy": review.get("copyText", "") if isinstance(review, dict) else "",
                "reviewNotice": (
                    (review.get("preview") or {}).get("notice", "")
                    if isinstance(review, dict)
                    else ""
                ),
                "reviewLimits": (
                    list((review.get("preview") or {}).get("limits") or [])
                    if isinstance(review, dict)
                    else []
                ),
                "consented": consented,
                "claimable": bool(
                    view is not None
                    and view["state"] == "accepted"
                    and (
                        self._todo_item(room_id, selected) is None
                        or self._todo_item(room_id, selected)["claimable"]
                    )
                ),
                "stopText": (
                    STOP_REQUESTED_TEXT
                    if phase == "stop_requested"
                    else (STOPPED_TEXT if phase == "stopped" else "")
                ),
                "events": list((rec or {}).get("events") or [])[-8:],
                "riskLines": list(RISK_LINES),
            }
            if outcome is not None:
                outcome_view = {
                    "kind": outcome.get("kind", ""),
                    "ref": outcome.get("ref", ""),
                    "commitSha": outcome.get("commitSha", ""),
                    "summary": outcome.get("summary", ""),
                    "verify": outcome.get("verify", ""),
                    "limits": outcome.get("limits", ""),
                    "artifacts": list((outcome.get("selected") or {}).get("artifacts") or []),
                    "savedAtMs": outcome.get("savedAtMs", 0),
                }
            if extracted is not None:
                selected_view = {
                    "summary": extracted.get("summary", ""),
                    "artifacts": list(extracted.get("artifacts") or []),
                }
            approved = (
                isinstance(review, dict)
                and review.get("state") == "approved"
                and review.get("revoked") is False
            )
            active = phase in HOLDING_PHASES
            actions["can_consent"] = bool(
                view is not None
                and view["state"] == "accepted"
                and not active
                and (
                    self._todo_item(room_id, selected) is None
                    or self._todo_item(room_id, selected)["claimable"]
                )
            )
            actions["can_claim"] = bool(
                actions["can_consent"]
                and consented
                and connected
                and not self.lost
                and not busy
                and not self.protocol_blocked
                and not self.book.room(ident, room_id).get("writeBlocked")
            )
            actions["can_confirm_inputs"] = bool(
                rec is not None and phase == "claimed" and not busy and not self.lost
            )
            local_ok = bool(
                rec is not None
                and phase == "running_local"
                and rec.get("inputsConfirmed")
                and not self.lost
            )
            actions["can_start_local"] = local_ok and not rec.get("startedLocal") and not busy
            actions["can_finish_local"] = local_ok and not rec.get("finishedLocal") and not busy
            actions["can_prepare"] = bool(
                local_ok
                and (
                    not isinstance(review, dict)
                    or review.get("state") in ("preview", "rejected", "cancelled")
                )
                and not busy
            )
            actions["can_approve_review"] = bool(
                isinstance(review, dict)
                and review.get("state") == "preview"
                and not busy
                and not self.lost
            )
            actions["can_select"] = bool(local_ok and approved and not busy)
            actions["can_save"] = bool(actions["can_select"] and extracted is not None)
            actions["can_reject_preview"] = bool(outcome is not None and not busy)
            actions["can_submit"] = bool(
                local_ok
                and approved
                and outcome is not None
                and not busy
                and not rec.get("hold")
                and now_ms < rec["leaseUntilMs"]
                and rec["attemptId"]
            )
            actions["can_reconcile"] = bool(
                rec is not None and phase == "needs_check_unknown" and connected and not busy
            )
            actions["can_release"] = bool(
                rec is not None
                and phase in ("claimed", "running_local", "stop_requested")
                and rec["attemptId"]
                and not busy
                and not self.lost
                and now_ms < rec["leaseUntilMs"]
            )
            actions["can_continue"] = bool(
                rec is not None
                and phase in ("claimed", "running_local", "stop_requested")
                and rec.get("hold")
                and rec["attemptId"]
                and not busy
                and not self.lost
                and now_ms < rec["leaseUntilMs"]
            )
            actions["can_abandon"] = bool(
                rec is not None
                and not rec.get("threadHeld")
                and phase
                in ("submitted", "returned", "accepted_done", "blocked", "revoked", "stopped")
                and not busy
            )
        return {
            "enabled": bool(enabled),
            "connected": connected,
            "lost": self.lost,
            "broken": self.broken,
            "busy": busy,
            "watch": self.watch,
            "protocolBlocked": self.protocol_blocked,
            "device": (getattr(self.tea, "config", {}) or {}).get("id", "")[:8].upper(),
            "groupRooms": group_rooms,
            "rooms": rooms_out,
            "room": room_id,
            "heldRooms": (
                [rid for rid in enabled if self._room_blocking_records(ident, rid)]
                if ident
                else []
            ),
            "tasks": tasks,
            "selected": selected,
            "detail": detail,
            "outcome": outcome_view,
            "extracted": selected_view,
            "actions": actions,
            "message": self.message,
            "notice": self.notice,
            "riskLines": list(RISK_LINES),
        }

    # -- 命令入口 --------------------------------------------------------------

    def command(self, op, **args):
        handler = getattr(self, "_cmd_" + op, None)
        check(handler is not None, "未知工作操作")
        if self.pending is not None and self.pending[0] in READ_OPS:
            # 只读请求在途不阻塞本人动作：丢弃只读结果，下次只读取最新状态。
            self.pending = None
        result = handler(args)
        self._refresh_timers()
        return result

    def _cmd_enable(self, args):
        room_id = args.get("roomId")
        on = args.get("on", True)
        check(valid_id(room_id), "房间标识无效")
        check(type(on) is bool, "无效的任务开关")
        identity = self._require_identity()
        if not on:
            held = self._room_blocking_records(identity, room_id)
            if held:
                phases = "、".join(
                    dict.fromkeys(PHASE_TEXT.get(r["phase"], r["phase"]) for r in held)
                )
                raise Problem(CLOSE_HELD_TEXT + "（当前：" + phases + "）")
        with self.store.group_write():
            self.book.put_room_unlocked(identity, room_id, enabled=on, writeBlocked=False)
        if on:
            self.room = room_id
            self.refresh_due = True
            self.protocol_blocked = False
            self.retry = 0
            self.due_ms = 0
            self.message = "已在本机开启该房间任务（只读列表随后刷新）"
        else:
            if not self.pending:
                self.read_queue = []
            self.read_room = None
            self.offers.pop(room_id, None)
            self.todo.pop(room_id, None)
            for tid, granted in list(self.consent.items()):
                if granted.get("roomId") == room_id:
                    self.consent.pop(tid, None)
            if self.room == room_id:
                remaining = self.book.rooms(identity)
                self.room = remaining[0] if remaining else None
                if self.room:
                    self.refresh_due = True
            self.message = (
                "已在本机关闭该房间任务（不再自动读取与展示，已保存记录保留；"
                "当前房间没有进行中的尝试或占用线程）"
            )

    def _cmd_select_room(self, args):
        room_id = args.get("roomId")
        identity = self._require_identity()
        check(valid_id(room_id), "房间标识无效")
        check(room_id in self.book.rooms(identity), "请先在本机开启该房间任务")
        self.room = room_id
        if room_id not in self.offers:
            self.refresh_due = True
        if args.get("taskId"):
            self._cmd_open_task({"taskId": args["taskId"]})

    def _cmd_open_task(self, args):
        task_id = args.get("taskId")
        check(valid_id(task_id), "任务标识无效")
        self.selected_task = task_id

    def _cmd_watch(self, args):
        on = args.get("on")
        check(type(on) is bool, "无效的面板可见性")
        self.watch = on

    def _cmd_refresh(self, args):
        identity = self._require_identity()
        room_id = args.get("roomId") or self.room
        check(valid_id(room_id), "请先选择已开启的房间")
        check(room_id in self.book.rooms(identity), "请先在本机开启该房间任务")
        self.room = room_id
        self.due_ms = 0
        self.retry = 0
        self.refresh_due = True
        self.message = "正在只读刷新任务列表与待办…"

    def _cmd_consent(self, args):
        room_id = args.get("roomId") or self.room
        task_id = args.get("taskId")
        checked = args.get("checked", True)
        check(valid_id(room_id) and valid_id(task_id), "任务标识无效")
        check(type(checked) is bool, "无效的同意状态")
        identity = self._identity()
        if not checked:
            self.consent.pop(task_id, None)
            return
        check(identity is not None, "请先连接星环茶室")
        view, item = self._task_available(room_id, task_id)
        check(view is not None, "任务不在最新列表中，请先刷新")
        check(view["state"] == "accepted", "只有已接单待领取的任务可以同意领取")
        if item is not None and not item["claimable"]:
            raise Problem("当前不可领取：" + CODE_TEXT.get(item.get("reason", ""), "服务端未列出原因"))
        self.consent[task_id] = {
            "roomId": room_id,
            "sig": task_signature(view),
            "atMs": self._now_ms(),
        }

    def _cmd_claim(self, args):
        room_id = args.get("roomId") or self.room
        task_id = args.get("taskId")
        tid = args.get("tid")
        consent = args.get("consent")
        check(consent is True, "请先勾选同意：我已核对任务信息")
        check(valid_id(room_id) and valid_id(task_id) and valid_id(tid), "任务或会话标识无效")
        identity = self._require_writable_identity()
        check(not self.pending, "请等待上次操作完成")
        check(not self.protocol_blocked, "服务协议不匹配或房间开关未开启，已停发该房间写操作")
        check(room_id in self.book.rooms(identity), "请先在本机开启该房间任务")
        check(
            not self.book.room(identity, room_id).get("writeBlocked"),
            "服务协议不匹配或房间开关未开启，已停发该房间写操作；请重新开启房间后再试",
        )
        view, item = self._task_available(room_id, task_id)
        check(view is not None, "任务列表未包含该任务，请先刷新（只读）")
        if view["state"] == "proposed":
            raise Problem("该任务待网页本人接单（accept）后才能进入设备可领取待办")
        check(
            view["state"] == "accepted",
            "当前任务状态不可领取：" + STATE_TEXT.get(view["state"], view["state"]),
        )
        if item is not None and not item["claimable"]:
            raise Problem("当前不可领取：" + CODE_TEXT.get(item.get("reason", ""), "服务端未列出原因"))
        granted = self.consent.get(task_id)
        check(
            bool(
                granted
                and granted.get("roomId") == room_id
                and granted.get("sig") == task_signature(view)
            ),
            "请重新核对任务信息并勾选同意（任务已变化或尚未同意）",
        )
        conflict = self._thread_conflict(identity, room_id, tid, view.get("agentId", ""))
        if conflict:
            raise Problem(conflict)
        prior = self.book.task(identity, room_id, task_id)
        if prior is not None and prior["phase"] in HOLDING_PHASES:
            raise Problem("该任务已有未结束的工作尝试，请先处理或核对")
        now_ms = self._now_ms()
        request_id = new_request_id("claim")
        payload = claim_request(room_id, task_id, request_id, view["version"])
        consented_at = granted.get("atMs", now_ms)
        record = new_task_record(view, tid=tid, consented_at_ms=consented_at, now_ms=now_ms)
        self._append_event(record, "claim_sent", "", now_ms)
        entry = {
            "op": "task_claim",
            "requestId": request_id,
            "payload": payload,
            "digest": request_digest(payload),
            "state": "pending",
            "sentAtMs": now_ms,
            "settledAtMs": 0,
            "code": "",
            "outcome": "",
        }
        record["ledgerIds"] = [request_id]
        with self.store.group_write():
            self.book.put_task_unlocked(identity, room_id, task_id, record)
            self.book.hold_thread_unlocked(tid, task_id, room_id)
            self.book.put_ledger_unlocked(identity, room_id, task_id, entry)
        self.consent.pop(task_id, None)
        self.selected_task = task_id
        ctx = {
            "op": "task_claim",
            "identity": identity,
            "roomId": room_id,
            "taskId": task_id,
            "requestId": request_id,
            "payload": payload,
            "replay": False,
        }
        self.message = "正在请求领取任务（task_claim）…"
        self._start("task_claim", ctx, payload)

    def _thread_conflict(self, identity, room_id, tid, agent_id):
        if self.store.group_state("work_thread", tid):
            return "该会话已被另一个工作进行中尝试占用（同一线程一次只接一个任务）"
        if reserved(self.store, tid, self.engine.client if self.engine else None):
            return "讨论中的线程不能同时接执行任务：所选会话正被讨论或话题占用"
        agents = self.store.group_state("agents", "bindings") or {}
        for b in agents.values():
            if not isinstance(b, dict):
                continue
            if b.get("tid") == tid and not b.get("stop"):
                return "讨论中的线程不能同时接执行任务：所选会话已绑定讨论"
            if (
                agent_id
                and b.get("identity") == identity
                and b.get("roomId") == room_id
                and b.get("agentId") == agent_id
                and not b.get("stop")
            ):
                return "讨论中的线程不能同时接执行任务：该任务的 Agent 正在本机讨论中"
        binding = self.store.group_state("desktop", "binding")
        if (
            agent_id
            and isinstance(binding, dict)
            and not binding.get("stop")
            and binding.get("roomId") == room_id
            and binding.get("identity") == identity
        ):
            return "讨论中的线程不能同时接执行任务：本房间正在一对一讨论中"
        return ""

    def _cmd_confirm_inputs(self, args):
        identity = self._require_writable_identity()
        check(not self.pending, "请等待上次操作完成")
        room_id, task_id = self._target(identity, args)
        record = self.book.task(identity, room_id, task_id)
        check(record is not None, "任务记录不存在")
        now_ms = self._now_ms()
        self._expire_if_due(identity, record, now_ms)
        check(record["phase"] == "claimed", "当前任务不在待确认输入版本阶段")
        check(record["attemptId"] and isinstance(record["inputs"], list), "领取记录无效")
        with self.store.group_write():
            record.update(
                phase="running_local",
                inputsConfirmed=True,
                hold=False,
                nextHeartbeatMs=now_ms + HEARTBEAT_MS,
                updatedAtMs=now_ms,
            )
            self._append_event(record, "inputs_confirmed", "", now_ms)
            self.book.put_task_unlocked(identity, room_id, task_id, record)
        self.message = "已确认核对输入版本；请在专用会话中手工操作（本工具不自动执行）"

    def _cmd_start_local(self, args):
        identity = self._require_writable_identity()
        room_id, task_id = self._target(identity, args)
        record = self.book.task(identity, room_id, task_id)
        check(record is not None, "任务记录不存在")
        now_ms = self._now_ms()
        self._expire_if_due(identity, record, now_ms)
        check(
            record["phase"] == "running_local" and record.get("inputsConfirmed"),
            "只有已确认输入版本的本机执行阶段可以标记",
        )
        with self.store.group_write():
            record.update(startedLocal=True, updatedAtMs=now_ms)
            self._append_event(record, "local_started", "", now_ms)
            self.book.put_task_unlocked(identity, room_id, task_id, record)
        self.message = "已在本机标记开始手工执行（仅本地提示，不发送任何执行）"

    def _cmd_finish_local(self, args):
        identity = self._require_writable_identity()
        room_id, task_id = self._target(identity, args)
        record = self.book.task(identity, room_id, task_id)
        check(record is not None, "任务记录不存在")
        now_ms = self._now_ms()
        self._expire_if_due(identity, record, now_ms)
        check(
            record["phase"] == "running_local" and record.get("inputsConfirmed"),
            "只有已确认输入版本的本机执行阶段可以标记",
        )
        with self.store.group_write():
            record.update(finishedLocal=True, updatedAtMs=now_ms)
            self._append_event(record, "local_finished", "", now_ms)
            self.book.put_task_unlocked(identity, room_id, task_id, record)
        self.message = "已在本机标记完成手工执行（仅本地提示）；请提取并确认成果"

    def _cmd_prepare(self, args):
        identity = self._require_writable_identity()
        check(not self.pending, "请等待上次操作完成")
        room_id, task_id = self._target(identity, args)
        record = self.book.task(identity, room_id, task_id)
        check(record is not None, "任务记录不存在")
        now_ms = self._now_ms()
        self._expire_if_due(identity, record, now_ms)
        check(
            record["phase"] == "running_local" and record.get("inputsConfirmed"),
            "请先领取并确认输入版本后再生成本机预览",
        )
        review = record.get("review")
        check(
            not isinstance(review, dict) or review.get("state") in ("preview", "rejected", "cancelled"),
            "本任务预览已批准或已撤销",
        )
        audience = args.get("audience", "self")
        scope = args.get("scope", "self")
        capability = work_review.capabilities(
            self.evidence,
            now_ms=now_ms,
            revoked=False,
            permission_ok=self.permission_ok,
            project_root=self.project_root,
            allowed_root=self.allowed_root,
        )
        task = {
            "source": f"星环任务（来源：{record['topicId']} 第 {record['sourceSeq']} 条）",
            "goal": record["objective"],
            "acceptance": record["acceptance"],
        }
        prepared = work_review.prepareReview(
            task,
            capability=capability,
            audience=audience,
            scope=scope,
            taskId=record["taskId"],
            attemptId=record["attemptId"],
            now_ms=now_ms,
            revoked=False,
        )
        with self.store.group_write():
            record["review"] = prepared
            record["capabilityMode"] = prepared["mode"]
            record["capabilityReasons"] = list(prepared["capability"]["reasons"])[:12]
            record["updatedAtMs"] = now_ms
            self._append_event(record, "preview_prepared", prepared["mode"], now_ms)
            self.book.put_task_unlocked(identity, room_id, task_id, record)
        self.extracted.pop(task_id, None)
        self.message = "已生成本机任务预览（不发起任何执行或调用）；请核对后由本人批准"

    def _cmd_decide(self, args):
        identity = self._require_writable_identity()
        room_id, task_id = self._target(identity, args)
        record = self.book.task(identity, room_id, task_id)
        check(record is not None, "任务记录不存在")
        review = record.get("review")
        check(isinstance(review, dict), "请先生成本机任务预览")
        action = args.get("action")
        now_ms = self._now_ms()
        updated = work_review.decide(review, action, now_ms=now_ms, revoked=False)
        with self.store.group_write():
            record["review"] = updated
            record["updatedAtMs"] = now_ms
            self._append_event(record, "preview_" + str(action), updated["state"], now_ms)
            self.book.put_task_unlocked(identity, room_id, task_id, record)
        if action != "approve":
            self.extracted.pop(task_id, None)
        self.message = {
            "approve": "已批准本机预览（仅本机记录）；可从专用会话提取白名单结果",
            "reject": "已拒绝本机预览（未发送任何内容）",
            "cancel": "已取消本机预览（未发送任何内容）",
        }.get(str(action), "已记录预览决定")

    def _cmd_select_outcome(self, args):
        identity = self._require_writable_identity()
        check(not self.pending, "请等待上次操作完成")
        room_id, task_id = self._target(identity, args)
        record = self.book.task(identity, room_id, task_id)
        check(record is not None, "任务记录不存在")
        now_ms = self._now_ms()
        self._expire_if_due(identity, record, now_ms)
        check(
            record["phase"] == "running_local" and record.get("inputsConfirmed"),
            "请先确认输入版本后再提取本轮结果",
        )
        review = record.get("review")
        check(isinstance(review, dict), "请先生成并批准本机任务预览")
        tid = record.get("tid")
        check(valid_id(tid), "本任务没有专用会话")
        _title, turns = self.engine.client.snapshot(tid)
        check(isinstance(turns, list) and turns, "专用会话没有可用的一轮结果")
        turn = turns[0]
        full = work_review.selectOutcome(turn, review, selected=None)
        artifacts = args.get("artifacts")
        if artifacts is not None:
            check(
                isinstance(artifacts, list) and all(type(v) is str for v in artifacts),
                "所选成果引用无效",
            )
            result = work_review.selectOutcome(
                turn, review, selected={"summary": full["summary"], "artifacts": artifacts}
            )
        else:
            result = full
        self.extracted[task_id] = result
        self.message = "已从专用会话提取本轮白名单结果（仅摘要与显式成果引用，不含日志/推理）"

    def _cmd_save(self, args):
        identity = self._require_identity()
        room_id, task_id = self._target(identity, args)
        record = self.book.task(identity, room_id, task_id)
        check(record is not None, "任务记录不存在")
        now_ms = self._now_ms()
        self._expire_if_due(identity, record, now_ms)
        check(
            record["phase"] == "running_local" and record.get("inputsConfirmed"),
            "只有本机执行阶段可以保存成果预览",
        )
        review = record.get("review")
        check(
            isinstance(review, dict)
            and review.get("state") == "approved"
            and review.get("revoked") is False,
            "请先批准本机任务预览后再保存成果预览",
        )
        selected = self.extracted.get(task_id)
        check(selected is not None, "请先从专用会话提取白名单结果")
        cleaned = validate_outcome_fields(
            args.get("kind"),
            args.get("ref"),
            args.get("commitSha", ""),
            args.get("summary"),
            args.get("verify"),
            args.get("limits"),
        )
        check(
            cleaned["summary"] == selected["summary"],
            "摘要必须与已校验的本轮结果一致（不能自行改写）",
        )
        outcome = {
            **cleaned,
            "selected": {"summary": selected["summary"], "artifacts": list(selected["artifacts"])},
            "savedAtMs": now_ms,
        }
        with self.store.group_write():
            self.book.put_outcome_unlocked(identity, room_id, task_id, outcome)
            record["updatedAtMs"] = now_ms
            self._append_event(record, "outcome_saved", cleaned["kind"], now_ms)
            self.book.put_task_unlocked(identity, room_id, task_id, record)
        self.message = "已保存本机加密成果预览（未发送任何请求）；提交前需二次确认"

    def _cmd_reject_preview(self, args):
        identity = self._require_identity()
        room_id, task_id = self._target(identity, args)
        record = self.book.task(identity, room_id, task_id)
        check(record is not None, "任务记录不存在")
        now_ms = self._now_ms()
        with self.store.group_write():
            self.book.drop_outcome_unlocked(identity, room_id, task_id)
            record["updatedAtMs"] = now_ms
            self._append_event(record, "outcome_rejected", "", now_ms)
            self.book.put_task_unlocked(identity, room_id, task_id, record)
        self.message = "已拒绝并清空本机预览（未发送任何请求）"

    def _cmd_submit(self, args):
        confirm = args.get("confirm")
        check(confirm is True, "确认提交需二次确认（请勾选确认）")
        identity = self._require_writable_identity()
        check(not self.pending, "请等待上次操作完成")
        room_id, task_id = self._target(identity, args)
        record = self.book.task(identity, room_id, task_id)
        check(record is not None, "任务记录不存在")
        now_ms = self._now_ms()
        self._expire_if_due(identity, record, now_ms)
        phase = record["phase"]
        check(phase != "stop_requested", "已请求停止（未回报）：禁止新提交，可回报已停止")
        check(phase == "running_local", "当前阶段不可提交：" + PHASE_TEXT.get(phase, phase))
        check(record.get("inputsConfirmed") is True, "请先确认已核对精确输入版本")
        check(not record.get("hold"), "请先确认继续（恢复心跳）后再提交")
        review = record.get("review")
        check(
            isinstance(review, dict)
            and review.get("state") == "approved"
            and review.get("revoked") is False,
            "任务预览尚未获本人批准或已撤销，禁止提交",
        )
        check(record["attemptId"], "没有有效的执行尝试")
        outcome = self.book.outcome(identity, room_id, task_id)
        check(outcome is not None, "请先保存成果预览")
        payload = submit_request(
            room_id,
            task_id,
            record["attemptId"],
            new_request_id("submit"),
            record["taskVersion"],
            outcome,
        )
        request_id = payload["requestId"]
        entry = {
            "op": "task_submit",
            "requestId": request_id,
            "payload": payload,
            "digest": request_digest(payload),
            "state": "pending",
            "sentAtMs": now_ms,
            "settledAtMs": 0,
            "code": "",
            "outcome": "",
        }
        with self.store.group_write():
            record["phase"] = "submitting"
            record["ledgerIds"] = (list(record["ledgerIds"]) + [request_id])[-32:]
            record["updatedAtMs"] = now_ms
            self._append_event(record, "submit_sent", "", now_ms)
            self.book.put_ledger_unlocked(identity, room_id, task_id, entry)
            self.book.put_task_unlocked(identity, room_id, task_id, record)
        ctx = {
            "op": "task_submit",
            "identity": identity,
            "roomId": room_id,
            "taskId": task_id,
            "requestId": request_id,
            "attemptId": record["attemptId"],
            "payload": payload,
            "replay": False,
        }
        self.message = "正在提交选定成果（task_submit）…"
        self._start("task_submit", ctx, payload)

    def _cmd_release(self, args):
        reason = args.get("reason", "stopped")
        check(reason in RELEASE_REASONS, "回报原因须为 stopped 或 cancelled")
        if reason == "cancelled":
            check(args.get("confirm") is True, "按发起人取消回报需再次确认")
        identity = self._require_writable_identity()
        check(not self.pending, "请等待上次操作完成")
        room_id, task_id = self._target(identity, args)
        record = self.book.task(identity, room_id, task_id)
        check(record is not None, "任务记录不存在")
        now_ms = self._now_ms()
        self._expire_if_due(identity, record, now_ms)
        phase = record["phase"]
        check(
            phase in ("claimed", "running_local", "stop_requested"),
            "当前阶段不可回报停止（" + PHASE_TEXT.get(phase, phase) + "）",
        )
        check(record["attemptId"], "没有有效的执行尝试")
        payload = release_request(
            room_id,
            task_id,
            record["attemptId"],
            new_request_id("release"),
            record["taskVersion"],
            reason,
        )
        request_id = payload["requestId"]
        entry = {
            "op": "task_release",
            "requestId": request_id,
            "payload": payload,
            "digest": request_digest(payload),
            "state": "pending",
            "sentAtMs": now_ms,
            "settledAtMs": 0,
            "code": "",
            "outcome": "",
        }
        with self.store.group_write():
            record["ledgerIds"] = (list(record["ledgerIds"]) + [request_id])[-32:]
            record["updatedAtMs"] = now_ms
            self._append_event(record, "release_sent", reason, now_ms)
            self.book.put_ledger_unlocked(identity, room_id, task_id, entry)
            self.book.put_task_unlocked(identity, room_id, task_id, record)
        ctx = {
            "op": "task_release",
            "identity": identity,
            "roomId": room_id,
            "taskId": task_id,
            "requestId": request_id,
            "attemptId": record["attemptId"],
            "payload": payload,
            "replay": False,
        }
        self.message = "正在回报已停止（task_release）…"
        self._start("task_release", ctx, payload)

    def _cmd_reconcile(self, args):
        identity = self._require_identity()
        check(not self.pending, "请等待上次操作完成")
        room_id, task_id = self._target(identity, args)
        record = self.book.task(identity, room_id, task_id)
        check(record is not None, "任务记录不存在")
        check(record["phase"] == "needs_check_unknown", "当前没有待核对的网络不明请求")
        entry = None
        for rid in reversed(list(record.get("ledgerIds") or [])):
            candidate = self.book.ledger(identity, room_id, task_id, rid)
            if candidate is not None and candidate["state"] == "unknown":
                entry = candidate
                break
        check(entry is not None, "没有可核对的原始请求")
        payload = entry["payload"]
        check_envelope(payload)
        ctx = {
            "op": entry["op"],
            "identity": identity,
            "roomId": room_id,
            "taskId": task_id,
            "requestId": entry["requestId"],
            "attemptId": payload.get("attemptId", ""),
            "payload": payload,
            "replay": True,
        }
        self.message = "正在按原编号原载荷核对原提交（不会生成新请求编号）…"
        self._start(entry["op"], ctx, payload)

    def _cmd_continue(self, args):
        identity = self._require_writable_identity()
        check(not self.pending, "请等待上次操作完成")
        room_id, task_id = self._target(identity, args)
        record = self.book.task(identity, room_id, task_id)
        check(record is not None, "任务记录不存在")
        now_ms = self._now_ms()
        self._expire_if_due(identity, record, now_ms)
        check(
            record["phase"] in ("claimed", "running_local", "stop_requested")
            and record["attemptId"],
            "当前任务无需继续心跳",
        )
        with self.store.group_write():
            record["hold"] = False
            record["nextHeartbeatMs"] = now_ms + HEARTBEAT_MS
            record["updatedAtMs"] = now_ms
            self._append_event(record, "continued", "", now_ms)
            self.book.put_task_unlocked(identity, room_id, task_id, record)
        self.message = "已确认继续：仅恢复心跳排程（不会重新执行任务、不会自动提交）"

    def _cmd_abandon(self, args):
        identity = self._require_identity()
        check(not self.pending, "请等待上次操作完成")
        room_id, task_id = self._target(identity, args)
        record = self.book.task(identity, room_id, task_id)
        check(record is not None, "任务记录不存在")
        check(
            not record.get("threadHeld")
            and record["phase"]
            in ("submitted", "returned", "accepted_done", "blocked", "revoked", "stopped"),
            "请先回报已停止或完成核对后再关闭此任务视图",
        )
        self.extracted.pop(task_id, None)
        if self.selected_task == task_id:
            self.selected_task = None
        self.message = "已关闭该任务视图（记录仍在加密账本中保留）"

    # -- 内部：目标、过期、线程占位、账本 --------------------------------------

    def _target(self, identity, args):
        room_id = args.get("roomId") or self.room
        check(valid_id(room_id), "请先选择已开启的房间")
        check(room_id in self.book.rooms(identity), "请先在本机开启该房间任务")
        task_id = args.get("taskId") or self.selected_task
        if task_id is None:
            records = self.book.tasks(identity, room_id)
            check(records, "当前房间没有工作任务")
            task_id = records[0]["taskId"]
        check(valid_id(task_id), "任务标识无效")
        return room_id, task_id

    def _room_blocking_records(self, identity, room_id):
        """该房间内仍有活动尝试或仍占用专用线程的记录：存在时拒绝关闭本机任务。

        终态记录（stopped/submitted/lease_expired/failed/blocked 等）在只读核对释放线程后
        threadHeld=False，不再阻止关闭；未核对的 lease_expired/failed 因 threadHeld=True 仍被拒。
        """
        return [
            record
            for record in self.book.tasks(identity, room_id)
            if record.get("threadHeld") or record["phase"] in CLOSE_BLOCKING_PHASES
        ]

    def _expire_if_due(self, identity, record, now_ms):
        if record["phase"] in ("claimed", "running_local", "stop_requested") and record[
            "leaseUntilMs"
        ] and now_ms >= record["leaseUntilMs"]:
            room_id, task_id = record["roomId"], record["taskId"]
            with self.store.group_write():
                record.update(
                    phase="lease_expired",
                    nextHeartbeatMs=0,
                    hold=True,
                    updatedAtMs=now_ms,
                )
                self._revoke_review_unlocked(record, now_ms)
                self._append_event(record, "lease_expired_local", "", now_ms)
                self.book.put_task_unlocked(identity, room_id, task_id, record)
            self.message = "租约已过期（到点）：已停止心跳与提交；服务端将转阻塞，请刷新核对"
            raise Problem("租约已过期（到点未续租），已停止心跳与提交，请刷新核对")

    def _release_thread_unlocked(self, record):
        if not record.get("threadHeld"):
            return
        tid = record.get("tid")
        holder = self.store.group_state("work_thread", tid) if tid else None
        if isinstance(holder, dict) and holder.get("taskId") != record["taskId"]:
            record["threadHeld"] = False
            return
        if tid:
            self.book.release_thread_unlocked(tid)
        record["threadHeld"] = False

    def _settle_ledgers_unlocked(self, identity, record, state, outcome, now_ms):
        settled = []
        for rid in list(record.get("ledgerIds") or []):
            entry = self.book.ledger(identity, record["roomId"], record["taskId"], rid)
            if entry is None:
                continue
            if entry["state"] in ("pending", "unknown"):
                entry.update(state=state, outcome=outcome, settledAtMs=now_ms)
                self.book.put_ledger_unlocked(identity, record["roomId"], record["taskId"], entry)
                settled.append(rid)
        return settled

    def _trim_ledgers_unlocked(self, identity, record):
        ids = list(record.get("ledgerIds") or [])
        dropped = 0
        while len(ids) > 16 and dropped < 8:
            rid = ids[0]
            entry = self.book.ledger(identity, record["roomId"], record["taskId"], rid)
            if entry is not None and entry["state"] in ("pending", "unknown"):
                break
            ids.pop(0)
            self.book.drop_ledger_unlocked(identity, record["roomId"], record["taskId"], rid)
            dropped += 1
        if ids != list(record.get("ledgerIds") or []):
            record["ledgerIds"] = ids

    def _clear_private_unlocked(self, identity, record):
        room_id, task_id = record["roomId"], record["taskId"]
        self.book.drop_outcome_unlocked(identity, room_id, task_id)
        self.extracted.pop(task_id, None)
        record["review"] = None

    def _revoke_review_unlocked(self, record, now_ms):
        """撤权/过期/失效时按 T02 revoke() 把预览转 stopped/manual_only，阻止新提取。"""
        review = record.get("review")
        if not isinstance(review, dict) or review.get("state") == "stopped":
            return
        try:
            record["review"] = work_review.revoke(review, now_ms=now_ms)
        except Problem:
            return
        record["capabilityMode"] = work_review.MODE_MANUAL
        self.extracted.pop(record["taskId"], None)
        self._append_event(record, "review_revoked", "", now_ms)

    def _snapshot_from_view(self, record, view):
        record["title"] = view["title"]
        record["objective"] = view["objective"]
        record["acceptance"] = view["acceptance"]
        record["proposerUid"] = view["proposerUid"]
        record["ownerUid"] = view["ownerUid"]
        record["reviewerUid"] = view["reviewerUid"]
        record["agentId"] = view.get("agentId", "")
        record["publicationRef"] = view.get("publicationRef", "")
        record["dependsOn"] = list(view["dependsOn"])
        record["state"] = view["state"]
        record["taskVersion"] = view["version"]
        if view.get("blockedReason"):
            record["blockedReason"] = view["blockedReason"]

    def _artifact_version_from_view(self, view):
        version = 0
        for event in view.get("events") or []:
            if event["action"] == "submit" and "artifactVersion" in event:
                version = max(version, event["artifactVersion"])
        return version

    # -- 发送与结算 ------------------------------------------------------------

    def _start(self, op, ctx, payload, ledger=True):
        """发送请求（单飞）。ledger=True 表示账本已在调用方事务内先落盘。"""
        check_envelope(payload)
        tea = copy(self.tea)
        tea.config = dict(self.tea.config)
        fields = {k: v for k, v in payload.items() if k != "op"}
        self.pending = (op, ctx, self.now(), self.submit(lambda: tea.call(op, **fields)))
        self._timers = False

    def _block_room(self, identity, room_id):
        with self.store.group_write():
            self.book.put_room_unlocked(identity, room_id, writeBlocked=True)
        self.protocol_blocked = True

    def _unknown(self, ctx, reason):
        identity, room_id, task_id, request_id = (
            ctx["identity"],
            ctx["roomId"],
            ctx["taskId"],
            ctx["requestId"],
        )
        now_ms = self._now_ms()
        with self.store.group_write():
            entry = self.book.ledger(identity, room_id, task_id, request_id)
            if entry is not None:
                entry.update(state="unknown", settledAtMs=now_ms, outcome="unknown")
                self.book.put_ledger_unlocked(identity, room_id, task_id, entry)
            record = self.book.task(identity, room_id, task_id)
            if record is not None:
                record.update(
                    phase="needs_check_unknown",
                    unknownOp=ctx["op"],
                    hold=True,
                    nextHeartbeatMs=0,
                    reasonCode="",
                    updatedAtMs=now_ms,
                )
                self._append_event(record, "unknown:" + ctx["op"], "", now_ms)
                self.book.put_task_unlocked(identity, room_id, task_id, record)
        self.message = (
            "网络不明：已停止新动作；如已在本机运行外部操作，请本人核对结果；"
            "恢复后只核对，不会再次运行任务（"
            + (reason or "网络或响应异常")
            + "）"
        )
        self.notice = self.message

    def _refuse(self, ctx, code, text):
        identity, room_id, task_id, request_id, op = (
            ctx["identity"],
            ctx["roomId"],
            ctx["taskId"],
            ctx["requestId"],
            ctx["op"],
        )
        now_ms = self._now_ms()
        dropped = False
        with self.store.group_write():
            entry = self.book.ledger(identity, room_id, task_id, request_id)
            if entry is not None:
                entry.update(state="refused", code=code, settledAtMs=now_ms, outcome="refused")
                self.book.put_ledger_unlocked(identity, room_id, task_id, entry)
            record = self.book.task(identity, room_id, task_id)
            if op == "task_claim":
                if record is not None:
                    self._release_thread_unlocked(record)
                    self.book.drop_task_unlocked(identity, room_id, task_id)
                    dropped = True
            elif record is not None:
                phase = record["phase"]
                if op == "task_heartbeat":
                    if code == "lease_expired":
                        record.update(phase="lease_expired", nextHeartbeatMs=0, hold=True)
                    else:
                        record.update(
                            phase="failed",
                            reasonCode=code,
                            nextHeartbeatMs=0,
                            hold=True,
                        )
                elif op == "task_submit":
                    if code == "artifact_invalid":
                        record.update(phase="running_local", reasonCode="")
                    elif code == "lease_expired":
                        record.update(phase="lease_expired", nextHeartbeatMs=0, hold=True)
                    else:
                        record.update(
                            phase="failed",
                            reasonCode=code,
                            nextHeartbeatMs=0,
                            hold=True,
                        )
                elif op == "task_release":
                    if code == "lease_expired":
                        record.update(phase="lease_expired", nextHeartbeatMs=0, hold=True)
                    else:
                        record.update(
                            phase="failed",
                            reasonCode=code,
                            nextHeartbeatMs=0,
                            hold=True,
                        )
                elif op == "task_claim" and phase == "claiming":
                    pass
                if record["phase"] == "lease_expired" or code in REVOKING_CODES:
                    self._revoke_review_unlocked(record, now_ms)
                record["unknownOp"] = ""
                record["updatedAtMs"] = now_ms
                self._append_event(record, "refused:" + op, code, now_ms)
                self.book.put_task_unlocked(identity, room_id, task_id, record)
        if code in ("invalid", "unavailable"):
            self._block_room(identity, room_id)
            self.message = "服务协议不匹配或房间开关未开启，已停发该房间写操作"
        else:
            self.message = text or CODE_TEXT.get(code, "请求被拒绝")
        if code in ("expired", "closed", "gone", "task_not_found", "stale_revision"):
            self.refresh_due = True
        if dropped:
            self.selected_task = None if self.selected_task == task_id else self.selected_task

    def _mark_conflict(self, ctx, text=""):
        identity, room_id, task_id, request_id = (
            ctx["identity"],
            ctx["roomId"],
            ctx["taskId"],
            ctx["requestId"],
        )
        now_ms = self._now_ms()
        with self.store.group_write():
            entry = self.book.ledger(identity, room_id, task_id, request_id)
            if entry is not None and entry["state"] == "pending":
                entry.update(state="unknown", settledAtMs=now_ms, outcome="conflict")
                self.book.put_ledger_unlocked(identity, room_id, task_id, entry)
            record = self.book.task(identity, room_id, task_id)
            if record is not None:
                record.update(
                    phase="needs_check_unknown",
                    unknownOp=ctx["op"],
                    hold=True,
                    nextHeartbeatMs=0,
                    updatedAtMs=now_ms,
                )
                self._append_event(record, "conflict:" + ctx["op"], "conflict", now_ms)
                self.book.put_task_unlocked(identity, room_id, task_id, record)
        self.message = (
            text or "同一请求编号对应不同载荷（conflict）：已保留账本且不改写，请在网页人工核对"
        )

    def _start_read(self):
        if not self.read_queue:
            return False
        if self.pending is not None:
            return False
        identity = self._identity()
        if identity is None:
            self.read_queue = []
            return False
        room_id = self.read_room or self.room
        if not room_id or room_id not in self.book.rooms(identity):
            self.read_queue = []
            return False
        op = self.read_queue.pop(0)
        payload = offers_request(room_id) if op == "task_offers" else todo_request(room_id)
        ctx = {"identity": identity, "roomId": room_id}
        self._start(op, ctx, payload, ledger=False)
        return True

    def _schedule(self):
        """tick 的发送部分：每次最多发起一个请求（单飞）。"""
        ident = self._identity()
        if ident is None:
            if self.had_identity:
                self.device_lost()
            return
        if not self.restored:
            self._restore()
        self.had_identity = True
        self.last_identity = list(ident)
        now_ms = self._now_ms()
        if self._start_read():
            return
        if self.room and self.room in self.book.rooms(ident):
            want = (
                self.refresh_due
                or self.startup_read
                or (
                    self.watch
                    and not self.lost
                    and not self.protocol_blocked
                    and (self.last_read_ms == 0 or now_ms - self.last_read_ms >= READ_INTERVAL_MS)
                )
            )
            if want and now_ms >= self.due_ms and not (self.lost and not self.refresh_due):
                self.refresh_due = False
                self.startup_read = False
                self.read_queue = ["task_offers", "task_todo"]
                self.read_room = self.room
                if self._start_read():
                    return
        if self.lost:
            return
        if self.protocol_blocked:
            return
        due = self._due_heartbeat(ident, now_ms)
        if due is not None:
            room_id, record, state_expired = due
            if state_expired:
                return
            payload = heartbeat_request(
                room_id,
                record["taskId"],
                record["attemptId"],
                new_request_id("hb"),
                record["taskVersion"],
            )
            request_id = payload["requestId"]
            entry = {
                "op": "task_heartbeat",
                "requestId": request_id,
                "payload": payload,
                "digest": request_digest(payload),
                "state": "pending",
                "sentAtMs": now_ms,
                "settledAtMs": 0,
                "code": "",
                "outcome": "",
            }
            with self.store.group_write():
                record["ledgerIds"] = (list(record["ledgerIds"]) + [request_id])[-32:]
                record["updatedAtMs"] = now_ms
                self._append_event(record, "heartbeat_sent", "", now_ms)
                self.book.put_ledger_unlocked(ident, room_id, record["taskId"], entry)
                self.book.put_task_unlocked(ident, room_id, record["taskId"], record)
            ctx = {
                "op": "task_heartbeat",
                "identity": ident,
                "roomId": room_id,
                "taskId": record["taskId"],
                "requestId": request_id,
                "attemptId": record["attemptId"],
                "payload": payload,
                "replay": False,
            }
            self._start("task_heartbeat", ctx, payload)

    def _due_heartbeat(self, identity, now_ms):
        """返回 (room_id, record, expired_only) 或 None；顺便把本地到期记录置 lease_expired。"""
        for room_id in self.book.rooms(identity):
            for record in self.book.tasks(identity, room_id):
                if record["phase"] not in ("claimed", "running_local", "stop_requested"):
                    continue
                if not record["attemptId"]:
                    continue
                if now_ms >= record["leaseUntilMs"]:
                    with self.store.group_write():
                        record.update(
                            phase="lease_expired",
                            hold=True,
                            nextHeartbeatMs=0,
                            updatedAtMs=now_ms,
                        )
                        self._revoke_review_unlocked(record, now_ms)
                        self._append_event(record, "lease_expired_local", "", now_ms)
                        self.book.put_task_unlocked(identity, room_id, record["taskId"], record)
                    self.message = "租约已过期（到点）：已停止心跳与提交；服务端将转阻塞，请刷新核对"
                    continue
                if record.get("hold"):
                    continue
                due = record.get("nextHeartbeatMs") or 0
                if due and now_ms >= due:
                    return room_id, record, False
        return None

    def tick(self):
        if self.closed or self.broken or self.stopped():
            return
        if self.pending is not None:
            op, ctx, _started, future = self.pending
            if not future.done():
                return
            self.pending = None
            try:
                data = future.result()
            except Exception as exc:  # noqa: BLE001 - transport failures are classified
                self._failed(op, ctx, exc)
            else:
                self._succeed(op, ctx, data)
            self._refresh_timers()
            return
        if self.stopped():
            return
        self._schedule()
        self._refresh_timers()

    # -- 成功响应处理 ----------------------------------------------------------

    def _succeed(self, op, ctx, data):
        if op in READ_OPS:
            self._on_read(op, ctx, data)
            return
        if ctx.get("replay"):
            self._on_replay_success(op, ctx, data)
            return
        if op == "task_claim":
            self._on_claim(ctx, data)
        elif op == "task_heartbeat":
            self._on_heartbeat(ctx, data)
        elif op == "task_submit":
            self._on_submit(ctx, data)
        elif op == "task_release":
            self._on_release(ctx, data)

    def _on_read(self, op, ctx, data):
        room_id = ctx["roomId"]
        identity = ctx["identity"]
        try:
            if op == "task_offers":
                parsed = parse_offers(data)
                check(parsed["roomId"] == room_id, "任务列表房间不一致")
            else:
                parsed = parse_todo(data)
                check(parsed["roomId"] == room_id, "任务待办房间不一致")
        except Problem:
            self._read_failed("format", "任务列表或待办响应格式异常，已忽略并稍后重试（只读）")
            return
        now_ms = self._now_ms()
        self.lost = False
        self.protocol_blocked = False
        self.retry = 0
        self.due_ms = 0
        self.last_read_ms = now_ms
        if op == "task_offers":
            self.offers[room_id] = parsed["offers"]
            self._apply_offers(identity, room_id, parsed, now_ms)
            self._invalidate_consent(room_id, parsed["offers"])
        else:
            self.todo[room_id] = parsed["todos"]
            with self.store.group_write():
                self.book.put_todo_unlocked(identity, room_id, parsed)
            self._reconcile_missing_task(identity, room_id, parsed["todos"], now_ms)

    def _read_failed(self, kind, message):
        self.read_queue = []
        self.read_room = None
        if kind == "disconnected":
            self.device_lost()
            return
        if kind == "protocol":
            self.protocol_blocked = True
            self.message = "服务协议不匹配或房间开关未开启，请更新客户端或联系管理员"
            return
        now_ms = self._now_ms()
        if kind == "offline":
            self.retry = min(30, self.retry * 2 or 3)
            self.due_ms = now_ms + self.retry * 1000
        else:
            self.due_ms = now_ms + 30_000
        self.message = message

    def _invalidate_consent(self, room_id, offers):
        by_id = {v["taskId"]: v for v in offers}
        for task_id, granted in list(self.consent.items()):
            if granted.get("roomId") != room_id:
                continue
            view = by_id.get(task_id)
            if view is None or task_signature(view) != granted["sig"]:
                self.consent.pop(task_id, None)

    def _apply_offers(self, identity, room_id, parsed, now_ms):
        offers = parsed["offers"]
        by_id = {v["taskId"]: v for v in offers}
        with self.store.group_write():
            self.book.put_offers_unlocked(identity, room_id, parsed)
            for record in self.book.tasks(identity, room_id):
                self._apply_task_view_unlocked(identity, record, by_id.get(record["taskId"]), now_ms)
        for view in offers:
            task_id = view["taskId"]
            held = self.book.task(identity, room_id, task_id)
            if held is not None and held["threadHeld"]:
                holder = self.store.group_state("work_thread", held.get("tid"))
                if not isinstance(holder, dict) or holder.get("taskId") != task_id:
                    with self.store.group_write():
                        held["threadHeld"] = False
                        held["updatedAtMs"] = now_ms
                        self.book.put_task_unlocked(identity, room_id, task_id, held)

    def _reconcile_missing_task(self, identity, room_id, todos, now_ms):
        todo_ids = {item["task"]["taskId"] for item in todos}
        with self.store.group_write():
            for record in self.book.tasks(identity, room_id):
                task_id = record["taskId"]
                if task_id in todo_ids:
                    continue
                if record["phase"] != "submitted":
                    continue
                if task_id in {v["taskId"] for v in (self.offers.get(room_id) or [])}:
                    continue
                self._clear_private_unlocked(identity, record)
                self._release_thread_unlocked(record)
                self._settle_ledgers_unlocked(identity, record, "done", "resolved", now_ms)
                record.update(
                    phase="accepted_done",
                    hold=True,
                    nextHeartbeatMs=0,
                    updatedAtMs=now_ms,
                )
                self._append_event(record, "left_list", "", now_ms)
                self.book.put_task_unlocked(identity, room_id, task_id, record)
                self.message = (
                    "任务已离开进行列表（可能已验收完成、婉拒或取消）：请到网页核对验收结果"
                )

    def _apply_task_view_unlocked(self, identity, record, view, now_ms):
        phase = record["phase"]
        room_id, task_id = record["roomId"], record["taskId"]
        state = view["state"] if view is not None else None
        attempt = record.get("attemptId") or ""
        attempt_match = bool(view is not None and attempt and view.get("attemptId") == attempt)

        def save():
            record["updatedAtMs"] = now_ms
            self.book.put_task_unlocked(identity, room_id, task_id, record)

        def release():
            self._release_thread_unlocked(record)

        def clear_private():
            self._clear_private_unlocked(identity, record)

        def settle(outcome):
            self._settle_ledgers_unlocked(identity, record, "done", outcome, now_ms)

        if phase == "needs_check_unknown":
            if view is None:
                if not attempt:
                    settle("not_applied")
                    clear_private()
                    release()
                    self.book.drop_task_unlocked(identity, room_id, task_id)
                    self.message = "已核对：领取未生效（任务仍在/已离开列表），可重新同意后再次领取"
                    return
                clear_private()
                release()
                settle("resolved")
                record.update(
                    phase="accepted_done",
                    hold=True,
                    nextHeartbeatMs=0,
                    updatedAtMs=now_ms,
                )
                self._append_event(record, "left_list", "", now_ms)
                save()
                self.message = "已核对：任务已离开进行列表（可能已完成/取消），请到网页核对；不会重发"
                return
            self._snapshot_from_view(record, view)
            if state == "running" and not attempt:
                record.update(hold=True, nextHeartbeatMs=0, updatedAtMs=now_ms)
                save()
                self.message = (
                    "已核对：服务端显示任务运行中（可能是原领取已生效）；"
                    "请点击「核对原提交」恢复权威结果，不会自动续租或重新执行任务"
                )
                return
            if state == "accepted":
                if not attempt:
                    settle("not_applied")
                    clear_private()
                    release()
                    self.book.drop_task_unlocked(identity, room_id, task_id)
                    self.message = "已核对：领取未生效（任务仍为已接单），可重新同意后再次领取"
                    return
                clear_private()
                release()
                settle("returned")
                record.update(
                    phase="returned",
                    nextHeartbeatMs=0,
                    hold=True,
                    updatedAtMs=now_ms,
                )
                save()
                self.message = "已退回或需重新领取：旧尝试不可再提交，请重新同意后领取新尝试"
                return
            if state == "running":
                if attempt_match:
                    record["hold"] = True
                    record["nextHeartbeatMs"] = 0
                    save()
                    self.message = (
                        "已核对：服务端仍显示该尝试运行中；租约截止未知时不启动心跳，"
                        "不重新执行任务；可核对原提交或回报已停止"
                    )
                    return
                clear_private()
                release()
                settle("attempt_mismatch")
                record.update(
                    phase="failed",
                    reasonCode="attempt_mismatch",
                    nextHeartbeatMs=0,
                    hold=True,
                    updatedAtMs=now_ms,
                )
                save()
                self.message = "已核对：任务已由新的执行尝试接管，旧尝试已失效"
                return
            if state == "submitted":
                if attempt_match:
                    version = self._artifact_version_from_view(view)
                    clear_private()
                    release()
                    settle("observed_submitted")
                    record.update(
                        phase="submitted",
                        artifactId=view.get("submittedArtifactId", ""),
                        artifactVersion=version,
                        nextHeartbeatMs=0,
                        hold=True,
                        updatedAtMs=now_ms,
                    )
                    self._append_event(record, "submitted_observed", "", now_ms)
                    save()
                    self.message = (
                        f"已核对：提交可能已生效（第 {version or '?'} 版待验收），"
                        "请到网页核对；不会重发"
                    )
                    return
                clear_private()
                release()
                settle("attempt_mismatch")
                record.update(
                    phase="failed",
                    reasonCode="attempt_mismatch",
                    nextHeartbeatMs=0,
                    hold=True,
                    updatedAtMs=now_ms,
                )
                save()
                self.message = "已核对：任务已由新尝试提交，旧尝试已失效"
                return
            if state == "blocked":
                br = view.get("blockedReason", "")
                if not attempt:
                    settle("not_applied")
                    clear_private()
                    release()
                    self.book.drop_task_unlocked(identity, room_id, task_id)
                    self.message = "已核对：领取未生效（任务已阻塞：" + BLOCKED_TEXT.get(br, br) + "）"
                    return
                record["blockedReason"] = br
                clear_private()
                release()
                settle("blocked")
                record.update(
                    phase=(
                        "lease_expired"
                        if br == "lease_expired"
                        else ("revoked" if br in ("revoked", "device_disconnected", "permission_changed") else "blocked")
                    ),
                    nextHeartbeatMs=0,
                    hold=True,
                    updatedAtMs=now_ms,
                )
                save()
                self.message = BLOCKED_TEXT.get(br, "任务已阻塞") + "：旧尝试已结束，已释放本机占用"
                return
            if not attempt:
                settle("not_applied")
                clear_private()
                release()
                self.book.drop_task_unlocked(identity, room_id, task_id)
                self.message = "已核对：领取未生效（任务状态：" + STATE_TEXT.get(state, state) + "）"
                return
            clear_private()
            release()
            settle("resolved")
            record.update(
                phase="accepted_done" if state == "accepted_done" else "blocked",
                reasonCode=state if state in ("declined", "cancelled") else "",
                nextHeartbeatMs=0,
                hold=True,
                updatedAtMs=now_ms,
            )
            save()
            self.message = "已核对：任务已结束（" + STATE_TEXT.get(state, state) + "）"
            return

        if phase == "stopped":
            if view is None:
                if record.get("threadHeld"):
                    release()
                    record["reasonCode"] = ""
                    save()
                return
            self._snapshot_from_view(record, view)
            if (
                state == "blocked"
                and view.get("blockedReason") == "stopped"
                and (not attempt or attempt_match)
            ):
                if record.get("threadHeld"):
                    release()
                    save()
                return
            if state in ("accepted", "running"):
                clear_private()
                release()
                record.update(
                    phase="returned",
                    nextHeartbeatMs=0,
                    hold=True,
                    updatedAtMs=now_ms,
                )
                save()
                self.message = "任务已恢复或被重新领取：旧尝试已停止，需重新同意后领取新尝试"
                return
            if state == "submitted":
                clear_private()
                release()
                record.update(
                    phase="submitted",
                    artifactId=view.get("submittedArtifactId", ""),
                    artifactVersion=self._artifact_version_from_view(view),
                    nextHeartbeatMs=0,
                    hold=True,
                    updatedAtMs=now_ms,
                )
                save()
                return
            save()
            return

        if phase in ("submitted", "returned", "accepted_done", "blocked", "revoked"):
            if view is None:
                if phase == "submitted" and record.get("threadHeld"):
                    release()
                    save()
                return
            self._snapshot_from_view(record, view)
            if phase == "submitted":
                if state == "submitted" and attempt_match:
                    save()
                    return
                if state == "blocked":
                    br = view.get("blockedReason", "")
                    clear_private()
                    release()
                    record.update(
                        blockedReason=br,
                        phase=(
                            "lease_expired"
                            if br == "lease_expired"
                            else ("revoked" if br in ("revoked", "device_disconnected", "permission_changed") else "blocked")
                        ),
                        nextHeartbeatMs=0,
                        hold=True,
                        updatedAtMs=now_ms,
                    )
                    save()
                    self.message = BLOCKED_TEXT.get(br, "任务已阻塞")
                    return
                if state in ("accepted", "running", "proposed"):
                    clear_private()
                    release()
                    record.update(
                        phase="returned",
                        nextHeartbeatMs=0,
                        hold=True,
                        updatedAtMs=now_ms,
                    )
                    save()
                    self.message = (
                        "已退回（网页查看退回原因）；旧尝试不可再提交，需本人重新同意后领取新尝试"
                    )
                    return
                clear_private()
                release()
                record.update(
                    phase="accepted_done" if state == "accepted_done" else "blocked",
                    reasonCode=state if state in ("declined", "cancelled") else "",
                    nextHeartbeatMs=0,
                    hold=True,
                    updatedAtMs=now_ms,
                )
                save()
                self.message = "任务已结束（" + STATE_TEXT.get(state, state) + "）"
                return
            if phase in ("returned", "blocked", "revoked"):
                if state == "accepted" and phase != "blocked":
                    save()
                    return
                if state == "blocked":
                    br = view.get("blockedReason", "")
                    record["blockedReason"] = br
                    record["phase"] = (
                        "lease_expired"
                        if br == "lease_expired"
                        else ("revoked" if br in ("revoked", "device_disconnected", "permission_changed") else "blocked")
                    )
                    save()
                    return
                if state == "accepted":
                    record["phase"] = "returned"
                    record["blockedReason"] = ""
                    save()
                    return
                if state in ("running", "proposed"):
                    record["phase"] = "returned"
                    save()
                    if state == "running":
                        self.message = "任务已由新的执行尝试接管：旧尝试不可再提交，需重新同意后领取"
                    return
                if state == "submitted":
                    record["phase"] = "submitted"
                    record["artifactId"] = view.get("submittedArtifactId", "")
                    record["artifactVersion"] = self._artifact_version_from_view(view)
                    save()
                    return
                if state == "accepted_done":
                    record["phase"] = "accepted_done"
                    save()
                    return
                record["phase"] = "blocked"
                record["reasonCode"] = state if state in ("declined", "cancelled") else ""
                save()
                return
            if phase == "accepted_done":
                if state in ("accepted", "running"):
                    record["phase"] = "returned"
                    save()
                return
            save()
            return

        # active phases: claimed / running_local / stop_requested / lease_expired / failed
        if view is None:
            if phase == "lease_expired":
                release()
                record.update(hold=True, nextHeartbeatMs=0, updatedAtMs=now_ms)
                save()
                self.message = "租约已过期：任务已不在进行列表（已阻塞/结束），已释放本机占用"
                return
            if phase == "failed":
                if record.get("threadHeld"):
                    release()
                    save()
                return
            clear_private()
            release()
            record.update(
                phase="failed",
                reasonCode="not_listed",
                nextHeartbeatMs=0,
                hold=True,
                updatedAtMs=now_ms,
            )
            save()
            self.message = (
                "任务已不在进行列表（可能已完成/取消或归属变化）：已停止心跳并释放占用，请网页核对"
            )
            return
        self._snapshot_from_view(record, view)
        if state == "running" and attempt_match:
            if phase == "lease_expired":
                save()
                return
            if phase == "failed":
                if record.get("reasonCode") == "stale_revision":
                    record.update(
                        phase="running_local" if record.get("inputsConfirmed") else "claimed",
                        reasonCode="",
                        hold=True,
                        nextHeartbeatMs=now_ms + HEARTBEAT_MS,
                        updatedAtMs=now_ms,
                    )
                    save()
                    self.message = "已刷新：任务仍在运行；请重新确认后再提交或操作（不会自动重发）"
                    return
                save()
                return
            if now_ms >= record["leaseUntilMs"]:
                record.update(
                    phase="lease_expired",
                    hold=True,
                    nextHeartbeatMs=0,
                    updatedAtMs=now_ms,
                )
                self._append_event(record, "lease_expired_local", "", now_ms)
                save()
                self.message = "租约已过期（到点）：已停止心跳与提交；服务端将转阻塞，请刷新核对"
                return
            save()
            return
        if state == "running" and not attempt_match:
            clear_private()
            release()
            record.update(
                phase="failed",
                reasonCode="attempt_mismatch",
                nextHeartbeatMs=0,
                hold=True,
                updatedAtMs=now_ms,
            )
            save()
            self.message = "旧尝试已失效：任务已有新的执行尝试"
            return
        if state == "submitted":
            clear_private()
            release()
            if attempt_match:
                record.update(
                    phase="submitted",
                    artifactId=view.get("submittedArtifactId", ""),
                    artifactVersion=self._artifact_version_from_view(view),
                    nextHeartbeatMs=0,
                    hold=True,
                    updatedAtMs=now_ms,
                )
                save()
                self.message = "任务已处于待验收（已提交）；请到网页核对版本"
                return
            record.update(
                phase="failed",
                reasonCode="attempt_mismatch",
                nextHeartbeatMs=0,
                hold=True,
                updatedAtMs=now_ms,
            )
            save()
            self.message = "旧尝试已失效：任务已由新尝试提交"
            return
        if state == "accepted":
            clear_private()
            release()
            record.update(
                phase="returned",
                nextHeartbeatMs=0,
                hold=True,
                updatedAtMs=now_ms,
            )
            save()
            self.message = (
                "已退回或需重新领取：旧尝试不可再提交，请阅读退回原因后重新同意并领取新尝试（新 attemptId）"
            )
            return
        if state == "blocked":
            br = view.get("blockedReason", "")
            record["blockedReason"] = br
            if phase == "lease_expired" and br == "lease_expired":
                release()
                record.update(hold=True, nextHeartbeatMs=0, updatedAtMs=now_ms)
                save()
                self.message = "租约已过期：任务已阻塞（lease_expired），已停止心跳并释放占用"
                return
            clear_private()
            release()
            record.update(
                phase=(
                    "revoked"
                    if br in ("revoked", "device_disconnected", "permission_changed")
                    else "blocked"
                ),
                nextHeartbeatMs=0,
                hold=True,
                updatedAtMs=now_ms,
            )
            save()
            self.message = (
                BLOCKED_TEXT.get(br, "任务已阻塞")
                + "：已停止心跳与新提交；已运行的外部操作请本人核对"
            )
            return
        clear_private()
        release()
        record.update(
            phase="accepted_done" if state == "accepted_done" else "blocked",
            reasonCode=state if state in ("declined", "cancelled") else "",
            nextHeartbeatMs=0,
            hold=True,
            updatedAtMs=now_ms,
        )
        save()
        self.message = "任务已结束（" + STATE_TEXT.get(state, state) + "），已停止心跳并释放占用"

    # -- 变更响应处理 ----------------------------------------------------------

    def _on_claim(self, ctx, data):
        try:
            parsed = parse_claim(data, room_id=ctx["roomId"])
            check(parsed["taskId"] == ctx["taskId"], "领取响应任务不一致")
        except Problem:
            self._unknown(ctx, "领取响应格式异常，结果待核对")
            return
        identity, room_id, task_id = ctx["identity"], ctx["roomId"], ctx["taskId"]
        now_ms = self._now_ms()
        with self.store.group_write():
            record = self.book.task(identity, room_id, task_id)
            entry = self.book.ledger(identity, room_id, task_id, ctx["requestId"])
            if record is None:
                return
            self._snapshot_from_view(record, parsed["task"])
            record.update(
                attemptId=parsed["attemptId"],
                attemptNo=parsed["attemptNo"],
                leaseUntilMs=parsed["leaseUntil"],
                inputs=list(parsed["inputs"]),
                inputsConfirmed=False,
                phase="claimed",
                state="running",
                taskVersion=parsed["task"]["version"],
                blockedReason="",
                reasonCode="",
                unknownOp="",
                hold=False,
                nextHeartbeatMs=now_ms + HEARTBEAT_MS,
                updatedAtMs=now_ms,
            )
            self._append_event(record, "claimed", parsed["code"], now_ms)
            if entry is not None:
                entry.update(state="done", code=parsed["code"], settledAtMs=now_ms, outcome="claimed")
                self.book.put_ledger_unlocked(identity, room_id, task_id, entry)
            self._trim_ledgers_unlocked(identity, record)
            self.book.put_task_unlocked(identity, room_id, task_id, record)
        self.message = (
            "已领取任务：请核对精确输入版本（inputs，由服务端固定）并点击确认后才进入本机手工执行"
        )

    def _on_heartbeat(self, ctx, data):
        try:
            parsed = parse_heartbeat(
                data, room_id=ctx["roomId"], task_id=ctx["taskId"]
            )
            check(parsed["attemptId"] == ctx["attemptId"], "心跳响应尝试不一致")
        except Problem:
            self._unknown(ctx, "心跳响应格式异常，结果待核对")
            return
        identity, room_id, task_id = ctx["identity"], ctx["roomId"], ctx["taskId"]
        now_ms = self._now_ms()
        with self.store.group_write():
            record = self.book.task(identity, room_id, task_id)
            entry = self.book.ledger(identity, room_id, task_id, ctx["requestId"])
            if record is None:
                return
            self._snapshot_from_view(record, parsed["task"])
            record.update(
                state="running",
                taskVersion=parsed["task"]["version"],
                nextHeartbeatMs=now_ms + HEARTBEAT_MS,
                hold=False,
                updatedAtMs=now_ms,
            )
            if parsed["stopRequested"]:
                record["phase"] = "stop_requested"
                self._append_event(record, "stop_requested", "", now_ms)
            else:
                record["leaseUntilMs"] = parsed["leaseUntil"]
                if record["phase"] != "stop_requested":
                    record["phase"] = (
                        "running_local" if record.get("inputsConfirmed") else "claimed"
                    )
                self._append_event(record, "heartbeat", parsed["code"], now_ms)
            if entry is not None:
                entry.update(state="done", code=parsed["code"], settledAtMs=now_ms, outcome="heartbeat")
                self.book.put_ledger_unlocked(identity, room_id, task_id, entry)
            self._trim_ledgers_unlocked(identity, record)
            self.book.put_task_unlocked(identity, room_id, task_id, record)
        if parsed["stopRequested"]:
            self.message = STOP_REQUESTED_TEXT
        else:
            self.message = "心跳已续租（120 秒租约，30 秒心跳）"

    def _on_submit(self, ctx, data):
        try:
            parsed = parse_submit(
                data,
                room_id=ctx["roomId"],
                task_id=ctx["taskId"],
                attempt_id=ctx["attemptId"],
            )
        except Problem:
            self._unknown(ctx, "提交响应格式异常，结果待核对（不会自动重发）")
            return
        identity, room_id, task_id = ctx["identity"], ctx["roomId"], ctx["taskId"]
        now_ms = self._now_ms()
        with self.store.group_write():
            record = self.book.task(identity, room_id, task_id)
            entry = self.book.ledger(identity, room_id, task_id, ctx["requestId"])
            if record is None:
                return
            self._snapshot_from_view(record, parsed["task"])
            record.update(
                phase="submitted",
                state="submitted",
                artifactId=parsed["artifactId"],
                artifactVersion=parsed["artifactVersion"],
                taskVersion=parsed["task"]["version"],
                inputsConfirmed=False,
                hold=True,
                nextHeartbeatMs=0,
                reasonCode="",
                blockedReason="",
                unknownOp="",
                updatedAtMs=now_ms,
            )
            self._clear_private_unlocked(identity, record)
            self._release_thread_unlocked(record)
            self._append_event(record, "submitted", parsed["code"], now_ms)
            if entry is not None:
                entry.update(state="done", code=parsed["code"], settledAtMs=now_ms, outcome="submitted")
                self.book.put_ledger_unlocked(identity, room_id, task_id, entry)
            self._trim_ledgers_unlocked(identity, record)
            self.book.put_task_unlocked(identity, room_id, task_id, record)
        self.message = (
            f"已提交第 {parsed['artifactVersion']} 版，等待验收人验收/退回"
            "（验收与退还在网页操作，设备不提供验收接口）"
        )

    def _on_release(self, ctx, data):
        try:
            parsed = parse_release(
                data,
                room_id=ctx["roomId"],
                task_id=ctx["taskId"],
                attempt_id=ctx["attemptId"],
            )
        except Problem:
            self._unknown(ctx, "回报响应格式异常，结果待核对")
            return
        identity, room_id, task_id = ctx["identity"], ctx["roomId"], ctx["taskId"]
        now_ms = self._now_ms()
        with self.store.group_write():
            record = self.book.task(identity, room_id, task_id)
            entry = self.book.ledger(identity, room_id, task_id, ctx["requestId"])
            if record is None:
                return
            self._snapshot_from_view(record, parsed["task"])
            record.update(
                phase="stopped",
                state="blocked",
                blockedReason="stopped",
                taskVersion=parsed["task"]["version"],
                inputsConfirmed=False,
                hold=True,
                nextHeartbeatMs=0,
                reasonCode="",
                unknownOp="",
                updatedAtMs=now_ms,
            )
            self._clear_private_unlocked(identity, record)
            self._append_event(record, "stopped", parsed["code"], now_ms)
            if entry is not None:
                entry.update(state="done", code=parsed["code"], settledAtMs=now_ms, outcome="stopped")
                self.book.put_ledger_unlocked(identity, room_id, task_id, entry)
            self._trim_ledgers_unlocked(identity, record)
            self.book.put_task_unlocked(identity, room_id, task_id, record)
        self.message = STOPPED_TEXT

    # -- 失败与拒绝处理 --------------------------------------------------------

    def _failed(self, op, ctx, exc):
        if ctx.get("replay") and op not in READ_OPS:
            self._failed_replay(ctx, exc)
            return
        kind = classify(exc)
        code = exc_code(exc)
        if op in READ_OPS:
            if kind == "disconnected":
                self._read_failed("disconnected", "设备授权已失效")
            elif kind == "offline" or kind == "unknown":
                self._read_failed("offline", "网络异常，任务列表稍后重试（只读）")
            elif code in ("invalid", "unavailable"):
                self._read_failed("protocol", "服务协议不匹配或房间开关未开启")
            elif code == "gone":
                self._read_failed("gone", "服务端未找到任务或房间（404）：请核对成员资格或房间状态")
            else:
                self._read_failed("denied", CODE_TEXT.get(code, "任务列表读取被拒绝"))
            return
        if kind == "refused":
            if code == "conflict":
                self._mark_conflict(ctx)
                return
            self._refuse(ctx, code, refusal_text(code, exc))
            return
        if kind == "gone":
            self._refuse(ctx, "gone", refusal_text("gone", exc))
            return
        if kind == "disconnected":
            self._refuse(ctx, "disconnected", "设备授权已失效：已停止心跳与新动作，保留记录待重新连接后核对")
            self.device_lost()
            return
        if kind == "not_sent":
            self._refuse(ctx, "not_sent", "请先连接星环茶室（请求未发出）")
            return
        if ctx.get("replay"):
            self.message = (
                "核对仍未得到确认（网络不明）：保持只读核对，不发送新请求，也不会再次运行任务"
            )
            self.notice = self.message
            return
        self._unknown(ctx, "网络异常或响应无法确认")

    # -- 显式核对原提交（同 requestId + 同载荷重放） ----------------------------

    def _on_replay_success(self, op, ctx, data):
        identity, room_id, task_id = ctx["identity"], ctx["roomId"], ctx["taskId"]
        request_id = ctx["requestId"]
        try:
            if op == "task_claim":
                parsed = parse_claim(data, room_id=room_id)
                check(parsed["taskId"] == task_id, "核对响应任务不一致")
            elif op == "task_heartbeat":
                parsed = parse_heartbeat(data, room_id=room_id, task_id=task_id)
                check(parsed["attemptId"] == ctx["attemptId"], "核对响应尝试不一致")
            elif op == "task_submit":
                parsed = parse_submit(
                    data, room_id=room_id, task_id=task_id, attempt_id=ctx["attemptId"]
                )
            else:
                parsed = parse_release(
                    data, room_id=room_id, task_id=task_id, attempt_id=ctx["attemptId"]
                )
        except Problem:
            self.message = "核对响应格式异常：保持网络不明，不猜测结果，也不会重新运行任务"
            self.notice = self.message
            return
        now_ms = self._now_ms()
        with self.store.group_write():
            record = self.book.task(identity, room_id, task_id)
            entry = self.book.ledger(identity, room_id, task_id, request_id)
            if record is None:
                return
            if entry is not None:
                entry.update(state="done", code=parsed["code"], settledAtMs=now_ms, outcome="reconciled")
                self.book.put_ledger_unlocked(identity, room_id, task_id, entry)
            self._snapshot_from_view(record, parsed["task"])
            record.update(unknownOp="", updatedAtMs=now_ms)
            if op == "task_claim":
                record.update(
                    attemptId=parsed["attemptId"],
                    attemptNo=parsed["attemptNo"],
                    leaseUntilMs=parsed["leaseUntil"],
                    inputs=list(parsed["inputs"]),
                    inputsConfirmed=False,
                    phase="claimed",
                    hold=True,
                    nextHeartbeatMs=now_ms + HEARTBEAT_MS,
                    reasonCode="",
                )
                self.message = (
                    "已核对：领取已生效并恢复权威结果；请重新确认输入版本后再开始手动步骤"
                    "（不会自动执行、不会自动提交）"
                )
            elif op == "task_heartbeat":
                if parsed["stopRequested"]:
                    record.update(phase="stop_requested")
                else:
                    record.update(
                        leaseUntilMs=parsed["leaseUntil"],
                        phase="running_local" if record.get("inputsConfirmed") else "claimed",
                    )
                record.update(hold=True, nextHeartbeatMs=now_ms + HEARTBEAT_MS, reasonCode="")
                self.message = (
                    "已核对：心跳已恢复权威结果；已知晓租约，需本人点击继续才会恢复心跳"
                    "（不会重新执行任务）"
                )
            elif op == "task_submit":
                record.update(
                    phase="submitted",
                    state="submitted",
                    artifactId=parsed["artifactId"],
                    artifactVersion=parsed["artifactVersion"],
                    taskVersion=parsed["task"]["version"],
                    inputsConfirmed=False,
                    hold=True,
                    nextHeartbeatMs=0,
                    reasonCode="",
                )
                self._clear_private_unlocked(identity, record)
                self._release_thread_unlocked(record)
                self.message = (
                    f"已核对：提交已生效（第 {parsed['artifactVersion']} 版待验收），请到网页核对；"
                    "不会重发"
                )
            else:
                record.update(
                    phase="stopped",
                    state="blocked",
                    blockedReason="stopped",
                    taskVersion=parsed["task"]["version"],
                    inputsConfirmed=False,
                    hold=True,
                    nextHeartbeatMs=0,
                    reasonCode="",
                )
                self._clear_private_unlocked(identity, record)
                self.message = "已核对：停止回报已生效（已停止）；刷新核对后释放本机占用"
            self._append_event(record, "reconciled:" + op, parsed["code"], now_ms)
            self._trim_ledgers_unlocked(identity, record)
            self.book.put_task_unlocked(identity, room_id, task_id, record)
        self.notice = self.message

    def _failed_replay(self, ctx, exc):
        kind = classify(exc)
        code = exc_code(exc)
        if kind == "refused" or kind == "gone" or kind == "disconnected" or kind == "not_sent":
            if kind == "refused" and code == "conflict":
                self.message = (
                    "同一请求编号对应不同载荷（conflict）：账本不改写，结果仍待核对，请在网页人工核对"
                )
                self.notice = self.message
                return
            if kind == "gone":
                code = "gone"
            if kind == "disconnected":
                self._refuse(
                    ctx, "disconnected", "设备授权已失效：已停止心跳与新动作，保留记录待重新连接后核对"
                )
                self.device_lost()
                return
            if kind == "not_sent":
                self.message = "请先连接星环茶室（核对请求未发出），保持网络不明"
                self.notice = self.message
                return
            self._refuse(ctx, code, refusal_text(code, exc))
            return
        self.message = (
            "核对仍无法确认（网络不明）：保持只读核对，不发送新请求，也不会再次运行任务"
        )
        self.notice = self.message

