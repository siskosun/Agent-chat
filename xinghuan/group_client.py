"""Group sessions. V1 uses one legacy binding; agentsV2 uses independent roomId+agentId bindings."""

import hashlib
import secrets
import time
from concurrent.futures import Future
from copy import copy, deepcopy
from threading import Thread

from .common import Offline, Problem, check, pack, safe_text, valid_id
from .core import WAIT_LIMIT
from .group_inbox import (
    DECIDE_ACTIONS,
    HOME_OPEN_LIMIT,
    TERMINAL_STATES,
    HomeBook,
    InboxBook,
    action_payload,
    decide_fields,
    decision_digest,
    home_projection,
    new_request_id,
    parse_decision,
    parse_home_inbox,
    parse_inbox,
    parse_receipt,
    reply_text,
    resume_plan,
    staged_until,
    valid_home_todo,
)
from .group_report import (
    DECIDE_CODES,
    DECIDE_REFUSAL_CODES,
    REPORT_CHOICE,
    REPORT_DECIDE_INTERVAL,
    REPORT_INTERVAL,
    REPORT_LIMITS,
    REPORT_MODE_TEXT,
    REPORT_OUTBOUND_TEXT,
    REPORT_PHASES,
    REPORT_RECEIPT_INTERVAL,
    REPORT_TERMINAL_BASES,
    REPORT_TRIGGER_TEXT,
    SUBMIT_REFUSALS,
    ReportBook,
    build_summary,
    can_submit,
    cross_check_receipt,
    manual_approval_allowed,
    new_source_event_id,
    parse_decide_result,
    parse_receipt_query,
    parse_report_view,
    parse_submit_response,
    render_preview,
    validate_summary,
    would_select,
)
from .group_turn import Draft, GroupTurn, Reason, Status, role_text, validate_job
from .tea import Disconnected, Gone, Refused
from .topic_binding import (
    AVAILABILITY,
    PRIORITY,
    TopicBook,
    aggregate_availability,
    detect_new_threads,
    gate_message,
    short_topic,
)

CLAIM_LIMIT = 300  # M08 starts the lease on the first room_poll, not on begin.
POLL_INTERVAL = 3  # Idle poll spacing; each agentsV2 binding is polled on its own schedule.
WATCH_INTERVAL = 3  # New-session detection is throttled and read-only.
AVAIL_INTERVAL = 15  # Collab bindings re-read availability at a quiet pace.
INBOX_INTERVAL = 5  # B05 room_inbox poll spacing per enabled room.
RECEIPT_INTERVAL = 5  # B05 room_receipt / unresolved decision replay spacing.
HOME_LIST_INTERVAL = 30  # B13 home todo list read-only poll spacing.
HOME_AGENTS_INTERVAL = 15  # B13 home room_agents availability poll spacing.
HOME_INBOX_INTERVAL = 10  # B13 home room_inbox read-only poll spacing.
HOME_KINDS = ("home_list", "home_agents", "home_inbox")
REQUEST_TIMEOUT = 15  # A decision without any answer is treated as unknown after this.
# Fixed refusal texts raised by tea.API.post / Tea.call at the transport or request layer
# (400/403/422 before any 2xx answer, or no connected device): the server proved it did not
# execute the decision, so a room_decide may be settled as rejected and never replayed.
# Every other Problem (409-style uncertainty, tea.API.post's 200-response checks such as
# "茶室返回格式错误" / "茶室返回内容过长", or any future post-answer text) may have arrived
# after the server already applied the decision and must stay unknown with its request id.
DECIDE_REFUSALS = frozenset(
    {
        "茶室请求被拒绝",
        "茶室拒绝了本次操作，请核对人员及设备权限",
        "请核对本机时间和邀请有效期",
        "请先连接星环茶室",
    }
)
ALIASES = ("A", "B", "C", "D", "E", "F")
V2_ROOM_KEYS = frozenset({"roomId", "label", "state", "revision", "expiresAtMs"})
V2_AGENT_KEYS = frozenset(
    {"agentId", "alias", "roleText", "state", "position", "boundHere", "legacy"}
)
TOPIC_OPS = ("topic_probe", "topic_bind", "topic_use", "topic_watch")
TODO_OPS = (
    "todo_enable",
    "todo_select",
    "todo_save",
    "todo_auto",
    "todo_decide",
    "todo_reconcile",
)
REPORT_OPS = (
    "report_enable",
    "report_select",
    "report_prepare",
    "report_reject",
    "report_confirm",
    "report_mode",
    "report_stop",
    "report_plan_confirm",
    "report_plan_withdraw",
    "report_reconcile",
)
REPORT_QUEUE_KINDS = ("report_get", "report_submit", "report_receipt", "report_decide")
REPORT_DEFAULT_VIEW = {
    "enabled": False,
    "available": True,
    "selected": None,
    "reports": [],
    "detail": None,
    "todos": [],
    "preview": "",
    "plan": None,
    "authored": [],
    "notice": "",
    "limits": REPORT_LIMITS,
    "actions": {
        "can_toggle": False,
        "can_prepare": False,
        "can_confirm": False,
        "can_reject": False,
        "can_mode": False,
        "can_stop": False,
        "can_reconcile": False,
        "can_confirm_plan": False,
        "can_withdraw_plan": False,
    },
}
COLLAB_ROW_KEYS = V2_AGENT_KEYS | {"displayName", "topicId", "availability", "lastSeenAt"}
COLLAB_BIND_KEYS = frozenset(
    {
        "ok",
        "agentId",
        "agentsV2",
        "collabV1",
        "displayName",
        "topicId",
        "boundHere",
        "availability",
        "lastSeenAt",
    }
)
NO_PROFILE = frozenset({"profileId"})
REPORT_SUBMIT_MESSAGES = {
    "conflict": "同一提交编号内容不一致，保留原提交记录，请重新准备",
    "stopped": "约定已停发，未发送",
    "frozen": "约定已冻结（作者/群变更），未发送，请到网页核对",
    "expired": "约定已到期，未发送",
    "stale_policy": "汇报策略已变化",
    "stale_event": "时间顺序已过期",
    "invalid": "请求未通过服务端校验，未发送",
    "forbidden": "无权提交该汇报约定，未发送",
}
REPORT_DECIDE_MESSAGES = {
    "ok": "已调整汇报约定",
    "stopped": "约定已停发（停止汇报不停止工作）",
    "review_required": "已收紧为先预览：需本人逐条确认后才分享",
    "replace_review": "已收紧为先预览：需本人逐条确认后才分享",
    "frozen": "约定已冻结（作者/群变更），已停止自动外发，请到网页核对",
    "confirm_required": "扩大自动分享需本人确认",
    "confirmed": "已确认扩大",
    "withdrawn": "已撤回待确认方案",
    "revoked": "授权已变更，约定已停发",
    "conflict": "同一请求编号内容不一致，请核对后重新调整",
    "denied": "服务端不允许该操作，请核对当前状态",
    "unauthorized": "服务端不允许该操作，请核对当前状态",
    "stale_revision": "约定版本已变化，请刷新后重新确认",
    "expired": "约定已到期或方案已过期，请刷新",
    "no_pending": "没有待确认的方案，已刷新",
    "invalid": "请求无效，请核对后重试",
    "unavailable": "服务端未接受本次调整，请刷新后重新确认",
    "forbidden": "房间已暂停、已结束或无权调整，本次调整被拒绝，请刷新后重试",
    "not_found": "服务端未找到该汇报约定，请刷新后核对",
    "group_changed": "群成员或基线已变化，请到网页核对约定",
    "author_denied": "作者许可不满足，请到网页核对约定",
    "task_denied": "任务归属不成立，请到网页核对约定",
    "policy_denied": "房间策略收紧，不允许该调整，请到网页核对约定",
}


def problem_code(exc):
    code = getattr(exc, "code", "")
    return code if type(code) is str else ""


def _valid_display(value):
    return type(value) is str and 0 < len(value) <= 80


def parse_agent_row(a):
    """Strict halo B03 expanded agent row; profileId is tolerated and ignored."""
    check(
        isinstance(a, dict)
        and COLLAB_ROW_KEYS <= set(a) <= COLLAB_ROW_KEYS | NO_PROFILE
        and valid_id(a["agentId"])
        and a["alias"] in ALIASES
        and type(a["roleText"]) is str
        and isinstance(a["state"], str)
        and type(a["position"]) is int
        and type(a["boundHere"]) is bool
        and type(a["legacy"]) is bool
        and _valid_display(a["displayName"])
        and (a["topicId"] is None or valid_id(a["topicId"]))
        and a["availability"] in AVAILABILITY
        and (a["lastSeenAt"] is None or type(a["lastSeenAt"]) is int),
        "房间格式错误",
    )
    check(
        "profileId" not in a or a["profileId"] is None or _valid_display(a["profileId"]),
        "房间格式错误",
    )
    return {k: a[k] for k in (*sorted(V2_AGENT_KEYS), "displayName", "topicId", "availability", "lastSeenAt")}


def parse_bind(data, topic_id):
    """Strict halo B03 bind response for the topic that was requested."""
    check(
        isinstance(data, dict)
        and COLLAB_BIND_KEYS <= set(data) <= COLLAB_BIND_KEYS | NO_PROFILE
        and data["ok"] is True
        and data["agentsV2"] is True
        and data["collabV1"] is True
        and valid_id(data["agentId"])
        and _valid_display(data["displayName"])
        and data["topicId"] == topic_id
        and (topic_id is None or valid_id(topic_id))
        and data["boundHere"] is True
        and data["availability"] in AVAILABILITY
        and (data["lastSeenAt"] is None or type(data["lastSeenAt"]) is int),
        "绑定响应无效",
    )
    check(
        "profileId" not in data or data["profileId"] is None or _valid_display(data["profileId"]),
        "绑定响应无效",
    )
    return {
        "agentId": data["agentId"],
        "displayName": data["displayName"],
        "topicId": data["topicId"],
        "availability": data["availability"],
        "lastSeenAt": data["lastSeenAt"],
    }


def v2_rooms(rooms):
    return isinstance(rooms, list) and all(
        isinstance(r, dict)
        and set(r) == V2_ROOM_KEYS
        and isinstance(r["label"], str)
        and isinstance(r["roomId"], str)
        and 0 < len(r["roomId"]) <= 256
        and r["state"] in ("active", "paused")
        and type(r["revision"]) is int
        and 0 < r["expiresAtMs"] < 4102444800000
        for r in rooms
    )


def reserved(store, tid, client=None):
    # A thread holding an active or unreconciled work attempt (T06) is excluded everywhere.
    if store.group_state("work_thread", tid):
        return True
    binding = store.group_state("desktop", "binding")
    if binding and not binding.get("stop") and binding["tid"] == tid:
        return True
    # agentsV2 bindings reserve their thread until unbinding removes the record,
    # including local stops that still wait for the server and pending reservations.
    agents = store.group_state("agents", "bindings") or {}
    if any(isinstance(b, dict) and b.get("tid") == tid for b in agents.values()):
        return True
    # A confirmed per-topic local session (or a pending topic reservation) occupies its thread
    # for every entry: V1 bind, V2 bind, another topic and the thread picker.
    if store.group_state("thread_topic", tid):
        return True
    owner = store.group_state("thread", tid)
    if not owner or "end" in store.group_state("job", owner):
        return False
    # Only M03 can record a verified end. A blocked status alone proves nothing.
    if client is not None:
        GroupTurn(store, client).tick(tid)
        return "end" not in store.group_state("job", owner)
    return True


def background(call):
    future = Future()

    def run():
        try:
            future.set_result(call())
        except Exception as exc:  # noqa: BLE001 - transport failures belong to the writer
            future.set_exception(exc)

    Thread(target=run, daemon=True, name="group-http").start()
    return future


class GroupClient:
    def __init__(self, engine, clock=time.time, submit=background, stopped=lambda: False):
        self.engine, self.tea, self.store = engine, engine.tea, engine.store
        self.now, self.submit, self.stopped = clock, submit, stopped
        self.turn = GroupTurn(self.store, engine.client, clock)
        self.binding = self.store.group_state("desktop", "binding") or {}
        self.protocol = "v1" if self.binding else None
        self.probing = False
        self.v2 = None
        self.identity = None
        self.rooms = []
        self.auto = False
        self.auto_fence = None
        self.switch = None
        self.pending = None
        self.message = ""
        self.notice = ""
        self.retry = self.due = 0
        self.action = None
        # B13 home "my todos": explicit local switch; off by default so old flows stay inert.
        self.home_watch = False
        self.homebook = HomeBook(self.store, self.now)
        agents = self.store.group_state("agents", "bindings") or {}
        if agents:
            self.protocol = "v2"
            self.v2 = AgentsClient(self, agents)

    def save(self):
        with self.store.group_write():
            self.store.group_state("desktop", "binding", self.binding)

    def active(self):
        return bool(
            self.binding
            or self.pending
            or self.probing
            or self._home_active()
            or (self.v2 is not None and self.v2.active())
        )

    def _home_active(self):
        """Keeps the Service worker ticking at a short interval while the home list is on."""
        if not (self.home_watch and self.tea.connected and self.tea.info):
            return False
        if self.protocol == "v1":
            return False
        if self.protocol == "v2" and self.v2 is not None:
            return bool(self.v2.home_enabled)
        return True

    def wake(self):
        """Login/sync succeeded: let the read-only home poll start without bypassing auth."""
        self.retry = 0
        self.due = 0
        if self.v2 is not None:
            self.v2.retry = 0
            self.v2.home_due = 0
            self.v2.due = 0

    def home_revoke(self):
        """Device revoked/disconnected: clear the current identity's home memory and target."""
        ident = self.identity
        if isinstance(ident, list) and len(ident) == 3:
            try:
                self.homebook.clear_identity(ident)
            except Problem:
                pass
        self._home_reset_memory()

    def _home_reset_memory(self):
        if self.v2 is not None:
            self.v2._home_clear_memory()

    def _home_identity_reset(self, identity):
        """Employee switched: drop the previous identity's home memory and sealed target."""
        if not (isinstance(identity, (list, tuple)) and len(identity) == 3):
            return
        try:
            self.homebook.clear_identity(list(identity))
        except Problem:
            pass
        self._home_reset_memory()

    def unbind_all(self):
        if self.protocol == "v2":
            # A device with nothing bound yet (or already released) must still be revocable:
            # only ask the agentsV2 client to stop when it actually holds bindings.
            if self.v2 is not None and self.v2.bindings:
                self.v2.command("unbind")
        elif self.binding:
            self.command("unbind")
        self.home_revoke()

    def view(self):
        if self.protocol == "v2":
            return self.v2.view()
        b = self.binding
        if b and (not self.tea.info or self.identity != b["identity"]):
            return {
                "label": b["label"],
                "slot": b["slot"],
                "stopping": b.get("stop", False),
                "roomId": b.get("roomId"),
                "auto": False,
                "mode": "review",
                "switching": False,
                "busy": True,
                "home": self._home_view(),
                "message": "本机已停止，等待核实身份后通知服务器"
                if b.get("stop")
                else "尚未核实身份，仅可在本机解绑",
            }
        job = b.get("job", {})
        return deepcopy(
            {
                "rooms": self.rooms,
                "home": self._home_view(),
                "message": self.message or self.notice,
                "auto": self.auto,
                "mode": "auto" if self.auto else "review",
                "roomId": b.get("roomId"),
                "switching": bool(
                    self.switch or self.pending and self.pending[0] == "room_mode"
                ),
                "label": b.get("label"),
                "slot": b.get("slot"),
                "stopping": b.get("stop", False),
                "phase": b.get("phase"),
                "draft": b.get("draft", ""),
                "events": job.get("events", []),
                "jid": job.get("jobId"),
                "busy": bool(
                    self.action
                    or self.switch
                    or self.pending
                    and (self.pending[0] != "room_poll" or self.pending[1])
                ),
            }
        )

    def authorize(self):
        d = self.tea.config
        if not self.tea.connected:
            if self.binding or self.v2 is not None and self.v2.bindings:
                self.turn.reasons.append(Reason.AUTH)
            self.reset()
            return False
        if not self.tea.info:
            return False
        identity = [d["site"], d["uid"], d["id"]]
        if self.identity != identity:
            previous = self.identity
            if (
                self.identity
                or self.binding
                and self.binding["identity"] != identity
                or self.v2 is not None
                and any(b.get("identity") != identity for b in self.v2.bindings.values())
            ):
                self.turn.reasons.append(Reason.AUTH)
                self.reset()
            if previous is not None and previous != identity:
                # Employee or device changed: drop the previous identity's home target and rows.
                self._home_identity_reset(previous)
            self.identity = identity
        return True

    def reset(self, message=""):
        if self.binding:
            self.invalidate()
            self.binding = {}
            self.save()
        if self.v2 is not None:
            self.v2.reset(message)
        else:
            self._home_reset_memory()
        self.rooms = []
        self.auto = False
        self.auto_fence = None
        self.switch = None
        self.identity = self.action = self.pending = None
        self.probing = False
        self.message = message
        self.notice = ""
        self.due = self.retry = 0
        # A cleared legacy binding must not pin this process to V1: the next refresh
        # re-probes agentsV2, and falls back to the legacy list when unsupported.
        if self.protocol == "v1" and not (self.v2 is not None and self.v2.bindings):
            self.protocol = None

    # -- B13 home "my todos" (local switch, read-only polling, navigation only) -------

    def _home_watch_cmd(self, args):
        on = args.get("on")
        check(type(on) is bool, "无效的首页待办开关")
        self.home_watch = on
        if self.v2 is not None:
            self.v2.home_enabled = on
            if on:
                self.v2.home_due = 0
                self.v2.retry = 0
                self.v2.due = 0
            else:
                self.v2._home_clear_memory(keep_open=True)
        if on:
            self.due = 0
            self.retry = 0

    def _home_refresh_cmd(self):
        check(self.authorize(), "请先连接星环茶室")
        if self.protocol == "v2" and self.v2 is not None:
            self.v2.home_due = 0
            for meta in self.v2.home_rooms.values():
                meta["agents_due"] = 0
                meta["inbox_due"] = 0
                meta["blocked_until_list"] = False
            self.v2.due = 0
            return
        if self.home_watch and not self.pending:
            self.due = 0

    def _home_open_cmd(self, args):
        check(not self.stopped(), "本机已停止")
        room_id, todo_id = args.get("roomId"), args.get("todoId")
        check(valid_id(room_id) and valid_id(todo_id), "待办标识无效")
        if not self.authorize():
            # Not connected yet: only guide the employee to the existing login button.
            return {"stage": "login", "roomId": room_id, "todoId": todo_id, "missing": ["login"]}
        if self.protocol != "v2" or self.v2 is None:
            raise Problem("待办已变化，请刷新")
        return self.v2._home_open(room_id, todo_id, key=args.get("key"))

    def _home_view(self):
        if self.protocol == "v2" and self.v2 is not None:
            return self.v2._home_view()
        connected = bool(self.tea.connected and self.tea.info)
        notice = "当前服务端未启用话题协作，首页待办不可用" if self.protocol == "v1" else ""
        return {
            "enabled": False,
            "supported": False,
            "connected": connected,
            "offline": False,
            "rows": [],
            "open": None,
            "restore": None,
            "notice": notice,
        }

    def invalidate(self):
        b = self.binding
        if b.get("job"):
            job = b["job"]
            # A failure submission or expired claim can be followed by a pause
            # and resume between polls. Preserve one exact-end check, not more wait time.
            if "retiring" in b and (
                (b.get("attempted") and b["result"]["status"] == "failed")
                or self.now() >= b.get("deadline", float("inf"))
            ):
                b["retiring"]["recheck"] = True
            if b["phase"] in ("running", "preview") or (
                b["phase"] == "sending" and self.store.group_state("job", job["jobId"])
            ):
                b.setdefault("retiring", {"jobId": job["jobId"], "revision": job["revision"]})
            self.turn.discard(b["roomId"], job["revision"])
        for key in ("job", "phase", "draft", "result", "attempted", "deadline"):
            b.pop(key, None)
        self.action = None

    def reconcile(self):
        """Only the invalidated intent on this binding can advance its anchor."""
        b = self.binding
        old = b["retiring"]
        tid, rid, jid = b["tid"], b["roomId"], old["jobId"]
        expected = {
            "tid": tid,
            "roomId": rid,
            "slot": b["slot"],
            "jobId": jid,
            "revision": old["revision"],
        }

        def read_owner():
            row = self.store.group_state("job", jid)
            room = self.store.group_state("room", rid)
            if (
                row
                and room
                and self.store.group_state("thread", tid) == room.get("job") == jid
                and room["discarded"] >= old["revision"]
                and row["key"] == expected
                and b["anchor"] in (row["anchor"], row.get("end"))
                and "draft" not in row
            ):
                return row

        recheck = old.pop("recheck", False)
        prior = read_owner()
        if prior and "end" not in prior and (recheck or self.now() < old["until"]):
            result = self.turn.tick(tid)
            if result != Status.DISCARDED:
                self.turn.reasons.append(Reason.UNKNOWN)
                return Status.PAUSED
            prior = read_owner()
        if not prior:
            self.turn.reasons.append(Reason.ANCHOR)
            return Status.PAUSED
        if self.now() >= old["until"] and not (recheck and "end" in prior):
            self.turn.reasons.append(Reason.TIMEOUT)
            return Status.PAUSED
        if "end" not in prior:
            if prior["state"] != Status.WAITING.value:
                return Status.PAUSED
            self.turn.reasons.append(Reason.BUSY)
            return Status.WAITING
        b["anchor"] = prior["end"]
        del b["retiring"]
        return Status.DISCARDED

    def request(self, op, **fields):
        tea = copy(self.tea)
        tea.config = dict(self.tea.config)
        decision = self.action
        self.action = None
        wire = "room_bind" if op == "room_mode" else op
        self.pending = (op, decision, self.now(), self.submit(lambda: tea.call(wire, **fields)))

    def automatic(self, job):
        return self.auto and job["jobId"] != self.auto_fence

    def command(self, op, **args):
        if op == "home_watch":
            return self._home_watch_cmd(args)
        if op == "home_refresh":
            return self._home_refresh_cmd()
        if op == "home_open":
            return self._home_open_cmd(args)
        if self.protocol == "v2":
            return self.v2.command(op, **args)
        check(op not in TOPIC_OPS and op not in TODO_OPS and op not in REPORT_OPS, "请先刷新房间")
        b = self.binding
        if op in ("mode", "bind", "unbind"):
            self.notice = ""
        if op == "unbind" and b:
            self.invalidate()
            self.auto = False
            self.auto_fence = None
            self.switch = None
            b["stop"] = True
            self.save()
            self.message = "本机已停止，等待通知服务器"
            self.due = 0
            return
        check(self.authorize(), "请先连接星环茶室")
        b = self.binding
        if op == "mode":
            check(b, "请先绑定房间")
            check(not b.get("stop"), "本机已停止，请先解绑")
            check(self.now() * 1000 < b["expiresAtMs"], "房间已到期，请刷新绑定")
            check(not self.view()["busy"], "请等待上次操作完成")
            mode = args.get("mode")
            check(mode in ("auto", "review"), "无效的切换模式")
            check(mode != "auto" or args.get("confirm") is True, "切换为自动讨论需再次确认")
            check(
                args.get("roomId") == b.get("roomId")
                and args.get("slot") == b.get("slot")
                and b.get("slot") in ("A", "B"),
                "请核对房间和本人槽位",
            )
            d = self.tea.config
            identity = b.get("identity")
            check(
                isinstance(identity, list)
                and identity == self.identity == [d.get("site"), d.get("uid"), d.get("id")]
                and d.get("id") == identity[2]
                and d.get("uid") == identity[1],
                "请核对本人身份和设备",
            )
            if mode == ("auto" if self.auto else "review"):
                self.message = "当前已是" + ("自动讨论" if self.auto else "逐条确认")
                return
            if mode == "review":
                # Stop an automatic public send that has not yet reached the wire.
                self.auto = False
                self.auto_fence = None
                if (
                    b.get("phase") == "sending"
                    and (b.get("result") or {}).get("status") == "ok"
                    and not b.get("attempted")
                ):
                    b["phase"] = "preview"
                    b["draft"] = b["result"].get("text", "")
                    b.pop("result", None)
                    self.save()
                self.message = self.notice = "已切回逐条确认"
            else:
                self.message = self.notice = "正在同步自动讨论，服务器确认后生效"
            self.switch = mode
            return
        check(not self.view()["busy"], "请等待上次操作完成")
        if op == "refresh" and not b:
            if self.protocol == "v1":
                self.request("room_list")
            else:
                self.probing = True
                self.request("room_list", agentsV2=True)
        elif op == "bind" and not b:
            room = args["room"]
            tid = args["tid"]
            check(
                room in self.rooms
                and room["expiresAtMs"] > self.now() * 1000
                and args["consent"] is True,
                "请核对房间和授权",
            )
            check(
                valid_id(tid)
                and not reserved(self.store, tid, self.engine.client)
                and all(r.terminal or tid not in r.targets.values() for r in self.engine.rooms.values()),
                "会话已占用",
            )
            _, turns = self.engine.client.snapshot(tid)
            check(
                turns and turns[0]["status"] == "completed" and valid_id(turns[0]["id"]),
                "请选择空闲会话",
            )
            owner = self.store.group_state("thread", tid)
            room_state = self.store.group_state("room", room["roomId"]) or {}
            check(
                not owner or self.store.group_state("job", owner).get("end") == turns[0]["id"],
                "群会话锚点已变化，请选择专用会话",
            )
            check(
                "job" not in room_state or room_state["job"] == owner, "请使用此房间原先绑定的专用会话"
            )
            self.auto = args.get("auto") is True
            self.binding = dict(
                room, identity=self.identity, tid=tid, anchor=turns[0]["id"], binding=True
            )
            self.save()
            self.request(
                "room_bind",
                roomId=room["roomId"],
                slot=room["slot"],
                consent=True,
                mode="auto" if self.auto else "review",
            )
        else:
            phase = b.get("phase")
            check(
                phase in ("confirm", "preview")
                and args.get("jid") == b["job"]["jobId"]
                and op in ("accept", "decline"),
                "任务已变化",
            )
            self.action = (op, phase, args.get("text", ""))
            self.due = 0

    def tick(self):
        if self.protocol == "v2":
            return self.v2.tick()
        if self.stopped() or not self.authorize():
            return
        b = self.binding
        if (
            self.home_watch
            and self.protocol is None
            and not b
            and not self.pending
            and self.now() >= self.due
        ):
            # Home list needs the agentsV2 protocol; probe read-only once, never auto-bind.
            self.probing = True
            self.request("room_list", agentsV2=True)
            return
        if b and self.now() * 1000 >= b["expiresAtMs"]:
            self.reset("房间已到期")
            return
        if self.pending:
            op, decision, started, future = self.pending
            if not future.done():
                return
            self.pending = None
            if b.get("stop") and op != "room_unbind":
                return
            try:
                data = future.result()
                self.receive(op, data, decision, started)
                self.retry = 0
            except Disconnected:
                self.turn.reasons.append(Reason.AUTH)
                self.reset("设备授权已失效")
                self.tea.save({})
            except (Offline, OSError):
                self.retry = min(30, self.retry * 2 or 3)
                self.due = self.now() + self.retry
                if self.probing:
                    self.probing = False
                    self.message = "网络异常，请刷新"
                    self.notice = ""
                elif op == "room_mode":
                    self.switch = None
                    self.auto = False
                    self.auto_fence = None
                    self.message = self.notice = "网络异常，模式未同步，本机保持逐条确认"
                else:
                    self.message = "网络异常，稍后重试" if b else "网络异常，请刷新"
                    self.notice = ""
            except (Problem, KeyError, ValueError, TypeError, IndexError, AttributeError):
                if self.probing:
                    # A V1-only server rejects the unknown agentsV2 field; fall back to V1.
                    self.probing = False
                    self.request("room_list")
                elif op == "room_mode":
                    # A rejected mode sync must not unbind or discard the room.
                    self.switch = None
                    self.auto = False
                    self.auto_fence = None
                    self.due = 0
                    self.message = self.notice = "服务器未接受模式切换，本机保持逐条确认"
                else:
                    self.reset("房间不可用，请刷新并核对权限或服务器版本")
            return
        if not b:
            return
        if self.switch and not b.get("stop"):
            self.request(
                "room_mode",
                roomId=b["roomId"],
                slot=b["slot"],
                consent=True,
                mode=self.switch,
            )
            return
        if self.now() < self.due:
            return
        if b.get("stop"):
            self.request("room_unbind", roomId=b["roomId"])
        else:
            self.request("room_poll", roomId=b["roomId"])

    def close_result(self):
        b = self.binding
        b["done"] = b["job"]["jobId"]
        if "retiring" in b and b["result"]["status"] == "failed":
            # M08 pauses atomically with failure. Resume still needs the exact old end.
            b["retiring"].pop("until", None)
        for key in ("job", "phase", "result", "attempted", "deadline"):
            b.pop(key, None)

    def receive(self, op, data, decision, started):
        b = self.binding
        self.message = ""
        if op == "room_list":
            if self.probing:
                self.probing = False
                if isinstance(data, dict) and data.get("agentsV2") is True:
                    rooms = data.get("rooms")
                    check(v2_rooms(rooms), "房间格式错误")
                    self.protocol = "v2"
                    self.rooms = []
                    self.v2 = AgentsClient(self, {}, rooms)
                    self.v2._handle_list(data)
                    if self.home_watch:
                        self.v2.home_enabled = True
                        self.v2.home_due = 0
                        # The home poll reads collab rows itself (collabV1); drop the plain
                        # list follow-up so a home-only resume sends only the documented reads.
                        self.v2.queue = [q for q in self.v2.queue if q.get("kind") != "agents"]
                    return
                # The server answered the probe with its V1 list (V2 switched off).
            self.protocol = "v1"
            rooms = data["rooms"]
            check(
                isinstance(rooms, list)
                and all(
                    isinstance(r["label"], str)
                    and isinstance(r["roomId"], str)
                    and r["slot"] in ("A", "B")
                    and r["state"] in ("active", "paused")
                    and type(r["revision"]) is int
                    and type(r["boundHere"]) is bool
                    and 0 < r["expiresAtMs"] < 4102444800000
                    for r in rooms
                ),
                "房间格式错误",
            )
            self.rooms = [
                {
                    k: r[k]
                    for k in ("roomId", "slot", "state", "revision", "label", "boundHere", "expiresAtMs")
                }
                for r in rooms
            ]
            self.message = "请选择已加入的房间" if rooms else "尚无房间，请先在群里加入"
            self.notice = ""
            return
        if op == "room_mode":
            mode = self.switch
            self.switch = None
            check(isinstance(data, dict) and data.get("ok") is True, "请求失败")
            if mode == "auto":
                self.auto = True
                # A task already waiting for confirmation or preview stays local.
                self.auto_fence = b.get("job", {}).get("jobId")
                self.message = self.notice = "已切换为自动讨论，仅本房本次有效，重启恢复逐条确认"
            else:
                self.auto = False
                self.auto_fence = None
                self.message = self.notice = "已切回逐条确认"
            self.due = 0
            return
        if op != "room_poll":
            check(data["ok"] is True, "请求失败")
            if op == "room_unbind":
                self.reset("已解绑，请刷新房间")
                return
            if op == "room_result":
                self.close_result()
                self.message = "结果已入库，等待群内投递"
                self.notice = ""
            b.pop("binding", None)
            self.save()
            self.due = 0
            return
        self.due = 0 if self.action else self.now() + 3
        state, rev, job = data["state"], data["revision"], data["job"]
        check(type(rev) is int and rev >= b["revision"] and state in ("active", "paused"), "房间不可用")
        if state == "active" and job is not None:
            check(
                job["revision"] == rev
                and job["roomId"] == b["roomId"]
                and job["slot"] == b["slot"]
                and isinstance(job["jobId"], str)
                and isinstance(job["events"], list)
                and all(
                    isinstance(x["text"], str) and isinstance(x["actor"], str) for x in job["events"]
                ),
                "任务不符",
            )
        changed = rev != b["revision"]
        # A lost failure receipt may be followed by a same-revision pause or
        # its replacement claim. Discarding that revision would fence out the new job.
        if (
            not changed
            and "retiring" in b
            and b.get("attempted")
            and b["result"]["status"] == "failed"
            and (state == "paused" or job is not None and job["jobId"] != b["job"]["jobId"])
        ):
            self.close_result()
        if changed or state == "paused":
            self.invalidate()
            b["revision"] = rev
            if state == "paused" and "retiring" in b:
                # A later, explicit room resume starts a separate claim.
                b["retiring"].pop("until", None)
                b["retiring"].pop("recheck", None)
            self.save()
            self.message = "已暂停" if state == "paused" else "版本变化，已取消旧任务"
            self.notice = ""
            if state == "paused" or not job:
                return
            decision = None
        if not b.get("job") and "retiring" not in b:
            owner = self.store.group_state("thread", b["tid"])
            if owner:
                prior = self.store.group_state("job", owner)
                if "end" not in prior:
                    self.turn.tick(b["tid"])
                    prior = self.store.group_state("job", owner)
                if "end" in prior and prior["anchor"] == b["anchor"] and prior["end"] != b["anchor"]:
                    b["anchor"] = prior["end"]
                    self.save()
        if b.pop("binding", False):
            self.save()
        if job and "job" not in b and job["jobId"] != b.get("done"):
            # Only the poll returning this claim can start its local deadline.
            # A lost earlier response is bounded by the server's live-job checks.
            b.update(job=job, phase="checking", deadline=started + CLAIM_LIMIT)
            if "retiring" in b:
                b["retiring"].setdefault("until", started + WAIT_LIMIT)
            self.save()
            if changed:
                return
        if b.get("job") and not b.get("attempted") and self.now() >= b.get("deadline", float("inf")):
            self.turn.reasons.append(Reason.TIMEOUT)
            b["done"] = b["job"]["jobId"]
            self.invalidate()
            self.save()
            self.message = "领取已超时，等待服务器暂停"
            self.notice = ""
            return
        if b.get("result") and (job == b["job"] or job is None and b.get("attempted")):
            if not self.stopped():
                if not b.get("attempted"):
                    b["attempted"] = True
                    self.save()
                self.request("room_result", **b["result"])
            return
        if b.get("job") and job != b["job"]:
            check(job is None or job["jobId"] != b["job"]["jobId"], "任务发生变化")
            self.invalidate()
            self.save()
            return
        if not job or job["jobId"] == b.get("done"):
            # Keep a sticky mode-switch notice visible across idle polls.
            self.message = "" if self.notice else "等待群内点名"
            return
        if b["phase"] == "checking":
            if "retiring" in b:
                status = self.reconcile()
                if status == Status.WAITING:
                    self.message = "等待核实上一轮结束位置"
                    return
                if status != Status.DISCARDED:
                    return self.finish("failed")
                # Poll again after the desktop read. A new revision or revocation
                # may have arrived while the old snapshot was being verified.
                self.save()
                self.due = 0
                return
            b["phase"] = "confirm"
            self.save()
        phase = b["phase"]
        if decision and decision[1] == phase:
            if decision[0] == "decline":
                return self.finish("declined")
            if phase == "preview":
                return self.finish("ok", decision[2])
        if phase == "confirm" and (self.automatic(job) or decision):
            if self.stopped():
                return
            if self.store.group_state("job", job["jobId"]):
                return self.finish("blocked")
            b["phase"] = "running"
            self.save()
            status = self.turn.begin(
                b["tid"],
                job,
                b["anchor"],
                allow=lambda: (
                    not self.stopped()
                    and self.now() * 1000 < b["expiresAtMs"]
                    and self.now() < b.get("deadline", float("inf"))
                ),
            )
        elif phase == "running":
            status = self.turn.tick(b["tid"], job)
        else:
            return
        if isinstance(status, Draft):
            row = self.store.group_state("job", job["jobId"])
            b.update(anchor=row["end"], draft=status.body, phase="preview")
            self.save()
            if self.automatic(job):
                self.finish("ok", status.body)
        elif status not in (Status.WAITING, Status.OFFLINE):
            self.finish("blocked" if status == Status.BLOCKED else "failed")

    def finish(self, status, text=None):
        b = self.binding
        result = {k: b["job"][k] for k in ("roomId", "jobId", "revision")}
        if status == "ok":
            try:
                text = safe_text(text)
                check(b["tid"].lower() not in text.lower(), "包含会话编号")
                result["text"] = text
            except Problem:
                self.turn.reasons.append(Reason.SAFETY)
                status = "blocked"
        b.update(result=dict(result, status=status), phase="sending")
        b.pop("draft", None)
        self.save()
        self.due = 0


class AgentsClient:
    """agentsV2 bindings: one independent lifecycle per roomId + agentId."""

    def __init__(self, owner, bindings, rooms=None):
        self.g = owner
        self.tea, self.store, self.now = owner.tea, owner.store, owner.now
        self.bindings = deepcopy(bindings) if bindings else {}
        self.rooms = [{k: r[k] for k in V2_ROOM_KEYS} for r in (rooms or [])]
        self.server = {}
        self.queue = []
        self.pending = None
        self.selected = None
        self.notes = {}
        self.message = ""
        self.notice = ""
        self.retry = self.due = 0
        self.book = TopicBook(self.store, self.now)
        self.collab = set()  # rooms confirmed to echo collabV1 in this process
        self.watch = None  # in-memory new-session detection; never resumed after a restart
        self.checked = {}  # roomId -> next availability refresh (memory only)
        # B05 private todos: only switch/ledger flags and private drafts live in the Vault.
        self.inbox = InboxBook(self.store, self.now)
        self.inbox_due = {}  # roomId -> next room_inbox poll (memory only)
        self.receipt_due = {}  # roomId -> next room_receipt check (memory only)
        self.decide_due = {}  # roomId -> next replay of an unsettled decision
        self.auto_once = None  # (roomId, todoId) for the next agent draft only; never persisted
        self.todo_sel = {}  # roomId -> selected todoId (presentation only)
        self.inbox_waiting = {}  # roomId -> waiting from the last room_inbox answer
        self.inbox_ambiguous = set()  # rooms where a job matched several todos (never guessed)
        self.todo_notes = {}  # binding key -> last todo message; survives idle poll resets
        # C03 progress reports: sealed records plus memory-only timers and verification cache.
        self.reports = ReportBook(self.store, self.now)
        self.report_due = {}  # roomId -> next room_report_get (memory only)
        self.report_receipt_due = {}  # roomId -> next receipt query sweep
        self.report_decide_due = {}  # roomId -> next replay of an unsettled decision
        self.report_sel = {}  # roomId -> selected reportId (presentation only)
        self.report_notes = {}  # binding key -> last report message
        self.report_verified = {}  # roomId -> {reportId: verification result}; never persisted
        self.report_fresh = set()  # rooms whose report authorisation was re-read in this process
        # B13 home "my todos": memory-only rows and room state; only home_open is sealed.
        self.homebook = HomeBook(self.store, self.now)
        self.home_enabled = False  # explicit local switch; off unless home_watch was turned on
        self.home_rows = {}  # roomId -> [minimal projection rows]
        self.home_rooms = {}  # roomId -> room metadata, availability rows and poll timers
        self.home_due = 0
        self.home_open = None  # cached sealed home_open target for the current identity
        self.home_open_loaded = False
        self.home_offline = False
        self.home_notice = ""
        self.home_restore = None  # one-shot navigation hint after a restart
        self.home_restore_done = False
        self.restore()

    def restore(self):
        """Runtime auto never survives a restart: stored mode is display/confirmation only."""
        self.auto_once = None
        self.inbox_due = {}
        self.receipt_due = {}
        self.decide_due = {}
        self.todo_sel = {}
        self.inbox_waiting = {}
        self.inbox_ambiguous = set()
        self.report_due = {}
        self.report_receipt_due = {}
        self.report_decide_due = {}
        self.report_sel = {}
        self.report_notes = {}
        self.report_verified = {}
        self.report_fresh = set()
        # Home rows and restore hints are memory-only: after a restart only the sealed
        # home_open target survives and is re-validated against a fresh read-only poll.
        self.home_rows = {}
        self.home_rooms = {}
        self.home_offline = False
        self.home_notice = ""
        self.home_restore = None
        self.home_restore_done = False
        self.home_open = None
        self.home_open_loaded = False
        self.home_due = 0
        self.retry = self.due = 0
        for b in self.bindings.values():
            b.pop("switch", None)
            b.pop("action", None)
            # Presentation and per-round resolution are rebuilt from Vault records on the next poll.
            for key in ("topic", "use", "gated", "runTid", "runTopic", "runTitle", "runJob"):
                b.pop(key, None)
            add = b.get("topicAdd")
            if isinstance(add, dict) and add.get("sent") and not add.get("unreplied"):
                # The answer was never consumed before the restart: converge through room_agents.
                add["unreplied"] = True
                self._save()
            if (
                b.get("phase") == "sending"
                and (b.get("result") or {}).get("status") == "ok"
                and not b.get("attempted")
            ):
                b["phase"] = "preview"
                b["draft"] = b["result"].get("text", "")
                b.pop("result", None)
            b["auto"] = False
            b["auto_fence"] = None
            b["due"] = 0
            if b.get("pending") and b.get("sent") and not b.get("agentId"):
                # The bind answer was never consumed before the restart. Its outcome is
                # unknown until a fresh room_agents snapshot resolves it (adopt, retry or release).
                if not b.get("unreplied"):
                    b["unreplied"] = True
                    self._save()
            ident, room = b.get("identity"), b.get("roomId")
            if b.get("collab") and ident and room and not b.get("pending"):
                try:
                    rec = self.inbox.room(ident, room)
                except Problem:
                    rec = None
                if rec and rec.get("enabled"):
                    # Recover todos and immediately re-check any unresolved ledger/receipt.
                    self.inbox_due[room] = 0
                    self.receipt_due[room] = 0
                    self.decide_due[room] = 0
                try:
                    rrec = self.reports.room(ident, room)
                except Problem:
                    rrec = None
                if rrec and rrec.get("enabled") and rrec.get("available", True):
                    # First tick after a restart re-reads authorisation, then re-queries
                    # every unresolved submission by its original key. No new auto submit.
                    self.report_due[room] = 0
                    self.report_receipt_due[room] = 0
                    self.report_decide_due[room] = 0

    def active(self):
        return bool(
            self.bindings
            or self.pending
            or self.queue
            or self._home_active()
            or self._reports_active()
        )

    def _home_active(self):
        return bool(self.home_enabled and self.tea.connected and self.tea.info)

    def _reports_active(self):
        for b in self.bindings.values():
            ident, room = b.get("identity"), b.get("roomId")
            if not (b.get("collab") and isinstance(ident, list) and len(ident) == 3 and room):
                continue
            try:
                if self.reports.room(ident, room).get("enabled"):
                    return True
            except Problem:
                continue
        return False

    def reset(self, message=""):
        idents = []
        for b in self.bindings.values():
            ident = b.get("identity")
            if (
                b.get("collab")
                and isinstance(ident, list)
                and len(ident) == 3
                and ident not in idents
            ):
                idents.append(list(ident))
        if self.bindings:
            for b in self.bindings.values():
                self._invalidate(b)
            with self.store.group_write():
                for b in self.bindings.values():
                    self._forget_topic(b)
                self.store.group_state("agents", "bindings", {})
            self.bindings = {}
        for ident in idents:
            # Device revoked: clear every private draft, keep submitted ledger keys.
            try:
                self.inbox.revoke(ident)
            except Problem:
                pass
            try:
                self.reports.revoke(ident)
            except Problem:
                pass
        self.queue = []
        self.watch = None
        self.pending = None
        self.selected = None
        self.notes = {}
        self.rooms = []
        self.server = {}
        self.auto_once = None
        self.inbox_due = {}
        self.receipt_due = {}
        self.decide_due = {}
        self.todo_sel = {}
        self.inbox_waiting = {}
        self.inbox_ambiguous = set()
        self.todo_notes = {}
        self.report_due = {}
        self.report_receipt_due = {}
        self.report_decide_due = {}
        self.report_sel = {}
        self.report_notes = {}
        self.report_verified = {}
        self.report_fresh = set()
        ident = self._home_identity()
        if ident is not None:
            try:
                self.homebook.clear_identity(ident)
            except Problem:
                pass
        self.home_rows = {}
        self.home_rooms = {}
        self.home_due = 0
        self.home_offline = False
        self.home_notice = ""
        self.home_restore = None
        self.home_restore_done = False
        self.home_open = None
        self.home_open_loaded = False
        self.message = message
        self.notice = ""
        self.retry = self.due = 0

    # Fields kept in memory only: rebuilt from Vault records or purely presentational.
    LOCAL = ("topic", "use", "gated", "runTid", "runTopic", "runTitle", "runJob")

    def _state(self):
        return {
            k: {kk: vv for kk, vv in b.items() if kk not in self.LOCAL}
            for k, b in self.bindings.items()
        }

    def _save(self):
        with self.store.group_write():
            self.store.group_state("agents", "bindings", self._state())
            self._sync_anchors()

    def _sync_anchors(self):
        """Keep each active topic's record anchor equal to the binding anchor in the same commit."""
        for b in self.bindings.values():
            if (
                b.get("collab")
                and b.get("identity")
                and b.get("agentId")
                and b.get("runTopic")
                and b.get("anchor")
            ):
                self.book.set_anchor_unlocked(
                    b["identity"], b["roomId"], b["agentId"], b["runTopic"], b["anchor"]
                )

    def _forget_topic(self, b, records=True):
        """Inside a transaction: drop pending claims, reservations and topic records of a binding."""
        claim = b.pop("claim", None)
        if claim:
            self.book.drop_claim_unlocked(claim)
            if b.get("tid"):
                # A new topic bind reserved the thread under its pending key until finalize.
                self.book.release_owner_unlocked(b["tid"], claim)
        add = b.pop("topicAdd", None)
        if isinstance(add, dict):
            self.book.drop_claim_unlocked(add.get("claim"))
            ident = b.get("identity")
            if add.get("tid") and ident and b.get("agentId"):
                self.book.release_owner_unlocked(
                    add["tid"], [*ident, b["roomId"], b["agentId"], add.get("topicId")]
                )
        if records and b.get("collab") and b.get("identity") and b.get("agentId"):
            self.book.drop_agent_unlocked(b["identity"], b["roomId"], b["agentId"])

    def _save_forget(self, b):
        with self.store.group_write():
            self._forget_topic(b)
            self.store.group_state("agents", "bindings", self._state())

    def _turn(self, b):
        return GroupTurn(self.store, self.g.engine.client, self.g.now, scope=b.get("agentId"))

    def _note(self, key, message=None, notice=None, todo=False):
        msg, ntc = self.notes.get(key, ["", ""])
        if message is not None:
            msg = message
            if message:
                # A concrete binding event supersedes the last room-level operation notice.
                self.message = ""
            if not todo:
                self.todo_notes.pop(key, None)
        if notice is not None:
            ntc = notice
        self.notes[key] = [msg, ntc]

    def _find(self, agent_id):
        if not agent_id:
            return None
        return next(
            (b for b in self.bindings.values() if b.get("agentId") == agent_id),
            None,
        )

    def _at(self, b):
        return self.bindings.get(b.get("key")) is b

    def _invalidate(self, b):
        if b.get("job"):
            job = b["job"]
            if "retiring" in b and (
                (b.get("attempted") and b["result"]["status"] == "failed")
                or self.now() >= b.get("deadline", float("inf"))
            ):
                b["retiring"]["recheck"] = True
            if b["phase"] in ("running", "preview") or (
                b["phase"] == "sending" and self.store.group_state("job", job["jobId"])
            ):
                b.setdefault("retiring", {"jobId": job["jobId"], "revision": job["revision"]})
                if b.get("collab") and b.get("runTid"):
                    # The retiring job ran on this round's actual session, not on b["tid"].
                    b["retiring"]["tid"] = b["runTid"]
            self._turn(b).discard(b["roomId"], job["revision"], b.get("agentId"))
        for key in ("job", "phase", "draft", "result", "attempted", "deadline"):
            b.pop(key, None)
        b.pop("action", None)
        if b.get("collab") and b.get("roomId"):
            # Interrupt/pause/unbind/expiry: the one-time auto consent dies at once.
            self._clear_auto_once(room=b["roomId"])

    def _inbox_forget(self, b):
        """A binding left this device: clear its room's private drafts, keep ledger keys."""
        ident, room = b.get("identity"), b.get("roomId")
        if not (b.get("collab") and isinstance(ident, list) and len(ident) == 3 and room):
            return
        self._clear_auto_once(room=room)
        try:
            self.inbox.clear_room(ident, room, disable=True)
        except Problem:
            pass
        self.inbox_due.pop(room, None)
        self.receipt_due.pop(room, None)
        self.decide_due.pop(room, None)
        self.todo_sel.pop(room, None)
        self.inbox_waiting.pop(room, None)
        self.inbox_ambiguous.discard(room)
        for k in [k for k, x in self.bindings.items() if x.get("roomId") == room]:
            self.todo_notes.pop(k, None)
        self._report_forget(b)

    def _report_forget(self, b):
        """A binding left this device: stop report scheduling, keep metadata and keys."""
        ident, room = b.get("identity"), b.get("roomId")
        if not (b.get("collab") and isinstance(ident, list) and len(ident) == 3 and room):
            return
        self.report_due.pop(room, None)
        self.report_receipt_due.pop(room, None)
        self.report_decide_due.pop(room, None)
        self.report_sel.pop(room, None)
        self.report_verified.pop(room, None)
        self.report_fresh.discard(room)
        for k in [k for k, x in self.bindings.items() if x.get("roomId") == room]:
            self.report_notes.pop(k, None)
        others = [
            x
            for x in self.bindings.values()
            if x is not b
            and x.get("roomId") == room
            and x.get("collab")
            and x.get("identity") == ident
        ]
        if not others:
            # No remaining binding of this identity in the room: turn reporting off locally.
            try:
                with self.store.group_write():
                    if self.store.group_state("report_room", [*ident, room]) is not None:
                        self.reports.put_room_unlocked(ident, room, enabled=False)
            except Problem:
                pass

    def _drop(self, b, message=""):
        """Forget one binding locally; its scoped job fence stays so no stale draft can leave."""
        self._invalidate(b)
        key = b["key"]
        self._inbox_forget(b)
        self.bindings.pop(key, None)
        if self.selected == key:
            self.selected = None
        self.notes.pop(key, None)
        self.queue = [q for q in self.queue if q.get("key") != key]
        if message:
            self.message = message
        self._save_forget(b)

    def _close_result(self, b):
        b["done"] = b["job"]["jobId"]
        if "retiring" in b and b["result"]["status"] == "failed":
            b["retiring"].pop("until", None)
        for key in ("job", "phase", "result", "attempted", "deadline"):
            b.pop(key, None)

    def _reconcile(self, b):
        old = b["retiring"]
        tid, rid, jid = old.get("tid") or b["tid"], b["roomId"], old["jobId"]
        expected = {
            "tid": tid,
            "roomId": rid,
            "slot": b["alias"],
            "jobId": jid,
            "revision": old["revision"],
        }
        if b.get("agentId"):
            expected["agentId"] = b["agentId"]
        fence = f"{rid}/{b['agentId']}" if b.get("agentId") else rid

        def read_owner():
            row = self.store.group_state("job", jid)
            room = self.store.group_state("room", fence)
            if (
                row
                and room
                and self.store.group_state("thread", tid) == room.get("job") == jid
                and room["discarded"] >= old["revision"]
                and row["key"] == expected
                and b["anchor"] in (row["anchor"], row.get("end"))
                and "draft" not in row
            ):
                return row

        recheck = old.pop("recheck", False)
        prior = read_owner()
        if prior and "end" not in prior and (recheck or self.now() < old["until"]):
            result = self._turn(b).tick(tid)
            if result != Status.DISCARDED:
                self.g.turn.reasons.append(Reason.UNKNOWN)
                return Status.PAUSED
            prior = read_owner()
        if not prior:
            self.g.turn.reasons.append(Reason.ANCHOR)
            return Status.PAUSED
        if self.now() >= old["until"] and not (recheck and "end" in prior):
            self.g.turn.reasons.append(Reason.TIMEOUT)
            return Status.PAUSED
        if "end" not in prior:
            if prior["state"] != Status.WAITING.value:
                return Status.PAUSED
            self.g.turn.reasons.append(Reason.BUSY)
            return Status.WAITING
        b["anchor"] = prior["end"]
        del b["retiring"]
        return Status.DISCARDED

    def _identity_row(self, identity, room_id, row):
        """Whether a cached agentsV2 row belongs to this identity's own device binding.

        halo's boundHere is the owner flag (device === me.id && !legacy). A legacy row is
        an old slot mirror, never this device's V2 binding: a bind reuses its agentId and
        only later answers show the promoted binding, so a pre-bind probe snapshot can still
        carry legacy=true, boundHere=false, revoked for the very agentId just bound here.
        Rows without the flag fall back to a local collab binding of the same agentId.
        """
        if room_id is None or not isinstance(row, dict) or row.get("legacy") is True:
            return False
        if row.get("boundHere") is True:
            return True
        agent_id = row.get("agentId")
        if not agent_id:
            return False
        return any(
            b.get("collab")
            and b.get("identity") == identity
            and b.get("roomId") == room_id
            and not b.get("pending")
            and b.get("agentId") == agent_id
            for b in self.bindings.values()
        )

    def _identity_availability(self, identity):
        """One employee/device across every topic and room: any non-online own row wins, fail closed."""
        if not (isinstance(identity, list) and len(identity) == 3):
            return None
        values = []
        found = False

        def take(value):
            nonlocal found
            if value not in AVAILABILITY:
                return False
            values.append(value)
            found = True
            return True

        for room_id, rows in self.server.items():
            if not isinstance(rows, list):
                continue
            for row in rows:
                if not (isinstance(row, dict) and "availability" in row):
                    continue
                if not self._identity_row(identity, room_id, row):
                    continue
                if not take(row.get("availability")):
                    return None
        for b in self.bindings.values():
            if not (b.get("collab") and b.get("identity") == identity and not b.get("pending")):
                continue
            rows = b.get("rows")
            if rows:
                for row in rows:
                    if not take(row.get("availability") if isinstance(row, dict) else None):
                        return None
            elif not take(b.get("availability")):
                return None
        if self._home_identity() == list(identity):
            for room_id, meta in self.home_rooms.items():
                rows = meta.get("rows") if isinstance(meta, dict) else None
                if not rows:
                    continue
                for row in rows:
                    if not isinstance(row, dict) or not self._identity_row(identity, room_id, row):
                        continue
                    if not take(row.get("availability")):
                        return None
        if not found:
            return None
        seen = set(values)
        if seen == {"online"}:
            return "online"
        for value in PRIORITY:
            if value in seen:
                return value
        return None

    def _gated(self, b):
        if not b.get("collab"):
            return False
        if b.get("availability") != "online" or b.get("gated"):
            return True
        aggregate = self._identity_availability(b.get("identity"))
        if aggregate is None:
            # No collab rows anywhere: keep the single-binding behaviour (own value only).
            return False
        return aggregate != "online"

    def _round_tid(self, b):
        """Non-collab bindings always use b["tid"]; collab bindings use this round's session."""
        if b.get("collab"):
            return b.get("runTid")
        return b.get("tid")

    def _align_fence(self, b, tid, job):
        """GroupTurn fences by room + agent, but a topic round may move between threads.

        Point the fence's previous-job marker at the terminal job that owns this round's
        thread (or clear it for a fresh thread) before begin, so anchor and owner checks run
        against this topic's own last round. Job rows and thread records are never rewritten.
        """
        fence = f"{b['roomId']}/{b['agentId']}"
        with self.store.group_write():
            room = self.store.group_state("room", fence)
            owner_job = self.store.group_state("thread", tid)
            current = room.get("job") if room else None
            if owner_job == current:
                return
            if owner_job:
                row = self.store.group_state("job", owner_job)
                if not row or "end" not in row or owner_job == job["jobId"]:
                    return
                updated = dict(room or {"discarded": -1}, job=owner_job)
            else:
                if not room or "job" not in room:
                    return
                updated = dict(room)
                updated.pop("job")
            self.store.group_state("room", fence, updated)

    def _automatic(self, b, job):
        return (
            bool(b.get("auto") or self._auto_once_for(b, job))
            and job["jobId"] != b.get("auto_fence")
            and not self._gated(b)
        )

    def _clear_auto_once(self, room=None, todo=None):
        current = self.auto_once
        if not current:
            return
        if (room is None or current[0] == room) and (todo is None or current[1] == todo):
            self.auto_once = None

    def _auto_once_for(self, b, job):
        """One-time auto applies only to the next agent draft of the chosen todo."""
        current = self.auto_once
        if not current or current[0] != b.get("roomId") or not b.get("collab"):
            return False
        ident, room_id = b.get("identity"), b.get("roomId")
        if not (isinstance(ident, list) and len(ident) == 3):
            return False
        try:
            todo = self.inbox.todo(ident, room_id, current[1])
            if todo is None:
                return False
            gen = self.inbox.local(ident, room_id, current[1]).get("gen") or {}
            return gen.get("jobId") == job["jobId"]
        except Problem:
            return False

    def _finish(self, b, status, text=None):
        result = {k: b["job"][k] for k in ("roomId", "jobId", "revision")}
        if status == "ok":
            try:
                text = safe_text(text)
                token = (b.get("runTid") if b.get("collab") else b.get("tid")) or b["tid"]
                check(token.lower() not in text.lower(), "包含会话编号")
                result["text"] = text
            except Problem:
                self.g.turn.reasons.append(Reason.SAFETY)
                status = "blocked"
        if b.get("collab") and b.get("identity") and b.get("roomId"):
            # The one-time auto consent is consumed by this submission (auto or manual).
            todo, _ = self._job_todo(b["identity"], b["roomId"], result["jobId"])
            if todo is not None:
                self._clear_auto_once(room=b["roomId"], todo=todo["todoId"])
            self._inbox_before_result(b, result, status)
        b.update(result=dict(result, status=status), phase="sending")
        b.pop("draft", None)
        self._save()

    # -- requests -------------------------------------------------------------

    def _submit(self, op, fields, ctx):
        tea = copy(self.tea)
        tea.config = dict(self.tea.config)
        self.pending = (op, ctx, self.now(), self.g.submit(lambda: tea.call(op, **fields)))

    def busy(self):
        if self.pending and not self.pending[1].get("quiet"):
            return True
        # Quiet items only confirm or release an unresolved bind reservation; they block nothing.
        if any(not q.get("quiet") for q in self.queue):
            return True
        return any(
            b.get("switch")
            or b.get("action")
            or b.get("use")
            or b.get("topicAdd")
            or (b.get("pending") and not b.get("sent"))
            for b in self.bindings.values()
        )

    def _check_agents(self, room_id):
        """Queue one quiet room_agents read so an unanswered bind reservation can converge."""
        if not any(q.get("kind") == "agents" and q.get("roomId") == room_id for q in self.queue):
            self.queue.append({"kind": "agents", "roomId": room_id, "quiet": True})

    def _send_bind(self, b):
        b["sent"] = True
        b.pop("unreplied", None)
        self._save()
        fields = {
            "roomId": b["roomId"],
            "agentsV2": True,
            "alias": b["alias"],
            "roleText": b.get("roleText", ""),
            "consent": True,
            "mode": b.get("mode", "review"),
        }
        if b.get("collab"):
            fields["collabV1"] = True
            if b.get("topicId"):
                fields["topicId"] = b["topicId"]
        ctx = {"key": b["key"], "kind": "bind", "quiet": False}
        self._submit("room_agent_bind", fields, ctx)

    def _send_topicadd(self, b):
        add = b["topicAdd"]
        add["sent"] = True
        add.pop("unreplied", None)
        self._save()
        fields = {
            "roomId": b["roomId"],
            "agentsV2": True,
            "collabV1": True,
            "agentId": b["agentId"],
            "alias": b["alias"],
            "roleText": b.get("roleText", ""),
            "consent": True,
            "mode": b.get("mode", "review"),
            "topicId": add["topicId"],
        }
        ctx = {"key": b["key"], "kind": "topicadd", "agentId": b["agentId"], "quiet": False}
        self._submit("room_agent_bind", fields, ctx)

    def _send_switch(self, b):
        mode = b["switch"]
        fields = {
            "roomId": b["roomId"],
            "agentsV2": True,
            "agentId": b["agentId"],
            "alias": b["alias"],
            # The server defaults roleText to "", so always send the stored role back.
            "roleText": b.get("roleText", ""),
            "consent": True,
            "mode": mode,
        }
        if b.get("collab"):
            fields["collabV1"] = True
        ctx = {"key": b["key"], "kind": "mode", "mode": mode, "agentId": b["agentId"], "quiet": False}
        self._submit("room_agent_bind", fields, ctx)

    def _send_unbind(self, b):
        ctx = {"key": b["key"], "kind": "unbind", "agentId": b["agentId"], "quiet": False}
        fields = {"roomId": b["roomId"], "agentsV2": True, "agentId": b["agentId"]}
        self._submit("room_agent_unbind", fields, ctx)

    def _send_poll(self, b):
        decision = b.pop("action", None)
        b["due"] = self.now() + POLL_INTERVAL
        fields = {"roomId": b["roomId"], "agentsV2": True, "agentId": b["agentId"]}
        if b.get("collab"):
            # Negotiated polls only receive collab jobs; never send this for old bindings.
            fields["collabV1"] = True
        ctx = {
            "key": b["key"],
            "kind": "poll",
            "agentId": b["agentId"],
            "decision": decision,
            "quiet": decision is None,
        }
        self._submit("room_agent_poll", fields, ctx)

    def _send_result(self, b):
        r = b["result"]
        fields = {
            "roomId": b["roomId"],
            "agentsV2": True,
            "agentId": b["agentId"],
            "jobId": r["jobId"],
            "revision": r["revision"],
            "status": r["status"],
        }
        if b.get("collab"):
            fields["collabV1"] = True
        if r["status"] == "ok":
            fields["text"] = r.get("text", "")
        ctx = {"key": b["key"], "kind": "result", "agentId": b["agentId"], "jobId": r["jobId"], "quiet": False}
        if b.get("collab"):
            self._inbox_mark_job(b, r["jobId"], attempted=True)
        self._submit("room_result", fields, ctx)

    def _resend_result(self, b, payload):
        """Resend the exact stored room_result payload once after unsubmitted receipt."""
        fields = {
            "roomId": b["roomId"],
            "agentsV2": True,
            "agentId": b["agentId"],
            "jobId": payload["jobId"],
            "revision": payload["revision"],
            "status": payload["status"],
        }
        if b.get("collab"):
            fields["collabV1"] = True
        if payload["status"] == "ok":
            fields["text"] = payload.get("text", "")
        ctx = {"key": b["key"], "kind": "result", "agentId": b["agentId"], "jobId": payload["jobId"], "quiet": False}
        self._submit("room_result", fields, ctx)

    # -- tick -----------------------------------------------------------------

    def tick(self):
        g = self.g
        if g.stopped() or not g.authorize():
            return
        for b in list(self.bindings.values()):
            if self.now() * 1000 >= b.get("expiresAtMs", 0):
                self._drop(b, "房间已到期")
        if self.watch and self.now() >= self.watch.get("next", 0):
            self.watch["next"] = self.now() + WATCH_INTERVAL
            self._scan_new()
        # Collab bindings re-read availability on a quiet pace so a reconnect shows rechecking
        # and a revocation shows revoked without blocking any operation.
        for room_id in sorted({b["roomId"] for b in self.bindings.values() if b.get("collab")}):
            if self.now() >= self.checked.get(room_id, 0):
                self.checked[room_id] = self.now() + AVAIL_INTERVAL
                self._check_agents(room_id)
        if self.pending:
            self._consume()
            return
        if self.now() < self.due:
            return
        self._schedule_inbox()
        self._schedule_reports()
        self._schedule_home()
        if self.queue:
            item = self.queue.pop(0)
            if item["kind"] == "list":
                self._submit("room_list", {"agentsV2": True}, {"kind": "list", "quiet": False})
            elif item["kind"] == "home_list":
                self._submit("room_list", {"agentsV2": True}, {"kind": "home_list", "quiet": True})
            elif item["kind"] == "home_agents":
                self._submit(
                    "room_agents",
                    {"roomId": item["roomId"], "agentsV2": True, "collabV1": True},
                    {"kind": "home_agents", "roomId": item["roomId"], "quiet": True},
                )
            elif item["kind"] == "home_inbox":
                self._submit(
                    "room_inbox",
                    {"roomId": item["roomId"], "agentsV2": True, "collabV1": True},
                    {"kind": "home_inbox", "roomId": item["roomId"], "quiet": True},
                )
            elif item["kind"] == "probe":
                self._submit(
                    "room_agents",
                    {"roomId": item["roomId"], "agentsV2": True, "collabV1": True},
                    {"kind": "probe", "roomId": item["roomId"], "quiet": False},
                )
            elif item["kind"] == "inbox":
                self._submit(
                    "room_inbox",
                    {"roomId": item["roomId"], "agentsV2": True, "collabV1": True},
                    {"kind": "inbox", "roomId": item["roomId"], "quiet": True},
                )
            elif item["kind"] == "decide":
                self._send_decide(item)
            elif item["kind"] == "report_get":
                self._submit(
                    "room_report_get",
                    {"roomId": item["roomId"], "agentsV2": True, "collabV1": True},
                    {"kind": "report_get", "roomId": item["roomId"], "quiet": True},
                )
            elif item["kind"] == "report_receipt":
                self._submit(
                    "room_report_receipt",
                    {
                        "roomId": item["roomId"],
                        "agentsV2": True,
                        "collabV1": True,
                        "reportId": item["reportId"],
                        "sourceEventId": item["sourceEventId"],
                    },
                    {
                        "kind": "report_receipt",
                        "roomId": item["roomId"],
                        "reportId": item["reportId"],
                        "sourceEventId": item["sourceEventId"],
                        "quiet": True,
                    },
                )
            elif item["kind"] == "report_submit":
                self._send_report_submit(item)
            elif item["kind"] == "report_decide":
                self._send_report_decide(item)
            elif item["kind"] == "receipt":
                self._submit(
                    "room_receipt",
                    {
                        "roomId": item["roomId"],
                        "agentsV2": True,
                        "collabV1": True,
                        "jobId": item["jobId"],
                    },
                    {
                        "kind": "receipt",
                        "roomId": item["roomId"],
                        "jobId": item["jobId"],
                        "key": item.get("key"),
                        "quiet": True,
                    },
                )
            else:
                fields = {"roomId": item["roomId"], "agentsV2": True}
                if self._is_collab(item["roomId"]):
                    fields["collabV1"] = True
                ctx = {
                    "kind": "agents",
                    "roomId": item["roomId"],
                    "quiet": bool(item.get("quiet")),
                }
                if item.get("fresh"):
                    ctx["fresh"] = True
                self._submit("room_agents", fields, ctx)
            return
        for b in list(self.bindings.values()):
            if not self._at(b):
                continue
            if b.get("pending"):
                if b.get("stop"):
                    # A reservation whose bind was never sent is dropped locally, nothing goes on the wire.
                    if not b.get("sent"):
                        self._remove(b, "已解绑")
                        continue
                    # Sent with an unknown outcome: only a fresh room_agents answer may release it.
                    if b.get("unreplied"):
                        self._check_agents(b["roomId"])
                    continue
                if not b.get("sent"):
                    self._send_bind(b)
                    return
                if b.get("unreplied"):
                    # The bind answer was lost (transport error or restart). Confirm with the
                    # server before releasing or resending the reservation.
                    self._check_agents(b["roomId"])
                continue
            if b.get("stop"):
                if not b.get("agentId"):
                    self._remove(b, "已解绑")
                    continue
                self._send_unbind(b)
                return
            if b.get("halted"):
                continue
            if b.get("switch") and b.get("agentId"):
                self._send_switch(b)
                return
            if b.get("topicAdd"):
                add = b["topicAdd"]
                if not b.get("agentId"):
                    continue
                if not add.get("sent"):
                    self._send_topicadd(b)
                    return
                if add.get("unreplied"):
                    self._check_agents(b["roomId"])
                continue
            if b.get("result") and not g.stopped() and b.get("agentId"):
                job = b.get("job")
                if (job is not None and job["jobId"] == b["result"]["jobId"]) or (
                    job is None and b.get("attempted")
                ):
                    if not b.get("attempted"):
                        b["attempted"] = True
                        self._save()
                        self._send_result(b)
                        return
                    if self._inbox_job_ledger(b, b["result"]["jobId"]) is None:
                        self._send_result(b)
                        return
                    # The result has been attempted already: reconcile by receipt, never blind resend.
                    self._ensure_receipt(b, b["result"]["jobId"])
                    continue
            if not b.get("agentId"):
                continue
            if b.get("due", 0) <= self.now():
                self._send_poll(b)
                return

    def _consume(self):
        op, ctx, started, future = self.pending
        if not future.done():
            return
        self.pending = None
        try:
            try:
                data = future.result()
            except (Problem, KeyError, ValueError, TypeError, IndexError, AttributeError) as exc:
                if isinstance(exc, (Offline, Gone, Disconnected)):
                    raise
                # The call itself was refused or went unanswered: classify at the transport layer.
                self._failed(op, ctx, exc)
                return
            try:
                self._receive(op, ctx, data, started)
            except (Problem, KeyError, ValueError, TypeError, IndexError, AttributeError) as exc:
                if isinstance(exc, (Offline, Disconnected)):
                    raise
                if ctx.get("kind") == "decide":
                    # An answer arrived but could not be validated or recorded. Whether the
                    # server applied the decision is unknown now: keep the request id and the
                    # sealed payload for reconciliation and never settle it as a refusal, or a
                    # fresh request id could publish the same answer twice.
                    if self._decide_unknown(ctx):
                        self._inbox_note_room(
                            ctx.get("roomId"),
                            "提交响应与本地记录不一致，已停止重发，请核对公开记录",
                        )
                elif ctx.get("kind") in REPORT_QUEUE_KINDS:
                    # The answer could not be parsed or cross-checked: stay conservative,
                    # keep the original key and never resend or settle as a refusal.
                    self._report_unknown_response(op, ctx, exc)
                else:
                    self._failed(op, ctx, exc)
                return
            self.retry = 0
        except Disconnected:
            self.g.turn.reasons.append(Reason.AUTH)
            self.g.reset("设备授权已失效")
            self.tea.save({})
        except (Offline, OSError) as exc:
            self.retry = min(30, self.retry * 2 or 3)
            self.due = self.now() + self.retry
            kind = ctx.get("kind")
            if self.home_enabled and self._home_active():
                # Any transport failure means the cached home rows may be stale too, even
                # when the failing call belonged to the room inbox or a report.
                self.home_offline = True
                self.home_notice = "网络异常，待办列表可能不是最新"
            if kind in REPORT_QUEUE_KINDS:
                # Report calls classify transport uncertainty per op (submit/decide unknown,
                # receipt/get only back off) and never resend with a new key.
                self._report_failed(op, ctx, exc)
            elif kind == "decide":
                # Transport uncertainty: keep the exact request id and payload for replay.
                self._decide_unknown(ctx)
            elif kind in HOME_KINDS:
                self._home_failed(op, ctx, exc)
            elif kind == "inbox":
                self.inbox_due[ctx.get("roomId")] = self.now() + INBOX_INTERVAL
            elif kind == "receipt":
                self.receipt_due[ctx.get("roomId")] = self.now() + RECEIPT_INTERVAL
            elif kind == "result":
                self._result_unknown(self.bindings.get(ctx.get("key")), ctx)
                self.message = "网络异常，稍后重试"
            elif kind == "mode":
                b = self.bindings.get(ctx["key"])
                if b is not None:
                    b["switch"] = None
                    b["auto"] = False
                    b["auto_fence"] = None
                    self._note(
                        b["key"],
                        message="网络异常，模式未同步，本机保持逐条确认",
                        notice="网络异常，模式未同步，本机保持逐条确认",
                    )
            elif kind == "bind":
                b = self.bindings.get(ctx["key"])
                if b is not None and b.get("pending") and not b.get("agentId"):
                    # The request may or may not have reached the server. Flag the reservation
                    # and confirm through room_agents instead of leaving it pending forever.
                    b["unreplied"] = True
                    self._save()
                    self._check_agents(b["roomId"])
                self.message = "网络异常，稍后重试"
            elif kind == "topicadd":
                b = self.bindings.get(ctx["key"])
                if b is not None and isinstance(b.get("topicAdd"), dict):
                    # The request may or may not have reached the server: converge through room_agents.
                    b["topicAdd"]["unreplied"] = True
                    self._save()
                    self._check_agents(b["roomId"])
                self.message = "网络异常，稍后重试"
            elif kind == "probe":
                self.message = "网络异常，请重试检测话题支持"
            elif kind == "agents":
                room_id = ctx.get("roomId")
                if any(
                    b.get("roomId") == room_id
                    and b.get("pending")
                    and b.get("sent")
                    and not b.get("agentId")
                    for b in self.bindings.values()
                ):
                    self._check_agents(room_id)
                if ctx.get("fresh"):
                    for b in self.bindings.values():
                        if b.get("roomId") == room_id and b.get("use"):
                            b.pop("use", None)
                            self._note(b["key"], message="网络异常，请重试更换会话")
                self.message = "网络异常，稍后重试"
            else:
                self.message = "网络异常，稍后重试"
        except (Problem, KeyError, ValueError, TypeError, IndexError, AttributeError) as exc:
            self._failed(op, ctx, exc)

    def _failed(self, op, ctx, exc):
        kind = ctx.get("kind")
        key = ctx.get("key")
        b = self.bindings.get(key) if key else None
        reason = str(exc) if isinstance(exc, Problem) and str(exc) else ""
        if kind == "bind":
            if b is not None:
                self._invalidate(b)
                self.bindings.pop(b["key"], None)
                if self.selected == b["key"]:
                    self.selected = None
                self._save_forget(b)
            self.message = (
                "服务器拒绝绑定，请刷新后核对别名、是否超过上限或讨论进行中"
                + (f"（{reason}）" if reason else "")
            )
        elif kind == "topicadd":
            if b is not None and isinstance(b.get("topicAdd"), dict):
                with self.store.group_write():
                    self._forget_topic(b, records=False)
                    self.store.group_state("agents", "bindings", self._state())
                self._note(
                    b["key"],
                    message=reason or "服务器拒绝话题绑定，请核对话题是否可用",
                    notice="",
                )
        elif kind == "probe":
            self.message = "服务器未接受话题检测，请核对房间权限或服务器版本" + (
                f"（{reason}）" if reason else ""
            )
        elif kind == "mode":
            if b is not None and not b.get("stop"):
                b["switch"] = None
                b["auto"] = False
                b["auto_fence"] = None
                b["due"] = 0
                self._note(
                    b["key"],
                    message="服务器未接受模式切换，本机保持逐条确认",
                    notice="服务器未接受模式切换，本机保持逐条确认",
                )
        elif kind in ("list", "agents"):
            released = False
            if kind == "agents":
                # An explicit server refusal cannot confirm an unanswered bind; release the
                # reservation instead of letting it occupy the thread forever.
                for b in list(self.bindings.values()):
                    if (
                        b.get("roomId") == ctx.get("roomId")
                        and b.get("pending")
                        and b.get("sent")
                        and not b.get("agentId")
                    ):
                        self._remove(
                            b, "已在本机解绑" if b.get("stop") else "绑定未完成，请重新绑定"
                        )
                        released = True
                if ctx.get("fresh"):
                    for b in self.bindings.values():
                        if b.get("roomId") == ctx.get("roomId") and b.get("use"):
                            b.pop("use", None)
                            self._note(b["key"], message=reason or "设备不可用，已停止更换会话")
            if not released:
                self.message = reason or "房间不可用，请刷新并核对权限或服务器版本"
        elif kind == "unbind":
            if b is not None and b.get("agentId") == ctx.get("agentId"):
                self._remove(b, "已在本机解绑")
        elif kind == "result":
            if b is not None and not b.get("stop"):
                ledger = self._inbox_job_ledger(b, ctx.get("jobId"))
                if ledger is not None:
                    # A definite refusal (409 mapped) is terminal: no replay, settle the ledger.
                    self._inbox_mark_job(
                        b, ctx.get("jobId"), state="settled", receipt="invalid", noretry=True, payload=None
                    )
                    todo_id = ledger.get("todoId")
                    if todo_id and b.get("identity") and b.get("roomId"):
                        self._clear_todo_private(b["identity"], b["roomId"], todo_id)
                        self._clear_auto_once(room=b["roomId"], todo=todo_id)
                b["halted"] = True
                self._note(
                    b["key"],
                    message=reason or "结果提交被拒绝，请核对房间状态后解绑",
                    notice=reason or "结果提交被拒绝，请核对房间状态后解绑",
                )
                self._save()
        elif kind == "poll":
            if b is not None and not b.get("stop"):
                self._invalidate(b)
                b["halted"] = True
                self._note(
                    b["key"],
                    message=reason or "房间不可用，请刷新并核对权限或服务器版本",
                    notice=reason or "房间不可用，请刷新并核对权限或服务器版本",
                )
                self._save()
                self._inbox_room_dead(b)
        elif kind == "decide":
            self._decide_failed(ctx, exc)
        elif kind == "inbox":
            self._inbox_failed(ctx, exc)
        elif kind == "receipt":
            self._receipt_failed(ctx, exc)
        elif kind in REPORT_QUEUE_KINDS:
            self._report_failed(op, ctx, exc)
        elif kind in HOME_KINDS:
            self._home_failed(op, ctx, exc)

    def _remove(self, b, message=""):
        key = b["key"]
        self._inbox_forget(b)
        self.bindings.pop(key, None)
        if self.selected == key:
            self.selected = None
        self.notes.pop(key, None)
        self.queue = [q for q in self.queue if q.get("key") != key]
        if message:
            self.message = message
        self._save_forget(b)

    def _receive(self, op, ctx, data, started):
        kind = ctx.get("kind")
        if kind == "list":
            self._handle_list(data)
        elif kind == "agents":
            self._handle_agents(data, ctx)
        elif kind == "probe":
            self._handle_probe(data, ctx)
        elif kind == "bind":
            self._handle_bind(data, ctx)
        elif kind == "topicadd":
            self._handle_topicadd(data, ctx)
        elif kind == "mode":
            self._handle_mode(data, ctx)
        elif kind == "poll":
            self._handle_poll(data, ctx, started)
        elif kind == "result":
            self._handle_result(data, ctx)
        elif kind == "unbind":
            self._handle_unbind(data, ctx)
        elif kind == "inbox":
            self._handle_inbox(data, ctx)
        elif kind == "decide":
            self._handle_decide(data, ctx)
        elif kind == "receipt":
            self._handle_receipt(data, ctx)
        elif kind == "report_get":
            self._handle_report_get(data, ctx)
        elif kind == "report_submit":
            self._handle_report_submit(data, ctx)
        elif kind == "report_receipt":
            self._handle_report_receipt(data, ctx)
        elif kind == "report_decide":
            self._handle_report_decide(data, ctx)
        elif kind == "home_list":
            self._handle_home_list(data, ctx)
        elif kind == "home_agents":
            self._handle_home_agents(data, ctx)
        elif kind == "home_inbox":
            self._handle_home_inbox(data, ctx)

    def _handle_list(self, data):
        rooms = data.get("rooms")
        check(isinstance(data, dict) and data.get("agentsV2") is True and v2_rooms(rooms), "房间格式错误")
        self.rooms = [{k: r[k] for k in ("roomId", "label", "state", "revision", "expiresAtMs")} for r in rooms]
        ids = {r["roomId"] for r in self.rooms}
        stale = [rid for rid in self.server if rid not in ids]
        dropped = False
        for b in list(self.bindings.values()):
            if b["roomId"] not in ids:
                self._drop(b, "房间已结束或已移出，本机绑定已移除")
                dropped = True
        for rid in stale:
            self.server.pop(rid, None)
        self.queue = [q for q in self.queue if q["kind"] not in ("list", "agents")]
        if self.home_enabled or self.home_rooms:
            self._home_apply_rooms(self.rooms)
        if stale or dropped:
            self._reapply_online_availability()
        for r in self.rooms:
            self.queue.append({"kind": "agents", "roomId": r["roomId"]})
        self.message = "请选择已加入的房间" if self.rooms else "尚无房间，请先在群里加入"
        self.notice = ""

    def _handle_agents(self, data, ctx):
        check(
            isinstance(data, dict) and data.get("agentsV2") is True and isinstance(data.get("agents"), list),
            "房间格式错误",
        )
        room_id = ctx["roomId"]
        if data.get("collabV1") is True:
            self._handle_collab_rows(data, room_id)
            return
        agents = []
        for a in data["agents"]:
            check(
                isinstance(a, dict)
                and set(a) == V2_AGENT_KEYS
                and valid_id(a["agentId"])
                and a["alias"] in ALIASES
                and type(a["roleText"]) is str
                and isinstance(a["state"], str)
                and type(a["position"]) is int
                and type(a["boundHere"]) is bool
                and type(a["legacy"]) is bool,
                "房间格式错误",
            )
            agents.append(a)
        self.server[room_id] = agents
        by_id = {a["agentId"]: a for a in agents}
        for b in list(self.bindings.values()):
            if b["roomId"] != room_id:
                continue
            if b.get("pending") and b.get("sent") and not b.get("agentId"):
                match = next(
                    (
                        a
                        for a in agents
                        if a["alias"] == b["alias"]
                        and a["boundHere"]
                        and not a["legacy"]
                        and a["agentId"] not in self.bindings
                        and not b.get("collab")
                    ),
                    None,
                )
                if match is not None:
                    self._adopt(b, match)
                elif b.get("stop"):
                    # The server confirms this device holds no such agent: the reservation is gone.
                    self._remove(b, "已在本机解绑")
                else:
                    # Absence on the server proves the unanswered bind never landed. Clear the
                    # sent flag so tick resends it (a server rejection still removes the record).
                    b["sent"] = False
                    b.pop("unreplied", None)
                    self._note(b["key"], message="上次绑定未确认，正在重试", notice="")
        for b in list(self.bindings.values()):
            if b["roomId"] != room_id or b.get("pending") or not b.get("agentId"):
                continue
            a = by_id.get(b["agentId"])
            if a is None:
                self._drop(b, "服务器上已无此 Agent，本机绑定已移除")
            else:
                b["server"] = a
        # A collab binding answered with the old shape is unknown availability: fail closed,
        # keep every local record and stop new generation.
        for b in self.bindings.values():
            if (
                b["roomId"] == room_id
                and b.get("collab")
                and not b.get("pending")
                and (b.get("availability") is not None or not b.get("gated"))
            ):
                b["availability"] = None
                self._apply_availability(b)
        self._save()
        self._finish_fresh(room_id)

    def _handle_collab_rows(self, data, room_id):
        rows = [parse_agent_row(a) for a in data["agents"]]
        self.server[room_id] = rows
        by_agent = {}
        for row in rows:
            by_agent.setdefault(row["agentId"], []).append(row)
        for b in list(self.bindings.values()):
            if b["roomId"] != room_id:
                continue
            if b.get("pending") and b.get("sent") and not b.get("agentId"):
                match = next(
                    (
                        row
                        for row in rows
                        if row["alias"] == b["alias"]
                        and row["boundHere"]
                        and not row["legacy"]
                        and row["agentId"] not in self.bindings
                        and (
                            not b.get("collab")
                            or row["topicId"] == b.get("topicId")
                        )
                    ),
                    None,
                )
                if match is not None:
                    self._adopt(b, match)
                elif b.get("stop"):
                    self._remove(b, "已在本机解绑")
                else:
                    b["sent"] = False
                    b.pop("unreplied", None)
                    self._note(b["key"], message="上次绑定未确认，正在重试", notice="")
        for b in list(self.bindings.values()):
            if b["roomId"] != room_id or b.get("pending") or not b.get("agentId"):
                continue
            mine = by_agent.get(b["agentId"])
            if mine is None:
                self._drop(b, "服务器上已无此 Agent，本机绑定已移除")
                continue
            b["server"] = mine[0]
            if b.get("collab"):
                self._apply_rows(b, mine)
        self._save()
        self._finish_fresh(room_id)

    def _apply_rows(self, b, rows):
        """Apply negotiated rows for one collab binding, including lost topic-add receipts."""
        b["rows"] = [dict(r) for r in rows]
        b["topicIds"] = sorted({r["topicId"] for r in rows if r.get("topicId")})
        b["displayName"] = rows[0].get("displayName", b.get("displayName"))
        b["availability"] = aggregate_availability(rows)
        b.pop("topic", None)
        add = b.get("topicAdd")
        if isinstance(add, dict) and add.get("unreplied"):
            with self.store.group_write():
                self.book.drop_claim_unlocked(add.get("claim"))
                if add["topicId"] in b["topicIds"]:
                    if add.get("tid") and b.get("identity"):
                        self.book.put_unlocked(
                            b["identity"],
                            b["roomId"],
                            b["agentId"],
                            add["topicId"],
                            add["tid"],
                            add["anchor"],
                            b.get("expiresAtMs", 0),
                        )
                    self._note(b["key"], message="话题绑定已确认", notice="")
                elif add.get("tid") and b.get("identity"):
                    self.book.release_owner_unlocked(
                        add["tid"], [*b["identity"], b["roomId"], b["agentId"], add["topicId"]]
                    )
                    self._note(b["key"], message="话题绑定未完成，请重试", notice="")
                b.pop("topicAdd", None)
                self.store.group_state("agents", "bindings", self._state())
        self._apply_availability(b)

    def _apply_availability(self, b):
        availability = b.get("availability")
        ident = b.get("identity")
        aggregate = self._identity_availability(ident) if b.get("collab") else None
        cross = availability == "online" and aggregate not in (None, "online")
        if availability == "online" and not cross and not b.get("gated"):
            pass
        elif availability == "online" and not cross and b.get("gated"):
            b.pop("gated", None)
            self._note(b["key"], message="设备已在线，请求可继续确认", notice="")
        else:
            # Stop new generation and clear the one-time auto consent; keep the pending request.
            b["auto"] = False
            b["auto_fence"] = None
            if availability != "online":
                b["gated"] = availability or "unknown"
                self._note(b["key"], message=gate_message(availability), notice="")
            else:
                if b.get("gated") != aggregate:
                    b["gated"] = aggregate
                    self._note(
                        b["key"],
                        message="另一话题/房间显示本机离线或待核对，已停止新生成，请求已保留",
                        notice="",
                    )
        if not b.get("collab"):
            return
        # Keep the other topics/rooms of the same identity in step (gate only; records stay).
        for other in self.bindings.values():
            if other is b or not other.get("collab") or other.get("identity") != ident:
                continue
            if aggregate in ("offline", "rechecking", "revoked"):
                other["auto"] = False
                other["auto_fence"] = None
                if other.get("availability") == "online" and other.get("gated") != aggregate:
                    other["gated"] = aggregate
                    self._note(
                        other["key"],
                        message="另一话题/房间显示本机离线或待核对，已停止新生成，请求已保留",
                        notice="",
                    )
            elif aggregate == "online" and other.get("availability") == "online":
                if other.get("gated") in ("offline", "rechecking", "revoked"):
                    other.pop("gated", None)
                    self._note(other["key"], message="设备已在线，请求可继续确认", notice="")

    def _reapply_online_availability(self):
        """Re-aggregate after room rows are gone: lift the cross-topic gate on online bindings."""
        changed = False
        for b in self.bindings.values():
            if not (b.get("collab") and not b.get("pending") and b.get("availability") == "online"):
                continue
            before = (b.get("gated"), b.get("auto"), b.get("auto_fence"))
            self._apply_availability(b)
            if (b.get("gated"), b.get("auto"), b.get("auto_fence")) != before:
                changed = True
        if changed:
            self._save()

    def _forget_server_room(self, room_id):
        """Drop cached rows of a removed/ended/404 room so they never gate other rooms' topics."""
        self.server.pop(room_id, None)
        self._reapply_online_availability()

    def _finish_fresh(self, room_id):
        for b in list(self.bindings.values()):
            if b["roomId"] == room_id and b.get("use"):
                self._apply_use(b)

    def _apply_use(self, b):
        use = b.pop("use")
        if b.get("availability") != "online":
            self._note(b["key"], message=gate_message(b.get("availability")), notice="")
            return
        with self.store.group_write():
            self.book.rebind_unlocked(
                b["identity"],
                b["roomId"],
                b["agentId"],
                use["topicId"],
                use["tid"],
                use["anchor"],
                b.get("expiresAtMs", 0),
            )
            if use.get("jobId"):
                self.book.clear_choice_unlocked(use["jobId"])
            for key in ("topic", "runTid", "runTopic", "runTitle", "runJob"):
                b.pop(key, None)
            self.store.group_state("agents", "bindings", self._state())
        b["due"] = 0
        self._note(b["key"], message="已改用所选会话，请回到原请求确认", notice="")

    def _handle_topicadd(self, data, ctx):
        b = self.bindings.get(ctx["key"])
        if b is None or not isinstance(b.get("topicAdd"), dict) or b.get("stop"):
            return
        add = b["topicAdd"]
        row = parse_bind(data, add["topicId"])
        check(row["agentId"] == b["agentId"], "绑定响应无效")
        with self.store.group_write():
            self.book.drop_claim_unlocked(add.get("claim"))
            if add.get("tid") and b.get("identity"):
                self.book.put_unlocked(
                    b["identity"],
                    b["roomId"],
                    b["agentId"],
                    add["topicId"],
                    add["tid"],
                    add["anchor"],
                    b.get("expiresAtMs", 0),
                )
            b["rows"] = [r for r in (b.get("rows") or []) if r.get("topicId") != row["topicId"]] + [row]
            b["topicIds"] = sorted({r["topicId"] for r in b["rows"] if r.get("topicId")})
            b["displayName"] = row["displayName"]
            b["availability"] = aggregate_availability(b["rows"]) or row["availability"]
            b.pop("topicAdd", None)
            b.pop("topic", None)
            b["due"] = 0
            self.store.group_state("agents", "bindings", self._state())
        self._apply_availability(b)
        self._note(b["key"], message="已绑定话题，请选择或新建该话题的本机会话", notice="")

    def _handle_probe(self, data, ctx):
        check(
            isinstance(data, dict) and data.get("agentsV2") is True and isinstance(data.get("agents"), list),
            "房间格式错误",
        )
        room_id = ctx["roomId"]
        if data.get("collabV1") is True:
            rows = [parse_agent_row(a) for a in data["agents"]]
            self.server[room_id] = rows
            self.collab.add(room_id)
            self.message = "该房间支持话题绑定，请粘贴话题编号并选择或新建本机会话"
            self.notice = ""
            if any(b["roomId"] == room_id and b.get("agentId") for b in self.bindings.values()):
                self._handle_collab_rows({"agentsV2": True, "collabV1": True, "agents": data["agents"]}, room_id)
                # The binding's own note (availability gate, waiting) is the live status.
                self.message = ""
            return
        # The server did not echo collabV1: write nothing, keep local records, fail closed.
        for b in self.bindings.values():
            if b["roomId"] == room_id and b.get("collab") and not b.get("pending"):
                b["availability"] = None
                self._apply_availability(b)
        if any(b["roomId"] == room_id and b.get("collab") for b in self.bindings.values()):
            self._save()
            self.message = "服务端未启用话题能力，已停止新生成"
        else:
            self.message = "服务端未启用话题能力，无法按话题绑定"
        self.notice = ""

    def _adopt(self, b, a):
        old = b["key"]
        new = f"{b['roomId']}/{a['agentId']}"
        if new in self.bindings:
            return
        collab = bool(b.get("collab"))
        with self.store.group_write():
            if collab:
                self._finalize_claim(b, a["agentId"], a)
            b["agentId"] = a["agentId"]
            b["key"] = new
            b.pop("pending", None)
            b.pop("sent", None)
            b.pop("unreplied", None)
            b["server"] = a
            if collab:
                b["displayName"] = a.get("displayName", b.get("displayName"))
                b["rows"] = [a]
                b["topicIds"] = [a["topicId"]] if a.get("topicId") else []
                b["availability"] = aggregate_availability([a])
            self.bindings.pop(old, None)
            self.bindings[new] = b
            self.store.group_state("agents", "bindings", self._state())
        if self.selected == old:
            self.selected = new
        msg, ntc = self.notes.pop(old, ["", ""])
        self.notes[new] = [msg, ntc]
        if collab:
            self._apply_availability(b)

    def _finalize_claim(self, b, agent_id, row):
        """Inside a transaction: turn a pending topic reservation into the confirmed record."""
        claim = b.pop("claim", None)
        if claim is not None:
            self.book.drop_claim_unlocked(claim)
            if b.get("tid"):
                self.book.release_owner_unlocked(b["tid"], claim)
        ident = b.get("identity")
        if b.get("topicId") and b.get("tid") and ident:
            self.book.put_unlocked(
                ident,
                b["roomId"],
                agent_id,
                b["topicId"],
                b["tid"],
                b.get("anchor"),
                b.get("expiresAtMs", 0),
            )

    def _handle_bind(self, data, ctx):
        b = self.bindings.get(ctx["key"])
        if b is None or not b.get("pending"):
            return
        check(
            isinstance(data, dict)
            and data.get("ok") is True
            and data.get("agentsV2") is True
            and valid_id(data.get("agentId")),
            "绑定响应无效",
        )
        new = f"{b['roomId']}/{data['agentId']}"
        check(new not in self.bindings or self.bindings[new] is b, "会话已占用")
        collab = bool(b.get("collab"))
        row = parse_bind(data, b.get("topicId")) if collab else None
        old = b["key"]
        with self.store.group_write():
            if collab:
                self._finalize_claim(b, data["agentId"], row)
            b["agentId"] = data["agentId"]
            b["key"] = new
            b.pop("pending", None)
            b.pop("sent", None)
            b.pop("unreplied", None)
            b["mode"] = b.get("mode", "review")
            if collab:
                b["displayName"] = row["displayName"]
                b["rows"] = [row]
                b["topicIds"] = [row["topicId"]] if row["topicId"] else []
                b["availability"] = row["availability"]
            self.bindings.pop(old)
            self.bindings[new] = b
            self.store.group_state("agents", "bindings", self._state())
        if self.selected == old:
            self.selected = new
        msg, ntc = self.notes.pop(old, ["", ""])
        self.notes[new] = [msg, ntc]
        m = "已绑定为 " + b["alias"] + ("（自动讨论，仅本房本次有效）" if b.get("auto") else "（逐条确认）")
        self._note(new, message=m, notice="")
        b["due"] = 0
        if collab:
            self._apply_availability(b)

    def _handle_mode(self, data, ctx):
        b = self.bindings.get(ctx["key"])
        if b is None or b.get("agentId") != ctx.get("agentId"):
            return
        check(
            isinstance(data, dict)
            and data.get("ok") is True
            and data.get("agentsV2") is True
            and data.get("agentId") == b["agentId"],
            "请求失败",
        )
        mode = ctx.get("mode")
        b["switch"] = None
        if b.get("stop"):
            return
        if mode == "auto":
            b["auto"] = True
            b["auto_fence"] = (b.get("job") or {}).get("jobId")
            b["mode"] = "auto"
            m = "已切换为自动讨论，仅本房本次有效，重启恢复逐条确认；服务器已暂停本房，由房主在群内继续"
        else:
            b["auto"] = False
            b["auto_fence"] = None
            b["mode"] = "review"
            m = "已切回逐条确认；服务器将暂停本房，由房主在群内继续"
        self._note(b["key"], message=m, notice=m)
        b["due"] = 0
        self._save()

    def _handle_result(self, data, ctx):
        b = self.bindings.get(ctx["key"])
        if b is None or b.get("agentId") != ctx.get("agentId"):
            return
        check(isinstance(data, dict) and data.get("ok") is True, "请求失败")
        if b.get("stop"):
            return
        job_id = ctx.get("jobId")
        ledger = self._inbox_job_ledger(b, job_id)
        result = b.get("result")
        if result and result["jobId"] == job_id:
            self._close_result(b)
        elif not (ledger and (ledger.get("payload") or {}).get("jobId") == job_id):
            check(False, "请求失败")
        if ledger is not None:
            # Stored only: room_result ok means queued, never delivered. Receipt decides delivery.
            self._inbox_mark_job(b, job_id, state="settled", attempted=True, receipt=None)
        self._note(b["key"], message="结果已入库，等待群内投递", notice="")
        b["due"] = 0
        self._save()
        if ledger is not None:
            self._queue_receipt(b["roomId"], job_id, b["key"])

    def _handle_unbind(self, data, ctx):
        b = self.bindings.get(ctx["key"])
        if b is None or b.get("agentId") != ctx.get("agentId"):
            return
        check(isinstance(data, dict) and data.get("ok") is True, "请求失败")
        self._remove(b, "已解绑")

    def _handle_poll(self, data, ctx, started):
        b = self.bindings.get(ctx["key"])
        if b is None or b.get("agentId") != ctx.get("agentId"):
            return
        if b.get("stop") or b.get("halted"):
            return
        decisions = ctx.get("decision")
        state, rev, job = data["state"], data["revision"], data["job"]
        check(type(rev) is int and rev >= b["revision"] and state in ("active", "paused"), "房间不可用")
        b["due"] = self.now() + (0 if decisions else POLL_INTERVAL)
        if b.get("collab") and data.get("collabV1") is not True:
            # The server dropped the collab negotiation: fail closed, keep records and request.
            b["availability"] = None
            self._apply_availability(b)
            return
        if b.get("collab"):
            self._inbox_room_sync(b, state, rev)
            self._report_room_sync(b, state, rev)
        if state == "active" and job is not None:
            check(
                isinstance(job, dict)
                and job.get("revision") == rev
                and job.get("roomId") == b["roomId"]
                and job.get("agentId") == b["agentId"]
                and job.get("slot") == b["alias"],
                "任务不符",
            )
            # Structural V2 validation; a foreign or malformed job fails only this binding.
            if b.get("collab"):
                tid = self._round_tid(b)
                if not tid or b.get("runJob") != job["jobId"]:
                    self._resolve_round(b, job)
                    tid = self._round_tid(b)
                if tid is not None:
                    key = validate_job(tid, job)
                    check(
                        key["agentId"] == b["agentId"]
                        and key["roomId"] == b["roomId"]
                        and key["slot"] == b["alias"],
                        "任务不符",
                    )
            else:
                key = validate_job(b["tid"], job)
                check(
                    key["agentId"] == b["agentId"]
                    and key["roomId"] == b["roomId"]
                    and key["slot"] == b["alias"],
                    "任务不符",
                )
        changed = rev != b["revision"]
        if (
            not changed
            and "retiring" in b
            and b.get("attempted")
            and b["result"]["status"] == "failed"
            and (state == "paused" or job is not None and job["jobId"] != b["job"]["jobId"])
        ):
            self._close_result(b)
        if changed or state == "paused":
            self._invalidate(b)
            b["revision"] = rev
            if changed and b.get("collab"):
                self._inbox_revision_changed(b, rev)
            if state == "paused" and "retiring" in b:
                b["retiring"].pop("until", None)
                b["retiring"].pop("recheck", None)
            self._save()
            self._note(b["key"], message="已暂停" if state == "paused" else "版本变化，已取消旧任务", notice="")
            if state == "paused" or not job:
                return
            decisions = None
        if not b.get("job") and "retiring" not in b:
            tid = self._round_tid(b)
            owner = self.store.group_state("thread", tid) if tid else None
            if owner:
                prior = self.store.group_state("job", owner)
                if "end" not in prior:
                    self._turn(b).tick(tid)
                    prior = self.store.group_state("job", owner)
                if "end" in prior and prior["anchor"] == b["anchor"] and prior["end"] != b["anchor"]:
                    b["anchor"] = prior["end"]
                    self._save()
        if job and "job" not in b and job["jobId"] != b.get("done"):
            b.update(job=job, phase="checking", deadline=started + CLAIM_LIMIT)
            if "retiring" in b:
                b["retiring"].setdefault("until", started + WAIT_LIMIT)
            self._save()
            if changed:
                return
        if (
            b.get("collab")
            and b.get("job")
            and job is not None
            and job.get("jobId") == b["job"]["jobId"]
            and b["phase"] != "sending"
        ):
            self._inbox_job_hook(b, job)
        if b.get("job") and not b.get("attempted") and self.now() >= b.get("deadline", float("inf")):
            self.g.turn.reasons.append(Reason.TIMEOUT)
            b["done"] = b["job"]["jobId"]
            self._invalidate(b)
            self._save()
            self._note(b["key"], message="领取已超时，等待服务器暂停", notice="")
            return
        if b.get("result") and (job == b["job"] or job is None and b.get("attempted")):
            if not self.g.stopped():
                if not b.get("attempted"):
                    b["attempted"] = True
                    self._save()
                    self._send_result(b)
                elif self._inbox_job_ledger(b, b["result"]["jobId"]) is None:
                    self._send_result(b)
                else:
                    # Already attempted: never blind-resend; reconcile by receipt first.
                    self._ensure_receipt(b, b["result"]["jobId"])
            return
        if b.get("job") and job != b["job"]:
            check(job is None or job["jobId"] != b["job"]["jobId"], "任务发生变化")
            self._invalidate(b)
            self._save()
            return
        if not job or job["jobId"] == b.get("done"):
            if self._gated(b):
                # Keep the device-availability warning visible until the device is usable again.
                return
            if self.todo_notes.get(b["key"]):
                self._note(b["key"], message=self.todo_notes[b["key"]], todo=True)
                return
            notice = self.notes.get(b["key"], ["", ""])[1]
            self._note(b["key"], message="" if notice else "等待群内点名")
            return
        if b["phase"] == "checking":
            if "retiring" in b:
                status = self._reconcile(b)
                if status == Status.WAITING:
                    self._note(b["key"], message="等待核实上一轮结束位置")
                    return
                if status != Status.DISCARDED:
                    return
                self._save()
                b["due"] = 0
                return
            b["phase"] = "confirm"
            self._save()
        phase = b["phase"]
        if decisions and decisions[1] == phase:
            if decisions[0] == "decline":
                return self._finish(b, "declined")
            if phase == "preview":
                return self._finish(b, "ok", decisions[2])
        if phase == "confirm" and b.get("collab"):
            if self._gated(b):
                # Stop new generation, keep the request; a fresh room_agents answer may lift it.
                if decisions:
                    self._note(b["key"], message=gate_message(b.get("availability")), notice="")
                return
            if not self._resolve_round(b, job):
                return
        tid = self._round_tid(b)
        if phase == "confirm" and (self._automatic(b, job) or decisions):
            if self.g.stopped():
                return
            check(tid is not None, "请先选择本次使用的话题会话，请求已保留")
            if self.store.group_state("job", job["jobId"]):
                return self._finish(b, "blocked")
            b["phase"] = "running"
            self._save()
            if b.get("collab"):
                self._align_fence(b, tid, job)
            status = self._turn(b).begin(
                tid,
                job,
                b["anchor"],
                allow=lambda: (
                    not self.g.stopped()
                    and self.now() * 1000 < b["expiresAtMs"]
                    and self.now() < b.get("deadline", float("inf"))
                ),
            )
        elif phase == "running":
            check(tid is not None, "任务不符")
            status = self._turn(b).tick(tid, job)
        else:
            return
        if isinstance(status, Draft):
            row = self.store.group_state("job", job["jobId"])
            b.update(anchor=row["end"], draft=status.body, phase="preview")
            self._save()
            if b.get("collab"):
                self._inbox_mirror_draft(b, job, status.body)
            if self._automatic(b, job):
                self._finish(b, "ok", status.body)
        elif status not in (Status.WAITING, Status.OFFLINE):
            self._finish(b, "blocked" if status == Status.BLOCKED else "failed")

    # -- commands -------------------------------------------------------------

    def command(self, op, **args):
        g = self.g
        if op in ("mode", "bind", "unbind"):
            self.notice = ""
            g.notice = ""
        if op == "select":
            key = args.get("key")
            check(key in self.bindings, "请先绑定 Agent")
            self.selected = key
            return
        if op == "unbind":
            self._unbind(args.get("agentId"), args.get("key"))
            return
        check(g.authorize(), "请先连接星环茶室")
        if op == "refresh":
            check(not self.busy(), "请等待上次操作完成")
            self.queue = [q for q in self.queue if q["kind"] != "list"]
            self.queue.insert(0, {"kind": "list"})
            return
        if op == "bind":
            return self._bind(args)
        if op == "mode":
            return self._mode(args)
        if op == "topic_probe":
            return self._topic_probe(args)
        if op == "topic_bind":
            return self._topic_bind(args)
        if op == "topic_use":
            return self._topic_use(args)
        if op == "topic_watch":
            return self._topic_watch(args)
        if op == "todo_enable":
            return self._todo_enable(args)
        if op == "todo_select":
            return self._todo_select(args)
        if op == "todo_save":
            return self._todo_save(args)
        if op == "todo_auto":
            return self._todo_auto(args)
        if op == "todo_decide":
            return self._todo_decide(args)
        if op == "todo_reconcile":
            return self._todo_reconcile(args)
        if op == "report_enable":
            return self._report_enable(args)
        if op == "report_select":
            return self._report_select(args)
        if op == "report_prepare":
            return self._report_prepare(args)
        if op == "report_reject":
            return self._report_reject(args)
        if op == "report_confirm":
            return self._report_confirm(args)
        if op == "report_mode":
            return self._report_mode(args)
        if op == "report_stop":
            return self._report_mode(dict(args, choice="off"))
        if op == "report_plan_confirm":
            return self._report_plan(args, "confirm")
        if op == "report_plan_withdraw":
            return self._report_plan(args, "withdraw")
        if op == "report_reconcile":
            return self._report_reconcile(args)
        if op in ("accept", "decline"):
            b = self._find(args.get("agentId"))
            if b is None and args.get("agentId") is None:
                b = self.bindings.get(self.selected)
            check(b, "请先绑定 Agent")
            phase = b.get("phase")
            check(
                phase in ("confirm", "preview")
                and args.get("jid") == b["job"]["jobId"]
                and not b.get("stop")
                and not b.get("halted"),
                "任务已变化",
            )
            if op == "accept" and b.get("collab") and phase == "confirm":
                # Command-side gate; poll handling re-checks authoritatively.
                check(not self._gated(b), gate_message(b.get("availability")))
                check(
                    b.get("runTid") and b.get("runJob") == b["job"]["jobId"],
                    "请先选择本次使用的话题会话，请求已保留",
                )
            b["action"] = (op, phase, args.get("text", ""))
            b["due"] = 0
            return
        raise Problem("未知群操作")

    def _unbind(self, agent_id, key=None):
        if key is not None:
            # The UI targets the selected record, including a reservation with no agentId yet.
            found = self.bindings.get(key)
            check(found, "请先绑定 Agent")
            targets = [found]
        elif agent_id is None:
            targets = list(self.bindings.values())
            check(targets, "请先绑定 Agent")
        else:
            found = self._find(agent_id)
            check(found, "请先绑定 Agent")
            targets = [found]
        for b in targets:
            self._invalidate(b)
            self._inbox_forget(b)
            b["auto"] = False
            b["auto_fence"] = None
            b["switch"] = None
            b["action"] = None
            b["halted"] = False
            b["stop"] = True
            b["due"] = 0
            key = b["key"]
            self.notes[key] = ["本机已停止，等待通知服务器", ""]
            self.queue = [q for q in self.queue if q.get("key") != key]
        if len(targets) == 1:
            self.selected = targets[0]["key"]
        self._save()

    def _bind(self, args):
        room = args.get("room")
        tid = args.get("tid")
        alias = args.get("alias")
        check(
            isinstance(room, dict)
            and set(room) == V2_ROOM_KEYS
            and room.get("expiresAtMs", 0) > self.now() * 1000
            and any(r["roomId"] == room.get("roomId") for r in self.rooms)
            and args.get("consent") is True,
            "请核对房间和授权",
        )
        check(alias in ALIASES, "请选择 A–F 别名")
        role = role_text(args.get("roleText", "") or "")
        auto = args.get("auto") is True
        mode = "auto" if auto else "review"
        check(valid_id(tid), "会话已占用")
        check(
            all(r.terminal or tid not in r.targets.values() for r in self.g.engine.rooms.values()),
            "会话已占用",
        )
        check(
            not any(b.get("tid") == tid for b in self.bindings.values()),
            "会话已占用",
        )
        check(
            not any(
                b.get("roomId") == room["roomId"] and b.get("alias") == alias
                for b in self.bindings.values()
            ),
            "该别名已在本机绑定",
        )
        check(not reserved(self.store, tid, self.g.engine.client), "会话已占用")
        check(not self.busy(), "请等待上次操作完成")
        _, turns = self.g.engine.client.snapshot(tid)
        check(
            turns and turns[0]["status"] == "completed" and valid_id(turns[0]["id"]),
            "请选择空闲会话",
        )
        anchor = turns[0]["id"]
        owner = self.store.group_state("thread", tid)
        check(
            not owner or self.store.group_state("job", owner).get("end") == anchor,
            "群会话锚点已变化，请选择专用会话",
        )
        d = self.tea.config
        identity = self.g.identity
        check(
            isinstance(identity, list) and identity == [d.get("site"), d.get("uid"), d.get("id")],
            "请核对本人身份和设备",
        )
        key = None
        with self.store.group_write():
            agents = self.store.group_state("agents", "bindings") or {}
            check(
                not any(b.get("tid") == tid for b in agents.values()),
                "会话已占用",
            )
            check(
                not any(
                    b.get("roomId") == room["roomId"] and b.get("alias") == alias
                    for b in agents.values()
                ),
                "该别名已在本机绑定",
            )
            prior = self.store.group_state("thread", tid)
            check(
                not prior or self.store.group_state("job", prior).get("end") == anchor,
                "群会话锚点已变化，请选择专用会话",
            )
            key = f"{room['roomId']}/pending-{secrets.token_hex(4)}"
            b = {
                "key": key,
                "roomId": room["roomId"],
                "label": room["label"],
                "agentId": None,
                "alias": alias,
                "roleText": role,
                "pending": True,
                "sent": False,
                "identity": identity,
                "tid": tid,
                "anchor": anchor,
                "mode": mode,
                "expiresAtMs": room["expiresAtMs"],
                "revision": room["revision"],
            }
            self.bindings[key] = b
            self.store.group_state("agents", "bindings", self._state())
        b["auto"] = auto
        b["auto_fence"] = None
        b["due"] = 0
        self.selected = key
        self.message = ""
        self.notice = ""

    def _mode(self, args):
        d = self.tea.config
        b = self._find(args.get("agentId"))
        check(b, "请先绑定 Agent")
        check(not b.get("stop"), "本机已停止，请先解绑")
        check(not b.get("halted"), "该绑定已停用，请解绑后重新绑定")
        check(not b.get("pending"), "绑定尚未确认")
        check(self.now() * 1000 < b["expiresAtMs"], "房间已到期，请刷新绑定")
        check(not self.busy(), "请等待上次操作完成")
        mode = args.get("mode")
        check(mode in ("auto", "review"), "无效的切换模式")
        check(mode != "auto" or args.get("confirm") is True, "切换为自动讨论需再次确认")
        check(
            args.get("roomId") == b.get("roomId")
            and args.get("alias") == b.get("alias")
            and args.get("agentId") == b.get("agentId"),
            "请核对房间、别名与 Agent 标识",
        )
        identity = b.get("identity")
        check(
            isinstance(identity, list)
            and identity == self.g.identity == [d.get("site"), d.get("uid"), d.get("id")]
            and d.get("id") == identity[2]
            and d.get("uid") == identity[1],
            "请核对本人身份和设备",
        )
        key = b["key"]
        auto = bool(b.get("auto"))
        if mode == ("auto" if auto else "review"):
            self._note(key, message="当前已是" + ("自动讨论" if auto else "逐条确认"))
            return
        if b.get("collab") and mode == "auto":
            check(not self._gated(b), gate_message(b.get("availability")))
            if b.get("job"):
                check(
                    b.get("runTid") and b.get("runJob") == b["job"]["jobId"],
                    "请先选择本次使用的话题会话，请求已保留",
                )
        if mode == "review":
            b["auto"] = False
            b["auto_fence"] = None
            if (
                b.get("phase") == "sending"
                and (b.get("result") or {}).get("status") == "ok"
                and not b.get("attempted")
            ):
                b["phase"] = "preview"
                b["draft"] = b["result"].get("text", "")
                b.pop("result", None)
                self._save()
            m = "已切回逐条确认；服务器将暂停本房，由房主在群内继续"
            self._note(key, message=m, notice=m)
        else:
            m = "正在同步自动讨论；服务器将暂停本房，确认后由房主在群内继续"
            self._note(key, message=m, notice=m)
        b["switch"] = mode

    # -- topic binding --------------------------------------------------------

    def _identity_ok(self):
        d = self.tea.config
        ident = self.g.identity
        check(
            isinstance(ident, list) and ident == [d.get("site"), d.get("uid"), d.get("id")],
            "请核对本人身份和设备",
        )
        return list(ident)

    def _pick_binding(self, args):
        if args.get("key") is not None:
            return self.bindings.get(args.get("key"))
        if args.get("agentId") is not None:
            return self._find(args.get("agentId"))
        return self.bindings.get(self.selected)

    def _resolve_round(self, b, job):
        """Choose this round's actual session from Vault records only, never from recency."""
        topic = b.get("topic")
        if (
            b.get("runJob") == job["jobId"]
            and b.get("runTid")
            and isinstance(topic, dict)
            and topic.get("status") in ("unique", "chosen")
        ):
            return True
        result = self.book.resolve(
            b.get("identity") or [],
            b["roomId"],
            b.get("agentId"),
            b.get("topicIds") or [],
            self.g.engine.client,
            job_id=job["jobId"],
        )
        b["topic"] = result
        if result["status"] not in ("unique", "chosen"):
            b["runTid"] = b["runJob"] = None
            b.pop("runTopic", None)
            b.pop("runTitle", None)
            message = (
                "本 Agent 关联多个话题会话，请在话题会话区选择本次使用哪一个，请求已保留"
                if result["status"] == "ambiguous"
                else "尚未确定话题对应的本机会话，请在话题会话区新建或选择已有会话，请求已保留"
            )
            self._note(b["key"], message=message, notice="")
            self._save()
            return False
        b["runTid"] = result["tid"]
        b["runTopic"] = result["topicId"]
        b["runTitle"] = result["title"]
        b["runJob"] = job["jobId"]
        b["anchor"] = result["anchor"]
        self._note(b["key"], message="", notice="")
        self._save()
        return True

    def _scan_new(self):
        watch = self.watch
        if not watch:
            return
        client = self.g.engine.client
        try:
            rows = client.threads()["rows"]
        except Problem:
            return
        seen = {item["tid"] for item in watch.get("seen", [])}
        fresh = detect_new_threads(
            set(watch.get("baseline") or []) | seen,
            rows,
            lambda tid: reserved(self.store, tid),
            client.snapshot,
        )
        for item in fresh:
            if item["tid"] not in seen and len(watch["seen"]) < 8:
                seen.add(item["tid"])
                watch["seen"].append(item)

    def _topic_probe(self, args):
        room_id = args.get("roomId")
        check(
            isinstance(room_id, str) and any(r["roomId"] == room_id for r in self.rooms),
            "请先刷新房间",
        )
        check(not self.busy(), "请等待上次操作完成")
        self._identity_ok()
        self.queue = [
            q for q in self.queue if not (q.get("kind") == "probe" and q.get("roomId") == room_id)
        ]
        self.queue.insert(0, {"kind": "probe", "roomId": room_id})
        self.message = "正在检测该房间是否支持话题绑定"
        self.notice = ""

    def _topic_bind(self, args):
        g = self.g
        room = args.get("room")
        if room is None:
            room = next((r for r in self.rooms if r["roomId"] == args.get("roomId")), None)
        alias = args.get("alias")
        tid = args.get("tid") or None
        topic_id = args.get("topicId") or None
        check(
            isinstance(room, dict)
            and set(room) == V2_ROOM_KEYS
            and room.get("expiresAtMs", 0) > self.now() * 1000
            and any(r["roomId"] == room.get("roomId") for r in self.rooms)
            and args.get("consent") is True,
            "请核对房间和授权",
        )
        room_id = room["roomId"]
        check(self._is_collab(room_id), "服务端未启用话题能力，请先检测该房间")
        check(alias in ALIASES, "请选择 A–F 别名")
        role = role_text(args.get("roleText", "") or "")
        auto = args.get("auto") is True
        check(valid_id(topic_id), "话题编号无效，请从房间网页复制话题编号")
        ident = self._identity_ok()
        check(not self.busy(), "请等待上次操作完成")
        anchor = None
        if tid is not None:
            check(valid_id(tid), "会话已占用")
            check(not reserved(self.store, tid, g.engine.client), "会话已占用")
            check(
                all(r.terminal or tid not in r.targets.values() for r in g.engine.rooms.values()),
                "会话已占用",
            )
            _, turns = g.engine.client.snapshot(tid)
            check(
                turns and turns[0]["status"] == "completed" and valid_id(turns[0]["id"]),
                "请选择空闲会话",
            )
            anchor = turns[0]["id"]
            owner = self.store.group_state("thread", tid)
            check(
                not owner or self.store.group_state("job", owner).get("end") == anchor,
                "群会话锚点已变化，请选择专用会话",
            )
        existing = next(
            (
                b
                for b in self.bindings.values()
                if b.get("roomId") == room_id and b.get("alias") == alias
            ),
            None,
        )
        if existing is not None:
            check(
                existing.get("collab") and not existing.get("pending") and existing.get("agentId"),
                "请等待上次操作完成",
            )
            check(not existing.get("stop"), "本机已停止，请先解绑")
            check(not existing.get("halted"), "该绑定已停用，请解绑后重新绑定")
            check(self.now() * 1000 < existing["expiresAtMs"], "房间已到期，请刷新绑定")
            check(not self._gated(existing), gate_message(existing.get("availability")))
            check(topic_id not in (existing.get("topicIds") or []), "该话题已绑定本机 Agent")
            check(
                not any(
                    other is not existing
                    and other["roomId"] == room_id
                    and topic_id in (other.get("topicIds") or [])
                    for other in self.bindings.values()
                ),
                "该话题已绑定其他 Agent",
            )
            claim_key = f"{room_id}/topic-{secrets.token_hex(4)}" if tid is not None else None
            with self.store.group_write():
                agents = self.store.group_state("agents", "bindings") or {}
                check(
                    not any(b.get("tid") == tid for b in agents.values() if tid),
                    "会话已占用",
                )
                check(
                    self.store.group_state("thread_topic", tid) is None if tid else True,
                    "会话已占用",
                )
                prior = self.store.group_state("thread", tid) if tid else None
                check(
                    not prior or self.store.group_state("job", prior).get("end") == anchor,
                    "群会话锚点已变化，请选择专用会话",
                )
                if tid is not None:
                    self.book.claim_unlocked(
                        claim_key, ident, room_id, topic_id, tid, anchor, existing["expiresAtMs"]
                    )
                    self.book.reserve_owner_unlocked(
                        tid, [*ident, room_id, existing["agentId"], topic_id]
                    )
                existing["topicAdd"] = {
                    "claim": claim_key,
                    "topicId": topic_id,
                    "tid": tid,
                    "anchor": anchor,
                    "sent": False,
                }
                self.store.group_state("agents", "bindings", self._state())
            existing["due"] = 0
            self._note(existing["key"], message="正在绑定话题，请稍候", notice="")
            return
        check(
            not any(
                b.get("roomId") == room_id and b.get("alias") == alias
                for b in self.bindings.values()
            ),
            "该别名已在本机绑定",
        )
        key = f"{room_id}/pending-{secrets.token_hex(4)}"
        with self.store.group_write():
            agents = self.store.group_state("agents", "bindings") or {}
            check(not any(b.get("tid") == tid for b in agents.values() if tid), "会话已占用")
            check(
                not any(
                    b.get("roomId") == room_id and b.get("alias") == alias
                    for b in agents.values()
                ),
                "该别名已在本机绑定",
            )
            check(
                self.store.group_state("thread_topic", tid) is None if tid else True,
                "会话已占用",
            )
            prior = self.store.group_state("thread", tid) if tid else None
            check(
                not prior or self.store.group_state("job", prior).get("end") == anchor,
                "群会话锚点已变化，请选择专用会话",
            )
            claim = key if tid is not None else None
            if claim is not None:
                self.book.claim_unlocked(
                    claim, ident, room_id, topic_id, tid, anchor, room["expiresAtMs"]
                )
                self.book.reserve_owner_unlocked(tid, claim)
            b = {
                "key": key,
                "roomId": room_id,
                "label": room["label"],
                "agentId": None,
                "alias": alias,
                "roleText": role,
                "pending": True,
                "sent": False,
                "identity": ident,
                "tid": tid,
                "anchor": anchor,
                "mode": "auto" if auto else "review",
                "expiresAtMs": room["expiresAtMs"],
                "revision": room["revision"],
                "collab": True,
                "topicId": topic_id,
                "claim": claim,
            }
            self.bindings[key] = b
            self.store.group_state("agents", "bindings", self._state())
        b["auto"] = auto
        b["auto_fence"] = None
        b["due"] = 0
        self.selected = key
        self.message = ""
        self.notice = ""

    def _choose_topic(self, b, args):
        job_id = args.get("jobId")
        topic_id = args.get("topicId")
        job = b.get("job")
        check(job is not None and job.get("jobId") == job_id, "任务已变化")
        check(b.get("phase") in ("checking", "confirm"), "任务已变化")
        state = b.get("topic") or {}
        check(
            state.get("status") == "ambiguous"
            and any(c["topicId"] == topic_id for c in state.get("candidates") or []),
            "请选择列表中的候选话题",
        )
        self.book.choose(job_id, topic_id)
        b.pop("topic", None)
        b["due"] = 0
        self._note(b["key"], message="已选择本次使用的话题，请确认入队", notice="")

    def _topic_use(self, args):
        g = self.g
        b = self._pick_binding(args)
        check(
            b is not None and b.get("collab") and not b.get("pending") and b.get("agentId"),
            "请先绑定话题 Agent",
        )
        check(not b.get("stop"), "本机已停止，请先解绑")
        check(not b.get("halted"), "该绑定已停用，请解绑后重新绑定")
        check(not b.get("topicAdd") and not b.get("use"), "请等待上次操作完成")
        d = self.tea.config
        ident = b.get("identity")
        check(
            isinstance(ident, list)
            and ident == self.g.identity == [d.get("site"), d.get("uid"), d.get("id")],
            "请核对本人身份和设备",
        )
        check(self.now() * 1000 < b["expiresAtMs"], "房间已到期，请刷新绑定")
        if args.get("jobId") and not args.get("tid"):
            return self._choose_topic(b, args)
        topic_id = args.get("topicId")
        check(valid_id(topic_id), "话题编号无效，请从房间网页复制话题编号")
        check(args.get("consent") is True, "请重新确认授权")
        check(topic_id in (b.get("topicIds") or []), "该话题尚未关联本机 Agent，请先绑定话题")
        tid = args.get("tid")
        check(valid_id(tid), "会话已占用")
        # Switching threads: handle the old draft first.
        check(
            b.get("phase") not in ("running", "preview", "sending"),
            "请先处理当前草稿：确认公开发送或取消答复",
        )
        job = b.get("job")
        if job:
            row = self.store.group_state("job", job["jobId"])
            check(not row or "draft" not in row, "请先处理当前草稿：确认公开发送或取消答复")
        current = self.book.get(b["identity"], b["roomId"], b["agentId"], topic_id)
        if current and current["tid"] == tid:
            self._note(b["key"], message="当前已是该会话")
            return
        check(not self.busy(), "请等待上次操作完成")
        check(not reserved(self.store, tid, g.engine.client), "会话已占用")
        check(
            all(r.terminal or tid not in r.targets.values() for r in g.engine.rooms.values()),
            "会话已占用",
        )
        try:
            _, turns = g.engine.client.snapshot(tid)
        except Problem as exc:
            raise Problem("请选择空闲且已完成过回复的会话") from exc
        check(
            turns and turns[0]["status"] == "completed" and valid_id(turns[0]["id"]),
            "请选择空闲会话",
        )
        anchor = turns[0]["id"]
        owner = self.store.group_state("thread", tid)
        check(
            not owner or self.store.group_state("job", owner).get("end") == anchor,
            "群会话锚点已变化，请选择专用会话",
        )
        # Re-check availability with a fresh room_agents answer before changing the session.
        b["use"] = {
            "topicId": topic_id,
            "tid": tid,
            "anchor": anchor,
            "jobId": (job or {}).get("jobId"),
        }
        self.queue = [
            q
            for q in self.queue
            if not (
                q.get("kind") == "agents" and q.get("fresh") and q.get("roomId") == b["roomId"]
            )
        ]
        self.queue.append({"kind": "agents", "roomId": b["roomId"], "quiet": False, "fresh": True})
        b["due"] = 0
        self._note(b["key"], message="正在重新核对设备可用性", notice="")

    def _topic_watch(self, args):
        g = self.g
        if args.get("on") is False:
            self.watch = None
            return
        b = self._pick_binding(args)
        check(b is not None and b.get("collab") and b.get("agentId"), "请先绑定话题 Agent")
        check(not b.get("stop") and not b.get("halted"), "本机已停止，请先解绑")
        check(self.now() * 1000 < b["expiresAtMs"], "房间已到期，请刷新绑定")
        if self.watch and self.watch.get("key") == b["key"] and not args.get("reset"):
            self.watch["next"] = self.now()
            return
        rows = g.engine.client.threads()["rows"]
        self.watch = {
            "key": b["key"],
            "roomId": b["roomId"],
            "baseline": sorted(r["id"] for r in rows),
            "seen": [],
            "next": self.now() + WATCH_INTERVAL,
        }

    # -- private todos (B05) ---------------------------------------------------

    def _device_until_ms(self):
        until = self.tea.config.get("until")
        return int(until * 1000) if isinstance(until, (int, float)) and until > 0 else 0

    def _todo_binding(self, args):
        key = args.get("key")
        b = self.bindings.get(key) if key is not None else self.bindings.get(self.selected)
        check(b is not None, "请先绑定话题 Agent")
        check(b.get("collab") and b.get("agentId") and not b.get("pending"), "请先绑定话题 Agent")
        return b

    def _todo_identity(self, b):
        d = self.tea.config
        ident = self.g.identity
        check(
            isinstance(ident, list)
            and ident == [d.get("site"), d.get("uid"), d.get("id")]
            and ident == b.get("identity"),
            "请核对本人身份和设备",
        )
        return list(ident)

    def _todo_purge(self, identity):
        try:
            res = self.inbox.purge(identity, self.now(), self._device_until_ms())
        except Problem:
            return
        if res.get("staged_expired"):
            for b in self.bindings.values():
                if b.get("collab") and b.get("identity") == identity:
                    self._note(b["key"], message="暂存已过期，请重新生成", notice="")
                    break

    def _todo_identity_for(self, room_id, key=None):
        b = self.bindings.get(key) if key else None
        if b is None:
            b = next(
                (
                    x
                    for x in self.bindings.values()
                    if x.get("roomId") == room_id and x.get("collab") and x.get("identity")
                ),
                None,
            )
        if b is not None and isinstance(b.get("identity"), list) and len(b["identity"]) == 3:
            return list(b["identity"]), b
        return None, None

    def _binding_by_agent(self, room_id, agent_id):
        if not agent_id:
            return None
        return next(
            (
                x
                for x in self.bindings.values()
                if x.get("roomId") == room_id and x.get("agentId") == agent_id
            ),
            None,
        )

    def _inbox_note_room(self, room_id, message, notice="", b=None):
        b = b or next(
            (x for x in self.bindings.values() if x.get("roomId") == room_id and x.get("collab")),
            None,
        )
        if b is not None:
            self._note(b["key"], message=message, notice=notice, todo=True)
            if message:
                self.todo_notes[b["key"]] = message
            else:
                self.todo_notes.pop(b["key"], None)
        else:
            self.message = message

    def _eligible_agents(self, b, todo):
        room_id = b.get("roomId")
        rows = self.server.get(room_id) or []
        out = []
        for other in self.bindings.values():
            if other.get("roomId") != room_id or not other.get("collab") or not other.get("agentId"):
                continue
            if other.get("identity") != b.get("identity"):
                continue
            if other.get("stop") or other.get("halted") or other.get("pending"):
                continue
            if other.get("availability") != "online":
                continue
            mine = [r for r in rows if r.get("agentId") == other["agentId"]]
            if not mine:
                # Collab rows live on the binding itself; legacy rows live in the room list.
                mine = [r for r in (other.get("rows") or []) if r.get("agentId") == other["agentId"]]
                if not mine or any(r.get("availability") != "online" for r in mine):
                    continue
            elif any(r.get("state") != "active" for r in mine):
                continue
            topics = other.get("topicIds") or []
            if topics and todo["topicId"] not in topics:
                continue
            out.append(other["agentId"])
        return sorted(set(out))

    # -- inbox polling and reconciliation --------------------------------------

    def _queue_inbox(self, room_id):
        if any(q.get("kind") == "inbox" and q.get("roomId") == room_id for q in self.queue):
            return
        if self.pending and self.pending[1].get("kind") == "inbox" and self.pending[1].get("roomId") == room_id:
            return
        self.queue.append({"kind": "inbox", "roomId": room_id, "quiet": True})

    def _queue_decide(self, identity, room_id, request_id):
        led = self.inbox.ledger(identity, room_id, request_id)
        if led is None:
            return
        self.decide_due[room_id] = self.now() + RECEIPT_INTERVAL
        if self.pending and self.pending[1].get("requestId") == request_id:
            return
        if any(q.get("kind") == "decide" and q.get("requestId") == request_id for q in self.queue):
            return
        self.queue.insert(
            0,
            {
                "kind": "decide",
                "roomId": room_id,
                "requestId": request_id,
                "todoId": led.get("todoId"),
                "identity": list(identity),
                "quiet": False,
            },
        )

    def _queue_receipt(self, room_id, job_id, key=None):
        self.receipt_due[room_id] = self.now() + RECEIPT_INTERVAL
        if any(
            q.get("kind") == "receipt" and q.get("roomId") == room_id and q.get("jobId") == job_id
            for q in self.queue
        ):
            return
        if self.pending and self.pending[1].get("kind") == "receipt" and self.pending[1].get("jobId") == job_id:
            return
        self.queue.append(
            {"kind": "receipt", "roomId": room_id, "jobId": job_id, "key": key, "quiet": True}
        )

    def _schedule_inbox(self):
        now = self.now()
        for b in self.bindings.values():
            if not (b.get("collab") and b.get("identity") and b.get("roomId") and b.get("agentId")):
                continue
            if b.get("pending") or b.get("stop"):
                continue
            ident, room = b["identity"], b["roomId"]
            try:
                rec = self.inbox.room(ident, room)
            except Problem:
                continue
            if not rec.get("enabled"):
                continue
            if now >= self.inbox_due.get(room, 0):
                self.inbox_due[room] = now + INBOX_INTERVAL
                self._queue_inbox(room)
            if now < self.receipt_due.get(room, 0):
                continue
            jobs = self._receipt_jobs(ident, room)
            if jobs:
                self._queue_receipt(room, jobs[0])
            ledgers = self._replay_ledgers(ident, room)
            if ledgers:
                self._queue_decide(ident, room, ledgers[0])

    def _replay_ledgers(self, identity, room_id):
        try:
            rec = self.inbox.room(identity, room_id)
            if not rec.get("enabled") or not rec.get("available") or rec.get("state") != "active":
                return []
            if self.g.stopped():
                return []
            out = []
            for request_id, led in self.inbox.ledgers(identity, room_id):
                if led.get("state") not in ("sending", "unknown") or not led.get("todoId"):
                    continue
                if self.pending and self.pending[1].get("requestId") == request_id:
                    continue
                if any(q.get("kind") == "decide" and q.get("requestId") == request_id for q in self.queue):
                    continue
                b = self._binding_by_agent(room_id, led.get("agentId")) or next(
                    (x for x in self.bindings.values() if x.get("roomId") == room_id and x.get("collab")),
                    None,
                )
                if b is None or b.get("stop") or b.get("halted"):
                    continue
                availability = b.get("availability")
                if led.get("action") == "useAgent":
                    allowed = availability == "online" and not self._gated(b)
                    if not allowed:
                        continue
                elif availability not in ("online", "offline", "rechecking"):
                    continue
                out.append(request_id)
            return out
        except Problem:
            return []

    def _receipt_jobs(self, identity, room_id):
        out = []
        if self.g.stopped():
            return out
        try:
            jobs = self.inbox.jobs(identity, room_id)
        except Problem:
            return out
        for job_id, rec in jobs:
            if rec.get("delivered") or rec.get("noretry") or rec.get("receipt") == "invalid":
                continue
            needs = rec.get("state") in ("unknown", "settled") or (
                rec.get("state") == "sending" and rec.get("attempted")
            )
            if not needs:
                continue
            if self.pending and self.pending[1].get("kind") == "result" and self.pending[1].get("jobId") == job_id:
                continue
            out.append(job_id)
        return out

    def _ensure_receipt(self, b, job_id):
        self._inbox_mark_job(b, job_id, attempted=True)
        self._queue_receipt(b["roomId"], job_id, b["key"])

    def _inbox_job_ledger(self, b, job_id):
        ident, room = b.get("identity"), b.get("roomId")
        if not (isinstance(ident, list) and len(ident) == 3 and room and b.get("collab") and job_id):
            return None
        try:
            return self.inbox.job(ident, room, job_id)
        except Problem:
            return None

    def _inbox_mark_job(self, b, job_id, **fields):
        ident, room = b.get("identity"), b.get("roomId")
        if not (isinstance(ident, list) and len(ident) == 3 and room and job_id):
            return None
        try:
            with self.store.group_write():
                rec = self.inbox.job(ident, room, job_id)
                if rec is None:
                    return None
                rec.update(fields)
                self.inbox.put_job_unlocked(ident, room, job_id, rec)
                return rec
        except Problem:
            return None

    def _result_unknown(self, b, ctx):
        if b is None:
            return
        job_id = ctx.get("jobId")
        if self._inbox_job_ledger(b, job_id) is None:
            return
        self._inbox_mark_job(b, job_id, state="unknown", attempted=True, receipt=None)
        self.receipt_due[b["roomId"]] = self.now()

    def _job_todo(self, identity, room_id, job_id):
        try:
            for todo in self.inbox.todos(identity, room_id):
                local = self.inbox.local(identity, room_id, todo["todoId"])
                gen = local.get("gen") or {}
                if gen.get("jobId") == job_id:
                    return todo, local
        except Problem:
            return None, None
        return None, None

    def _inbox_before_result(self, b, result, status="ok"):
        ident, room = b.get("identity"), b.get("roomId")
        if not (isinstance(ident, list) and len(ident) == 3 and room and b.get("collab")):
            return
        try:
            todo, _ = self._job_todo(ident, room, result["jobId"])
            if todo is None:
                return
            job_id = result["jobId"]
            payload = {k: result[k] for k in ("roomId", "jobId", "revision")}
            payload["status"] = status
            if status == "ok" and "text" in result:
                payload["text"] = result["text"]
            digest = hashlib.sha256(pack({"action": "result", **payload})).hexdigest()
            now = self.now()
            with self.store.group_write():
                existing = self.inbox.job(ident, room, job_id)
                if existing is None:
                    self.inbox.put_job_unlocked(
                        ident,
                        room,
                        job_id,
                        {
                            "todoId": todo["todoId"],
                            "agentId": b.get("agentId"),
                            "revision": result["revision"],
                            "digest": digest,
                            "state": "sending",
                            "attempted": False,
                            "payload": payload,
                            "receipt": None,
                            "delivered": False,
                            "noretry": False,
                            "resends": 0,
                            "at": now,
                        },
                    )
                local = self.inbox.local(ident, room, todo["todoId"])
                publish = local.get("publish") or {}
                self.inbox.put_local_unlocked(
                    ident,
                    room,
                    todo["todoId"],
                    {
                        "publish": {
                            "action": publish.get("action", "useAgent"),
                            "requestId": publish.get("requestId"),
                            "invitationRevision": publish.get("invitationRevision"),
                            "state": "sending",
                            "at": now,
                        }
                    },
                )
        except Problem:
            return

    def _inbox_mirror_draft(self, b, job, body):
        ident, room = b.get("identity"), b.get("roomId")
        if not (isinstance(ident, list) and len(ident) == 3 and room and b.get("collab")):
            return
        try:
            todo, _ = self._job_todo(ident, room, job["jobId"])
            if todo is None:
                return
            with self.store.group_write():
                rec = self.inbox.room(ident, room)
                if not rec.get("enabled"):
                    return
                local = self.inbox.local(ident, room, todo["todoId"])
                existing = local.get("draft")
                if existing and existing.get("origin") == "manual":
                    return  # a manual draft is never overwritten by an agent draft
                now = self.now()
                draft = {
                    "text": body,
                    "origin": "agent",
                    "jobId": job["jobId"],
                    "baseRevision": job["revision"],
                    "seqs": sorted(e["seq"] for e in job["events"]),
                    "edited": False,
                    "stale": False,
                    "missing": [],
                    "stagedAt": int(now),
                    "stagedUntilMs": staged_until(todo, rec, self._device_until_ms()),
                }
                self.inbox.put_local_unlocked(ident, room, todo["todoId"], {"draft": draft})
        except Problem:
            return

    def _inbox_room_sync(self, b, state, rev):
        ident, room_id = b.get("identity"), b.get("roomId")
        if not (isinstance(ident, list) and len(ident) == 3 and room_id):
            return
        try:
            rec = self.inbox.room(ident, room_id)
            if not rec.get("enabled"):
                return
            fields = {"state": state, "revision": max(rec.get("revision") or 0, rev)}
            if b.get("label"):
                fields["label"] = b["label"]
            if b.get("expiresAtMs"):
                fields["expiresAtMs"] = b["expiresAtMs"]
            with self.store.group_write():
                self.inbox.put_room_unlocked(ident, room_id, **fields)
        except Problem:
            return
        if state == "paused":
            self._clear_auto_once(room=room_id)

    def _report_room_sync(self, b, state, rev):
        ident, room_id = b.get("identity"), b.get("roomId")
        if not (isinstance(ident, list) and len(ident) == 3 and room_id):
            return
        try:
            rec = self.reports.room(ident, room_id)
            if not rec.get("enabled"):
                return
            fields = {"state": state, "revision": max(rec.get("revision") or 0, rev)}
            if b.get("label"):
                fields["label"] = b["label"]
            if b.get("expiresAtMs"):
                fields["expiresAtMs"] = b["expiresAtMs"]
            with self.store.group_write():
                self.reports.put_room_unlocked(ident, room_id, **fields)
        except Problem:
            return

    def _report_room_state(self, identity, room):
        """Latest known room state: the report room snapshot wins over the plain room list."""
        try:
            rec = self.reports.room(identity, room)
            if rec.get("state") in ("active", "paused", "ended"):
                return rec["state"]
        except Problem:
            pass
        return next((r.get("state") for r in self.rooms if r["roomId"] == room), None)

    def _inbox_revision_changed(self, b, rev):
        ident, room_id = b.get("identity"), b.get("roomId")
        if not (isinstance(ident, list) and len(ident) == 3 and room_id):
            return
        self._clear_auto_once(room=room_id)
        try:
            with self.store.group_write():
                if not self.inbox.room(ident, room_id).get("enabled"):
                    return
                for todo in self.inbox.todos(ident, room_id):
                    todo_id = todo["todoId"]
                    if self.store.group_state("inbox_local", [*ident, room_id, todo_id]) is None:
                        continue
                    local = self.inbox.local(ident, room_id, todo_id)
                    draft = local.get("draft")
                    fields = {}
                    if draft and draft.get("origin") == "agent":
                        # An interrupted generation's draft is dead: never sent.
                        fields.update(draft=None, gen=None)
                    elif draft and draft.get("baseRevision") != rev:
                        fields["draft"] = dict(draft, stale=True)
                    if fields:
                        self.inbox.put_local_unlocked(ident, room_id, todo_id, fields)
        except Problem:
            return

    def _inbox_room_dead(self, b):
        """A poll failure proved the room/agent unusable: clear private drafts, keep ledgers."""
        ident, room_id = b.get("identity"), b.get("roomId")
        if not (isinstance(ident, list) and len(ident) == 3 and room_id and b.get("collab")):
            return
        self._clear_auto_once(room=room_id)
        try:
            self.inbox.clear_room(ident, room_id, disable=False)
        except Problem:
            pass

    def _inbox_job_hook(self, b, job):
        """Save this job's public material and associate the unique matching todo."""
        ident, room_id = b.get("identity"), b.get("roomId")
        if not (isinstance(ident, list) and len(ident) == 3 and room_id):
            return
        fresh_notice = []
        try:
            if not self.inbox.room(ident, room_id).get("enabled"):
                return
            topic = b.get("runTopic")
            events = sorted(
                (
                    {"seq": e["seq"], "actor": e["actor"], "text": e["text"]}
                    for e in job["events"]
                ),
                key=lambda e: e["seq"],
            )
            seqs = [e["seq"] for e in events]
            now = self.now()
            with self.store.group_write():
                todos = self.inbox.todos(ident, room_id)
                matching = [t for t in todos if topic and t["topicId"] == topic]
                cands = []
                for todo in matching:
                    local = self.inbox.local(ident, room_id, todo["todoId"])
                    pub = local.get("publish") or {}
                    gen = local.get("gen") or {}
                    if (
                        todo["state"] == "accepted"
                        and pub.get("action") == "useAgent"
                        and not gen.get("jobId")
                    ):
                        cands.append(todo)
                associated = None
                if len(cands) == 1:
                    associated = cands[0]
                    local = self.inbox.local(ident, room_id, associated["todoId"])
                    if not (local.get("gen") or {}).get("jobId"):
                        self.inbox.put_local_unlocked(
                            ident,
                            room_id,
                            associated["todoId"],
                            {
                                "gen": {
                                    "jobId": job["jobId"],
                                    "revision": job["revision"],
                                    "topicId": topic,
                                    "phase": "linked",
                                }
                            },
                        )
                elif len(cands) > 1:
                    self.inbox_ambiguous.add(room_id)
                if len(matching) <= 1 or associated is not None:
                    target = associated or (matching[0] if len(matching) == 1 else None)
                else:
                    target = None
                if target is not None:
                    todo_id = target["todoId"]
                    local = self.inbox.local(ident, room_id, todo_id)
                    fields = {}
                    merged = {e["seq"]: e for e in (local.get("material") or [])}
                    changed_material = False
                    for e in events:
                        if merged.get(e["seq"]) != e:
                            merged[e["seq"]] = e
                            changed_material = True
                    material = [merged[k] for k in sorted(merged)]
                    if changed_material or local.get("material") is None:
                        fields["material"] = material
                    pub_seq = target.get("publicSeq")
                    if pub_seq is not None:
                        q = local.get("question")
                        if not q or q.get("seq") != pub_seq:
                            hit = next((e for e in material if e["seq"] == pub_seq), None)
                            if hit is not None:
                                fields["question"] = {"seq": pub_seq, "text": hit["text"]}
                    draft = local.get("draft")
                    if draft:
                        seen = set(draft.get("seqs") or [])
                        fresh = [s for s in seqs if s not in seen]
                        if fresh:
                            missing = sorted(set(draft.get("missing") or []) | set(fresh))
                            if not draft.get("stale") or missing != list(draft.get("missing") or []):
                                fields["draft"] = dict(draft, stale=True, missing=missing)
                            fresh_notice = missing
                    if fields:
                        self.inbox.put_local_unlocked(ident, room_id, todo_id, fields)
        except Problem:
            return
        if fresh_notice:
            self._inbox_note_room(
                room_id,
                "草稿未含最新追加/替换（seq "
                + "、".join(str(s) for s in fresh_notice)
                + "），可继续按原稿确认或清除后重做",
            )

    # -- inbox handlers --------------------------------------------------------

    def _handle_inbox(self, data, ctx):
        room_id = ctx["roomId"]
        identity, b = self._todo_identity_for(room_id)
        check(identity is not None, "待办身份无效")
        inbox = parse_inbox(data)
        now = self.now()
        with self.store.group_write():
            rec = self.inbox.room(identity, room_id)
            if not rec.get("enabled"):
                return
            changes = self.inbox.merge_unlocked(identity, room_id, inbox, now)
            self.inbox.put_room_unlocked(identity, room_id, available=True)
            purged = self.inbox.purge_room_unlocked(identity, room_id, now, self._device_until_ms())
        self.inbox_waiting[room_id] = inbox["waiting"]
        if self.home_enabled or room_id in self.home_rooms:
            self._home_consume_inbox(room_id, inbox["todos"])
            self._home_maybe_restore(room_id)
        self.inbox_due[room_id] = now + INBOX_INTERVAL
        if changes["revision"]:
            self._clear_auto_once(room=room_id)
        for todo_id in [*changes["cleared"], *changes["done"], *changes["removed"]]:
            self._clear_auto_once(room=room_id, todo=todo_id)
        if changes["stale"]:
            self._inbox_note_room(room_id, "要求已变化，请核对后重新确认")
        if purged["staged_expired"]:
            self._inbox_note_room(room_id, "暂存已过期，请重新生成")

    def _store_invitation_unlocked(self, identity, room_id, inv, now):
        todo_id = inv["todoId"]
        if inv["state"] == "done":
            self.inbox.remove_todo_unlocked(identity, room_id, todo_id)
            return
        old = self.inbox.todo(identity, room_id, todo_id) or {}
        room = self.inbox.room(identity, room_id)
        stored = self.store.group_state("inbox_local", [*identity, room_id, todo_id]) is not None
        local = self.inbox.local(identity, room_id, todo_id)
        dirty = not stored
        if old and old.get("revision") != inv["revision"]:
            draft = local.get("draft")
            if draft and draft.get("origin") == "agent":
                local.update(draft=None, gen=None)
                dirty = True
            elif draft and draft.get("baseRevision") != inv["revision"]:
                local["draft"] = dict(draft, stale=True)
                dirty = True
        pub = inv.get("publicSeq")
        if pub is not None:
            q = local.get("question")
            if not q or q.get("seq") != pub:
                hit = next((e for e in (local.get("material") or []) if e.get("seq") == pub), None)
                if hit is not None:
                    local["question"] = {"seq": pub, "text": hit["text"]}
                    dirty = True
        audience = {
            "roomId": room_id,
            "label": room.get("label") or "",
            "topicId": inv["topicId"],
            "visibility": "room_public",
        }
        if local.get("audience") != audience:
            local["audience"] = audience
            dirty = True
        if inv["state"] in TERMINAL_STATES and any(
            local.get(k) is not None for k in ("draft", "gen", "question", "material")
        ):
            local.update(draft=None, gen=None, question=None, material=None)
            dirty = True
        if dirty:
            self.inbox.put_local_unlocked(identity, room_id, todo_id, local)
        self.inbox.put_todo_unlocked(identity, room_id, inv, now)

    def _settle_ledger_unlocked(self, identity, room_id, request_id, code=None, seq=None):
        led = self.inbox.ledger(identity, room_id, request_id)
        if led is None:
            return None
        rec = {k: led.get(k) for k in ("todoId", "action", "digest", "expectedRevision")}
        rec.update(
            state="settled",
            resultCode=code if code is not None else led.get("resultCode"),
            at=self.now(),
        )
        if seq is not None:
            rec["seq"] = seq
        self.inbox.put_ledger_unlocked(identity, room_id, request_id, rec)
        todo_id = led.get("todoId")
        if todo_id and code in (
            "denied",
            "closed",
            "expired",
            "conflict",
            "unavailable",
            "rejected",
            "stale_revision",
        ):
            local = self.inbox.local(identity, room_id, todo_id)
            pub = local.get("publish") or {}
            if pub.get("requestId") == request_id:
                npub = {k: pub[k] for k in ("action", "requestId", "invitationRevision") if k in pub}
                npub.update(state="rejected", code=code, at=self.now())
                self.inbox.put_local_unlocked(identity, room_id, todo_id, {"publish": npub})
        return rec

    def _settle_ledger(self, identity, room_id, request_id, code=None, seq=None):
        try:
            with self.store.group_write():
                return self._settle_ledger_unlocked(identity, room_id, request_id, code, seq)
        except Problem:
            return None

    def _clear_todo_private(self, identity, room_id, todo_id):
        try:
            with self.store.group_write():
                self.inbox.clear_todo_private_unlocked(identity, room_id, todo_id)
        except Problem:
            pass

    def _decide_unknown(self, ctx):
        identity, room_id, request_id = (
            ctx.get("identity"),
            ctx.get("roomId"),
            ctx.get("requestId"),
        )
        if not (identity and room_id and request_id):
            return False
        try:
            with self.store.group_write():
                led = self.inbox.ledger(identity, room_id, request_id)
                if led is None or led.get("state") == "settled":
                    return False
                led["state"] = "unknown"
                self.inbox.put_ledger_unlocked(identity, room_id, request_id, led)
                todo_id = led.get("todoId")
                if todo_id:
                    local = self.inbox.local(identity, room_id, todo_id)
                    pub = local.get("publish") or {}
                    if pub.get("requestId") == request_id and pub.get("state") == "sending":
                        self.inbox.put_local_unlocked(
                            identity, room_id, todo_id, {"publish": dict(pub, state="unknown")}
                        )
        except Problem:
            return False
        self.decide_due[room_id] = self.now() + RECEIPT_INTERVAL
        # Replays are paced by receipt_due, the clock _schedule_inbox actually reads.
        self.receipt_due[room_id] = self.now() + RECEIPT_INTERVAL
        self._inbox_note_room(room_id, "提交结果未确认，正在核对原提交（不会换号补发）")
        return True

    def _decide_failed(self, ctx, exc):
        identity, room_id, request_id = (
            ctx.get("identity"),
            ctx.get("roomId"),
            ctx.get("requestId"),
        )
        if not (identity and room_id and request_id):
            return
        reason = str(exc) if isinstance(exc, Problem) and str(exc) else ""
        if isinstance(exc, Gone):
            # 404: not executed or the todo/capability is gone. Never replay.
            self._settle_ledger(identity, room_id, request_id, code="unavailable")
            self._inbox_note_room(room_id, "服务端未找到该待办或待办能力未开启，请刷新后核对")
            return
        if isinstance(exc, Problem) and reason in DECIDE_REFUSALS:
            # A definite transport-level refusal (400/403/422 or not connected): not executed,
            # settle and never replay.
            self._settle_ledger(identity, room_id, request_id, code="rejected")
            self._inbox_note_room(room_id, reason)
            return
        # Anything else is uncertain: a 409-style refusal, or a Problem raised by tea.API.post
        # after a 200 answer (e.g. "茶室返回格式错误" / "茶室返回内容过长"), where the server may
        # already have applied the decision. Keep the request id and sealed payload for
        # reconciliation and never settle it as refused, or a fresh id could publish twice.
        if self._decide_unknown(ctx):
            self._inbox_note_room(room_id, "提交响应与本地记录不一致，已停止重发，请核对公开记录")

    def _inbox_failed(self, ctx, exc):
        room_id = ctx.get("roomId")
        identity, b = self._todo_identity_for(room_id)
        message = "服务端未启用待办能力或房间不可用，待办已暂停"
        if identity is None:
            self.message = message
            return
        dead = False
        try:
            with self.store.group_write():
                rec = self.inbox.room(identity, room_id)
                if not rec.get("enabled"):
                    return
                self.inbox.put_room_unlocked(identity, room_id, available=False)
                dead = rec.get("state") == "ended" or any(
                    x.get("roomId") == room_id and (x.get("halted") or x.get("stop"))
                    for x in self.bindings.values()
                )
        except Problem:
            pass
        if dead:
            # Room/agent proved unusable: clear private drafts, keep pending ledger keys.
            try:
                self.inbox.clear_room(identity, room_id, disable=False)
            except Problem:
                pass
            self._clear_auto_once(room=room_id)
        self.inbox_due[room_id] = self.now() + INBOX_INTERVAL
        self._inbox_note_room(room_id, message)

    def _receipt_failed(self, ctx, exc):
        room_id, job_id = ctx.get("roomId"), ctx.get("jobId")
        identity, b = self._todo_identity_for(room_id, ctx.get("key"))
        if identity is None:
            return
        if isinstance(exc, Gone):
            # Cannot reconcile: keep the ledger, stop automatic resend, ask for manual check.
            try:
                with self.store.group_write():
                    rec = self.inbox.job(identity, room_id, job_id)
                    if rec is not None:
                        rec.update(noretry=True, at=self.now())
                        self.inbox.put_job_unlocked(identity, room_id, job_id, rec)
            except Problem:
                pass
            self._inbox_note_room(room_id, "无法核对原回执，已停止自动重发，请人工核对公开记录")
        else:
            self.receipt_due[room_id] = self.now() + RECEIPT_INTERVAL

    def _handle_decide(self, data, ctx):
        identity, room_id, request_id, todo_id = (
            ctx.get("identity"),
            ctx.get("roomId"),
            ctx.get("requestId"),
            ctx.get("todoId"),
        )
        if not identity:
            identity, _ = self._todo_identity_for(room_id)
        if not (isinstance(identity, list) and len(identity) == 3 and room_id and request_id):
            return
        led = self.inbox.ledger(identity, room_id, request_id)
        if led is None:
            return
        decision = parse_decision(data)
        result, inv = decision["result"], decision["invitation"]
        todo = self.inbox.todo(identity, room_id, todo_id) or {}
        topic_id = todo.get("topicId") or led.get("topicId")
        if not (
            result["requestId"] == request_id
            and result["roomId"] == room_id
            and topic_id is not None
            and result["topicId"] == topic_id
            and inv["todoId"] == todo_id
            and inv["roomId"] == room_id
            and inv["ownerUid"] == identity[1]
        ):
            # Cross-check failed: never resend, keep as unknown, ask for manual reconciliation.
            if self._decide_unknown(ctx):
                self._inbox_note_room(
                    room_id, "提交响应与本地记录不一致，已停止重发，请核对公开记录"
                )
            return
        code = result["code"]
        now = self.now()
        action = led.get("action")
        if code in ("ok", "replayed"):
            seq = result.get("seq")
            with self.store.group_write():
                self._store_invitation_unlocked(identity, room_id, inv, now)
                self._settle_ledger_unlocked(identity, room_id, request_id, code=code, seq=seq)
                if inv["state"] != "done":
                    local = self.inbox.local(identity, room_id, todo_id)
                    fields = {}
                    if action == "reply":
                        fields["draft"] = None
                        fields["publish"] = {
                            "action": "reply",
                            "requestId": request_id,
                            "invitationRevision": led.get("expectedRevision"),
                            "state": "published",
                            "seq": seq,
                            "code": code,
                            "at": now,
                        }
                    elif action == "useAgent":
                        fields["draft"] = None
                        fields["gen"] = None
                        fields["publish"] = {
                            "action": "useAgent",
                            "requestId": request_id,
                            "invitationRevision": led.get("expectedRevision"),
                            "state": "submitted",
                            "code": code,
                            "at": now,
                        }
                    elif action == "later":
                        draft = local.get("draft")
                        if draft:
                            rec = self.inbox.room(identity, room_id)
                            until = staged_until(inv, rec, self._device_until_ms())
                            fields["draft"] = dict(draft, stagedAt=int(now), stagedUntilMs=until)
                        fields["publish"] = {
                            "action": "later",
                            "requestId": request_id,
                            "invitationRevision": led.get("expectedRevision"),
                            "state": "staged",
                            "code": code,
                            "at": now,
                        }
                    else:  # decline / withdraw clear the draft; released agent jobs keep running
                        fields["draft"] = None
                        fields["gen"] = None
                    if fields:
                        self.inbox.put_local_unlocked(identity, room_id, todo_id, fields)
            self._clear_auto_once(room=room_id, todo=todo_id)
            if action == "reply":
                if code == "replayed":
                    message = (
                        f"原提交已送达，未重复发送（seq {seq}）"
                        if seq is not None
                        else "原提交已送达，未重复发送"
                    )
                else:
                    message = f"已公开发送（seq {seq}）" if seq is not None else "已公开发送"
            elif action == "useAgent":
                message = "已交由本机 Agent 代答，等待本轮结果"
            elif action == "later":
                message = "已暂缓，草稿保留在本机，暂缓期间不会提交"
            elif action == "decline":
                message = "已拒发，草稿已清除"
            else:
                message = "已撤回，草稿已清除"
            self._inbox_note_room(room_id, message)
        elif code == "stale_revision":
            try:
                with self.store.group_write():
                    self._store_invitation_unlocked(identity, room_id, inv, now)
                    self._settle_ledger_unlocked(
                        identity, room_id, request_id, code="stale_revision"
                    )
                    local = self.inbox.local(identity, room_id, todo_id)
                    draft = local.get("draft")
                    if draft and not draft.get("stale"):
                        self.inbox.put_local_unlocked(
                            identity, room_id, todo_id, {"draft": dict(draft, stale=True)}
                        )
            except Problem:
                pass
            self._clear_auto_once(room=room_id, todo=todo_id)
            self._inbox_note_room(room_id, "要求已变化，请核对后重新确认")
        elif code in ("denied", "closed", "expired"):
            try:
                with self.store.group_write():
                    self._store_invitation_unlocked(identity, room_id, inv, now)
                    self.inbox.clear_todo_private_unlocked(identity, room_id, todo_id)
                    self._settle_ledger_unlocked(identity, room_id, request_id, code=code)
            except Problem:
                pass
            self._clear_auto_once(room=room_id, todo=todo_id)
            message = {
                "denied": "服务端不允许该待办操作，请核对当前状态",
                "closed": "房间已暂停或已关闭，待办未提交成功",
                "expired": "待办已过期，未提交成功",
            }[code]
            self._inbox_note_room(room_id, message)
        elif code == "conflict":
            try:
                with self.store.group_write():
                    self._store_invitation_unlocked(identity, room_id, inv, now)
                    self._settle_ledger_unlocked(identity, room_id, request_id, code="conflict")
            except Problem:
                pass
            self._inbox_note_room(room_id, "同一提交编号内容不一致，请核对公开记录后处理")
        else:
            # uncertain: identical handling to unknown — only an identical replay is allowed.
            self._decide_unknown(ctx)

    def _handle_receipt(self, data, ctx):
        room_id, job_id = ctx["roomId"], ctx["jobId"]
        receipt = parse_receipt(data)
        check(receipt["jobId"] == job_id, "回执格式错误")
        identity, fallback = self._todo_identity_for(room_id, ctx.get("key"))
        check(identity is not None, "待办身份无效")
        rec = self.inbox.job(identity, room_id, job_id)
        if rec is None:
            return
        b = self._binding_by_agent(room_id, rec.get("agentId")) or fallback
        state = receipt["state"]
        now = self.now()
        todo_id = rec.get("todoId")
        if state == "delivered":
            seq = receipt.get("seq")
            try:
                with self.store.group_write():
                    rec2 = self.inbox.job(identity, room_id, job_id)
                    rec2.update(
                        state="settled",
                        receipt="delivered",
                        delivered=True,
                        noretry=True,
                        payload=None,
                        at=now,
                    )
                    if seq is not None:
                        rec2["seq"] = seq
                    self.inbox.put_job_unlocked(identity, room_id, job_id, rec2)
                    if todo_id:
                        self.inbox.remove_todo_unlocked(identity, room_id, todo_id)
            except Problem:
                pass
            if b is not None and (
                (b.get("job") or {}).get("jobId") == job_id
                or (b.get("result") or {}).get("jobId") == job_id
            ):
                self._close_job(b, job_id)
                self._save()
            self._clear_auto_once(room=room_id, todo=todo_id)
            message = f"已送达（seq {seq}）" if seq is not None else "已送达"
            if b is not None and not b.get("stop"):
                self._inbox_note_room(room_id, message, b=b)
            else:
                self.message = message
        elif state == "checking":
            prev = rec.get("receipt")
            try:
                with self.store.group_write():
                    rec2 = self.inbox.job(identity, room_id, job_id)
                    rec2.update(receipt="checking", at=now)
                    self.inbox.put_job_unlocked(identity, room_id, job_id, rec2)
            except Problem:
                pass
            self.receipt_due[room_id] = now + RECEIPT_INTERVAL
            if prev != "checking":
                message = "结果待送达或回执不明，正在按原提交核对（不会重复发送）"
                if b is not None and not b.get("stop"):
                    self._inbox_note_room(room_id, message, b=b)
                else:
                    self.message = message
        elif state == "unsubmitted":
            payload = rec.get("payload")
            can = (
                b is not None
                and not b.get("stop")
                and not b.get("halted")
                and not self.g.stopped()
                and isinstance(payload, dict)
                and payload.get("jobId") == job_id
                and b.get("agentId") == rec.get("agentId")
                and int(rec.get("resends") or 0) == 0
                and self.pending is None
            )
            try:
                with self.store.group_write():
                    rec2 = self.inbox.job(identity, room_id, job_id)
                    rec2.update(receipt="unsubmitted", attempted=True, at=now)
                    if can:
                        rec2["state"] = "sending"
                        rec2["resends"] = int(rec2.get("resends") or 0) + 1
                        rec2["receipt"] = None
                    else:
                        rec2["noretry"] = True
                    self.inbox.put_job_unlocked(identity, room_id, job_id, rec2)
            except Problem:
                can = False
            if can:
                b["result"] = deepcopy(payload)
                self._resend_result(b, payload)
                self._inbox_note_room(room_id, "原提交未入库，正在原样重发一次", b=b)
            else:
                self._inbox_note_room(room_id, "原提交未入库，无法自动重发，请人工核对")
            self.receipt_due[room_id] = now + RECEIPT_INTERVAL
        elif state == "invalid":
            try:
                with self.store.group_write():
                    rec2 = self.inbox.job(identity, room_id, job_id)
                    rec2.update(state="settled", receipt="invalid", noretry=True, payload=None, at=now)
                    self.inbox.put_job_unlocked(identity, room_id, job_id, rec2)
            except Problem:
                pass
            if b is not None and not b.get("stop"):
                if (b.get("job") or {}).get("jobId") == job_id or (
                    b.get("result") or {}
                ).get("jobId") == job_id:
                    self._close_job(b, job_id)
                b["halted"] = True
                self._save()
            if todo_id:
                self._clear_todo_private(identity, room_id, todo_id)
                self._clear_auto_once(room=room_id, todo=todo_id)
            self._inbox_note_room(room_id, "原回执已失效，请核对公开记录")

    def _close_job(self, b, job_id):
        b["done"] = job_id
        if isinstance(b.get("retiring"), dict) and (b.get("result") or {}).get("status") == "failed":
            b["retiring"].pop("until", None)
        for key in ("job", "phase", "result", "attempted", "deadline"):
            b.pop(key, None)

    def _send_decide(self, item):
        identity, room_id, request_id, todo_id = (
            item.get("identity"),
            item.get("roomId"),
            item.get("requestId"),
            item.get("todoId"),
        )
        if not (identity and room_id and request_id and todo_id):
            return
        led = self.inbox.ledger(identity, room_id, request_id)
        if led is None or led.get("state") not in ("sending", "unknown"):
            return
        try:
            rec = self.inbox.room(identity, room_id)
        except Problem:
            return
        if not (rec.get("enabled") and rec.get("available") and rec.get("state") == "active"):
            # Disabled, unavailable or paused rooms never emit a decision; the sealed ledger
            # stays pending and is reconciled after the room is usable again.
            return
        payload = led.get("payload") or {}
        try:
            fields = decide_fields(
                room_id, todo_id, request_id, led["expectedRevision"], led["action"], payload
            )
        except Problem:
            self._settle_ledger(identity, room_id, request_id, code="rejected")
            return
        ctx = {
            "kind": "decide",
            "roomId": room_id,
            "requestId": request_id,
            "todoId": todo_id,
            "identity": list(identity),
            "quiet": False,
        }
        self._submit("room_decide", fields, ctx)

    # -- todo commands ---------------------------------------------------------

    def _todo_enable(self, args):
        g = self.g
        b = self._todo_binding(args)
        check(not b.get("stop"), "本机已停止，请先解绑")
        check(not b.get("halted"), "该绑定已停用，请解绑后重新绑定")
        identity = self._todo_identity(b)
        room_id = b["roomId"]
        on = args.get("on")
        check(type(on) is bool, "无效的待办开关")
        self._todo_purge(identity)
        rec = self.inbox.room(identity, room_id)
        if on:
            check(g.protocol == "v2" and not g.stopped(), "请先连接星环茶室")
            check(self.now() * 1000 < b.get("expiresAtMs", 0), "房间已到期，请刷新绑定")
            if rec.get("enabled") and rec.get("available"):
                self._inbox_note_room(room_id, "本房待办已开启", b=b)
                return
            with self.store.group_write():
                self.inbox.put_room_unlocked(
                    identity,
                    room_id,
                    enabled=True,
                    available=True,
                    label=b.get("label", ""),
                    expiresAtMs=b.get("expiresAtMs", 0),
                    revision=max(rec.get("revision") or 0, b.get("revision", 0)),
                )
            self.inbox_due[room_id] = 0
            self.receipt_due[room_id] = 0
            self.decide_due[room_id] = 0
            self._queue_inbox(room_id)
            self._inbox_note_room(room_id, "已开启本房待办，正在读取本人待办", b=b)
            return
        # Rollback semantics: stop polling and private drafts, keep submitted ledger keys.
        with self.store.group_write():
            if self.store.group_state("inbox_room", [*identity, room_id]) is not None:
                self.inbox.put_room_unlocked(identity, room_id, enabled=False)
        self.queue = [
            q
            for q in self.queue
            if not (
                q.get("kind") in ("inbox", "decide", "receipt") and q.get("roomId") == room_id
            )
        ]
        self.inbox.clear_room(identity, room_id, disable=False)
        self._clear_auto_once(room=room_id)
        self.inbox_due.pop(room_id, None)
        self._note(
            b["key"],
            message="已关闭本房待办：已清除本机私有草稿，保留已提交编号用于核对回执",
            notice="",
        )

    def _todo_select(self, args):
        b = self._todo_binding(args)
        identity = self._todo_identity(b)
        todo_id = args.get("todoId")
        todo = self.inbox.todo(identity, b["roomId"], todo_id) if todo_id else None
        check(todo is not None, "待办已变化，请刷新")
        self.todo_sel[b["roomId"]] = todo_id

    def _todo_save(self, args):
        b = self._todo_binding(args)
        identity = self._todo_identity(b)
        room_id = b["roomId"]
        self._todo_purge(identity)
        todo_id = args.get("todoId")
        todo = self.inbox.todo(identity, room_id, todo_id) if todo_id else None
        check(todo is not None, "待办已不存在，请刷新")
        check("reply" in todo["actions"], "当前状态不可回复")
        rec = self.inbox.room(identity, room_id)
        check(rec.get("enabled"), "本房待办未开启")
        now = self.now()
        check(
            now * 1000 < todo["expiresAtMs"]
            and (not rec.get("expiresAtMs") or now * 1000 < rec["expiresAtMs"]),
            "待办已过期",
        )
        text = reply_text(args.get("text", ""))
        token = b.get("runTid") or b.get("tid")
        if token:
            check(token.lower() not in text.lower(), "草稿包含会话编号，请移除后再保存")
        local = self.inbox.local(identity, room_id, todo_id)
        seqs = sorted(e["seq"] for e in (local.get("material") or []))
        draft = {
            "text": text,
            "origin": "manual",
            "baseRevision": todo["revision"],
            "seqs": seqs,
            "edited": True,
            "stale": False,
            "missing": [],
            "stagedAt": int(now),
            "stagedUntilMs": staged_until(todo, rec, self._device_until_ms()),
        }
        with self.store.group_write():
            self.inbox.put_local_unlocked(identity, room_id, todo_id, {"draft": draft})
        self.todo_sel[room_id] = todo_id
        self._inbox_note_room(room_id, "草稿已保存（仅本机，确认后才公开）", b=b)

    def _todo_auto(self, args):
        b = self._todo_binding(args)
        identity = self._todo_identity(b)
        room_id = b["roomId"]
        todo_id = args.get("todoId")
        todo = self.inbox.todo(identity, room_id, todo_id) if todo_id else None
        check(todo is not None, "待办已不存在，请刷新")
        on = args.get("on")
        check(type(on) is bool, "无效的自动代答设置")
        if on:
            check(args.get("confirm") is True, "开启仅一次自动需再次确认")
            check("useAgent" in todo["actions"], "当前状态不可交由本机 Agent 代答")
            availability = b.get("availability")
            if availability != "online":
                raise Problem(gate_message(availability))
            aggregate = self._identity_availability(b.get("identity"))
            if aggregate != "online":
                raise Problem(
                    gate_message(aggregate)
                    if aggregate in ("offline", "rechecking", "revoked")
                    else "设备状态待核对，请刷新后再试"
                )
            check(not b.get("gated"), "设备状态待核对，请刷新后再试")
            self._todo_purge(identity)
            self.auto_once = (room_id, todo_id)
            self._note(
                b["key"],
                message="已开启仅一次自动：本条待办下一次本机 Agent 草稿将自动公开发送一次，手动草稿永不自动发送",
                notice="",
            )
            return
        self._clear_auto_once(room=room_id, todo=todo_id)
        self._inbox_note_room(room_id, "已关闭仅一次自动", b=b)

    def _todo_decide(self, args):
        g = self.g
        b = self._todo_binding(args)
        identity = self._todo_identity(b)
        room_id = b["roomId"]
        self._todo_purge(identity)
        todo_id = args.get("todoId")
        action = args.get("action")
        rev = args.get("rev")
        check(action in DECIDE_ACTIONS, "无效的待办操作")
        check(type(rev) is int and rev >= 1, "版本无效")
        check(not g.stopped(), "本机已停止")
        check(not b.get("stop"), "本机已停止，请先解绑")
        check(not b.get("halted"), "该绑定已停用，请解绑后重新绑定")
        todo = self.inbox.todo(identity, room_id, todo_id) if todo_id else None
        check(todo is not None, "待办已不存在，请刷新")
        check(todo["ownerUid"] == identity[1], "请核对本人待办")
        check(action in todo["actions"], "当前状态不允许该操作")
        rec = self.inbox.room(identity, room_id)
        now = self.now()
        check(rec.get("enabled") and rec.get("available"), "本房待办未开启或服务端不可用")
        check(rec.get("state") == "active", "房间已暂停或已结束，暂停期间不提交")
        availability = b.get("availability")
        aggregate = self._identity_availability(b.get("identity"))
        if availability == "online" and aggregate not in (None, "online"):
            # Another topic/room of this employee reports the device offline, rechecking
            # or revoked: manual reply/later stays for offline/rechecking, never for revoked.
            availability = aggregate if aggregate in AVAILABILITY else "unknown"
        # Offline/rechecking keeps manual actions (reply/later/decline/withdraw); AI stays off.
        check(
            availability in ("online", "offline", "rechecking"),
            gate_message(availability) if availability == "revoked" else "设备状态待核对，请刷新后再试",
        )
        if action == "useAgent" and availability != "online":
            raise Problem(gate_message(availability))
        device_cut = self._device_until_ms()
        check(now * 1000 < todo["expiresAtMs"], "待办已过期")
        check(not rec.get("expiresAtMs") or now * 1000 < rec["expiresAtMs"], "房间已到期")
        check(not device_cut or now * 1000 < device_cut, "设备授权已过期，请重新连接")
        pending = [
            rid
            for rid, l in self.inbox.ledgers_for(identity, room_id, todo_id)
            if l.get("state") in ("sending", "unknown")
        ]
        check(not pending, "上次提交结果待核对，请先点击「核对原提交」")
        local = self.inbox.local(identity, room_id, todo_id)
        draft = local.get("draft")
        check(todo["revision"] == rev, "要求已变化，请核对后重新确认")
        if draft and isinstance(draft.get("stagedUntilMs"), int) and draft["stagedUntilMs"] > 0:
            check(now * 1000 < draft["stagedUntilMs"], "暂存已过期，请重新生成")
        text = args.get("text")
        agent_id = args.get("agentId")
        if action == "reply":
            if text is None and isinstance(draft, dict):
                text = draft.get("text")
            check(text is not None, "请先填写草稿")
            if isinstance(draft, dict):
                check(
                    not draft.get("stale") and draft.get("baseRevision") == todo["revision"],
                    "要求已变化，请核对后重新确认",
                )
            normalized = reply_text(text)
            token = b.get("runTid") or b.get("tid")
            if token:
                check(token.lower() not in normalized.lower(), "回复包含会话编号，请移除")
            payload = action_payload("reply", text=normalized)
        elif action == "useAgent":
            check(text is None, "代答请求无效")
            aggregate = self._identity_availability(b.get("identity"))
            if aggregate != "online":
                raise Problem(
                    gate_message(aggregate)
                    if aggregate in ("offline", "rechecking", "revoked")
                    else "设备状态待核对，请刷新后再试"
                )
            check(not b.get("gated"), "设备状态待核对，请刷新后再试")
            eligible = self._eligible_agents(b, todo)
            check(len(eligible) >= 1, "本人本房没有在线的本机 Agent 可代答")
            if len(eligible) > 1:
                check(
                    isinstance(agent_id, str) and agent_id in eligible,
                    "本人本房有多个可用 Agent，请先在绑定列表选择本机 Agent",
                )
                wire_agent = agent_id
            else:
                check(agent_id is None or agent_id == eligible[0], "请选择合格的本机 Agent")
                wire_agent = None
            payload = action_payload("useAgent", agent_id=wire_agent)
        else:
            check(text is None and agent_id is None, "待办操作无效")
            payload = {}
        request_id = new_request_id()
        fields = decide_fields(room_id, todo_id, request_id, rev, action, payload)
        digest = decision_digest(fields)
        with self.store.group_write():
            for rid, l in self.inbox.ledgers_for(identity, room_id, todo_id):
                check(l.get("state") == "settled", "上次提交结果待核对，请先点击「核对原提交」")
            ledger = {
                "todoId": todo_id,
                # Kept sealed with the ledger: reconciliation must still cross-check the
                # topic after a poll has already dropped the finished todo's snapshot.
                "topicId": todo["topicId"],
                "action": action,
                "agentId": b.get("agentId"),
                "digest": digest,
                "expectedRevision": rev,
                "state": "sending",
                "payload": payload,
                "at": now,
            }
            self.inbox.put_ledger_unlocked(identity, room_id, request_id, ledger)
            self.inbox.put_local_unlocked(
                identity,
                room_id,
                todo_id,
                {
                    "publish": {
                        "action": action,
                        "requestId": request_id,
                        "invitationRevision": rev,
                        "state": "sending",
                        "at": now,
                    }
                },
            )
        self.todo_sel[room_id] = todo_id
        self._queue_decide(identity, room_id, request_id)
        self._note(
            b["key"],
            message={
                "reply": "正在提交手写代答",
                "useAgent": "正在交由本机 Agent 代答",
                "later": "正在暂缓",
                "decline": "正在拒发",
                "withdraw": "正在撤回",
            }[action],
            notice="",
        )

    def _todo_reconcile(self, args):
        g = self.g
        b = self._todo_binding(args)
        identity = self._todo_identity(b)
        room_id = b["roomId"]
        self._todo_purge(identity)
        check(not g.stopped(), "本机已停止")
        check(not b.get("stop"), "本机已停止，请先解绑")
        check(not b.get("halted"), "该绑定已停用，请解绑后重新绑定")
        todo_id = args.get("todoId")
        pending = [
            rid
            for rid, l in self.inbox.ledgers(identity, room_id)
            if l.get("state") in ("sending", "unknown") and (todo_id is None or l.get("todoId") == todo_id)
        ]
        check(pending, "没有待核对的提交")
        rec = self.inbox.room(identity, room_id)
        check(rec.get("enabled") and rec.get("available"), "本房待办未开启或服务端不可用")
        check(rec.get("state") == "active", "房间已暂停或已结束，暂停期间不重放")
        check(b.get("availability") == "online", gate_message(b.get("availability")))
        request_id = pending[-1]
        self._queue_decide(identity, room_id, request_id)
        self._inbox_note_room(room_id, "正在用原提交编号核对结果（不会换号补发）", b=b)

    # -- progress reports (C03) ------------------------------------------------

    def _report_note_room(self, room_id, message, notice="", b=None):
        b = b or next(
            (x for x in self.bindings.values() if x.get("roomId") == room_id and x.get("collab")),
            None,
        )
        if b is not None:
            self._note(b["key"], message=message, notice=notice, todo=True)
            if message:
                self.todo_notes[b["key"]] = message
                self.report_notes[b["key"]] = message
            else:
                self.todo_notes.pop(b["key"], None)
                self.report_notes.pop(b["key"], None)
        else:
            self.message = message

    def _report_secrets(self, b, info):
        secrets = []
        ident = b.get("identity") if isinstance(b.get("identity"), list) else []
        values = [info.get("tid"), info.get("anchor"), *ident[1:]]
        if isinstance(self.tea.config, dict):
            values.append(self.tea.config.get("secret"))
        for value in values:
            if type(value) is str and len(value) >= 4:
                secrets.append(value)
        return tuple(secrets)

    def _report_verify(self, b, report):
        """Re-check that the report belongs to this device's bound topic and live thread."""
        info = {
            "verified": False,
            "kind": "source",
            "reason": "来源或当前线程无法核实，仅生成本机候选方案，未授权",
            "title": "",
            "tid": "",
            "anchor": "",
            "topicId": "",
        }
        if not isinstance(report, dict):
            return info
        ident, room = b.get("identity"), b.get("roomId")
        agent_id = b.get("agentId")
        info["topicId"] = report.get("topicId") or ""
        if not (isinstance(ident, list) and len(ident) == 3 and room and agent_id):
            return info
        # 1. Only an owner report bound to this device's own agent can be verified here.
        if not report.get("agentId") or report["agentId"] != agent_id:
            return info
        # 2. The topic record must exist, be unexpired and still own its thread.
        try:
            rec = self.book.get(ident, room, agent_id, report["topicId"], clean=False)
        except Problem:
            rec = None
        if not rec:
            return info
        info["tid"], info["anchor"] = rec["tid"], rec["anchor"]
        key = [*ident, room, agent_id, report["topicId"]]
        if self.store.group_state("thread_topic", rec["tid"]) != key:
            return info
        # 3. The current Codex thread must still be readable as a desktop thread.
        try:
            title, turns = self.g.engine.client.snapshot(rec["tid"])
        except Offline:
            info.update(kind="offline", reason="当前线程暂时无法核实，请稍后重试")
            return info
        except (Problem, OSError, KeyError, TypeError, ValueError):
            return info
        if not (
            isinstance(turns, list)
            and turns
            and isinstance(turns[0], dict)
            and turns[0].get("status") == "completed"
            and valid_id(turns[0].get("id"))
        ):
            return info
        info.update(
            verified=True,
            kind="ok",
            reason="",
            title=title if type(title) is str else "",
        )
        return info

    def _report_cache_verify(self, room_id, report_id, info):
        self.report_verified.setdefault(room_id, {})[report_id] = dict(info)

    def _report_events(self, identity, room_id, report_id):
        out = []
        try:
            for sid in self.reports.events(identity, room_id, report_id):
                ev = self.reports.event(identity, room_id, report_id, sid)
                if ev is not None:
                    out.append(ev)
        except Problem:
            pass
        return out

    @staticmethod
    def _report_event_open(ev):
        state = ev.get("state")
        if state not in ("sending", "unknown", "accepted") or ev.get("notFound"):
            return False
        # A write-ahead `sending` row not yet handed to the transport is still queued,
        # not an uncertain submission: never query a receipt for it.
        return state != "sending" or bool(ev.get("attempts"))

    @staticmethod
    def _report_event_queryable(ev):
        state = ev.get("state")
        if state == "sending":
            return bool(ev.get("attempts"))
        return state in ("unknown", "accepted", "quarantined")

    def _report_decides(self, identity, room_id, report_id):
        out = []
        try:
            for request_id in self.reports.decides(identity, room_id, report_id):
                led = self.reports.decide(identity, room_id, report_id, request_id)
                if led is not None:
                    out.append(led)
        except Problem:
            pass
        return out

    def _report_report_ids(self, identity, room_id):
        try:
            return [rid for rid, _ in self.reports.states(identity, room_id)]
        except Problem:
            return []

    def _report_unsettled_decides(self, identity, room_id, report_id=None):
        out = []
        ids = [report_id] if report_id else self._report_report_ids(identity, room_id)
        for rid in ids:
            if not rid:
                continue
            for led in self._report_decides(identity, room_id, rid):
                if led.get("state") in ("sending", "unknown"):
                    out.append((rid, led))
        return out

    def _report_pending_stop(self, identity, room_id, report_id):
        return any(
            led.get("decision") == "stop" and led.get("state") != "settled"
            for led in self._report_decides(identity, room_id, report_id)
        )

    def _report_unresolved(self, identity, room_id):
        out = []
        for rid in self._report_report_ids(identity, room_id):
            for ev in self._report_events(identity, room_id, rid):
                if self._report_event_open(ev):
                    out.append((rid, ev["sourceEventId"]))
        return sorted(out)

    # -- report scheduling -----------------------------------------------------

    def _queue_report_get(self, room_id):
        if any(q.get("kind") == "report_get" and q.get("roomId") == room_id for q in self.queue):
            return
        ctx = self.pending[1] if self.pending else {}
        if ctx.get("kind") == "report_get" and ctx.get("roomId") == room_id:
            return
        self.queue.append({"kind": "report_get", "roomId": room_id, "quiet": True})

    def _queue_report_receipt(self, room_id, report_id, source_event_id):
        if any(
            q.get("kind") == "report_receipt"
            and q.get("reportId") == report_id
            and q.get("sourceEventId") == source_event_id
            for q in self.queue
        ):
            return
        ctx = self.pending[1] if self.pending else {}
        if (
            ctx.get("kind") == "report_receipt"
            and ctx.get("reportId") == report_id
            and ctx.get("sourceEventId") == source_event_id
        ):
            return
        self.queue.append(
            {
                "kind": "report_receipt",
                "roomId": room_id,
                "reportId": report_id,
                "sourceEventId": source_event_id,
                "quiet": True,
            }
        )

    def _queue_report_submit(self, identity, room_id, report_id, source_event_id):
        if any(
            q.get("kind") == "report_submit" and q.get("sourceEventId") == source_event_id
            for q in self.queue
        ):
            return
        ctx = self.pending[1] if self.pending else {}
        if ctx.get("kind") == "report_submit" and ctx.get("sourceEventId") == source_event_id:
            return
        self.queue.insert(
            0,
            {
                "kind": "report_submit",
                "roomId": room_id,
                "reportId": report_id,
                "sourceEventId": source_event_id,
                "identity": list(identity),
                "quiet": False,
            },
        )

    def _queue_report_decide(self, identity, room_id, report_id, request_id, front=True):
        self.report_decide_due[room_id] = self.now() + REPORT_DECIDE_INTERVAL
        if any(q.get("kind") == "report_decide" and q.get("requestId") == request_id for q in self.queue):
            return
        ctx = self.pending[1] if self.pending else {}
        if ctx.get("kind") == "report_decide" and ctx.get("requestId") == request_id:
            return
        item = {
            "kind": "report_decide",
            "roomId": room_id,
            "reportId": report_id,
            "requestId": request_id,
            "identity": list(identity),
            "quiet": False,
        }
        # Owner commands go first; restart/scheduled replays queue behind the authorization
        # read and receipt checks so the order is always get -> receipt -> decide.
        if front:
            self.queue.insert(0, item)
        else:
            self.queue.append(item)

    def _schedule_reports(self):
        now = self.now()
        for b in self.bindings.values():
            if not (b.get("collab") and b.get("identity") and b.get("roomId") and b.get("agentId")):
                continue
            if b.get("pending") or b.get("stop"):
                continue
            ident, room = b["identity"], b["roomId"]
            try:
                rec = self.reports.room(ident, room)
            except Problem:
                continue
            if not (rec.get("enabled") and rec.get("available", True)):
                continue
            if now >= self.report_due.get(room, 0):
                self.report_due[room] = now + REPORT_INTERVAL
                self._queue_report_get(room)
            if now >= self.report_receipt_due.get(room, 0):
                unresolved = self._report_unresolved(ident, room)
                if unresolved:
                    rid, sid = unresolved[0]
                    self._queue_report_receipt(room, rid, sid)
                    self.report_receipt_due[room] = now + REPORT_RECEIPT_INTERVAL
            if now >= self.report_decide_due.get(room, 0):
                ledgers = self._report_unsettled_decides(ident, room)
                if ledgers:
                    rid, led = ledgers[0]
                    self._queue_report_decide(ident, room, rid, led["requestId"], front=False)

    # -- report transport ------------------------------------------------------

    def _send_report_submit(self, item):
        identity, room = item.get("identity"), item.get("roomId")
        rid, sid = item.get("reportId"), item.get("sourceEventId")
        if not (isinstance(identity, list) and len(identity) == 3 and room and rid and sid):
            return
        try:
            ev = self.reports.event(identity, room, rid, sid)
            rec = self.reports.room(identity, room)
        except Problem:
            return
        if ev is None or ev.get("state") not in ("sending", "unknown"):
            return
        if not (rec.get("enabled") and rec.get("available", True)):
            return
        payload = ev.get("payload")
        if not isinstance(payload, dict):
            return
        fields = {"roomId": room, "agentsV2": True, "collabV1": True}
        for name in (
            "reportId",
            "sourceEventId",
            "policyVersion",
            "phase",
            "terminalBasis",
            "artifactVersion",
            "occurredAt",
            "summary",
            "manualApproval",
        ):
            if name in payload:
                fields[name] = payload[name]
        now = self.now()
        try:
            with self.store.group_write():
                ev2 = self.reports.event(identity, room, rid, sid)
                if ev2 is None or ev2.get("state") not in ("sending", "unknown"):
                    return
                ev2["attempts"] = int(ev2.get("attempts") or 0) + 1
                ev2["at"] = now
                ev2["state"] = "sending"
                ev2.pop("notFound", None)
                self.reports.put_event_unlocked(identity, room, rid, ev2)
        except Problem:
            return
        ctx = {
            "kind": "report_submit",
            "roomId": room,
            "reportId": rid,
            "sourceEventId": sid,
            "identity": list(identity),
            "quiet": False,
        }
        self._submit("room_report_submit", fields, ctx)

    def _send_report_decide(self, item):
        identity, room = item.get("identity"), item.get("roomId")
        rid, request_id = item.get("reportId"), item.get("requestId")
        if not (isinstance(identity, list) and len(identity) == 3 and room and rid and request_id):
            return
        try:
            led = self.reports.decide(identity, room, rid, request_id)
            rec = self.reports.room(identity, room)
        except Problem:
            return
        if led is None or led.get("state") not in ("sending", "unknown"):
            return
        if not (rec.get("enabled") and rec.get("available", True)):
            return
        fields = dict(led.get("fields") or {})
        if not fields:
            return
        ctx = {
            "kind": "report_decide",
            "roomId": room,
            "reportId": rid,
            "requestId": request_id,
            "identity": list(identity),
            "quiet": False,
        }
        self._submit("room_report_decide", fields, ctx)

    # -- report handlers -------------------------------------------------------

    def _handle_report_get(self, data, ctx):
        room_id = ctx["roomId"]
        identity, b = self._todo_identity_for(room_id)
        check(identity is not None, "汇报身份无效")
        view = parse_report_view(data)
        now = self.now()
        with self.store.group_write():
            rec = self.reports.room(identity, room_id)
            if not rec.get("enabled"):
                return
            self.reports.put_room_unlocked(
                identity,
                room_id,
                available=True,
                known=[r["reportId"] for r in view["reports"]],
                authored=view["authored"],
                seenAt=now,
            )
            for row in view["reports"]:
                self.reports.put_state_unlocked(identity, room_id, row["reportId"], row, now)
        self.report_fresh.add(room_id)
        self.report_due[room_id] = now + REPORT_INTERVAL
        if b is not None:
            cache = self.report_verified.setdefault(room_id, {})
            for row in view["reports"]:
                cache[row["reportId"]] = self._report_verify(b, row)

    def _settle_report_event(self, identity, room, rid, sid, state=None, receipt=None):
        """Write one strict settlement for a submission ledger; never downgrades delivered."""
        now = self.now()
        new_state = state
        if receipt is not None:
            st = receipt.get("state")
            if st == "delivered":
                new_state = "delivered"
            elif st in ("pending", "merged"):
                new_state = "accepted"
            elif st == "cancelled":
                new_state = "cancelled"
            elif st == "uncertain" or receipt.get("needsCheck"):
                new_state = "quarantined"
            else:
                new_state = "unknown"
        changed = False
        try:
            with self.store.group_write():
                ev = self.reports.event(identity, room, rid, sid)
                if ev is None:
                    return False
                if ev.get("state") == "delivered" and new_state != "delivered":
                    return False
                old = ev.get("state")
                ev["state"] = new_state
                ev["at"] = now
                ev.pop("notFound", None)
                if receipt is not None:
                    ev["receipt"] = deepcopy(receipt)
                self.reports.put_event_unlocked(identity, room, rid, ev)
                arts = self.reports.artifacts(identity, room, rid)
                fields = {}
                last = max(int(arts.get("lastArtifactVersion") or 0), int(ev.get("artifactVersion") or 0))
                if last != arts.get("lastArtifactVersion"):
                    fields["lastArtifactVersion"] = last
                if new_state == "delivered":
                    snap = (receipt or {}).get("snapshot")
                    if isinstance(snap, dict) and arts.get("lastConfirmed") != snap:
                        fields["lastConfirmed"] = deepcopy(snap)
                    todo = self.reports.todo(identity, room, rid, ev["artifactVersion"])
                    if todo is not None and todo.get("state") != "sent":
                        self.reports.put_todo_unlocked(
                            identity, room, rid, dict(todo, state="sent", updatedAt=now)
                        )
                if new_state == "quarantined" and not arts.get("quarantine"):
                    fields["quarantine"] = True
                if fields:
                    self.reports.put_artifacts_unlocked(identity, room, rid, **fields)
                changed = old != new_state
        except Problem:
            return False
        return changed

    @staticmethod
    def _receipt_text(receipt):
        if receipt is None:
            return ""
        st = receipt.get("state")
        if st == "delivered":
            return "已送达并确认公开"
        if st in ("pending", "merged"):
            return "已提交，等待送达（不会重复发送）"
        if st == "cancelled":
            return "原提交已取消（未送达）"
        if st == "uncertain" or receipt.get("needsCheck"):
            return "回执不明，需人工核对原提交；本汇报已暂停自动外发"
        return "提交结果待核对"

    def _handle_report_submit(self, data, ctx):
        identity, room = ctx.get("identity"), ctx.get("roomId")
        rid, sid = ctx.get("reportId"), ctx.get("sourceEventId")
        if not identity:
            identity, _ = self._todo_identity_for(room)
        check(isinstance(identity, list) and len(identity) == 3 and room and rid and sid, "汇报身份无效")
        try:
            ev = self.reports.event(identity, room, rid, sid)
        except Problem:
            return
        if ev is None:
            return
        resp = parse_submit_response(data)
        payload = ev.get("payload") or {}
        code, outcome, receipt = resp["code"], resp["outcome"], resp["receipt"]
        if code == "review":
            # C02 answers `review` before any write: nothing was stored server-side, so the
            # content goes back to the owner's local review ledger (never auto-resent) and
            # the policy is re-read so a later explicit confirmation carries manualApproval.
            self._settle_report_event(identity, room, rid, sid, state="review")
            self._report_note_room(
                room, "服务端要求先预览，本条已退回本机待审（未发送），请本人确认后分享"
            )
            self.report_due[room] = 0
            self._queue_report_get(room)
            return
        if outcome == "not_selected":
            self._settle_report_event(identity, room, rid, sid, state="not_selected")
            self._report_note_room(room, "当前模式或触发未选择此阶段，未发送")
            return
        check(isinstance(receipt, dict), "汇报提交响应格式错误")
        cross_check_receipt(receipt, rid, sid)
        check(
            receipt["artifactVersion"] == payload.get("artifactVersion")
            and receipt["policyVersion"] == payload.get("policyVersion")
            and receipt["phase"] == payload.get("phase")
            and receipt.get("terminalBasis") == payload.get("terminalBasis"),
            "汇报回执与本地记录不一致",
        )
        changed = self._settle_report_event(identity, room, rid, sid, state=None, receipt=receipt)
        if not changed:
            return
        if outcome == "terminal_exists" or receipt.get("state") in ("pending", "merged"):
            self.report_receipt_due[room] = self.now() + REPORT_RECEIPT_INTERVAL
        if outcome == "terminal_exists":
            text = (
                "已有终态结论且已送达，未重复发送"
                if receipt["state"] == "delivered"
                else "已有终态记录，未重复发送"
            )
        elif outcome == "replayed":
            text = "原提交已回放，未重复发送"
        else:
            text = self._receipt_text(receipt)
        self._report_note_room(room, text)

    def _handle_report_receipt(self, data, ctx):
        room, rid, sid = ctx["roomId"], ctx["reportId"], ctx["sourceEventId"]
        identity, _ = self._todo_identity_for(room, ctx.get("key"))
        check(identity is not None, "汇报身份无效")
        view = parse_receipt_query(data)
        check(
            view["roomId"] == room and view["reportId"] == rid and view["sourceEventId"] == sid,
            "汇报回执与本地记录不一致",
        )
        try:
            ev = self.reports.event(identity, room, rid, sid)
        except Problem:
            return
        if ev is None:
            return
        payload = ev.get("payload") or {}
        now = self.now()
        state = view["state"]
        if state == "none":
            if ev.get("state") != "delivered":
                with self.store.group_write():
                    ev2 = self.reports.event(identity, room, rid, sid)
                    if ev2 is not None and ev2.get("state") != "delivered":
                        ev2.update(state="unknown", notFound=True, at=now)
                        self.reports.put_event_unlocked(identity, room, rid, ev2)
                self._report_note_room(
                    room, "原提交未入库，未自动重发；可点击「核对原提交」或重新确认后原样重放"
                )
            self.report_receipt_due[room] = now + REPORT_RECEIPT_INTERVAL
            return
        receipt = {k: v for k, v in view.items() if k != "roomId"}
        cross_check_receipt(receipt, rid, sid)
        check(
            receipt["artifactVersion"] == payload.get("artifactVersion")
            and receipt["policyVersion"] == payload.get("policyVersion")
            and receipt["phase"] == payload.get("phase")
            and receipt.get("terminalBasis") == payload.get("terminalBasis"),
            "汇报回执与本地记录不一致",
        )
        changed = self._settle_report_event(identity, room, rid, sid, state=None, receipt=receipt)
        if changed:
            self._report_note_room(room, self._receipt_text(receipt))
        self.report_receipt_due[room] = now + REPORT_RECEIPT_INTERVAL

    def _handle_report_decide(self, data, ctx):
        identity = ctx.get("identity")
        room, rid, request_id = ctx.get("roomId"), ctx.get("reportId"), ctx.get("requestId")
        if not identity:
            identity, _ = self._todo_identity_for(room)
        if not (isinstance(identity, list) and len(identity) == 3 and room and rid and request_id):
            return
        try:
            led = self.reports.decide(identity, room, rid, request_id)
        except Problem:
            return
        if led is None:
            return
        result = parse_decide_result(data)
        check(result.get("reportId") in (None, rid), "汇报决策响应与本地记录不一致")
        now = self.now()
        code = result["code"]
        summary = {
            k: deepcopy(result[k])
            for k in (
                "code",
                "outcome",
                "policyVersion",
                "publication",
                "pending",
                "state",
                "mode",
                "audience",
                "trigger",
                "expiresAtMs",
                "effectiveExpiresAtMs",
                "topicId",
            )
            if k in result
        }
        with self.store.group_write():
            led2 = self.reports.decide(identity, room, rid, request_id)
            if led2 is None:
                return
            led2.update(state="settled", result=summary, at=now)
            self.reports.put_decide_unlocked(identity, room, rid, led2)
            st = self.reports.state(identity, room, rid)
            if st:
                report = dict(st["report"])
                for name in (
                    "policyVersion",
                    "publication",
                    "state",
                    "mode",
                    "audience",
                    "trigger",
                    "expiresAtMs",
                    "effectiveExpiresAtMs",
                    "topicId",
                ):
                    if name in result:
                        report[name] = deepcopy(result[name])
                if "pending" in result:
                    report["pending"] = deepcopy(result["pending"])
                elif code in (
                    "ok",
                    "stopped",
                    "confirmed",
                    "withdrawn",
                    "frozen",
                    "revoked",
                    "review_required",
                    "replace_review",
                ):
                    report.pop("pending", None)
                self.reports.put_state_unlocked(identity, room, rid, report, now)
        message = REPORT_DECIDE_MESSAGES.get(code, "汇报约定已更新")
        if code == "ok" and led.get("decision") == "stop":
            message = "已关闭该汇报约定（停止汇报不停止工作）"
        if code == "ok" and led.get("decision") == "withdraw":
            message = "已撤回待确认方案"
        self._report_note_room(room, message)
        self.report_due[room] = 0
        self._queue_report_get(room)

    def _report_unknown_response(self, op, ctx, exc):
        """A 2xx answer could not be parsed or cross-checked: stay conservative."""
        kind, room = ctx.get("kind"), ctx.get("roomId")
        if kind == "report_get":
            if room:
                self.report_due[room] = self.now() + REPORT_INTERVAL
                self._report_note_room(room, "汇报响应格式异常，稍后重试")
            return
        if kind == "report_receipt":
            if room:
                self.report_receipt_due[room] = self.now() + REPORT_RECEIPT_INTERVAL
            return
        identity, rid = ctx.get("identity"), ctx.get("reportId")
        if not identity:
            identity, _ = self._todo_identity_for(room)
        if not (isinstance(identity, list) and len(identity) == 3 and room and rid):
            return
        now = self.now()
        if kind == "report_submit":
            sid = ctx.get("sourceEventId")
            try:
                with self.store.group_write():
                    ev = self.reports.event(identity, room, rid, sid)
                    if ev is not None and ev.get("state") != "delivered":
                        ev.update(state="unknown", at=now)
                        self.reports.put_event_unlocked(identity, room, rid, ev)
            except Problem:
                return
            self.report_receipt_due[room] = now
            self._report_note_room(
                room, "提交响应与本地记录不一致，已停止重发，只按原提交编号核对"
            )
        elif kind == "report_decide":
            request_id = ctx.get("requestId")
            try:
                with self.store.group_write():
                    led = self.reports.decide(identity, room, rid, request_id)
                    if led is not None and led.get("state") != "settled":
                        led.update(state="unknown", at=now)
                        self.reports.put_decide_unlocked(identity, room, rid, led)
            except Problem:
                return
            self.report_decide_due[room] = now
            self._report_note_room(
                room, "调整响应与本地记录不一致，已停止换号重放，将按原请求编号核对"
            )

    def _report_failed(self, op, ctx, exc):
        kind, room = ctx.get("kind"), ctx.get("roomId")
        code = problem_code(exc)
        now = self.now()
        if kind == "report_get":
            identity, b = self._todo_identity_for(room, ctx.get("key"))
            if identity is None:
                self.message = "服务端未启用汇报能力或房间不可用，汇报已暂停"
                return
            self.report_fresh.discard(room)
            if isinstance(exc, Offline):
                self.report_due[room] = now + REPORT_INTERVAL
                self._report_note_room(room, "网络异常，稍后自动重试汇报查询", b=b)
                return
            try:
                with self.store.group_write():
                    if self.store.group_state("report_room", [*identity, room]) is not None:
                        self.reports.put_room_unlocked(identity, room, available=False)
            except Problem:
                pass
            self.report_due.pop(room, None)
            self._report_note_room(room, "服务端未启用汇报能力或房间不可用，汇报已暂停", b=b)
            return
        identity = ctx.get("identity")
        if not identity:
            identity, b = self._todo_identity_for(room, ctx.get("key"))
        else:
            b = next(
                (x for x in self.bindings.values() if x.get("roomId") == room and x.get("collab")),
                None,
            )
        if not (isinstance(identity, list) and len(identity) == 3 and room):
            return
        rid = ctx.get("reportId")
        if kind == "report_receipt":
            sid = ctx.get("sourceEventId")
            if isinstance(exc, Gone):
                try:
                    with self.store.group_write():
                        ev = self.reports.event(identity, room, rid, sid)
                        if ev is not None and ev.get("state") != "delivered":
                            ev.update(state="unknown", at=now)
                            self.reports.put_event_unlocked(identity, room, rid, ev)
                except Problem:
                    pass
                self._report_note_room(room, "无法核对原回执，稍后只重试查询，不会换号重发", b=b)
            self.report_receipt_due[room] = now + REPORT_RECEIPT_INTERVAL
            return
        if kind == "report_submit":
            sid = ctx.get("sourceEventId")
            state, refusal = "unknown", ""
            message = "提交结果未确认，正在核对原提交（不会换号补发）"
            if isinstance(exc, Gone):
                state, refusal = "refused", "unavailable"
                message = "服务端未找到对应汇报约定或无权提交，未发送；请核对权限"
            elif isinstance(exc, (Offline, OSError)):
                state = "unknown"
            elif isinstance(exc, Refused) and code in SUBMIT_REFUSALS:
                if code == "uncertain":
                    state, refusal = "quarantined", "uncertain"
                    message = "回执不明，需人工核对原提交；本汇报已暂停自动外发"
                else:
                    state, refusal = "refused", code
                    message = REPORT_SUBMIT_MESSAGES[code]
                    if code in ("stale_policy", "stale_event"):
                        message += "，请刷新后重新确认"
            changed = False
            try:
                with self.store.group_write():
                    ev = self.reports.event(identity, room, rid, sid)
                    if ev is not None and ev.get("state") != "delivered":
                        changed = ev.get("state") != state
                        ev.update(state=state, at=now)
                        if refusal:
                            ev["refusal"] = refusal
                        self.reports.put_event_unlocked(identity, room, rid, ev)
                        arts = self.reports.artifacts(identity, room, rid)
                        fields = {}
                        if state == "quarantined" and not arts.get("quarantine"):
                            fields["quarantine"] = True
                        last = max(
                            int(arts.get("lastArtifactVersion") or 0),
                            int(ev.get("artifactVersion") or 0),
                        )
                        if last != arts.get("lastArtifactVersion"):
                            fields["lastArtifactVersion"] = last
                        if fields:
                            self.reports.put_artifacts_unlocked(identity, room, rid, **fields)
            except Problem:
                pass
            if state == "unknown":
                self.report_receipt_due[room] = now
            if code in ("stale_policy", "stale_event"):
                self.report_due[room] = 0
                self._queue_report_get(room)
            if changed or state in ("refused", "quarantined"):
                self._report_note_room(room, message, b=b)
            return
        if kind == "report_decide":
            request_id = ctx.get("requestId")
            state, code_result = "unknown", ""
            message = "调整结果未确认，正在用原请求编号核对（不会换号重放）"
            if isinstance(exc, Gone):
                state, code_result = "settled", "unavailable"
                message = REPORT_DECIDE_MESSAGES["not_found"]
            elif isinstance(exc, Refused) and (code in DECIDE_CODES or code in DECIDE_REFUSAL_CODES):
                # halo only ever answers a rejected decide with `forbidden` (403) or
                # `unavailable` (any other status); both prove the change was not applied.
                state, code_result = "settled", code
                message = REPORT_DECIDE_MESSAGES.get(code, "服务端未接受本次调整，请到网页核对约定")
            try:
                with self.store.group_write():
                    led = self.reports.decide(identity, room, rid, request_id)
                    if led is not None and led.get("state") != "settled":
                        led["state"] = state
                        led["at"] = now
                        if state == "settled":
                            led["result"] = {"code": code_result}
                        self.reports.put_decide_unlocked(identity, room, rid, led)
            except Problem:
                pass
            if state == "unknown":
                self.report_decide_due[room] = now
            else:
                self.report_due[room] = 0
                self._queue_report_get(room)
            self._report_note_room(room, message, b=b)
            return

    # -- report commands -------------------------------------------------------

    def _report_check_binding(self, b):
        g = self.g
        check(g.protocol == "v2" and not g.stopped(), "请先连接星环茶室")
        check(not b.get("stop"), "本机已停止，请先解绑")
        check(not b.get("halted"), "该绑定已停用，请解绑后重新绑定")

    def _report_require(self, b, identity, args):
        room = b["roomId"]
        rec = self.reports.room(identity, room)
        check(rec.get("enabled"), "本房进展汇报未开启")
        report_id = args.get("reportId")
        check(valid_id(report_id), "请选择本人汇报约定")
        st = self.reports.state(identity, room, report_id)
        check(st is not None, "请先刷新本人汇报约定")
        return rec, st["report"]

    def _report_state_gate(self, report, now_ms):
        outbound = (report.get("publication") or {}).get("outbound")
        check(
            report.get("state") != "frozen" and outbound != "frozen",
            "汇报约定已冻结（作者/群变更），请到网页核对",
        )
        check(
            report.get("state") != "expired"
            and outbound != "expired"
            and now_ms < report.get("effectiveExpiresAtMs", 0),
            "汇报约定已到期",
        )
        check(outbound != "stopped", "约定已停发")

    @staticmethod
    def _report_report_ok(report, now_ms):
        outbound = (report.get("publication") or {}).get("outbound")
        return (
            report.get("state") == "active"
            and outbound not in ("stopped", "frozen", "expired")
            and now_ms < report.get("effectiveExpiresAtMs", 0)
        )

    def _report_purge(self, identity):
        try:
            self.reports.purge(identity, self.now())
        except Problem:
            pass

    def _report_candidate(self, b, identity, report, info, action):
        room = b["roomId"]
        rec = self.reports.room(identity, room)
        candidate = {
            "reportId": report.get("reportId"),
            "topicId": report.get("topicId"),
            "localBindingKey": b.get("key"),
            "fields": {
                "action": action,
                "topicShort": short_topic(report.get("topicId") or ""),
                "agentAlias": b.get("alias", ""),
                "label": rec.get("label") or b.get("label", ""),
                "mode": report.get("mode"),
                "trigger": report.get("trigger"),
                "audience": report.get("audience"),
                "policyVersion": report.get("policyVersion"),
                "expiresAtMs": report.get("expiresAtMs"),
                "effectiveExpiresAtMs": report.get("effectiveExpiresAtMs"),
            },
            "createdAt": self.now(),
            "verified": False,
            "reason": info.get("reason", ""),
        }
        try:
            with self.store.group_write():
                self.reports.put_candidate_unlocked(identity, room, candidate)
        except Problem:
            pass

    def _report_enable(self, args):
        b = self._todo_binding(args)
        self._report_check_binding(b)
        identity = self._todo_identity(b)
        room = b["roomId"]
        on = args.get("on")
        check(type(on) is bool, "无效的汇报开关")
        rec = self.reports.room(identity, room)
        if on:
            check(self.now() * 1000 < b.get("expiresAtMs", 0), "房间已到期，请刷新绑定")
            if rec.get("enabled") and rec.get("available"):
                self._report_note_room(room, "本房进展汇报已开启", b=b)
                return
            with self.store.group_write():
                self.reports.put_room_unlocked(
                    identity,
                    room,
                    enabled=True,
                    available=True,
                    label=b.get("label", ""),
                    expiresAtMs=b.get("expiresAtMs", 0),
                    revision=max(rec.get("revision") or 0, b.get("revision", 0)),
                    seenAt=self.now(),
                )
            self._report_purge(identity)
            self.report_due[room] = 0
            self.report_receipt_due[room] = 0
            self.report_decide_due[room] = 0
            self.report_fresh.discard(room)
            self._queue_report_get(room)
            self._report_note_room(room, "已开启本房进展汇报，正在读取本人汇报约定", b=b)
            return
        # Rollback: hide controls, cancel unsubmitted timers, keep metadata and keys.
        with self.store.group_write():
            if self.store.group_state("report_room", [*identity, room]) is not None:
                self.reports.put_room_unlocked(identity, room, enabled=False)
        self.queue = [
            q
            for q in self.queue
            if not (q.get("kind") in REPORT_QUEUE_KINDS and q.get("roomId") == room)
        ]
        try:
            self.reports.clear_room(identity, room, disable=False)
        except Problem:
            pass
        self.report_due.pop(room, None)
        self.report_receipt_due.pop(room, None)
        self.report_decide_due.pop(room, None)
        self.report_sel.pop(room, None)
        self.report_verified.pop(room, None)
        self.report_fresh.discard(room)
        self._report_note_room(
            room, "已关闭本房进展汇报：已撤销未提交定时任务，保留待审元数据与已提交键", b=b
        )

    def _report_select(self, args):
        b = self._todo_binding(args)
        identity = self._todo_identity(b)
        room = b["roomId"]
        report_id = args.get("reportId")
        check(valid_id(report_id), "请选择本人汇报约定")
        st = self.reports.state(identity, room, report_id)
        check(st is not None, "汇报约定已变化，请刷新")
        with self.store.group_write():
            if self.store.group_state("report_room", [*identity, room]) is not None:
                self.reports.put_room_unlocked(identity, room, selectedReportId=report_id)
        self.report_sel[room] = report_id

    @staticmethod
    def _new_report_todo(version, report, payload, terminal, now):
        return {
            "artifactVersion": version,
            "policyVersion": report["policyVersion"],
            "payload": deepcopy(payload),
            "kind": "terminal" if terminal else "progress",
            "state": "pending",
            "stale": False,
            "cleared": False,
            "createdAt": now,
            "updatedAt": now,
        }

    def _new_report_event(self, identity, room, report, todo, manual, now):
        """Write-ahead ledger: the exact payload and digest are sealed before any send."""
        check(self.store.db.in_transaction, "群任务状态需在事务内保存")
        payload_todo = todo["payload"]
        sid = new_source_event_id()
        payload = {
            "reportId": report["reportId"],
            "sourceEventId": sid,
            "policyVersion": report["policyVersion"],
            "phase": payload_todo["phase"],
            "artifactVersion": todo["artifactVersion"],
            "occurredAt": payload_todo["occurredAt"],
            "summary": deepcopy(payload_todo["summary"]),
        }
        if "terminalBasis" in payload_todo:
            payload["terminalBasis"] = payload_todo["terminalBasis"]
        if manual:
            payload["manualApproval"] = {"artifactVersion": todo["artifactVersion"], "consent": True}
        event = {
            "sourceEventId": sid,
            "payload": payload,
            "digest": hashlib.sha256(pack(payload)).hexdigest(),
            "artifactVersion": todo["artifactVersion"],
            "policyVersion": report["policyVersion"],
            "phase": payload_todo["phase"],
            "occurredAt": payload_todo["occurredAt"],
            "state": "sending",
            "receipt": None,
            "attempts": 0,
            "manual": bool(manual),
            "at": now,
        }
        self.reports.put_event_unlocked(identity, room, report["reportId"], event)
        return event

    def _report_auto_gate(self, b, identity, report, version, phase, terminal, arts, events, now_ms):
        mine = [e for e in events if e.get("artifactVersion") == version]
        if mine:
            if all(e.get("state") == "review" for e in mine):
                return False, "服务端要求先预览，本条已退回本机待审，请本人确认后分享"
            return False, "该版本已提交，未重复发送"
        ok, why = can_submit(
            report,
            True,
            now_ms,
            b.get("availability"),
            self._gated(b),
            bool(arts.get("quarantine")),
            any(self._report_event_open(e) for e in events),
            outlet="auto",
        )
        if not ok:
            return False, why
        room = b["roomId"]
        report_id = report["reportId"]
        if room not in self.report_fresh:
            return False, "正在核对汇报授权，暂不自动提交"
        if self._report_room_state(identity, room) != "active":
            return False, "房间已暂停或已结束，暂不自动提交"
        if self._report_pending_stop(identity, room, report_id):
            return False, "正在停止汇报，暂不自动提交"
        if any(
            led.get("state") in ("sending", "unknown")
            for led in self._report_decides(identity, room, report_id)
        ):
            return False, "汇报调整待核对，暂不自动提交"
        snap = arts.get("lastConfirmed")
        confirmed_phase = snap.get("phase") if isinstance(snap, dict) else None
        phase_changed = confirmed_phase != phase
        if not would_select(report.get("mode"), report.get("trigger"), phase, terminal, phase_changed):
            return False, "当前模式或触发未选择此阶段，未发送"
        return True, ""

    def _report_prepare(self, args):
        b = self._todo_binding(args)
        self._report_check_binding(b)
        identity = self._todo_identity(b)
        room = b["roomId"]
        _, report = self._report_require(b, identity, args)
        report_id = report["reportId"]
        now = self.now()
        now_ms = int(now * 1000)
        info = self._report_verify(b, report)
        self._report_cache_verify(room, report_id, info)
        if not info["verified"]:
            if info["kind"] == "source":
                self._report_candidate(b, identity, report, info, "prepare")
            raise Problem(info["reason"])
        self._report_state_gate(report, now_ms)
        phase, basis = args.get("phase"), args.get("terminal_basis")
        check(phase in REPORT_PHASES, "请选择阶段")
        terminal = phase == "terminal"
        if terminal:
            check(basis in REPORT_TERMINAL_BASES, "完成须选择终态依据（结果/未复现/失败）")
        else:
            check(basis is None, "非终态不得携带终态依据")
        summary = build_summary(args.get("target"), args.get("outcomes", ""), args.get("blockers", ""))
        validate_summary(summary, self._report_secrets(b, info))
        occurred = args.get("occurredAt")
        if occurred is None:
            occurred = now_ms
        check(type(occurred) is int and 0 < occurred <= now_ms, "更新时间无效")
        payload = {"phase": phase, "summary": summary, "occurredAt": occurred}
        if terminal:
            payload["terminalBasis"] = basis
        self._report_purge(identity)

        def sig(todo):
            p = todo.get("payload") or {}
            return (p.get("phase"), p.get("terminalBasis"), p.get("summary"))

        new_sig = (phase, basis if terminal else None, summary)
        sid = None
        with self.store.group_write():
            arts = self.reports.artifacts(identity, room, report_id)
            cur = int(arts.get("nextArtifactVersion") or 1)
            todos = {t["artifactVersion"]: t for t in self.reports.todos(identity, room, report_id)}
            existing = todos.get(cur)
            events = self._report_events(identity, room, report_id)
            submitted = any(e.get("artifactVersion") == cur for e in events)
            if existing is None:
                action = "new"
            else:
                old_sig = sig(existing)
                state = existing.get("state")
                if state == "rejected":
                    action = "bump"
                elif state == "sent" or submitted:
                    action = "same" if old_sig == new_sig else "bump"
                elif state == "pending" and not existing.get("cleared"):
                    action = "same" if old_sig == new_sig else "update"
                else:
                    action = "same" if old_sig == new_sig and not existing.get("cleared") else "bump"
            if action == "bump":
                version = cur + 1
                for other in self.reports.todos(identity, room, report_id):
                    if other.get("state") in ("pending", "rejected") and not other.get("stale"):
                        self.reports.put_todo_unlocked(
                            identity, room, report_id, dict(other, stale=True, updatedAt=now)
                        )
                self.reports.put_artifacts_unlocked(
                    identity,
                    room,
                    report_id,
                    nextArtifactVersion=version,
                    lastArtifactVersion=max(int(arts.get("lastArtifactVersion") or 0), version),
                )
                todo = self._new_report_todo(version, report, payload, terminal, now)
                self.reports.put_todo_unlocked(identity, room, report_id, todo)
            elif action == "new":
                version = cur
                self.reports.put_artifacts_unlocked(
                    identity,
                    room,
                    report_id,
                    lastArtifactVersion=max(int(arts.get("lastArtifactVersion") or 0), cur),
                )
                todo = self._new_report_todo(version, report, payload, terminal, now)
                self.reports.put_todo_unlocked(identity, room, report_id, todo)
            elif action == "update":
                version = cur
                todo = dict(existing)
                todo.update(
                    payload=payload,
                    policyVersion=report["policyVersion"],
                    kind="terminal" if terminal else "progress",
                    updatedAt=now,
                )
                self.reports.put_todo_unlocked(identity, room, report_id, todo)
            else:
                version = cur
                todo = existing
                if todo.get("state") == "pending" and not todo.get("cleared"):
                    todo = dict(existing)
                    todo["payload"] = dict(existing["payload"], occurredAt=occurred)
                    # Re-saving identical content after a policy refresh keeps the same
                    # work version but adopts the latest policy version the owner confirmed.
                    todo["policyVersion"] = report["policyVersion"]
                    todo["updatedAt"] = now
                    self.reports.put_todo_unlocked(identity, room, report_id, todo)
            arts = self.reports.artifacts(identity, room, report_id)
            events = self._report_events(identity, room, report_id)
            auto, why = self._report_auto_gate(
                b, identity, report, version, phase, terminal, arts, events, now_ms
            )
            if auto and todo.get("state") == "pending" and not todo.get("cleared"):
                event = self._new_report_event(identity, room, report, todo, manual=False, now=now)
                sid = event["sourceEventId"]
            elif not why or why == "当前约定仅需本人确认后分享，不自动外发":
                why = "已保存为本机待办（不发送），确认后才分享"
        if sid:
            self._queue_report_submit(identity, room, report_id, sid)
            self._report_note_room(room, "已提交进展摘要，等待送达", b=b)
        else:
            self._report_note_room(room, why, b=b)

    def _report_reject(self, args):
        b = self._todo_binding(args)
        self._report_check_binding(b)
        identity = self._todo_identity(b)
        room = b["roomId"]
        _, report = self._report_require(b, identity, args)
        report_id = report["reportId"]
        arts = self.reports.artifacts(identity, room, report_id)
        version = args.get("artifactVersion")
        if version is None:
            version = int(arts.get("nextArtifactVersion") or 1)
        check(type(version) is int and version >= 1, "版本无效")
        now = self.now()
        events = self._report_events(identity, room, report_id)
        check(
            not any(
                e.get("artifactVersion") == version
                and e.get("state") in ("sending", "unknown", "accepted", "delivered")
                for e in events
            ),
            "该版本已提交或待核对，不能拒发",
        )
        with self.store.group_write():
            todo = self.reports.todo(identity, room, report_id, version)
            check(todo is not None and todo.get("state") == "pending", "没有可拒发的待办")
            self.reports.put_todo_unlocked(
                identity,
                room,
                report_id,
                dict(todo, state="rejected", rejectedAt=now, updatedAt=now),
            )
        self._report_note_room(room, "已拒发，本机待办保留为已拒发（不会自动重试）", b=b)

    def _report_confirm(self, args):
        b = self._todo_binding(args)
        self._report_check_binding(b)
        identity = self._todo_identity(b)
        room = b["roomId"]
        _, report = self._report_require(b, identity, args)
        report_id = report["reportId"]
        check(args.get("consent") is True, "请先勾选确认公开这一版摘要")
        now = self.now()
        now_ms = int(now * 1000)
        info = self._report_verify(b, report)
        self._report_cache_verify(room, report_id, info)
        if not info["verified"]:
            if info["kind"] == "source":
                self._report_candidate(b, identity, report, info, "confirm")
            raise Problem(info["reason"])
        check(b.get("availability") == "online", gate_message(b.get("availability")))
        check(not b.get("gated"), "设备状态待核对，请刷新后再试")
        check(self._report_room_state(identity, room) == "active", "房间已暂停或已结束，暂停期间不提交")
        arts = self.reports.artifacts(identity, room, report_id)
        events = self._report_events(identity, room, report_id)
        ok, why = can_submit(
            report,
            True,
            now_ms,
            b.get("availability"),
            self._gated(b),
            bool(arts.get("quarantine")),
            any(self._report_event_open(e) for e in events),
        )
        check(ok, why)
        check(not self._report_pending_stop(identity, room, report_id), "正在停止汇报，暂不提交")
        cur = int(arts.get("nextArtifactVersion") or 1)
        version = args.get("artifactVersion")
        if version is None:
            version = cur
        check(type(version) is int and version == cur, "该版本已被新工作版本取代，请核对后重新确认")
        todo = self.reports.todo(identity, room, report_id, version)
        check(
            todo is not None and todo.get("state") == "pending" and not todo.get("cleared") and todo.get("payload"),
            "请先保存要分享的摘要",
        )
        check(not todo.get("stale"), "该待办已被新工作版本取代，请核对后重新确认")
        check(todo.get("policyVersion") == report.get("policyVersion"), "汇报策略已变化，请刷新后重新确认")
        mine = [e for e in events if e.get("artifactVersion") == version]
        manual = manual_approval_allowed(report.get("publication"))
        # Only an event whose receipt query proved the row never reached the server may be
        # replayed: same sourceEventId, same payload, never a fresh key.
        replay = [
            e
            for e in mine
            if e.get("state") == "unknown"
            and e.get("notFound")
            and bool(e.get("manual")) == bool(manual)
        ]
        # A `review` answer proved the server stored nothing (it answers review before any
        # write): that event returned the content to local review and must not block the
        # owner's explicit confirmation under the latest publication.
        blocking = [
            e
            for e in mine
            if e.get("state") in ("sending", "unknown", "accepted", "delivered", "quarantined")
            and e not in replay
        ]
        check(not blocking, "该版本已提交或待核对，请点击「核对原提交」")
        sid = ""
        with self.store.group_write():
            todo2 = self.reports.todo(identity, room, report_id, version)
            check(
                todo2 is not None and todo2.get("state") == "pending" and todo2.get("payload"),
                "请先保存要分享的摘要",
            )
            if replay:
                ev = replay[0]
                check(
                    ev.get("policyVersion") == report.get("policyVersion"),
                    "汇报策略已变化，请刷新后重新确认",
                )
                payload2 = todo2["payload"]
                want = {
                    "reportId": report["reportId"],
                    "sourceEventId": ev["sourceEventId"],
                    "policyVersion": report["policyVersion"],
                    "phase": payload2["phase"],
                    "artifactVersion": version,
                    "occurredAt": payload2["occurredAt"],
                    "summary": deepcopy(payload2["summary"]),
                }
                if "terminalBasis" in payload2:
                    want["terminalBasis"] = payload2["terminalBasis"]
                if manual:
                    want["manualApproval"] = {"artifactVersion": version, "consent": True}
                check(
                    hashlib.sha256(pack(want)).hexdigest() == ev.get("digest"),
                    "原提交内容已变化，请重新准备新版本后再确认",
                )
                ev2 = dict(ev, state="sending", at=now)
                ev2.pop("notFound", None)
                self.reports.put_event_unlocked(identity, room, report_id, ev2)
                sid = ev["sourceEventId"]
            else:
                event = self._new_report_event(identity, room, report, todo2, manual=manual, now=now)
                sid = event["sourceEventId"]
        self._queue_report_submit(identity, room, report_id, sid)
        self._report_note_room(room, "正在分享本条摘要，等待送达确认", b=b)

    def _report_decide_unlocked(self, identity, room, report_id, decision, fields, now):
        request_id = fields["requestId"]
        ledger = {
            "requestId": request_id,
            "decision": decision,
            "fields": fields,
            "digest": hashlib.sha256(pack(fields)).hexdigest(),
            "state": "sending",
            "result": None,
            "at": now,
        }
        self.reports.put_decide_unlocked(identity, room, report_id, ledger)
        return ledger

    def _report_mode(self, args):
        b = self._todo_binding(args)
        self._report_check_binding(b)
        identity = self._todo_identity(b)
        room = b["roomId"]
        _, report = self._report_require(b, identity, args)
        report_id = report["reportId"]
        choice = args.get("choice")
        check(choice in REPORT_CHOICE, "无效的汇报模式")
        now = self.now()
        info = self._report_verify(b, report)
        self._report_cache_verify(room, report_id, info)
        if not info["verified"]:
            if info["kind"] == "source":
                self._report_candidate(b, identity, report, info, "mode")
            raise Problem(info["reason"])
        decision, mode, trigger = REPORT_CHOICE[choice]
        if decision != "stop":
            # halo actInTx allows a paused room only stop/author_revoke; anything else is
            # denied with 403 forbidden, so refuse locally instead of writing a doomed ledger.
            check(
                self._report_room_state(identity, room) == "active",
                "房间已暂停或已结束，暂停期间只能关闭汇报",
            )
        version = report.get("policyVersion")
        check(type(version) is int and version >= 1, "请先刷新本人汇报约定")
        request_id = new_request_id()
        fields = {
            "roomId": room,
            "agentsV2": True,
            "collabV1": True,
            "reportId": report_id,
            "requestId": request_id,
            "expectedVersion": version,
            "decision": decision,
        }
        if mode is not None:
            fields["mode"] = mode
        if trigger is not None:
            fields["trigger"] = trigger
        with self.store.group_write():
            self._report_decide_unlocked(identity, room, report_id, decision, fields, now)
        if decision == "stop":
            self.queue = [
                q
                for q in self.queue
                if not (q.get("kind") == "report_submit" and q.get("reportId") == report_id)
            ]
            self._report_note_room(room, "正在停止该汇报约定（不会暂停房间或工作）", b=b)
        else:
            self._report_note_room(room, "正在调整汇报约定，等待服务器确认", b=b)
        self._queue_report_decide(identity, room, report_id, request_id)

    def _report_plan(self, args, action):
        b = self._todo_binding(args)
        self._report_check_binding(b)
        identity = self._todo_identity(b)
        room = b["roomId"]
        _, report = self._report_require(b, identity, args)
        report_id = report["reportId"]
        pending = report.get("pending")
        check(isinstance(pending, dict) and pending.get("planId"), "没有待确认的方案，请刷新")
        now = self.now()
        info = self._report_verify(b, report)
        self._report_cache_verify(room, report_id, info)
        if not info["verified"]:
            if info["kind"] == "source":
                self._report_candidate(b, identity, report, info, action)
            raise Problem(info["reason"])
        if action == "confirm":
            check(
                pending.get("kind") == "widen_auto",
                "含混指令方案不能直接确认扩大，请到网页处理或关闭汇报",
            )
        check(
            self._report_room_state(identity, room) == "active",
            "房间已暂停或已结束，暂停期间只能关闭汇报",
        )
        version = report.get("policyVersion")
        check(type(version) is int and version >= 1, "请先刷新本人汇报约定")
        request_id = new_request_id()
        fields = {
            "roomId": room,
            "agentsV2": True,
            "collabV1": True,
            "reportId": report_id,
            "requestId": request_id,
            "expectedVersion": version,
            "decision": action,
            "planId": pending["planId"],
        }
        if action == "confirm":
            fields["consent"] = True
        with self.store.group_write():
            self._report_decide_unlocked(identity, room, report_id, action, fields, now)
        self._queue_report_decide(identity, room, report_id, request_id)
        self._report_note_room(
            room, "正在确认扩大" if action == "confirm" else "正在撤回待确认方案", b=b
        )

    def _report_reconcile(self, args):
        b = self._todo_binding(args)
        self._report_check_binding(b)
        identity = self._todo_identity(b)
        room = b["roomId"]
        rec = self.reports.room(identity, room)
        check(rec.get("enabled") and rec.get("available", True), "本房进展汇报未开启或服务端不可用")
        report_id = args.get("reportId")
        if report_id is not None:
            check(valid_id(report_id), "请选择本人汇报约定")
            check(self.reports.state(identity, room, report_id) is not None, "请先刷新本人汇报约定")
        queued = 0
        for rid in [report_id] if report_id else self._report_report_ids(identity, room):
            for ev in self._report_events(identity, room, rid):
                if self._report_event_queryable(ev):
                    self._queue_report_receipt(room, rid, ev["sourceEventId"])
                    queued += 1
        for rid, led in self._report_unsettled_decides(identity, room, report_id):
            self._queue_report_decide(identity, room, rid, led["requestId"], front=False)
            queued += 1
        check(queued > 0, "没有待核对的提交")
        self.report_receipt_due[room] = self.now()
        self.report_decide_due[room] = self.now()
        self._report_note_room(room, "正在用原提交编号核对结果（不会换号补发）", b=b)

    # -- report presentation ---------------------------------------------------

    def _report_summary(self, b):
        if not b.get("collab"):
            return {"enabled": False, "available": True, "count": 0, "pending": 0, "unknown": 0}
        view = self._report_view(b)
        return {
            "enabled": bool(view["enabled"]),
            "available": bool(view["available"]),
            "count": len(view["reports"]),
            "pending": sum(1 for t in view["todos"] if t["state"] == "pending"),
            "unknown": int(view.get("unknown") or 0),
        }

    def _report_status(
        self, rep, rec, info, arts, open_events, pending, todo, now_ms, missing=False,
        decide_pending=False, returned=False,
    ):
        if not info.get("verified"):
            return info.get("reason") or "来源或当前线程无法核实，仅生成本机候选方案，未授权"
        if arts.get("quarantine"):
            return "回执不明，需人工核对原提交；本汇报已暂停自动外发"
        if open_events:
            return "上次提交结果待核对，请点击「核对原提交」"
        if missing:
            return "原提交未入库，未自动重发；可点击「核对原提交」或重新确认后原样重放"
        if not rec.get("available", True):
            return "服务端未启用汇报能力或房间不可用，汇报已暂停"
        if decide_pending:
            return "汇报调整待核对，请点击「核对原提交」或刷新后重试"
        if pending:
            if pending.get("kind") == "widen_auto":
                return "扩大自动分享需本人确认"
            return "有待处理的含混指令，请到网页核对"
        outbound = (rep.get("publication") or {}).get("outbound")
        if rep.get("state") == "frozen" or outbound == "frozen":
            return "汇报约定已冻结（作者/群变更），请到网页核对"
        if rep.get("state") == "expired" or outbound == "expired":
            return "汇报约定已到期"
        if outbound == "stopped":
            return "约定已停发"
        if now_ms >= rep.get("effectiveExpiresAtMs", 0):
            return "汇报约定已到期"
        if todo is None:
            return "暂无待审结论"
        if todo["state"] == "rejected":
            return "该版本已拒发，可修改后重新保存为新版本"
        if todo["state"] == "sent":
            return "该版本已确认发送；后续进展请重新保存为新版本"
        if todo["stale"]:
            return "已被新工作版本取代"
        if todo["policyStale"]:
            return "汇报策略已变化，请刷新后重新确认"
        if todo["cleared"]:
            return "未提交预览已清除，请重新保存"
        if returned:
            return "服务端要求先预览，本条已退回本机待审（未发送），请本人确认后分享"
        return f"待审结论（原工作版本 v{todo['artifactVersion']}），确认后才分享"

    def _report_view(self, b):
        """Local-only report view for the desktop page; body text never leaves this view."""
        out = deepcopy(REPORT_DEFAULT_VIEW)
        out["unknown"] = 0
        ident, room = b.get("identity"), b.get("roomId")
        if not (b.get("collab") and isinstance(ident, list) and len(ident) == 3 and room):
            return out
        try:
            rec = self.reports.room(ident, room)
        except Problem:
            return out
        out.update(enabled=bool(rec.get("enabled")), available=bool(rec.get("available", True)))
        running = not (b.get("stop") or b.get("halted") or self.g.stopped())
        out["actions"]["can_toggle"] = running
        if not out["enabled"]:
            return out
        now_ms = int(self.now() * 1000)
        cache = self.report_verified.get(room) or {}
        try:
            states = dict(self.reports.states(ident, room))
        except Problem:
            states = {}
        known = [rid for rid in (rec.get("known") or []) if rid in states]
        rows = []
        for rid in known:
            rep = states[rid]
            info = cache.get(rid) or {}
            arts = self.reports.artifacts(ident, room, rid)
            todos = self.reports.todos(ident, room, rid)
            events = self._report_events(ident, room, rid)
            rows.append(
                {
                    "reportId": rid,
                    "short": rid[:8],
                    "topicId": rep["topicId"],
                    "topicShort": short_topic(rep["topicId"]),
                    "mode": rep["mode"],
                    "modeText": REPORT_MODE_TEXT.get(rep["mode"], rep["mode"]),
                    "trigger": rep["trigger"],
                    "audience": rep["audience"],
                    "state": rep["state"],
                    "outbound": rep["publication"]["outbound"],
                    "outboundText": REPORT_OUTBOUND_TEXT.get(rep["publication"]["outbound"], ""),
                    "effectiveAudience": rep["publication"]["effectiveAudience"],
                    "policyVersion": rep["policyVersion"],
                    "expiresAtMs": rep["expiresAtMs"],
                    "effectiveExpiresAtMs": rep["effectiveExpiresAtMs"],
                    "verified": bool(info.get("verified")),
                    "verifyReason": info.get("reason", ""),
                    "quarantined": bool(arts.get("quarantine")),
                    "unknown": sum(1 for e in events if self._report_event_open(e)),
                    "pendingPlan": bool(rep.get("pending")),
                    "lastConfirmed": deepcopy(arts.get("lastConfirmed")),
                    "pendingTodos": sum(
                        1 for t in todos if t.get("state") == "pending" and not t.get("cleared")
                    ),
                }
            )
        out["reports"] = rows
        out["authored"] = [
            {
                "short": a["reportId"][:8],
                "topicShort": short_topic(a["topicId"]),
                "modeText": REPORT_MODE_TEXT.get(a["mode"], a["mode"]),
                "state": a["state"],
                "outboundText": REPORT_OUTBOUND_TEXT.get(a["publication"]["outbound"], ""),
                "authorState": a["author"]["state"],
            }
            for a in (rec.get("authored") or [])
            if isinstance(a, dict) and a.get("reportId")
        ]
        out["actions"]["can_toggle"] = running
        ids = [r["reportId"] for r in rows]
        sel = self.report_sel.get(room) or rec.get("selectedReportId")
        if sel not in ids:
            sel = ids[0] if ids else None
        out["selected"] = sel
        if sel is None:
            out["notice"] = "尚无本人汇报约定；请先在网页创建并绑定本机 Agent 与话题"
            return out
        rep = states[sel]
        info = cache.get(sel) or {}
        arts = self.reports.artifacts(ident, room, sel)
        todos = self.reports.todos(ident, room, sel)
        events = self._report_events(ident, room, sel)
        open_events = [e for e in events if self._report_event_open(e)]
        missing_events = [
            e for e in events if e.get("notFound") and e.get("state") not in ("delivered", "sent")
        ]
        decides = self._report_decides(ident, room, sel)
        unsettled = [led for led in decides if led.get("state") in ("sending", "unknown")]
        quarantine = bool(arts.get("quarantine"))
        cur = int(arts.get("nextArtifactVersion") or 1)
        todo_rows = []
        for todo in todos:
            payload = todo.get("payload") or {}
            preview = ""
            if payload.get("summary") and todo.get("state") != "rejected":
                try:
                    preview = render_preview(
                        payload["summary"], payload["phase"], payload.get("terminalBasis")
                    )
                except Problem:
                    preview = ""
            todo_rows.append(
                {
                    "artifactVersion": todo["artifactVersion"],
                    "policyVersion": todo.get("policyVersion"),
                    "kind": todo.get("kind"),
                    "state": todo.get("state"),
                    "stale": bool(todo.get("stale")),
                    "cleared": bool(todo.get("cleared")),
                    "returned": todo.get("state") == "pending"
                    and any(
                        e.get("state") == "review"
                        and e.get("artifactVersion") == todo["artifactVersion"]
                        for e in events
                    ),
                    "current": todo["artifactVersion"] == cur,
                    "policyStale": todo.get("policyVersion") != rep.get("policyVersion"),
                    "phase": payload.get("phase"),
                    "terminalBasis": payload.get("terminalBasis"),
                    "occurredAt": payload.get("occurredAt"),
                    "heading": (payload.get("summary") or {}).get("heading", ""),
                    "bullets": list((payload.get("summary") or {}).get("bullets") or []),
                    "preview": preview,
                    "updatedAt": todo.get("updatedAt"),
                }
            )
        current_todo = next((t for t in todo_rows if t["current"]), None)
        out["todos"] = todo_rows
        out["unknown"] = len(open_events) + len(missing_events)
        out["preview"] = current_todo["preview"] if current_todo else ""
        pending = rep.get("pending") if isinstance(rep.get("pending"), dict) else None
        plan = None
        if pending:
            plan = {
                "planId": pending["planId"],
                "short": pending["planId"][:8],
                "kind": pending["kind"],
                "expiresAtMs": pending["expiresAtMs"],
                "hasOriginalText": "originalText" in pending,
                "expired": now_ms >= pending["expiresAtMs"],
                "confirmable": pending["kind"] == "widen_auto" and now_ms < pending["expiresAtMs"],
                "checklist": deepcopy((pending.get("plan") or {}).get("checklist")),
            }
        out["plan"] = plan
        status_text = self._report_status(
            rep, rec, info, arts, open_events, pending, current_todo, now_ms, bool(missing_events),
            decide_pending=bool(unsettled),
            returned=any(
                e.get("state") == "review" and e.get("artifactVersion") == cur for e in events
            ),
        )
        detail = {
            "reportId": sel,
            "short": sel[:8],
            "topicShort": short_topic(rep["topicId"]),
            "agentAlias": b.get("alias", ""),
            "threadTitle": info.get("title", ""),
            "roomLabel": rec.get("label") or b.get("label", ""),
            "roomShort": (rec.get("label") or "")[:8],
            "expiresAtMs": rep["expiresAtMs"],
            "effectiveExpiresAtMs": rep["effectiveExpiresAtMs"],
            "mode": rep["mode"],
            "modeText": REPORT_MODE_TEXT.get(rep["mode"], rep["mode"]),
            "trigger": rep["trigger"],
            "triggerText": REPORT_TRIGGER_TEXT.get(rep["trigger"], rep["trigger"]),
            "audience": rep["audience"],
            "outbound": rep["publication"]["outbound"],
            "outboundText": REPORT_OUTBOUND_TEXT.get(rep["publication"]["outbound"], ""),
            "effectiveAudience": rep["publication"]["effectiveAudience"],
            "state": rep["state"],
            "policyVersion": rep["policyVersion"],
            "verified": bool(info.get("verified")),
            "verifyKind": info.get("kind", "source"),
            "verifyReason": info.get("reason", ""),
            "lastConfirmed": deepcopy(arts.get("lastConfirmed")),
            "quarantined": quarantine,
            "hasUnknown": bool(open_events or missing_events),
            "unknownCount": len(open_events) + len(missing_events),
            "notFound": bool(missing_events),
            "pendingStop": any(
                led.get("decision") == "stop" and led.get("state") != "settled" for led in decides
            ),
            "decidePending": bool(unsettled),
            "policyStale": bool(current_todo and current_todo["policyStale"]),
            "statusText": status_text,
            "limits": REPORT_LIMITS,
        }
        out["detail"] = detail
        out["notice"] = status_text
        online = b.get("availability") == "online" and not self._gated(b)
        room_state = self._report_room_state(ident, room)
        available = bool(rec.get("available", True))
        ready = bool(
            running
            and info.get("verified")
            and online
            and available
            and room_state == "active"
            and not quarantine
            and not open_events
            and not unsettled
            and not detail["pendingStop"]
        )
        report_ok = self._report_report_ok(rep, now_ms)
        todo_ok = bool(
            current_todo
            and current_todo["state"] == "pending"
            and not current_todo["stale"]
            and not current_todo["cleared"]
            and not current_todo["policyStale"]
        )
        out["actions"] = {
            "can_toggle": running,
            "can_prepare": bool(ready and report_ok),
            "can_confirm": bool(ready and report_ok and todo_ok),
            "can_reject": bool(
                running
                and current_todo
                and current_todo["state"] == "pending"
                and not any(e.get("artifactVersion") == cur for e in events)
            ),
            "can_mode": bool(
                running and info.get("verified") and not unsettled and room_state == "active"
            ),
            "can_stop": bool(running and info.get("verified") and not unsettled),
            "can_reconcile": bool(
                running
                and (
                    open_events
                    or missing_events
                    or any(e.get("state") == "quarantined" for e in events)
                    or unsettled
                )
            ),
            "can_confirm_plan": bool(
                running
                and info.get("verified")
                and plan
                and plan["confirmable"]
                and not unsettled
                and room_state == "active"
            ),
            "can_withdraw_plan": bool(
                running
                and info.get("verified")
                and plan
                and not unsettled
                and not plan["expired"]
                and room_state == "active"
            ),
        }
        return out

    # -- B13 home "my todos": read-only polling, minimal rows, navigation only ---------

    def _home_identity(self):
        g = self.g
        ident = g.identity
        if (
            self.tea.info
            and isinstance(ident, list)
            and len(ident) == 3
            and all(type(x) is str and x for x in ident)
        ):
            return list(ident)
        return None

    def _home_load_open(self):
        if self.home_open_loaded:
            return
        ident = self._home_identity()
        if ident is None:
            return
        self.home_open_loaded = True
        try:
            self.home_open = self.homebook.open_target(ident)
        except Problem:
            self.home_open = None
        if self.home_open is not None:
            self.home_due = 0

    def _home_clear_open(self):
        ident = self._home_identity()
        self.home_open = None
        if ident is None:
            return
        try:
            with self.store.group_write():
                self.homebook.clear_open_unlocked(ident)
        except Problem:
            pass

    def _home_clear_memory(self, keep_open=False):
        self.home_rows = {}
        self.home_rooms = {}
        self.home_due = 0
        self.home_offline = False
        self.home_notice = ""
        self.home_restore = None
        self.queue = [q for q in self.queue if q.get("kind") not in HOME_KINDS]

    def _home_drop_room(self, room_id):
        self.home_rows.pop(room_id, None)
        self.home_rooms.pop(room_id, None)
        self._forget_server_room(room_id)
        self.queue = [
            q
            for q in self.queue
            if not (q.get("roomId") == room_id and q.get("kind") in ("home_agents", "home_inbox"))
        ]
        if self.home_open and self.home_open.get("roomId") == room_id:
            self._home_clear_open()
        if self.home_restore and self.home_restore.get("roomId") == room_id:
            self.home_restore = None

    def _home_apply_rooms(self, rooms):
        now_ms = int(self.now() * 1000)
        by_id = {r["roomId"]: r for r in rooms}
        for rid in list(self.home_rooms):
            r = by_id.get(rid)
            if r is None or now_ms >= r.get("expiresAtMs", 0):
                self._home_drop_room(rid)
        for r in rooms:
            rid = r["roomId"]
            meta = self.home_rooms.get(rid)
            if meta is None:
                meta = {
                    "collab": False,
                    "available": True,
                    "agents_due": 0,
                    "inbox_due": 0,
                    "rows": None,
                    "blocked_until_list": False,
                }
                self.home_rooms[rid] = meta
            meta.update(
                label=r["label"],
                state=r["state"],
                revision=r["revision"],
                expiresAtMs=r["expiresAtMs"],
                available=True,
                blocked_until_list=False,
            )

    def _schedule_home(self):
        if not self.home_enabled or not self._home_active():
            return
        ident = self._home_identity()
        if ident is None:
            return
        self._home_load_open()
        now = self.now()

        def queued(kind, room_id=None):
            if self.pending and self.pending[1].get("kind") == kind and (
                room_id is None or self.pending[1].get("roomId") == room_id
            ):
                return True
            return any(
                q.get("kind") == kind and (room_id is None or q.get("roomId") == room_id)
                for q in self.queue
            )

        if now >= self.home_due and not queued("home_list"):
            self.home_due = now + HOME_LIST_INTERVAL
            self.queue.append({"kind": "home_list", "quiet": True})
        rooms = {r["roomId"]: r for r in self.rooms}
        for rid, meta in list(self.home_rooms.items()):
            r = rooms.get(rid)
            if r is None or int(now * 1000) >= r.get("expiresAtMs", 0):
                continue
            if meta.get("blocked_until_list") or not meta.get("available", True):
                continue
            probing = bool(
                self.pending
                and self.pending[1].get("kind") == "probe"
                and self.pending[1].get("roomId") == rid
            )
            if now >= meta.get("agents_due", 0) and not queued("home_agents", rid) and not probing:
                meta["agents_due"] = now + HOME_AGENTS_INTERVAL
                self.queue.append({"kind": "home_agents", "roomId": rid, "quiet": True})
            if not meta.get("collab"):
                continue
            if now >= meta.get("inbox_due", 0):
                dup = queued("home_inbox", rid) or queued("inbox", rid)
                if not dup:
                    meta["inbox_due"] = now + HOME_INBOX_INTERVAL
                    self.queue.append({"kind": "home_inbox", "roomId": rid, "quiet": True})

    def _handle_home_list(self, data, ctx):
        rooms = data.get("rooms") if isinstance(data, dict) else None
        check(
            isinstance(data, dict) and data.get("agentsV2") is True and v2_rooms(rooms),
            "房间格式错误",
        )
        self.rooms = [{k: r[k] for k in V2_ROOM_KEYS} for r in rooms]
        self._home_apply_rooms(self.rooms)
        self.home_offline = False
        self.home_notice = ""
        self.home_due = self.now() + HOME_LIST_INTERVAL

    def _handle_home_agents(self, data, ctx):
        check(
            isinstance(data, dict) and data.get("agentsV2") is True and isinstance(data.get("agents"), list),
            "房间格式错误",
        )
        room_id = ctx.get("roomId")
        check(valid_id(room_id), "房间格式错误")
        now = self.now()
        meta = self.home_rooms.get(room_id)
        if meta is None:
            meta = {
                "collab": False,
                "available": True,
                "agents_due": 0,
                "inbox_due": 0,
                "rows": None,
                "blocked_until_list": False,
            }
            self.home_rooms[room_id] = meta
        meta["available"] = True
        meta["agents_due"] = now + HOME_AGENTS_INTERVAL
        if data.get("collabV1") is True:
            rows = [parse_agent_row(a) for a in data["agents"]]
            self.server[room_id] = rows
            self.collab.add(room_id)
            meta["collab"] = True
            meta["rows"] = rows
            meta["inbox_due"] = 0
        else:
            agents = []
            for a in data["agents"]:
                check(
                    isinstance(a, dict)
                    and set(a) == V2_AGENT_KEYS
                    and valid_id(a["agentId"])
                    and a["alias"] in ALIASES
                    and type(a["roleText"]) is str
                    and isinstance(a["state"], str)
                    and type(a["position"]) is int
                    and type(a["boundHere"]) is bool
                    and type(a["legacy"]) is bool,
                    "房间格式错误",
                )
                agents.append(a)
            self.server[room_id] = agents
            meta["collab"] = False
            meta["rows"] = None
            self.home_rows.pop(room_id, None)
        self.home_offline = False
        if self.home_notice == "网络异常，待办列表可能不是最新":
            self.home_notice = ""
        for b in self.bindings.values():
            if b.get("roomId") == room_id and b.get("collab") and not b.get("pending"):
                self._apply_availability(b)

    def _handle_home_inbox(self, data, ctx):
        room_id = ctx.get("roomId")
        check(valid_id(room_id), "待办身份无效")
        check(self._home_identity() is not None, "待办身份无效")
        inbox = parse_home_inbox(data)
        self._home_consume_inbox(room_id, inbox["invitations"])
        meta = self.home_rooms.get(room_id)
        if meta is not None:
            meta["available"] = True
            meta["inbox_due"] = self.now() + HOME_INBOX_INTERVAL
        self.home_offline = False
        if self.home_notice == "网络异常，待办列表可能不是最新":
            self.home_notice = ""
        self._home_maybe_restore(room_id)

    def _home_consume_inbox(self, room_id, todos):
        ident = self._home_identity()
        if ident is None:
            return
        now_ms = int(self.now() * 1000)
        meta = self.home_rooms.get(room_id) or {}
        label = meta.get("label", "")
        room = next((r for r in self.rooms if r["roomId"] == room_id), None)
        if room is not None:
            label = room["label"]
        rows = []
        for todo in todos:
            if not valid_home_todo(todo, ident, now_ms):
                continue
            proj = home_projection(todo, label, now_ms)
            if proj is not None:
                rows.append(proj)
        rows.sort(key=lambda x: (x["expiresAtMs"], x.get("roomShort", ""), x["todoId"]))
        omitted = len(rows) > HOME_OPEN_LIMIT
        rows = rows[:HOME_OPEN_LIMIT]
        self.home_rows[room_id] = rows
        if omitted:
            self.home_notice = "待办较多，仅显示最近到期的 50 条"
        opened = self.home_open
        if (
            opened
            and opened.get("roomId") == room_id
            and not any(r["todoId"] == opened.get("todoId") for r in rows)
        ):
            # Invitation withdrawn/declined/expired/done or no longer owned: drop target.
            self._home_clear_open()
            if self.home_restore and self.home_restore.get("roomId") == room_id:
                self.home_restore = None

    def _home_maybe_restore(self, room_id):
        opened = self.home_open
        if self.home_restore_done or not opened or opened.get("roomId") != room_id:
            return
        ident = self._home_identity()
        row = next(
            (r for r in self.home_rows.get(room_id, []) if r["todoId"] == opened.get("todoId")),
            None,
        )
        if row is None or ident is None:
            return
        self.home_restore_done = True
        candidates = self._home_candidates(room_id, row["topicId"])
        if len(candidates) == 1:
            stage = "review"
        elif candidates:
            stage = "choose"
        else:
            stage = "session"
        self.home_restore = {"roomId": room_id, "todoId": row["todoId"], "stage": stage}

    def _home_room_gone(self, room_id):
        self.home_rows.pop(room_id, None)
        meta = self.home_rooms.get(room_id)
        if meta is not None:
            meta.update(available=False, collab=False, rows=None, blocked_until_list=True)
        self._forget_server_room(room_id)
        self.queue = [
            q
            for q in self.queue
            if not (q.get("roomId") == room_id and q.get("kind") in ("home_agents", "home_inbox"))
        ]
        if self.home_open and self.home_open.get("roomId") == room_id:
            self._home_clear_open()
        if self.home_restore and self.home_restore.get("roomId") == room_id:
            self.home_restore = None

    def _home_failed(self, op, ctx, exc):
        kind = ctx.get("kind")
        room_id = ctx.get("roomId")
        if isinstance(exc, Gone):
            if room_id:
                self._home_room_gone(room_id)
            return
        if isinstance(exc, (Offline, OSError)):
            self.home_offline = True
            self.home_notice = "网络异常，待办列表可能不是最新"
            return
        # Protocol mismatch / malformed answer: fail closed, never invent rows or retry-loop.
        self.home_notice = "待办数据格式异常，已暂停显示"
        if kind == "home_list" or not room_id:
            self.home_rows = {}
            for meta in self.home_rooms.values():
                meta["rows"] = None
                meta["blocked_until_list"] = True
            self.home_due = self.now() + HOME_LIST_INTERVAL
        else:
            self._home_room_gone(room_id)
            self.home_notice = "待办数据格式异常，已暂停显示"

    def _home_candidates(self, room_id, topic_id):
        ident = self._home_identity()
        out = []
        if ident is None:
            return out
        client = self.g.engine.client
        now_ms = int(self.now() * 1000)
        for key in sorted(self.bindings):
            b = self.bindings[key]
            if not (b.get("roomId") == room_id and b.get("collab")):
                continue
            if b.get("identity") != ident:
                continue
            if b.get("pending") or b.get("stop") or b.get("halted"):
                continue
            agent_id = b.get("agentId")
            if not agent_id:
                continue
            expected = [*ident, room_id, agent_id, topic_id]
            rec = self.book.get(ident, room_id, agent_id, topic_id, clean=False)
            tid = None
            if rec is not None and now_ms < rec.get("expiresAtMs", 0):
                tid = rec.get("tid")
            elif topic_id in (b.get("topicIds") or []):
                tid = b.get("runTid") or b.get("tid")
            if not tid or not valid_id(tid):
                continue
            if self.store.group_state("thread_topic", tid) != expected:
                continue
            try:
                title, turns = client.snapshot(tid)
            except (Problem, OSError, KeyError, TypeError, ValueError):
                continue
            if not turns or turns[0].get("status") != "completed" or not valid_id(turns[0].get("id")):
                continue
            out.append(
                {
                    "key": key,
                    "agentId": agent_id,
                    "alias": b.get("alias", ""),
                    "tid": tid,
                    "title": title if type(title) is str else "",
                }
            )
        return out

    def _home_topic_bindings(self, room_id, topic_id):
        ident = self._home_identity()
        if ident is None:
            return []
        return [
            b
            for b in self.bindings.values()
            if b.get("roomId") == room_id
            and b.get("collab")
            and b.get("identity") == ident
            and not b.get("pending")
            and not b.get("stop")
            and not b.get("halted")
            and topic_id in (b.get("topicIds") or [])
        ]

    def _home_row_stage(self, row):
        if not (self.tea.connected and self.tea.info):
            return "login"
        if self._identity_availability(self.g.identity) == "revoked":
            return "blocked"
        count = len(self._home_topic_bindings(row["roomId"], row["topicId"]))
        if count == 0:
            return "session"
        return "review" if count == 1 else "choose"

    def _home_view(self):
        ident = self._home_identity()
        connected = bool(self.tea.connected and self.tea.info)
        out = {
            "enabled": bool(self.home_enabled),
            "supported": True,
            "connected": connected,
            "offline": bool(self.home_offline),
            "rows": [],
            "open": None,
            "restore": None,
            "notice": self.home_notice,
        }
        if ident is None:
            if self.home_restore:
                out["restore"] = dict(self.home_restore)
                self.home_restore = None
            return out
        self._home_load_open()
        now_ms = int(self.now() * 1000)
        rows = []
        for rid in sorted(self.home_rows):
            meta = self.home_rooms.get(rid) or {}
            if meta.get("expiresAtMs") and now_ms >= meta["expiresAtMs"]:
                continue
            for row in self.home_rows[rid]:
                if now_ms >= row.get("expiresAtMs", 0):
                    continue
                item = dict(row)
                item["opened"] = bool(
                    self.home_open
                    and self.home_open.get("roomId") == rid
                    and self.home_open.get("todoId") == row["todoId"]
                )
                item["stage"] = self._home_row_stage(row)
                rows.append(item)
        rows.sort(key=lambda x: (x["expiresAtMs"], x.get("roomShort", ""), x["todoId"]))
        omitted = len(rows) > HOME_OPEN_LIMIT
        rows = rows[:HOME_OPEN_LIMIT]
        out["rows"] = rows
        if omitted:
            out["notice"] = out["notice"] or "待办较多，仅显示最近到期的 50 条"
        opened = self.home_open
        if opened and opened.get("roomId") and opened.get("todoId"):
            out["open"] = {"roomId": opened["roomId"], "todoId": opened["todoId"]}
        if self.home_restore:
            out["restore"] = dict(self.home_restore)
            self.home_restore = None
        return out

    def _home_open(self, room_id, todo_id, key=None):
        g = self.g
        ident = self._home_identity()
        if ident is None:
            raise Problem("请先连接星环茶室")
        rows = self.home_rows.get(room_id) or []
        row = next((r for r in rows if r.get("todoId") == todo_id), None)
        if row is None:
            raise Problem("待办已变化，请刷新")
        now_ms = int(self.now() * 1000)
        if now_ms >= row.get("expiresAtMs", 0):
            raise Problem("待办已变化，请刷新")
        topic_id = row["topicId"]
        base = {"roomId": room_id, "todoId": todo_id, "topicId": topic_id}
        if not (g.tea.connected and g.tea.info):
            return {**base, "stage": "login", "missing": ["login"]}
        candidates = self._home_candidates(room_id, topic_id)
        if key is not None:
            candidates = [c for c in candidates if c["key"] == key]
            if not candidates:
                raise Problem("请选择可用的会话，或刷新待办")
        codex_ready = True
        if not candidates:
            try:
                g.engine.client.diagnose()
            except Exception:  # noqa: BLE001 - any diagnose failure only prompts, never writes
                codex_ready = False
        availability = self._identity_availability(ident)
        plan = resume_plan(
            True, codex_ready, candidates, True, availability, now_ms, row["expiresAtMs"]
        )
        stage = plan["stage"]
        base.update(availability=availability)
        if stage == "codex":
            return {**base, "stage": "codex", "missing": ["codex"], "message": plan["reason"]}
        if stage == "blocked":
            return {**base, "stage": "blocked", "missing": [], "message": plan["reason"]}
        if stage == "session":
            mine = [
                b
                for b in self.bindings.values()
                if b.get("roomId") == room_id
                and b.get("collab")
                and b.get("identity") == ident
                and not b.get("pending")
                and not b.get("stop")
                and not b.get("halted")
            ]
            prep = "bind" if not mine else "topic"
            return {**base, "stage": "session", "prep": prep, "missing": ["session"], "candidates": []}
        if stage == "choose":
            return {
                **base,
                "stage": "choose",
                "missing": [],
                "candidates": [
                    {k: c[k] for k in ("key", "agentId", "alias", "tid", "title")}
                    for c in plan["candidates"]
                ],
            }
        if stage != "review" or plan["selected"] is None:
            return {**base, "stage": "login", "missing": ["login"]}
        cand = plan["selected"]
        b = self.bindings.get(cand["key"])
        if b is None:
            raise Problem("待办已变化，请刷新")
        # Navigation only: select the unique candidate and open the local review area once.
        self.selected = cand["key"]
        self.todo_sel[room_id] = todo_id
        try:
            rec = self.inbox.room(ident, room_id)
        except Problem:
            rec = None
        if not (rec and rec.get("enabled")):
            room = next((r for r in self.rooms if r["roomId"] == room_id), {})
            with self.store.group_write():
                self.inbox.put_room_unlocked(
                    ident,
                    room_id,
                    enabled=True,
                    available=True,
                    state=room.get("state") if room.get("state") in ("active", "paused") else "unknown",
                    label=room.get("label") or b.get("label", ""),
                    expiresAtMs=room.get("expiresAtMs") or b.get("expiresAtMs", 0),
                    revision=max(
                        (rec or {}).get("revision") or 0,
                        room.get("revision") or b.get("revision") or 0,
                    ),
                )
            self.inbox_due[room_id] = 0
            self.receipt_due[room_id] = 0
            self.decide_due[room_id] = 0
            self._queue_inbox(room_id)
        opened = self.home_open
        if not (
            opened
            and opened.get("roomId") == room_id
            and opened.get("todoId") == todo_id
            and opened.get("topicId") == topic_id
        ):
            stamp = self.now()
            with self.store.group_write():
                self.homebook.set_open_unlocked(ident, room_id, todo_id, topic_id, at=stamp)
            self.home_open = {
                "roomId": room_id,
                "todoId": todo_id,
                "topicId": topic_id,
                "at": stamp,
            }
        self.home_restore = None
        self.home_restore_done = True
        ai_allowed = bool(plan["ai_allowed"]) and not self._gated(b) and not self.home_offline
        return {
            **base,
            "stage": "review",
            "missing": [],
            "candidate": {k: cand[k] for k in ("key", "agentId", "alias", "tid", "title")},
            "ai_allowed": ai_allowed,
        }

    # -- presentation ---------------------------------------------------------

    def _summary(self, key, b):
        server = b.get("server") or {}
        room = next((r for r in self.rooms if r["roomId"] == b["roomId"]), {})
        return {
            "roomState": room.get("state", ""),
            "key": key,
            "agentId": b.get("agentId"),
            "roomId": b["roomId"],
            "label": b.get("label", ""),
            "alias": b.get("alias", ""),
            "roleText": b.get("roleText", ""),
            "pending": bool(b.get("pending")),
            "stop": bool(b.get("stop")),
            "halted": bool(b.get("halted")),
            "mode": "auto" if b.get("auto") else "review",
            "storedMode": b.get("mode", "review"),
            "expiresAtMs": b.get("expiresAtMs", 0),
            "state": server.get("state", ""),
            "position": server.get("position"),
            # Before the first room_agents refresh, a confirmed record was created by this device.
            "boundHere": bool(server.get("boundHere", not b.get("pending"))),
            "legacy": bool(server.get("legacy", False)),
            "phase": b.get("phase"),
            "draft": bool(b.get("draft")),
            "collab": bool(b.get("collab")),
            "availability": b.get("availability") if b.get("collab") else None,
            "topicIds": list(b.get("topicIds") or []),
            "inbox": self._inbox_summary(b),
            "report": self._report_summary(b),
            "displayName": b.get("displayName") or "",
        }

    def _is_collab(self, room_id):
        """A room is negotiated once this process proved collabV1 or Vault holds its collab binds."""
        if not room_id:
            return False
        if room_id in self.collab:
            return True
        if any(b.get("roomId") == room_id and b.get("collab") for b in self.bindings.values()):
            self.collab.add(room_id)
            return True
        return False

    def _inbox_summary(self, b):
        """Small per-room hint for the binding list; never carries private draft text."""
        view = self._inbox_view(b) if b.get("collab") else {"enabled": False, "available": True, "state": "unknown", "todos": []}
        return {
            "enabled": bool(view.get("enabled")),
            "available": bool(view.get("available", True)),
            "state": view.get("state", "unknown"),
            "count": len(view.get("todos") or []),
        }

    def _inbox_view(self, b):
        """Local-only todo view for the desktop page; never persisted, never sent."""
        out = {
            "enabled": False,
            "available": True,
            "state": "unknown",
            "paused": False,
            "selected": None,
            "notice": "",
            "todos": [],
        }
        ident, room_id = b.get("identity"), b.get("roomId")
        if not (b.get("collab") and isinstance(ident, list) and len(ident) == 3 and room_id):
            return out
        try:
            rec = self.inbox.room(ident, room_id)
        except Problem:
            return out
        out.update(
            enabled=bool(rec.get("enabled")),
            available=bool(rec.get("available", True)),
            state=rec.get("state", "unknown"),
            paused=rec.get("state") == "paused",
        )
        if not out["enabled"]:
            return out
        notes = []
        if out["paused"]:
            notes.append("房间已暂停，暂停期间不提交，草稿保留在本机")
        if room_id in self.inbox_ambiguous:
            notes.append("多个待办未自动关联，请逐条确认")
        out["notice"] = "；".join(notes)
        try:
            todos = self.inbox.todos(ident, room_id)
            jobs = self.inbox.jobs(ident, room_id)
        except Problem:
            return out
        ids = [t["todoId"] for t in todos]
        sel = self.todo_sel.get(room_id)
        if sel not in ids:
            sel = ids[0] if ids else None
        out["selected"] = sel
        meta = dict(jobs)
        rows = []
        for todo in todos:
            todo_id = todo["todoId"]
            try:
                local = self.inbox.local(ident, room_id, todo_id)
            except Problem:
                local = {}
            draft = local.get("draft") if isinstance(local.get("draft"), dict) else None
            gen = local.get("gen") if isinstance(local.get("gen"), dict) else {}
            pub = local.get("publish") if isinstance(local.get("publish"), dict) else {}
            question = local.get("question") if isinstance(local.get("question"), dict) else None
            audience = local.get("audience") if isinstance(local.get("audience"), dict) else None
            if not audience:
                audience = {
                    "roomId": room_id,
                    "label": rec.get("label") or b.get("label", ""),
                    "topicId": todo["topicId"],
                    "visibility": "room_public",
                }
            receipt = None
            job_id = gen.get("jobId") or (draft or {}).get("jobId")
            for jid, jrec in meta.items():
                if jrec.get("todoId") == todo_id and jrec.get("receipt"):
                    receipt = jrec.get("receipt")
                    job_id = job_id or jid
            target = (
                "agent"
                if (
                    pub.get("action") == "useAgent"
                    or (draft and draft.get("origin") == "agent")
                    or gen.get("jobId")
                )
                else "self"
            )
            alias = ""
            if target == "agent":
                eligible = self._eligible_agents(b, todo)
                aid = eligible[0] if len(eligible) == 1 else None
                if aid:
                    alias = (self._binding_by_agent(room_id, aid) or {}).get("alias", "")
            rows.append(
                {
                    "todoId": todo_id,
                    "short": todo_id[:8],
                    "topicShort": short_topic(todo["topicId"]),
                    "state": todo["state"],
                    "revision": todo["revision"],
                    "expiresAtMs": todo["expiresAtMs"],
                    "publicSeq": todo.get("publicSeq"),
                    "actions": list(todo["actions"]),
                    "phase": pub.get("state") or gen.get("phase") or "",
                    "draft": (
                        {
                            "text": draft.get("text", ""),
                            "origin": draft.get("origin", "manual"),
                            "jobId": draft.get("jobId"),
                            "edited": bool(draft.get("edited")),
                            "stale": bool(draft.get("stale")),
                            "missing": list(draft.get("missing") or []),
                            "baseRevision": draft.get("baseRevision", 0),
                            "seqs": list(draft.get("seqs") or []),
                            "stagedAt": draft.get("stagedAt", 0),
                            "stagedUntilMs": draft.get("stagedUntilMs", 0),
                        }
                        if draft
                        else None
                    ),
                    "stale": bool(draft and draft.get("stale")),
                    "missing": list((draft or {}).get("missing") or []),
                    "question": question.get("text") if question else None,
                    "questionSeq": question.get("seq") if question else None,
                    "target": target,
                    "targetAlias": alias,
                    "audience": deepcopy(audience),
                    "stagedUntilMs": (draft or {}).get("stagedUntilMs", 0),
                    "autoOnce": self.auto_once == (room_id, todo_id),
                    "receipt": receipt,
                    "jobId": job_id,
                }
            )
        out["todos"] = rows
        return out

    def _topic_view(self, b):
        collab = bool(b.get("collab"))
        availability = b.get("availability") if collab else None
        gated = self._gated(b) if collab else False
        records = []
        if collab and b.get("identity") and b.get("agentId"):
            records = self.book.records(b["identity"], b["roomId"], b["agentId"], purge=False)
        state = b.get("topic")
        titles = {}
        if isinstance(state, dict):
            if state.get("tid") and state.get("title"):
                titles[state["tid"]] = state["title"]
            for cand in state.get("candidates") or []:
                titles[cand["tid"]] = cand["title"]
        if b.get("runTid") and b.get("runTitle"):
            titles.setdefault(b["runTid"], b["runTitle"])
        topics = [
            {
                "topicId": rec["topicId"],
                "short": short_topic(rec["topicId"]),
                "tid": rec["tid"],
                "anchor": rec["anchor"],
                "expiresAtMs": rec["expiresAtMs"],
                "title": titles.get(rec["tid"], ""),
            }
            for rec in records
        ]
        # Between rounds the selected session is the single confirmed record for this
        # Agent; with several topics nothing is picked until the owner chooses.
        session_tid = b.get("runTid")
        session_topic = b.get("runTopic")
        if (
            not session_tid
            and collab
            and len(records) == 1
            and not (isinstance(state, dict) and state.get("status") == "ambiguous")
        ):
            session_tid = records[0]["tid"]
            session_topic = records[0]["topicId"]
        session_title = b.get("runTitle") if b.get("runTid") else ""
        if not session_title and session_tid:
            session_title = titles.get(session_tid, "")
        return {
            "collab": collab,
            "availability": availability,
            "gated": gated,
            "gateMessage": gate_message(availability) if gated else "",
            "topicIds": list(b.get("topicIds") or []),
            "topics": topics,
            "topic": deepcopy(state) if isinstance(state, dict) else None,
            "candidates": deepcopy((state or {}).get("candidates") or [])
            if isinstance(state, dict)
            else [],
            "session": {
                "tid": session_tid,
                "topicId": session_topic,
                "title": session_title,
            },
            "watch": self._watch_view(b),
            "inbox": self._inbox_view(b),
            "report": self._report_view(b),
        }

    def _watch_view(self, b):
        watch = self.watch
        if not watch or not b or watch.get("key") != b.get("key"):
            return {"active": False, "seen": []}
        return {"active": True, "seen": [dict(s) for s in watch.get("seen", [])]}

    def _collab_room_ids(self):
        rooms = set(self.collab)
        rooms.update(
            b["roomId"] for b in self.bindings.values() if b.get("collab") and b.get("roomId")
        )
        return sorted(rooms)

    def view(self):
        keys = sorted(
            self.bindings,
            key=lambda k: (
                self.bindings[k].get("roomId", ""),
                self.bindings[k].get("alias", ""),
                k,
            ),
        )
        agents = [self._summary(k, self.bindings[k]) for k in keys]
        sel = self.selected if self.selected in self.bindings else (keys[0] if keys else None)
        b = self.bindings.get(sel) if sel else {}
        msg, notice = self.notes.get(sel, ["", ""]) if sel else ("", "")
        message = self.message or msg or notice or self.notice
        rooms = deepcopy(self.rooms)
        if b and not (self.tea.info and self.g.identity == b.get("identity")):
            out = {
                "protocol": "v2",
                "rooms": rooms,
                "agents": agents,
                "selected": sel,
                "label": b.get("label"),
                "slot": b.get("alias"),
                "alias": b.get("alias"),
                "roleText": b.get("roleText", ""),
                "roomId": b.get("roomId"),
                "agentId": b.get("agentId"),
                "stopping": bool(b.get("stop")),
                "pending": bool(b.get("pending")),
                "auto": False,
                "mode": "review",
                "switching": False,
                "busy": True,
                "collabRooms": self._collab_room_ids(),
                "home": self._home_view(),
                "message": "本机已停止，等待核实身份后通知服务器"
                if b.get("stop")
                else "尚未核实身份，仅可在本机解绑",
            }
            out.update(self._topic_view(b))
            return out
        job = b.get("job") or {}
        auto = bool(b.get("auto"))
        out = {
            "protocol": "v2",
            "rooms": rooms,
            "agents": agents,
            "selected": sel,
            "message": message,
            "auto": auto,
            "mode": "auto" if auto else "review",
            "roomId": b.get("roomId"),
            "agentId": b.get("agentId"),
            "switching": bool(
                b.get("switch")
                or self.pending
                and self.pending[1].get("kind") == "mode"
            ),
            "label": b.get("label"),
            "slot": b.get("alias"),
            "alias": b.get("alias"),
            "roleText": b.get("roleText", ""),
            "stopping": bool(b.get("stop")),
            "halted": bool(b.get("halted")),
            "pending": bool(b.get("pending")),
            "phase": b.get("phase"),
            "draft": b.get("draft", ""),
            "events": job.get("events", []),
            "jid": job.get("jobId"),
            "busy": self.busy(),
            "collabRooms": self._collab_room_ids(),
            "home": self._home_view(),
        }
        out.update(self._topic_view(b))
        return deepcopy(out)
