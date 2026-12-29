"""Exercise interrupted pair creation, expiry and remote delivery without calling Codex."""

import pytest

from xinghuan.common import Offline
from xinghuan.wire import encode_invite, preview


@pytest.mark.parametrize("status", ["committed", "not_written", "another_guest"])
def test_cancel_on_unknown_join(env, monkeypatch, status):
    from xinghuan import wire

    rid = env.e.host(env.a, env.topic, env.roles, env.folder)
    env.tick()
    host = env.e.rooms[rid]
    invitation = encode_invite(host)
    path = str(env.share)
    spec = preview(invitation, path, env.clock())
    env.g.guest(env.b, invitation, path, spec)
    guest = env.g.rooms[rid]
    original = wire._exchange

    def unreliable(w, room, slot, content=None):
        if slot == "join" and content:
            if status == "committed":
                original(w, room, slot, content)
            elif status == "another_guest":
                original(w, room, slot, dict(content, public=wire._keys()["public"]))
            raise Offline("模拟丢失响应")
        return original(w, room, slot, content)

    monkeypatch.setattr(wire, "_exchange", unreliable)
    env.tick(env.g)
    assert guest.phase == "joining" and guest.failures == 1
    monkeypatch.setattr(wire, "_exchange", original)
    env.g.action(rid, "stop")
    env.g.store.close()
    env.g = env.engine("B")
    env.tick(n=5)
    stopped = env.g.rooms[rid]
    assert stopped.terminal and not stopped.cancel_pending and not stopped.wire
    assert not env.c.sent
    assert (
        host.phase
        == {"committed": "stopped", "not_written": "invited", "another_guest": "confirm"}[status]
    )


def test_expire_remote_before_next_send(env):
    from test_wire import pair

    left, right = pair(env, env.folder)
    env.clock.t = left.expires - 0.01
    env.tick(env.e)
    assert len(env.c.sent) == 1
    env.tick(n=20)
    assert left.phase == right.phase == "expired"
    assert not left.wire and not right.wire and len(env.c.sent) == 1


def test_expiry_during_remote_check_blocks_delivery(env, monkeypatch):
    from test_wire import pair

    from xinghuan import wire

    left, right = pair(env, env.folder)
    env.tick(env.e, n=2)
    assert left.phase == "deliver"
    original = wire._exchange

    def slow_check(w, room, slot, content=None):
        result = original(w, room, slot, content)
        if slot == "haltB":
            env.clock.t = left.expires + 1
        return result

    monkeypatch.setattr(wire, "_exchange", slow_check)
    env.tick(n=3)
    assert not list(env.share.rglob("m1.xhd")) and not right.history
    assert left.phase == right.phase == "expired" and len(env.c.sent) == 1


def test_delayed_long_discussion_with_reopens(env):
    from test_wire import pair, verify

    r, g = pair(env, env.folder)
    # Both processes disappear between every delivery. Locked intents must never replay.
    for _ in range(25):
        env.tick(n=1)
        env.e.store.close()
        env.g.store.close()
        env.e, env.g = env.engine("A"), env.engine("B")
        env.clock.add(1800)
    verify(env, env.e.rooms[r.id], env.g.rooms[g.id])
