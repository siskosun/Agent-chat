"""A single background writer. The UI thread never waits for Codex or the network."""

from __future__ import annotations

import queue
import threading
import time
import traceback
from pathlib import Path

from PySide6.QtCore import QObject, Signal, Slot

from .codex import Codex
from .common import Problem
from .core import Engine
from .group_client import GroupClient, reserved
from .vault import Vault
from .wire import encode_invite, preview


def concise_error(exc):
    if isinstance(exc, Problem):
        return str(exc)
    if isinstance(exc, OSError):
        return "无法访问本地文件，请检查磁盘和目录权限"
    return "操作未完成，请查看诊断并核对原会话"


def safe_log(home, exc):
    # Neither exception bodies nor locals are safe to log.
    try:
        path = Path(home) / "diagnostic.log"
        if path.exists() and path.stat().st_size > 128000:
            path.unlink()
        stack = traceback.extract_tb(exc.__traceback__)[-5:]
        with path.open("a", encoding="utf8") as f:
            f.write(
                time.strftime("%F %T ")
                + type(exc).__name__
                + " "
                + ",".join(Path(a.filename).name + "#" + str(a.lineno) for a in stack)
                + "\n"
            )
    except OSError:
        pass


class Service(QObject):
    reply = Signal(str, object, str)
    updated = Signal(object)
    tea_changed = Signal(object)
    group_changed = Signal(object)
    fatal = Signal(str)
    closed = Signal()

    def __init__(self, home, client=None, tea_api=None):
        super().__init__()
        self.home = home
        self.jobs = queue.Queue()
        self.subscribers = {}
        self.seq = 0
        self.client = client or Codex()
        self.tea_api = tea_api
        self.last_tea = None
        self.group = self.last_group = None
        self.group_stop = threading.Event()
        self.stopping = threading.Event()
        self.interrupt = set()
        self.worker = threading.Thread(target=self._run, name="duet-worker", daemon=True)
        self.reply.connect(self._receive)
        self.cache = {}
        self.initial = True

    def start(self):
        self.worker.start()

    def close(self):
        self.stopping.set()
        self.jobs.put(None)

    def ask(self, cmd, callback=None, **args):
        if self.stopping.is_set():
            return
        self.seq += 1
        key = str(self.seq)
        if callback is not None:
            self.subscribers[key] = callback
        if cmd == "action" and args["op"] in ("pause", "stop"):
            self.interrupt.add(args["rid"])
        if cmd in ("group_unbind", "tea_revoke"):
            self.group_stop.set()
        self.jobs.put((key, cmd, args))

    @Slot(str, object, str)
    def _receive(self, key, result, error):
        cb = self.subscribers.pop(key, None)
        if cb is not None:
            try:
                cb(result, error)
            except RuntimeError as exc:
                if "deleted" not in str(exc):
                    raise

    def dispatch(self, cmd, args):
        e = self.engine
        if cmd.startswith("group_"):
            return self.group.command(cmd[6:], **args)
        if cmd.startswith("tea_"):
            tea = e.tea
            if cmd == "tea_host":
                return tea.host(e, **args)
            if cmd == "tea_accept":
                return tea.accept(e, **args)
            if cmd == "tea_revoke":
                self.group.unbind_all()
                self.group.home_revoke()
                tea.revoke()
                for room in list(e.rooms.values()):
                    if room.wire.get("mode") == "tea":
                        room.cancel_pending = False
                        e.finish(room, "stopped", "已断开星环茶室")
                return
            if cmd == "tea_sync":
                result = tea.sync()
                # A fresh device login lets the read-only home poll start right away.
                self.group.wake()
                return result
            if cmd in ("tea_decline", "tea_link", "tea_roster"):
                return getattr(tea, cmd[4:])(**args)
            raise Problem("未知茶室操作")
        if cmd == "connection":
            return e.store.connection(**args)
        if cmd == "threads":
            data = self.client.threads(**args)
            occupied = {tid for r in e.rooms.values() if not r.terminal for tid in r.targets.values()}
            occupied.update(t["id"] for t in data["rows"] if reserved(e.store, t["id"], self.client))
            return {
                **data,
                "rows": [t for t in data["rows"] if t["id"] not in occupied],
                "excluded": sum(t["id"] in occupied for t in data["rows"]),
            }
        if cmd == "diagnose":
            return self.client.diagnose()
        if cmd == "preview":
            return preview(now=e.now(), **args)
        if cmd == "invite":
            return encode_invite(e.rooms[args["rid"]])
        if cmd == "binding":
            r = e.rooms[args["rid"]]
            return {side: {"title": r.labels[side], "id": tid} for side, tid in r.targets.items()}
        if cmd in ("local", "host", "guest"):
            return getattr(e, cmd)(**args)
        if cmd == "action":
            return e.action(**args)
        raise Problem("指令无效")

    def update(self):
        # Immutable UI snapshots, invalidated per room. Never copy old transcripts on idle ticks.
        rooms = self.engine.rooms
        if self.engine.tea:
            view = self.engine.tea.view()
            view["items"] = [x for x in view["items"] if x["id"] not in rooms]
            if view != self.last_tea:
                self.last_tea = view
                self.tea_changed.emit(view)
        if self.group:
            current = self.group.view()
            if current != self.last_group:
                self.last_group = current
                self.group_changed.emit(current)
        dirty = self.initial
        for rid in self.cache.keys() - rooms.keys():
            del self.cache[rid]
            dirty = True
        for rid, r in rooms.items():
            stamp = (self.engine.revisions.get(rid, 0), r.note, r.retry, r.paused, r.reason)
            if rid not in self.cache or self.cache[rid][0] != stamp:
                self.cache[rid] = (stamp, r.view())
                dirty = True
        if dirty:
            self.initial = False
            self.updated.emit(sorted((x[1] for x in self.cache.values()), key=lambda d: -d["created"]))

    def _run(self):
        store = None
        try:
            store = Vault(self.home)
            self.engine = Engine(
                store, self.client, blocked=lambda rid: self.stopping.is_set() or rid in self.interrupt
            )
            from .tea import Tea

            tea = self.engine.tea = Tea(store, self.tea_api)
            self.group = GroupClient(
                self.engine, stopped=lambda: self.stopping.is_set() or self.group_stop.is_set()
            )
            self.update()
            while not self.stopping.is_set():
                try:
                    active = any(not r.terminal or r.cancel_pending for r in self.engine.rooms.values())
                    active = active or self.group.active()
                    next_sync = tea.refresh_at - time.time() if tea.config else 10
                    job = self.jobs.get(timeout=max(0.02, min(next_sync, 0.19 if active else 10)))
                except queue.Empty:
                    job = None
                if self.stopping.is_set():
                    break
                if job:
                    key, cmd, args = job
                    result = None
                    error = ""
                    try:
                        result = self.dispatch(cmd, args)
                    except Exception as exc:
                        if self.engine.failstop:
                            raise
                        if not isinstance(exc, Problem):
                            safe_log(self.home, exc)
                        error = concise_error(exc)
                    finally:
                        if cmd in ("group_unbind", "tea_revoke"):
                            self.group_stop.clear()
                        if cmd == "action" and args["op"] in ("pause", "stop"):
                            self.interrupt.discard(args["rid"])
                    self.update()
                    self.reply.emit(key, result, error)
                for r in list(self.engine.rooms.values()):
                    if self.stopping.is_set() or not self.jobs.empty():
                        break
                    try:
                        self.engine.poll_room(r)
                    except Exception as exc:
                        if self.engine.failstop:
                            raise
                        safe_log(self.home, exc)
                        r.paused = True
                        r.reason = "遇到未识别的客户端状态，已暂停。请检查原会话"
                        self.engine.save(r, r.reason)
                    if self.engine.failstop:
                        raise Problem("本地存储异常，已停止投递")
                if (
                    tea.config
                    and tea.refresh_at <= time.time()
                    and not self.stopping.is_set()
                    and self.jobs.empty()
                ):
                    try:
                        tea.sync()
                    except (KeyError, TypeError, ValueError, RecursionError) as exc:
                        safe_log(self.home, exc)
                        tea.last_error = "茶室返回格式异常，请更新客户端"
                        tea.refresh_at = time.time() + 30
                self.group.tick()
                self.client.idle()
                self.update()
            for r in list(self.engine.rooms.values()):
                if not r.terminal and not r.paused:
                    self.engine.action(r.id, "pause")
        except Exception as exc:  # noqa: BLE001 - fail closed at the worker boundary
            safe_log(self.home, exc)
            self.fatal.emit(concise_error(exc) + "。投递已停止。")
        finally:
            self.client.close()
            if store:
                store.close()
            self.closed.emit()
