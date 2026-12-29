from unittest.mock import patch

from xinghuan.common import Room
from xinghuan.service import Service


def test_idle_snapshots_are_stable_and_deletion_is_visible(env):
    svc = Service(env.path, env.c)
    svc.engine = env.e
    outputs = []
    svc.updated.connect(outputs.append)
    svc.update()
    assert outputs == [[]]
    r = env.local()
    svc.update()
    before = outputs[-1]
    with patch.object(Room, "view", side_effect=AssertionError("idle snapshot copied")):
        for _ in range(50):
            svc.update()
    assert len(outputs) == 2 and before[0]["phase"] == "ready"
    env.tick()
    svc.update()
    assert outputs[-1][0]["phase"] == "waiting" and before[0]["phase"] == "ready"
    env.c.down = True
    env.tick()
    svc.update()
    assert outputs[-1][0]["note"]
    env.e.action(r.id, "stop")
    svc.update()
    assert outputs[-1][0]["phase"] == "stopped"
    env.e.action(r.id, "delete")
    svc.update()
    assert outputs[-1] == [] and not svc.cache
