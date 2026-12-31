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
def sandbox(close_timeout=60):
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
            origin = call({"start": True}, 60)["origin"]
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
    print(f"通过：群消息 {total} 条，确认回答 7 条，剩余任务 0")
