"""Optional intranet mailbox. Runs separately; no Codex, GUI or client encryption key needed."""

import argparse
import contextlib
import hashlib
import hmac
import json
import os
import sqlite3
import threading
import time
from pathlib import Path

from .common import pack
from .mail import KEY_RX, MAX_BLOB, MAX_REQUEST, ROOM_RX, SLOT_RX, b64, raw


def digest(value):
    return hashlib.sha256(value.encode("ascii")).digest()


class Relay:
    def __init__(self, path, access, limit=500, clock=time.time):
        if not KEY_RX.fullmatch(access):
            raise ValueError("Invalid provisioning key")
        self.path = path
        self.access = access
        self.limit = limit
        self.clock = clock
        with self.connect() as db:
            db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS room (id TEXT PRIMARY KEY, credential BLOB NOT NULL, expires INTEGER NOT NULL);
            CREATE INDEX IF NOT EXISTS by_expiry ON room(expires);
            CREATE TABLE IF NOT EXISTS mail (room TEXT REFERENCES room(id) ON DELETE CASCADE,
              slot TEXT NOT NULL, body BLOB NOT NULL, PRIMARY KEY(room,slot));
            """)
        self.clean()

    @contextlib.contextmanager
    def connect(self):
        with contextlib.closing(sqlite3.connect(self.path, timeout=3)) as db:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA secure_delete=ON")
            with db:
                yield db

    def clean(self):
        with self.connect() as db:
            db.execute("DELETE FROM room WHERE expires<=?", (int(self.clock()),))

    def dispatch(self, key, obj):
        if not isinstance(obj, dict):
            return 400, {}
        op = obj.get("op")
        rid = obj.get("room")
        if type(rid) != str or not ROOM_RX.fullmatch(rid):
            return 400, {}
        if op not in ("open", "get", "put"):
            return 400, {}
        expected = {"op", "room"} | (
            {"ticket"} if op == "open" else {"slot", "data"} if op == "put" else {"slot"}
        )
        if set(obj) != expected:
            return 400, {}
        now = int(self.clock())
        with self.connect() as db:
            if op == "open":
                if not hmac.compare_digest(self.access, key):
                    return 403, {}
                ticket = obj["ticket"]
                if type(ticket) != str or not KEY_RX.fullmatch(ticket):
                    return 400, {}
                db.execute("BEGIN IMMEDIATE")
                db.execute("DELETE FROM room WHERE expires<=?", (now,))
                if db.execute("SELECT count(*) FROM room").fetchone()[0] >= self.limit:
                    return 503, {}
                inserted = db.execute(
                    "INSERT OR IGNORE INTO room VALUES(?,?,?)", (rid, digest(ticket), now + 86400)
                ).rowcount
                if not inserted:
                    return 409, {}
                return 200, {"ok": True}
            slot = obj["slot"]
            if not isinstance(slot, str) or not SLOT_RX.fullmatch(slot):
                return 400, {}
            if op == "put":
                db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT credential,expires FROM room WHERE id=?", (rid,)).fetchone()
            if not row or row[1] <= now:
                return 410, {}
            if not hmac.compare_digest(row[0], digest(key)):
                return 403, {}
            if op == "put":
                if type(obj["data"]) != str:
                    return 400, {}
                try:
                    body = raw(obj["data"])
                except ValueError:
                    return 400, {}
                if len(body) > MAX_BLOB or len(body) < 40:
                    return 413, {}
                db.execute("INSERT OR IGNORE INTO mail VALUES(?,?,?)", (rid, slot, body))
            item = db.execute("SELECT body FROM mail WHERE room=? AND slot=?", (rid, slot)).fetchone()
            return 200, {"ok": True, "data": b64(item[0]) if item else None}

    def __call__(self, env, start):
        status, body = 404, {}
        path = env.get("PATH_INFO")
        if path == "/health" and env["REQUEST_METHOD"] == "GET":
            status, body = 200, {"ok": True, "protocol": 1}
        elif path == "/v1/mail" and env["REQUEST_METHOD"] == "POST" and not env.get("QUERY_STRING"):
            token = env.get("HTTP_AUTHORIZATION", "")
            try:
                size = int(env.get("CONTENT_LENGTH") or "0")
                if not token.startswith("Bearer ") or not KEY_RX.fullmatch(token[7:]):
                    status = 401
                elif env.get("CONTENT_TYPE") != "application/json":
                    status = 415
                elif not 0 < size <= MAX_REQUEST:
                    status = 413
                else:
                    obj = json.loads(env["wsgi.input"].read(size))
                    status, body = self.dispatch(token[7:], obj)
            except (ValueError, TypeError, UnicodeError, RecursionError):
                status = 400
            except sqlite3.Error:
                status = 503
        from http import HTTPStatus

        data = pack(body)
        start(
            f"{status} {HTTPStatus(status).phrase}",
            [
                ("Content-Type", "application/json"),
                ("Content-Length", str(len(data))),
                ("Cache-Control", "no-store"),
                ("X-Content-Type-Options", "nosniff"),
            ],
        )
        return [data]


def main():
    import waitress

    parser = argparse.ArgumentParser(
        description="星环对话 · 内网密文中转。仅绑定回环，请在企业 HTTPS 网关后运行。"
    )
    parser.add_argument("command", choices=["init", "serve", "clean"])
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--port", type=int, default=8789)
    parser.add_argument("--limit", type=int, default=500)
    args = parser.parse_args()
    home = args.data.resolve()
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = home / "creator.key"
    if args.command == "init":
        if path.exists():
            parser.error("已有创建凭证，未覆盖")
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_EXCL | os.O_CREAT, 0o600), "w") as f:
            f.write(b64(os.urandom(32)))
        print("已初始化。仅向获准创建邀请的员工私下提供 creator.key。")
        return
    if not path.is_file():
        parser.error("请先运行 init")
    app = Relay(home / "mail.sqlite3", path.read_text().strip(), args.limit)
    if args.command == "clean":
        app.clean()
        print("已清理到期房间")
        return

    def gc():
        while True:
            time.sleep(300)
            try:
                app.clean()
            except sqlite3.Error:
                pass

    threading.Thread(target=gc, daemon=True).start()
    print(f"127.0.0.1:{args.port}  星环中转 v1")
    waitress.serve(
        app,
        host="127.0.0.1",
        port=args.port,
        threads=6,
        channel_timeout=20,
        max_request_body_size=MAX_REQUEST,
        max_request_header_size=8192,
        expose_tracebacks=False,
    )


if __name__ == "__main__":
    main()
