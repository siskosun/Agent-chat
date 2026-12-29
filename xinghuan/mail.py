"""Write-once objects. No executables, account data or conversation identifiers on the wire."""

import base64
import http.client
import json
import os
import re
import ssl
import stat
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from .common import Offline, Problem, check, pack

MAX_BLOB = 12288
MAX_REQUEST = 18000
ROOM_RX = re.compile(r"[0-9a-f]{32}")
KEY_RX = re.compile(r"[A-Za-z0-9_-]{43}")
SLOT_RX = re.compile(r"(?:offer|join|start|ack|halt[AB]|m(?:[1-9][0-9]?|100))")


def b64(raw):
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def raw(s):
    return base64.b64decode(s + "=" * (-len(s) % 4), altchars=b"-_", validate=True)


def origin(url):
    check(
        isinstance(url, str) and 1 < len(url) < 301 and not re.search(r"[\s\\#?@%]", url),
        "请填写有效的中转地址",
    )
    try:
        v = urlsplit(url)
        check(
            v.hostname
            and re.fullmatch(r"[a-zA-Z0-9.\-:]+", v.hostname)
            and (v.port is None or 0 < v.port < 65536)
            and re.fullmatch(r"(?:/[A-Za-z0-9_-]+)*/?", v.path),
            "地址只允许主机、端口与路径",
        )
        check(
            v.scheme == "https" or v.scheme == "http" and v.hostname in ("127.0.0.1", "::1"),
            "跨设备中转必须使用 HTTPS",
        )
    except ValueError as exc:
        raise Problem("中转地址格式有误") from exc
    return v


def post(url, key, body):
    v = origin(url)
    check(KEY_RX.fullmatch(key), "中转凭证格式不正确")
    conn = None
    try:
        conn = (
            http.client.HTTPSConnection(
                v.hostname, v.port, timeout=4, context=ssl.create_default_context()
            )
            if v.scheme == "https"
            else http.client.HTTPConnection(v.hostname, v.port, timeout=4)
        )
        conn.request(
            "POST",
            v.path.rstrip("/") + "/v1/mail",
            pack(body),
            {"Content-Type": "application/json", "Authorization": "Bearer " + key},
        )
        response = conn.getresponse()
        if response.status in (401, 403):
            raise Problem("中转凭证无效，请联系部署人员核对")
        if response.status == 410:
            raise Problem("对话已过期或中转端没有此对话")
        if response.status == 409:
            raise Problem("中转位置发生冲突，已停止投递")
        if response.status == 413:
            raise Problem("消息超过中转大小限制")
        if response.status != 200:
            raise Offline("中转服务暂不可用")
        buf = response.read(MAX_REQUEST + 1)
        check(len(buf) <= MAX_REQUEST, "中转数据过大")
        result = json.loads(buf)
        check(type(result) is dict and result.get("ok") is True, "中转协议不匹配")
        return result
    except ssl.SSLCertVerificationError as exc:
        raise Problem("中转证书校验失败，请核对服务器和企业证书") from exc
    except (OSError, http.client.HTTPException) as exc:
        raise Offline("无法连接中转，网络恢复后自动重试") from exc
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise Problem("中转响应异常") from exc
    finally:
        if conn:
            conn.close()


def folder_path(path):
    check(
        isinstance(path, str) and path.strip() and Path(path).is_absolute(),
        "请手动选择双方可读写的共享目录",
    )
    p = Path(path)
    if not p.is_dir():
        raise Offline("共享目录暂不可达，请检查网络和目录权限")
    return p


def link(p):
    return p.is_symlink() or (hasattr(p, "is_junction") and p.is_junction())


def mailbox(wire, rid, slot, write=None):
    check(ROOM_RX.fullmatch(rid) and SLOT_RX.fullmatch(slot), "消息位置无效")
    if write is not None:
        check(1 <= len(write) <= MAX_BLOB, "消息过长")
    if wire["mode"] == "server":
        body = {"op": "get" if write is None else "put", "room": rid, "slot": slot}
        if write is not None:
            body["data"] = b64(write)
        result = post(wire["location"], wire["ticket"], body)
        if result.get("data") is None:
            check(write is None, "中转写入未确认")
            return None
        try:
            data = raw(result["data"])
        except (ValueError, TypeError, UnicodeError) as exc:
            raise Problem("中转数据格式有误") from exc
        check(0 < len(data) <= MAX_BLOB, "中转数据无效")
        return data
    try:
        folder = folder_path(wire["location"]) / ("XHD-" + rid)
        check(not link(folder), "拒绝共享目录中的链接")
        if write is not None:
            folder.mkdir(mode=0o700, exist_ok=True)
        if not folder.is_dir():
            if slot == "offer":
                return None
            raise Offline("对话目录不可达，请检查共享盘")
        target = folder / (slot + ".xhd")
        check(not link(target), "拒绝消息链接")
        if write is not None and not target.exists():
            temp = None
            try:
                with tempfile.NamedTemporaryFile(dir=folder, prefix=".sending-", delete=False) as f:
                    temp = Path(f.name)
                    f.write(write)
                    f.flush()
                    os.fsync(f.fileno())
                try:
                    if os.name == "nt":
                        os.rename(temp, target)
                    else:
                        os.link(temp, target)
                except FileExistsError:
                    pass
            finally:
                if temp:
                    temp.unlink(missing_ok=True)
        if not target.exists():
            if write is not None:
                raise Offline("共享盘写入尚未确认")
            return None
        check(not link(target) and stat.S_ISREG(target.lstat().st_mode), "只支持常规消息文件")
        with target.open("rb") as file:
            data = file.read(MAX_BLOB + 1)
        check(0 < len(data) <= MAX_BLOB, "共享消息大小不正确")
        return data
    except OSError as exc:
        raise Offline("共享目录读写失败，请检查权限或网络") from exc


def provision(mode, location, rid, access=""):
    check(mode in ("folder", "server"), "未知的中转方式")
    if mode == "folder":
        folder_path(location)
        return {"mode": mode, "location": location, "ticket": ""}
    ticket = b64(os.urandom(32))
    post(location, access.strip(), {"op": "open", "room": rid, "ticket": ticket})
    return {"mode": mode, "location": location, "ticket": ticket}
