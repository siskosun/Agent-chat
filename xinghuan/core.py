"""Durable state machine. A committed intent can only transition to reconciliation."""

from __future__ import annotations

import secrets
import time
import uuid

from .codex import input_text
from .common import Offline, Problem, Room, answer, check, make_prompt, safe_text, valid_id, validation
from .team import alias_text

MAX_AGE = 24 * 3600
WAIT_LIMIT = 240


class Engine:
    def __init__(self, store, client, clock=time.time, blocked=lambda rid: False):
        self.store, self.client, self.now, self.blocked = store, client, clock, blocked
        self.rooms = store.all()
        self.tea = None
        self.poll = {}
        self.revisions = {}
        self.failstop = False

    def save(self, r, event=None):
        if event:
            r.log(self.now(), event)
        try:
            self.store.put(r)
            self.revisions[r.id] = self.revisions.get(r.id, 0) + 1
        except Exception:
            self.failstop = True
            raise

    def _bind(self, kind, targets, topic, roles, limit, gap, auto, rid=None):
        check(not self.failstop, "本地存储异常，请重启并检查磁盘")
        topic, roles = validation(topic, roles, limit, gap)
        need = {"local": {"A", "B"}, "host": {"A"}, "guest": {"B"}}[kind]
        check(
            set(targets) == need and all(valid_id(v) for v in targets.values()), "请选择完整的桌面会话"
        )
        check(len(set(targets.values())) == len(need), "请选择两个不同的会话")
        check(type(auto) is bool, "转发选项无效")
        check(not rid or rid not in self.rooms, "本机已有此邀请记录")
        from .group_client import reserved

        check(
            not any(reserved(self.store, t, self.client) for t in targets.values()), "会话已被群任务占用"
        )
        for old in self.rooms.values():
            check(
                old.terminal or not (set(old.targets.values()) & set(targets.values())),
                "会话已被其他对话占用，请先结束原对话",
            )
        now = self.now()
        r = Room(
            rid or uuid.uuid4().hex,
            kind,
            topic,
            roles,
            limit,
            gap,
            auto,
            now,
            now + MAX_AGE,
            dict(targets),
        )
        for side, tid in targets.items():
            title, turns = self.client.snapshot(tid)
            check(turns[0]["status"] == "completed", f"会话 {side} 正在运行或未正常结束，请选择空闲会话")
            r.labels[side] = title
            r.anchors[side] = turns[0]["id"]
        return r

    def register(self, r):
        self.save(r, "已绑定原会话，自动接续" if r.auto else "已绑定原会话，每次发出前确认")
        self.rooms[r.id] = r
        return r.id

    def local(self, a, b, topic, roles, limit=6, gap=2, auto=True):
        return self.register(self._bind("local", {"A": a, "B": b}, topic, roles, limit, gap, auto))

    def host(self, tid, topic, roles, transport, limit=6, gap=2, auto=False, alias=""):
        from .wire import create

        alias = alias_text(alias)
        r = self._bind("host", {"A": tid}, topic, roles, limit, gap, auto)
        create(r, transport)
        if alias:
            r.labels["B"] = alias
        return self.register(r)

    def guest(self, tid, invite, location, expected, auto=False, alias=""):
        from .wire import join, preview

        alias = alias_text(alias)
        s = preview(invite, location, self.now())
        check(s == expected, "邀请内容变化，请重新预览")
        r = self._bind("guest", {"B": tid}, s["topic"], s["roles"], s["limit"], s["gap"], auto, s["id"])
        join(r, invite, location, s)
        if alias:
            r.labels["A"] = alias
        return self.register(r)

    def action(self, rid, op, value=""):
        r = self.rooms[rid]
        now = self.now()
        if op == "delete":
            check(r.terminal, "请先结束对话")
            check(not r.cancel_pending, "撤销通知仍在发送，请稍后再试")
            self.store.remove(r.id)
            del self.rooms[r.id]
            self.poll.pop(r.id, None)
            self.revisions.pop(r.id, None)
            return
        check(not r.terminal, "对话已结束")
        if op == "stop":
            # The join may have reached storage even if its response was lost.
            r.cancel_pending = r.remote and (r.phase != "offer" or r.wire.get("mode") == "tea")
            self.finish(r, "stopped", "已停止，不再向 Codex 发送。已入队的任务仍可能完成")
            return
        if op == "pause":
            r.paused = True
            r.reason = "已暂停。已入队的任务可能在原会话中完成"
        elif op == "resume":
            check(r.paused, "对话正在运行")
            r.paused = False
            r.reason = ""
            if r.pending:
                r.pending["check_since"] = now
        elif op == "accept_input":
            check(
                not r.paused and r.phase == "incoming" and r.remote and r.side == r.mine,
                "此条消息已处理或对话已暂停",
            )
            r.phase = "ready"
        elif op == "approve":
            check(not r.paused and r.phase == "review", "当前没有可确认的回复")
            r.draft["body"] = safe_text(value)
            r.phase = "deliver"
        elif op == "confirm":
            check(not r.paused and r.kind == "host" and r.phase == "confirm", "当前没有配对请求")
            check(
                len(value) == 6 and secrets.compare_digest(value.encode(), r.wire["code"].encode()),
                "核对码不匹配，请向同事核实",
            )
            r.phase = "authorizing"
        else:
            raise Problem("未知操作")
        r.failures = 0
        r.retry = 0
        r.note = ""
        self.poll[r.id] = 0
        self.save(
            r,
            {
                "pause": "暂停",
                "resume": "继续核对",
                "approve": "已确认本条发言",
                "accept_input": "已同意将对方发言交给本机会话",
                "confirm": "配对码匹配",
            }[op],
        )

    def finish(self, r, phase, reason):
        r.phase = phase
        r.reason = reason
        r.paused = False
        r.note = ""
        r.retry = 0
        r.pending = {}
        r.draft = {}
        r.own_code = ""
        if not r.cancel_pending:
            r.wire = {}
        self.save(r, reason)

    def poll_room(self, r):
        now = self.now()
        if self.failstop or self.blocked(r.id) or r.terminal and not r.cancel_pending:
            return
        if now >= r.expires:
            r.cancel_pending = False
            self.finish(r, r.phase if r.terminal else "expired", "授权已到期，已停止接续")
            return
        if now < max(r.retry, self.poll.get(r.id, 0)):
            return
        if r.paused and not r.remote:
            return
        self.poll[r.id] = now + (0.9 if r.phase == "waiting" else 1.6 if r.remote else 0.45)
        before = (r.phase, r.seq, r.note, r.retry)
        try:
            self.step(r)
            if r.note or r.failures:
                r.failures = r.retry = 0
                r.note = ""
                self.save(r)
            if before[:2] != (r.phase, r.seq):
                self.poll[r.id] = 0
        except Offline as exc:
            if self.failstop:
                raise
            r.failures += 1
            r.note = str(exc)
            r.retry = now + min(40, 2 ** min(6, r.failures))
            if r.failures == 1 or r.failures % 10 == 0:
                self.save(r, "连接中断，将自动重连")
        except Problem as exc:
            if self.failstop:
                raise
            if r.cancel_pending:
                r.retry = now + 60
                r.note = "已在本机停止，对端尚未确认"
                return
            r.paused = True
            r.reason = str(exc)
            r.note = ""
            r.retry = now + 5
            if not r.trace or r.trace[-1]["event"] != r.reason:
                self.save(r, r.reason)

    def step(self, r):
        if r.wire.get("mode") == "tea":
            check(self.tea is not None, "当前设备无法访问星环茶室")
            self.tea.advance(self, r)
            return
        if r.remote:
            from .wire import control

            if control(self, r):
                return
        # A remote stop check can block until after the authorization deadline.
        if not self._check_active(r):
            return
        if r.phase == "ready":
            if r.side not in r.targets:
                from .wire import receive

                msg = receive(r)
                if msg is not None:
                    self.commit(r, msg)
            elif self.now() >= r.due:
                self.begin(r)
        elif r.phase == "waiting":
            self.reconcile(r)
        elif r.phase == "deliver":
            if r.remote:
                from .wire import deliver

                deliver(r)
            self.commit(r, r.draft)

    def _check_active(self, r):
        return self.now() < r.expires and not self.blocked(r.id) and not r.paused and not self.failstop

    def begin(self, r):
        side = r.side
        tid = r.targets[side]
        _, turns = self.client.snapshot(tid)
        check(
            turns[0]["id"] == r.anchors[side] and turns[0]["status"] == "completed",
            f"会话 {side} 出现其他发言或正在执行任务。请结束本次对话后重新绑定",
        )
        if not self._check_active(r):
            return
        tag = secrets.token_hex(6).upper()
        prompt = make_prompt(r, tag)
        r.pending = {
            "tag": tag,
            "prompt": prompt,
            "side": side,
            "queue": "",
            "sent": self.now(),
            "check_since": self.now(),
        }
        r.phase = "waiting"
        self.save(r, f"第 {r.seq} 条 · 已登记投递意图")
        if not self._check_active(r):
            r.phase = "ready"
            r.pending = {}
            self.save(r, "投递前已取消")
            return
        # No retry path here. After a crash the durable phase is already waiting.
        receipt = self.client.send(tid, prompt)
        r.pending["queue"] = receipt
        self.save(r, f"第 {r.seq} 条 · " + ("已入队" if receipt else "回执未知，仅回读"))

    def reconcile(self, r):
        side = r.side
        p = r.pending
        check(p and p["side"] == side, "待确认投递与当前顺序不符")
        _, turns = self.client.snapshot(r.targets[side])
        anchor = r.anchors[side]
        if turns[0]["id"] != anchor:
            check(len(turns) > 1 and turns[1]["id"] == anchor, "会话历史变化，已阻止转发")
            t = turns[0]
            # Some desktop builds expose the new turn briefly before its user item.
            seen = input_text(t)
            if seen is not None or t["status"] == "completed":
                check(seen == p["prompt"], "出现不属于本轮的消息，已阻止转发")
            if t["status"] == "completed":
                body = answer(t, p)
                r.anchors[side] = t["id"]
                r.draft = {"n": r.seq, "side": side, "body": body, "turn": t["id"], "at": self.now()}
                r.phase = "deliver" if r.auto else "review"
                r.pending = {}
                self.save(r, f"第 {r.seq} 条 · 已核对原会话及回复")
                return
            if t["status"] == "failed":
                raise Problem("Codex 本轮失败，仅可回读，请检查原会话")
        if self.now() - p["check_since"] > WAIT_LIMIT:
            raise Problem("等待超过 4 分钟，请打开原会话检查。继续只重新核对，不会重发")

    def commit(self, r, msg):
        check(msg["n"] == r.seq and msg["side"] == r.side, "消息序号不连续")
        msg.setdefault("at", self.now())
        r.history.append(msg.copy())
        r.draft = {}
        r.due = self.now() + r.gap
        r.log(self.now(), f"第 {len(r.history)} 条 · {msg['side']} 已交付")
        if len(r.history) == r.limit:
            if r.remote:
                r.phase = "confirming" if msg["side"] == r.mine else "acknowledging"
                self.save(r, "最后一条发言等待双方确认")
            else:
                self.finish(r, "done", "双方已完成本次讨论")
        else:
            r.phase = "incoming" if r.remote and not r.auto and msg["side"] != r.mine else "ready"
            self.save(r)
