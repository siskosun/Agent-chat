"""B05 private todo records and protocol validation.

Only the encrypted Vault holds drafts, original questions, material, audience and
sealed decision payloads. Nothing here touches Qt or the network.
"""

import hashlib
import re
import secrets
import time

from .common import Problem, check, pack, safe_text, valid_id

TODO_STATES = ("pending", "later", "accepted", "declined", "withdrawn", "done", "expired")
# Fixed per-state action order from the frozen halo contract (todoActionsByState).
TODO_ACTIONS = {
    "pending": ("reply", "useAgent", "later", "decline", "withdraw"),
    "later": ("reply", "useAgent", "decline", "withdraw"),
    "accepted": ("reply", "useAgent", "withdraw"),
    "declined": (),
    "withdrawn": (),
    "done": (),
    "expired": (),
}
DECIDE_ACTIONS = ("reply", "useAgent", "later", "decline", "withdraw")
RESULT_CODES = (
    "ok",
    "replayed",
    "conflict",
    "stale_revision",
    "denied",
    "closed",
    "expired",
    "invalid",
    "uncertain",
)
RETRY_BY_CODE = {
    "ok": "none",
    "replayed": "none",
    "conflict": "new_request_after_change",
    "stale_revision": "new_request_after_change",
    "denied": "none",
    "closed": "none",
    "expired": "none",
    "invalid": "none",
    "uncertain": "reconcile_receipt",
}
RECEIPT_STATES = ("unsubmitted", "checking", "delivered", "invalid")
REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
OUTCOME_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
ANSWER_LIMIT = 4096
TODO_KEYS = frozenset(
    {
        "todoId",
        "roomId",
        "topicId",
        "requestId",
        "ownerUid",
        "state",
        "revision",
        "expiresAtMs",
        "actions",
    }
)
TODO_OPTIONAL = frozenset({"publicSeq", "profileId"})
INBOX_KEYS = frozenset({"invitations", "waiting"})
WAITING_KEYS = frozenset({"uid", "expiresAtMs"})
RESULT_REQUIRED = frozenset({"requestId", "roomId", "topicId", "code", "revision", "retry"})
RESULT_KEYS = RESULT_REQUIRED | {"seq", "outcome"}
DECISION_KEYS = frozenset({"result", "invitation"})
RECEIPT_KEYS = frozenset({"jobId", "state", "seq"})
ROOM_DEFAULT = {
    "enabled": False,
    "available": True,
    "state": "unknown",
    "revision": 0,
    "label": "",
    "expiresAtMs": 0,
}
TERMINAL_STATES = ("declined", "withdrawn", "expired")

# B13 "my todos" on the desktop home: only minimal metadata ever reaches the home page.
HOME_STATES = ("pending", "later", "accepted")
HOME_TERMINAL = ("declined", "withdrawn", "expired", "done")
HOME_STATE_TEXT = {
    "pending": "待处理",
    "later": "已暂缓",
    "accepted": "待确认",
    "declined": "已拒发",
    "withdrawn": "已撤回",
    "expired": "已过期",
    "done": "已完成",
}
RESUME_STAGES = ("login", "codex", "session", "choose", "review", "blocked")
HOME_MIN_KEYS = frozenset(
    {"todoId", "roomId", "topicId", "state", "revision", "actions", "expiresAtMs"}
)
HOME_OPEN_LIMIT = 50
HOME_TODO_SHORT = 8
HOME_PROJECTION_KEYS = frozenset(
    {
        "todoId",
        "short",
        "roomId",
        "roomLabel",
        "roomShort",
        "topicId",
        "topicShort",
        "state",
        "stateText",
        "revision",
        "actions",
        "expiresAtMs",
        "publicSeq",
    }
)


def _utf8(value):
    try:
        value.encode("utf-8")
        return True
    except UnicodeEncodeError:
        return False


def _uid_ok(value):
    return (
        type(value) is str
        and 0 < len(value) <= 256
        and "\0" not in value
        and _utf8(value)
    )


def _profile_ok(value):
    return value is None or (type(value) is str and 0 < len(value) <= 64 and _utf8(value))


def reply_text(value):
    """Human answer text: 1..4096 code points, trimmed non-empty, no NUL/surrogates."""
    check(type(value) is str, "回复须为文字")
    check("\0" not in value and _utf8(value), "回复包含不可见控制字符")
    check(0 < len(value) <= ANSWER_LIMIT and value.strip() != "", f"回复须为 1–{ANSWER_LIMIT} 字")
    return safe_text(value, ANSWER_LIMIT)


def parse_todo(data):
    """Strict PrivateTodo projection; profileId is tolerated only if well formed."""
    check(
        isinstance(data, dict)
        and TODO_KEYS <= set(data) <= TODO_KEYS | TODO_OPTIONAL
        and valid_id(data["todoId"])
        and valid_id(data["roomId"])
        and valid_id(data["topicId"])
        and type(data["requestId"]) is str
        and REQUEST_ID_RE.fullmatch(data["requestId"]) is not None
        and _uid_ok(data["ownerUid"])
        and data["state"] in TODO_STATES
        and type(data["revision"]) is int
        and data["revision"] >= 1
        and type(data["expiresAtMs"]) is int
        and data["expiresAtMs"] >= 0
        and type(data["actions"]) is list
        and all(type(a) is str for a in data["actions"]),
        "待办格式错误",
    )
    check(
        "publicSeq" not in data
        or (type(data["publicSeq"]) is int and data["publicSeq"] >= 1),
        "待办格式错误",
    )
    check("profileId" not in data or _profile_ok(data["profileId"]), "待办格式错误")
    expected = list(TODO_ACTIONS[data["state"]])
    check(data["actions"] == expected, "待办动作与状态不符")
    todo = {
        "todoId": data["todoId"],
        "roomId": data["roomId"],
        "topicId": data["topicId"],
        "requestId": data["requestId"],
        "ownerUid": data["ownerUid"],
        "state": data["state"],
        "revision": data["revision"],
        "expiresAtMs": data["expiresAtMs"],
        "actions": expected,
    }
    if "publicSeq" in data:
        todo["publicSeq"] = data["publicSeq"]
    return todo


def parse_inbox(data):
    """Strict room_inbox envelope: caller's own PrivateTodo list plus optional waiting."""
    check(isinstance(data, dict) and set(data) == INBOX_KEYS, "待办列表格式错误")
    check(isinstance(data["invitations"], list), "待办列表格式错误")
    todos = [parse_todo(t) for t in data["invitations"]]
    check(len({t["todoId"] for t in todos}) == len(todos), "待办列表格式错误")
    waiting = data["waiting"]
    if waiting is not None:
        check(
            isinstance(waiting, dict)
            and set(waiting) == WAITING_KEYS
            and _uid_ok(waiting["uid"])
            and type(waiting["expiresAtMs"]) is int
            and waiting["expiresAtMs"] >= 0,
            "待办列表格式错误",
        )
        waiting = {"uid": waiting["uid"], "expiresAtMs": waiting["expiresAtMs"]}
    return {"todos": todos, "waiting": waiting}


def parse_home_inbox(data):
    """Strict room_inbox shape for the home page: own invitations plus waiting, nothing else."""
    inbox = parse_inbox(data)
    return {"invitations": inbox["todos"], "waiting": inbox["waiting"]}


def valid_home_todo(todo, identity, now_ms):
    """Only the logged-in employee's own live todos ever reach the home list."""
    if not isinstance(todo, dict):
        return False
    if not (
        isinstance(identity, (list, tuple))
        and len(identity) == 3
        and type(identity[1]) is str
        and identity[1]
    ):
        return False
    if todo.get("ownerUid") != identity[1]:
        return False
    if todo.get("state") not in HOME_STATES:
        return False
    expires = todo.get("expiresAtMs")
    if type(expires) is not int or expires <= 0 or now_ms >= expires:
        return False
    return all(valid_id(todo.get(k)) for k in ("todoId", "roomId", "topicId"))


def home_projection(todo, room_label, now_ms):
    """Minimal home row whitelist: never question, material, draft, answer or requestId."""
    if not isinstance(todo, dict) or todo.get("state") not in HOME_STATES:
        return None
    expires = todo.get("expiresAtMs")
    if type(expires) is not int or expires <= 0 or now_ms >= expires:
        return None
    if not all(valid_id(todo.get(k)) for k in ("todoId", "roomId", "topicId")):
        return None
    label = room_label if type(room_label) is str else ""
    row = {
        "todoId": todo["todoId"],
        "short": todo["todoId"][:HOME_TODO_SHORT],
        "roomId": todo["roomId"],
        "roomLabel": label,
        "roomShort": label[:HOME_TODO_SHORT],
        "topicId": todo["topicId"],
        "topicShort": todo["topicId"][:HOME_TODO_SHORT],
        "state": todo["state"],
        "stateText": HOME_STATE_TEXT.get(todo["state"], todo["state"]),
        "revision": todo.get("revision", 0),
        "actions": list(todo.get("actions") or []),
        "expiresAtMs": expires,
    }
    if type(todo.get("publicSeq")) is int and todo["publicSeq"] >= 1:
        row["publicSeq"] = todo["publicSeq"]
    return row


def resume_plan(connected, codex_ready, candidates, own, availability, now_ms, expires_at_ms):
    """Pure checklist for returning to the original question: only missing items, no side effects."""
    cands = [dict(c) for c in (candidates or []) if isinstance(c, dict)]
    out = {
        "stage": "",
        "missing": [],
        "candidates": cands,
        "selected": None,
        "reason": "",
        "availability": availability,
        "ai_allowed": False,
    }

    def done(stage, missing=(), reason="", selected=None):
        out.update(stage=stage, missing=list(missing), reason=reason, selected=selected)
        out["ai_allowed"] = bool(stage == "review" and availability == "online")
        return out

    if connected is not True:
        return done("login", ["login"], "请先连接星环茶室")
    if codex_ready is not True:
        return done(
            "codex",
            ["codex"],
            "请先打开 Codex 桌面端并登录，左下角显示「Codex CLI 就绪」后再试",
        )
    if own is not True:
        return done("blocked", [], "请核对本人待办")
    if type(expires_at_ms) is int and expires_at_ms > 0 and now_ms >= expires_at_ms:
        return done("blocked", [], "待办已过期")
    if availability == "revoked":
        return done("blocked", [], "授权已撤销，请重新连接星环茶室")
    if not cands:
        return done("session", ["session"], "还需：选择本次话题会话")
    if len(cands) > 1:
        return done("choose", [], "有多个可用会话，请手动选择本次要用的一个")
    return done("review", [], "", cands[0])


def parse_result(data):
    check(
        isinstance(data, dict)
        and RESULT_REQUIRED <= set(data) <= RESULT_KEYS
        and type(data["requestId"]) is str
        and REQUEST_ID_RE.fullmatch(data["requestId"]) is not None
        and valid_id(data["roomId"])
        and valid_id(data["topicId"])
        and data["code"] in RESULT_CODES
        and data["retry"] == RETRY_BY_CODE[data["code"]]
        and type(data["revision"]) is int
        and data["revision"] >= 1,
        "待办结果格式错误",
    )
    check("seq" not in data or (type(data["seq"]) is int and data["seq"] >= 1), "待办结果格式错误")
    check(
        "outcome" not in data
        or (
            type(data["outcome"]) is str
            and OUTCOME_RE.fullmatch(data["outcome"]) is not None
        ),
        "待办结果格式错误",
    )
    out = {k: data[k] for k in ("requestId", "roomId", "topicId", "code", "revision", "retry")}
    if "seq" in data:
        out["seq"] = data["seq"]
    if "outcome" in data:
        out["outcome"] = data["outcome"]
    return out


def parse_decision(data):
    check(isinstance(data, dict) and set(data) == DECISION_KEYS, "待办裁决格式错误")
    return {"result": parse_result(data["result"]), "invitation": parse_todo(data["invitation"])}


def parse_receipt(data):
    check(
        isinstance(data, dict)
        and {"jobId", "state"} <= set(data) <= RECEIPT_KEYS
        and valid_id(data["jobId"])
        and data["state"] in RECEIPT_STATES,
        "回执格式错误",
    )
    check(
        "seq" not in data
        or (data["state"] == "delivered" and type(data["seq"]) is int and data["seq"] >= 1),
        "回执格式错误",
    )
    out = {"jobId": data["jobId"], "state": data["state"]}
    if "seq" in data:
        out["seq"] = data["seq"]
    return out


def new_request_id():
    return "d" + secrets.token_hex(16)


def action_payload(action, text=None, agent_id=None):
    """Private decision payload stored sealed in the ledger for byte-identical replay."""
    check(action in DECIDE_ACTIONS, "无效的待办操作")
    if action == "reply":
        check(text is not None and agent_id is None, "回复请求无效")
        return {"text": reply_text(text)}
    if action == "useAgent":
        check(text is None, "代答请求无效")
        if agent_id is None:
            return {}
        check(valid_id(agent_id), "Agent 标识无效")
        return {"agentId": agent_id}
    check(text is None and agent_id is None, "待办操作无效")
    return {}


def decide_fields(room_id, todo_id, request_id, expected_revision, action, payload):
    """Strict room_decide body (without op). No draft/tid/threadId/reason ever appears."""
    check(valid_id(room_id) and valid_id(todo_id), "待办标识无效")
    check(type(request_id) is str and REQUEST_ID_RE.fullmatch(request_id), "提交编号无效")
    check(type(expected_revision) is int and expected_revision >= 1, "版本无效")
    check(action in DECIDE_ACTIONS, "无效的待办操作")
    check(isinstance(payload, dict) and set(payload) <= {"text", "agentId"}, "提交内容无效")
    fields = {
        "roomId": room_id,
        "agentsV2": True,
        "collabV1": True,
        "inviteId": todo_id,
        "requestId": request_id,
        "expectedRevision": expected_revision,
        "action": action,
    }
    if action == "reply":
        check(set(payload) == {"text"} and payload["text"] == reply_text(payload["text"]), "回复请求无效")
        fields["text"] = payload["text"]
    elif action == "useAgent":
        check(set(payload) <= {"agentId"}, "代答请求无效")
        if "agentId" in payload:
            check(valid_id(payload["agentId"]), "Agent 标识无效")
            fields["agentId"] = payload["agentId"]
    else:
        check(not payload, "待办操作无效")
    return fields


def decision_digest(fields):
    return hashlib.sha256(pack(fields)).hexdigest()


def staged_until(todo, room, device_until_ms=None):
    """Never later than the todo, room or device authorization expiry (milliseconds)."""
    values = []
    for value in (
        todo.get("expiresAtMs") if isinstance(todo, dict) else None,
        room.get("expiresAtMs") if isinstance(room, dict) else None,
        device_until_ms,
    ):
        if isinstance(value, int) and value > 0:
            values.append(value)
    return min(values) if values else 0


class InboxBook:
    """Vault records keyed by [site, uid, deviceId, roomId(, todoId|requestId|jobId)].

    Records: ("inbox_room", [*,roomId]) -> switch and room snapshot; ("inbox_todo",
    [*,todoId]) -> server PrivateTodo snapshot; ("inbox_local", [*,todoId]) -> private
    question/material/audience/draft/gen/publish; ("inbox_ledger", [*,requestId]) ->
    decision ledger with sealed payload until settled; ("inbox_job", [*,jobId]) -> AI
    path ledger; ("inbox_index", [*,roomId]) and ("inbox_rooms", identity) are internal
    digests-only indexes. Every mutating *_unlocked method must run inside the caller's
    Vault.group_write() transaction.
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
            "待办身份无效",
        )
        return list(identity)

    def _put(self, kind, key, value):
        check(self.store.db.in_transaction, "群任务状态需在事务内保存")
        self.store.group_state(kind, key, value)

    def _drop(self, kind, key):
        check(self.store.db.in_transaction, "群任务状态需在事务内保存")
        self.store.group_drop(kind, key)

    @staticmethod
    def _room_key(identity, room_id):
        return [*identity, room_id]

    @staticmethod
    def _todo_key(identity, room_id, todo_id):
        return [*identity, room_id, todo_id]

    def _index(self, identity, room_id):
        base = {"todos": [], "ledgers": [], "jobs": []}
        rec = self.store.group_state("inbox_index", [*identity, room_id])
        if rec:
            for k in base:
                if isinstance(rec.get(k), list):
                    base[k] = list(rec[k])
        return base

    def _put_index(self, identity, room_id, idx):
        self._put("inbox_index", [*identity, room_id], idx)

    def _remember_room(self, identity, room_id):
        rooms = list(self.store.group_state("inbox_rooms", list(identity)) or [])
        if room_id not in rooms:
            rooms = sorted(rooms + [room_id])
            self._put("inbox_rooms", list(identity), rooms)

    # -- room snapshot ---------------------------------------------------------

    def room(self, identity, room_id):
        identity = self._identity(identity)
        rec = self.store.group_state("inbox_room", self._room_key(identity, room_id))
        return dict(ROOM_DEFAULT, **rec) if rec else dict(ROOM_DEFAULT)

    def rooms(self, identity):
        identity = self._identity(identity)
        return list(self.store.group_state("inbox_rooms", identity) or [])

    def put_room_unlocked(self, identity, room_id, **fields):
        identity = self._identity(identity)
        rec = self.room(identity, room_id)
        allowed = set(ROOM_DEFAULT)
        check(set(fields) <= allowed, "待办房间记录无效")
        rec.update(fields)
        self._put("inbox_room", self._room_key(identity, room_id), rec)
        self._remember_room(identity, room_id)
        return rec

    # -- todos and private local state -----------------------------------------

    def todos(self, identity, room_id):
        identity = self._identity(identity)
        out = []
        for todo_id in self._index(identity, room_id)["todos"]:
            todo = self.store.group_state("inbox_todo", self._todo_key(identity, room_id, todo_id))
            if todo is not None:
                out.append(todo)
        return out

    def todo(self, identity, room_id, todo_id):
        identity = self._identity(identity)
        return self.store.group_state("inbox_todo", self._todo_key(identity, room_id, todo_id))

    def _local_or_default(self, identity, room_id, todo_id, empty=False):
        rec = {
            "question": None,
            "material": None,
            "audience": None,
            "draft": None,
            "gen": None,
            "publish": None,
        }
        if not empty:
            stored = self.store.group_state("inbox_local", self._todo_key(identity, room_id, todo_id))
            if stored:
                rec.update(stored)
        return rec

    def local(self, identity, room_id, todo_id):
        return self._local_or_default(self._identity(identity), room_id, todo_id)

    def put_local_unlocked(self, identity, room_id, todo_id, local):
        identity = self._identity(identity)
        rec = self._local_or_default(identity, room_id, todo_id)
        rec.update(local)
        self._put("inbox_local", self._todo_key(identity, room_id, todo_id), rec)
        return rec

    def put_todo_unlocked(self, identity, room_id, todo, seen_at=None):
        identity = self._identity(identity)
        rec = dict(todo)
        if seen_at is not None:
            rec["seenAt"] = seen_at
        self._put("inbox_todo", self._todo_key(identity, room_id, rec["todoId"]), rec)
        idx = self._index(identity, room_id)
        if rec["todoId"] not in idx["todos"]:
            idx["todos"].append(rec["todoId"])
            self._put_index(identity, room_id, idx)
        return rec

    def clear_todo_private_unlocked(
        self, identity, room_id, todo_id, fields=("draft", "gen", "question", "material")
    ):
        identity = self._identity(identity)
        stored = self.store.group_state("inbox_local", self._todo_key(identity, room_id, todo_id))
        if stored is None:
            return False
        local = self._local_or_default(identity, room_id, todo_id)
        return self._clear_private_unlocked(identity, room_id, todo_id, local, fields)

    def remove_todo_unlocked(self, identity, room_id, todo_id):
        """Forget one todo snapshot and its private local record; ledgers stay."""
        identity = self._identity(identity)
        self._drop("inbox_todo", self._todo_key(identity, room_id, todo_id))
        self._drop("inbox_local", self._todo_key(identity, room_id, todo_id))
        idx = self._index(identity, room_id)
        if todo_id in idx["todos"]:
            idx["todos"] = [t for t in idx["todos"] if t != todo_id]
            self._put_index(identity, room_id, idx)

    # -- ledgers ---------------------------------------------------------------

    def ledgers(self, identity, room_id):
        identity = self._identity(identity)
        out = []
        for request_id in self._index(identity, room_id)["ledgers"]:
            rec = self.store.group_state("inbox_ledger", self._todo_key(identity, room_id, request_id))
            if rec is not None:
                out.append((request_id, rec))
        return out

    def ledger(self, identity, room_id, request_id):
        identity = self._identity(identity)
        return self.store.group_state("inbox_ledger", self._todo_key(identity, room_id, request_id))

    def put_ledger_unlocked(self, identity, room_id, request_id, rec):
        identity = self._identity(identity)
        check(type(request_id) is str and REQUEST_ID_RE.fullmatch(request_id), "提交编号无效")
        self._put("inbox_ledger", self._todo_key(identity, room_id, request_id), rec)
        idx = self._index(identity, room_id)
        if request_id not in idx["ledgers"]:
            idx["ledgers"].append(request_id)
            self._put_index(identity, room_id, idx)
        return rec

    def ledgers_for(self, identity, room_id, todo_id):
        return [
            (rid, rec)
            for rid, rec in self.ledgers(identity, room_id)
            if rec.get("todoId") == todo_id
        ]

    def jobs(self, identity, room_id):
        identity = self._identity(identity)
        out = []
        for job_id in self._index(identity, room_id)["jobs"]:
            rec = self.store.group_state("inbox_job", self._todo_key(identity, room_id, job_id))
            if rec is not None:
                out.append((job_id, rec))
        return out

    def job(self, identity, room_id, job_id):
        identity = self._identity(identity)
        return self.store.group_state("inbox_job", self._todo_key(identity, room_id, job_id))

    def put_job_unlocked(self, identity, room_id, job_id, rec):
        identity = self._identity(identity)
        self._put("inbox_job", self._todo_key(identity, room_id, job_id), rec)
        idx = self._index(identity, room_id)
        if job_id not in idx["jobs"]:
            idx["jobs"].append(job_id)
            self._put_index(identity, room_id, idx)
        return rec

    def jobs_for_todo(self, identity, room_id, todo_id):
        return [(jid, rec) for jid, rec in self.jobs(identity, room_id) if rec.get("todoId") == todo_id]

    # -- merge server inbox ----------------------------------------------------

    def merge_unlocked(self, identity, room_id, inbox, now=None):
        """Merge one strictly parsed room_inbox answer; never guesses or sends."""
        identity = self._identity(identity)
        now = self.now() if now is None else now
        room = self.room(identity, room_id)
        changes = {"revision": False, "stale": [], "cleared": [], "removed": [], "done": []}
        seen = []
        for todo in inbox["todos"]:
            check(
                todo["roomId"] == room_id and todo["ownerUid"] == identity[1],
                "待办响应与本人身份不符",
            )
            todo_id = todo["todoId"]
            if todo["state"] == "done":
                if self.todo(identity, room_id, todo_id) is not None:
                    self.remove_todo_unlocked(identity, room_id, todo_id)
                    changes["done"].append(todo_id)
                continue
            seen.append(todo_id)
            old = self.todo(identity, room_id, todo_id)
            stored_local = self.store.group_state(
                "inbox_local", self._todo_key(identity, room_id, todo_id)
            )
            local = self._local_or_default(identity, room_id, todo_id, empty=stored_local is None)
            dirty = False
            if old and old["revision"] != todo["revision"]:
                changes["revision"] = True
                draft = local.get("draft")
                if draft:
                    if draft.get("origin") == "agent":
                        # Revision moved (interrupt/resume): the old agent draft is dead, never sent.
                        local["draft"] = None
                        local["gen"] = None
                        changes["cleared"].append(todo_id)
                        dirty = True
                    elif draft.get("baseRevision") != todo["revision"]:
                        draft["stale"] = True
                        changes["stale"].append(todo_id)
                        dirty = True
            pub = todo.get("publicSeq")
            if pub is not None:
                q = local.get("question")
                if not q or q.get("seq") != pub:
                    hit = next(
                        (e for e in (local.get("material") or []) if e.get("seq") == pub),
                        None,
                    )
                    if hit is not None:
                        local["question"] = {"seq": pub, "text": hit["text"]}
                        dirty = True
                    elif q and q.get("seq") != pub:
                        local["question"] = None
                        dirty = True
            audience = {
                "roomId": room_id,
                "label": room.get("label") or "",
                "topicId": todo["topicId"],
                "visibility": "room_public",
            }
            if local.get("audience") != audience:
                local["audience"] = audience
                dirty = True
            if todo["state"] in TERMINAL_STATES:
                if any(local.get(k) for k in ("draft", "gen", "question", "material")):
                    local.update(draft=None, gen=None, question=None, material=None)
                    dirty = True
                changes["cleared"].append(todo_id)
            if dirty or stored_local is None:
                self._put("inbox_local", self._todo_key(identity, room_id, todo_id), local)
            self._put("inbox_todo", self._todo_key(identity, room_id, todo_id), dict(todo, seenAt=now))
            idx = self._index(identity, room_id)
            if todo_id not in idx["todos"]:
                idx["todos"].append(todo_id)
                self._put_index(identity, room_id, idx)
        for todo_id in list(self._index(identity, room_id)["todos"]):
            if todo_id not in seen:
                self.remove_todo_unlocked(identity, room_id, todo_id)
                changes["removed"].append(todo_id)
        return changes

    # -- cleanup ---------------------------------------------------------------

    def _clear_private_unlocked(self, identity, room_id, todo_id, local, fields):
        dirty = False
        for key in fields:
            if local.get(key) is not None:
                local[key] = None
                dirty = True
        if dirty:
            self._put("inbox_local", self._todo_key(identity, room_id, todo_id), local)
        return dirty

    def purge_room_unlocked(self, identity, room_id, now=None, device_until_ms=None):
        """Clear expired private records; keep snapshots, ledgers and pending keys."""
        identity = self._identity(identity)
        now = self.now() if now is None else now
        room = self.room(identity, room_id)
        out = {"staged_expired": [], "cleared": []}
        device_cut = device_until_ms if isinstance(device_until_ms, int) and device_until_ms > 0 else 0
        room_cut = room.get("expiresAtMs") if isinstance(room.get("expiresAtMs"), int) else 0
        ended = room.get("state") == "ended"
        for todo_id in list(self._index(identity, room_id)["todos"]):
            todo = self.todo(identity, room_id, todo_id)
            if todo is None:
                continue
            stored = self.store.group_state("inbox_local", self._todo_key(identity, room_id, todo_id))
            if stored is None:
                continue
            local = self._local_or_default(identity, room_id, todo_id)
            expired = (
                ended
                or todo["state"] in TERMINAL_STATES
                or now * 1000 >= todo["expiresAtMs"]
                or (room_cut > 0 and now * 1000 >= room_cut)
                or (device_cut > 0 and now * 1000 >= device_cut)
            )
            if expired:
                had_draft = isinstance(local.get("draft"), dict)
                if self._clear_private_unlocked(
                    identity, room_id, todo_id, local, ("draft", "gen", "question", "material")
                ):
                    out["cleared"].append(todo_id)
                    if had_draft:
                        # The staged draft died with the todo/room/authorization: tell the user.
                        out["staged_expired"].append(todo_id)
                continue
            draft = local.get("draft")
            if isinstance(draft, dict):
                until = draft.get("stagedUntilMs")
                if isinstance(until, int) and until > 0 and now * 1000 >= until:
                    self._clear_private_unlocked(identity, room_id, todo_id, local, ("draft",))
                    out["staged_expired"].append(todo_id)
        return out

    def purge(self, identity, now=None, device_until_ms=None):
        """Open one short transaction per known room and purge expired private state."""
        identity = self._identity(identity)
        out = {"staged_expired": [], "cleared": []}
        for room_id in self.rooms(identity):
            with self.store.group_write():
                res = self.purge_room_unlocked(identity, room_id, now, device_until_ms)
            out["staged_expired"].extend(res["staged_expired"])
            out["cleared"].extend(res["cleared"])
        return out

    def clear_room(self, identity, room_id, disable=True):
        """Unbind / room unavailable: clear every private draft, keep ledger keys."""
        identity = self._identity(identity)
        with self.store.group_write():
            for todo_id in list(self._index(identity, room_id)["todos"]):
                if self.store.group_state("inbox_local", self._todo_key(identity, room_id, todo_id)) is None:
                    continue
                local = self._local_or_default(identity, room_id, todo_id)
                self._clear_private_unlocked(
                    identity, room_id, todo_id, local, ("draft", "gen", "question", "material")
                )
            if disable and self.store.group_state("inbox_room", self._room_key(identity, room_id)):
                self.put_room_unlocked(identity, room_id, enabled=False)
        return None

    def revoke(self, identity):
        """Device revoked: clear all private drafts and disable polling, keep ledgers."""
        identity = self._identity(identity)
        with self.store.group_write():
            for room_id in self.rooms(identity):
                for todo_id in list(self._index(identity, room_id)["todos"]):
                    if (
                        self.store.group_state(
                            "inbox_local", self._todo_key(identity, room_id, todo_id)
                        )
                        is None
                    ):
                        continue
                    local = self._local_or_default(identity, room_id, todo_id)
                    self._clear_private_unlocked(
                        identity, room_id, todo_id, local, ("draft", "gen", "question", "material")
                    )
                self.put_room_unlocked(identity, room_id, enabled=False, available=False)
        return None


class HomeBook:
    """Sealed 'home_open' target only: {roomId, todoId, topicId, at} keyed by [site, uid, device].

    Title, question, draft and answer are never stored here: the home list is re-read from
    the server on every login, start or poll, so a switched employee or revoked invitation
    disappears naturally. Old clients ignore the unknown record kind.
    """

    def __init__(self, store, now=time.time):
        self.store, self.now = store, now

    @staticmethod
    def _identity(identity):
        check(
            isinstance(identity, (list, tuple))
            and len(identity) == 3
            and all(type(x) is str and 0 < len(x) <= 256 for x in identity),
            "待办身份无效",
        )
        return list(identity)

    def open_target(self, identity):
        identity = self._identity(identity)
        rec = self.store.group_state("home_open", identity)
        if not isinstance(rec, dict):
            return None
        if not all(valid_id(rec.get(k)) for k in ("roomId", "todoId", "topicId")):
            return None
        at = rec.get("at")
        return {
            "roomId": rec["roomId"],
            "todoId": rec["todoId"],
            "topicId": rec["topicId"],
            "at": at if isinstance(at, (int, float)) else 0,
        }

    def set_open_unlocked(self, identity, room_id, todo_id, topic_id, at=None):
        identity = self._identity(identity)
        check(self.store.db.in_transaction, "群任务状态需在事务内保存")
        check(valid_id(room_id) and valid_id(todo_id) and valid_id(topic_id), "待办标识无效")
        rec = {
            "roomId": room_id,
            "todoId": todo_id,
            "topicId": topic_id,
            "at": self.now() if at is None else at,
        }
        self.store.group_state("home_open", identity, rec)
        return rec

    def clear_open_unlocked(self, identity):
        identity = self._identity(identity)
        check(self.store.db.in_transaction, "群任务状态需在事务内保存")
        self.store.group_drop("home_open", identity)

    def clear_identity(self, identity):
        identity = self._identity(identity)
        with self.store.group_write():
            self.store.group_drop("home_open", identity)

    def purge(self, identity, now=None, valid=None):
        """Drop the stored target when it expired or is no longer valid for this identity."""
        rec = self.open_target(identity)
        if rec is None:
            return False
        expired = valid is False
        if callable(valid):
            expired = not bool(valid(rec))
        if expired:
            self.clear_identity(identity)
            return True
        return False
