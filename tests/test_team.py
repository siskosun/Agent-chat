import json
import os
from pathlib import Path

import pytest

from xinghuan.common import Problem, validation
from xinghuan.service import Service
from xinghuan.team import (
    STARTERS,
    alias_text,
    confirm_count,
    display_topic,
    extract_invite,
    invite_text,
    needs_action,
    priority,
)
from xinghuan.vault import Vault
from xinghuan.wire import decode_invite, encode_invite, preview


@pytest.mark.parametrize("s", STARTERS, ids=[str(i) for i in range(len(STARTERS))])
def test_starter_two_ends(env, s):
    assert validation(s.topic, s.roles, 4, 2) == (s.topic, s.roles)
    ident = env.e.host(env.a, s.topic, s.roles, env.folder, 4, 2, True, alias="甲方本地备注")
    r = env.e.rooms[ident]
    env.tick()
    code = encode_invite(r)
    text = invite_text(code, True)
    assert s.topic not in text and str(env.share) not in text
    assert extract_invite(text) == extract_invite("发给你了：" + code + "。") == code
    spec = preview(extract_invite(text), str(env.share), env.clock())
    assert spec["roles"] == s.roles and spec["topic"] == s.topic
    assert "甲方本地备注" not in json.dumps(spec, ensure_ascii=False)
    assert r.labels["B"] == "甲方本地备注"
    env.g.guest(env.b, code, str(env.share), spec, True, alias="乙方本地备注")
    q = env.g.rooms[ident]
    env.tick(n=3)
    assert needs_action(r.view()) and not needs_action(q.view()) and not env.c.sent
    env.e.action(ident, "confirm", q.own_code)
    env.tick(n=38)
    assert q.phase == r.phase == "done"
    assert len(env.c.sent) == 4 and len(q.history) == len(r.history) == 4
    assert [m["body"] for m in q.history] == [m["body"] for m in r.history]
    assert not any("本地备注" in prompt for _, prompt in env.c.sent)
    for k, (tid, prompt) in enumerate(env.c.sent):
        assert s.topic in prompt and s.roles[k % 2] in prompt and tid == [env.a, env.b][k % 2]
    assert env.e.store.all()[ident].labels["B"] == "甲方本地备注"
    assert display_topic(q.view()).startswith("乙方本地备注")


@pytest.mark.parametrize("bad", ["", " XHD1-aaa XHD1-bbb ", "使用其它工具", "XHD1-abc\n" + "1" * 4200])
def test_reject_malformed_or_multiple(bad):
    with pytest.raises(Problem):
        extract_invite(bad)


@pytest.mark.parametrize("bad", ["名字" * 15, "甲\n乙", "XHD1-example", "a\tb", "C:\\example"])
def test_bad_alias(bad):
    with pytest.raises(Problem):
        alias_text(bad)


@pytest.mark.parametrize(
    ("host_auto", "guest_auto"), [(False, False), (False, True), (True, False), (True, True)]
)
def test_confirmation_estimate_matches_full_roundtrip(env, host_auto, guest_auto):
    from test_wire import pair

    host, guest = pair(env, env.folder, False)
    host.auto, guest.auto = host_auto, guest_auto
    counts = [0, 0]
    for _ in range(60):
        for i, (engine, room) in enumerate(((env.e, host), (env.g, guest))):
            if room.phase == "review":
                engine.action(room.id, "approve", "合成测试回复")
                counts[i] += 1
            elif room.phase == "incoming":
                engine.action(room.id, "accept_input")
                counts[i] += 1
        env.tick()
    assert host.phase == guest.phase == "done"
    assert counts == [confirm_count(4, True, host_auto), confirm_count(4, False, guest_auto)]


def test_favorite_not_created_on_read(env):
    v = env.e.store
    assert v.connection() == {}
    assert not v.db.execute("select name from sqlite_master where name='favorite'").fetchall()


def test_pinned_settings_never_accept_secrets(env):
    v = env.e.store
    good = {"mode": "server", "location": "https://relay.example.invalid/team"}
    assert v.connection(good) == good
    for bad in [
        dict(good, access="SECRET"),
        dict(good, token="SECRET"),
        dict(good, mode="unknown"),
        dict(good, location="https://example.invalid?a=SECRET"),
        dict(good, location="http://example.invalid"),
        {"mode": "folder", "location": "relative"},
    ]:
        with pytest.raises(Problem):
            v.connection(bad)
        assert v.connection() == good
    assert v.connection({}) == {} and not v.connection()


@pytest.mark.skipif(os.name != "nt", reason="Uses Windows user data protection")
def test_favorite_is_protected_and_reopens_without_network(tmp_path, monkeypatch):
    def invalid(*a, **k):
        raise AssertionError("must not touch network")

    folder = {"mode": "folder", "location": str(tmp_path / "user-selected-marker")}
    v = Vault(tmp_path)
    monkeypatch.setattr(Path, "is_dir", invalid)
    assert v.connection(folder) == folder
    v.close()
    assert b"user-selected-marker" not in (tmp_path / "rooms.sqlite3").read_bytes()
    monkeypatch.undo()
    v = Vault(tmp_path)
    assert v.connection() == folder
    v.connection({})
    v.close()


def test_available_list_omits_only_currently_bound(env):
    svc = Service(env.path, env.c)
    svc.engine = env.e
    assert len(svc.dispatch("threads", {})["rows"]) == 2
    rid = env.e.host(env.a, env.topic, env.roles, env.folder)
    result = svc.dispatch("threads", {})
    assert result["excluded"] == 1 and [item["id"] for item in result["rows"]] == [env.b]
    env.e.action(rid, "stop")
    assert len(svc.dispatch("threads", {})["rows"]) == 2


def test_pending_and_team_history_order(env):
    r = env.local().view()
    closed = dict(r, kind="host", phase="done", created=r["created"] + 900)
    waiting = dict(r, kind="guest", phase="ready", created=r["created"] - 10)
    incoming = dict(waiting, phase="incoming", created=r["created"] - 15)
    paused = dict(waiting, phase="review", paused=True)
    assert not needs_action(paused)
    assert sorted([closed, r, waiting, incoming], key=priority) == [incoming, waiting, r, closed]
    assert display_topic(r) == env.topic


def test_relay_notes_exclude_provisioning_secret(relay):
    rid = relay.e.host(relay.a, relay.topic, relay.roles, relay.transport)
    relay.tick()
    code = encode_invite(relay.e.rooms[rid])
    msg = invite_text(code, False)
    assert decode_invite(extract_invite(msg))["site"] == relay.transport["location"]
    assert relay.transport["access"] not in msg and "不用填创建凭证" in msg
