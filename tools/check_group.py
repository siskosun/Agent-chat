"""Offline M09 acceptance. Real HTTP and bridge, simulated employees and desktop turns."""

import ctypes
import json
import os
import queue
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from concurrent.futures import Future
from contextlib import ExitStack, contextmanager
from pathlib import Path

from check_tea import Browser, Clock, Engine, Fake, Inspect, Tea, Vault, plain

from xinghuan.common import Problem
from xinghuan.group_client import GroupClient

HERE = Path(__file__).resolve().parent


@contextmanager
def process_tree():
    """Single-use Windows job. Never select processes by name or by a PID file."""
    if os.name != "nt":
        raise RuntimeError("M09 群沙箱需要 Windows 作业对象")
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = ctypes.c_void_p
    dword = ctypes.c_uint32

    # JOBOBJECT_EXTENDED_LIMIT_INFORMATION, including BasicLimitInformation
    # and IO_COUNTERS. Only LimitFlags is set.
    class Limits(ctypes.Structure):
        _fields_ = [
            ("time_limits", ctypes.c_int64 * 2),
            ("flags", dword),
            ("working_set", ctypes.c_size_t * 2),
            ("active_limit", dword),
            ("affinity", ctypes.c_size_t),
            ("priority", dword),
            ("scheduling", dword),
            ("io", ctypes.c_uint64 * 6),
            ("memory", ctypes.c_size_t * 4),
        ]

    class Accounting(ctypes.Structure):
        _fields_ = [
            ("times", ctypes.c_int64 * 4),
            ("faults", dword),
            ("total", dword),
            ("active", dword),
            ("terminated", dword),
        ]

    def checked(value, func, args):
        if not value:
            raise ctypes.WinError(ctypes.get_last_error())
        return value

    def api(name, result, *args):
        fn = getattr(kernel, name)
        fn.argtypes = args
        fn.restype = result
        fn.errcheck = checked
        return fn

    create = api("CreateJobObjectW", handle, handle, ctypes.c_wchar_p)
    configure = api("SetInformationJobObject", dword, handle, dword, handle, dword)
    assign = api("AssignProcessToJobObject", dword, handle, handle)
    terminate = api("TerminateJobObject", dword, handle, dword)
    query = api("QueryInformationJobObject", dword, handle, dword, handle, dword, handle)
    close = api("CloseHandle", dword, handle)
    job = create(None, None)
    try:
        limits = Limits(flags=0x2000)  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        configure(job, 9, ctypes.byref(limits), ctypes.sizeof(limits))
        tmp = tempfile.mkdtemp()
        stopped = False

        def stop():
            nonlocal stopped
            if stopped:
                return
            # pg_ctl can exit long before postgres. Wait for every descendant
            # before removing files; retain the directory if confirmation fails.
            terminate(job, 1)
            stats = Accounting()
            until = time.monotonic() + 15
            while True:
                query(job, 1, ctypes.byref(stats), ctypes.sizeof(stats), None)
                if not stats.active:
                    break
                if time.monotonic() > until:
                    raise TimeoutError(f"沙箱进程未完全退出，保留 {tmp}")
                time.sleep(0.05)
            stopped = True

        try:
            yield tmp, lambda p: assign(job, int(p._handle)), stop
        finally:
            stop()
            shutil.rmtree(tmp)
    finally:
        close(job)


@contextmanager
def sandbox(close_timeout=60, collab=False, room_source=False, profile=None):
    """collab=False, room_source=False keeps the M09 sandbox unchanged. collab=True
    (B10) turns on the Halo collab switch; room_source=True (agentsV2 negotiation)
    injects a synthetic roomSource so the web /rooms routes and room_list never
    touch the real Feishu API. collab implies room_source. profile (R01) explicitly
    selects the server switch profile: "v1" | "agentsV2" | "collab"."""
    if not os.getenv("TEAHOUSE_SOURCE"):
        raise RuntimeError("请设置 TEAHOUSE_SOURCE 指向 Halo 检出目录")
    source = Path(os.environ["TEAHOUSE_SOURCE"]).resolve()
    loader = source / "node_modules/tsx/dist/loader.mjs"
    if not loader.is_file() or not (source / "apps/worker/room-bridge.ts").is_file():
        raise RuntimeError("需要含 M08 的 Halo 及 npm ci 依赖")
    with process_tree() as (tmp, assign, stop):
        env = {
            k: v
            for k, v in os.environ.items()
            if k.upper() in {"SYSTEMROOT", "WINDIR", "PATH", "COMSPEC", "PATHEXT"}
        }
        env.update(TEMP=tmp, TMP=tmp, HOME=tmp, USERPROFILE=tmp, GROUP_TMP=tmp)
        p = subprocess.Popen(
            ["node", "--import", loader.as_uri(), HERE / "group_sandbox.mts", source],
            cwd=tmp,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            encoding="utf8",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        messages = queue.Queue()

        def read():
            for line in p.stdout:
                if line.startswith("LAB "):
                    messages.put(json.loads(line[4:]))
            messages.put(None)

        reader = threading.Thread(target=read, daemon=True)
        reader.start()

        def receive(timeout):
            try:
                data = messages.get(timeout=timeout)
            except queue.Empty:
                raise TimeoutError("群沙箱未响应") from None
            if data is None:
                raise RuntimeError("群沙箱提前退出")
            return data

        def call(payload, timeout):
            p.stdin.write(json.dumps(payload) + "\n")
            p.stdin.flush()
            return receive(timeout)

        try:
            assign(p)
            origin = call(
                {
                    "start": True,
                    **({"collab": True} if collab else {}),
                    **({"roomSource": True} if room_source else {}),
                    **({"profile": profile} if profile is not None else {}),
                },
                60,
            )["origin"]
            assert re.fullmatch(r"http://127\.0\.0\.1:[0-9]+", origin)
            yield origin, call, Path(tmp)
        finally:
            failed = sys.exc_info()[0] is not None
            try:
                p.stdin.close()
                code = p.wait(timeout=close_timeout)
            except subprocess.TimeoutExpired:
                if not failed:
                    raise
            finally:
                stop()
                p.wait(timeout=10)
                reader.join(timeout=3)
                p.stdout.close()
            if not failed:
                assert code == 0 and {"closed": True} in messages.queue, "沙箱清理未确认"


def immediate(call):
    result = Future()
    try:
        result.set_result(call())
    except (Problem, OSError) as exc:
        result.set_exception(exc)
    return result


class Device:
    def __init__(self, origin, path, stack, uid):
        self.clock = Clock()
        self.fake = Fake()
        self.tid = self.fake.tids[0]
        self.fake.data[self.tid][0]["items"] = [{"type": "agentMessage", "text": "私密哨兵"}]
        self.api = Inspect(origin)
        store = Vault(path / uid, plain)
        stack.callback(store.close)
        stack.callback(self.fake.close)
        engine = Engine(store, self.fake, self.clock)
        engine.tea = Tea(store, self.api, self.clock)
        self.browser = Browser(origin, uid)
        self.browser.approve(engine.tea)
        self.group = GroupClient(engine, self.clock, immediate)

    def bind(self, slot):
        g = self.group
        g.command("refresh")
        g.tick()
        if g.protocol is None:
            # Halo ≥ W03 answers the agentsV2 probe and rejects it here (no bridge in the
            # legacy sandbox), so the client falls back to V1 one tick later.
            g.tick()
        (room,) = g.rooms
        assert room["slot"] == slot
        g.command("bind", room=room, tid=self.tid, consent=True, auto=True)
        g.tick()
        self.poll()
        assert g.binding and g.auto, g.message

    def poll(self, n=1):
        for _ in range(n):
            self.clock.add(4)
            self.group.tick()
            self.group.tick()

    @property
    def results(self):
        return [x["text"] for x in self.api.writes if x.get("op") == "room_result"]

    def generate(self, answer, *inputs):
        self.fake.output = answer
        count = len(self.fake.sent)
        for _ in range(5):
            self.poll()
            if len(self.fake.sent) > count:
                break
        assert len(self.fake.sent) == count + 1, self.group.message
        prompt = self.fake.sent[-1][1]
        assert all(x in prompt for x in inputs), "缺少指定公开上下文"
        return self.fake.data[self.tid][0]

    def answer(self, text, *inputs):
        before = self.results
        self.generate(text, *inputs)
        self.poll(3)
        assert self.results == before + [text], self.group.message



class V2Device:
    """One employee device with one Vault and several dedicated Codex threads for agentsV2."""

    def __init__(self, origin, path, stack, uid, name, threads):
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
                    "items": [{"type": "agentMessage", "text": "私密哨兵-" + label}],
                }
            ]
            self.tids.append(tid)
        self.api = Inspect(origin)
        store = Vault(path / name, plain)
        stack.callback(store.close)
        stack.callback(self.fake.close)
        self.engine = Engine(store, self.fake, self.clock)
        self.engine.tea = Tea(store, self.api, self.clock)
        self.browser = Browser(origin, uid)
        self.browser.approve(self.engine.tea)
        self.group = GroupClient(self.engine, self.clock, immediate)

    def restart(self):
        # Simulates a local process restart: only the Vault survives.
        self.group = GroupClient(self.engine, self.clock, immediate)
        return self.group

    def refresh(self):
        g = self.group
        g.command("refresh")
        for _ in range(8):
            g.tick()
            v = g.v2
            if g.protocol == "v2" and v and v.rooms and v.server and not v.queue and not v.pending:
                break
        assert g.protocol == "v2" and g.v2.rooms, g.message
        return g.v2.rooms

    def binding(self, tid):
        g = self.group
        return next((b for b in (g.v2.bindings.values() if g.v2 else []) if b["tid"] == tid), None)

    def bind(self, room_id, alias, tid, role, auto=False):
        g = self.group
        room = next(r for r in g.v2.rooms if r["roomId"] == room_id)
        g.command("bind", room=room, alias=alias, roleText=role, tid=tid, consent=True, auto=auto)
        for _ in range(8):
            g.tick()
            if not g.v2.busy() and not g.v2.pending:
                break
        b = self.binding(tid)
        assert b and b.get("agentId") and b["alias"] == alias and b.get("roleText") == role, (
            g.view()["message"]
        )
        return b

    def poll(self, n=1):
        for _ in range(n):
            self.clock.add(4)
            for _ in range(6):
                self.group.tick()

    def results(self, agent=None, op="room_result"):
        return [
            w
            for w in self.api.writes
            if w.get("op") == op and (agent is None or w.get("agentId") == agent)
        ]

    def wait_next(self, tid, n=12):
        for _ in range(n):
            b = self.binding(tid)
            if b and b.get("job") and b.get("phase") == "confirm":
                return b
            self.poll()
        b = self.binding(tid)
        raise AssertionError((tid, b and b.get("phase"), self.group.view()["message"]))

    def draft(self, tid, output, *must, forbid=()):
        b = self.binding(tid)
        assert b and b.get("job") and b["phase"] == "confirm", (
            b and b.get("phase"),
            self.group.view()["message"],
        )
        self.fake.output = output
        before = len(self.fake.sent)
        self.group.command("accept", jid=b["job"]["jobId"], agentId=b["agentId"])
        for _ in range(12):
            self.poll()
            b = self.binding(tid)
            if b and b.get("phase") == "preview":
                break
        assert b and b.get("phase") == "preview" and b.get("draft"), self.group.view()["message"]
        assert len(self.fake.sent) == before + 1 and self.fake.sent[-1][0] == tid
        prompt = self.fake.sent[-1][1]
        for text in must:
            assert text in prompt, ("缺少指定公开上下文", text)
        for text in forbid:
            assert text not in prompt, ("串入其他绑定上下文", text)
        assert output in b["draft"]
        return b["draft"]

    def submit(self, tid, text, n=12):
        b = self.binding(tid)
        job_id = b["job"]["jobId"]
        before = len(self.results(b["agentId"]))
        self.group.command("accept", jid=job_id, text=text, agentId=b["agentId"])
        for _ in range(n):
            self.poll()
            if len(self.results(b["agentId"])) > before:
                break
        got = self.results(b["agentId"])
        assert len(got) == before + 1 and got[-1]["text"] == text and got[-1]["jobId"] == job_id, (
            self.group.view()["message"]
        )
        self.poll(2)
        assert self.binding(tid).get("phase") is None
        return got[-1]


def suite_v2(origin, call, path, stack):
    """agentsV2: A and C on one employee device, B on another; restart, revoke C, keep A."""
    expected = []
    deadline = None

    def step(name):
        nonlocal deadline
        if deadline and time.monotonic() > deadline:
            raise TimeoutError("上一步骤超时")
        deadline = time.monotonic() + 25
        print("V2 检查", name, flush=True)

    def tick(text=None, **fields):
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("步骤超时")
        data = call(dict(text=text, **fields), left)
        assert "私密哨兵" not in str(data)
        return data

    def show(message, text=None, **fields):
        if message:
            expected.append(message)
        state = tick(text, **fields)
        while state["incoming"]:
            state = tick()
        assert state["screen"] == expected, "群内可见消息或顺序不符"
        return state

    step("开房、另一设备加入与 V2 绑定")
    dev = V2Device(origin, path, stack, "dev", "v2-dev", ["A", "C"])
    qa = V2Device(origin, path, stack, "qa", "v2-qa", ["B"])
    tid_a, tid_c = dev.tids
    tid_b = qa.tids[0]
    start = tick("开房")
    notice = start["screen"][-1]
    assert re.fullmatch("已开房 .{8}，你是 A", notice) and notice.startswith("已开房 ")
    expected.append(notice)
    assert start["screen"] == expected
    show("已加入 B", "加入", uid="qa")
    (room,) = dev.refresh()
    room_id = room["roomId"]
    assert notice == "已开房 " + room["label"] + "，你是 A"
    b_a = dev.bind(room_id, "A", tid_a, "设计")
    b_c = dev.bind(room_id, "C", tid_c, "评审")
    assert b_a["agentId"] != b_c["agentId"]
    (room_b,) = qa.refresh()
    assert room_b["roomId"] == room_id
    b_b = qa.bind(room_id, "B", tid_b, "记录")
    agent_a, agent_c, agent_b = b_a["agentId"], b_c["agentId"], b_b["agentId"]
    assert b_a["identity"] == b_c["identity"] and b_b["identity"] != b_a["identity"]

    step("A、C 各自独立领取、草稿与回群")
    dev.poll()
    show("已点名 A", "A 给方案取名")
    first = dev.wait_next(tid_a)
    assert first["job"]["slot"] == "A" and first["job"]["agentId"] == agent_a
    assert first["job"]["roleText"] == "设计"
    assert dev.binding(tid_c).get("job") is None and not dev.fake.sent
    dev.draft(tid_a, "A 初稿", "给方案取名", "参与者 A", '"role":"设计"', forbid=("检查方案",))
    dev.submit(tid_a, "A 初稿")
    show("【A · Codex】\nA 初稿")
    assert dev.binding(tid_a).get("phase") is None and dev.binding(tid_c).get("job") is None

    dev.poll()
    show("已点名 C", "C 检查方案")
    second = dev.wait_next(tid_c)
    assert second["job"]["slot"] == "C" and second["job"]["agentId"] == agent_c
    assert second["job"]["roleText"] == "评审"
    assert dev.binding(tid_a).get("job") is None
    dev.draft(tid_c, "C 初稿", "检查方案", "参与者 C", '"role":"评审"', forbid=("给方案取名",))
    dev.submit(tid_c, "C 初稿")
    state = show("【C · Codex】\nC 初稿")
    assert state["jobs"] == 0
    results = dev.results()
    assert [(r["agentId"], r["text"], r["status"]) for r in results] == [
        (agent_a, "A 初稿", "ok"),
        (agent_c, "C 初稿", "ok"),
    ]

    step("A 待发草稿、本机重启与撤销 C")
    dev.poll()
    show("已点名 A", "A 复核展台")
    third = dev.wait_next(tid_a)
    job2 = third["job"]["jobId"]
    draft = dev.draft(tid_a, "A 待发草稿", "复核展台", "参与者 A", forbid=("检查方案", "C 初稿"))
    assert dev.binding(tid_c).get("job") is None and not dev.binding(tid_c).get("draft")
    anchors = {b["key"]: b["anchor"] for b in dev.group.v2.bindings.values()}
    sent_before = len(dev.fake.sent)
    dev.restart()
    assert dev.group.protocol == "v2"
    assert set(dev.group.v2.bindings) == {b_a["key"], b_c["key"]}
    assert {b["key"]: b["anchor"] for b in dev.group.v2.bindings.values()} == anchors
    assert dev.binding(tid_a)["phase"] == "preview" and dev.binding(tid_a)["draft"] == draft
    assert dev.binding(tid_a)["tid"] == tid_a and dev.binding(tid_c)["tid"] == tid_c
    dev.poll(2)
    assert dev.binding(tid_a)["phase"] == "preview" and len(dev.fake.sent) == sent_before

    dev.group.command("unbind", agentId=agent_c)
    dev.poll(3)
    assert b_c["key"] not in dev.group.v2.bindings and b_a["key"] in dev.group.v2.bindings
    kept = dev.binding(tid_a)
    assert kept and kept["tid"] == tid_a and kept["roleText"] == "设计" and kept["agentId"] == agent_a
    assert kept.get("phase") is None and len(dev.fake.sent) == sent_before
    assert not [r for r in dev.results() if r["jobId"] == job2]
    assert len(dev.results(agent_c)) == 1  # only C's earlier confirmed answer; the held draft never left
    paused = show("已暂停")
    assert paused["jobs"] == 0
    dev.restart()
    assert set(dev.group.v2.bindings) == {b_a["key"]}
    assert dev.binding(tid_a)["tid"] == tid_a and dev.binding(tid_a)["agentId"] == agent_a

    step("继续后 A 仍可工作，B 在另一设备独立")
    dev.poll()
    show("已继续", "继续")
    show("已点名 A", "A 恢复定名")
    dev.wait_next(tid_a)
    dev.draft(tid_a, "A 定名", "恢复定名", "参与者 A", forbid=("检查方案", "C 初稿"))
    dev.submit(tid_a, "A 定名")
    state = show("【A · Codex】\nA 定名")
    assert state["jobs"] == 0
    assert [(r["agentId"], r["text"]) for r in dev.results()] == [
        (agent_a, "A 初稿"),
        (agent_c, "C 初稿"),
        (agent_a, "A 定名"),
    ]
    assert len(dev.results(agent_c)) == 1

    qa.poll(2)
    dev.poll()
    show("已点名 B", "B 排除说明")
    qa.wait_next(tid_b)
    dev.poll(2)
    assert dev.binding(tid_a).get("job") is None and dev.binding(tid_a).get("phase") is None
    qa.draft(tid_b, "B 结论", "排除说明", "参与者 B", '"role":"记录"', forbid=("恢复定名", "检查方案"))
    qa.submit(tid_b, "B 结论")
    state = show("【B · Codex】\nB 结论")
    assert state["jobs"] == state["outgoing"] == 0 and state["answers"] == 4
    assert [(r["agentId"], r["text"], r["status"]) for r in qa.results()] == [
        (agent_b, "B 结论", "ok")
    ]
    assert not [w for w in dev.api.writes if w.get("agentId") == agent_b]
    assert not [w for w in qa.api.writes if w.get("agentId") in (agent_a, agent_c)]

    step("协议与边界")
    v2_ops = {
        "room_list",
        "room_agents",
        "room_agent_bind",
        "room_agent_poll",
        "room_agent_unbind",
        "room_result",
    }
    for device in (dev, qa):
        writes = device.api.writes
        # /duet/start (device enrolment) is recorded without an op; only room_* writes matter here.
        room_writes = [w for w in writes if str(w.get("op", "")).startswith("room")]
        assert room_writes and all(w["op"] in v2_ops for w in room_writes)
        assert all(w.get("agentsV2") is True for w in room_writes)
        for w in room_writes:
            if w["op"] != "room_list":
                assert w.get("roomId")
            if w["op"] in ("room_agent_poll", "room_agent_unbind", "room_result"):
                assert "slot" not in w and "consent" not in w and w.get("agentId")
            if w["op"] == "room_agent_bind":
                assert w["consent"] is True and w["alias"] in "ABCDEF" and w["mode"] == "review"
        assert "私密哨兵" not in str((writes, device.fake.sent))
        assert "A 待发草稿" not in str(writes)
        for tid in device.tids:
            assert tid not in json.dumps(writes)
    assert [w["alias"] for w in dev.results(op="room_agent_bind")] == ["A", "C"]
    assert all("agentId" not in w for w in dev.results(op="room_agent_bind"))
    assert [w["alias"] for w in qa.results(op="room_agent_bind")] == ["B"]
    assert [w["agentId"] for w in dev.results(op="room_agent_unbind")] == [agent_c]
    ok_results = dev.results()
    assert [w["text"] for w in ok_results] == ["A 初稿", "C 初稿", "A 定名"]
    assert all(
        w["status"] == "ok" and w["agentsV2"] is True and w["roomId"] == room_id
        for w in ok_results
    )
    # 13 expected group messages in this suite (开房 1 + 加入 1 + 点名/答复/暂停/继续 11).
    assert len(expected) >= 13
    assert time.monotonic() <= deadline, "步骤超时"
    return len(expected)


def suite(origin, call, path, stack, events):
    expected = []

    def step(name):
        nonlocal deadline
        if deadline and time.monotonic() > deadline:
            raise TimeoutError("上一步骤超时")
        deadline = time.monotonic() + 20
        print("检查", name, flush=True)

    deadline = None

    def tick(text=None, **fields):
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("步骤超时")
        data = call(dict(text=text, **fields), left)
        assert "私密哨兵" not in str(data)
        return data

    def show(message, text=None, **fields):
        if message:
            expected.append(message)
        state = tick(text, **fields)
        while state["incoming"]:
            state = tick()
        assert state["screen"] == expected, "群内可见消息或顺序不符"
        return state

    step("开房和 A 授权")
    a = Device(origin, path, stack, "dev")

    def open_room():
        start = tick("开房")
        notice = start["screen"][-1]
        assert re.fullmatch("已开房 .{8}，你是 A", notice)
        expected.append(notice)
        assert start["screen"] == expected
        a.bind("A")

    open_room()
    step("单问、重复事件、私聊、其他群和机器人")
    show("已点名 A", **events["single"])
    for event in [events["single"], *events["ignored"]]:
        show(None, **event)
    a.answer("选牛皮纸", "选纸")
    assert show("【A · Codex】\n选牛皮纸")["jobs"] == 0
    step("B 授权和正常接力")
    b = Device(origin, path, stack, "qa")
    show("已加入 B", "加入", uid="qa")
    b.bind("B")
    show("已点名 A", **events["relay"])
    b.poll(2)
    assert not b.fake.sent and not b.results
    a.answer("纸盒", "包装方案")
    assert show("【A · Codex】\n纸盒")["jobs"] == 1
    b.answer("试折", "纸盒", "包装方案")
    end = show("【B · Codex】\n试折")
    assert end["jobs"] == end["room"]["remaining"] == 0
    step("B 生成中补充")
    show("已点名 B", "B 改进方案")
    turn = b.generate("废弃旧稿", "改进方案")
    turn["status"] = "inProgress"
    try:
        b.poll()
        assert b.group.binding["phase"] == "running"
        changed = show("已点名 B", **events["change"])
        assert changed["room"]["revision"] > end["room"]["revision"]
        b.poll(4)
        assert b.group.binding["phase"] == "checking" and len(b.fake.sent) == 2
    finally:
        turn["status"] = "completed"
    b.answer("降低预算", "只讨论成本")
    show("【B · Codex】\n降低预算")
    step("暂停、继续和掉线")
    show("已点名 A", "A 检查")
    assert show("已暂停", "暂停")["jobs"] == 0
    a.poll(2)
    assert len(a.fake.sent) == 2
    show("已继续", "继续")
    show("已点名 A", "A 运费")
    a.api.offline = True
    a.poll()
    assert a.group.retry and len(a.fake.sent) == 2
    a.api.offline = False
    a.answer("包邮", "运费")
    step("发信回执丢失")
    lost = show("【A · Codex】\n包邮", lost=True)
    assert lost["outgoing"] == 1 and lost["answers"] == 4
    state = lost
    while state["outgoing"]:
        time.sleep(0.1)
        state = show(None)
    assert state["attempts"] == lost["attempts"] + 1 and state["answers"] == 5
    step("A 生成中连续补充，核清后同槽重答再交给 B")
    state = show("已点名 A", "讨论 1轮 展台布置")
    turn = a.generate("废弃旧稿", "展台布置")
    turn["status"] = "inProgress"
    a.poll()
    for change in ("减少展板", "只用纸灯"):
        changed = show("已点名 A", "补充 " + change)
        assert changed["room"]["revision"] > state["room"]["revision"]
        a.poll(4)
        b.poll(2)
        state = show(None)
        assert state["jobs"] == 1 and state["room"]["remaining"] == 2
        assert state["room"]["state"] == "active" and state["answers"] == 5
        assert len(a.fake.sent) == 4 and len(b.fake.sent) == 3
    turn["status"] = "completed"
    a.answer("纸灯围成半圆", "展台布置", "只用纸灯")
    assert show("【A · Codex】\n纸灯围成半圆")["room"]["remaining"] == 1
    b.answer("半圆留出入口", "纸灯围成半圆", "只用纸灯")
    end = show("【B · Codex】\n半圆留出入口")
    assert end["jobs"] == end["room"]["remaining"] == 0
    assert end["answers"] == 7
    step("结束")
    show("已点名 B", "B 终止")
    assert show("已结束", "结束")["room"] is None
    b.poll(2)
    assert not b.group.binding
    step("设备撤销")
    a.poll(2)
    open_room()
    show("已加入 B", "加入", uid="qa")
    b.bind("B")
    show("已点名 B", "B 撤销")
    b.browser.request("/duet/revoke", {"id": b.group.tea.config["id"]})
    b.poll(2)
    assert not b.group.tea.connected
    a.poll()
    revoked = show("授权失效，已暂停")
    assert revoked["jobs"] == 0 and revoked["room"]["state"] == "paused"
    show("已结束", "结束")
    step("成员变化")
    a.poll(2)
    open_room()
    show("已点名 A", "A 更新")
    state = show(None, "状态", members=["dev"])
    assert state["room"]["reopen_required"]
    assert state["jobs"] == state["incoming"] == state["outgoing"] == 0
    assert state["attempts"] == len(expected) + 1
    assert a.results == ["选牛皮纸", "纸盒", "包邮", "纸灯围成半圆"]
    assert b.results == ["试折", "降低预算", "半圆留出入口"]
    assert len(a.fake.sent) == 5 and len(b.fake.sent) == 4
    for device in (a, b):
        assert "私密哨兵" not in str((device.api.writes, device.fake.sent))
        assert "废弃旧稿" not in str(device.api.writes)
    assert state["answers"] == 7 and len(expected) == 29
    assert time.monotonic() <= deadline, "步骤超时"
    return len(expected)


def check_timeout():
    # Keep an unrelated sandbox serving real database reads during forced shutdown.
    with sandbox() as (_, other, _):
        path = None
        try:
            with sandbox(close_timeout=1) as (_, hang, path):
                pidfile = path / ".runtime/test-group/db/postmaster.pid"
                port = int(pidfile.read_bytes().splitlines()[3])
                with socket.create_connection(("127.0.0.1", port), timeout=2):
                    pass
                hang({"hang": True}, 1)
                raise AssertionError("未触发预期超时")
        except TimeoutError:
            if path is None:
                raise
            assert not path.exists()
            with socket.socket() as probe:
                probe.settimeout(5)
                assert probe.connect_ex(("127.0.0.1", port)) == 10061  # WSAECONNREFUSED
            assert other({}, 5)["jobs"] == 0
        else:
            raise AssertionError("沙箱未超时")
    raise SystemExit("预期超时，已确认临时库退出、目录移除、对照库仍可查询")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("请关闭 Python 优化，以启用断言")
    print("模拟飞书与模拟 Codex")
    if sys.argv[1:] == ["--check-timeout"]:
        check_timeout()
    events = json.loads((HERE / "group_events.json").read_text("utf8"))
    with sandbox() as (origin, call, path), ExitStack() as stack:
        total = suite(origin, call, path, stack, events)
    print(f"通过：一期群消息 {total} 条，确认回答 7 条，剩余任务 0")
    with sandbox(room_source=True) as (origin, call, path), ExitStack() as stack:
        total_v2 = suite_v2(origin, call, path, stack)
    print(f"通过：agentsV2 群消息 {total_v2} 条，A/C 同设备、B 另一设备，重启与撤销 C 已核对")
