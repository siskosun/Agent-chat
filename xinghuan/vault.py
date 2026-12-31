"""Atomic per-room state. The Windows build never writes unprotected payloads."""

import ctypes as ct
import hashlib
import json
import os
import sqlite3
from contextlib import contextmanager
from ctypes import wintypes as w
from pathlib import Path

from .common import Problem, Room, check, pack


def default_home():
    return (
        (Path(os.environ["LOCALAPPDATA"]) / "XinghuanDuet")
        if os.name == "nt"
        else Path.home() / ".local/share/xinghuan-duet"
    )


class Blob(ct.Structure):
    _fields_ = [("size", w.DWORD), ("data", ct.c_void_p)]


def protect(data, unseal=False):
    if os.name != "nt":
        raise Problem("桌面数据保护需要 Windows 当前用户")
    lib = ct.WinDLL("crypt32", use_last_error=True)
    free = ct.WinDLL("kernel32").LocalFree
    free.argtypes = [ct.c_void_p]
    free.restype = ct.c_void_p
    fn = lib.CryptUnprotectData if unseal else lib.CryptProtectData
    fn.argtypes = [
        ct.POINTER(Blob),
        ct.c_void_p,
        ct.c_void_p,
        ct.c_void_p,
        ct.c_void_p,
        w.DWORD,
        ct.POINTER(Blob),
    ]
    fn.restype = w.BOOL
    raw = ct.create_string_buffer(data)
    inp = Blob(len(data), ct.cast(raw, ct.c_void_p))
    out = Blob()
    check(
        fn(ct.byref(inp), None, None, None, None, 1, ct.byref(out)),
        "Windows 用户数据保护失败，请用创建记录的账户打开",
    )
    try:
        return ct.string_at(out.data, out.size)
    finally:
        free(out.data)


class Vault:
    def __init__(self, home, codec=protect):
        home = Path(home)
        home.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.codec = codec
        self.db = sqlite3.connect(home / "rooms.sqlite3", timeout=4)
        self.db.execute("PRAGMA secure_delete=ON")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS rooms(id TEXT PRIMARY KEY,version INTEGER NOT NULL,payload BLOB NOT NULL)"
        )
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS group_turns(id BLOB PRIMARY KEY, payload BLOB NOT NULL)"
        )

    @contextmanager
    def group_write(self):
        """Serialize the read/check/write of a group intent across Vault connections."""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            yield

    def group_state(self, kind, key, value=None):
        """Only a lookup digest is cleartext. Seal the index target with the value."""
        identity = [kind, key]
        index = hashlib.sha256(pack(identity)).digest()
        if value is not None:
            check(self.db.in_transaction, "群任务状态需在事务内保存")
            data = self.codec(pack({"id": identity, "value": value}))
            self.db.execute("INSERT OR REPLACE INTO group_turns VALUES (?,?)", (index, data))
            return
        row = self.db.execute("SELECT payload FROM group_turns WHERE id=?", (index,)).fetchone()
        if row is None:
            return None
        record = json.loads(self.codec(row[0], True))
        check(record["id"] == identity, "群任务记录不一致")
        return record["value"]

    def group_drop(self, kind, key):
        """Delete one sealed group record by its lookup digest inside a transaction."""
        index = hashlib.sha256(pack([kind, key])).digest()
        check(self.db.in_transaction, "群任务状态需在事务内保存")
        self.db.execute("DELETE FROM group_turns WHERE id=?", (index,))

    def put(self, r):
        payload = self.codec(pack(r.plain()))
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO rooms VALUES (?,1,?)", (r.id, payload))

    def all(self):
        rooms = {}
        for rid, v, data in self.db.execute("SELECT id,version,payload FROM rooms"):
            check(v == 1, "记录版本不兼容，请升级星环对话")
            r = Room(**json.loads(self.codec(data, True)))
            check(r.id == rid, "对话记录不一致")
            rooms[r.id] = r
        return rooms

    def remove(self, rid):
        with self.db:
            self.db.execute("DELETE FROM rooms WHERE id=?", (rid,))

    def connection(self, value=None):
        """One optional local address. Never persist a key, invitation or thread binding."""
        if value is not None:
            check(type(value) is dict, "连接位置无效")
            if value:
                check(set(value) == {"mode", "location"}, "只允许保存连接位置")
                mode, location = value["mode"], value["location"]
                check(type(location) is str and 0 < len(location) <= 1000, "请先填写连接位置")
                if mode == "server":
                    from .mail import origin

                    origin(location)
                else:
                    check(mode == "folder" and Path(location).is_absolute(), "请先选择完整的共享目录")
            with self.db:
                self.db.execute(
                    "CREATE TABLE IF NOT EXISTS favorite (id INTEGER PRIMARY KEY, data BLOB NOT NULL)"
                )
                self.db.execute("DELETE FROM favorite")
                if value:
                    self.db.execute("INSERT INTO favorite VALUES (1, ?)", (self.codec(pack(value)),))
            return value
        if not self.db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='favorite'"
        ).fetchone():
            return {}
        row = self.db.execute("SELECT data FROM favorite WHERE id=1").fetchone()
        return json.loads(self.codec(row[0], True)) if row else {}

    def device(self, value=None):
        """Only this Windows user can open the per-installation private key and bearer."""
        with self.db:
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS tea_device (id INTEGER PRIMARY KEY, data BLOB NOT NULL)"
            )
            if value is not None:
                self.db.execute("DELETE FROM tea_device")
                if value:
                    self.db.execute("INSERT INTO tea_device VALUES (1,?)", (self.codec(pack(value)),))
                return value
            row = self.db.execute("SELECT data FROM tea_device WHERE id=1").fetchone()
            return json.loads(self.codec(row[0], True)) if row else {}

    def close(self):
        self.db.close()
