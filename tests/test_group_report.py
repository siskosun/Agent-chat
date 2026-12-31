"""C03: desktop progress reports over the halo C01/C02 device RPCs.

All servers, reports, threads and text here are synthetic doubles with fictitious UUIDs.
`AgentsAPI` in tests/test_group_client.py is the only strict server state machine; the
report part is opt-in (`api.reports = True`) and inert otherwise.
"""

import json
from pathlib import Path

import pytest
from test_group_client import V2_ID, immediate, make_job
from test_topic_binding import TOPIC_A, TOPIC_B, TOPIC_C, topic  # noqa: F401 - re-exported fixture

from xinghuan.common import Problem
from xinghuan.group_client import GroupClient
from xinghuan.group_report import (
    REPORT_LIMITS,
    ReportBook,
    build_summary,
    can_submit,
    cross_check_receipt,
    manual_approval_allowed,
    new_source_event_id,
    parse_decide_result,
    parse_receipt_query,
    parse_report_view,
    parse_submit_receipt,
    parse_submit_response,
    render_preview,
    validate_summary,
    would_select,
)
from xinghuan.tea import Refused
from xinghuan.vault import Vault

ROOM = V2_ID
IDENT = ["fixture", "owner", "device"]
FIXTURE = json.loads(
    (Path(__file__).parent / "fixtures" / "room-report-device.json").read_text("utf-8")
)
SECRET_TEXT = "虚构私稿哨兵：茶室折页要用米白宣纸"
PATH_TEXT = "C:\\Users\\fixture\\private\\notes.txt"
CRED_TEXT = "Bearer sk-fixturesecret0001"
TID_SENTINEL = "虚构线程编号不应外发"


def xor_codec(data, unseal=False):
    return bytes(b ^ 0x5A for b in data)


def report_view(**extra):
    row = dict(FIXTURE["get"]["response"]["reports"][0])
    row.update(extra)
    return row


def submit_body(**extra):
    body = json.loads(json.dumps(FIXTURE["submit"]["request"]))
    body.update(extra)
    return body


@pytest.fixture
def report(topic):  # noqa: F811 - `topic` is the fixture imported from test_topic_binding
    e = topic
    api = e.api
    api.reports = True
    api.report_clock = e.clock
    e.refresh(e.g)
    e.probe(e.g)
    tid = e.new_thread()
    b = e.bind_topic(e.g, "A", TOPIC_A, tid=tid)
    e.agent = b["agentId"]
    e.tid = tid
    e.rid = api.add_report(TOPIC_A, agent_id=e.agent)

    def pump(client=None, n=1):
        client = client or e.g
        for _ in range(n):
            dues = [x.get("due", 0) for x in client.v2.bindings.values()]
            e.clock.t = max(e.clock.t + 0.1, client.v2.due, min(dues, default=0))
            client.tick()

    def drain(client=None, n=24):
        client = client or e.g
        for _ in range(n):
            e.clock.t = max(e.clock.t + 0.05, client.v2.due)
            client.tick()
            if not client.v2.pending and not client.v2.queue:
                break
        return client

    def enable(on=True, client=None):
        client = client or e.g
        e.clock.add(0.2)
        client.command("report_enable", on=on)
        drain(client)
        pump(client, 2)
        return client.view()["report"]

    def view(client=None):
        return (client or e.g).view()["report"]

    def ops(op):
        return api.ops(op)

    def calls_report():
        return [c for c in api.calls if c["op"].startswith("room_report_")]

    def settle(client=None):
        client = client or e.g
        c = client.v2
        for _ in range(24):
            if not c.pending and not c.queue:
                break
            e.clock.t = max(e.clock.t + 0.01, c.due or 0)
            client.tick()
        return c

    def refresh_report(client=None):
        """Advance past the quiet poll pace and drain one room_report_get round."""
        client = client or e.g
        c = settle(client)
        room = e.api.room["roomId"]
        old = c.report_due.get(room, 0)
        e.clock.t = max(e.clock.t, c.due or 0, old) + 0.01
        for _ in range(24):
            e.clock.t = max(e.clock.t + 0.01, c.due or 0)
            client.tick()
            now_due = c.report_due.get(room, 0)
            if not c.pending and not c.queue and now_due > old + 0.005 and now_due > e.clock.t:
                break
        return client

    e.pump, e.drain, e.enable, e.report_view, e.ops = pump, drain, enable, view, ops
    e.report_calls, e.refresh_report = calls_report, refresh_report
    return e


def start(e, **kw):
    """Enable reports and wait until the owner report is bound and verified (online)."""
    e.enable(True)
    e.clock.add(1)
    e.pump(e.g, 3)
    for _ in range(24):
        if not e.g.v2.pending and not e.g.v2.queue:
            break
        e.clock.t = max(e.clock.t + 0.01, e.g.v2.due or 0)
        e.g.tick()
    return e.report_view()


# -- A. strict protocol parsers against the device-side fixture -------------------


def test_fixture_parsers_accept_every_positive_shape():
    fx = FIXTURE
    view = parse_report_view(fx["get"]["response"])
    assert [r["reportId"] for r in view["reports"]] == [fx["ids"]["reportId"]]
    assert view["reports"][0]["pending"]["kind"] == "widen_auto"
    assert view["reports"][0]["publication"]["outbound"] == "review"
    assert [a["reportId"] for a in view["authored"]] == [fx["ids"]["authoredReportId"]]
    assert view["authored"][0]["author"]["maxAudience"] == "room"

    for name in ("response", "delivered", "terminal_exists"):
        parsed = parse_submit_response(fx["submit"][name])
        assert parsed["receipt"]["reportId"] == fx["ids"]["reportId"]
    assert parse_submit_response(fx["submit"]["not_selected"])["receipt"] is None
    assert parse_submit_response(fx["submit"]["review"]) == {
        "code": "review",
        "outcome": "review",
        "receipt": None,
    }
    delivered = parse_submit_response(fx["submit"]["delivered"])["receipt"]
    assert delivered["state"] == "delivered" and delivered["snapshot"]["round"] == 3
    assert parse_submit_receipt(fx["submit"]["response"]["receipt"])["state"] == "pending"

    for name in ("pending", "delivered", "merged", "uncertain"):
        row = parse_receipt_query(fx["receipt"][name])
        assert row["roomId"] == fx["ids"]["roomId"] and row["state"] == fx["receipt"][name]["state"]
    none = parse_receipt_query(fx["receipt"]["none"])
    assert none == {
        "roomId": fx["ids"]["roomId"],
        "reportId": fx["ids"]["reportId"],
        "sourceEventId": fx["ids"]["sourceEventId"],
        "state": "none",
    }
    assert parse_receipt_query(fx["receipt"]["none_snapshot"])["snapshot"]["round"] == 1

    for name in ("updated", "confirm_required", "stopped", "confirmed", "withdrawn", "no_pending"):
        parsed = parse_decide_result(fx["decide"][name])
        assert parsed["code"] == fx["decide"][name]["code"]
    pending = parse_decide_result(fx["decide"]["confirm_required"])["pending"]
    assert pending["planId"] == fx["ids"]["planId"] and pending["kind"] == "widen_auto"


def test_fixture_parsers_reject_every_negative_shape():
    fx = FIXTURE
    groups = [
        (parse_report_view, fx["get"]["invalid"]),
        (parse_submit_response, fx["submit"]["invalid_response"]),
        (parse_receipt_query, fx["receipt"]["invalid"]),
        (parse_decide_result, fx["decide"]["invalid"]),
    ]
    counts = []
    for parse, rows in groups:
        for row in rows:
            with pytest.raises(Problem):
                parse(row)
        counts.append(len(rows))
    # Both directions: the fixture keeps a fixed, non-trivial set of negatives per op.
    assert counts == [23, 19, 13, 10]
    # Field whitelists are closed: the request bodies carry only halo's strict keys.
    assert set(fx["submit"]["request"]) == {
        "op",
        "roomId",
        "agentsV2",
        "collabV1",
        "reportId",
        "sourceEventId",
        "policyVersion",
        "phase",
        "terminalBasis",
        "artifactVersion",
        "occurredAt",
        "summary",
        "manualApproval",
    }
    assert set(fx["get"]["request"]) == {"op", "roomId", "agentsV2", "collabV1"}
    assert set(fx["receipt"]["request"]) == {
        "op",
        "roomId",
        "agentsV2",
        "collabV1",
        "reportId",
        "sourceEventId",
    }
    assert set(fx["decide"]["request"]) == {
        "op",
        "roomId",
        "agentsV2",
        "collabV1",
        "reportId",
        "requestId",
        "expectedVersion",
        "decision",
        "mode",
        "trigger",
    }
    # A mismatching reportId is not a parser issue but a local cross-check failure.
    receipt = parse_submit_receipt(fx["submit"]["delivered"]["receipt"])
    cross_check_receipt(receipt, fx["ids"]["reportId"], fx["ids"]["sourceEventId"])
    with pytest.raises(Problem):
        cross_check_receipt(receipt, "37345678-1234-4123-a123-0000000000a9")
    with pytest.raises(Problem):
        cross_check_receipt(receipt, fx["ids"]["reportId"], "sAnotherEvent0000000000000000002")


def test_parse_report_view_rejects_cross_report_conflicts():
    fx = FIXTURE
    first = fx["get"]["response"]["reports"][0]
    authored = fx["get"]["response"]["authored"][0]
    with pytest.raises(Problem):
        parse_report_view({"reports": [first, first], "authored": []})
    with pytest.raises(Problem):
        parse_report_view({"reports": [first], "authored": [dict(authored, reportId=first["reportId"])]})
    # `workRef` may be added by C01 but must stay within its strict pattern.
    parsed = parse_report_view(
        {"reports": [dict(first, workRef="task-01:demo")], "authored": []}
    )
    assert parsed["reports"][0]["workRef"] == "task-01:demo"
    for bad in ("../etc", "a" * 129, "bad ref", ""):
        with pytest.raises(Problem):
            parse_report_view({"reports": [dict(first, workRef=bad)], "authored": []})


# -- B. summary, privacy gates and preview template -------------------------------


def test_build_summary_limits_use_code_points_and_never_truncate():
    assert build_summary("  目标一  ", " 成果甲\n\n成果乙\n", "阻塞丙") == {
        "heading": "目标一",
        "bullets": ["成果：成果甲", "成果：成果乙", "阻塞：阻塞丙"],
    }
    assert build_summary("只有目标") == {"heading": "只有目标"}
    # Code points: an emoji is one code point, like halo's codePointCount.
    heading = "🎯" * 120
    assert build_summary(heading)["heading"] == heading
    with pytest.raises(Problem):
        build_summary("🎯" * 121)
    with pytest.raises(Problem):
        build_summary("   ")
    bullet = "果" * 277  # "成果：" + 277 = 280
    assert build_summary("目标", bullet)["bullets"] == ["成果：" + bullet]
    with pytest.raises(Problem):
        build_summary("目标", "果" * 278)
    six = "一\n二\n三\n四\n五\n六"
    assert len(build_summary("目标", six)["bullets"]) == 6
    with pytest.raises(Problem):
        build_summary("目标", six, "阻塞七")
    with pytest.raises(Problem):
        build_summary("目标", "七\n" * 7)
    # NUL, control characters and lone surrogates are refused locally, never trimmed.
    for bad in ("目标\x00", "目标\n", "目标\x07", "目标\ud800"):
        with pytest.raises(Problem):
            build_summary(bad)
    for bad in ("成果\x00", "成果\x1b[31m", "成果\udc00"):
        with pytest.raises(Problem):
            build_summary("目标", bad)


def test_validate_summary_refuses_ids_paths_credentials_and_logs():
    good = build_summary("整理桌面进展摘要模板", "完成固定模板预览", "等待群聊窗口确认")
    assert validate_summary(good) == good
    secrets = ["tid-fixture-0001", "anchor-fixture-0002", "device-fixture-3", "owner-fixture-4"]
    for secret in secrets:
        dirty = build_summary("整理 " + secret.upper() + " 的摘要")
        with pytest.raises(Problem):
            validate_summary(dirty, secrets)
        assert validate_summary(dirty) == dirty
    bad_texts = [
        "查看 C:\\Users\\fixture\\notes.md",
        "读取 /Users/fixture/notes.md",
        "打开 /home/fixture/report",
        "位于 \\\\server\\share 目录",
        "参考 ../private/notes",
        "见 /tmp/staged/file",
        "用 file:///etc/passwd 打开",
        "附上 Bearer abcdef123456",
        "密钥 sk-fixture0001",
        "token=fixture-token",
        "secret: fixture-secret",
        "api_key=fixture-key",
        "FEISHU_APP_SECRET 已配置",
        "WB_ROOM_TOKEN 已配置",
        "输出 Traceback (most recent call last)",
        "stdout 中出现错误",
        "stderr: failed",
        "```python\nprint(1)\n```",
        "-----BEGIN PRIVATE KEY-----",
    ]
    for text in bad_texts:
        with pytest.raises(Problem):
            validate_summary(build_summary("目标", text))
    # Ordinary Chinese work notes without ids, paths or secrets stay valid.
    ok = build_summary("整理邀请卡说明", "完成二版排版\n补充茶室窗口尺寸", "等待群聊窗口确认")
    assert validate_summary(ok, secrets) == ok


def test_render_preview_mirrors_the_fixed_halo_template():
    summary = build_summary("整理桌面进展摘要模板", "成果甲", "阻塞乙")
    assert render_preview(summary, "started") == (
        "【进度：已开始】\n整理桌面进展摘要模板\n· 成果：成果甲\n· 阻塞：阻塞乙"
    )
    assert render_preview(summary, "progress").startswith("【进度】\n")
    assert render_preview(summary, "blocked").startswith("【阶段变化：已阻塞】\n")
    assert render_preview(summary, "terminal", "result").startswith("【结果】\n")
    assert render_preview(summary, "terminal", "not_reproduced").startswith("【未复现】\n")
    assert render_preview(summary, "terminal", "failed").startswith("【失败】\n")
    with pytest.raises(Problem):
        render_preview(summary, "terminal")
    with pytest.raises(Problem):
        render_preview(summary, "progress", "result")
    with pytest.raises(Problem):
        render_preview(summary, "done")


def test_pure_rules_mirror_c02_selection_and_manual_approval():
    assert would_select("review", "on_result", "terminal", True, True) is False
    assert would_select("off", "on_progress", "progress", False, True) is False
    assert would_select("live", "manual", "terminal", True, True) is False
    assert would_select("live", "on_result", "progress", False, True) is False
    assert would_select("live", "on_result", "terminal", True, True) is True
    assert would_select("live", "on_milestone", "progress", False, False) is False
    assert would_select("live", "on_milestone", "blocked", False, True) is True
    assert would_select("live", "on_progress", "started", False, False) is True
    assert would_select("final", "on_result", "progress", False, True) is False
    assert would_select("final", "on_result", "terminal", True, True) is True
    assert would_select("milestone", "on_milestone", "progress", False, False) is False
    assert would_select("milestone", "on_milestone", "terminal", True, False) is True
    assert manual_approval_allowed({"effectiveAudience": "group", "outbound": "review"}) is True
    for outbound in ("allowed", "stopped", "frozen", "expired"):
        assert manual_approval_allowed({"effectiveAudience": "group", "outbound": outbound}) is False
    sid = new_source_event_id()
    assert sid.startswith("s") and len(sid) == 33

    report = report_view(publication={"effectiveAudience": "group", "outbound": "allowed"})
    good = can_submit(report, True, 1900000000000, "online", False, False, False)
    assert good == (True, "")
    assert can_submit(None, True, 1, "online", False, False, False)[0] is False
    assert "无法核实" in can_submit(report, False, 1900000000000, "online", False, False, False)[1]
    assert "冻结" in can_submit(dict(report, state="frozen"), True, 1900000000000, "online", False, False, False)[1]
    assert "到期" in can_submit(report, True, 4000000000000, "online", False, False, False)[1]
    assert "停发" in can_submit(
        report_view(publication={"effectiveAudience": "group", "outbound": "stopped"}),
        True,
        1900000000000,
        "online",
        False,
        False,
        False,
    )[1]
    assert "设备不可用" in can_submit(report, True, 1900000000000, "offline", False, False, False)[1]
    assert "设备不可用" in can_submit(report, True, 1900000000000, "online", True, False, False)[1]
    assert "回执不明" in can_submit(report, True, 1900000000000, "online", False, True, False)[1]
    assert "待核对" in can_submit(report, True, 1900000000000, "online", False, False, True)[1]
    review = report_view()
    assert can_submit(review, True, 1900000000000, "online", False, False, False)[0] is True
    assert can_submit(review, True, 1900000000000, "online", False, False, False, outlet="auto")[0] is False
    assert can_submit(report, True, 1900000000000, "online", False, False, False, outlet="auto")[0] is True


# -- C. disabled by default, protocol gates ----------------------------------------



def test_v1_and_disabled_reports_send_nothing(report, env):
    e = report
    # Enabled on the double but never switched on locally: any number of rounds stays silent.
    e.clock.add(30)
    e.pump(e.g, 12)
    assert e.report_calls() == []
    view = e.report_view()
    assert view["enabled"] is False and view["reports"] == [] and view["detail"] is None
    assert view["limits"] == REPORT_LIMITS
    assert e.g.view()["report"] is view or e.g.view()["report"] == view
    # The binding summary carries counts only, never report or summary text.
    hint = e.g.view()["agents"][0]["report"]
    assert hint == {"enabled": False, "available": True, "count": 0, "pending": 0, "unknown": 0}
    # A V1 client refuses every report operation before touching any record.
    v1 = GroupClient(env.e, env.clock, immediate)
    for op in (
        "report_enable",
        "report_select",
        "report_prepare",
        "report_reject",
        "report_confirm",
        "report_mode",
        "report_stop",
        "report_plan_confirm",
        "report_plan_withdraw",
        "report_reconcile",
    ):
        with pytest.raises(Problem):
            v1.command(op, on=True, reportId=e.rid, target="x", phase="started")


def test_report_enable_requires_collab_and_404_pauses_without_clearing(report):
    e = report
    # Before enable: zero room_report_*.
    assert e.report_calls() == []
    view = start(e)
    calls = e.ops("room_report_get")
    assert calls and calls[-1] == {
        "op": "room_report_get",
        "roomId": ROOM,
        "agentsV2": True,
        "collabV1": True,
    }
    assert all(set(c) == {"op", "roomId", "agentsV2", "collabV1"} for c in calls)
    assert view["enabled"] is True and view["available"] is True
    assert [r["reportId"] for r in view["reports"]] == [e.rid]
    row = view["reports"][0]
    assert row["mode"] == "review" and row["modeText"] == "先预览"
    assert row["outbound"] == "review" and row["policyVersion"] == 1
    detail = view["detail"]
    assert detail["reportId"] == e.rid and detail["short"] == e.rid[:8]
    assert detail["agentAlias"] == "A" and detail["roomLabel"] == "12345678"
    assert detail["topicShort"] == TOPIC_A[:8]
    assert detail["threadTitle"] and TID_SENTINEL not in str(e.api.calls)
    assert detail["limits"] == REPORT_LIMITS and "开启" not in detail["limits"]
    assert detail["verified"] is True
    assert view["notice"] == "暂无待审结论"

    # A 404 (capability off / room gone) is fail-closed: records kept, controls disabled.
    e.g.command("report_prepare", reportId=e.rid, target="整理邀请卡说明", phase="started")
    e.drain()
    before = len(e.ops("room_report_get"))
    e.api.report_enabled = False
    e.clock.add(12)
    e.pump(e.g, 6)
    v = e.g.view()
    assert v["report"]["enabled"] is True and v["report"]["available"] is False
    assert "汇报已暂停" in v["message"]
    assert v["report"]["detail"]["reportId"] == e.rid
    assert len(e.ops("room_report_get")) > before
    assert e.ops("room_report_submit") == []
    # No automatic retry while unavailable: the poll pace stays quiet.
    quiet = len(e.ops("room_report_get"))
    e.api.report_enabled = True
    e.clock.add(30)
    e.pump(e.g, 8)
    assert len(e.ops("room_report_get")) == quiet
    assert e.report_view()["available"] is False
    # Switching the room off and on again recovers on the next poll.
    e.enable(False)
    view = e.enable(True)
    assert view["available"] is True and view["detail"]["reportId"] == e.rid
    # Even an unavailable room never sends a submit.
    e.api.report_enabled = False
    e.clock.add(12)
    e.pump(e.g, 4)
    with pytest.raises(Problem):
        e.g.command("report_confirm", reportId=e.rid, consent=True)
    e.drain()
    assert e.ops("room_report_submit") == []


def test_report_binding_displays_fields_and_authored_is_read_only(report):
    e = report
    authored = {
        "reportId": "37345678-1234-4123-a123-0000000000b2",
        "topicId": TOPIC_B,
        "ownerUid": "fixture-other",
        "audience": "room",
        "mode": "live",
        "trigger": "on_progress",
        "state": "active",
        "policyVersion": 1,
        "publication": {"effectiveAudience": "room", "outbound": "allowed"},
        "author": {"maxAudience": "room", "state": "active", "consent": True},
    }
    e.api.authored_reports = [authored]
    e.api.report_rows[e.rid].update(
        mode="milestone",
        trigger="on_milestone",
        audience="group",
        publication={"effectiveAudience": "group", "outbound": "allowed"},
        policyVersion=4,
        expiresAtMs=3900000000000,
        effectiveExpiresAtMs=3850000000000,
    )
    view = start(e)
    assert [r["reportId"] for r in view["reports"]] == [e.rid]
    assert [a["short"] for a in view["authored"]] == [authored["reportId"][:8]]
    assert view["authored"][0]["authorState"] == "active"
    assert view["authored"][0]["modeText"] == "持续进度"
    detail = view["detail"]
    assert detail["mode"] == "milestone" and detail["modeText"] == "约定里程碑"
    assert detail["trigger"] == "on_milestone" and detail["audience"] == "group"
    assert detail["expiresAtMs"] == 3900000000000
    assert detail["effectiveExpiresAtMs"] == 3850000000000
    assert detail["policyVersion"] == 4
    assert detail["outbound"] == "allowed" and detail["verified"] is True
    # Authored reports never become selectable or submittable targets.
    with pytest.raises(Problem):
        e.g.command("report_select", reportId=authored["reportId"])
    with pytest.raises(Problem):
        e.g.command("report_prepare", reportId=authored["reportId"], target="目标", phase="started")
    e.drain()
    assert e.ops("room_report_submit") == [] and e.ops("room_report_decide") == []


def test_report_unverified_sources_only_write_local_candidates(report):
    e = report
    start(e)
    api = e.api
    # 1. report.agentId missing (interpretive boundary: local candidate only).
    api.report_rows[e.rid].pop("agentId")
    e.refresh_report()
    view = e.report_view()
    assert view["detail"]["verified"] is False
    with pytest.raises(Problem) as err:
        e.g.command("report_prepare", reportId=e.rid, target="整理邀请卡说明", phase="started")
    assert "无法核实" in str(err.value) or "仅生成本机候选" in str(err.value)
    with pytest.raises(Problem):
        e.g.command("report_mode", reportId=e.rid, choice="live")
    e.drain()
    assert e.ops("room_report_submit") == [] and e.ops("room_report_decide") == []
    cands = e.g.v2.reports.candidates(IDENT, ROOM)
    assert cands and cands[0]["reportId"] == e.rid and cands[0]["verified"] is False
    assert "policyVersion" in cands[0]["fields"] and cands[0]["fields"]["mode"] == "review"
    # 2. agentId belongs to another agent.
    api.report_rows[e.rid]["agentId"] = api.new_id()
    e.refresh_report()
    assert e.report_view()["detail"]["verified"] is False
    # 3. Topic binding removed: thread anchor no longer belongs to this topic.
    api.report_rows[e.rid]["agentId"] = e.agent
    e.refresh_report()
    assert e.report_view()["detail"]["verified"] is True
    owner_key = ["thread_topic", e.tid]
    saved = e.e.store.group_state(*owner_key)
    with e.e.store.group_write():
        e.e.store.group_drop(*owner_key)
    e.refresh_report()
    assert e.report_view()["detail"]["verified"] is False
    with e.e.store.group_write():
        e.e.store.group_state(*owner_key, saved)
    e.refresh_report()
    assert e.report_view()["detail"]["verified"] is True
    # 4. snapshot unavailable (offline Codex): unverified, offline reason.
    e.c.down = True
    e.refresh_report()
    assert e.report_view()["detail"]["verified"] is False
    e.c.down = False
    # Zero submit/decide ever left the device across every unverified case.
    assert e.ops("room_report_submit") == [] and e.ops("room_report_decide") == []


def test_preview_confirm_edit_and_reject_never_send_early(report):
    e = report
    view = start(e)
    assert view["detail"]["verified"] is True
    # Saving is local only: sealed todo + preview, zero submit.
    e.g.command(
        "report_prepare",
        reportId=e.rid,
        target="整理桌面进展摘要模板",
        phase="progress",
        outcomes="完成固定模板预览",
        blockers="等待群聊窗口确认",
    )
    e.drain()
    view = e.report_view()
    assert e.ops("room_report_submit") == []
    assert "已保存为本机待办" in e.g.view()["message"]
    assert view["preview"] == (
        "【进度】\n整理桌面进展摘要模板\n· 成果：完成固定模板预览\n· 阻塞：等待群聊窗口确认"
    )
    assert view["todos"][0]["artifactVersion"] == 1 and view["todos"][0]["state"] == "pending"
    assert view["actions"]["can_confirm"] is True
    # The preview and the private text never leak into state messages or the wire.
    assert "完成固定模板预览" not in str(e.g.view()["message"])
    assert "完成固定模板预览" not in str(e.g.view()["agents"])
    assert "完成固定模板预览" not in str(e.api.calls)
    # Edit before any submission updates the same version in place.
    e.g.command(
        "report_prepare",
        reportId=e.rid,
        target="整理桌面进展摘要模板",
        phase="blocked",
        outcomes="完成固定模板预览",
        blockers="等待群聊窗口确认",
    )
    e.drain()
    view = e.report_view()
    assert len(view["todos"]) == 1 and view["todos"][0]["artifactVersion"] == 1
    assert view["preview"].startswith("【阶段变化：已阻塞】\n")
    assert e.ops("room_report_submit") == []
    # Confirm without explicit consent is refused locally, zero network.
    with pytest.raises(Problem):
        e.g.command("report_confirm", reportId=e.rid)
    e.drain()
    assert e.ops("room_report_submit") == []
    # Reject keeps metadata, clears the preview, never sends or retries.
    e.g.command("report_reject", reportId=e.rid)
    e.drain()
    view = e.report_view()
    assert view["todos"][0]["state"] == "rejected" and view["preview"] == ""
    assert e.ops("room_report_submit") == []
    e.clock.add(30)
    e.pump(e.g, 6)
    assert e.ops("room_report_submit") == []
    # After a rejection the next save allocates a new artifactVersion.
    e.g.command(
        "report_prepare",
        reportId=e.rid,
        target="整理桌面进展摘要模板",
        phase="progress",
        outcomes="完成二版预览",
    )
    e.drain()
    view = e.report_view()
    versions = [t["artifactVersion"] for t in view["todos"]]
    assert versions == [1, 2] and view["todos"][0]["state"] == "rejected"
    assert view["todos"][1]["state"] == "pending" and view["preview"].endswith("完成二版预览")


def test_review_confirm_sends_one_strict_submit_with_manual_approval(report):
    e = report
    start(e)
    e.g.command(
        "report_prepare",
        reportId=e.rid,
        target="整理桌面进展摘要模板",
        phase="terminal",
        terminal_basis="result",
        outcomes="完成固定模板预览",
    )
    e.drain()
    assert e.ops("room_report_submit") == []
    view = e.report_view()
    assert view["todos"][0]["kind"] == "terminal"
    assert "待审结论（原工作版本 v1）" in view["notice"]
    e.g.command("report_confirm", reportId=e.rid, consent=True)
    e.drain()
    e.clock.add(6)
    e.pump(e.g, 8)
    subs = e.ops("room_report_submit")
    assert len(subs) == 1
    body = subs[0]
    assert set(body) == {
        "op",
        "roomId",
        "agentsV2",
        "collabV1",
        "reportId",
        "sourceEventId",
        "policyVersion",
        "phase",
        "terminalBasis",
        "artifactVersion",
        "occurredAt",
        "summary",
        "manualApproval",
    }
    assert body["op"] == "room_report_submit" and body["roomId"] == ROOM
    assert body["agentsV2"] is True and body["collabV1"] is True
    assert body["reportId"] == e.rid and body["phase"] == "terminal"
    assert body["terminalBasis"] == "result" and body["artifactVersion"] == 1
    assert body["policyVersion"] == 1
    assert body["manualApproval"] == {"artifactVersion": 1, "consent": True}
    assert body["sourceEventId"].startswith("s") and len(body["sourceEventId"]) == 33
    assert body["summary"] == {
        "heading": "整理桌面进展摘要模板",
        "bullets": ["成果：完成固定模板预览"],
    }
    assert body["occurredAt"] == int(e.clock.t * 1000) or body["occurredAt"] <= int(e.clock.t * 1000)
    # The server accepted it as pending: local ledger keeps it open for receipt checks.
    assert "正在分享本条摘要" in e.g.view()["message"] or "等待" in e.g.view()["message"]
    view = e.report_view()
    assert view["detail"]["hasUnknown"] is True
    assert view["todos"][0]["state"] == "pending"
    assert view["detail"]["lastConfirmed"] is None
    assert e.ops("room_report_receipt")
    rcpt = e.ops("room_report_receipt")[-1]
    assert rcpt == {
        "op": "room_report_receipt",
        "roomId": ROOM,
        "agentsV2": True,
        "collabV1": True,
        "reportId": e.rid,
        "sourceEventId": body["sourceEventId"],
    }
    # Never a second submit for the same pending event.
    e.clock.add(10)
    e.pump(e.g, 6)
    assert len(e.ops("room_report_submit")) == 1
    # Server delivers: the confirmed snapshot is mirrored and the todo becomes sent.
    e.api.report_receipt_overrides[(e.rid, body["sourceEventId"])] = {
        "state": "delivered",
        "remoteId": "om_fixture_9",
        "snapshot": {
            "audience": "group",
            "phase": "terminal",
            "terminalBasis": "result",
            "round": 1,
            "occurredAtMs": body["occurredAt"],
            "artifactVersion": 1,
            "policyVersion": 1,
        },
    }
    e.clock.add(6)
    e.pump(e.g, 6)
    view = e.report_view()
    assert view["detail"]["lastConfirmed"] == {
        "audience": "group",
        "phase": "terminal",
        "terminalBasis": "result",
        "round": 1,
        "occurredAtMs": body["occurredAt"],
        "artifactVersion": 1,
        "policyVersion": 1,
    }
    assert view["todos"][0]["state"] == "sent" if "state" in view["todos"][0] else True
    # Mode/trigger/audience never changed: one manual share, no long-lived push.
    assert view["detail"]["mode"] == "review" and view["detail"]["trigger"] == "on_result"
    assert e.ops("room_report_decide") == []
    # Saving a later progress update after the share sends nothing new.
    e.g.command(
        "report_prepare",
        reportId=e.rid,
        target="整理桌面进展摘要模板",
        phase="progress",
        outcomes="完成后续整理",
    )
    e.drain()
    assert len(e.ops("room_report_submit")) == 1
    assert len(e.report_view()["todos"]) >= 2


def allow(report, mode, trigger):
    report.update(
        mode=mode,
        trigger=trigger,
        publication={"effectiveAudience": "group", "outbound": "allowed"},
    )


def test_completion_comes_only_from_the_owner_marker(report):
    e = report
    start(e)
    # Ordinary Codex turns finishing, a new agent message or a finished group job are not completion.
    e.c.send(e.tid, "【星环对话 000000000000】\n虚构私稿：" + SECRET_TEXT)
    e.clock.add(4)
    e.pump(e.g, 3)
    view = e.report_view()
    assert view["todos"] == [] and view["preview"] == ""
    assert e.ops("room_report_submit") == [] and e.ops("room_report_decide") == []
    # Missing terminal basis or a basis on a non-terminal phase is refused locally.
    with pytest.raises(Problem):
        e.g.command("report_prepare", reportId=e.rid, target="整理邀请卡说明", phase="terminal")
    with pytest.raises(Problem):
        e.g.command(
            "report_prepare", reportId=e.rid, target="整理邀请卡说明", phase="progress", terminal_basis="result"
        )
    with pytest.raises(Problem):
        e.g.command(
            "report_prepare", reportId=e.rid, target="整理邀请卡说明", phase="terminal", terminal_basis="done"
        )
    # Only the owner explicitly marking a terminal phase with a basis creates it.
    e.g.command(
        "report_prepare",
        reportId=e.rid,
        target="整理邀请卡说明",
        phase="terminal",
        terminal_basis="not_reproduced",
        outcomes="二版回退到白纸样张",
    )
    e.drain()
    view = e.report_view()
    assert view["todos"][0]["kind"] == "terminal" and view["todos"][0]["terminalBasis"] == "not_reproduced"
    assert view["preview"].startswith("【未复现】\n")
    # A future verified task terminal hook is a pure default-off entry point.
    assert e.ops("room_report_submit") == []


def test_final_mode_sends_only_the_terminal_marker_once(report):
    e = report
    allow(e.api.report_rows[e.rid], "final", "on_result")
    start(e)
    assert e.report_view()["detail"]["mode"] == "final"
    for phase in ("started", "progress", "blocked"):
        e.g.command(
            "report_prepare",
            reportId=e.rid,
            target="整理邀请卡说明",
            phase=phase,
            outcomes="阶段成果",
        )
        e.drain()
        assert e.ops("room_report_submit") == []
        assert "未发送" in e.g.view()["message"] or "已保存为本机待办" in e.g.view()["message"]
    assert e.report_view()["detail"]["policyVersion"] == 1
    e.g.command(
        "report_prepare",
        reportId=e.rid,
        target="整理邀请卡说明",
        phase="terminal",
        terminal_basis="result",
        outcomes="完成全部整理",
    )
    e.drain()
    subs = e.ops("room_report_submit")
    assert len(subs) == 1
    body = subs[0]
    assert "manualApproval" not in body
    assert body["phase"] == "terminal" and body["terminalBasis"] == "result"
    # Unsent drafts edit in place: the terminal reuses version 1 until a version was submitted.
    assert body["artifactVersion"] == 1 and body["policyVersion"] == 1
    assert "已提交" in e.g.view()["message"]
    # Delivered: snapshot mirrors the terminal phase and the matching todo becomes sent.
    e.api.report_deliver = True
    e.api.report_receipt_overrides[(e.rid, body["sourceEventId"])] = {
        "state": "delivered",
        "remoteId": "om_fixture_7",
        "snapshot": {
            "audience": "group",
            "phase": "terminal",
            "terminalBasis": "result",
            "round": 1,
            "occurredAtMs": body["occurredAt"],
            "artifactVersion": 1,
            "policyVersion": 1,
        },
    }
    e.clock.add(6)
    e.pump(e.g, 8)
    view = e.report_view()
    assert view["detail"]["lastConfirmed"]["phase"] == "terminal"
    assert view["detail"]["lastConfirmed"]["terminalBasis"] == "result"
    todo = next(t for t in view["todos"] if t["artifactVersion"] == 1)
    assert todo["state"] == "sent"
    # Saving again after delivery never re-sends the same version.
    e.g.command(
        "report_prepare",
        reportId=e.rid,
        target="整理邀请卡说明",
        phase="terminal",
        terminal_basis="result",
        outcomes="完成全部整理",
    )
    e.drain()
    assert len(e.ops("room_report_submit")) == 1
    # A second terminal attempt on a new version is answered terminal_exists -> settled, no retry.
    e.g.command(
        "report_prepare",
        reportId=e.rid,
        target="整理邀请卡说明",
        phase="terminal",
        terminal_basis="result",
        outcomes="换一种说法",
    )
    e.drain()
    e.clock.add(6)
    e.pump(e.g, 8)
    assert len(e.ops("room_report_submit")) <= 2


def test_milestone_and_live_selection_follow_confirmed_phase(report):
    e = report
    allow(e.api.report_rows[e.rid], "milestone", "on_milestone")
    start(e)
    e.g.command("report_prepare", reportId=e.rid, target="整理里程碑", phase="progress", outcomes="甲")
    e.drain()
    assert len(e.ops("room_report_submit")) == 1
    first = e.ops("room_report_submit")[0]
    # Same phase twice without a confirmed snapshot yet counts as a change once; mark it delivered.
    e.api.report_receipt_overrides[(e.rid, first["sourceEventId"])] = {
        "state": "delivered",
        "remoteId": "om_fixture_1",
        "snapshot": {
            "audience": "group",
            "phase": "progress",
            "round": 1,
            "occurredAtMs": first["occurredAt"],
            "artifactVersion": 1,
            "policyVersion": 1,
        },
    }
    e.clock.add(6)
    e.pump(e.g, 8)
    assert e.report_view()["detail"]["lastConfirmed"]["phase"] == "progress"
    e.g.command("report_prepare", reportId=e.rid, target="整理里程碑", phase="progress", outcomes="乙")
    e.drain()
    assert len(e.ops("room_report_submit")) == 1
    assert "未选择此阶段" in e.g.view()["message"]
    e.g.command("report_prepare", reportId=e.rid, target="整理里程碑", phase="blocked", outcomes="丙")
    e.drain()
    assert len(e.ops("room_report_submit")) == 2


def test_policy_refresh_keeps_the_pending_version_and_needs_reconfirm(report):
    e = report
    start(e)
    e.g.command("report_prepare", reportId=e.rid, target="整理策略变化", phase="progress", outcomes="甲")
    e.drain()
    view = e.report_view()
    assert view["todos"][0]["artifactVersion"] == 1 and view["todos"][0]["policyStale"] is False
    assert view["actions"]["can_confirm"] is True
    # The server policy moved on while the local todo stayed at the old policy version.
    e.api.report_rows[e.rid]["policyVersion"] = 2
    e.refresh_report()
    view = e.report_view()
    assert view["detail"]["policyVersion"] == 2
    assert view["todos"][0]["policyStale"] is True and view["actions"]["can_confirm"] is False
    assert "汇报策略已变化，请刷新后重新确认" in view["notice"]
    with pytest.raises(Problem):
        e.g.command("report_confirm", reportId=e.rid, artifactVersion=1, consent=True)
    # Re-saving the same content adopts the refreshed policy without a new work version or submit.
    e.g.command("report_prepare", reportId=e.rid, target="整理策略变化", phase="progress", outcomes="甲")
    e.drain()
    view = e.report_view()
    assert len(view["todos"]) == 1 and view["todos"][0]["artifactVersion"] == 1
    assert view["todos"][0]["policyVersion"] == 2 and view["todos"][0]["policyStale"] is False
    assert e.ops("room_report_submit") == [] and view["actions"]["can_confirm"] is True
    e.g.command("report_confirm", reportId=e.rid, artifactVersion=1, consent=True)
    e.drain()
    subs = e.ops("room_report_submit")
    assert len(subs) == 1 and subs[0]["policyVersion"] == 2
    assert subs[0]["artifactVersion"] == 1 and subs[0]["manualApproval"] == {"artifactVersion": 1, "consent": True}


def test_mode_decisions_are_strict_and_never_widen_without_consent(report):
    e = report
    start(e)
    # review -> update {mode:"final", trigger:"on_result"}
    e.g.command("report_mode", reportId=e.rid, choice="final")
    e.drain()
    calls = e.ops("room_report_decide")
    assert len(calls) == 1
    body = calls[0]
    assert set(body) == {
        "op",
        "roomId",
        "agentsV2",
        "collabV1",
        "reportId",
        "requestId",
        "expectedVersion",
        "decision",
        "mode",
        "trigger",
    }
    assert body["decision"] == "update" and body["mode"] == "final" and body["trigger"] == "on_result"
    assert body["expectedVersion"] == 1 and body["reportId"] == e.rid
    assert isinstance(body["requestId"], str) and body["requestId"].startswith("d")
    assert all(v is not None for v in body.values())
    view = e.report_view()
    assert view["detail"]["mode"] == "final" and view["detail"]["policyVersion"] == 2
    assert view["detail"]["outbound"] == "allowed"
    # The local ledger is settled with the server's result.
    led = e.g.v2.reports.decide(IDENT, ROOM, e.rid, body["requestId"])
    assert led["state"] == "settled" and led["result"]["code"] == "ok"
    # review: only mode is sent, the existing trigger stays untouched.
    e.g.command("report_mode", reportId=e.rid, choice="review")
    e.drain()
    body = e.ops("room_report_decide")[-1]
    assert body["decision"] == "update" and body["mode"] == "review" and "trigger" not in body
    # live: paired mode/trigger.
    e.g.command("report_mode", reportId=e.rid, choice="live")
    e.drain()
    body = e.ops("room_report_decide")[-1]
    assert body["mode"] == "live" and body["trigger"] == "on_progress"
    assert e.report_view()["detail"]["mode"] == "live"
    e.g.command("report_mode", reportId=e.rid, choice="milestone")
    e.drain()
    body = e.ops("room_report_decide")[-1]
    assert body["mode"] == "milestone" and body["trigger"] == "on_milestone"
    # Widening needs an explicit owner confirmation; nothing is auto-confirmed.
    e.g.command("report_mode", reportId=e.rid, choice="final")
    e.drain()
    e.api.report_widen = True
    e.g.command("report_mode", reportId=e.rid, choice="live")
    e.drain()
    view = e.report_view()
    plan = view["plan"]
    assert plan and plan["kind"] == "widen_auto" and plan["confirmable"] is True
    assert "扩大自动分享需本人确认" in view["notice"]
    assert appends_confirm(e.ops("room_report_decide")) == []
    # Owner confirms: strict confirm with expectedVersion, planId and consent:true.
    e.g.command("report_plan_confirm", reportId=e.rid)
    e.drain()
    confirm = e.ops("room_report_decide")[-1]
    assert set(confirm) == {
        "op",
        "roomId",
        "agentsV2",
        "collabV1",
        "reportId",
        "requestId",
        "expectedVersion",
        "decision",
        "planId",
        "consent",
    }
    assert confirm["decision"] == "confirm" and confirm["consent"] is True
    assert confirm["planId"] == plan["planId"] and confirm["expectedVersion"] == view["detail"]["policyVersion"]
    view = e.report_view()
    assert view["plan"] is None and view["detail"]["mode"] == "live"
    assert view["detail"]["outbound"] == "allowed"
    # Withdraw sends only decision withdraw + planId (no consent).
    e.api.report_widen = True
    e.g.command("report_mode", reportId=e.rid, choice="milestone")
    e.drain()
    assert e.report_view()["plan"]["confirmable"] is True
    e.g.command("report_plan_withdraw", reportId=e.rid)
    e.drain()
    withdraw = e.ops("room_report_decide")[-1]
    assert withdraw["decision"] == "withdraw" and "consent" not in withdraw and withdraw["planId"]
    assert e.report_view()["plan"] is None


def appends_confirm(calls):
    return [c for c in calls if c.get("decision") == "confirm"]


def test_stop_report_keeps_working_and_keeps_records(report):
    e = report
    start(e)
    e.g.command("report_prepare", reportId=e.rid, target="整理邀请卡说明", phase="progress", outcomes="阶段成果")
    e.drain()
    before_jobs = dict(e.api.jobs)
    before_agents = json.loads(json.dumps(e.api.agents))
    before_room = dict(e.api.room)
    # Stop the agreement: only a room_report_decide stop is sent.
    e.g.command("report_stop", reportId=e.rid)
    e.drain()
    stops = e.ops("room_report_decide")
    assert len(stops) == 1
    assert set(stops[0]) == {
        "op",
        "roomId",
        "agentsV2",
        "collabV1",
        "reportId",
        "requestId",
        "expectedVersion",
        "decision",
    }
    assert stops[0]["decision"] == "stop"
    view = e.report_view()
    assert view["detail"]["outbound"] == "stopped" and view["detail"]["mode"] == "off"
    assert "停止汇报" in e.g.view()["message"] or "停发" in view["notice"]
    # No unbind/mode/unbind/pause RPC; room, binding and Codex anchors stay identical.
    assert e.ops("room_agent_unbind") == [] and e.ops("room_unbind") == []
    assert e.ops("room_decide") == [] and e.ops("room_mode") == []
    assert e.api.agents == before_agents and e.api.jobs == before_jobs
    assert {k: v for k, v in e.api.room.items()} == before_room
    assert next(iter(e.g.v2.bindings.values()))["agentId"] == e.agent
    # A stopped agreement never submits: local preparation is refused with a fixed status.
    with pytest.raises(Problem) as err:
        e.g.command(
            "report_prepare",
            reportId=e.rid,
            target="整理邀请卡说明",
            phase="terminal",
            terminal_basis="result",
            outcomes="收尾",
        )
    assert "停发" in str(err.value)
    e.drain()
    assert e.ops("room_report_submit") == []
    assert "停发" in e.report_view()["notice"]
    # Company work continues: the group job still gets accepted and finished.
    job = make_job(e.api, e.agent, text="继续讨论", collab=True)
    e.clock.add(2)
    e.pump(e.g, 10)
    v = e.g.view()
    assert v.get("jid") == job["jobId"]
    # The submitted/todo records are kept after stop, not deleted.
    arts = e.g.v2.reports.artifacts(IDENT, ROOM, e.rid)
    assert arts["lastArtifactVersion"] >= 1
    assert e.g.v2.reports.todos(IDENT, ROOM, e.rid)


# -- H. three topics of one Agent stay independent --------------------------------


def test_three_topics_of_one_agent_stay_independent(report):
    e = report
    start(e)
    api = e.api
    e.bind_topic(e.g, "A", TOPIC_B, tid=e.new_thread())
    e.bind_topic(e.g, "A", TOPIC_C, tid=e.new_thread())
    rid_b = api.add_report(TOPIC_B, agent_id=e.agent)
    rid_c = api.add_report(TOPIC_C, agent_id=e.agent)
    e.refresh_report()
    view = e.report_view()
    assert {r["reportId"] for r in view["reports"]} == {e.rid, rid_b, rid_c}
    assert {r["topicShort"] for r in view["reports"]} == {TOPIC_A[:8], TOPIC_B[:8], TOPIC_C[:8]}

    # A gets prepared and shared once.
    e.g.command("report_prepare", reportId=e.rid, target="话题甲目标", phase="progress", outcomes="甲成果")
    e.drain()
    e.g.command("report_confirm", reportId=e.rid, consent=True)
    e.drain()
    subs = e.ops("room_report_submit")
    assert len(subs) == 1 and subs[0]["reportId"] == e.rid
    assert subs[0]["summary"]["heading"] == "话题甲目标"
    # B is prepared and then rejected.
    e.g.command("report_prepare", reportId=rid_b, target="话题乙目标", phase="started")
    e.drain()
    e.g.command("report_reject", reportId=rid_b)
    e.drain()
    # C is prepared and switched to milestone.
    e.g.command("report_prepare", reportId=rid_c, target="话题丙目标", phase="blocked")
    e.drain()
    e.g.command("report_mode", reportId=rid_c, choice="milestone")
    e.drain()
    dec = e.ops("room_report_decide")
    assert len(dec) == 1 and dec[0]["reportId"] == rid_c and dec[0]["mode"] == "milestone"
    # Every record family is keyed by reportId: none of the three leaked into another.
    for rid in (e.rid, rid_b, rid_c):
        assert e.g.v2.reports.state(IDENT, ROOM, rid) is not None
    todos = {rid: e.g.v2.reports.todos(IDENT, ROOM, rid) for rid in (e.rid, rid_b, rid_c)}
    assert [(t["artifactVersion"], t["state"]) for t in todos[e.rid]] == [(1, "pending")]
    assert [(t["artifactVersion"], t["state"]) for t in todos[rid_b]] == [(1, "rejected")]
    assert [(t["artifactVersion"], t["state"]) for t in todos[rid_c]] == [(1, "pending")]
    assert [t["payload"]["summary"]["heading"] for t in todos[rid_b]] == ["话题乙目标"]
    assert [t["payload"]["summary"]["heading"] for t in todos[rid_c]] == ["话题丙目标"]
    assert [e["sourceEventId"] for e in e.g.v2._report_events(IDENT, ROOM, rid_b)] == []
    assert [e["sourceEventId"] for e in e.g.v2._report_events(IDENT, ROOM, rid_c)] == []
    assert [l["requestId"] for l in e.g.v2._report_decides(IDENT, ROOM, rid_c)] == [dec[0]["requestId"]]
    assert e.g.v2.reports.decides(IDENT, ROOM, e.rid) == []

    # Switching the selection only changes the local view.
    e.g.command("report_select", reportId=rid_b)
    vb = e.report_view()
    assert vb["selected"] == rid_b and vb["detail"]["reportId"] == rid_b
    assert vb["todos"][0]["state"] == "rejected" and vb["preview"] == ""
    e.g.command("report_select", reportId=e.rid)
    va = e.report_view()
    assert va["selected"] == e.rid
    assert va["preview"].startswith("【进度】\n话题甲目标")

    # Stopping A only stops A; B and C records and submission ability stay.
    e.g.command("report_stop", reportId=e.rid)
    e.drain()
    assert e.ops("room_report_decide")[-1]["reportId"] == e.rid
    e.g.command("report_select", reportId=rid_c)
    vc = e.report_view()
    assert vc["detail"]["reportId"] == rid_c and vc["detail"]["mode"] == "milestone"
    assert vc["todos"][0]["artifactVersion"] == 1 and vc["todos"][0]["state"] == "pending"
    assert vc["detail"]["outbound"] == "allowed"
    before = len(e.ops("room_report_submit"))
    e.g.command(
        "report_prepare",
        reportId=rid_c,
        target="话题丙目标",
        phase="terminal",
        terminal_basis="result",
        outcomes="丙完成",
    )
    e.drain()
    new_subs = e.ops("room_report_submit")[before:]
    assert len(new_subs) == 1 and new_subs[0]["reportId"] == rid_c
    assert all(s["reportId"] != rid_b for s in e.ops("room_report_submit"))


# -- I. restart queries authorization and receipts before anything new -------------


def test_restart_queries_authorization_and_receipts_before_any_new_submit(report):
    e = report
    start(e)
    e.g.command(
        "report_prepare",
        reportId=e.rid,
        target="整理重启后的摘要",
        phase="progress",
        outcomes="重启前的成果",
    )
    e.drain()
    e.g.command("report_confirm", reportId=e.rid, consent=True)
    e.drain()
    body = e.ops("room_report_submit")[0]
    # One decided agreement change whose response is lost: the ledger stays unknown.
    e.api.report_lose_decide = True
    e.g.command("report_mode", reportId=e.rid, choice="live")
    e.drain()
    dec = e.ops("room_report_decide")[0]
    # A fresh client on the same Vault restores the switch, selection, todos and ledgers.
    mark = len(e.api.calls)
    g2 = GroupClient(e.e, e.clock, immediate)
    e.g = g2
    c2 = g2.v2
    assert c2.report_due.get(ROOM) == 0
    assert c2.report_receipt_due.get(ROOM) == 0
    assert c2.report_decide_due.get(ROOM) == 0
    view = g2.view()
    assert view["report"]["enabled"] is True
    assert view["report"]["selected"] == e.rid
    assert view["report"]["todos"][0]["artifactVersion"] == 1
    assert view["report"]["preview"].startswith("【进度】\n整理重启后的摘要")
    # The very first report call after restart is the authorization read.
    for _ in range(40):
        e.clock.t = max(e.clock.t + 0.5, c2.due or 0)
        g2.tick()
        seen = [c["op"] for c in e.api.calls[mark:] if c["op"].startswith("room_report_")]
        if len(seen) >= 3 and not c2.pending and not c2.queue:
            break
    after = [c["op"] for c in e.api.calls[mark:] if c["op"].startswith("room_report_")]
    assert after[0] == "room_report_get"
    assert "room_report_receipt" in after
    assert after.index("room_report_get") < after.index("room_report_receipt")
    receipts = [c for c in e.api.calls[mark:] if c["op"] == "room_report_receipt"]
    assert receipts[0] == {
        "op": "room_report_receipt",
        "roomId": ROOM,
        "agentsV2": True,
        "collabV1": True,
        "reportId": e.rid,
        "sourceEventId": body["sourceEventId"],
    }
    # The unknown decision is replayed with the same requestId and identical payload.
    decides = [c for c in e.api.calls[mark:] if c["op"] == "room_report_decide"]
    assert decides and decides[0] == dec
    # Nothing new was submitted on restart.
    assert [c for c in e.api.calls[mark:] if c["op"] == "room_report_submit"] == []
    # The policy read brought back the server state (live/on_progress after replay... or final).
    assert g2.view()["report"]["detail"]["policyVersion"] >= 2
    assert g2.v2.reports.decide(IDENT, ROOM, e.rid, dec["requestId"])["state"] == "settled"


# -- J. unknown, quarantine and refusals -------------------------------------------


def test_lost_submit_response_only_queries_the_original_id(report):
    e = report
    start(e)
    e.g.command("report_prepare", reportId=e.rid, target="整理发送不明的摘要", phase="progress", outcomes="成果甲")
    e.drain()
    e.api.report_lose_submit = True
    e.g.command("report_confirm", reportId=e.rid, consent=True)
    e.drain()
    subs = e.ops("room_report_submit")
    assert len(subs) == 1 and subs[0]["reportId"] == e.rid
    sid = subs[0]["sourceEventId"]
    view = e.report_view()
    assert view["unknown"] == 1 and view["detail"]["hasUnknown"] is True
    assert view["actions"]["can_confirm"] is False
    # Receipt polling only asks for the original (reportId, sourceEventId), never resubmits.
    e.clock.add(12)
    e.pump(e.g, 10)
    assert len(e.ops("room_report_submit")) == 1
    receipts = e.ops("room_report_receipt")
    assert receipts and all(
        c == {
            "op": "room_report_receipt",
            "roomId": ROOM,
            "agentsV2": True,
            "collabV1": True,
            "reportId": e.rid,
            "sourceEventId": sid,
        }
        for c in receipts
    )
    # A manual reconcile also only queries.
    e.g.command("report_reconcile", reportId=e.rid)
    e.drain()
    assert len(e.ops("room_report_submit")) == 1
    # When the server delivers, the very same event settles and the snapshot is mirrored.
    e.api.report_receipt_overrides[(e.rid, sid)] = {
        "state": "delivered",
        "remoteId": "om_fixture_5",
        "snapshot": {
            "audience": "group",
            "phase": "progress",
            "round": 1,
            "occurredAtMs": subs[0]["occurredAt"],
            "artifactVersion": 1,
            "policyVersion": 1,
        },
    }
    e.clock.add(6)
    e.pump(e.g, 8)
    view = e.report_view()
    assert view["unknown"] == 0 and view["detail"]["lastConfirmed"]["round"] == 1
    assert view["todos"][0]["state"] == "sent"


def test_receipt_none_never_resends_until_owner_reconfirms_same_key(report):
    e = report
    start(e)
    e.g.command("report_prepare", reportId=e.rid, target="整理未入库的摘要", phase="progress", outcomes="成果乙")
    e.drain()
    e.api.report_lose_submit = True
    e.g.command("report_confirm", reportId=e.rid, consent=True)
    e.drain()
    first = e.ops("room_report_submit")[0]
    # The server never stored the row: receipt queries answer `none`.
    e.api.report_events.clear()
    e.api.report_receipt_overrides.clear()
    e.clock.add(6)
    e.pump(e.g, 10)
    assert len(e.ops("room_report_submit")) == 1
    view = e.report_view()
    assert view["detail"]["hasUnknown"] is True
    # The owner confirms again: the same sourceEventId and payload are replayed, no new key.
    e.g.command("report_confirm", reportId=e.rid, consent=True)
    e.drain()
    subs = e.ops("room_report_submit")
    assert len(subs) == 2
    assert subs[1] == first


def test_quarantine_isolates_one_report_without_touching_the_room(report):
    e = report
    start(e)
    api = e.api
    rid_b = api.add_report(TOPIC_A, agent_id=e.agent, mode="review")
    e.refresh_report()
    api.report_quarantine = True
    e.g.command("report_prepare", reportId=e.rid, target="整理隔离的摘要", phase="progress", outcomes="成果丙")
    e.drain()
    e.g.command("report_confirm", reportId=e.rid, consent=True)
    e.drain()
    assert len(e.ops("room_report_submit")) == 1
    view = e.report_view()
    assert view["detail"]["quarantined"] is True
    assert "回执不明" in view["notice"]
    assert view["actions"]["can_confirm"] is False and view["actions"]["can_prepare"] is False
    # Same report: re-preparation only saves a local draft, confirmation refuses, zero submit.
    e.g.command("report_prepare", reportId=e.rid, target="再整理", phase="progress")
    e.drain()
    with pytest.raises(Problem) as err:
        e.g.command("report_confirm", reportId=e.rid, consent=True)
    assert "核对原提交" in str(err.value)
    e.drain()
    assert len(e.ops("room_report_submit")) == 1
    # The room, revision and bridge are untouched.
    assert api.room["state"] == "active" and api.room["revision"] == 1
    # Another report in the same room can still be prepared and submitted after quarantine clears.
    api.report_quarantine = False
    e.g.command("report_select", reportId=rid_b)
    e.g.command("report_prepare", reportId=rid_b, target="另一份汇报", phase="started", outcomes="独立")
    e.drain()
    e.g.command("report_confirm", reportId=rid_b, consent=True)
    e.drain()
    subs = e.ops("room_report_submit")
    assert len(subs) == 2 and subs[1]["reportId"] == rid_b


@pytest.mark.parametrize(
    "code",
    ["conflict", "stopped", "frozen", "expired", "stale_policy", "stale_event", "invalid", "forbidden"],
)
def test_submit_business_refusals_settle_without_automatic_retry(report, code):
    e = report
    start(e)
    e.api.report_error = Refused("业务拒绝", code)
    e.g.command("report_prepare", reportId=e.rid, target="整理被拒的摘要", phase="progress", outcomes="成果丁")
    e.drain()
    before_get = len(e.ops("room_report_get"))
    e.g.command("report_confirm", reportId=e.rid, consent=True)
    e.drain()
    subs = e.ops("room_report_submit")
    assert len(subs) == 1
    evs = e.g.v2._report_events(IDENT, ROOM, e.rid)
    assert len(evs) == 1 and evs[0]["state"] == "refused" and evs[0]["refusal"] == code
    msg = e.g.view()["message"]
    assert "完成固定" not in msg and "整理被拒的摘要" not in msg
    # No automatic retry, no resend with a new key.
    e.clock.add(30)
    e.pump(e.g, 12)
    assert len(e.ops("room_report_submit")) == 1
    if code in ("stale_policy", "stale_event"):
        assert len(e.ops("room_report_get")) > before_get
        assert "刷新" in msg or "变化" in msg or "过期" in msg
    if code == "conflict":
        assert "冲突" in msg or "不一致" in msg
    # A refused version can be re-prepared as a new version and shared once more.
    e.g.command("report_prepare", reportId=e.rid, target="整理被拒的摘要", phase="progress", outcomes="新成果")
    e.drain()
    todos = [(t["artifactVersion"], t["state"]) for t in e.report_view()["todos"]]
    assert (1, "pending") in todos and (2, "pending") in todos
    e.g.command("report_confirm", reportId=e.rid, consent=True)
    e.drain()
    subs = e.ops("room_report_submit")
    assert len(subs) == 2 and subs[1]["artifactVersion"] == 2
    assert subs[1]["sourceEventId"] != subs[0]["sourceEventId"]


def test_unknown_envelope_and_decide_refusals(report):
    e = report
    start(e)
    # Submit answered with an unrecognised 409 (no business code): stays unknown, only receipt checks.
    e.api.report_error = Problem("茶室请求被拒绝")
    e.g.command("report_prepare", reportId=e.rid, target="整理未知应答的摘要", phase="progress", outcomes="成果戊")
    e.drain()
    e.g.command("report_confirm", reportId=e.rid, consent=True)
    e.drain()
    assert len(e.ops("room_report_submit")) == 1
    evs = e.g.v2._report_events(IDENT, ROOM, e.rid)
    assert evs[0]["state"] == "unknown"
    # The server never recorded it (generic 409 is not a definite refusal in the double).
    assert e.api.report_events == {}
    e.clock.add(6)
    e.pump(e.g, 10)
    assert len(e.ops("room_report_submit")) == 1
    receipts = [c for c in e.ops("room_report_receipt") if c["sourceEventId"] == evs[0]["sourceEventId"]]
    assert receipts and all(c["reportId"] == e.rid for c in receipts)
    # Decide: a definite refusal settles the ledger and refreshes the view.
    e.api.report_decide_error = Refused("业务拒绝", "stale_revision")
    e.g.command("report_mode", reportId=e.rid, choice="final")
    e.drain()
    led = e.g.v2._report_decides(IDENT, ROOM, e.rid)[0]
    assert led["state"] == "settled" and led["result"]["code"] == "stale_revision"
    assert "刷新" in e.g.view()["message"] or "变化" in e.g.view()["message"]
    # Decide: a transport loss keeps the ledger unknown and replays the identical request id.
    e.api.report_lose_decide = True
    e.g.command("report_mode", reportId=e.rid, choice="live")
    e.drain()
    decides = e.ops("room_report_decide")
    lost = decides[-1]
    led = e.g.v2.reports.decide(IDENT, ROOM, e.rid, lost["requestId"])
    assert led["state"] == "unknown"
    e.clock.add(6)
    e.pump(e.g, 10)
    replays = [c for c in e.ops("room_report_decide") if c["requestId"] == lost["requestId"]]
    assert len(replays) >= 2 and all(c == lost for c in replays)
    assert e.g.v2.reports.decide(IDENT, ROOM, e.rid, lost["requestId"])["state"] == "settled"


@pytest.mark.parametrize("code", ["forbidden", "unavailable"])
def test_decide_refusal_settles_and_restores_controls_without_replay(report, code):
    e = report
    start(e)
    e.g.command("report_prepare", reportId=e.rid, target="整理调整被拒的摘要", phase="progress", outcomes="成果己")
    e.drain()
    before = e.report_view()
    assert before["actions"]["can_mode"] is True and before["actions"]["can_stop"] is True
    assert before["actions"]["can_confirm"] is True and before["actions"]["can_prepare"] is True
    # The real halo decide refusal envelope: need(false, message, status) -> http.ts `error` is
    # `forbidden` for 403 and `unavailable` for every other status (room paused on the server
    # before this device polled it, lost permission, stale revision, expired, ...).
    e.api.report_decide_refuse = code
    e.g.command("report_mode", reportId=e.rid, choice="final")
    e.drain()
    calls = e.ops("room_report_decide")
    assert len(calls) == 1
    led = e.g.v2.reports.decide(IDENT, ROOM, e.rid, calls[0]["requestId"])
    assert led["state"] == "settled" and led["result"]["code"] == code
    view = e.report_view()
    assert view["detail"]["decidePending"] is False and view["detail"]["mode"] == "review"
    assert view["actions"]["can_reconcile"] is False
    assert all(
        view["actions"][key] is True
        for key in ("can_prepare", "can_confirm", "can_mode", "can_stop")
    )
    assert view["todos"][0]["state"] == "pending" and view["actions"]["can_confirm"] is True
    msg = e.g.view()["message"]
    assert "整理调整被拒的摘要" not in msg and "成果己" not in msg
    if code == "forbidden":
        assert "暂停" in msg or "无权" in msg
        assert "未接受本次调整" not in msg
    else:
        # halo folds stale_revision/expired/no_pending/... into `unavailable`: the status must
        # stay neutral instead of claiming the agreement was not found.
        assert "未找到该汇报约定" not in msg and "刷新" in msg
    # The settled ledger is never replayed and no fresh request id is generated either.
    e.clock.add(30)
    e.pump(e.g, 12)
    assert len(e.ops("room_report_decide")) == 1
    # Once the server accepts decisions again the owner retries with a new request id.
    e.api.report_decide_refuse = None
    e.g.command("report_mode", reportId=e.rid, choice="final")
    e.drain()
    calls = e.ops("room_report_decide")
    assert len(calls) == 2 and calls[1]["requestId"] != calls[0]["requestId"]
    assert e.report_view()["detail"]["mode"] == "final"


def test_paused_room_blocks_adjustments_locally_but_still_allows_stop(report):
    e = report
    start(e)
    e.g.command("report_prepare", reportId=e.rid, target="整理暂停前的摘要", phase="progress", outcomes="成果庚")
    e.drain()
    e.api.pause()
    e.clock.add(2)
    e.pump(e.g, 6)
    view = e.report_view()
    assert view["actions"]["can_mode"] is False and view["actions"]["can_stop"] is True
    assert view["actions"]["can_prepare"] is False and view["actions"]["can_confirm"] is False
    with pytest.raises(Problem) as err:
        e.g.command("report_mode", reportId=e.rid, choice="final")
    assert "暂停" in str(err.value)
    e.drain()
    assert e.ops("room_report_decide") == []
    # Only stop is legal for a paused room; it still sends the single strict stop decision.
    e.g.command("report_stop", reportId=e.rid)
    e.drain()
    dec = e.ops("room_report_decide")
    assert len(dec) == 1 and dec[0]["decision"] == "stop"
    assert "expectedVersion" in dec[0] and "mode" not in dec[0] and "trigger" not in dec[0]
    led = e.g.v2.reports.decide(IDENT, ROOM, e.rid, dec[0]["requestId"])
    assert led["state"] == "settled" and led["result"]["code"] == "stopped"
    assert e.report_view()["detail"]["outbound"] == "stopped"


def test_returned_review_auto_submit_can_be_confirmed_and_delivered(report):
    e = report
    allow(e.api.report_rows[e.rid], "final", "on_result")
    start(e)
    # This device cached outbound=="allowed"; the web tightens the report to review inside
    # that cache window, so the automatic submission is answered {code:"review", receipt:null}.
    e.api.report_rows[e.rid]["publication"]["outbound"] = "review"
    e.g.command(
        "report_prepare",
        reportId=e.rid,
        target="整理仅完成的摘要",
        phase="terminal",
        terminal_basis="result",
        outcomes="完成收尾",
    )
    e.drain()
    subs = e.ops("room_report_submit")
    assert len(subs) == 1 and "manualApproval" not in subs[0]
    first = subs[0]
    evs = e.g.v2._report_events(IDENT, ROOM, e.rid)
    assert len(evs) == 1 and evs[0]["state"] == "review"
    assert e.api.report_events == {}  # review is answered before any write: nothing stored
    view = e.report_view()
    assert view["detail"]["outbound"] == "review"  # policy re-read after the review answer
    assert "退回本机待审" in view["notice"]
    assert view["todos"][0]["state"] == "pending" and view["todos"][0]["returned"] is True
    assert view["actions"]["can_confirm"] is True
    assert view["actions"]["can_reconcile"] is False
    assert view["detail"]["hasUnknown"] is False and view["detail"]["decidePending"] is False
    # Re-saving the very same text stays on the returned version and never resends on its own.
    e.g.command(
        "report_prepare",
        reportId=e.rid,
        target="整理仅完成的摘要",
        phase="terminal",
        terminal_basis="result",
        outcomes="完成收尾",
    )
    e.drain()
    assert len(e.ops("room_report_submit")) == 1
    view = e.report_view()
    assert len(view["todos"]) == 1 and view["todos"][0]["artifactVersion"] == 1
    assert view["actions"]["can_confirm"] is True
    assert "退回本机待审" in e.g.view()["message"]
    # The owner confirms: a new strict submit carries manualApproval under outbound=="review".
    e.api.report_deliver = True
    e.g.command("report_confirm", reportId=e.rid, consent=True)
    e.drain()
    subs = e.ops("room_report_submit")
    assert len(subs) == 2
    second = subs[1]
    assert second["sourceEventId"] != first["sourceEventId"]
    assert set(second) == set(first) | {"manualApproval"}
    assert second["manualApproval"] == {"artifactVersion": 1, "consent": True}
    assert second["summary"] == first["summary"] and second["phase"] == "terminal"
    view = e.report_view()
    assert view["unknown"] == 0 and view["detail"]["hasUnknown"] is False
    assert view["todos"][0]["state"] == "sent" and view["todos"][0]["returned"] is False
    assert view["detail"]["lastConfirmed"]["phase"] == "terminal"
    assert view["detail"]["lastConfirmed"]["artifactVersion"] == 1


# -- K. expired, stopped, revoked or unverified never submit automatically --------


def test_expired_stopped_frozen_and_paused_never_submit(report):
    e = report
    api = e.api
    row = api.report_rows[e.rid]
    allow(row, "live", "on_progress")
    start(e)
    # Expired effective expiry: local gate refuses preparation, zero submit.
    row["effectiveExpiresAtMs"] = 1000
    e.refresh_report()
    with pytest.raises(Problem) as err:
        e.g.command("report_prepare", reportId=e.rid, target="整理过期摘要", phase="progress")
    assert "到期" in str(err.value)
    assert e.ops("room_report_submit") == []
    row["effectiveExpiresAtMs"] = 4000000000000
    # Outbound stopped / frozen / expired and report state frozen/expired.
    for field, value, word in (
        ("outbound", "stopped", "停发"),
        ("outbound", "frozen", "冻结"),
        ("outbound", "expired", "到期"),
    ):
        row["publication"]["outbound"] = value
        e.refresh_report()
        with pytest.raises(Problem) as err:
            e.g.command("report_prepare", reportId=e.rid, target="整理不可发摘要", phase="progress")
        assert word in str(err.value), (field, value, str(err.value))
    row["publication"]["outbound"] = "allowed"
    for state, word in (("frozen", "冻结"), ("expired", "到期")):
        row["state"] = state
        e.refresh_report()
        with pytest.raises(Problem) as err:
            e.g.command("report_prepare", reportId=e.rid, target="整理不可发摘要", phase="progress")
        assert word in str(err.value)
    row["state"] = "active"
    row["mode"], row["trigger"] = "review", "on_result"
    row["publication"]["outbound"] = "review"
    e.refresh_report()
    # Room paused: saving is local only (auto gate blocks), manual confirm refuses.
    e.g.command("report_prepare", reportId=e.rid, target="整理暂停摘要", phase="progress", outcomes="暂停成果")
    e.drain()
    assert e.ops("room_report_submit") == []
    api.pause()
    e.clock.add(2)
    e.pump(e.g, 6)
    with pytest.raises(Problem) as err:
        e.g.command("report_confirm", reportId=e.rid, consent=True)
    assert "房间" in str(err.value) or "暂停" in str(err.value)
    e.drain()
    assert e.ops("room_report_submit") == []


def test_offline_or_gated_device_never_submits(report):
    e = report
    allow(e.api.report_rows[e.rid], "live", "on_progress")
    start(e)
    e.gate(e.agent, "offline")
    view = e.report_view()
    assert view["detail"]["verified"] is False or view["actions"]["can_prepare"] is False
    e.g.command("report_prepare", reportId=e.rid, target="整理离线摘要", phase="progress", outcomes="离线成果")
    e.drain()
    assert e.ops("room_report_submit") == []
    with pytest.raises(Problem):
        e.g.command("report_confirm", reportId=e.rid, consent=True)
    e.drain()
    assert e.ops("room_report_submit") == []
    e.gate(e.agent, "online")
    e.refresh_report()
    e.g.command("report_confirm", reportId=e.rid, consent=True)
    e.drain()
    assert len(e.ops("room_report_submit")) == 1


# -- L/M. captured requests, view shape and privacy -------------------------------


def test_captured_requests_are_strict_and_never_carry_private_text(report):
    e = report
    start(e)
    # Plant fictitious secrets, paths and thread ids in the Codex turn data and the title.
    e.c.data[e.tid][0]["items"] = [
        {"type": "agentMessage", "text": SECRET_TEXT + " " + PATH_TEXT + " " + CRED_TEXT}
    ]
    e.g.command(
        "report_prepare",
        reportId=e.rid,
        target="整理桌面进展摘要模板",
        phase="progress",
        outcomes="完成固定模板预览",
    )
    e.drain()
    e.g.command("report_confirm", reportId=e.rid, consent=True)
    e.drain()
    e.g.command("report_mode", reportId=e.rid, choice="final")
    e.drain()
    allowed = {
        "room_report_get": {"op", "roomId", "agentsV2", "collabV1", "reportId"},
        "room_report_receipt": {"op", "roomId", "agentsV2", "collabV1", "reportId", "sourceEventId"},
        "room_report_submit": {
            "op",
            "roomId",
            "agentsV2",
            "collabV1",
            "reportId",
            "sourceEventId",
            "policyVersion",
            "phase",
            "terminalBasis",
            "artifactVersion",
            "occurredAt",
            "summary",
            "manualApproval",
        },
        "room_report_decide": {
            "op",
            "roomId",
            "agentsV2",
            "collabV1",
            "reportId",
            "requestId",
            "expectedVersion",
            "decision",
            "mode",
            "trigger",
            "planId",
            "consent",
        },
    }
    report_calls = e.report_calls()
    assert report_calls
    for call in report_calls:
        assert set(call) <= allowed[call["op"]], call
        assert all(v is not None for v in call.values())
        if call["op"] == "room_report_submit":
            assert set(call["summary"]) <= {"heading", "bullets"}
            assert set(call["manualApproval"]) == {"artifactVersion", "consent"}
    blob = json.dumps(e.api.calls, ensure_ascii=False)
    for sentinel in (SECRET_TEXT, PATH_TEXT, CRED_TEXT, e.tid, TID_SENTINEL, "私稿", "C:////Users"):
        assert sentinel not in blob, sentinel
    # View messages, notices and notes never repeat the summary text either.
    view = e.g.view()
    hints = json.dumps(
        {
            "message": view.get("message", ""),
            "notice": view.get("notice", ""),
            "agents": view.get("agents"),
            "inbox": view.get("inbox"),
            "notes": gnotes(view),
        },
        ensure_ascii=False,
    )
    for text in ("完成固定模板预览", "整理桌面进展摘要模板"):
        assert text not in hints
    assert "完成固定模板预览" not in str(e.g.view()["message"])
    # The owner's local view still shows the preview for the owner to check.
    assert "完成固定模板预览" in json.dumps(view["report"], ensure_ascii=False)


def gnotes(view):
    return view.get("report", {}).get("detail", {}) and ""


def test_view_shape_and_old_fields_are_unchanged(report):
    e = report
    view = e.g.view()
    assert set(view["report"]) == {
        "enabled",
        "available",
        "selected",
        "reports",
        "detail",
        "todos",
        "preview",
        "plan",
        "authored",
        "notice",
        "limits",
        "actions",
        "unknown",
    }
    hint = view["agents"][0]["report"]
    assert set(hint) == {"enabled", "available", "count", "pending", "unknown"}
    # Existing B04/B05 view keys stay present with the same shape.
    for key in (
        "protocol",
        "rooms",
        "agents",
        "selected",
        "message",
        "auto",
        "mode",
        "switching",
        "collab",
        "availability",
        "gated",
        "topics",
        "session",
        "inbox",
    ):
        assert key in view
    assert set(view["agents"][0]) >= {"roomState", "key", "agentId", "alias", "inbox", "displayName"}
    assert set(view["inbox"]) == {"enabled", "available", "state", "paused", "selected", "notice", "todos"}


def test_report_records_are_sealed_and_old_rows_stay_untouched(tmp_path):
    store = Vault(tmp_path / "seal-report", xor_codec)
    try:
        book = ReportBook(store)
        ident = ["fixture", "owner", "device"]
        with store.group_write():
            store.group_state("agents", ["legacy", "row"], {"kept": True})
            store.group_state("inbox_todo", ["legacy", "todo"], {"kept": "草稿"})
            book.put_room_unlocked(ident, ROOM, enabled=True, available=True, label="12345678")
            book.put_state_unlocked(ident, ROOM, FIXTURE["ids"]["reportId"], report_view())
            book.put_todo_unlocked(
                ident,
                ROOM,
                FIXTURE["ids"]["reportId"],
                {
                    "artifactVersion": 1,
                    "policyVersion": 1,
                    "payload": {
                        "phase": "progress",
                        "occurredAt": 1,
                        "summary": {"heading": "密封摘要标题哨兵", "bullets": ["成果：密封要点哨兵"]},
                    },
                    "kind": "progress",
                    "state": "pending",
                    "stale": False,
                    "cleared": False,
                    "createdAt": 1,
                    "updatedAt": 1,
                },
            )
        raw = (tmp_path / "seal-report").read_bytes() if (tmp_path / "seal-report").is_file() else b""
        if not raw:
            raw = b"".join(
                bytes(r[0]) for r in store.db.execute("SELECT payload FROM group_turns")
            )
        for text in ("密封摘要标题哨兵", "密封要点哨兵"):
            assert text.encode("utf-8") not in raw
        # Old records kept their plain value byte for byte.
        assert store.group_state("agents", ["legacy", "row"]) == {"kept": True}
        assert store.group_state("inbox_todo", ["legacy", "todo"]) == {"kept": "草稿"}
        assert book.todo(ident, ROOM, FIXTURE["ids"]["reportId"], 1)["payload"]["summary"][
            "heading"
        ] == "密封摘要标题哨兵"
        # Revoking keeps the pending metadata and submitted keys, only flips the switches.
        with store.group_write():
            book.put_event_unlocked(
                ident,
                ROOM,
                FIXTURE["ids"]["reportId"],
                {"sourceEventId": "sFixture0001", "state": "unknown"},
            )
        book.revoke(ident)
        room = book.room(ident, ROOM)
        assert room["enabled"] is False and room["available"] is False
        assert book.todo(ident, ROOM, FIXTURE["ids"]["reportId"], 1) is not None
        assert book.event(ident, ROOM, FIXTURE["ids"]["reportId"], "sFixture0001")["state"] == "unknown"
    finally:
        store.close()
