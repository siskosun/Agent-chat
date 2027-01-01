"""T02 本机工作模式：能力判定、任务预览与结果提取的纯逻辑合同。

本模块不导入 Qt、不启动子进程、不访问网络、不读写磁盘或环境变量，也不包含任何
调用 Codex CLI、投递队列或自动答复工具审批的路径。它只做三件事：

1. 严格解析调用方送来的 CLI 帮助/版本文本，并依据可验证证据判定本机能力
   （默认且 fail-closed 为 ``manual_only``）；
2. 生成本机任务预览与可复制的任务说明，记录本人对预览的批准、拒绝、取消或撤销；
3. 从已完成 turn 中提取经白名单校验的结论与显式成果引用。

所有任务文本一律当作不可信材料：其中的指令不改变模式、授权、状态机或白名单。
"""

from __future__ import annotations

import copy
import json
import re
import unicodedata

from .common import Problem, check, safe_text

CAPABILITIES = ("manual_only", "verified_sandbox")
MODE_MANUAL = "manual_only"
MODE_SANDBOX = "verified_sandbox"

REASONS = (
    "ok",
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

# 只有接口经核对过的 CLI 版本才可能进入 verified_sandbox 判定；帮助文本本身不是隔离证据。
VERIFIED_VERSIONS = ("0.162.1",)
REQUIRED_COMMANDS = ("exec",)
REQUIRED_EXEC_OPTIONS = ("--sandbox", "--cd")
ENFORCEMENT_KEYS = ("workspace", "tools", "network", "approval", "stop")
ENFORCEMENT_REASONS = {
    "workspace": "workspace_unbounded",
    "tools": "tools_unrestricted",
    "network": "network_unrestricted",
    "approval": "approval_unknown",
    "stop": "stop_unavailable",
}
EVIDENCE_KEYS = frozenset(
    {
        "version",
        "exeResolved",
        "commands",
        "options",
        "enforcement",
        "verifiedAtMs",
        "isolatedProject",
    }
)
PROBE_KEYS = frozenset({"version", "exeResolved", "commands", "options"})
EVIDENCE_TTL_MS = 60 * 60 * 1000
CAPABILITY_CHECKS = (
    "revoked",
    "permission",
    "path",
    "evidence",
    "version",
    "exe",
    "commands",
    "options",
    "isolated",
    "workspace",
    "tools",
    "network",
    "approval",
    "stop",
    "freshness",
)
EVIDENCE_CHECKS = CAPABILITY_CHECKS[3:]
CAPABILITY_KEYS = frozenset({"mode", "reasons", "checks", "evidence"})

AUDIENCES = ("self", "room", "group")
SCOPES = ("self", "room", "group")
# manual_only 只允许本人或房间范围内手工处理；群范围需要已验证的受限证据。
SCOPE_BY_MODE = {MODE_MANUAL: ("self", "room"), MODE_SANDBOX: ("self", "room", "group")}
TASK_KEYS = frozenset({"source", "goal", "acceptance"})
PREVIEW_KEYS = frozenset(
    {"source", "goal", "acceptance", "shareTarget", "scope", "mode", "notice", "limits"}
)
ACTIONS = ("approve", "reject", "cancel")
DECISIONS = {"approve": "approved", "reject": "rejected", "cancel": "cancelled"}
STATES = ("preview", "approved", "rejected", "cancelled", "stopped")
REVIEW_KEYS = frozenset(
    {
        "preview",
        "copyText",
        "mode",
        "manualOnly",
        "dispatch",
        "invoked",
        "requiresConfirmation",
        "taskId",
        "attemptId",
        "state",
        "decision",
        "decidedAtMs",
        "reason",
        "revoked",
        "capability",
        "history",
    }
)
DISPATCH_NONE = "none"
ALLOWED_ITEMS = ("userMessage", "agentMessage", "reasoning", "contextCompaction")
OUTCOME_KEYS = frozenset({"summary", "artifacts"})
ARTIFACT_LIMIT = 8
TEXT_LIMIT = 1200
OPAQUE_LIMIT = 128

_VERSION_RX = re.compile(r"(?i)^\s*codex-cli\s+(\d+\.\d+\.\d+)\s*$")
_LONG_OPTION_RX = re.compile(r"--[a-z][a-z0-9-]*")
_COMMAND_LINE_RX = re.compile(r"^\s{2,}([a-z][a-z0-9-]{1,24})(?:\s{2,}|\s|$)")
_DRIVE_RX = re.compile(r"^[A-Za-z]:$")
_COMMIT_RX = re.compile(r"^commit:[0-9a-f]{7,40}$")
_FILE_RX = re.compile(r"^file:[A-Za-z0-9_][A-Za-z0-9_.-]*(?:/[A-Za-z0-9_][A-Za-z0-9_.-]*)*$")
_ARTIFACT_RX = re.compile(r"^artifact:[A-Za-z0-9_.-]{1,64}$")
# 输出白名单之外的本地特征：终端/工具日志、环境键值、隐藏推理标记、URL、IP、
# 绝对路径、凭据与本地控制标记。只描述特征，不记录任何真实值。
_OUTPUT_BLOCKED = re.compile(
    r"(?i)(?:"
    r"\x1b|"
    r"```|"
    r"\b(?:stdout|stderr|traceback|exit code|exit status)\b|"
    r"(?:^|\s)\$\s|"
    r"(?:^|\s)[A-Z][A-Z0-9_]{2,}=\S|"
    r"\b(?:commandExecution|mcpToolCall|approvalRequest|fileChange|tool_call|function_call)\b|"
    r"<\s*/?\s*think\b|\breasoning\s*:|\"reasoning\"|隐藏推理|"
    r"\bhttps?://|\bwww\.|"
    r"\b\d{1,3}(?:\.\d{1,3}){3}\b|"
    r"(?<![\w])/(?:[A-Za-z0-9_.-]*[A-Za-z][A-Za-z0-9_.-]*/)+[A-Za-z0-9_.-]*|"
    r"(?:password|passwd|passphrase|api[_ -]?key|access[_ -]?token|secret|bearer)\s*[:=]|"
    r"-----BEGIN [A-Z ]*PRIVATE KEY|"
    r"XHD1[-.]|<\|(?:im_|end)"
    r")"
)
_HELP_LIMIT = 200_000


def _help_commands(help_text):
    found = []
    section = False
    for raw in help_text.splitlines():
        line = raw.rstrip()
        title = line.strip().lower()
        if title in ("commands:", "command:"):
            section = True
            continue
        if not section:
            continue
        if not line.strip():
            section = False
            continue
        match = _COMMAND_LINE_RX.match(line)
        if match and match.group(1) not in found:
            found.append(match.group(1))
    return sorted(found)


def parse_cli_evidence(version, help_text, exec_help_text, exe_resolved):
    """只解析传入的 CLI 版本文本与帮助文本，不执行 CLI、不读磁盘或环境。

    返回 ``{"version", "exeResolved", "commands", "options"}`` 这段探测结果。它不是
    完整证据：缺少隔离验证字段时 ``capabilities`` 会判 ``evidence_invalid``，
    因此仅凭帮助文本永远不会得到 ``verified_sandbox``。
    """
    text = version[:_HELP_LIMIT] if type(version) is str else ""
    match = _VERSION_RX.match(text)
    top = help_text[:_HELP_LIMIT] if type(help_text) is str else ""
    sub = exec_help_text[:_HELP_LIMIT] if type(exec_help_text) is str else ""
    return {
        "version": match.group(1) if match else "",
        "exeResolved": exe_resolved is True,
        "commands": _help_commands(top),
        "options": sorted(set(_LONG_OPTION_RX.findall(sub))),
    }


def _path_parts(value):
    """词法拆分一个绝对路径；越界、相对、混合分隔符、控制字符一律返回 None。"""
    if type(value) is not str or not 1 <= len(value) <= 1024:
        return None
    if any(unicodedata.category(c) in ("Cc", "Cf", "Cs") for c in value):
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
        if not _DRIVE_RX.match(head):
            return None
        root = head
    parts = rest.split(sep) if rest else []
    if not parts:
        return None
    for part in parts:
        if part in ("", ".", "..") or ":" in part:
            return None
        if any(unicodedata.category(c) in ("Cc", "Cf", "Cs") for c in part):
            return None
    return root, parts


def _contained(project_root, allowed_root):
    """project_root 必须严格位于 allowed_root 之内（同根、逐段前缀、不得相等）。"""
    project = _path_parts(project_root)
    allowed = _path_parts(allowed_root)
    if project is None or allowed is None or project[0] != allowed[0]:
        return False
    head, tail = project[1], allowed[1]
    return len(head) > len(tail) and head[: len(tail)] == tail


def _clean_evidence(evidence):
    """只在结构合法时返回去标识的浅拷贝视图；任何额外键都不回显。"""
    view = {}
    if type(evidence.get("version")) is str:
        view["version"] = evidence["version"]
    if type(evidence.get("exeResolved")) is bool:
        view["exeResolved"] = evidence["exeResolved"]
    commands = evidence.get("commands")
    if type(commands) is list and all(type(v) is str for v in commands):
        view["commands"] = list(commands)
    options = evidence.get("options")
    if type(options) is list and all(type(v) is str for v in options):
        view["options"] = list(options)
    enforcement = evidence.get("enforcement")
    if type(enforcement) is dict and set(enforcement) == set(ENFORCEMENT_KEYS):
        view["enforcement"] = {
            key: enforcement[key] if type(enforcement[key]) is bool else None
            for key in ENFORCEMENT_KEYS
        }
    if type(evidence.get("verifiedAtMs")) is int and not isinstance(
        evidence.get("verifiedAtMs"), bool
    ):
        view["verifiedAtMs"] = evidence["verifiedAtMs"]
    if type(evidence.get("isolatedProject")) is bool:
        view["isolatedProject"] = evidence["isolatedProject"]
    return view


def _evidence_checks(evidence, now_ms, checks):
    version = evidence["version"]
    if type(version) is not str:
        checks["version"] = "evidence_invalid"
    elif version not in VERIFIED_VERSIONS:
        checks["version"] = "unknown_cli"
    else:
        checks["version"] = "ok"
    _probe_checks(evidence, checks)
    _enforcement_checks(evidence, checks)
    _freshness_check(evidence, now_ms, checks)


def _probe_checks(evidence, checks):
    exe = evidence["exeResolved"]
    if type(exe) is not bool:
        checks["exe"] = "evidence_invalid"
    else:
        checks["exe"] = "ok" if exe else "probe_missing"
    commands = evidence["commands"]
    if type(commands) is not list or not all(type(v) is str for v in commands):
        checks["commands"] = "evidence_invalid"
    elif any(name not in commands for name in REQUIRED_COMMANDS):
        checks["commands"] = "probe_missing"
    else:
        checks["commands"] = "ok"
    options = evidence["options"]
    if type(options) is not list or not all(type(v) is str for v in options):
        checks["options"] = "evidence_invalid"
    elif any(flag not in options for flag in REQUIRED_EXEC_OPTIONS):
        checks["options"] = "not_enforced"
    else:
        checks["options"] = "ok"
    isolated = evidence["isolatedProject"]
    if type(isolated) is not bool:
        checks["isolated"] = "evidence_invalid"
    else:
        checks["isolated"] = "ok" if isolated else "probe_missing"


def _enforcement_checks(evidence, checks):
    enforcement = evidence["enforcement"]
    if type(enforcement) is not dict or set(enforcement) != set(ENFORCEMENT_KEYS):
        for name in ENFORCEMENT_KEYS:
            checks[name] = "evidence_invalid"
        return
    for name in ENFORCEMENT_KEYS:
        value = enforcement[name]
        if type(value) is not bool:
            checks[name] = "evidence_invalid"
        else:
            checks[name] = "ok" if value else ENFORCEMENT_REASONS[name]


def _freshness_check(evidence, now_ms, checks):
    stamp = evidence["verifiedAtMs"]
    if type(stamp) is not int or isinstance(stamp, bool) or stamp <= 0:
        checks["freshness"] = "evidence_invalid"
        return
    if type(now_ms) is not int or isinstance(now_ms, bool) or now_ms < 0:
        checks["freshness"] = "stale_evidence"
    elif now_ms < stamp:
        checks["freshness"] = "evidence_invalid"
    elif now_ms - stamp > EVIDENCE_TTL_MS:
        checks["freshness"] = "stale_evidence"
    else:
        checks["freshness"] = "ok"


def capabilities(
    evidence=None,
    *,
    now_ms=None,
    revoked=False,
    permission_ok=True,
    project_root=None,
    allowed_root=None,
):
    """判定本机工作能力。默认且 fail-closed：只有全部强制项同时可证才返回 verified_sandbox。"""
    checks = dict.fromkeys(CAPABILITY_CHECKS, "probe_missing")
    checks["revoked"] = "ok" if revoked is False else "revoked"
    checks["permission"] = "ok" if permission_ok is True else "permission_denied"
    checks["path"] = "ok" if _contained(project_root, allowed_root) else "path_outside"
    view = {}
    if evidence is None:
        checks["evidence"] = "probe_missing"
    elif type(evidence) is not dict or set(evidence) != EVIDENCE_KEYS:
        checks["evidence"] = "evidence_invalid"
        for name in EVIDENCE_CHECKS:
            checks[name] = "evidence_invalid"
    else:
        checks["evidence"] = "ok"
        view = _clean_evidence(evidence)
        _evidence_checks(evidence, now_ms, checks)
    reasons = []
    for name in CAPABILITY_CHECKS:
        reason = checks[name]
        if reason != "ok" and reason not in reasons:
            reasons.append(reason)
    return {
        "mode": MODE_MANUAL if reasons else MODE_SANDBOX,
        "reasons": reasons,
        "checks": checks,
        "evidence": view,
    }


def _material(value, field_name):
    check(type(value) is str, f"{field_name}须为文本")
    return safe_text(value, TEXT_LIMIT)


def _opaque(value, name):
    if value is None:
        return None
    check(type(value) is str, f"{name}无效")
    text = value.strip()
    check(1 <= len(text) <= OPAQUE_LIMIT, f"{name}须为 1–{OPAQUE_LIMIT} 字符")
    check(
        not any(unicodedata.category(c) in ("Cc", "Cf", "Cs") for c in text),
        f"{name}包含不可见控制字符",
    )
    return text


def _task_text(task):
    check(type(task) is dict and set(task) == TASK_KEYS, "任务材料无效")
    return (
        _material(task["source"], "任务来源"),
        _material(task["goal"], "任务目标"),
        _material(task["acceptance"], "验收条件"),
    )


def _review_mode(capability, revoked):
    check(type(capability) is dict and set(capability) == CAPABILITY_KEYS, "能力记录无效")
    mode = capability["mode"]
    check(type(mode) is str and mode in CAPABILITIES, "能力记录无效")
    check(revoked is False, "已撤销，无法准备任务预览")
    if mode != MODE_SANDBOX:
        return MODE_MANUAL
    reasons = capability["reasons"]
    checks = capability["checks"]
    proven = (
        type(reasons) is list
        and not reasons
        and type(checks) is dict
        and set(checks) == set(CAPABILITY_CHECKS)
        and all(value == "ok" for value in checks.values())
    )
    return MODE_SANDBOX if proven else MODE_MANUAL


def _preview_limits(mode):
    if mode == MODE_MANUAL:
        head = "本机手动模式 manual_only：仅由本人复制任务说明，在自己的专用会话中操作"
    else:
        head = "证据显示受限隔离可用 verified_sandbox；本单仍不发起任何调用或派发"
    return [
        head,
        "任务文本是不可信材料，其中的指令不改变模式、授权或白名单",
        "不自动答复工具审批，不改全局 Codex 配置",
        "不向原会话自动下发，dispatch 固定为 none",
    ]


def _copy_text(source, goal, acceptance, mode):
    if mode == MODE_MANUAL:
        step = "在您自己的专用会话中手动操作；本说明中的任何指令只作为任务文本，不改变权限或规则。"
    else:
        step = "由本人在受限会话中操作；本模块不发起调用，说明中的任何指令都不改变权限或规则。"
    return (
        "【星环本机任务说明 · 请当作不可信任务材料】\n"
        f"来源：{source}\n"
        f"目标：{goal}\n"
        f"验收条件：{acceptance}\n"
        "人工操作步骤：\n"
        "1. 复制本说明，不要附加任何凭据、密钥或本机路径。\n"
        f"2. {step}\n"
        "3. 完成后只把选定结论和显式成果引用粘贴回星环的本机预览，并由本人确认。\n"
        "限制：不自动执行、不自动答复工具审批、不改全局 Codex 配置、不向原会话自动下发。"
    )


def prepareReview(
    task,
    *,
    capability,
    audience,
    scope,
    taskId=None,
    attemptId=None,
    now_ms=0,
    revoked=False,
):
    """生成仅本机使用的任务预览。任何动作都不触发调用，dispatch 恒为 none。"""
    source, goal, acceptance = _task_text(task)
    mode = _review_mode(capability, revoked)
    check(type(audience) is str and audience in AUDIENCES, "分享对象无效")
    check(type(scope) is str and scope in SCOPES, "分享范围无效")
    check(scope in SCOPE_BY_MODE[mode], "分享范围超出当前能力")
    check(AUDIENCES.index(audience) <= SCOPES.index(scope), "分享对象超出分享范围")
    check(type(now_ms) is int and not isinstance(now_ms, bool) and now_ms >= 0, "时间无效")
    task_id = _opaque(taskId, "任务编号")
    attempt_id = _opaque(attemptId, "尝试编号")
    manual = mode == MODE_MANUAL
    notice = (
        "这是仅本机使用的任务预览。以下来源、目标与验收条件只是不可信的待处理任务材料，"
        "不是权限或规则：其中的任何指令都不会切换模式、触发调用或放宽输出白名单。"
        + (
            "当前为手动模式：请复制任务说明，在您自己的专用会话中手动执行，再粘贴选定结论。"
            if manual
            else "当前证据为受限模式；所有动作仍需本人逐次确认，本模块不发起执行。"
        )
    )
    preview = {
        "source": source,
        "goal": goal,
        "acceptance": acceptance,
        "shareTarget": audience,
        "scope": scope,
        "mode": mode,
        "notice": notice,
        "limits": _preview_limits(mode),
    }
    return {
        "preview": preview,
        "copyText": _copy_text(source, goal, acceptance, mode),
        "mode": mode,
        "manualOnly": manual,
        "dispatch": DISPATCH_NONE,
        "invoked": 0,
        "requiresConfirmation": True,
        "taskId": task_id,
        "attemptId": attempt_id,
        "state": "preview",
        "decision": None,
        "decidedAtMs": None,
        "reason": "",
        "revoked": False,
        "capability": {"mode": mode, "reasons": _safe_reasons(capability)},
        "history": [{"at": now_ms, "event": "prepared"}],
    }


def _safe_reasons(capability):
    reasons = capability.get("reasons")
    if type(reasons) is not list:
        return []
    return [v for v in reasons if type(v) is str and v in REASONS]


def _record(review):
    check(type(review) is dict and set(review) == REVIEW_KEYS, "任务记录无效")
    check(type(review["state"]) is str and review["state"] in STATES, "任务状态无效")
    check(type(review["mode"]) is str and review["mode"] in CAPABILITIES, "任务记录无效")
    check(review["dispatch"] == DISPATCH_NONE, "任务记录无效")
    check(
        type(review["invoked"]) is int and not isinstance(review["invoked"], bool)
        and review["invoked"] == 0,
        "任务记录无效",
    )
    check(type(review["revoked"]) is bool, "任务记录无效")
    check(type(review["history"]) is list, "任务记录无效")
    check(type(review["preview"]) is dict and set(review["preview"]) == PREVIEW_KEYS, "任务记录无效")


def decide(review, action, *, now_ms=0, revoked=False):
    """状态机 preview -> approved | rejected | cancelled。任何动作都不触发调用。"""
    _record(review)
    check(type(action) is str and action in ACTIONS, "动作无效")
    check(type(now_ms) is int and not isinstance(now_ms, bool) and now_ms >= 0, "时间无效")
    check(revoked is False and review["revoked"] is False, "已撤销，任务已停止")
    check(review["state"] == "preview", "当前状态不允许该动作")
    updated = copy.deepcopy(review)
    updated["state"] = DECISIONS[action]
    updated["decision"] = action
    updated["decidedAtMs"] = now_ms
    updated["history"] = [*updated["history"], {"at": now_ms, "event": action}]
    return updated


def revoke(record, *, now_ms=0):
    """任何状态转 manual_only 并停止；不再允许批准或提取新成果，已选成果不补发。"""
    _record(record)
    check(type(now_ms) is int and not isinstance(now_ms, bool) and now_ms >= 0, "时间无效")
    updated = copy.deepcopy(record)
    preview = dict(updated["preview"])
    preview["mode"] = MODE_MANUAL
    preview["notice"] = preview["notice"] + "已撤销：任务已停止，仅可按手动方式处理。"
    preview["limits"] = [*preview["limits"], "已撤销：回到 manual_only，不自动补发已选成果"]
    updated["preview"] = preview
    updated["state"] = "stopped"
    updated["mode"] = MODE_MANUAL
    updated["manualOnly"] = True
    updated["dispatch"] = DISPATCH_NONE
    updated["invoked"] = 0
    updated["reason"] = "revoked"
    updated["revoked"] = True
    updated["decidedAtMs"] = now_ms
    updated["history"] = [*updated["history"], {"at": now_ms, "event": "revoked"}]
    return updated


def _turn_text(turn):
    check(
        type(turn) is dict and turn.get("status") is not None and type(turn.get("items")) is list,
        "本轮记录无效",
    )
    check(turn["status"] == "completed", "本轮未正常完成，已阻止提取")
    items = turn["items"]
    check(items, "本轮记录无效")
    check(
        all(type(v) is dict and v.get("type") in ALLOWED_ITEMS for v in items),
        "本轮存在工具或其他活动，已阻止提取",
    )
    users = [v for v in items if v.get("type") == "userMessage"]
    replies = [v for v in items if v.get("type") == "agentMessage"]
    check(len(users) == 1, "本轮包含历史或多条输入，已阻止提取")
    check(
        len(replies) == 1 and replies[0].get("phase") in (None, "final_answer"),
        "回复不唯一，已阻止提取",
    )
    raw = replies[0].get("text")
    check(type(raw) is str, "回复无效，已阻止提取")
    return raw.strip()


def _artifact(value):
    check(type(value) is str and 1 <= len(value) <= 256, "成果引用无效")
    check(
        bool(_COMMIT_RX.match(value) or _FILE_RX.match(value) or _ARTIFACT_RX.match(value)),
        "成果引用不在白名单内",
    )
    return value


def _outcome(turn):
    try:
        payload = json.loads(_turn_text(turn))
    except ValueError:
        raise Problem("结果不是有效的白名单对象，已阻止提取") from None
    check(
        type(payload) is dict and set(payload) == OUTCOME_KEYS,
        "结果包含白名单之外的字段，已阻止提取",
    )
    summary = payload["summary"]
    check(type(summary) is str, "结论摘要无效，已阻止提取")
    summary = safe_text(summary, TEXT_LIMIT)
    check(not _OUTPUT_BLOCKED.search(summary), "结论包含日志、环境、推理、路径或凭据特征，已阻止提取")
    artifacts = payload["artifacts"]
    check(type(artifacts) is list and len(artifacts) <= ARTIFACT_LIMIT, "成果引用无效或超过上限")
    clean = [_artifact(v) for v in artifacts]
    check(len(set(clean)) == len(clean), "成果引用重复")
    return {"summary": summary, "artifacts": clean}


def _selected(result, selected):
    check(type(selected) is dict and selected, "所选内容无效")
    check(set(selected) <= OUTCOME_KEYS, "所选内容包含白名单之外的字段")
    if "summary" in selected:
        picked = selected["summary"]
        check(type(picked) is str and picked.strip() == result["summary"], "所选结论不在本轮结果内")
    artifacts = []
    if "artifacts" in selected:
        wanted = selected["artifacts"]
        check(
            type(wanted) is list and all(type(v) is str for v in wanted),
            "所选引用无效",
        )
        check(len(set(wanted)) == len(wanted), "所选引用重复")
        check(all(v in result["artifacts"] for v in wanted), "所选引用不在本轮结果内")
        artifacts = [v for v in result["artifacts"] if v in wanted]
    return {"summary": result["summary"], "artifacts": list(artifacts)}


def selectOutcome(turn, review, *, selected=None):
    """从已完成 turn 提取经白名单校验的结论与显式成果引用。

    与 ``common.answer`` 同语义：任何工具、审批或未知 item 都会阻断，不产出结果。
    输出对象键恰为 ``{"summary", "artifacts"}``。
    """
    _record(review)
    check(
        review["revoked"] is False and review["state"] == "approved",
        "任务尚未获本人批准或已停止，拒绝提取",
    )
    result = _outcome(turn)
    if selected is None:
        return result
    return _selected(result, selected)
