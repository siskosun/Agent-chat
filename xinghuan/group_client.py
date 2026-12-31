"""Group sessions. V1 uses one legacy binding; agentsV2 uses independent roomId+agentId bindings."""

import secrets
import time
from concurrent.futures import Future
from copy import copy, deepcopy
from threading import Thread

from .common import Offline, Problem, check, safe_text, valid_id
from .core import WAIT_LIMIT
from .group_turn import Draft, GroupTurn, Reason, Status, role_text, validate_job
from .tea import Disconnected

CLAIM_LIMIT = 300  # M08 starts the lease on the first room_poll, not on begin.
POLL_INTERVAL = 3  # Idle poll spacing; each agentsV2 binding is polled on its own schedule.
ALIASES = ("A", "B", "C", "D", "E", "F")
V2_ROOM_KEYS = frozenset({"roomId", "label", "state", "revision", "expiresAtMs"})
V2_AGENT_KEYS = frozenset(
    {"agentId", "alias", "roleText", "state", "position", "boundHere", "legacy"}
)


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
    binding = store.group_state("desktop", "binding")
    if binding and not binding.get("stop") and binding["tid"] == tid:
        return True
    # agentsV2 bindings reserve their thread until unbinding removes the record,
    # including local stops that still wait for the server and pending reservations.
    agents = store.group_state("agents", "bindings") or {}
    if any(isinstance(b, dict) and b.get("tid") == tid for b in agents.values()):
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
        agents = self.store.group_state("agents", "bindings") or {}
        if agents:
            self.protocol = "v2"
            self.v2 = AgentsClient(self, agents)

    def save(self):
        with self.store.group_write():
            self.store.group_state("desktop", "binding", self.binding)

    def active(self):
        return bool(
            self.binding or self.pending or self.probing or (self.v2 is not None and self.v2.active())
        )

    def unbind_all(self):
        if self.protocol == "v2":
            # A device with nothing bound yet (or already released) must still be revocable:
            # only ask the agentsV2 client to stop when it actually holds bindings.
            if self.v2 is not None and self.v2.bindings:
                self.v2.command("unbind")
        elif self.binding:
            self.command("unbind")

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
                "message": "本机已停止，等待核实身份后通知服务器"
                if b.get("stop")
                else "尚未核实身份，仅可在本机解绑",
            }
        job = b.get("job", {})
        return deepcopy(
            {
                "rooms": self.rooms,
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
            if (
                self.identity
                or self.binding
                and self.binding["identity"] != identity
                or self.v2 is not None
                and any(b.get("identity") != identity for b in self.v2.bindings.values())
            ):
                self.turn.reasons.append(Reason.AUTH)
                self.reset()
            self.identity = identity
        return True

    def reset(self, message=""):
        if self.binding:
            self.invalidate()
            self.binding = {}
            self.save()
        if self.v2 is not None:
            self.v2.reset(message)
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
        if self.protocol == "v2":
            return self.v2.command(op, **args)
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
        self.restore()

    def restore(self):
        """Runtime auto never survives a restart: stored mode is display/confirmation only."""
        for b in self.bindings.values():
            b.pop("switch", None)
            b.pop("action", None)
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

    def active(self):
        return bool(self.bindings or self.pending or self.queue)

    def reset(self, message=""):
        if self.bindings:
            for b in self.bindings.values():
                self._invalidate(b)
            self.bindings = {}
            self._save()
        self.queue = []
        self.pending = None
        self.selected = None
        self.notes = {}
        self.rooms = []
        self.server = {}
        self.message = message
        self.notice = ""
        self.retry = self.due = 0

    def _save(self):
        with self.store.group_write():
            self.store.group_state("agents", "bindings", self.bindings)

    def _turn(self, b):
        return GroupTurn(self.store, self.g.engine.client, self.g.now, scope=b.get("agentId"))

    def _note(self, key, message=None, notice=None):
        msg, ntc = self.notes.get(key, ["", ""])
        if message is not None:
            msg = message
            if message:
                # A concrete binding event supersedes the last room-level operation notice.
                self.message = ""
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
            self._turn(b).discard(b["roomId"], job["revision"], b.get("agentId"))
        for key in ("job", "phase", "draft", "result", "attempted", "deadline"):
            b.pop(key, None)
        b.pop("action", None)

    def _drop(self, b, message=""):
        """Forget one binding locally; its scoped job fence stays so no stale draft can leave."""
        self._invalidate(b)
        key = b["key"]
        self.bindings.pop(key, None)
        if self.selected == key:
            self.selected = None
        self.notes.pop(key, None)
        self.queue = [q for q in self.queue if q.get("key") != key]
        if message:
            self.message = message
        self._save()

    def _close_result(self, b):
        b["done"] = b["job"]["jobId"]
        if "retiring" in b and b["result"]["status"] == "failed":
            b["retiring"].pop("until", None)
        for key in ("job", "phase", "result", "attempted", "deadline"):
            b.pop(key, None)

    def _reconcile(self, b):
        old = b["retiring"]
        tid, rid, jid = b["tid"], b["roomId"], old["jobId"]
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

    def _automatic(self, b, job):
        return bool(b.get("auto")) and job["jobId"] != b.get("auto_fence")

    def _finish(self, b, status, text=None):
        result = {k: b["job"][k] for k in ("roomId", "jobId", "revision")}
        if status == "ok":
            try:
                text = safe_text(text)
                check(b["tid"].lower() not in text.lower(), "包含会话编号")
                result["text"] = text
            except Problem:
                self.g.turn.reasons.append(Reason.SAFETY)
                status = "blocked"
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
            b.get("switch") or b.get("action") or (b.get("pending") and not b.get("sent"))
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
        ctx = {"key": b["key"], "kind": "bind", "quiet": False}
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
        if r["status"] == "ok":
            fields["text"] = r.get("text", "")
        ctx = {"key": b["key"], "kind": "result", "agentId": b["agentId"], "jobId": r["jobId"], "quiet": False}
        self._submit("room_result", fields, ctx)

    # -- tick -----------------------------------------------------------------

    def tick(self):
        g = self.g
        if g.stopped() or not g.authorize():
            return
        for b in list(self.bindings.values()):
            if self.now() * 1000 >= b.get("expiresAtMs", 0):
                self._drop(b, "房间已到期")
        if self.pending:
            self._consume()
            return
        if self.now() < self.due:
            return
        if self.queue:
            item = self.queue.pop(0)
            if item["kind"] == "list":
                self._submit("room_list", {"agentsV2": True}, {"kind": "list", "quiet": False})
            else:
                self._submit(
                    "room_agents",
                    {"roomId": item["roomId"], "agentsV2": True},
                    {
                        "kind": "agents",
                        "roomId": item["roomId"],
                        "quiet": bool(item.get("quiet")),
                    },
                )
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
            data = future.result()
            self._receive(op, ctx, data, started)
            self.retry = 0
        except Disconnected:
            self.g.turn.reasons.append(Reason.AUTH)
            self.g.reset("设备授权已失效")
            self.tea.save({})
        except (Offline, OSError):
            self.retry = min(30, self.retry * 2 or 3)
            self.due = self.now() + self.retry
            kind = ctx.get("kind")
            if kind == "mode":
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
                self._save()
            self.message = "服务器拒绝绑定，请刷新后核对别名、是否超过上限或讨论进行中"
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
            if not released:
                self.message = reason or "房间不可用，请刷新并核对权限或服务器版本"
        elif kind == "unbind":
            if b is not None and b.get("agentId") == ctx.get("agentId"):
                self._remove(b, "已在本机解绑")
        elif kind == "result":
            if b is not None and not b.get("stop"):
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

    def _remove(self, b, message=""):
        key = b["key"]
        self.bindings.pop(key, None)
        if self.selected == key:
            self.selected = None
        self.notes.pop(key, None)
        self.queue = [q for q in self.queue if q.get("key") != key]
        if message:
            self.message = message
        self._save()

    def _receive(self, op, ctx, data, started):
        kind = ctx.get("kind")
        if kind == "list":
            self._handle_list(data)
        elif kind == "agents":
            self._handle_agents(data, ctx)
        elif kind == "bind":
            self._handle_bind(data, ctx)
        elif kind == "mode":
            self._handle_mode(data, ctx)
        elif kind == "poll":
            self._handle_poll(data, ctx, started)
        elif kind == "result":
            self._handle_result(data, ctx)
        elif kind == "unbind":
            self._handle_unbind(data, ctx)

    def _handle_list(self, data):
        rooms = data.get("rooms")
        check(isinstance(data, dict) and data.get("agentsV2") is True and v2_rooms(rooms), "房间格式错误")
        self.rooms = [{k: r[k] for k in ("roomId", "label", "state", "revision", "expiresAtMs")} for r in rooms]
        ids = {r["roomId"] for r in self.rooms}
        for b in list(self.bindings.values()):
            if b["roomId"] not in ids:
                self._drop(b, "房间已结束或已移出，本机绑定已移除")
        self.queue = [q for q in self.queue if q["kind"] not in ("list", "agents")]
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
        self._save()

    def _adopt(self, b, a):
        old = b["key"]
        new = f"{b['roomId']}/{a['agentId']}"
        if new in self.bindings:
            return
        b["agentId"] = a["agentId"]
        b["key"] = new
        b.pop("pending", None)
        b.pop("sent", None)
        b.pop("unreplied", None)
        b["server"] = a
        self.bindings.pop(old, None)
        self.bindings[new] = b
        if self.selected == old:
            self.selected = new
        msg, ntc = self.notes.pop(old, ["", ""])
        self.notes[new] = [msg, ntc]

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
        old = b["key"]
        b["agentId"] = data["agentId"]
        b["key"] = new
        b.pop("pending", None)
        b.pop("sent", None)
        b.pop("unreplied", None)
        b["mode"] = b.get("mode", "review")
        self.bindings.pop(old)
        self.bindings[new] = b
        if self.selected == old:
            self.selected = new
        msg, ntc = self.notes.pop(old, ["", ""])
        self.notes[new] = [msg, ntc]
        m = "已绑定为 " + b["alias"] + ("（自动讨论，仅本房本次有效）" if b.get("auto") else "（逐条确认）")
        self._note(new, message=m, notice="")
        b["due"] = 0
        self._save()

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
        check(b.get("result") and b["result"]["jobId"] == ctx.get("jobId"), "请求失败")
        self._close_result(b)
        self._note(b["key"], message="结果已入库，等待群内投递", notice="")
        b["due"] = 0
        self._save()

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
            if state == "paused" and "retiring" in b:
                b["retiring"].pop("until", None)
                b["retiring"].pop("recheck", None)
            self._save()
            self._note(b["key"], message="已暂停" if state == "paused" else "版本变化，已取消旧任务", notice="")
            if state == "paused" or not job:
                return
            decisions = None
        if not b.get("job") and "retiring" not in b:
            owner = self.store.group_state("thread", b["tid"])
            if owner:
                prior = self.store.group_state("job", owner)
                if "end" not in prior:
                    self._turn(b).tick(b["tid"])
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
            return
        if b.get("job") and job != b["job"]:
            check(job is None or job["jobId"] != b["job"]["jobId"], "任务发生变化")
            self._invalidate(b)
            self._save()
            return
        if not job or job["jobId"] == b.get("done"):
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
        if phase == "confirm" and (self._automatic(b, job) or decisions):
            if self.g.stopped():
                return
            if self.store.group_state("job", job["jobId"]):
                return self._finish(b, "blocked")
            b["phase"] = "running"
            self._save()
            status = self._turn(b).begin(
                b["tid"],
                job,
                b["anchor"],
                allow=lambda: (
                    not self.g.stopped()
                    and self.now() * 1000 < b["expiresAtMs"]
                    and self.now() < b.get("deadline", float("inf"))
                ),
            )
        elif phase == "running":
            status = self._turn(b).tick(b["tid"], job)
        else:
            return
        if isinstance(status, Draft):
            row = self.store.group_state("job", job["jobId"])
            b.update(anchor=row["end"], draft=status.body, phase="preview")
            self._save()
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
            self.store.group_state("agents", "bindings", self.bindings)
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
        }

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
            return {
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
                "message": "本机已停止，等待核实身份后通知服务器"
                if b.get("stop")
                else "尚未核实身份，仅可在本机解绑",
            }
        job = b.get("job") or {}
        auto = bool(b.get("auto"))
        return deepcopy(
            {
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
            }
        )
