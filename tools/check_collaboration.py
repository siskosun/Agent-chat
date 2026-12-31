"""Offline B10 acceptance: 一起看看 (collabV1) with isolated PostgreSQL, two Fake Codex and synthetic Feishu events.

Halo fa04bbf facts this script is written against (同版本源码与 fixtures，不手写近似):
- Group receipts/notices come from packages/db/room-entry.ts (groupEntryPrompts /
  groupEntryNotices / groupEntryProposalText / groupEntryConfirmText / progressTx).
  A human ``reply`` and every CTRL control (append/replace/interrupt/pause/resume)
  are public room-timeline events (GET /rooms/:id/events); on fa04bbf they are NOT
  pushed to the Feishu group. Only deterministic entry receipts, the minimal direct
  notice and Agent answers (【A · Codex】…) are sent to the group.
- Control actions are not group commands: they go through the same web control
  service the room page uses, POST /rooms/:id/controls with
  {"agentsV2": true, "collabV1": true, "control": {roomId, topicId, requestId,
  expectedRevision, action, text?}} — the CTRL service (packages/db/room-controls.ts).
- Intent wordings are the verified fixtures (tests/fixtures/room-feishu-invite.json,
  tests/fixtures/room-intent.json) with this worktree's demo names 陈屿(dev)、林澄(qa)、许言(ops).
"""

import http.client
import json
import socket
import sys
import time
import uuid
from contextlib import ExitStack
from itertools import zip_longest
from pathlib import Path
from urllib.parse import urlsplit

from check_group import immediate, sandbox
from check_tea import Browser, Clock, Engine, Fake, Inspect, Tea, Vault, plain

from xinghuan.common import Problem
from xinghuan.group_client import GroupClient

HERE = Path(__file__).resolve().parent

SENTINEL = "私密哨兵"
# Halo fa04bbf packages/db/room-entry.ts 的固定文案（同值，不近似）。
NOTICES = {
    "progress_none": "本群还没有可查看的协作。",
    "missing_target": "请点名两位参与者，例如：＠我 一起看看 各答一次 青禾、林澄 材料：…",
    "private": "【星环】你有 1 条本群协作留给你的本人待办，请到星环桌面端（或已登录的星环网页端）「待办」查看并自行处理；本条请不要转发。",
}
QUESTION = "请各自看完这份材料后回答一次：你的判断、依据与建议。"
# 合成飞书事件：正例（材料/点名/确认/进度/补充）与本脚本核对用的反例都写在 group_events.json 的 collab 段。
EVENTS = json.loads((HERE / "group_events.json").read_text(encoding="utf-8"))["collab"]


def proposal_text(material, people, turns, mode):
    how = "（每人 1 次，各答一次后自动停止）" if mode == "independent" else ""
    lines = ["【一起看看】将共享的材料：" + material]
    lines.append(f"参与者：{people} 人；回答次数：{turns} 次{how}")
    lines.append("材料与回答全群可见。确认后才会建房间并发起，仅向本人发送待办入口。")
    lines.append("请在 10 分钟内 ＠我 回复「一起看看 确认」开始；回复「一起看看 取消」放弃。")
    return "\n".join(lines)


def confirm_text(people, turns, mode):
    scope = (
        f"{people} 人各答一次，共 {turns} 次回答"
        if mode == "independent"
        else f"{people} 人，共 {turns} 次回答"
    )
    return "\n".join(
        [
            f"【一起看看】已在本群发起协作：{scope}；材料与回答全群可见。",
            "已为相关同事保留本人待办，请本人到星环桌面端（或已登录的星环网页端）「待办」查看并自行处理；他人不能代看、代答。",
            "查看进度：＠我 回复「一起看看 进度」。",
        ]
    )


def progress_text(label, delivered, total, waiting):
    return f"【一起看看】房间 {label}，状态 active；2 人各答一次：已回答 {delivered}/{total} 次，等待 {waiting} 人处理本人待办。"


def progress_done(label, delivered, total):
    return f"【一起看看】房间 {label}，已完成（{delivered}/{total}），已停止，不再派发。"


def agent_answer(alias, text):
    return f"【{alias} · Codex】\n{text}"


class Web:
    """Same login Cookie + Origin + X-WB-CSRF contract as check_tea.Browser, raw status/body."""

    def __init__(self, browser):
        self.origin = browser.url
        self.headers = dict(browser.headers)

    def _raw(self, method, path, data=None):
        conn = http.client.HTTPConnection(
            "127.0.0.1", urlsplit(self.origin).port, timeout=20
        )
        try:
            conn.request(
                method,
                path,
                json.dumps(data) if data is not None else None,
                self.headers,
            )
            r = conn.getresponse()
            raw = r.read()
            return r.status, (json.loads(raw) if raw else None)
        finally:
            conn.close()

    def call(self, method, path, data=None):
        return self._raw(method, path, data)

    def get(self, path):
        status, body = self._raw("GET", path)
        assert status == 200, (status, body)
        return body

    def post(self, path, data, expected=200):
        status, body = self._raw("POST", path, data)
        assert status == expected, (status, body)
        return body

    def events(self, room_id, after=0, limit=100):
        return self.get(f"/rooms/{room_id}/events?after={after}&limit={limit}")["items"]


class Room:
    """Synthetic Feishu group: drives bridge ticks and asserts the exact visible sequence."""

    def __init__(self, call):
        self.call = call
        self.expected = []
        self.deadline = time.monotonic() + 60

    def step(self, name):
        if self.deadline and time.monotonic() > self.deadline:
            raise TimeoutError("上一步骤超时")
        self.deadline = time.monotonic() + 60
        print("B10 检查", name, flush=True)

    def _tick(self, text=None, **fields):
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("步骤超时")
        data = self.call(dict(text=text, **fields), left)
        assert SENTINEL not in str(data), "私密上下文泄漏到沙箱快照"
        return data

    def drain(self, state, n=80):
        for _ in range(n):
            entry = state.get("entry") or {}
            if not state["incoming"] and not state["outgoing"] and not entry.get("pending"):
                break
            state = self._tick()
        return state

    def show(self, message, text=None, **fields):
        if message:
            self.expected.append(message)
        state = self.drain(self._tick(text, **fields))
        self._same(state)
        return state

    def quiet(self, **fields):
        """Drive bridge ticks without expecting any new group message."""
        state = self.drain(self._tick(**fields))
        self._same(state)
        return state

    def _same(self, state):
        if state["screen"] == self.expected:
            return
        diff = [
            (i, got, want)
            for i, (got, want) in enumerate(zip_longest(state["screen"], self.expected))
            if got != want
        ]
        raise AssertionError(("群内可见消息或顺序不符", diff[:2]))


class Member:
    """One employee device: Vault + Fake Codex + real Tea device session + GroupClient."""

    def __init__(self, origin, path, stack, uid, name, threads=("T",)):
        self.uid = uid
        self.clock = Clock()
        self.fake = Fake()
        self.fake.tids = []
        self.fake.data = {}
        self.tids = []
        for label in threads:
            tid = str(uuid.uuid4())
            self.fake.tids.append(tid)
            self.fake.data[tid] = [
                {
                    "id": str(uuid.uuid4()),
                    "status": "completed",
                    "items": [{"type": "agentMessage", "text": SENTINEL + "-" + label}],
                }
            ]
            self.tids.append(tid)
        self.tid = self.tids[0]
        self.api = Inspect(origin)
        store = Vault(path / name, plain)
        stack.callback(store.close)
        stack.callback(self.fake.close)
        self.store = store
        self.engine = Engine(store, self.fake, self.clock)
        self.engine.tea = Tea(store, self.api, self.clock)
        self.browser = Browser(origin, uid)
        self.browser.approve(self.engine.tea)
        self.web = Web(self.browser)
        self.group = GroupClient(self.engine, self.clock, immediate)

    # -- generic device tick -------------------------------------------------
    def tick(self, n=1, step=1):
        for _ in range(n):
            self.clock.add(step)
            for _ in range(6):
                self.group.tick()

    def view(self):
        return self.group.view()

    def wait(self, pred, n=60, step=1):
        v = self.view()
        for _ in range(n):
            if pred(v):
                return v
            self.tick(step=step)
            v = self.view()
        return v

    def settle(self, n=40, step=1):
        g = self.group
        v = self.view()
        for _ in range(n):
            if not v["busy"] and g.v2 and not g.v2.queue and not g.v2.pending:
                return v
            self.tick(step=step)
            v = self.view()
        return v

    def restart(self):
        # Only the Vault survives a local restart; the old client and its memory are dropped.
        self.group = GroupClient(self.engine, self.clock, immediate)
        g = self.group
        g.command("refresh")
        self.wait(
            lambda v: g.protocol == "v2" and g.v2.rooms and not g.v2.queue and not g.v2.pending,
            14,
        )
        assert g.protocol == "v2" and g.v2.rooms, g.view()["message"]
        g.command("select", key=next(iter(g.v2.bindings)))
        return g

    # -- rooms, topics, todos ------------------------------------------------
    @property
    def binding(self):
        found = self.group.v2.bindings
        selected = self.group.v2.selected
        return found[selected] if selected in found else next(iter(found.values()))

    @property
    def room(self):
        return self.group.v2.rooms[0]

    @property
    def label(self):
        return self.room["label"]

    def join(self, topic_id, alias, role):
        """refresh → negotiate collabV1 → topic_probe → topic_bind → todo_enable."""
        g = self.group
        g.command("refresh")
        self.wait(
            lambda v: g.protocol == "v2"
            and g.v2
            and g.v2.rooms
            and not g.v2.queue
            and not g.v2.pending,
            14,
        )
        assert g.protocol == "v2" and g.v2.rooms, g.view()["message"]
        room = self.room
        g.command("topic_probe", roomId=room["roomId"])
        self.wait(lambda v: room["roomId"] in g.v2.collab, 12)
        assert "话题" in g.view()["message"], g.view()["message"]
        g.command(
            "topic_bind",
            room=room,
            alias=alias,
            roleText=role,
            tid=self.tid,
            topicId=topic_id,
            consent=True,
        )
        v = self.wait(
            lambda v: g.v2.bindings
            and not g.v2.busy()
            and not g.v2.pending
            and not g.v2.queue,
            16,
        )
        assert v["agents"] and v["agents"][0]["alias"] == alias, v["message"]
        assert self.binding.get("collab") and self.binding.get("agentId"), v["message"]
        g.command("todo_enable", on=True)
        self.wait(
            lambda v: not g.v2.busy() and not g.v2.pending and not g.v2.queue, 16
        )
        v = self.wait(lambda v: v["inbox"]["state"] == "active", 12, step=4)
        assert v["inbox"]["enabled"] and v["inbox"]["state"] == "active", v["message"]
        return v

    def todos(self):
        return self.view()["inbox"]["todos"]

    def todo(self, n=30, step=1):
        v = self.wait(lambda v: len(v["inbox"]["todos"]) >= 1, n, step=step)
        assert v["inbox"]["todos"], ("本人没有待办", v["message"])
        return v["inbox"]["todos"][0]

    def pending_todo(self, n=40, step=1):
        """The newest still-actionable todo (a room can hold several requests)."""
        v = self.wait(
            lambda v: any(t["state"] == "pending" for t in v["inbox"]["todos"]),
            n,
            step=step,
        )
        pending = [t for t in v["inbox"]["todos"] if t["state"] == "pending"]
        assert pending, (
            "没有待处理的本人待办",
            [(t["state"], t.get("receipt")) for t in v["inbox"]["todos"]],
            v["message"],
        )
        return pending[0]

    def decide(self, todo, action, text=None, n=40):
        args = {"todoId": todo["todoId"], "rev": todo["revision"], "action": action}
        if text is not None:
            args["text"] = text
        self.group.command("todo_decide", **args)
        return self.settle(n)

    def wait_phase(self, phase, n=60):
        return self.wait(lambda v: v["agents"] and v["agents"][0]["phase"] == phase, n)

    def answer_agent(self, text, must=(), forbid=(), phase="confirm"):
        """Accept the claimed job, review the preview, then publish it once."""
        g = self.group
        v = self.wait_phase(phase)
        assert v["agents"][0]["phase"] == phase, ("未到待审阶段", v["agents"][0]["phase"])
        b = self.binding
        job_id = b["job"]["jobId"]
        self.fake.data[self.tid][0]["status"] = "completed"
        self.fake.output = text
        before = len(self.fake.sent)
        g.command("accept", jid=job_id, agentId=b["agentId"])
        self.wait_phase("preview")
        b = self.binding
        assert b.get("phase") == "preview" and b.get("draft") == text, (
            "预览草稿不符",
            b.get("phase"),
            b.get("draft"),
        )
        assert len(self.fake.sent) == before + 1, "每次领取只应生成一次"
        prompt = self.fake.sent[-1][1]
        for item in must:
            assert item in prompt, ("缺少指定公开上下文", item[:24], prompt[:900])
        for item in forbid:
            assert item not in prompt, ("串入其他上下文", item[:24])
        g.command("accept", jid=job_id, text=b["draft"], agentId=b["agentId"])
        v = self.wait(lambda v: v["agents"][0]["phase"] is None, 40)
        assert v["agents"][0]["phase"] is None, v["message"]
        return job_id, prompt

    def use_agent(self, n=6):
        """Pick useAgent on the newest pending todo; a moved invitation revision is re-read and retried."""
        g = self.group
        room_id = self.room["roomId"]
        notes = []
        for _ in range(n):
            todo = self.pending_todo()
            g.command(
                "todo_decide", todoId=todo["todoId"], rev=todo["revision"], action="useAgent"
            )
            self.settle()
            v = self.wait(lambda v: self.binding.get("job") is not None, 16, step=2)
            if self.binding.get("job") is not None:
                return v
            local = g.v2.inbox.local(self.ident, room_id, todo["todoId"])
            notes.append((todo["revision"], local.get("publish")))
        raise AssertionError(("未能交本机 Agent", notes, self.view()["message"]))

    def start_agent(self, n=80):
        """Pick useAgent on the pending todo, claim the job and hold its generation in progress."""
        g = self.group
        self.use_agent()
        self.wait_phase("confirm")
        b = self.binding
        assert b.get("phase") == "confirm" and b.get("job"), ("没有可领取的任务", b.get("phase"))
        job_id = b["job"]["jobId"]
        self.fake.data[self.tid][0]["status"] = "completed"
        g.command("accept", jid=job_id, agentId=b["agentId"])
        for _ in range(120):
            self.clock.add(1)
            self.group.tick()
            if self.binding.get("phase") == "running":
                # Hold the generation open right after it begins (suite inProgress trick).
                self.fake.data[self.tid][0]["status"] = "inProgress"
                break
        v = self.wait(lambda v: self.binding.get("phase") == "running", n)
        assert self.binding.get("phase") == "running", ("未进入生成中", self.binding.get("phase"), v["message"])
        return job_id

    def finish_agent(self, job_id, text, must=(), forbid=(), n=80):
        """Complete the running generation, review the draft and publish it once."""
        g = self.group
        b = self.binding
        assert b.get("job", {}).get("jobId") == job_id, "任务已变化"
        self.fake.data[self.tid][0]["status"] = "completed"
        self.fake.output = text
        claimed = b.get("phase") == "confirm"
        if claimed:
            g.command("accept", jid=job_id, agentId=b["agentId"])
        v = self.wait_phase("preview", n)
        assert v["agents"][0]["phase"] == "preview", ("未到预览阶段", v["agents"][0]["phase"], v["message"])
        b = self.binding
        assert b.get("draft") == text, ("预览草稿不符", b.get("draft"))
        if claimed:
            assert len(self.fake.sent) >= 1, "领取后应开始一次生成"
        prompt = self.fake.sent[-1][1] if self.fake.sent else ""
        for item in must:
            assert item in prompt, ("缺少指定公开上下文", item[:24])
        for item in forbid:
            assert item not in prompt, ("串入其他上下文", item[:24])
        g.command("accept", jid=job_id, text=b["draft"], agentId=b["agentId"])
        v = self.wait(lambda v: v["agents"][0]["phase"] is None, 40)
        assert v["agents"][0]["phase"] is None, v["message"]
        return prompt

    @property
    def ident(self):
        return self.binding["identity"]

    def ledgers(self):
        return self.group.v2.inbox.ledgers(self.ident, self.room["roomId"])

    def job_ledgers(self):
        return self.group.v2.inbox.jobs(self.ident, self.room["roomId"])

    def scan_private(self, *extra):
        """The sealed Codex history, tids and every draft stay out of writes and prompts."""
        data = json.dumps(self.api.writes, ensure_ascii=False)
        assert SENTINEL not in str((self.api.writes, self.fake.sent)), "私密哨兵进入写出或模型输入"
        for tid in self.tids:
            assert tid not in data, "线程编号进入线上写出"
        for text in extra:
            assert text not in data, ("草稿进入线上写出", text)


def check_private(screen, direct, secrets):
    for text in [*screen, *direct]:
        for item in secrets:
            assert item not in text, ("群或私聊出现敏感内容", item)


def control(web, room_id, topic_id, revision, action, text=None):
    """CTRL (B08 #149) through the same web control service the room page uses."""
    payload = {
        "roomId": room_id,
        "topicId": topic_id,
        "requestId": "b10-" + uuid.uuid4().hex,
        "expectedRevision": revision,
        "action": action,
    }
    if text is not None:
        payload["text"] = text
    body = web.post(
        f"/rooms/{room_id}/controls",
        {"agentsV2": True, "collabV1": True, "control": payload},
    )
    return body["result"], body.get("receipt")


def refused(member, todo, action, phrase="房间已暂停或已结束，暂停期间不提交"):
    """A local refusal: no room_decide write may leave the device."""
    before = len([w for w in member.api.writes if w.get("op") == "room_decide"])
    raised = None
    try:
        member.group.command(
            "todo_decide", todoId=todo["todoId"], rev=todo["revision"], action=action
        )
    except Problem as exc:
        raised = str(exc)
    assert raised == phrase, ("待办操作未被预期拒绝", raised)
    after = len([w for w in member.api.writes if w.get("op") == "room_decide"])
    assert after == before, "被拒的待办操作不得写出 room_decide"


# ---------------------------------------------------------------------------
# G1 先人工后单问：两次待办一次手写、一次交本机 Agent；模型 1 次
# ---------------------------------------------------------------------------
def group1(origin, call, path, stack):
    room = Room(call)
    material = "虚构活动方案，预算一万，分两期执行。"
    room.step("G1 普通聊天与反例事件零派发零调用、无房进度零调用")
    assert EVENTS["material"] == "一起看看 材料：" + material
    for event in EVENTS["ignored"]:
        state = room.quiet(**event)
        assert state["request"] is None and state["jobsTotal"] == 0 and state["screen"] == []
        assert state["invitations"] == [] and state["direct"] == [], ("反例事件不应派发", event)
    state = room.show(NOTICES["progress_none"], text=EVENTS["progress"], uid="dev")
    assert state["request"] is None and state["jobsTotal"] == 0

    room.step("G1 提案与确认回执（两名成员）")
    state = room.show(
        proposal_text(material, 2, 2, "independent"),
        text=EVENTS["material"],
        uid="dev",
    )
    assert state["request"] is None and state["invitations"] == [] and state["jobsTotal"] == 0
    assert state["outgoing"] == 0 and state["direct"] == []
    state = room.show(confirm_text(2, 2, "independent"), text=EVENTS["confirm"], uid="dev")
    request, invitations = state["request"], state["invitations"]
    assert request and request["mode"] == "independent" and request["total_turns"] == 2
    assert request["requester_uid"] == "dev" and request["state"] == "active"
    assert [(i["owner_uid"], i["state"]) for i in invitations] == [("dev", "pending"), ("qa", "pending")]
    assert state["jobsTotal"] == 0 and state["jobs"] == 0 and state["answers"] == 0
    assert state["direct"] == [NOTICES["private"], NOTICES["private"]]
    assert state["directTo"] == ["dev", "qa"]

    topic_id = state["topic"]["id"]

    room.step("G1 先人工：草稿只存本机、手写答复公开一次")
    dev = Member(origin, path, stack, "dev", "b10-dev")
    v = dev.join(topic_id, "A", "设计")
    room_id = dev.room["roomId"]
    assert v["inbox"]["todos"][0]["actions"] == ["reply", "useAgent", "later", "decline", "withdraw"]
    draft = "虚构草稿：先做一期再决定二期。"
    dev.group.command("todo_save", todoId=dev.todos()[0]["todoId"], text=draft)
    dev.settle()
    state = room.quiet()
    assert draft not in json.dumps(state["screen"]) and draft not in json.dumps(state["direct"])
    reply = "虚构答复：建议分两期投入。"
    todo = dev.todo()
    v = dev.decide(todo, "reply", text=reply)
    assert v["inbox"]["todos"] == [], ("手写答复后本人待办应结清", v["message"])
    state = room.quiet()
    assert state["answers"] == 1 and state["jobsTotal"] == 0 and not state["outgoing"]
    assert reply not in json.dumps(state["screen"])
    events = dev.web.events(room_id)
    assert [e["kind"] for e in events] == ["question", "answer"], events
    assert events[1]["text"] == reply and events[1]["delivery"] == "delivered"
    assert len(dev.fake.sent) == 0, "手写答复不得调用模型"
    state = room.show(
        progress_text(dev.label, 1, 2, 1), text=EVENTS["progress"], uid="dev"
    )
    assert reply not in state["screen"][-1]
    check_private(state["screen"], state["direct"], [room_id, draft, *dev.tids, *[i["id"] for i in invitations]])

    room.step("G1 后单问：交本机 Agent 代答一次")
    qa = Member(origin, path, stack, "qa", "b10-qa")
    qa.join(topic_id, "B", "测试")
    assert dev.todos() == []
    todo = qa.todo()
    v = qa.decide(todo, "useAgent")
    assert v["inbox"]["todos"][0]["state"] == "accepted", v["message"]
    answer = "虚构答复：林澄建议先做一期试点。"
    qa.answer_agent(answer, must=(material, QUESTION), forbid=(reply, draft))
    state = room.show(agent_answer("B", answer))
    assert state["answers"] == 2 and state["jobs"] == 0 and state["jobsTotal"] == 1
    assert state["request"]["state"] == "completed" and state["request"]["terminal"] == "independent_done"
    assert len(qa.fake.sent) == 1 and len(dev.fake.sent) == 0, "本组模型调用应为 1 次"
    state = room.show(
        progress_done(qa.label, 2, 2), text=EVENTS["progress"], uid="qa"
    )
    assert len(qa.fake.sent) == 1 and len(dev.fake.sent) == 0, "进度查询不得调用模型"
    # 已公开的答复正文只出现在提交者自己的写出与公开时间线；草稿、他人答复与私密哨兵不得进入写出。
    dev.scan_private(draft, answer)
    qa.scan_private(draft, reply)
    return {"fake": len(qa.fake.sent) + len(dev.fake.sent), "messages": len(room.expected)}


# ---------------------------------------------------------------------------
# G2 两人各答一次（三人群点名，旁观者仅见获准内容）；独立 2 次；拒绝反例
# ---------------------------------------------------------------------------
def group2(origin, call, path, stack):
    room = Room(call)
    state = room.quiet(members=["dev", "qa", "ops"])
    room.step("G2 三人群无点名默认句被拒、点名后仅两人参与")
    state = room.show(
        NOTICES["missing_target"],
        text="一起看看 材料：虚构活动方案第三版，预算一万。",
        uid="dev",
    )
    assert state["request"] is None and state["jobsTotal"] == 0 and state["invitations"] == []
    material = "虚构活动第二版，只讨论虚构设定。"
    named = EVENTS["named"]
    assert named == "一起看看 陈屿、林澄 各自看看\n材料：" + material
    # Halo 把点名指令原句（去掉材料行）冻结为问题；默认句才用固定问题文案。
    question = "陈屿、林澄 各自看看"
    state = room.show(proposal_text(material, 2, 2, "independent"), text=named, uid="dev")
    assert state["entry"]["targets"] == ["dev", "qa"] and state["entry"]["mode"] == "independent"
    state = room.show(confirm_text(2, 2, "independent"), text="一起看看 确认", uid="dev")
    invitations = state["invitations"]
    assert sorted(i["owner_uid"] for i in invitations) == ["dev", "qa"]
    assert all(i["state"] == "pending" for i in invitations)
    assert state["jobsTotal"] == 0
    topic_id = state["topic"]["id"]

    room.step("G2 旁观者仅见获准内容")
    dev = Member(origin, path, stack, "dev", "b10-g2-dev")
    dev.join(topic_id, "A", "设计")
    room_id = dev.room["roomId"]
    ops_browser = Browser(origin, "ops")
    ops_web = Web(ops_browser)
    assert ops_web.call("GET", f"/rooms/{room_id}/invitations") == (404, None)
    assert ops_web.call("GET", f"/rooms/{room_id}/events?after=0&limit=20") == (404, None)
    assert ops_web.call("GET", "/rooms")[1]["rooms"] == []
    ops = Member(origin, path, stack, "ops", "b10-g2-ops")
    listed = ops.engine.tea.call("room_list", agentsV2=True)
    assert listed == {"agentsV2": True, "rooms": []}, listed
    raised = None
    try:
        ops.engine.tea.call("room_inbox", roomId=room_id, agentsV2=True, collabV1=True)
    except Problem as exc:
        raised = exc
    assert raised is not None, "旁观者不应读到本人待办"
    state = room.quiet()
    check_private(
        state["screen"],
        state["direct"],
        [room_id, topic_id, *[i["id"] for i in invitations], *dev.tids, "dev", "qa", "ops", "token", "http", "/rooms/"],
    )

    room.step("G2 两人各自交本机 Agent，各生成一次")
    qa = Member(origin, path, stack, "qa", "b10-g2-qa")
    qa.join(topic_id, "B", "测试")
    qa_draft = "虚构草稿：林澄先核对成本。"
    qa.group.command("todo_save", todoId=qa.todos()[0]["todoId"], text=qa_draft)
    qa.settle()
    first = "虚构答复：陈屿建议先做一期试点。"
    dev.group.command("todo_decide", todoId=dev.todos()[0]["todoId"], rev=dev.todos()[0]["revision"], action="useAgent")
    dev.settle()
    dev.answer_agent(first, must=(material, question), forbid=(qa_draft,))
    state = room.show(agent_answer("A", first))
    assert state["request"]["state"] == "active" and state["answers"] == 1
    second = "虚构答复：林澄建议分期验收。"
    qa.group.command("todo_decide", todoId=qa.todos()[0]["todoId"], rev=qa.todos()[0]["revision"], action="useAgent")
    qa.settle()
    qa.answer_agent(second, must=(material, question), forbid=(first, qa_draft))
    state = room.show(agent_answer("B", second))
    assert state["answers"] == 2 and state["jobs"] == 0 and state["jobsTotal"] == 2
    assert state["request"]["state"] == "completed" and state["request"]["terminal"] == "independent_done"
    assert len(dev.fake.sent) == 1 and len(qa.fake.sent) == 1
    events = dev.web.events(room_id)
    assert [e["kind"] for e in events] == ["question", "answer", "answer"], [e["kind"] for e in events]
    assert [e["text"] for e in events[1:]] == [agent_answer("A", first), agent_answer("B", second)]

    room.step("G2 方向反例：同房另起一条，林澄拒发不产生新派发")
    third = "虚构活动第三版，只讨论虚构成本。"
    state = room.show(
        proposal_text(third, 2, 2, "independent"),
        text="一起看看 陈屿、林澄 各自看看\n材料：" + third,
        uid="dev",
    )
    assert state["request"]["state"] == "completed", "新提案只应在确认后生效"
    state = room.show(confirm_text(2, 2, "independent"), text="一起看看 确认", uid="dev")
    assert state["request"]["mode"] == "independent" and state["request"]["state"] == "active"
    assert sorted((i["owner_uid"], i["state"]) for i in state["invitations"]) == [
        ("dev", "done"),
        ("dev", "pending"),
        ("qa", "done"),
        ("qa", "pending"),
    ]
    sent = (len(dev.fake.sent), len(qa.fake.sent))
    todo = qa.pending_todo()
    assert todo["state"] == "pending" and "decline" in todo["actions"], todo
    qa.decide(todo, "decline")
    state = room.quiet()
    assert state["jobsTotal"] == 2 and state["jobs"] == 0 and state["answers"] == 2
    assert sorted((i["owner_uid"], i["state"]) for i in state["invitations"]) == [
        ("dev", "done"),
        ("dev", "pending"),
        ("qa", "declined"),
        ("qa", "done"),
    ], state["invitations"]
    assert (len(dev.fake.sent), len(qa.fake.sent)) == sent, "拒发不得触发新生成"
    events = dev.web.events(room_id)
    assert [e["text"] for e in events if e["kind"] == "answer"] == [
        agent_answer("A", first),
        agent_answer("B", second),
    ], "拒发不得公开答复或删除他人已公开答复"
    state = room.show(
        progress_text(dev.label, 0, 2, 1), text="一起看看 进度", uid="dev"
    )
    assert state["jobs"] == 0
    dev.scan_private(qa_draft, second)
    qa.scan_private(qa_draft, first)
    return {"fake": len(dev.fake.sent) + len(qa.fake.sent), "messages": len(room.expected)}


# ---------------------------------------------------------------------------
# G3 人工提案 → AI 点评（chain，点评 1 次）
# ---------------------------------------------------------------------------
def group3(origin, call, path, stack):
    room = Room(call)
    material = "虚构活动方案第四版，预算一万，分两期执行。"
    topic = "虚构方案怎么分两期"
    room.step("G3 顺序点评请求（chain）")
    state = room.show(
        proposal_text(material, 2, 2, "chain"),
        text=f"一起看看 林澄评陈屿：{topic}\n材料：{material}",
        uid="dev",
    )
    assert state["entry"]["mode"] == "chain" and state["entry"]["targets"] == ["dev", "qa"]
    state = room.show(confirm_text(2, 2, "chain"), text="一起看看 确认", uid="dev")
    request = state["request"]
    assert request["mode"] == "chain" and request["rounds"] == 1 and request["total_turns"] == 2
    assert [(i["owner_uid"], i["state"]) for i in state["invitations"]] == [("dev", "pending"), ("qa", "pending")]
    topic_id = state["topic"]["id"]

    room.step("G3 人工提案不调用模型")
    dev = Member(origin, path, stack, "dev", "b10-g3-dev")
    dev.join(topic_id, "A", "设计")
    draft = "虚构草稿：先做一期。"
    dev.group.command("todo_save", todoId=dev.todos()[0]["todoId"], text=draft)
    dev.settle()
    hand = "虚构提案：分两期，先做虚构版本。"
    todo = dev.todo()
    dev.decide(todo, "reply", text=hand)
    state = room.quiet()
    assert state["answers"] == 1 and state["jobsTotal"] == 0 and len(dev.fake.sent) == 0
    assert hand not in json.dumps(state["screen"])
    events = dev.web.events(dev.room["roomId"])
    assert [e["kind"] for e in events] == ["question", "answer"]
    assert events[1]["text"] == hand

    room.step("G3 点评引用已送达提案，只生成一次")
    qa = Member(origin, path, stack, "qa", "b10-g3-qa")
    qa.join(topic_id, "B", "测试")
    other = "虚构草稿：林澄未送达的稿件。"
    qa.group.command("todo_save", todoId=qa.todos()[0]["todoId"], text=other)
    qa.settle()
    review = "虚构点评：方案可行，建议先验收一期。"
    todo = qa.todo()
    qa.group.command("todo_decide", todoId=todo["todoId"], rev=todo["revision"], action="useAgent")
    qa.settle()
    _, prompt = qa.answer_agent(review, must=(hand,), forbid=(other, draft))
    # Halo fa04bbf buildTurnInput：chain 的 previous_delivered 只注入已送达的上游答复
    # （与本主题已送达的补充），冻结材料与问题不进入点评输入（与计划描述不同，见 VERIFICATION）。
    assert material not in prompt and QUESTION not in prompt, "chain 点评不应注入材料或问题"
    state = room.show(agent_answer("B", review))
    assert state["answers"] == 2 and state["jobs"] == 0 and state["jobsTotal"] == 1
    assert state["request"]["state"] == "completed" and state["request"]["terminal"] == "chain_done"
    assert len(qa.fake.sent) == 1 and len(dev.fake.sent) == 0, "人工提案 0 次 + 点评 1 次"
    events = dev.web.events(dev.room["roomId"])
    assert [e["kind"] for e in events] == ["question", "answer", "answer"]
    assert [e["text"] for e in events[1:]] == [hand, agent_answer("B", review)], "公开顺序应为提案 → 点评"
    dev.scan_private(draft, review)
    qa.scan_private(other, draft)
    return {"fake": len(dev.fake.sent) + len(qa.fake.sent), "messages": len(room.expected)}


# ---------------------------------------------------------------------------
# G4 继续两轮（discuss，2 人 × 2 轮 = 4 次）
# ---------------------------------------------------------------------------
def group4(origin, call, path, stack):
    room = Room(call)
    material = "虚构活动方案第五版，预算一万，分两期执行。"
    topic = "虚构方案怎么分两期"
    room.step("G4 两人两轮讨论请求")
    state = room.show(
        proposal_text(material, 2, 4, "discuss"),
        text=f"一起看看 陈屿、林澄再聊两轮：{topic}\n材料：{material}",
        uid="dev",
    )
    assert state["entry"]["mode"] == "discuss" and state["entry"]["rounds"] == 2
    state = room.show(confirm_text(2, 4, "discuss"), text="一起看看 确认", uid="dev")
    request = state["request"]
    assert request["mode"] == "discuss" and request["rounds"] == 2 and request["total_turns"] == 4
    topic_id = state["topic"]["id"]
    dev = Member(origin, path, stack, "dev", "b10-g4-dev")
    dev.join(topic_id, "A", "设计")
    qa = Member(origin, path, stack, "qa", "b10-g4-qa")
    qa.join(topic_id, "B", "测试")
    room_id = dev.room["roomId"]

    answers = [
        ("dev", "A", "虚构答复：陈屿第一轮先定范围。"),
        ("qa", "B", "虚构答复：林澄第一轮建议先做试点。"),
        ("dev", "A", "虚构答复：陈屿第二轮同意两期。"),
        ("qa", "B", "虚构答复：林澄第二轮建议先验收一期。"),
    ]
    # discuss 的问题文本是请求里的原句（不含材料行），由 Halo 意图解析冻结。
    question = "陈屿、林澄再聊两轮：" + topic
    who = {"dev": dev, "qa": qa}
    delivered = []
    for index, (uid, alias, text) in enumerate(answers, start=1):
        room.step(f"G4 第 {index} 次：{uid} 交本机 Agent 并逐条确认")
        member = who[uid]
        todo = member.todo()
        assert "useAgent" in todo["actions"], todo
        member.group.command(
            "todo_decide", todoId=todo["todoId"], rev=todo["revision"], action="useAgent"
        )
        member.settle()
        must = (material, question, *delivered)
        forbid = [t for _, _, t in answers[index:]]
        member.answer_agent(text, must=must, forbid=forbid)
        state = room.show(agent_answer(alias, text))
        delivered.append(text)
        assert state["answers"] == index and state["jobs"] == 0
        if index == 2:
            # discuss 进入第 2 轮时两人都拿到新待办，因此等待人数为 2。
            state = room.show(
                progress_text(dev.label, 2, 4, 2), text="一起看看 进度", uid="dev"
            )
            assert state["jobs"] == 0 and len(dev.fake.sent) + len(qa.fake.sent) == 2
    assert state["jobsTotal"] == 4 and state["answers"] == 4
    assert state["request"]["state"] == "completed" and state["request"]["terminal"] == "rounds_completed"
    assert len(dev.fake.sent) == 2 and len(qa.fake.sent) == 2, "两人两轮应为 4 次生成"
    state = room.show(progress_done(dev.label, 4, 4), text="一起看看 进度", uid="qa")
    assert len(dev.fake.sent) == 2 and len(qa.fake.sent) == 2, "进度查询不得调用模型"
    events = dev.web.events(room_id)
    assert [e["text"] for e in events if e["kind"] == "answer"] == [
        agent_answer(alias, text) for _, alias, text in answers
    ], "公开答复顺序应为 陈屿、林澄、陈屿、林澄"
    dev.scan_private(*[t for uid, _, t in answers if uid == "qa"])
    qa.scan_private(*[t for uid, _, t in answers if uid == "dev"])
    return {"fake": len(dev.fake.sent) + len(qa.fake.sent), "messages": len(room.expected)}



# ---------------------------------------------------------------------------
# G5 先后补充两条 / 主动打断 / 暂停恢复（CTRL 走网页 /rooms/:id/controls）
# ---------------------------------------------------------------------------
def group5(origin, call, path, stack):
    room = Room(call)
    material = "虚构活动方案第六版，预算一万，分两期执行。"
    add1, add2 = EVENTS["append"]
    old, new = "虚构旧稿：未含两条补充的答复。", "虚构新稿：只讨论成本，名称含海字。"
    room.step("G5 提请两人独立协作")
    room.show(proposal_text(material, 2, 2, "independent"), text="一起看看 材料：" + material, uid="dev")
    state = room.show(confirm_text(2, 2, "independent"), text="一起看看 确认", uid="dev")
    topic_id = state["topic"]["id"]
    dev = Member(origin, path, stack, "dev", "b10-g5-dev")
    dev.join(topic_id, "A", "设计")
    qa = Member(origin, path, stack, "qa", "b10-g5-qa")
    qa.join(topic_id, "B", "测试")
    room_id = dev.room["roomId"]

    room.step("G5 dev 的 Agent 领取任务并停在生成中")
    dev.fake.output = old
    job1 = dev.start_agent()
    assert len(dev.fake.sent) == 1, "领取只应开始一次生成"
    state = room.quiet()
    assert state["jobs"] == 1 and state["answers"] == 0 and state["outboxOpen"] == 0

    room.step("G5 先后补充两条：只记公开时间线，不递增修订、不中止在途生成、不新增答复")
    rev = state["room"]["revision"]
    result, _ = control(dev.web, room_id, topic_id, rev, "append", add1)
    assert result["code"] == "ok", result
    result, _ = control(dev.web, room_id, topic_id, rev, "append", add2)
    assert result["code"] == "ok", result
    state = room.quiet()
    assert state["room"]["revision"] == rev, "append 不递增房间修订（Halo fa04bbf）"
    assert state["jobs"] == 1 and state["answers"] == 0 and state["jobsTotal"] == 1
    assert len(dev.fake.sent) == 1, "追加不得触发新的生成"
    events = dev.web.events(room_id)
    assert [e["kind"] for e in events] == ["question", "append", "append"], [e["kind"] for e in events]
    assert [e["text"] for e in events[-2:]] == [add1, add2]
    assert old not in json.dumps(state["screen"]) and add1 not in json.dumps(state["screen"])

    room.step("G5 主动打断：旧任务作废，同槽新任务带入两条追加后再答一次")
    result, _ = control(dev.web, room_id, topic_id, rev, "interrupt")
    assert result["code"] == "ok", result
    dev.fake.output = new
    dev.fake.data[dev.tid][0]["status"] = "completed"
    v = dev.wait(
        lambda v: dev.binding.get("job", {}).get("jobId") not in (None, job1)
        and dev.binding.get("phase") == "confirm",
        90,
    )
    assert dev.binding.get("phase") == "confirm", ("打断后未收到新任务", dev.binding.get("phase"), v["message"])
    job2 = dev.binding["job"]["jobId"]
    assert job2 != job1, "打断后应为新 jobId"
    state = room.quiet()
    assert state["room"]["revision"] == rev + 1, "打断使房间修订 +1"
    assert state["jobs"] == 1 and state["answers"] == 0
    events = dev.web.events(room_id)
    assert events[-1]["kind"] == "interrupt", [e["kind"] for e in events]
    before = len(dev.fake.sent)
    dev.finish_agent(job2, new, must=(add1, add2), forbid=(old, "虚构旧稿"))
    assert len(dev.fake.sent) == before + 1, "打断重发只应新增一次生成"
    state = room.show(agent_answer("A", new))
    assert state["answers"] == 1 and state["jobs"] == 0 and state["jobsTotal"] == 2
    assert state["screen"].count(agent_answer("A", new)) == 1, "该槽只应公开一次新答复"
    assert old not in json.dumps(state["screen"]), "旧稿不得外发"
    assert state["request"]["state"] == "active" and state["request"]["terminal"] is None

    room.step("G5 林澄交本机 Agent 完成第一条请求")
    qa.use_agent()
    last = "虚构答复：林澄建议按两期验收。"
    qa.answer_agent(last, must=(material, QUESTION), forbid=(old, new))
    state = room.show(agent_answer("B", last))
    assert state["answers"] == 2 and state["jobs"] == 0
    assert state["request"]["state"] == "completed" and state["request"]["terminal"] == "independent_done"
    # Reconcile both devices' delivery receipts before the room revision moves on:
    # Halo fa04bbf room_receipt reports a receipt invalid once room.revision moved past
    # the job's revision, and the client then halts that binding ("原回执已失效").
    for member in (dev, qa):
        member.tick(6, step=2)
        assert all(rec.get("delivered") for _, rec in member.job_ledgers()), member.job_ledgers()

    room.step("G5 另起一条：林澄暂停，两人都不可提交且零派发零生成")
    material2 = "虚构活动方案第七版，预算一万，分两期执行。"
    room.show(proposal_text(material2, 2, 2, "independent"), text="一起看看 材料：" + material2, uid="dev")
    state = room.show(confirm_text(2, 2, "independent"), text="一起看看 确认", uid="dev")
    assert state["request"]["state"] == "active" and state["jobsTotal"] == 3
    dev.fake.output = "虚构暂停旧稿：不应公开。"
    paused_job = dev.start_agent()
    assert dev.binding.get("phase") == "running"
    sent = (len(dev.fake.sent), len(qa.fake.sent))
    state = room.quiet()
    rev = state["room"]["revision"]
    result, _ = control(qa.web, room_id, topic_id, rev, "pause")
    assert result["code"] == "ok", result
    state = room.quiet()
    assert state["room"]["state"] == "paused" and state["room"]["revision"] == rev + 1
    assert state["jobs"] == 0 and state["jobsTotal"] == 4, "暂停取消未提交任务且不新增派发"
    assert state["answers"] == 2
    events = dev.web.events(room_id)
    assert events[-1]["kind"] == "pause", [e["kind"] for e in events]
    dev.fake.data[dev.tid][0]["status"] = "completed"
    v = dev.wait(lambda v: v["inbox"]["state"] == "paused", 30, step=4)
    assert v["inbox"]["state"] == "paused", v["message"]
    v = qa.wait(lambda v: v["inbox"]["state"] == "paused", 30, step=4)
    assert v["inbox"]["state"] == "paused", v["message"]
    refused(dev, dev.view()["inbox"]["todos"][-1], "useAgent")
    refused(qa, qa.pending_todo(), "useAgent")
    assert (len(dev.fake.sent), len(qa.fake.sent)) == sent, "暂停期间不得新增生成"
    assert state["screen"] == room.expected, "暂停只记公开时间线，不推送群"

    room.step("G5 房主继续：原槽位以新 jobId 重发一次，旧稿不外发，次数不重复扣")
    result, _ = control(dev.web, room_id, topic_id, rev + 1, "resume")
    assert result["code"] == "ok", result
    v = dev.wait(
        lambda v: dev.binding.get("job", {}).get("jobId") not in (None, paused_job)
        and dev.binding.get("phase") == "confirm",
        90,
    )
    assert dev.binding.get("phase") == "confirm", ("继续后未收到新任务", dev.binding.get("phase"), v["message"])
    resumed = dev.binding["job"]["jobId"]
    assert resumed != paused_job, "继续应从原槽位派发新 jobId"
    state = room.quiet()
    assert state["room"]["state"] == "active" and state["room"]["revision"] == rev + 2
    assert state["jobs"] == 1 and state["answers"] == 2
    events = dev.web.events(room_id)
    assert events[-1]["kind"] == "resume", [e["kind"] for e in events]
    fresh = "虚构新稿：暂停恢复后按最新输入作答。"
    dev.finish_agent(resumed, fresh, must=(material2, QUESTION), forbid=("虚构暂停旧稿",))
    state = room.show(agent_answer("A", fresh))
    assert state["answers"] == 3 and state["jobs"] == 0 and state["jobsTotal"] == 5
    assert "虚构暂停旧稿" not in json.dumps(state["screen"]), "旧稿不得外发"
    v = qa.wait(lambda v: v["inbox"]["state"] == "active", 30, step=4)
    assert v["inbox"]["state"] == "active", v["message"]
    qa.use_agent()
    tail = "虚构答复：林澄在恢复后完成本人待办。"
    qa.answer_agent(tail, must=(material2, QUESTION), forbid=(fresh, "虚构暂停旧稿"))
    state = room.show(agent_answer("B", tail))
    assert state["answers"] == 4 and state["jobs"] == 0
    assert state["request"]["state"] == "completed" and state["request"]["terminal"] == "independent_done"
    assert state["request"]["total_turns"] == 2, "恢复重发不得重复扣次数"
    events = dev.web.events(room_id)
    assert [e["text"] for e in events if e["kind"] == "answer"][-2:] == [
        agent_answer("A", fresh),
        agent_answer("B", tail),
    ]
    dev.scan_private("虚构暂停旧稿", old)
    qa.scan_private("虚构暂停旧稿", new, old)
    return {"fake": len(dev.fake.sent) + len(qa.fake.sent), "messages": len(room.expected)}



# ---------------------------------------------------------------------------
# G6 断线：离线拒绝、提交时掉线不换号不重复生成、恢复后同号只送达一次
# ---------------------------------------------------------------------------
def group6(origin, call, path, stack):
    room = Room(call)
    material = "虚构活动方案第八版，预算一万，分两期执行。"
    room.step("G6 提请两人独立协作")
    room.show(proposal_text(material, 2, 2, "independent"), text="一起看看 材料：" + material, uid="dev")
    state = room.show(confirm_text(2, 2, "independent"), text="一起看看 确认", uid="dev")
    topic_id = state["topic"]["id"]
    dev = Member(origin, path, stack, "dev", "b10-g6-dev")
    dev.join(topic_id, "A", "设计")
    qa = Member(origin, path, stack, "qa", "b10-g6-qa")
    qa.join(topic_id, "B", "测试")

    room.step("G6 离线设备：不写出、不生成、退避等待；恢复后用同一提交编号只生效一次")
    # Server-side availability=offline needs 45s of real silence (Halo bindingAvailability);
    # what the client does while offline is: back off, keep the decision queued, write nothing.
    dev.api.offline = True
    dev.tick(6, step=2)
    assert "网络异常" in dev.view()["message"], dev.view()["message"]
    writes = [w.get("op") for w in dev.api.writes]
    todo = dev.pending_todo()
    dev.group.command("todo_decide", todoId=todo["todoId"], rev=todo["revision"], action="useAgent")
    dev.tick(6, step=2)
    assert [w.get("op") for w in dev.api.writes] == writes, "离线期间不得写出"
    led = dev.ledgers()
    assert len(led) == 1 and led[0][1].get("state") in ("sending", "unknown"), led
    assert len(dev.fake.sent) == 0
    state = room.quiet()
    assert state["jobsTotal"] == 0 and state["jobs"] == 0 and state["answers"] == 0
    dev.api.offline = False
    v = dev.wait(lambda v: dev.binding.get("job") is not None, 80, step=2)
    assert dev.binding.get("job"), ("恢复在线后未派发任务", v["message"])
    state = room.quiet()
    assert state["jobs"] == 1 and state["jobsTotal"] == 1, "离线排队的选择恢复后只应生效一次"
    decided = [w for w in dev.api.writes if w.get("op") == "room_decide"]
    assert len(decided) == 1 and decided[0]["requestId"] == led[0][0], decided

    room.step("G6 恢复在线：领取任务并生成到预览")
    dev.wait_phase("confirm")
    job = dev.binding["job"]["jobId"]
    answer = "虚构答复：陈屿掉线恢复后只提交一次。"
    dev.fake.output = answer
    dev.fake.data[dev.tid][0]["status"] = "completed"
    dev.group.command("accept", jid=job, agentId=dev.binding["agentId"])
    dev.wait_phase("preview")
    assert dev.binding.get("draft") == answer
    assert len(dev.fake.sent) == 1

    room.step("G6 提交时掉线：结果未确认、不换号、不重复生成，群内无答复")
    dev.api.offline = True
    dev.group.command("accept", jid=job, text=answer, agentId=dev.binding["agentId"])
    dev.tick(6, step=1)
    assert not [w for w in dev.api.writes if w.get("op") == "room_result"], "掉线时请求不应到达服务端"
    assert dev.job_ledgers() == [], ("离线时无法完成提交", dev.job_ledgers())
    assert len(dev.fake.sent) == 1, "掉线不得重复生成"
    state = room.quiet()
    assert state["answers"] == 0 and state["outgoing"] == 0 and state["jobs"] == 1
    assert answer not in json.dumps(state["screen"])

    room.step("G6 恢复在线：本机预览仍在，重新确认后按同一任务编号提交，群内答复只出现一次")
    dev.api.offline = False
    v = dev.wait(lambda v: dev.binding.get("phase") == "preview" and dev.binding.get("draft") == answer, 40)
    assert dev.binding.get("phase") == "preview" and dev.binding.get("draft") == answer, (
        "离线确认未送出，应保留本机预览",
        dev.binding.get("phase"),
        v["message"],
    )
    assert len(dev.fake.sent) == 1, "恢复在线不得重新生成"
    dev.group.command("accept", jid=job, text=answer, agentId=dev.binding["agentId"])
    v = dev.wait(lambda v: bool(dev.job_ledgers()) and any(r.get("state") == "settled" for _, r in dev.job_ledgers()), 30)
    state = room.show(agent_answer("A", answer))
    v = dev.wait(lambda v: bool(dev.job_ledgers()) and all(r.get("delivered") for _, r in dev.job_ledgers()), 60)
    jobs = dev.job_ledgers()
    assert len(jobs) == 1 and jobs[0][0] == job and jobs[0][1].get("delivered"), jobs
    assert state["answers"] == 1 and state["jobs"] == 0 and state["jobsTotal"] == 1
    assert state["screen"].count(agent_answer("A", answer)) == 1
    results = [w for w in dev.api.writes if w.get("op") == "room_result"]
    assert results and all(w["jobId"] == job for w in results), results
    assert len(dev.fake.sent) == 1, "恢复重放不得重新生成"

    room.step("G6 另一台设备离线期间不被派发新任务、不生成；恢复后各答一次")
    qa.api.offline = True
    qa.tick(6, step=4)
    state = room.quiet()
    assert state["jobsTotal"] == 1 and state["jobs"] == 0 and state["answers"] == 1
    assert qa.job_ledgers() == [] and len(qa.fake.sent) == 0
    qa.api.offline = False
    qa.tick(8, step=4)
    qa.use_agent()
    second = "虚构答复：林澄在恢复在线后答一次。"
    qa.answer_agent(second, must=(material, QUESTION), forbid=(answer,))
    state = room.show(agent_answer("B", second))
    assert state["answers"] == 2 and state["jobs"] == 0 and state["jobsTotal"] == 2
    assert state["request"]["state"] == "completed" and state["request"]["terminal"] == "independent_done"
    assert len(dev.fake.sent) == 1 and len(qa.fake.sent) == 1, "本组模型调用应为 2 次"
    events = qa.web.events(dev.room["roomId"])
    assert [e["text"] for e in events if e["kind"] == "answer"] == [
        agent_answer("A", answer),
        agent_answer("B", second),
    ]
    dev.scan_private()
    qa.scan_private(answer)
    return {"fake": len(dev.fake.sent) + len(qa.fake.sent), "messages": len(room.expected)}


# ---------------------------------------------------------------------------
# G7 撤权：设备被撤销后连接失效、绑定不可用、零新生成；另一成员不受影响
# ---------------------------------------------------------------------------
def group7(origin, call, path, stack):
    room = Room(call)
    material = "虚构活动方案第九版，预算一万，分两期执行。"
    room.step("G7 提请两人独立协作")
    room.show(proposal_text(material, 2, 2, "independent"), text="一起看看 材料：" + material, uid="dev")
    state = room.show(confirm_text(2, 2, "independent"), text="一起看看 确认", uid="dev")
    topic_id = state["topic"]["id"]
    dev = Member(origin, path, stack, "dev", "b10-g7-dev")
    dev.join(topic_id, "A", "设计")
    qa = Member(origin, path, stack, "qa", "b10-g7-qa")
    qa.join(topic_id, "B", "测试")

    room.step("G7 撤销陈屿的设备授权：连接失效、房间暂停并群内提示、零新生成")
    todo = dev.pending_todo()
    Browser(origin, "dev").request("/duet/revoke", {"id": dev.engine.tea.config["id"]})
    dev.engine.tea.sync()
    assert dev.engine.tea.connected is False, "撤权后设备连接应失效"
    state = room.show("授权失效，已暂停")
    assert state["room"]["state"] == "paused" and state["request"]["state"] == "paused"
    assert state["jobs"] == 0 and state["jobsTotal"] == 0 and state["answers"] == 0
    dev.tick(8, step=4)
    writes = [w.get("op") for w in dev.api.writes]
    raised = None
    try:
        dev.group.command("todo_decide", todoId=todo["todoId"], rev=todo["revision"], action="useAgent")
    except Problem as exc:
        raised = str(exc)
    # Revoked device: tea.sync drops the local authorization, so the client refuses to act.
    assert raised in ("请先连接星环茶室", "设备未授权或已撤销，请在茶室重新连接"), ("撤权后未拒绝待办操作", raised)
    dev.tick(4, step=4)
    assert [w.get("op") for w in dev.api.writes] == writes, "撤权后不得写出"
    assert len(dev.fake.sent) == 0 and not dev.group.v2.bindings, "撤权后设备无可用绑定、零生成"

    room.step("G7 暂停后林澄也不可提交：零新任务、零新答复、零生成")
    v = qa.wait(lambda v: v["inbox"]["state"] == "paused", 30, step=4)
    assert v["inbox"]["state"] == "paused", v["message"]
    refused(qa, qa.pending_todo(), "useAgent")
    qa.tick(4, step=4)
    state = room.quiet()
    assert state["jobs"] == 0 and state["jobsTotal"] == 0 and state["answers"] == 0
    assert len(qa.fake.sent) == 0 and qa.job_ledgers() == []
    assert sorted((i["owner_uid"], i["state"]) for i in state["invitations"]) == [
        ("dev", "pending"),
        ("qa", "pending"),
    ]
    dev.scan_private()
    qa.scan_private()
    return {"fake": len(dev.fake.sent) + len(qa.fake.sent), "messages": len(room.expected)}


# ---------------------------------------------------------------------------
# G8 回执不明：服务端已提交、客户端记未确认；重启后按同号核对，答复只出现一次
# ---------------------------------------------------------------------------
def group8(origin, call, path, stack):
    room = Room(call)
    material = "虚构活动方案第十版，预算一万，分两期执行。"
    room.step("G8 提请两人独立协作；陈屿先手写答复")
    room.show(proposal_text(material, 2, 2, "independent"), text="一起看看 材料：" + material, uid="dev")
    state = room.show(confirm_text(2, 2, "independent"), text="一起看看 确认", uid="dev")
    topic_id = state["topic"]["id"]
    dev = Member(origin, path, stack, "dev", "b10-g8-dev")
    dev.join(topic_id, "A", "设计")
    first = "虚构答复：陈屿先答。"
    dev.decide(dev.pending_todo(), "reply", text=first)
    state = room.quiet()
    assert state["answers"] == 1 and state["jobsTotal"] == 0
    qa = Member(origin, path, stack, "qa", "b10-g8-qa")
    qa.join(topic_id, "B", "测试")
    room_id = qa.room["roomId"]
    answer = "虚构待核对答复"

    room.step("G8 林澄手写答复已提交但回执丢失：客户端记未确认，不换号、不自动补发")
    todo = qa.pending_todo()
    qa.api.lose = "room_decide"
    qa.group.command("todo_decide", todoId=todo["todoId"], rev=todo["revision"], action="reply", text=answer)
    qa.tick(1, step=1)
    led = qa.ledgers()
    assert len(led) == 1, led
    request_id, rec = led[0]
    assert rec.get("state") == "unknown", rec.get("state")
    local = qa.group.v2.inbox.local(qa.ident, room_id, todo["todoId"])
    assert (local.get("publish") or {}).get("state") == "unknown", local.get("publish")
    assert len(qa.fake.sent) == 0, "手写答复不调用模型"
    assert "未确认" in qa.view()["message"], qa.view()["message"]
    state = room.quiet()
    assert state["answers"] == 2, (
        "服务端已应用该次提交（仅回执丢失）",
        qa.ledgers(),
        [w for w in qa.api.writes if w.get("op") == "room_decide"],
        qa.view()["message"],
        [w.get("op") for w in qa.api.writes][-8:],
    )
    assert answer not in json.dumps(state["screen"]), "手写答复只记公开时间线，不推送群"
    events = qa.web.events(room_id)
    assert [e["kind"] for e in events] == ["question", "answer", "answer"], events
    assert [e["text"] for e in events[1:]] == [first, answer]
    assert events[2]["delivery"] == "delivered"
    assert sorted((i["owner_uid"], i["state"]) for i in state["invitations"]) == [
        ("dev", "done"),
        ("qa", "done"),
    ]
    writes = [w for w in qa.api.writes if w.get("op") == "room_decide"]
    assert len(writes) == 1 and writes[0]["requestId"] == request_id
    assert qa.view()["inbox"]["todos"] and qa.view()["inbox"]["todos"][0].get("state") != "done"

    room.step("G8 模拟重启：同一 Vault 上的新客户端按原提交编号核对，答复只出现一次")
    qa.restart()
    qa.wait(
        lambda v: bool(qa.ledgers()) and all(r.get("state") == "settled" for _, r in qa.ledgers()),
        60,
        step=2,
    )
    led = qa.ledgers()
    assert len(led) == 1 and led[0][0] == request_id and led[0][1].get("state") == "settled", led
    state = room.quiet()
    assert state["answers"] == 2, "核对不得造成第二次公开"
    assert state["outboxOpen"] == 0 and state["needsCheck"] == 0 and state["outgoing"] == 0
    assert state["request"]["state"] == "completed" and state["request"]["terminal"] == "independent_done"
    events = qa.web.events(room_id)
    assert [e["text"] for e in events if e["kind"] == "answer"] == [first, answer], "答复恰出现一次"
    assert [e["text"] for e in events].count(answer) == 1
    assert state["screen"] == room.expected, "重启核对不改写群内可见消息"
    writes = [w for w in qa.api.writes if w.get("op") == "room_decide"]
    assert len(writes) >= 2 and all(w["requestId"] == request_id for w in writes), "只得以同一提交编号核对"
    assert qa.todos() == [], ("答复送达后待办应结清", qa.todos())
    assert len(qa.fake.sent) == 0
    qa.scan_private()
    return {"fake": len(qa.fake.sent), "messages": len(room.expected)}


GROUPS = [
    ("G1", group1),
    ("G2", group2),
    ("G3", group3),
    ("G4", group4),
    ("G5", group5),
    ("G6", group6),
    ("G7", group7),
    ("G8", group8),
]


def main():
    print("模拟飞书与两个模拟 Codex，隔离 PostgreSQL，不连接真实飞书、真实模型或任何外网")
    expected_fake = {"G1": 1, "G2": 2, "G3": 1, "G4": 4, "G5": 6, "G6": 2, "G7": 0, "G8": 0}
    reports = []
    for run in (1, 2):
        for name, suite in GROUPS:
            print(f"第 {run} 遍 {name}", flush=True)
            with sandbox(collab=True) as (origin, call, path), ExitStack() as stack:
                port = urlsplit(origin).port
                report = suite(origin, call, path, stack)
                assert path.is_dir(), "运行中临时目录应存在"
            # G9: after every group the sandbox process, its port and its temporary database are gone.
            probe = socket.socket()
            try:
                assert probe.connect_ex(("127.0.0.1", port)) != 0, "沙箱端口未回收"
            finally:
                probe.close()
            assert not path.exists(), "沙箱临时目录未删除"
            assert report["fake"] == expected_fake[name], (name, run, report)
            reports.append((name, run, report))
            print(
                f"  通过 {name} 第 {run} 遍：Fake 调用 {report['fake']} 次，群消息 {report['messages']} 条；"
                "Node 已退出，临时数据库与端口已回收",
                flush=True,
            )
    print(
        f"通过：B10 首版协作 {len(GROUPS)} 组 × 2 遍；普通聊天/进度 0 次，单问 1，双人独立 2，人工提案→AI 点评 1，"
        "两人两轮 4，补充/打断/暂停恢复 6，断线 2，撤权 0，回执不明 0；临时库与进程已回收"
    )


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("请关闭 Python 优化，以启用断言")
    if sys.argv[1:]:
        raise SystemExit("本脚本不接受参数")
    main()
