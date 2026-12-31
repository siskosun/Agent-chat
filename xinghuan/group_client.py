"""One dedicated group session. Only HTTP runs outside the Service writer."""

import time
from concurrent.futures import Future
from copy import copy, deepcopy
from threading import Thread

from .common import Offline, Problem, check, safe_text, valid_id
from .core import WAIT_LIMIT
from .group_turn import Draft, GroupTurn, Reason, Status
from .tea import Disconnected

CLAIM_LIMIT = 300  # M08 starts the lease on the first room_poll, not on begin.


def reserved(store, tid, client=None):
    binding = store.group_state("desktop", "binding")
    if binding and not binding.get("stop") and binding["tid"] == tid:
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
        self.identity = None
        self.rooms = []
        self.auto = False
        self.pending = None
        self.message = ""
        self.retry = self.due = 0
        self.action = None

    def save(self):
        with self.store.group_write():
            self.store.group_state("desktop", "binding", self.binding)

    def view(self):
        b = self.binding
        if b and (not self.tea.info or self.identity != b["identity"]):
            return {
                "label": b["label"],
                "slot": b["slot"],
                "stopping": b.get("stop", False),
                "message": "本机已停止，等待核实身份后通知服务器"
                if b.get("stop")
                else "尚未核实身份，仅可在本机解绑",
            }
        job = b.get("job", {})
        return deepcopy(
            {
                "rooms": self.rooms,
                "message": self.message,
                "auto": self.auto,
                "label": b.get("label"),
                "slot": b.get("slot"),
                "stopping": b.get("stop", False),
                "phase": b.get("phase"),
                "draft": b.get("draft", ""),
                "events": job.get("events", []),
                "jid": job.get("jobId"),
                "busy": bool(
                    self.action or self.pending and (self.pending[0] != "room_poll" or self.pending[1])
                ),
            }
        )

    def authorize(self):
        d = self.tea.config
        if not self.tea.connected:
            if self.binding:
                self.turn.reasons.append(Reason.AUTH)
            self.reset()
            return False
        if not self.tea.info:
            return False
        identity = [d["site"], d["uid"], d["id"]]
        if self.identity != identity:
            if self.identity or self.binding and self.binding["identity"] != identity:
                self.turn.reasons.append(Reason.AUTH)
                self.reset()
            self.identity = identity
        return True

    def reset(self, message=""):
        if self.binding:
            self.invalidate()
            self.binding = {}
            self.save()
        self.rooms = []
        self.auto = False
        self.identity = self.action = self.pending = None
        self.message = message
        self.due = self.retry = 0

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
        self.pending = (op, decision, self.now(), self.submit(lambda: tea.call(op, **fields)))

    def command(self, op, **args):
        b = self.binding
        if op == "unbind" and b:
            self.invalidate()
            self.auto = False
            b["stop"] = True
            self.save()
            self.message = "本机已停止，等待通知服务器"
            self.due = 0
            return
        check(self.authorize(), "请先连接星环茶室")
        b = self.binding
        check(not self.view()["busy"], "请等待上次操作完成")
        if op == "refresh" and not b:
            self.request("room_list")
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
                self.message = "网络异常，稍后重试" if b else "网络异常，请刷新"
            except (Problem, KeyError, ValueError, TypeError, IndexError, AttributeError):
                self.reset("房间不可用，请刷新并核对权限或服务器版本")
            return
        if not b or self.now() < self.due:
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
            return
        if op != "room_poll":
            check(data["ok"] is True, "请求失败")
            if op == "room_unbind":
                self.reset("已解绑，请刷新房间")
                return
            if op == "room_result":
                self.close_result()
                self.message = "结果已入库，等待群内投递"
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
            self.message = "等待群内点名"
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
        if phase == "confirm" and (self.auto or decision):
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
            if self.auto:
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
