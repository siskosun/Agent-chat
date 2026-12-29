import pytest
from test_wire import pair, verify

from xinghuan.common import Problem, validation
from xinghuan.mail import b64
from xinghuan.wire import decode_invite, encode_invite, preview


def test_wait_for_next_speaker(env):
    r = env.local(limit=2, gap=90)
    env.tick(n=3)
    assert len(env.c.sent) == 1 and len(r.history) == 1
    env.clock.t = r.due - 0.1
    env.tick()
    assert len(env.c.sent) == 1
    env.tick(n=6)
    assert r.phase == "done" and len(env.c.sent) == 2


def test_50_rounds_stop_and_export(env):
    from xinghuan.conversation import export_text

    r = env.local(limit=100, gap=0)
    env.tick(n=360)
    assert r.phase == "done" and len(env.c.sent) == 100
    text = export_text(r.view())
    assert r.topic in text and len(r.history) == 100
    assert env.a not in text and env.b not in text and "XH-" not in text
    assert len(r.trace) <= 240


def test_no_sending_unapproved_inbound_on_resume(env):
    r, g = pair(env, env.folder, False)
    env.tick(n=6)
    env.e.action(r.id, "approve", "一条已确认文字")
    env.tick(n=12)
    assert g.phase == "incoming" and not g.pending
    env.g.store.close()
    env.g = env.engine("B")
    env.tick(n=10)
    assert env.g.rooms[g.id].phase == "incoming" and len(env.c.sent) == 1
    env.g.action(g.id, "stop")
    env.tick(n=5)
    assert len(env.c.sent) == 1 and r.phase == "stopped"


def test_both_sides_manual_all_messages(env):
    r, g = pair(env, env.folder, False)
    checks = []
    for _ in range(80):
        for side, e, room in [("A", env.e, r), ("B", env.g, g)]:
            if room.phase == "review":
                checks.append(side + "out")
                e.action(room.id, "approve", "我同意发送的消息" + str(room.seq))
            elif room.phase == "incoming":
                checks.append(side + "in")
                e.action(room.id, "accept_input")
        env.tick()
        if r.terminal and g.terminal:
            break
    verify(env, r, g)
    assert checks == ["Aout", "Bin", "Bout", "Ain", "Aout", "Bin", "Bout"]


def test_final_receipt_durable(env):
    r, g = pair(env, env.folder)
    for _ in range(50):
        env.tick()
        if g.phase == "confirming":
            break
    assert not g.terminal and g.phase == "confirming"
    env.tick(env.g, n=20)
    assert g.phase == "confirming"
    env.tick(n=7)
    verify(env, r, g)


def test_private_and_stopped_invitation(env):
    i = env.e.host(env.a, env.topic, env.roles, env.folder)
    env.tick()
    invite = encode_invite(env.e.rooms[i])
    obj = decode_invite(invite)
    assert set(obj) == {"id", "key", "mode", "ticket", "site"} and not obj["site"]
    assert "secret" not in str(env.e.rooms[i].view())
    env.e.action(i, "stop")
    env.tick()
    with pytest.raises(Problem):
        preview(invite, str(env.share), env.clock())
    assert not env.c.sent


def test_folder_removed_then_restored(env):
    r, g = pair(env, env.folder)
    park = env.share.with_name("offline")
    env.share.rename(park)
    env.tick(n=6)
    assert r.failures and g.failures and not env.c.sent
    park.rename(env.share)
    env.tick(n=60)
    verify(env, r, g)


def test_old_cell_under_different_slot_stops(env):
    r, g = pair(env, env.folder)
    env.tick(env.e, n=3)
    root = next(env.share.iterdir())
    (root / "m2.xhd").write_bytes((root / "m1.xhd").read_bytes())
    env.tick(env.e, n=4)
    assert r.paused and not g.history and len(env.c.sent) == 1


def test_preflight_occupied_peer(env):
    r = env.local()
    env.tick(n=3)
    assert len(r.history) == 1
    env.c.data[env.b][0]["status"] = "inProgress"
    env.tick(n=6)
    assert r.paused and len(env.c.sent) == 1
    env.e.action(r.id, "stop")


@pytest.mark.parametrize(
    "txt", ["XHD1-x", "123", "XHD1-" + b64(b'{"id":"none"}'), "XHD1-" + b64(b"[]"), "XHD1-" + "a" * 1900]
)
def test_reject_bad_invite(txt):
    with pytest.raises(Problem):
        decode_invite(txt)


@pytest.mark.parametrize(("n", "sec"), [(1, 0), (101, 20), (4, -1), (2, 3601), (100, 3600), (True, 5)])
def test_schedule_bounds(n, sec):
    with pytest.raises(Problem):
        validation("话题", ["分工", "回复"], n, sec)


def test_first_form_is_escaped(env):
    from xinghuan.conversation import bubbles

    env.c.output = '<img src="https://example.invalid"><a href="bad">文字</a>'
    r = env.local(limit=2)
    env.tick(n=10)
    html = bubbles(r.view())
    assert "<img" not in html and "&lt;img" in html and "<a href=" not in html


def test_stop_during_read_before_submit(env):
    r = env.local()
    orig = env.e.save

    def hook(obj, event=None):
        orig(obj, event)
        if obj.phase == "waiting":
            env.e.blocked = lambda rid: True

    env.e.save = hook
    env.tick()
    assert not env.c.sent and not r.pending and r.phase == "ready"


def test_no_plaintext_in_diagnostics(tmp_path):
    from xinghuan.service import safe_log

    try:
        raise PermissionError("DO-NOT-LOG-this-secret")
    except PermissionError as exc:
        safe_log(tmp_path, exc)
    data = (tmp_path / "diagnostic.log").read_text()
    assert "PermissionError" in data and "DO-NOT" not in data and str(tmp_path) not in data
