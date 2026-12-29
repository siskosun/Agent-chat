import os

import pytest

from xinghuan.common import Problem
from xinghuan.mail import MAX_BLOB, b64, origin, post
from xinghuan.wire import decode_invite, encode_invite, preview


def pair(x, transport, auto=True):
    i = x.e.host(x.a, x.topic, x.roles, transport, limit=4, auto=auto)
    x.tick()
    r = x.e.rooms[i]
    assert r.phase == "invited" and not x.c.sent
    invite = encode_invite(r)
    loc = transport["location"]
    assert str(x.share) not in str(decode_invite(invite))
    spec = preview(invite, loc, x.clock())
    x.g.guest(x.b, invite, loc, spec, auto)
    g = x.g.rooms[i]
    x.tick(n=3)
    assert r.phase == "confirm" and g.phase == "joined" and not x.c.sent
    assert "wire" not in r.view() and not r.view()["own_code"]
    with pytest.raises(Problem):
        x.e.action(i, "confirm", "234")
    with pytest.raises(Problem):
        preview(invite, loc, x.clock())
    x.e.action(i, "confirm", g.own_code)
    x.tick()
    assert r.started and g.started
    return r, g


def verify(x, r, g):
    assert r.phase == g.phase == "done" and len(x.c.sent) == 4
    assert [v["body"] for v in r.history] == [v["body"] for v in g.history]
    assert not r.wire and not g.wire
    assert [t for t, p in x.c.sent] == [x.a, x.b, x.a, x.b]


def test_folder(env):
    r, g = pair(env, env.folder)
    env.tick(n=35)
    verify(env, r, g)
    for f in env.share.rglob("*.xhd"):
        assert env.topic.encode() not in f.read_bytes()
        assert env.a.encode() not in f.read_bytes()


def test_relay(relay):
    r, g = pair(relay, relay.transport)
    relay.tick(n=35)
    verify(relay, r, g)
    with relay.handler.connect() as db:
        blobs = [v[0] for v in db.execute("select body from mail")]
        assert len(blobs) == 8
        for blob in blobs:
            assert relay.topic.encode() not in blob and relay.a.encode() not in blob
    relay.clock.add(90000)
    relay.handler.clean()
    with relay.handler.connect() as db:
        assert db.execute("select count(*) from mail").fetchone()[0] == 0


def test_lose_reply_after_write(env):
    r, g = pair(env, env.folder)
    env.tick(n=2)
    assert r.phase == "deliver"
    from xinghuan.wire import deliver

    deliver(r)
    env.e.store.close()
    env.e = env.engine("A")
    env.tick(n=30)
    verify(env, env.e.rooms[r.id], g)


def test_disconnect(relay):
    r, g = pair(relay, relay.transport)
    relay.tick(n=2)
    relay.stop()
    relay.tick(n=4)
    assert r.failures and not r.paused and len(relay.c.sent) == 1
    relay.start(relay.port)
    relay.tick(n=50)
    verify(relay, r, g)


def test_manual_review_and_remote_stop(env):
    r, g = pair(env, env.folder, False)
    env.tick(n=10)
    assert r.phase == "review" and not g.history
    env.e.action(r.id, "approve", "人工审定的回复")
    env.tick(n=8)
    assert g.history[0]["body"] == "人工审定的回复" and g.phase == "incoming"
    assert len(env.c.sent) == 1
    env.g.action(g.id, "accept_input")
    env.tick(n=8)
    assert g.phase == "review" and len(env.c.sent) == 2
    env.g.action(g.id, "pause")
    env.e.action(r.id, "stop")
    env.tick(n=5)
    assert g.phase == r.phase == "stopped" and not r.cancel_pending


def test_tampered_body(env):
    _r, g = pair(env, env.folder)
    env.tick(env.e, n=3)
    f = next(env.share.rglob("m1.xhd"))
    content = f.read_bytes()
    f.write_bytes(content[:-1] + bytes([content[-1] ^ 1]))
    env.tick(n=5)
    assert g.paused and not g.history and len(env.c.sent) == 1


def test_relay_access(relay):
    x = relay
    rid = "1" * 32
    data = {"op": "open", "ticket": b64(os.urandom(32)), "room": rid}
    url = x.transport["location"]
    token = x.transport["access"]
    with pytest.raises(Problem):
        post(url, "Z" * 43, data)
    post(url, token, data)
    with pytest.raises(Problem):
        post(url, token, data)
    with pytest.raises(Problem):
        post(url, token, {"op": "get", "slot": "m1", "room": rid})
    assert x.handler.dispatch(data["ticket"], {"op": "get", "slot": "../x", "room": rid})[0] == 400
    assert (
        x.handler.dispatch(
            data["ticket"],
            {"op": "put", "slot": "m1", "data": b64(os.urandom(MAX_BLOB + 1)), "room": rid},
        )[0]
        == 413
    )


@pytest.mark.parametrize(
    "url",
    [
        "http://10.0.0.1",
        "https://a@host:443",
        "file:///x",
        "https://x#a",
        "https://x/../a",
        "http://localhost",
        "https://good?redirect=other",
    ],
)
def test_origin(url):
    with pytest.raises(Problem):
        origin(url)
