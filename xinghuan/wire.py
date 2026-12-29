"""Invitations use a SecretBox, pair traffic a fresh per-side Box. Keys never go to the relay."""

import json
import os
import re
import secrets

from nacl.exceptions import CryptoError
from nacl.public import Box, PrivateKey, PublicKey
from nacl.secret import SecretBox

from .common import Problem, check, pack, safe_text, validation
from .mail import KEY_RX, ROOM_RX, b64, folder_path, mailbox, origin, provision, raw


def encode_invite(r):
    w = r.wire
    check(
        w.get("mode") in ("folder", "server") and r.phase == "invited" and r.kind == "host",
        "此邀请已结束",
    )
    return "XHD1-" + b64(
        pack(
            {
                "id": r.id,
                "key": w["secret"],
                "ticket": w["ticket"],
                "mode": w["mode"],
                "site": w["location"] if w["mode"] == "server" else "",
            }
        )
    )


def decode_invite(token):
    try:
        token = token.strip()
        check(10 < len(token) < 1400 and token.startswith("XHD1-"), "请输入完整的星环邀请码")
        obj = json.loads(raw(token[5:]))
        check(
            set(obj) == {"id", "key", "ticket", "mode", "site"}
            and all(type(v) is str for v in obj.values()),
            "邀请格式不正确",
        )
        check(
            ROOM_RX.fullmatch(obj["id"]) and KEY_RX.fullmatch(obj["key"]) and len(raw(obj["key"])) == 32,
            "邀请标识无效",
        )
        if obj["mode"] == "server":
            origin(obj["site"])
            check(KEY_RX.fullmatch(obj["ticket"]), "中转授权不正确")
        else:
            check(
                obj["mode"] == "folder" and not obj["site"] and not obj["ticket"],
                "请使用当前版本的邀请码",
            )
        return obj
    except (AttributeError, ValueError, KeyError, TypeError, UnicodeError, RecursionError) as exc:
        raise Problem("邀请码格式不正确") from exc


def _crypto(w, slot):
    if slot in ("offer", "join", "haltA", "haltB"):
        return SecretBox(raw(w["secret"]))
    return Box(PrivateKey(raw(w["private"])), PublicKey(raw(w["other"])))


def _exchange(w, rid, slot, content=None):
    try:
        box = _crypto(w, slot)
        cipher = None
        if content is not None:
            cipher = bytes(box.encrypt(pack({"room": rid, "slot": slot, "payload": content})))
        data = mailbox(w, rid, slot, cipher)
        if data is None:
            check(content is None, "消息尚未确认")
            return None
        decoded = json.loads(box.decrypt(data))
        check(
            decoded["room"] == rid and decoded["slot"] == slot and type(decoded["payload"]) is dict,
            "拒绝错位消息",
        )
        if content is not None:
            check(decoded["payload"] == content, "该位置已有不同消息，请核对配对对象")
        return decoded["payload"]
    except (CryptoError, ValueError, KeyError, TypeError, UnicodeError, RecursionError) as exc:
        raise Problem("消息校验失败，已阻止转发，请核对邀请") from exc


def _keys():
    private = PrivateKey.generate()
    return {"private": b64(bytes(private)), "public": b64(bytes(private.public_key))}


def create(r, transport):
    r.wire = provision(rid=r.id, **transport)
    r.wire.update(**_keys(), secret=b64(os.urandom(32)))
    r.phase = "offer"
    r.labels["B"] = "受邀同事"


def offer(r):
    return {
        "id": r.id,
        "topic": r.topic,
        "roles": r.roles,
        "limit": r.limit,
        "gap": r.gap,
        "expires": int(r.expires),
        "public": r.wire["public"],
    }


def guest_info(token, location):
    obj = decode_invite(token)
    if obj["mode"] == "server":
        check(obj["site"] == location, "请核对邀请里的中转地址")
    else:
        folder_path(location)
    return obj["id"], {
        "mode": obj["mode"],
        "location": location,
        "ticket": obj["ticket"],
        "secret": obj["key"],
    }


def preview(token, location, now):
    rid, w = guest_info(token, location)
    s = _exchange(w, rid, "offer")
    check(s is not None, "未找到邀请，请选择与对方相同的共享目录")
    check(_exchange(w, rid, "haltA") is None and _exchange(w, rid, "haltB") is None, "邀请已撤销")
    check(
        set(s) == {"topic", "roles", "limit", "gap", "expires", "public", "id"} and s["id"] == rid,
        "邀请内容不完整",
    )
    check(
        type(s["expires"]) is int and now < s["expires"] <= now + 25 * 3600, "邀请已过期或两端时钟不一致"
    )
    check(type(s["public"]) is str and KEY_RX.fullmatch(s["public"]), "邀请公钥错误")
    validation(s["topic"], s["roles"], s["limit"], s["gap"])
    check(_exchange(w, rid, "join") is None, "该邀请已有参与者，请勿重复加入")
    return s


def join(r, token, location, s):
    rid, w = guest_info(token, location)
    check(rid == r.id, "房间不一致")
    r.wire = {**w, **_keys(), "other": s["public"]}
    r.own_code = f"{secrets.randbelow(1000000):06}"
    r.labels["A"] = "发起同事"
    r.expires = s["expires"]
    r.phase = "joining"


def control(e, r):
    w = r.wire

    def exchange(slot, payload=None):
        return _exchange(w, r.id, slot, payload)

    if r.cancel_pending:
        if r.kind == "guest" and not r.started:
            peer = exchange("join")
            if not peer or peer.get("public") != w["public"]:
                # A simultaneous joiner may own the immutable slot. Never revoke their pairing.
                r.cancel_pending = False
                r.wire = {}
                e.save(r, "本次加入未登记，本机已停止")
                return True
        exchange("halt" + r.mine, {"stop": True})
        r.cancel_pending = False
        r.wire = {}
        e.save(r, "已发出结束通知")
        return True
    if r.phase != "offer" and exchange("halt" + ("B" if r.mine == "A" else "A")) is not None:
        e.finish(r, "stopped", "对方已结束对话")
        return True
    if r.paused or e.blocked(r.id) or e.now() >= r.expires:
        return True
    if r.phase == "acknowledging":
        exchange("ack", {"final": r.limit, "received": True})
        e.finish(r, "done", "已收到最后一条发言")
    elif r.phase == "confirming":
        ack = exchange("ack")
        if ack is not None:
            check(ack == {"final": r.limit, "received": True}, "最后一条回执不正确")
            e.finish(r, "done", "对方已收到最后一条发言")
    elif r.phase == "offer":
        exchange("offer", offer(r))
        r.phase = "invited"
        e.save(r, "邀请已就绪，请私下发给指定同事")
    elif r.phase == "invited":
        peer = exchange("join")
        if peer is not None:
            key, code = peer.get("public"), peer.get("code")
            check(
                type(key) is str
                and KEY_RX.fullmatch(key)
                and key != w["public"]
                and type(code) is str
                and re.fullmatch("[0-9]{6}", code),
                "配对信息异常",
            )
            w["other"] = key
            w["code"] = code
            r.phase = "confirm"
            e.save(r, "对方已加入，请通过可信渠道核对六位码")
    elif r.phase == "joining":
        exchange("join", {"public": w["public"], "code": r.own_code})
        r.phase = "joined"
        e.save(r, "已请求加入，请把六位码告知邀请人")
    elif r.phase == "authorizing":
        exchange("start", {"offer": offer(r), "guest": w["other"]})
        r.started = True
        r.phase = "ready"
        e.save(r, "双方配对成功")
    elif r.phase == "joined":
        start = exchange("start")
        if start is not None:
            expected = offer(r)
            expected["public"] = w["other"]
            check(start == {"offer": expected, "guest": w["public"]}, "话题或参与方发生变化")
            r.own_code = ""
            r.started = True
            r.phase = "ready"
            e.save(r, "配对成功，等待发言")
    else:
        return False
    return True


def receive(r):
    obj = _exchange(r.wire, r.id, f"m{r.seq}")
    if obj is None:
        return None
    check(
        set(obj) == {"n", "side", "body"}
        and type(obj["n"]) is int
        and obj["n"] == r.seq
        and obj["side"] == r.side,
        "发言顺序不符",
    )
    obj["body"] = safe_text(obj["body"])
    return obj


def deliver(r):
    check(r.mine == r.side and r.started, "当前会话没有发言授权")
    _exchange(r.wire, r.id, f"m{r.seq}", {k: r.draft[k] for k in ("n", "side", "body")})
