"""Only the installed Codex CLI talks to Codex. No UI automation, no app database writes."""

from __future__ import annotations

import json
import os
import queue
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

from . import VERSION
from .common import Offline, Problem, check, valid_id


def find_exe():
    if os.name == "nt":
        for folder in [
            Path(os.environ.get("LOCALAPPDATA", "")) / "Programs/OpenAI/Codex/bin",
            Path(os.environ.get("ProgramFiles", "")) / "OpenAI/Codex/bin",
        ]:
            candidate = folder / "codex.exe"
            if candidate.is_absolute() and candidate.is_file():
                return str(candidate)
    exe = shutil.which("codex.exe" if os.name == "nt" else "codex")
    check(
        exe and Path(exe).is_absolute() and Path(exe).is_file(),
        "未找到 Codex CLI，请安装或更新 Codex 桌面端并登录",
    )
    return exe


def options():
    clean = {
        k: v
        for k, v in os.environ.items()
        if not re.search(
            r"API_?KEY|TOKEN|SECRET|^CODEBUDDY|^WORKBUDDY|^ANTHROPIC|^OPENAI_|^AZURE_OPENAI|^GENIE_|^CLAUDE_|^NODE_OPTIONS|^CODEX_THREAD_ID|^CODEX_INTERNAL_|^PYTHONPATH",
            k,
            re.IGNORECASE,
        )
    }
    clean["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    return {
        "cwd": Path.home(),
        "env": clean,
        "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0),
        "encoding": "utf-8",
        "errors": "strict",
        "stdout": subprocess.PIPE,
        "stderr": subprocess.DEVNULL,
    }


def execute(args, timeout=10):
    return subprocess.run(
        [find_exe(), *args], stdin=subprocess.DEVNULL, timeout=timeout, check=False, **options()
    )


def input_text(turn):
    users = [i for i in turn.get("items", []) if i.get("type") == "userMessage"]
    if len(users) != 1 or len(users[0].get("content", [])) != 1:
        return None
    v = users[0]["content"][0]
    return v.get("text") if v.get("type") == "text" else None


def desktop_thread(t):
    return (
        valid_id(t.get("id"))
        and t.get("originator") == "Codex Desktop"
        and not t.get("forkedFromId")
        and not t.get("parentThreadId")
        and not t.get("ephemeral")
        and not t.get("agentRole")
        and not t.get("agentNickname")
        and t.get("path")
        and not re.search(r"[/\\]archived_sessions[/\\]", str(t.get("path")), re.IGNORECASE)
    )


def label(t):
    return " ".join(str(t.get("name") or "未命名会话").split())[:76]


class AppServer:
    def __init__(self):
        self.p = None
        self.seq = 0
        self.last = 0

    def close(self):
        p, self.p = self.p, None
        if p is None:
            return
        try:
            p.stdin.close()
        except (OSError, ValueError):
            pass
        try:
            p.wait(timeout=1.5)
        except subprocess.TimeoutExpired:
            p.terminate()
            try:
                p.wait(2)
            except subprocess.TimeoutExpired:
                p.kill()
        self.thread.join(timeout=1)
        if p.poll() is not None and not self.thread.is_alive():
            p.stdout.close()

    @staticmethod
    def read_pipe(p, q):
        try:
            for line in p.stdout:
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if "id" in obj:
                    q.put(obj)
        except (UnicodeError, OSError, ValueError):
            pass
        finally:
            q.put(None)

    def open(self):
        self.close()
        self.p = subprocess.Popen(
            [find_exe(), "app-server", "--stdio"], stdin=subprocess.PIPE, **options()
        )
        self.q = queue.Queue()
        self.thread = threading.Thread(target=self.read_pipe, args=(self.p, self.q), daemon=True)
        self.thread.start()
        self.request(
            "initialize",
            {"clientInfo": {"name": "xinghuan_duet", "title": "星环对话", "version": VERSION}},
        )
        self.write({"method": "initialized", "params": {}})

    def write(self, body):
        self.p.stdin.write(json.dumps(body, ensure_ascii=False) + "\n")
        self.p.stdin.flush()

    def request(self, method, params):
        self.seq += 1
        self.write({"id": self.seq, "method": method, "params": params})
        end = time.monotonic() + 12
        while time.monotonic() < end:
            item = self.q.get(timeout=max(0.01, end - time.monotonic()))
            if item is None:
                raise OSError()
            if "method" in item:
                self.write({"id": item["id"], "error": {"code": -32601, "message": "Read-only client"}})
            elif item.get("id") == self.seq:
                if "result" not in item:
                    if item.get("error", {}).get("code") in (-32601, -32602):
                        raise Problem("本机 Codex 不支持此读取接口，请更新后重试")
                    raise Offline("Codex 暂时不能读取会话")
                self.last = time.monotonic()
                return item["result"]
        raise TimeoutError()

    def read(self, method, params):
        try:
            if not self.p or self.p.poll() is not None:
                self.open()
            return self.request(method, params)
        except (queue.Empty, OSError, ValueError, Offline, subprocess.SubprocessError) as exc:
            self.close()
            raise Offline("读取 Codex 时断开，正重新连接") from exc


class Codex:
    def __init__(self):
        self.api = AppServer()

    def close(self):
        self.api.close()

    def idle(self):
        if self.api.p and time.monotonic() - self.api.last > 35:
            self.close()

    def _list(self, **kwargs):
        params = {
            "archived": False,
            "currentAccountOnly": True,
            "useStateDbOnly": True,
            "sortKey": "updated_at",
            "limit": 50,
        }
        return self.api.read("thread/list", {**params, **kwargs})

    def threads(self, search="", cursor=None):
        search = search.strip()
        extra = {"cursor": cursor}
        if valid_id(search):
            extra["includedThreadIds"] = [search]
        elif search:
            extra["searchTerm"] = search
        resp = self._list(**extra)
        return {
            "rows": [
                {"id": t["id"], "title": label(t), "updated": t.get("updatedAt", 0)}
                for t in resp["data"]
                if desktop_thread(t)
            ],
            "cursor": resp.get("nextCursor"),
        }

    def diagnose(self):
        try:
            a = execute(["--version"])
            q = execute(["queue", "--help"])
        except (OSError, subprocess.SubprocessError) as exc:
            raise Offline("Codex 命令无法运行，请检查安装") from exc
        check(
            a.returncode == q.returncode == 0 and "--thread" in q.stdout and "--message" in q.stdout,
            "请更新 Codex，缺少队列能力",
        )
        self._list(limit=1)
        return a.stdout.strip()[:48]

    def snapshot(self, tid):
        check(valid_id(tid), "会话编号无效")
        matches = [t for t in self._list(includedThreadIds=[tid])["data"] if t.get("id") == tid]
        check(
            len(matches) == 1 and desktop_thread(matches[0]),
            "会话不可用、已归档、已分叉或不属于当前账号",
        )
        t = self.api.read("thread/read", {"threadId": tid, "includeTurns": False})["thread"]
        check(t["id"] == tid and desktop_thread(t), "原会话标识发生变化")
        turns = self.api.read(
            "thread/turns/list",
            {"threadId": tid, "limit": 3, "sortDirection": "desc", "itemsView": "full"},
        )["data"]
        check(turns and all(valid_id(v.get("id")) for v in turns), "请选择至少已完成过一次回复的会话")
        return label(t), turns

    def send(self, tid, text):
        check(valid_id(tid) and text.startswith("【星环对话 ") and len(text) < 6000, "投递参数无效")
        try:
            resp = execute(["queue", "--thread", tid, "--message", text], timeout=18)
        except (OSError, subprocess.SubprocessError, UnicodeError):
            return ""
        m = re.search(r"Queued message ([0-9a-f-]{36})", resp.stdout)
        return m.group(1) if m and resp.returncode == 0 else ""
