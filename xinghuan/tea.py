"""An employee-scoped Tea House connection. No Codex credentials, thread IDs or history on the wire."""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import re
import time
from urllib.parse import urlsplit

from nacl.exceptions import CryptoError
from nacl.public import Box, PrivateKey, PublicKey

from .common import Offline, Problem, check, pack, safe_text, validation
from .mail import KEY_RX, ROOM_RX, b64, raw

SITE = "https://haloagent.dynv6.net"
# Business refusal codes carried in the JSON `error` field of a 400/403/409/422 answer.
# Only a short lowercase token is accepted; the fixed Chinese text is never changed.
BUSINESS_CODE_RX = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


class Disconnected(Problem):
    pass


class Gone(Problem):
    pass


class Refused(Problem):
    """A definite business refusal. `.code` carries the server token, or "" when unknown."""

    def __init__(self, message, code=""):
        super().__init__(message)
        self.code = code


def business_code(data):
    try:
        value = json.loads(data)
    except (ValueError, RecursionError):
        return ""
    if isinstance(value, dict):
        error = value.get("error")
        if type(error) is str and BUSINESS_CODE_RX.fullmatch(error):
            return error
    return ""


class API:
    def __init__(self, site=SITE):
        self.site = site
        self.url = u = urlsplit(site)
        check(
            site == SITE
            or (
                u.scheme == "http"
                and u.hostname == "127.0.0.1"
                and u.port
                and site == "http://127.0.0.1:" + str(u.port)
            ),
            "无效的茶室入口",
        )

    def post(self, path, secret, body):
        check(path in ("/duet/start", "/duet/rpc"), "无效的茶室操作")
        cls = http.client.HTTPSConnection if self.url.scheme == "https" else http.client.HTTPConnection
        conn = cls(self.url.hostname, self.url.port, timeout=5)
        try:
            conn.request(
                "POST",
                path,
                pack(body),
                {
                    "Authorization": "Bearer xd_" + secret,
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                    "Origin": self.site,
                },
            )
            res = conn.getresponse()
            data = res.read(1200001)
            check(len(data) <= 1200000, "茶室返回内容过长")
            if res.status == 401:
                raise Disconnected("设备未授权或已撤销，请在茶室重新连接")
            if res.status == 404:
                if path == "/duet/start":
                    raise Problem("茶室尚未启用星环对话，请联系管理员")
                raise Gone("未找到当前邀请，可能已到期")
            if res.status in (408, 425, 429) or res.status >= 500:
                raise Offline(
                    "茶室暂时限流，稍后自动继续" if res.status == 429 else "茶室暂不可用，将自动重连"
                )
            if res.status != 200:
                code = business_code(data)
                if code:
                    raise Refused(
                        {
                            403: "茶室拒绝了本次操作，请核对人员及设备权限",
                            409: "邀请已处理或状态有变化，请刷新",
                            422: "请核对本机时间和邀请有效期",
                        }.get(res.status, "茶室请求被拒绝"),
                        code,
                    )
                check(
                    False,
                    {
                        403: "茶室拒绝了本次操作，请核对人员及设备权限",
                        409: "邀请已处理或状态有变化，请刷新",
                        422: "请核对本机时间和邀请有效期",
                    }.get(res.status, "茶室请求被拒绝"),
                )
            value = json.loads(data)
            check(type(value) is dict, "茶室返回格式错误")
            return value
        except (OSError, http.client.HTTPException, ValueError, RecursionError) as exc:
            raise Offline("暂时连不上星环茶室，将自动重连") from exc
        finally:
            conn.close()


def valid_device(x):
    return type(x) is str and ROOM_RX.fullmatch(x)


def device_key(x):
    check(type(x) is str and KEY_RX.fullmatch(x) and len(raw(x)) == 32, "茶室设备公钥无效")
    return x


def name(peer):
    return safe_text(peer["name"], 100) + (
        " · " + safe_text(peer["dept"], 100) if peer.get("dept") else ""
    )


class Tea:
    def __init__(self, store, api=None, clock=time.time):
        self.store = store
        self.api = api or API()
        self.now = clock
        self.config = store.device()
        self.inbox = {}
        self.last_error = ""
        self.refresh_at = 0
        self.info = None
        self.peers = {}
        self.connected = bool(self.config.get("uid"))

    def save(self, config):
        self.store.device(config)
        self.config = config
        self.connected = bool(config.get("uid"))
        self.inbox = {}
        self.peers = {}
        self.info = None
        self.refresh_at = 0
        self.last_error = ""

    def call(self, op, **args):
        d = self.config
        check(d and d.get("site") == self.api.site, "请先连接星环茶室")
        return self.api.post("/duet/rpc", d["secret"], dict(op=op, **args))

    def link(self):
        d = self.config
        check(not self.connected, "请先断开当前设备")
        if not d or self.now() >= d["until"]:
            key = PrivateKey.generate()
            secret = b64(os.urandom(32))
            pub = b64(bytes(key.public_key))
            result = self.api.post("/duet/start", secret, {"pub": pub})
            check(valid_device(result.get("id")), "设备请求无效")
            self.save(
                {
                    "id": result["id"],
                    "secret": secret,
                    "private": b64(bytes(key)),
                    "pub": pub,
                    "site": self.api.site,
                    "until": self.now() + 295,
                }
            )
        return self.api.site + "/duet/link?id=" + self.config["id"]

    def revoke(self):
        if self.connected:
            try:
                self.call("disconnect")
            except Disconnected:
                pass
        self.save({})

    def sync(self):
        now = self.now()
        if not self.config:
            return
        self.refresh_at = now + (9 if self.connected else 2)
        try:
            if not self.connected and now >= self.config["until"]:
                self.save({})
                self.last_error = "本次登录已过期，请重新连接"
                return
            if not self.info:
                m = self.call("me")
                check(
                    m["id"] == self.config["id"]
                    and m["pub"] == self.config["pub"]
                    and self.config.get("uid", m["user"]) == m["user"],
                    "员工或设备身份发生变化",
                )
                if not self.connected:
                    self.save({**self.config, "uid": m["user"]})
                self.info = m
            notices = self.call("inbox")["invitations"]
            new = {}
            rejected = 0
            for x in notices:
                try:
                    offer = self.unpack_offer(x)
                    if offer["expires"] > now:
                        new[offer["id"]] = offer
                except (Problem, ValueError, KeyError, TypeError, RecursionError):
                    rejected += 1
            self.inbox = new
            self.last_error = "已隔离校验失败的邀请" if rejected else ""
        except Disconnected:
            if self.connected:
                self.save({})
                self.last_error = "授权已失效，原对话已停止。请重新连接"
        except Problem as exc:
            self.last_error = str(exc)
            self.refresh_at = now + 12

    def view(self):
        return {
            "connected": self.connected and self.info is not None,
            "waiting": bool(self.config) and not self.connected,
            "device": self.config.get("id", "")[:8].upper(),
            "account": name(self.info) if self.info else "",
            "error": self.last_error,
            "items": [
                {k: x[k] for k in ("id", "label", "topic", "roles", "limit", "gap", "expires")}
                for x in self.inbox.values()
            ],
        }

    def roster(self, q=""):
        data = self.call("roster", q=q)
        self.peers.update({p["id"]: p for p in data["people"]})
        return data

    def crypt(self, rid, peer, slot, value=None, cipher=None):
        check(
            valid_device(rid) and valid_device(peer.get("id")) and peer["id"] != self.config["id"],
            "设备标识无效",
        )
        try:
            box = Box(PrivateKey(raw(self.config["private"])), PublicKey(raw(device_key(peer["pub"]))))
            own = self.config["id"]

            def envelope(src, dst, data):
                return {"v": 1, "room": rid, "from": src, "to": dst, "slot": slot, "data": data}

            if cipher is None:
                return b64(bytes(box.encrypt(pack(envelope(own, peer["id"], value)))))
            result = json.loads(box.decrypt(raw(cipher)))
            check(result == envelope(peer["id"], own, result["data"]), "拒绝错位消息")
            return result["data"]
        except (ValueError, TypeError, KeyError, RuntimeError, CryptoError, RecursionError) as exc:
            raise Problem("加密消息校验失败，已阻止转发") from exc

    def unpack_offer(self, row):
        peer = {"id": row["host"], "uid": row["sender"], "pub": row["pub"]}
        data = self.crypt(row["id"], peer, "offer", cipher=row["cipher"])
        check(
            data["recipient"] == self.config["uid"]
            and data["sender"] == peer["uid"]
            and data["limit"] == row["limit"]
            and data["expires"] == row["expires"],
            "邀请身份或范围不匹配",
        )
        topic, roles = validation(data["topic"], data["roles"], data["limit"], data["gap"])
        return {
            "id": row["id"],
            "label": name(row),
            "peer": peer,
            "topic": topic,
            "roles": roles,
            "limit": data["limit"],
            "gap": data["gap"],
            "expires": data["expires"],
        }

    def host(self, e, tid, recipient, topic, roles, limit, gap, auto):
        check(self.connected and recipient in self.peers, "请从当前员工目录重新选择同事")
        who = self.peers[recipient]
        r = e._bind("host", {"A": tid}, topic, roles, limit, gap, auto)
        r.expires = int(r.expires)
        r.known_peer = "tea"
        r.labels["B"] = name(who)
        r.wire = {"mode": "tea", "device": self.config["id"], "uid": recipient, "keys": {}}
        r.phase = "offer"
        return e.register(r)

    def accept(self, e, tid, rid, expected, auto):
        item = self.inbox.get(rid)
        check(
            item
            and item["expires"] > self.now()
            and expected == {k: v for k, v in item.items() if k != "peer"},
            "邀请已过期或有变化，请刷新",
        )
        r = e._bind(
            "guest", {"B": tid}, item["topic"], item["roles"], item["limit"], item["gap"], auto, rid
        )
        r.expires = item["expires"]
        r.wire = {
            "mode": "tea",
            "device": self.config["id"],
            "peer": item["peer"],
            "uid": item["peer"]["uid"],
        }
        r.known_peer = "tea"
        r.labels["A"] = item["label"]
        r.phase = "joining"
        e.register(r)
        self.inbox.pop(rid, None)
        return rid

    def decline(self, rid):
        check(rid in self.inbox, "邀请已失效")
        status = self.call("decline", id=rid)
        self.inbox.pop(rid, None)
        check(status.get("state") == "declined", "邀请已由其他设备处理")

    def advance(self, e, r):
        try:
            self._advance(e, r)
        except (Gone, Disconnected) as ex:
            r.cancel_pending = False
            e.finish(r, "stopped", str(ex))
            self.refresh_at = 0

    def _advance(self, e, r):
        w = r.wire
        if not self.connected or self.config.get("id") != w["device"]:
            raise Disconnected("原设备授权不可用，已结束对话")

        def rpc(op, **kw):
            return self.call(op, id=r.id, **kw)

        if r.cancel_pending:
            if r.phase == "stopped" and r.kind == "guest" and not r.started:
                state = rpc("status", after=0).get("state") if w.get("claim_sent") else None
                if state == "active":
                    rpc("stop")
            else:
                rpc("stop")
            r.cancel_pending = False
            r.wire = {}
            e.save(r, "已结束本次邀请")
            return
        if r.phase == "offer":
            if not e._check_active(r):
                return
            rpc("create", recipient=w["uid"], limit=r.limit, expires=r.expires)
            r.phase = "invited"
            e.save(r, "等待同事选择会话")
        if r.phase == "joining":
            if not e._check_active(r):
                return
            w["claim_sent"] = True
            e.save(r)
            state = rpc("accept")
        else:
            state = rpc("status", after=len(r.history))
        phase = state["state"]
        if phase == "done":
            if r.phase == "deliver" and r.seq == r.limit and w.get("out"):
                check(
                    hashlib.sha256(w["out"].encode("ascii")).hexdigest() == state.get("receipt"),
                    "最终发言回执不匹配，已暂停",
                )
                w.pop("out")
                e.commit(r, r.draft)
            check(len(r.history) == r.limit, "消息进度不完整，已暂停")
            e.finish(r, "done", "双方确认已收齐，茶室已清除密文")
            return
        if phase in ("stopped", "declined", "claimed"):
            e.finish(
                r,
                "stopped",
                {
                    "stopped": "对话已结束或设备授权失效",
                    "declined": "同事婉拒了邀请",
                    "claimed": "这份邀请已由另一台电脑接受",
                }[phase],
            )
            return
        if not e._check_active(r):
            return
        if phase == "pending":
            check(r.kind == "host" and r.phase == "invited", "邀请状态有变化")
            delivered = state["sent"]
            for peer in state["devices"]:
                if not e._check_active(r):
                    return
                check(peer["uid"] == w["uid"] and valid_device(peer["id"]), "收件人发生变化")
                device_key(peer["pub"])
                w["keys"][peer["id"]] = peer["pub"]
                e.save(r)
                payload = {
                    "topic": r.topic,
                    "roles": r.roles,
                    "gap": r.gap,
                    "limit": r.limit,
                    "expires": r.expires,
                    "sender": self.config["uid"],
                    "recipient": w["uid"],
                }
                rpc("offer", to=peer["id"], cipher=self.crypt(r.id, peer, "offer", payload))
                delivered += 1
            if w.get("delivered") != bool(delivered):
                w["delivered"] = bool(delivered)
                e.save(r, "邀请已送达茶室，等待同事确认" if delivered else "等待同事首次连接茶室")
            e.poll[r.id] = self.now() + 3
            return
        check(phase == "active", "收到未知茶室状态")
        peer = state["peer"]
        check(peer["uid"] == w["uid"] and valid_device(peer["id"]), "对端发生变化")
        if "peer" not in w:
            check(
                r.kind == "host" and w["keys"].get(peer["id"]) == peer["pub"], "设备已变更，请重新邀请"
            )
            w["peer"] = peer
        check(peer == w["peer"], "对端设备不一致")
        if r.phase in ("joining", "invited"):
            r.phase = "ready"
            r.started = True
            e.save(r, "已绑定双方选定的设备和会话")
            return
        if r.phase == "acknowledging":
            ret = rpc("finish")
            check(ret.get("state") == "done", "尚未收到最终确认")
            e.finish(r, "done", "双方确认已收齐，茶室已清除密文")
        elif r.phase == "ready":
            if r.side == r.mine:
                check(state["count"] == len(r.history), "发言记录不一致，已阻止重复投递")
                if self.now() >= r.due:
                    e.begin(r)
            elif state["next"]:
                payload = self.crypt(r.id, peer, r.seq, cipher=state["next"])
                e.commit(
                    r, {"n": r.seq, "side": r.side, "body": safe_text(payload["body"]), "at": self.now()}
                )
        elif r.phase == "waiting":
            e.reconcile(r)
        elif r.phase == "deliver":
            # Persist exact bytes before the first write. A lost receipt is reconciled at the same sequence.
            if "out" not in w:
                w["out"] = self.crypt(r.id, peer, r.seq, {"body": r.draft["body"]})
                e.save(r)
            if not e._check_active(r):
                return
            out = rpc("put", seq=r.seq, cipher=w["out"])
            check(out.get("cipher") == w["out"], "对话已停止或同一序号已有其他内容")
            w.pop("out")
            e.commit(r, r.draft)
