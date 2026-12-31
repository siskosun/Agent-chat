"""C03 desktop progress reports over the halo C01/C02 report RPCs.

Only the owner's own structured summary (target, phase, outcomes, blockers, time) is
kept here, sealed in the Vault. Nothing in this module reads conversation text, touches
Qt or speaks to the network; `group_client` does the strict requests and scheduling.
The server stays the only policy and delivery source: this module only parses, stores,
previews and gates a submission before the owner confirms it.
"""

import hashlib
import re
import secrets
import time
import unicodedata

from .common import check, pack, valid_id

REPORT_MODES = ("review", "final", "milestone", "live", "off")
REPORT_TRIGGERS = ("manual", "on_result", "on_milestone", "on_progress")
REPORT_AUDIENCES = ("self", "room", "group")
REPORT_PHASES = ("started", "progress", "blocked", "terminal")
REPORT_TERMINAL_BASES = ("result", "not_reproduced", "failed")
REPORT_OUTBOUNDS = ("allowed", "review", "stopped", "frozen", "expired")
REPORT_STATES = ("active", "frozen", "expired")
REPORT_PENDING_KINDS = ("widen_auto", "ambiguous_text")
REPORT_KINDS = ("progress", "terminal")
REPORT_RECEIPT_STATES = ("pending", "delivered", "cancelled", "uncertain", "merged")
REPORT_QUERY_STATES = ("pending", "delivered", "cancelled", "uncertain", "merged", "none")
REPORT_EVENT_STATES = (
    "sending",
    "unknown",
    "accepted",
    "delivered",
    "review",
    "not_selected",
    "refused",
    "quarantined",
    "cancelled",
)
REPORT_OUTCOMES = (
    "allow",
    "require_review",
    "stop",
    "freeze",
    "require_confirm",
    "reject_stale",
    "reject_expired",
    "reject_unauthorized",
    "reject_conflict",
)
DECIDE_ACCEPTED = (
    "ok",
    "stopped",
    "review_required",
    "replace_review",
    "frozen",
    "confirm_required",
    "confirmed",
    "withdrawn",
    "revoked",
)
DECIDE_REJECTED = (
    "conflict",
    "denied",
    "unauthorized",
    "stale_revision",
    "expired",
    "no_pending",
    "invalid",
    "unavailable",
    "group_changed",
    "author_denied",
    "task_denied",
    "policy_denied",
)
DECIDE_CODES = frozenset(DECIDE_ACCEPTED + DECIDE_REJECTED)
# halo rejects room_report_decide through need(false, message, status): need() defaults to
# code "forbidden" for 403 and "unavailable" for every other status, and http.ts copies that
# token into `error`. A decide refusal therefore only ever carries these two tokens; the
# semantic DECIDE_REJECTED codes never reach the device as an error body.
DECIDE_REFUSAL_CODES = frozenset({"forbidden", "unavailable"})
# Business refusal codes that prove nothing was stored or sent by room_report_submit.
SUBMIT_REFUSALS = frozenset(
    {
        "conflict",
        "stopped",
        "frozen",
        "expired",
        "stale_policy",
        "stale_event",
        "uncertain",
        "invalid",
        "forbidden",
    }
)
SUMMARY_HEADING_LIMIT = 120
SUMMARY_BULLET_LIMIT = 280
SUMMARY_BULLETS_MAX = 6
SOURCE_EVENT_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
WORK_REF_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
REPORT_MAX_FUTURE_SKEW_MS = 300000
REPORT_MAX_TEXT_CODE_POINTS = 4096
REPORT_INTERVAL = 10
REPORT_RECEIPT_INTERVAL = 5
REPORT_DECIDE_INTERVAL = 5
REPORT_LIMITS = (
    "本机不读取会话正文；没有可靠的阶段信号，进展与完成须由本人手动更新；"
    "普通轮次结束不等于工作完成"
)
REPORT_PHASE_TEXT = {
    "started": "已开始",
    "progress": "进行中",
    "blocked": "已阻塞",
    "terminal": "已完成",
}
REPORT_MODE_TEXT = {
    "review": "先预览",
    "final": "仅完成",
    "milestone": "约定里程碑",
    "live": "持续进度",
    "off": "已关闭",
}
REPORT_TRIGGER_TEXT = {
    "manual": "仅手动",
    "on_result": "完成时",
    "on_milestone": "里程碑",
    "on_progress": "持续",
}
REPORT_OUTBOUND_TEXT = {
    "allowed": "允许自动外发",
    "review": "需本人确认",
    "stopped": "已停发",
    "frozen": "已冻结",
    "expired": "已到期",
}
REPORT_CHOICE = {
    "review": ("update", "review", None),
    "final": ("update", "final", "on_result"),
    "milestone": ("update", "milestone", "on_milestone"),
    "live": ("update", "live", "on_progress"),
    "off": ("stop", None, None),
}
# Local refusal patterns: never send a summary that looks like a local id, path, credential or log.
_SECRET_RX = re.compile(
    r"(?i)(?:"
    r"bearer\s+\S|"
    r"\bsk-[\w-]{4,}|"
    r"\bgh[pousr]_[\w]{4,}|github_pat_|AKIA[0-9A-Z]{8,}|xox[baprs]-|"
    r"-----BEGIN [\w ]*PRIVATE KEY|"
    r"\b(?:token|secret|password|passwd|api[_-]?key|apikey|authorization|auth)\s*[:=：]\s*\S{3,}|"
    r"\bapi[ _-]?key\b|\bprivate[ _-]?key\b|"
    r"\b(?:FEISHU_|WB_ROOM_|WB_|XD_)[A-Z0-9_]+|"
    r"\bxd_[A-Za-z0-9+/=]{8,}|XHD1[-.]|"
    r"xcrun|Traceback \(most recent|\btraceback\b|"
    r"\bstdout\b|\bstderr\b|```|<\|(?:im_|end)|"
    r"-----|\x1b\["
    r")"
)
_PATH_RX = re.compile(
    r"(?i)(?:"
    r"(?<![A-Za-z0-9])[a-z]:[\\/]|"
    r"\\\\[^\\\s]+\\|"
    r"/(?:Users|home|tmp|var|etc|root|mnt|private|opt|usr|Volumes|Program Files)/|"
    r"(?:^|\s)(?:~|\.\.?)[\\/]|"
    r"\\[A-Za-z0-9_. -]+\\|"
    r"[A-Za-z0-9_.-]+\\[A-Za-z0-9_.-]+|"
    r"(?:file|smb|ftp)://|"
    r"(?:^|\s)/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+"
    r")"
)


def _codepoint_len(value):
    """Unicode code points like halo's codePointCount; -1 for a lone surrogate."""
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return -1
    return len(value)


def _text_ok(value, maximum, minimum=1):
    if type(value) is not str or "\0" in value:
        return False
    length = _codepoint_len(value)
    if length < 0 or length > maximum:
        return False
    return _codepoint_len(value.strip()) >= minimum


def _field_characters_ok(value):
    """Local form input: no NUL, surrogates or any control/format character."""
    if type(value) is not str or "\0" in value:
        return False
    if _codepoint_len(value) < 0:
        return False
    return all(unicodedata.category(c) not in ("Cc", "Cf", "Cs") for c in value)


def _int_ok(value, minimum=0):
    return type(value) is int and value >= minimum


def _uid_ok(value):
    return type(value) is str and 0 < len(value) <= 256 and "\0" not in value and _codepoint_len(value) > 0


def _source_event_ok(value):
    return type(value) is str and SOURCE_EVENT_RE.fullmatch(value) is not None


def _user_id_ok(value):
    return type(value) is str and 0 < len(value) <= 256 and "\0" not in value and _codepoint_len(value) > 0


# -- strict protocol parsing ----------------------------------------------------


def parse_publication(data):
    check(
        isinstance(data, dict)
        and set(data) == {"effectiveAudience", "outbound"}
        and data["effectiveAudience"] in REPORT_AUDIENCES
        and data["outbound"] in REPORT_OUTBOUNDS,
        "汇报发布状态格式错误",
    )
    return {"effectiveAudience": data["effectiveAudience"], "outbound": data["outbound"]}


def parse_widen_plan(data):
    check(isinstance(data, dict), "汇报待确认方案格式错误")
    keys = {"target", "author", "checklist"}
    check(set(data) == keys, "汇报待确认方案格式错误")
    target = data["target"]
    check(
        isinstance(target, dict)
        and set(target)
        == {"mode", "audience", "trigger", "expiresAtMs", "taskDeadlineAtMs"}
        and target["mode"] in REPORT_MODES
        and target["audience"] in REPORT_AUDIENCES
        and target["trigger"] in REPORT_TRIGGERS
        and _int_ok(target["expiresAtMs"])
        and (target["taskDeadlineAtMs"] is None or _int_ok(target["taskDeadlineAtMs"])),
        "汇报待确认方案格式错误",
    )
    author = data["author"]
    if author is not None:
        check(
            isinstance(author, dict)
            and set(author) == {"uid", "maxAudience"}
            and _uid_ok(author["uid"])
            and author["maxAudience"] in REPORT_AUDIENCES,
            "汇报待确认方案格式错误",
        )
    checklist = data["checklist"]
    items = ("task", "group", "trigger", "expiry", "authors", "policy")
    check(
        isinstance(checklist, dict)
        and set(checklist) == set(items)
        and all(type(checklist[k]) is bool for k in items),
        "汇报待确认方案格式错误",
    )
    return {
        "target": {
            "mode": target["mode"],
            "audience": target["audience"],
            "trigger": target["trigger"],
            "expiresAtMs": target["expiresAtMs"],
            "taskDeadlineAtMs": target["taskDeadlineAtMs"],
        },
        "author": (
            {"uid": author["uid"], "maxAudience": author["maxAudience"]}
            if author is not None
            else None
        ),
        "checklist": {k: checklist[k] for k in items},
    }


def parse_pending(data):
    check(isinstance(data, dict), "汇报待确认方案格式错误")
    keys = {"planId", "kind", "expiresAtMs"}
    optional = {"plan", "originalText"}
    check(
        keys <= set(data) <= keys | optional
        and valid_id(data["planId"])
        and data["kind"] in REPORT_PENDING_KINDS
        and _int_ok(data["expiresAtMs"]),
        "汇报待确认方案格式错误",
    )
    out = {
        "planId": data["planId"],
        "kind": data["kind"],
        "expiresAtMs": data["expiresAtMs"],
    }
    if "plan" in data:
        check(data["kind"] == "widen_auto", "汇报待确认方案格式错误")
        out["plan"] = parse_widen_plan(data["plan"])
    if "originalText" in data:
        check(data["kind"] == "ambiguous_text", "汇报待确认方案格式错误")
        check(_text_ok(data["originalText"], 800), "汇报待确认方案格式错误")
        out["originalText"] = data["originalText"]
    return out


def parse_author_row(data):
    check(
        isinstance(data, dict)
        and set(data) == {"uid", "maxAudience", "state", "consent", "self"}
        and _uid_ok(data["uid"])
        and data["maxAudience"] in REPORT_AUDIENCES
        and data["state"] in ("active", "revoked")
        and type(data["consent"]) is bool
        and type(data["self"]) is bool,
        "汇报作者格式错误",
    )
    return {k: data[k] for k in ("uid", "maxAudience", "state", "consent", "self")}


def parse_report_row(data):
    """Strict ReportOwnerView; only owner-visible fields are accepted."""
    check(isinstance(data, dict), "汇报约定格式错误")
    required = {
        "reportId",
        "topicId",
        "audience",
        "mode",
        "trigger",
        "expiresAtMs",
        "effectiveExpiresAtMs",
        "policyVersion",
        "state",
        "consent",
        "createdAtMs",
        "updatedAtMs",
        "publication",
        "authors",
    }
    optional = {"agentId", "taskId", "workRef", "pending"}
    check(required <= set(data) <= required | optional, "汇报约定格式错误")
    check(
        valid_id(data["reportId"])
        and valid_id(data["topicId"])
        and data["audience"] in REPORT_AUDIENCES
        and data["mode"] in REPORT_MODES
        and data["trigger"] in REPORT_TRIGGERS
        and _int_ok(data["expiresAtMs"])
        and _int_ok(data["effectiveExpiresAtMs"])
        and _int_ok(data["policyVersion"], 1)
        and data["state"] in REPORT_STATES
        and type(data["consent"]) is bool
        and _int_ok(data["createdAtMs"])
        and _int_ok(data["updatedAtMs"])
        and isinstance(data["authors"], list)
        and data["authors"]
        and len({a.get("uid") for a in data["authors"] if isinstance(a, dict)})
        == len(data["authors"]),
        "汇报约定格式错误",
    )
    out = {k: data[k] for k in sorted(required)}
    out["publication"] = parse_publication(data["publication"])
    out["authors"] = [parse_author_row(a) for a in data["authors"]]
    if "agentId" in data:
        check(valid_id(data["agentId"]), "汇报约定格式错误")
        out["agentId"] = data["agentId"]
    if "taskId" in data:
        check(_text_ok(data["taskId"], 128), "汇报约定格式错误")
        out["taskId"] = data["taskId"]
    if "workRef" in data:
        check(
            type(data["workRef"]) is str and WORK_REF_RE.fullmatch(data["workRef"]) is not None,
            "汇报约定格式错误",
        )
        out["workRef"] = data["workRef"]
    if "pending" in data:
        out["pending"] = parse_pending(data["pending"])
    return out


def parse_authored_row(data):
    check(isinstance(data, dict), "汇报参与格式错误")
    keys = {
        "reportId",
        "topicId",
        "ownerUid",
        "audience",
        "mode",
        "trigger",
        "state",
        "policyVersion",
        "publication",
        "author",
    }
    check(
        set(data) == keys
        and valid_id(data["reportId"])
        and valid_id(data["topicId"])
        and _uid_ok(data["ownerUid"])
        and data["audience"] in REPORT_AUDIENCES
        and data["mode"] in REPORT_MODES
        and data["trigger"] in REPORT_TRIGGERS
        and data["state"] in REPORT_STATES
        and _int_ok(data["policyVersion"], 1),
        "汇报参与格式错误",
    )
    author = data["author"]
    check(
        isinstance(author, dict)
        and set(author) == {"maxAudience", "state", "consent"}
        and author["maxAudience"] in REPORT_AUDIENCES
        and author["state"] in ("active", "revoked")
        and type(author["consent"]) is bool,
        "汇报参与格式错误",
    )
    out = {k: data[k] for k in sorted(keys - {"publication", "author"})}
    out["publication"] = parse_publication(data["publication"])
    out["author"] = {k: author[k] for k in ("maxAudience", "state", "consent")}
    return out


def parse_report_view(data):
    """Strict room_report_get answer: owner reports plus read-only authored rows."""
    check(isinstance(data, dict) and set(data) == {"reports", "authored"}, "汇报列表格式错误")
    check(
        isinstance(data["reports"], list) and isinstance(data["authored"], list), "汇报列表格式错误"
    )
    reports = [parse_report_row(r) for r in data["reports"]]
    authored = [parse_authored_row(r) for r in data["authored"]]
    ids = [r["reportId"] for r in reports]
    check(len(set(ids)) == len(ids), "汇报列表格式错误")
    other = [r["reportId"] for r in authored]
    check(len(set(other)) == len(other) and not set(ids) & set(other), "汇报列表格式错误")
    return {"reports": reports, "authored": authored}


def parse_snapshot(data):
    check(isinstance(data, dict), "汇报快照格式错误")
    keys = {"audience", "phase", "round", "occurredAtMs", "artifactVersion", "policyVersion"}
    check(
        keys <= set(data) <= keys | {"terminalBasis"}
        and data["audience"] in ("room", "group")
        and data["phase"] in REPORT_PHASES
        and _int_ok(data["round"], 1)
        and _int_ok(data["occurredAtMs"])
        and _int_ok(data["artifactVersion"], 1)
        and _int_ok(data["policyVersion"], 1),
        "汇报快照格式错误",
    )
    terminal = data["phase"] == "terminal"
    check(terminal == ("terminalBasis" in data), "汇报快照格式错误")
    if terminal:
        check(data["terminalBasis"] in REPORT_TERMINAL_BASES, "汇报快照格式错误")
    out = {
        "audience": data["audience"],
        "phase": data["phase"],
        "round": data["round"],
        "occurredAtMs": data["occurredAtMs"],
        "artifactVersion": data["artifactVersion"],
        "policyVersion": data["policyVersion"],
    }
    if terminal:
        out["terminalBasis"] = data["terminalBasis"]
    return out


def _check_receipt_core(data, allowed_states):
    check(isinstance(data, dict), "汇报回执格式错误")
    required = {
        "reportId",
        "sourceEventId",
        "audience",
        "kind",
        "state",
        "phase",
        "artifactVersion",
        "policyVersion",
        "attempts",
        "remoteId",
        "needsCheck",
        "uuid",
    }
    optional = {"terminalBasis", "merged", "mergedInto", "snapshot"}
    check(required <= set(data) <= required | optional, "汇报回执格式错误")
    check(
        valid_id(data["reportId"])
        and _source_event_ok(data["sourceEventId"])
        and data["audience"] in ("room", "group")
        and data["kind"] in REPORT_KINDS
        and data["state"] in allowed_states
        and data["phase"] in REPORT_PHASES
        and _int_ok(data["artifactVersion"], 1)
        and _int_ok(data["policyVersion"], 1)
        and _int_ok(data["attempts"])
        and (data["remoteId"] is None or _uid_ok(data["remoteId"]))
        and type(data["needsCheck"]) is bool
        and valid_id(data["uuid"]),
        "汇报回执格式错误",
    )
    terminal = data["phase"] == "terminal"
    check(terminal == (data["kind"] == "terminal"), "汇报回执格式错误")
    check(terminal == ("terminalBasis" in data), "汇报回执格式错误")
    if terminal:
        check(data["terminalBasis"] in REPORT_TERMINAL_BASES, "汇报回执格式错误")
    check("merged" not in data or type(data["merged"]) is bool, "汇报回执格式错误")
    check("mergedInto" not in data or valid_id(data["mergedInto"]), "汇报回执格式错误")
    out = {
        k: data[k]
        for k in (
            "reportId",
            "sourceEventId",
            "audience",
            "kind",
            "state",
            "phase",
            "artifactVersion",
            "policyVersion",
            "attempts",
            "remoteId",
            "needsCheck",
            "uuid",
        )
    }
    if terminal:
        out["terminalBasis"] = data["terminalBasis"]
    if "merged" in data:
        out["merged"] = data["merged"]
    if "mergedInto" in data:
        out["mergedInto"] = data["mergedInto"]
    if "snapshot" in data:
        out["snapshot"] = parse_snapshot(data["snapshot"])
    return out


def parse_submit_receipt(data):
    return _check_receipt_core(data, REPORT_RECEIPT_STATES)


def parse_receipt_query(data):
    """Strict room_report_receipt answer; `state: "none"` means no row exists."""
    check(isinstance(data, dict), "汇报回执格式错误")
    check({"roomId", "reportId", "sourceEventId", "state"} <= set(data), "汇报回执格式错误")
    check(
        valid_id(data["roomId"]) and valid_id(data["reportId"]) and _source_event_ok(data["sourceEventId"]),
        "汇报回执格式错误",
    )
    state = data["state"]
    check(state in REPORT_QUERY_STATES, "汇报回执格式错误")
    if state == "none":
        check(set(data) <= {"roomId", "reportId", "sourceEventId", "state", "snapshot"}, "汇报回执格式错误")
        out = {
            "roomId": data["roomId"],
            "reportId": data["reportId"],
            "sourceEventId": data["sourceEventId"],
            "state": "none",
        }
        if "snapshot" in data:
            out["snapshot"] = parse_snapshot(data["snapshot"])
        return out
    core = _check_receipt_core({k: v for k, v in data.items() if k != "roomId"}, REPORT_RECEIPT_STATES)
    check(state in REPORT_RECEIPT_STATES, "汇报回执格式错误")
    return {"roomId": data["roomId"], **core}


def parse_submit_response(data):
    """Strict room_report_submit answer: ok/replayed with receipt, or review with none."""
    check(isinstance(data, dict) and set(data) == {"code", "outcome", "receipt"}, "汇报提交响应格式错误")
    code, outcome, receipt = data["code"], data["outcome"], data["receipt"]
    check(code in ("ok", "replayed", "review"), "汇报提交响应格式错误")
    if code == "review":
        check(outcome == "review" and receipt is None, "汇报提交响应格式错误")
        return {"code": "review", "outcome": "review", "receipt": None}
    check(
        outcome in ("accepted", "delivered", "replayed", "terminal_exists", "not_selected"),
        "汇报提交响应格式错误",
    )
    if outcome == "not_selected":
        check(receipt is None, "汇报提交响应格式错误")
        return {"code": code, "outcome": outcome, "receipt": None}
    check(isinstance(receipt, dict), "汇报提交响应格式错误")
    return {"code": code, "outcome": outcome, "receipt": parse_submit_receipt(receipt)}


def parse_decide_result(data):
    """Strict room_report_decide answer (ReportActionResult)."""
    check(isinstance(data, dict), "汇报决策响应格式错误")
    keys = {
        "code",
        "outcome",
        "reportId",
        "policyVersion",
        "publication",
        "pending",
        "topicId",
        "state",
        "mode",
        "audience",
        "trigger",
        "expiresAtMs",
        "effectiveExpiresAtMs",
    }
    check({"code"} <= set(data) <= keys and data["code"] in DECIDE_CODES, "汇报决策响应格式错误")
    out = {"code": data["code"]}
    if "outcome" in data:
        check(data["outcome"] in REPORT_OUTCOMES, "汇报决策响应格式错误")
        out["outcome"] = data["outcome"]
    if "reportId" in data:
        check(valid_id(data["reportId"]), "汇报决策响应格式错误")
        out["reportId"] = data["reportId"]
    if "policyVersion" in data:
        check(_int_ok(data["policyVersion"], 1), "汇报决策响应格式错误")
        out["policyVersion"] = data["policyVersion"]
    if "publication" in data:
        out["publication"] = parse_publication(data["publication"])
    if "pending" in data:
        out["pending"] = parse_pending(data["pending"])
    if "topicId" in data:
        check(valid_id(data["topicId"]), "汇报决策响应格式错误")
        out["topicId"] = data["topicId"]
    if "state" in data:
        check(data["state"] in REPORT_STATES, "汇报决策响应格式错误")
        out["state"] = data["state"]
    if "mode" in data:
        check(data["mode"] in REPORT_MODES, "汇报决策响应格式错误")
        out["mode"] = data["mode"]
    if "audience" in data:
        check(data["audience"] in REPORT_AUDIENCES, "汇报决策响应格式错误")
        out["audience"] = data["audience"]
    if "trigger" in data:
        check(data["trigger"] in REPORT_TRIGGERS, "汇报决策响应格式错误")
        out["trigger"] = data["trigger"]
    for name in ("expiresAtMs", "effectiveExpiresAtMs"):
        if name in data:
            check(_int_ok(data[name]), "汇报决策响应格式错误")
            out[name] = data[name]
    return out


def cross_check_receipt(receipt, report_id, source_event_id=None):
    """A receipt must answer the exact submission that was written to the local ledger."""
    check(receipt["reportId"] == report_id, "汇报回执与本地记录不一致")
    if source_event_id is not None:
        check(receipt["sourceEventId"] == source_event_id, "汇报回执与本地记录不一致")
    return receipt


# -- summary, privacy and preview -----------------------------------------------


def _summary_field(value, limit, name):
    check(type(value) is str, f"{name}须为文字")
    check(_field_characters_ok(value), f"{name}包含不可见控制字符")
    text = value.strip()
    length = _codepoint_len(text)
    check(1 <= length <= limit, f"{name}须为 1–{limit} 字")
    return text


def _summary_lines(value, name):
    check(type(value) is str or value is None, f"{name}须为文字")
    text = value or ""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    check("\0" not in text and _codepoint_len(text) >= 0, f"{name}包含不可见控制字符")
    check(
        all(unicodedata.category(c) not in ("Cc", "Cf", "Cs") or c == "\n" for c in text),
        f"{name}包含不可见控制字符",
    )
    lines = []
    for raw in text.split("\n"):
        line = raw.strip()
        if line:
            check(_field_characters_ok(line), f"{name}包含不可见控制字符")
            lines.append(line)
    return lines


def build_summary(target, outcomes="", blockers=""):
    """Strict summary from owner-typed fields only: heading + prefixed bullets."""
    heading = _summary_field(target, SUMMARY_HEADING_LIMIT, "目标")
    bullets = []
    for line in _summary_lines(outcomes, "成果"):
        text = "成果：" + line
        check(len(text) <= SUMMARY_BULLET_LIMIT, f"每条成果须 ≤{SUMMARY_BULLET_LIMIT} 字")
        bullets.append(text)
    for line in _summary_lines(blockers, "阻塞"):
        text = "阻塞：" + line
        check(len(text) <= SUMMARY_BULLET_LIMIT, f"每条阻塞须 ≤{SUMMARY_BULLET_LIMIT} 字")
        bullets.append(text)
    check(len(bullets) <= SUMMARY_BULLETS_MAX, f"成果与阻塞合计须 ≤{SUMMARY_BULLETS_MAX} 条")
    out = {"heading": heading}
    if bullets:
        out["bullets"] = bullets
    return out


def validate_summary(summary, secrets=()):
    """Local privacy gate: ids, paths, credentials and raw log markers are refused."""
    check(isinstance(summary, dict) and set(summary) <= {"heading", "bullets"}, "摘要格式错误")
    check(_text_ok(summary.get("heading"), SUMMARY_HEADING_LIMIT), "摘要格式错误")
    bullets = summary.get("bullets", [])
    check(
        isinstance(bullets, list)
        and len(bullets) <= SUMMARY_BULLETS_MAX
        and all(_text_ok(b, SUMMARY_BULLET_LIMIT) for b in bullets),
        "摘要格式错误",
    )
    texts = [summary["heading"], *bullets]
    lowered = [t.lower() for t in texts]
    for secret in secrets or ():
        if type(secret) is not str or len(secret) < 4:
            continue
        needle = secret.lower()
        check(not any(needle in t for t in lowered), "摘要包含本机编号，已在本机拒绝，请修改后重试")
    for text in texts:
        check(_field_characters_ok(text), "摘要包含不可见控制字符")
        check(not _SECRET_RX.search(text), "摘要疑似包含凭据或日志，已在本机拒绝，请修改后重试")
        check(not _PATH_RX.search(text), "摘要疑似包含本机路径，已在本机拒绝，请修改后重试")
    return summary


def phase_label(phase, terminal_basis=None):
    if phase == "terminal":
        if terminal_basis == "not_reproduced":
            return "未复现"
        if terminal_basis == "failed":
            return "失败"
        return "结果"
    if phase == "blocked":
        return "阶段变化：已阻塞"
    if phase == "started":
        return "进度：已开始"
    return "进度"


def render_preview(summary, phase, terminal_basis=None):
    """Local preview only; mirrors halo's reportPhaseLabel + renderReportText template."""
    check(
        phase in REPORT_PHASES
        and (phase == "terminal") == (terminal_basis in REPORT_TERMINAL_BASES),
        "阶段与终态依据不匹配",
    )
    lines = ["【" + phase_label(phase, terminal_basis) + "】", summary["heading"].strip()]
    for bullet in summary.get("bullets") or []:
        lines.append("· " + bullet.strip())
    text = "\n".join(lines)
    check("\0" not in text and 0 < _codepoint_len(text) <= REPORT_MAX_TEXT_CODE_POINTS, "预览文本无效")
    return text


# -- pure submission gates (the server stays authoritative) -----------------------


def would_select(mode, trigger, phase, terminal, phase_changed):
    """Pure mirror of C02 trigger x mode selection; only a pre-send local hint."""
    if mode in ("review", "off"):
        return False
    terminal = bool(terminal) or phase == "terminal"
    if trigger == "manual":
        selected = False
    elif trigger == "on_result":
        selected = terminal
    elif trigger == "on_milestone":
        selected = terminal or bool(phase_changed)
    elif trigger == "on_progress":
        selected = True
    else:
        return False
    if selected and mode == "final" and not terminal:
        selected = False
    if selected and mode == "milestone" and not terminal and not phase_changed:
        selected = False
    return bool(selected)


def manual_approval_allowed(publication):
    """C02 accepts manualApproval only while the report's outbound is review."""
    return isinstance(publication, dict) and publication.get("outbound") == "review"


def can_submit(
    report, verified, now_ms, availability, gated, quarantined, has_unknown, outlet=None
):
    """Local pre-gate: returns (ok, fixed reason). Never replaces the server re-check."""
    if report is None:
        return False, "请先刷新本人汇报约定"
    if not verified:
        return False, "来源或当前线程无法核实，仅生成本机候选方案，未授权"
    outbound = (report.get("publication") or {}).get("outbound")
    if report.get("state") == "frozen" or outbound == "frozen":
        return False, "汇报约定已冻结（作者/群变更），请到网页核对"
    if report.get("state") == "expired" or outbound == "expired":
        return False, "汇报约定已到期"
    if type(now_ms) is int and now_ms >= report.get("effectiveExpiresAtMs", 0):
        return False, "汇报约定已到期"
    if outbound == "stopped":
        return False, "约定已停发"
    if availability != "online" or gated:
        return False, "设备不可用，已暂停提交"
    if quarantined:
        return False, "回执不明，需人工核对原提交；本汇报已暂停自动外发"
    if has_unknown:
        return False, "上次提交结果待核对，请点击「核对原提交」"
    if outlet == "auto" and outbound != "allowed":
        return False, "当前约定仅需本人确认后分享，不自动外发"
    return True, ""


def new_source_event_id():
    return "s" + secrets.token_hex(16)


def summary_digest(summary):
    return hashlib.sha256(pack(summary)).hexdigest()


# -- sealed Vault records ---------------------------------------------------------

ROOM_DEFAULT = {
    "enabled": False,
    "available": True,
    "selectedReportId": None,
    "label": "",
    "expiresAtMs": 0,
    "state": "unknown",
    "revision": 0,
    "seenAt": 0,
    "known": [],
    "authored": [],
}
ARTIFACTS_DEFAULT = {
    "nextArtifactVersion": 1,
    "lastArtifactVersion": 0,
    "lastConfirmed": None,
    "quarantine": False,
}


class ReportBook:
    """Vault records keyed by [site, uid, deviceId, roomId(, reportId(, ...))].

    Kinds: ("report_room", [*, roomId]) switch and room snapshot; ("report_rooms", identity)
    room index; ("report_state", [*, roomId, reportId]) last strictly parsed owner view;
    ("report_ids", [*, roomId]) report index; ("report_todos" / "report_todo") pending
    conclusions per artifactVersion; ("report_artifacts", [*, roomId, reportId]) version
    counters and last confirmed snapshot; ("report_events" / "report_event") write-ahead
    submission ledgers; ("report_decides" / "report_decide") decision ledgers;
    ("report_candidates", [*, roomId]) local-only unverified candidates.

    Every mutating *_unlocked method must run inside the caller's Vault.group_write()
    transaction. Existing records of other kinds are never rewritten.
    """

    def __init__(self, store, now=time.time):
        self.store, self.now = store, now

    # -- low level -------------------------------------------------------------

    @staticmethod
    def _identity(identity):
        check(
            isinstance(identity, (list, tuple))
            and len(identity) == 3
            and all(type(x) is str and 0 < len(x) <= 256 for x in identity),
            "汇报身份无效",
        )
        return list(identity)

    def _put(self, kind, key, value):
        check(self.store.db.in_transaction, "群任务状态需在事务内保存")
        self.store.group_state(kind, key, value)

    def _drop(self, kind, key):
        check(self.store.db.in_transaction, "群任务状态需在事务内保存")
        self.store.group_drop(kind, key)

    def _index(self, kind, key, item):
        ids = list(self.store.group_state(kind, key) or [])
        if item not in ids:
            ids.append(item)
            self._put(kind, key, ids)
        return ids

    # -- room switch -----------------------------------------------------------

    def room(self, identity, room_id):
        identity = self._identity(identity)
        rec = self.store.group_state("report_room", [*identity, room_id])
        return dict(ROOM_DEFAULT, **rec) if rec else dict(ROOM_DEFAULT)

    def rooms(self, identity):
        identity = self._identity(identity)
        return list(self.store.group_state("report_rooms", identity) or [])

    def put_room_unlocked(self, identity, room_id, **fields):
        identity = self._identity(identity)
        rec = self.room(identity, room_id)
        check(set(fields) <= set(ROOM_DEFAULT), "汇报房间记录无效")
        rec.update(fields)
        self._put("report_room", [*identity, room_id], rec)
        self._index("report_rooms", identity, room_id)
        return rec

    # -- owner views -----------------------------------------------------------

    def state(self, identity, room_id, report_id):
        identity = self._identity(identity)
        rec = self.store.group_state("report_state", [*identity, room_id, report_id])
        if rec is None:
            return None
        return {"report": rec["report"], "seenAt": rec.get("seenAt", 0)}

    def states(self, identity, room_id):
        identity = self._identity(identity)
        out = []
        for report_id in self.store.group_state("report_ids", [*identity, room_id]) or []:
            rec = self.store.group_state("report_state", [*identity, room_id, report_id])
            if rec is not None:
                out.append((report_id, rec["report"]))
        return out

    def put_state_unlocked(self, identity, room_id, report_id, report, seen_at=None):
        identity = self._identity(identity)
        check(valid_id(report_id), "汇报编号无效")
        rec = {"report": report, "seenAt": self.now() if seen_at is None else seen_at}
        self._put("report_state", [*identity, room_id, report_id], rec)
        self._index("report_ids", [*identity, room_id], report_id)
        return rec

    # -- todos per artifactVersion --------------------------------------------

    def todos(self, identity, room_id, report_id):
        identity = self._identity(identity)
        out = []
        for version in self.store.group_state("report_todos", [*identity, room_id, report_id]) or []:
            rec = self.store.group_state("report_todo", [*identity, room_id, report_id, version])
            if rec is not None:
                out.append(rec)
        return sorted(out, key=lambda t: t["artifactVersion"])

    def todo(self, identity, room_id, report_id, artifact_version):
        identity = self._identity(identity)
        return self.store.group_state(
            "report_todo", [*identity, room_id, report_id, artifact_version]
        )

    def put_todo_unlocked(self, identity, room_id, report_id, todo):
        identity = self._identity(identity)
        version = todo["artifactVersion"]
        check(_int_ok(version, 1), "汇报工作版本无效")
        self._put("report_todo", [*identity, room_id, report_id, version], todo)
        self._index("report_todos", [*identity, room_id, report_id], version)
        return todo

    # -- artifacts -------------------------------------------------------------

    def artifacts(self, identity, room_id, report_id):
        identity = self._identity(identity)
        rec = self.store.group_state("report_artifacts", [*identity, room_id, report_id])
        return dict(ARTIFACTS_DEFAULT, **rec) if rec else dict(ARTIFACTS_DEFAULT)

    def put_artifacts_unlocked(self, identity, room_id, report_id, **fields):
        identity = self._identity(identity)
        rec = self.artifacts(identity, room_id, report_id)
        check(set(fields) <= set(ARTIFACTS_DEFAULT), "汇报版本记录无效")
        rec.update(fields)
        self._put("report_artifacts", [*identity, room_id, report_id], rec)
        return rec

    # -- submission ledgers ----------------------------------------------------

    def events(self, identity, room_id, report_id):
        identity = self._identity(identity)
        return list(self.store.group_state("report_events", [*identity, room_id, report_id]) or [])

    def event(self, identity, room_id, report_id, source_event_id):
        identity = self._identity(identity)
        return self.store.group_state(
            "report_event", [*identity, room_id, report_id, source_event_id]
        )

    def put_event_unlocked(self, identity, room_id, report_id, event):
        identity = self._identity(identity)
        sid = event["sourceEventId"]
        check(_source_event_ok(sid), "提交编号无效")
        self._put("report_event", [*identity, room_id, report_id, sid], event)
        self._index("report_events", [*identity, room_id, report_id], sid)
        return event

    # -- decision ledgers ------------------------------------------------------

    def decides(self, identity, room_id, report_id):
        identity = self._identity(identity)
        return list(self.store.group_state("report_decides", [*identity, room_id, report_id]) or [])

    def decide(self, identity, room_id, report_id, request_id):
        identity = self._identity(identity)
        return self.store.group_state(
            "report_decide", [*identity, room_id, report_id, request_id]
        )

    def put_decide_unlocked(self, identity, room_id, report_id, request):
        identity = self._identity(identity)
        rid = request["requestId"]
        check(_source_event_ok(rid), "提交编号无效")
        self._put("report_decide", [*identity, room_id, report_id, rid], request)
        self._index("report_decides", [*identity, room_id, report_id], rid)
        return request

    # -- local candidates ------------------------------------------------------

    def candidates(self, identity, room_id):
        identity = self._identity(identity)
        return [dict(c) for c in (self.store.group_state("report_candidates", [*identity, room_id]) or [])]

    def put_candidate_unlocked(self, identity, room_id, candidate):
        identity = self._identity(identity)
        rows = [dict(c) for c in (self.store.group_state("report_candidates", [*identity, room_id]) or [])]
        rows = [c for c in rows if c.get("reportId") != candidate.get("reportId")]
        rows.append(dict(candidate))
        self._put("report_candidates", [*identity, room_id], rows[-32:])
        return candidate

    # -- rollback and cleanup --------------------------------------------------

    def _report_ids(self, identity, room_id):
        return list(self.store.group_state("report_ids", [*identity, room_id]) or [])

    def clear_unsubmitted_unlocked(self, identity, room_id):
        """Drop unsent previews only: submitted keys and pending metadata stay."""
        identity = self._identity(identity)
        cleared = []
        for report_id in self._report_ids(identity, room_id):
            submitted = set()
            for sid in self.events(identity, room_id, report_id):
                ev = self.event(identity, room_id, report_id, sid)
                if ev is not None:
                    submitted.add(ev.get("artifactVersion"))
            for todo in self.todos(identity, room_id, report_id):
                if todo.get("state") != "pending" or todo.get("cleared"):
                    continue
                if todo["artifactVersion"] in submitted:
                    continue
                rec = dict(todo, payload=None, cleared=True, updatedAt=self.now())
                self.put_todo_unlocked(identity, room_id, report_id, rec)
                cleared.append((report_id, todo["artifactVersion"]))
        return cleared

    def clear_room(self, identity, room_id, disable=True):
        identity = self._identity(identity)
        with self.store.group_write():
            self.clear_unsubmitted_unlocked(identity, room_id)
            if disable and self.store.group_state("report_room", [*identity, room_id]):
                self.put_room_unlocked(identity, room_id, enabled=False)

    def revoke(self, identity):
        """Device revoked: disable scheduling, keep pending metadata and submitted keys."""
        identity = self._identity(identity)
        with self.store.group_write():
            for room_id in self.rooms(identity):
                self.clear_unsubmitted_unlocked(identity, room_id)
                if self.store.group_state("report_room", [*identity, room_id]):
                    self.put_room_unlocked(identity, room_id, enabled=False, available=False)

    def purge(self, identity, now=None):
        """Expired private previews are cleared; ledgers and pending metadata are kept."""
        identity = self._identity(identity)
        now_ms = int((self.now() if now is None else now) * 1000)
        out = {"cleared": [], "staged_expired": []}
        for room_id in self.rooms(identity):
            with self.store.group_write():
                for report_id in self._report_ids(identity, room_id):
                    st = self.state(identity, room_id, report_id)
                    if st is None:
                        continue
                    report = st["report"]
                    expired = (
                        report.get("state") == "expired"
                        or now_ms >= report.get("effectiveExpiresAtMs", 0)
                    )
                    if not expired:
                        continue
                    for todo in self.todos(identity, room_id, report_id):
                        if todo.get("state") == "pending" and not todo.get("cleared") and todo.get("payload"):
                            rec = dict(todo, payload=None, cleared=True, updatedAt=self.now())
                            self.put_todo_unlocked(identity, room_id, report_id, rec)
                            out["staged_expired"].append(report_id)
        return out
