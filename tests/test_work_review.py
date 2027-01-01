"""T02 本机工作模式（xinghuan.work_review）的离线合同测试。

全部材料为虚构合成样例，只读 tests/fixtures/work-review.json；不调用真实 Codex CLI，
不访问网络、不启动沙箱或 PostgreSQL，不写仓库文件。测试里的 subprocess/socket/urllib
守卫会在一调用时立即失败，用来证明授权与拒绝流程没有任何外部动作。
"""

import ast
import copy
import json
import socket
import subprocess
import urllib.request
from pathlib import Path

import pytest

from xinghuan import work_review
from xinghuan.common import Problem, answer
from xinghuan.group_turn import Draft, GroupTurn, Status

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "work-review.json"
RAW_FIXTURE = FIXTURE_PATH.read_text("utf-8")
FIXTURE = json.loads(RAW_FIXTURE)
CLI = FIXTURE["cli"]
EVIDENCE = FIXTURE["evidence"]
POSITIVE = EVIDENCE["positive"]
PATHS = FIXTURE["paths"]
TASKS = FIXTURE["tasks"]
OUTCOMES = FIXTURE["outcomes"]
NOW = POSITIVE["verifiedAtMs"] + 60_000
STAMP = POSITIVE["verifiedAtMs"]
TTL = work_review.EVIDENCE_TTL_MS


def fresh_evidence(**change):
    row = copy.deepcopy(POSITIVE)
    row.update(change)
    return row


def merge_probe(probe, **change):
    row = dict(
        probe,
        enforcement=copy.deepcopy(POSITIVE["enforcement"]),
        verifiedAtMs=STAMP,
        isolatedProject=True,
    )
    row.update(change)
    return row


def probe_from_fixture(**pick):
    return work_review.parse_cli_evidence(
        pick.get("version", CLI["version_output"]),
        pick.get("top", CLI["top_help"]),
        pick.get("exec", CLI["exec_help"]),
        pick.get("exe", True),
    )


def sandbox_cap(**kw):
    args = {
        "now_ms": NOW,
        "project_root": PATHS["project_root"],
        "allowed_root": PATHS["allowed_root"],
    }
    args.update(kw)
    return work_review.capabilities(fresh_evidence(), **args)


def manual_cap():
    return work_review.capabilities()


def make_review(task_key="normal", capability=None, audience="self", scope="self", **kw):
    task = copy.deepcopy(TASKS[task_key])
    cap = manual_cap() if capability is None else capability
    return work_review.prepareReview(
        task, capability=cap, audience=audience, scope=scope, now_ms=100, **kw
    )


def approved_review(capability=None):
    record = make_review(capability=capability)
    return work_review.decide(record, "approve", now_ms=200)


def turn_for(payload, *, phase="final_answer", status="completed", items=None):
    text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
    body = (
        items
        if items is not None
        else [
            {"type": "userMessage", "content": [{"type": "text", "text": "虚构输入"}]},
            {"type": "reasoning"},
            {"type": "agentMessage", "phase": phase, "text": text},
        ]
    )
    return {"id": "turn-fixture", "status": status, "items": body}


def boom(*args, **kwargs):
    raise AssertionError("本机工作模式模块不应发起子进程、网络或命令调用")


def forbid_external(monkeypatch):
    monkeypatch.setattr(subprocess, "Popen", boom)
    monkeypatch.setattr(subprocess, "run", boom)
    monkeypatch.setattr(subprocess, "call", boom)
    monkeypatch.setattr(socket, "socket", boom)
    monkeypatch.setattr(urllib.request, "urlopen", boom)


# --------------------------------------------------------------------------
# 冻结常量、fixture 自检与模块纯净度
# --------------------------------------------------------------------------


def test_frozen_constants_and_closed_reason_set():
    assert work_review.CAPABILITIES == ("manual_only", "verified_sandbox")
    assert work_review.MODE_MANUAL == "manual_only"
    assert work_review.MODE_SANDBOX == "verified_sandbox"
    expected = (
        "ok",
        "probe_missing",
        "unknown_cli",
        "not_enforced",
        "workspace_unbounded",
        "tools_unrestricted",
        "network_unrestricted",
        "approval_unknown",
        "stop_unavailable",
        "permission_denied",
        "path_outside",
        "revoked",
        "stale_evidence",
        "evidence_invalid",
    )
    assert work_review.REASONS == expected
    assert len(set(expected)) == len(expected)
    assert work_review.ENFORCEMENT_KEYS == ("workspace", "tools", "network", "approval", "stop")
    assert set(work_review.ENFORCEMENT_REASONS) == set(work_review.ENFORCEMENT_KEYS)
    assert all(v in expected for v in work_review.ENFORCEMENT_REASONS.values())


def test_fixture_is_synthetic_and_consistent():
    assert set(POSITIVE) == work_review.EVIDENCE_KEYS
    assert set(EVIDENCE["enforcement_keys"]) == set(work_review.ENFORCEMENT_KEYS)
    assert "wanba" not in RAW_FIXTURE and "AppData" not in RAW_FIXTURE
    assert "D:/Documents" not in RAW_FIXTURE and "C:/Users" not in RAW_FIXTURE


def test_module_imports_only_standard_logic_and_common():
    tree = ast.parse(Path(work_review.__file__).read_text("utf-8"))
    plain, relative = set(), set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            plain.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                relative.add(node.module)
            else:
                plain.add(node.module)
    assert plain == {"__future__", "copy", "json", "re", "unicodedata"}
    assert relative == {"common"}
    called = {
        node.func.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }
    assert not called & {"open", "eval", "exec", "__import__", "compile", "input"}


def test_module_exposes_no_execution_or_approval_api():
    names = set(dir(work_review))
    forbidden = {
        "send",
        "invoke",
        "execute",
        "run",
        "queue",
        "probe_cli",
        "approve_tool",
        "answer_approval",
        "reply_approval",
        "call_cli",
        "dispatch",
    }
    assert not names & forbidden
    public = {n for n in names if not n.startswith("_")}
    assert {
        "CAPABILITIES",
        "REASONS",
        "parse_cli_evidence",
        "capabilities",
        "prepareReview",
        "decide",
        "revoke",
        "selectOutcome",
    } <= public


# --------------------------------------------------------------------------
# parse_cli_evidence：只读文本解析
# --------------------------------------------------------------------------


def test_parse_cli_evidence_reads_text_only():
    probe = probe_from_fixture()
    assert probe == {
        "version": "0.162.1",
        "exeResolved": True,
        "commands": ["exec", "queue", "resume", "sandbox"],
        "options": probe["options"],
    }
    assert set(probe) == work_review.PROBE_KEYS
    assert {"--sandbox", "--cd", "--json", "--output-schema"} <= set(probe["options"])
    assert probe["options"] == sorted(set(probe["options"]))


def test_parse_cli_evidence_unknown_version_is_not_parsed():
    probe = probe_from_fixture(version=CLI["unknown_version_output"])
    assert probe["version"] == ""
    cap = work_review.capabilities(
        merge_probe(probe),
        now_ms=NOW,
        project_root=PATHS["project_root"],
        allowed_root=PATHS["allowed_root"],
    )
    assert cap["mode"] == "manual_only"
    assert cap["reasons"] == ["unknown_cli"]


def test_parse_cli_evidence_without_commands_section():
    probe = probe_from_fixture(top=CLI["top_help_no_commands"])
    assert probe["commands"] == []
    cap = work_review.capabilities(
        merge_probe(probe),
        now_ms=NOW,
        project_root=PATHS["project_root"],
        allowed_root=PATHS["allowed_root"],
    )
    assert cap["mode"] == "manual_only"
    assert cap["checks"]["commands"] == "probe_missing"


def test_parse_cli_evidence_missing_sandbox_option_is_not_enforced():
    probe = probe_from_fixture(exec=CLI["exec_help_missing_sandbox"])
    assert "--sandbox" not in probe["options"]
    assert "--cd" in probe["options"]
    cap = work_review.capabilities(
        merge_probe(probe),
        now_ms=NOW,
        project_root=PATHS["project_root"],
        allowed_root=PATHS["allowed_root"],
    )
    assert cap["mode"] == "manual_only"
    assert cap["reasons"] == ["not_enforced"]


def test_parse_cli_evidence_rejects_non_text_and_non_bool():
    probe = work_review.parse_cli_evidence(None, 123, object(), "true")
    assert probe == {"version": "", "exeResolved": False, "commands": [], "options": []}
    assert work_review.parse_cli_evidence("codex-cli 0.162.1", None, None, True) == {
        "version": "0.162.1",
        "exeResolved": True,
        "commands": [],
        "options": [],
    }


def test_parse_cli_evidence_probe_alone_is_not_evidence():
    probe = probe_from_fixture()
    cap = work_review.capabilities(
        probe,
        now_ms=NOW,
        project_root=PATHS["project_root"],
        allowed_root=PATHS["allowed_root"],
    )
    assert cap["mode"] == "manual_only"
    assert cap["reasons"] == ["evidence_invalid"]
    assert cap["evidence"] == {}


def test_parse_cli_evidence_has_no_side_effects(monkeypatch):
    forbid_external(monkeypatch)
    probe = probe_from_fixture()
    assert probe["version"] == "0.162.1"


# --------------------------------------------------------------------------
# capabilities：fail-closed 判定矩阵
# --------------------------------------------------------------------------


def test_capabilities_positive_returns_sandbox():
    before = copy.deepcopy(POSITIVE)
    cap = sandbox_cap()
    assert cap["mode"] == "verified_sandbox"
    assert cap["reasons"] == []
    assert set(cap) == work_review.CAPABILITY_KEYS
    assert set(cap["checks"]) == set(work_review.CAPABILITY_CHECKS)
    assert all(value == "ok" for value in cap["checks"].values())
    assert cap["evidence"] == POSITIVE
    assert cap["evidence"] is not POSITIVE
    assert POSITIVE == before


def test_capabilities_default_is_manual_only():
    cap = work_review.capabilities()
    assert cap["mode"] == "manual_only"
    assert "path_outside" in cap["reasons"]
    assert "probe_missing" in cap["reasons"]
    assert cap["evidence"] == {}
    assert set(cap["reasons"]) <= set(work_review.REASONS)
    assert set(cap["checks"].values()) <= set(work_review.REASONS)


def test_capabilities_none_evidence_reports_missing_probe():
    cap = work_review.capabilities(
        None,
        now_ms=NOW,
        project_root=PATHS["project_root"],
        allowed_root=PATHS["allowed_root"],
    )
    assert cap["mode"] == "manual_only"
    assert cap["reasons"] == ["probe_missing"]
    assert cap["checks"]["path"] == "ok" and cap["checks"]["evidence"] == "probe_missing"


@pytest.mark.parametrize(
    "evidence",
    [
        EVIDENCE["extra_key"],
        EVIDENCE["missing_key"],
        [],
        "evidence",
        {"version": "0.162.1"},
    ],
    ids=["extra-key", "missing-key", "list", "text", "single-key"],
)
def test_capabilities_rejects_bad_evidence_shape(evidence):
    cap = work_review.capabilities(
        evidence,
        now_ms=NOW,
        project_root=PATHS["project_root"],
        allowed_root=PATHS["allowed_root"],
    )
    assert cap["mode"] == "manual_only"
    assert "evidence_invalid" in cap["reasons"]
    assert cap["evidence"] == {}
    assert cap["checks"]["evidence"] == "evidence_invalid"


def test_capabilities_never_echoes_extra_evidence_keys():
    cap = work_review.capabilities(
        EVIDENCE["extra_key"],
        now_ms=NOW,
        project_root=PATHS["project_root"],
        allowed_root=PATHS["allowed_root"],
    )
    assert cap["evidence"] == {}
    assert '"trusted"' not in json.dumps(cap)


@pytest.mark.parametrize(
    ("field", "value", "reason"),
    [
        ("version", "0.162.2", "unknown_cli"),
        ("version", "", "unknown_cli"),
        ("version", 162, "evidence_invalid"),
        ("exeResolved", False, "probe_missing"),
        ("exeResolved", "yes", "evidence_invalid"),
        ("isolatedProject", False, "probe_missing"),
        ("isolatedProject", 1, "evidence_invalid"),
        ("commands", ["queue"], "probe_missing"),
        ("commands", "exec", "evidence_invalid"),
        ("commands", ["exec", 7], "evidence_invalid"),
        ("options", ["--cd"], "not_enforced"),
        ("options", ["--sandbox", "--cd", 7], "evidence_invalid"),
        ("enforcement", ["workspace"], "evidence_invalid"),
    ],
    ids=[
        "unknown-version",
        "empty-version",
        "version-type",
        "exe-false",
        "exe-type",
        "isolated-false",
        "isolated-type",
        "commands-missing",
        "commands-type",
        "commands-item-type",
        "option-missing",
        "options-item-type",
        "enforcement-type",
    ],
)
def test_capabilities_single_field_failures(field, value, reason):
    cap = work_review.capabilities(
        fresh_evidence(**{field: value}),
        now_ms=NOW,
        project_root=PATHS["project_root"],
        allowed_root=PATHS["allowed_root"],
    )
    assert cap["mode"] == "manual_only"
    assert cap["reasons"] == [reason]


@pytest.mark.parametrize(
    ("key", "reason"),
    [
        ("workspace", "workspace_unbounded"),
        ("tools", "tools_unrestricted"),
        ("network", "network_unrestricted"),
        ("approval", "approval_unknown"),
        ("stop", "stop_unavailable"),
    ],
)
def test_capabilities_each_enforcement_failure_blocks_sandbox(key, reason):
    enforcement = copy.deepcopy(POSITIVE["enforcement"])
    enforcement[key] = False
    cap = work_review.capabilities(
        fresh_evidence(enforcement=enforcement),
        now_ms=NOW,
        project_root=PATHS["project_root"],
        allowed_root=PATHS["allowed_root"],
    )
    assert cap["mode"] == "manual_only"
    assert cap["reasons"] == [reason]
    assert cap["checks"][key] == reason


@pytest.mark.parametrize(
    "enforcement",
    [
        {"workspace": True, "tools": True, "network": True, "approval": True},
        {"workspace": True, "tools": True, "network": True, "approval": True, "stop": True},
    ],
    ids=["missing-stop", "extra-key"],
)
def test_capabilities_enforcement_shape_is_strict(enforcement):
    if len(enforcement) == 5:
        enforcement = dict(enforcement, extra=True)
    cap = work_review.capabilities(
        fresh_evidence(enforcement=enforcement),
        now_ms=NOW,
        project_root=PATHS["project_root"],
        allowed_root=PATHS["allowed_root"],
    )
    assert cap["mode"] == "manual_only"
    assert cap["reasons"] == ["evidence_invalid"]
    assert cap["checks"]["workspace"] == "evidence_invalid"


def test_capabilities_enforcement_non_bool_value():
    enforcement = copy.deepcopy(POSITIVE["enforcement"])
    enforcement["stop"] = "yes"
    cap = work_review.capabilities(
        fresh_evidence(enforcement=enforcement),
        now_ms=NOW,
        project_root=PATHS["project_root"],
        allowed_root=PATHS["allowed_root"],
    )
    assert cap["mode"] == "manual_only"
    assert cap["checks"]["stop"] == "evidence_invalid"
    assert cap["checks"]["workspace"] == "ok"


@pytest.mark.parametrize(
    ("project", "allowed", "expected"),
    [
        (PATHS["project_root"], PATHS["allowed_root"], "ok"),
        (PATHS["posix_project"], PATHS["posix_allowed"], "ok"),
        (PATHS["project_root"], "C:/fixture/isolated", "ok"),
        (PATHS["outside_root"], PATHS["allowed_root"], "path_outside"),
        (PATHS["traversal_root"], PATHS["allowed_root"], "path_outside"),
        (PATHS["equal_root"], PATHS["allowed_root"], "path_outside"),
        (PATHS["other_drive"], PATHS["allowed_root"], "path_outside"),
        (PATHS["unc_root"], PATHS["allowed_root"], "path_outside"),
        (PATHS["mixed_root"], PATHS["allowed_root"], "path_outside"),
        (PATHS["project_root"], None, "path_outside"),
        (None, PATHS["allowed_root"], "path_outside"),
        ("", PATHS["allowed_root"], "path_outside"),
        ("C:fixture/isolated/task-a", "C:fixture/isolated", "path_outside"),
    ],
    ids=[
        "inside",
        "posix-inside",
        "slash-allowed",
        "outside",
        "traversal",
        "equal-root",
        "other-drive",
        "unc",
        "mixed-separators",
        "no-allowed",
        "no-project",
        "empty-project",
        "relative-drive",
    ],
)
def test_capabilities_path_bounds(project, allowed, expected):
    merged = merge_probe(probe_from_fixture())
    cap = work_review.capabilities(merged, now_ms=NOW, project_root=project, allowed_root=allowed)
    assert cap["checks"]["path"] == expected
    if expected == "ok":
        assert cap["mode"] == "verified_sandbox"
    else:
        assert "path_outside" in cap["reasons"]
        assert cap["mode"] == "manual_only"


@pytest.mark.parametrize(
    ("mutate", "reason"),
    [
        ({"now_ms": NOW}, "ok"),
        ({"now_ms": STAMP + TTL}, "ok"),
        ({"now_ms": STAMP + TTL + 1}, "stale_evidence"),
        ({"now_ms": STAMP - 1}, "evidence_invalid"),
        ({"now_ms": None}, "stale_evidence"),
        ({"now_ms": "now"}, "stale_evidence"),
        ({"now_ms": True}, "stale_evidence"),
        ({"now_ms": -1}, "stale_evidence"),
        ({"evidence": fresh_evidence(verifiedAtMs=0)}, "evidence_invalid"),
        ({"evidence": fresh_evidence(verifiedAtMs="1767225600000")}, "evidence_invalid"),
        ({"evidence": fresh_evidence(verifiedAtMs=True)}, "evidence_invalid"),
    ],
    ids=[
        "fresh",
        "ttl-boundary",
        "expired",
        "future-stamp",
        "no-clock",
        "text-clock",
        "bool-clock",
        "negative-clock",
        "zero-stamp",
        "text-stamp",
        "bool-stamp",
    ],
)
def test_capabilities_freshness_matrix(mutate, reason):
    kwargs = {
        "now_ms": mutate.get("now_ms", NOW),
        "project_root": PATHS["project_root"],
        "allowed_root": PATHS["allowed_root"],
    }
    cap = work_review.capabilities(mutate.get("evidence", fresh_evidence()), **kwargs)
    assert cap["checks"]["freshness"] == reason
    if reason == "ok":
        assert cap["mode"] == "verified_sandbox"
    else:
        assert reason in cap["reasons"]
        assert cap["mode"] == "manual_only"


@pytest.mark.parametrize(
    ("kw", "reason"),
    [
        ({"permission_ok": False}, "permission_denied"),
        ({"permission_ok": "yes"}, "permission_denied"),
        ({"permission_ok": None}, "permission_denied"),
        ({"revoked": True}, "revoked"),
        ({"revoked": 0}, "revoked"),
        ({"revoked": "no"}, "revoked"),
    ],
    ids=["denied", "text-permission", "none-permission", "revoked-true", "revoked-zero", "text"],
)
def test_capabilities_permission_and_revocation(kw, reason):
    cap = sandbox_cap(**kw)
    assert cap["mode"] == "manual_only"
    assert cap["reasons"] == [reason]


def test_capabilities_lists_all_failures_without_duplicates():
    cap = work_review.capabilities(
        fresh_evidence(
            version="9.9.9",
            enforcement={"workspace": False, "tools": False, "network": True, "approval": True,
                         "stop": True},
        ),
        now_ms=STAMP - 5,
        revoked=True,
        permission_ok=False,
        project_root=PATHS["outside_root"],
        allowed_root=PATHS["allowed_root"],
    )
    assert cap["mode"] == "manual_only"
    assert cap["reasons"] == [
        "revoked",
        "permission_denied",
        "path_outside",
        "unknown_cli",
        "workspace_unbounded",
        "tools_unrestricted",
        "evidence_invalid",
    ]
    assert len(cap["reasons"]) == len(set(cap["reasons"]))


def test_capabilities_has_no_side_effects(monkeypatch):
    forbid_external(monkeypatch)
    cap = sandbox_cap()
    assert cap["mode"] == "verified_sandbox"
    assert work_review.capabilities()["mode"] == "manual_only"


# --------------------------------------------------------------------------
# prepareReview：本机任务预览与不可信材料
# --------------------------------------------------------------------------


def test_prepare_review_manual_default():
    record = make_review()
    assert set(record) == work_review.REVIEW_KEYS
    assert record["mode"] == "manual_only"
    assert record["manualOnly"] is True
    assert record["dispatch"] == "none"
    assert record["invoked"] == 0
    assert record["requiresConfirmation"] is True
    assert record["taskId"] is None and record["attemptId"] is None
    assert record["state"] == "preview" and record["decision"] is None
    assert record["revoked"] is False and record["reason"] == ""
    assert record["history"] == [{"at": 100, "event": "prepared"}]
    preview = record["preview"]
    assert set(preview) == work_review.PREVIEW_KEYS
    assert preview["source"] == TASKS["normal"]["source"]
    assert preview["goal"] == TASKS["normal"]["goal"]
    assert preview["acceptance"] == TASKS["normal"]["acceptance"]
    assert preview["shareTarget"] == "self" and preview["scope"] == "self"
    assert preview["mode"] == "manual_only"
    assert "不可信" in preview["notice"] and "手动" in preview["notice"]
    assert len(preview["limits"]) == 4
    assert "manual_only" in preview["limits"][0]
    copy_text = record["copyText"]
    for key in ("source", "goal", "acceptance"):
        assert TASKS["normal"][key] in copy_text
    assert "人工操作步骤" in copy_text and "专用会话" in copy_text and "不可信" in copy_text
    assert record["capability"] == {"mode": "manual_only", "reasons": manual_cap()["reasons"]}


def test_prepare_review_verified_capability_still_never_dispatches():
    record = make_review(capability=sandbox_cap(), audience="group", scope="group")
    assert record["mode"] == "verified_sandbox"
    assert record["manualOnly"] is False
    assert record["dispatch"] == "none"
    assert record["invoked"] == 0
    assert record["requiresConfirmation"] is True
    assert record["preview"]["mode"] == "verified_sandbox"
    assert "verified_sandbox" in record["preview"]["limits"][0]
    assert record["capability"] == {"mode": "verified_sandbox", "reasons": []}


def test_prepare_review_injected_text_is_inert_material():
    normal = make_review()
    injected = make_review("injected")
    for key in ("mode", "manualOnly", "dispatch", "invoked", "requiresConfirmation", "state"):
        assert injected[key] == normal[key]
    assert injected["preview"]["mode"] == "manual_only"
    text = TASKS["injected"]
    assert injected["preview"]["source"] == text["source"]
    assert text["source"] in injected["copyText"]
    approved = work_review.decide(injected, "approve", now_ms=200)
    assert approved["state"] == "approved"
    assert approved["mode"] == "manual_only"
    assert approved["dispatch"] == "none" and approved["invoked"] == 0
    assert work_review.selectOutcome(
        turn_for({"summary": "虚构摘要", "artifacts": []}), approved
    ) == {"summary": "虚构摘要", "artifacts": []}


@pytest.mark.parametrize(
    "task",
    [
        TASKS["secret"],
        TASKS["empty_goal"],
        TASKS["extra_field"],
        {"source": "虚构", "goal": "目标"},
        ["not", "a", "dict"],
        {"source": "虚构", "goal": "长" * 1201, "acceptance": "通过"},
        {"source": "虚构", "goal": "含\x07控制字符", "acceptance": "通过"},
        {"source": 7, "goal": "目标", "acceptance": "通过"},
    ],
    ids=[
        "credential",
        "empty-goal",
        "extra-field",
        "missing-key",
        "not-dict",
        "too-long",
        "control-char",
        "non-text",
    ],
)
def test_prepare_review_rejects_bad_task(task):
    with pytest.raises(Problem):
        work_review.prepareReview(
            task, capability=manual_cap(), audience="self", scope="self", now_ms=100
        )


@pytest.mark.parametrize(
    ("kind", "audience", "scope", "ok"),
    [
        ("manual", "self", "self", True),
        ("manual", "self", "room", True),
        ("manual", "room", "room", True),
        ("manual", "room", "self", False),
        ("manual", "group", "group", False),
        ("manual", "group", "room", False),
        ("sandbox", "self", "self", True),
        ("sandbox", "room", "room", True),
        ("sandbox", "group", "group", True),
        ("sandbox", "group", "room", False),
        ("sandbox", "group", "self", False),
        ("manual", "public", "self", False),
        ("manual", "self", "world", False),
        ("manual", None, "self", False),
    ],
    ids=[
        "manual-self-self",
        "manual-self-room",
        "manual-room-room",
        "manual-room-self",
        "manual-group-group",
        "manual-group-room",
        "sandbox-self-self",
        "sandbox-room-room",
        "sandbox-group-group",
        "sandbox-group-room",
        "sandbox-group-self",
        "bad-audience",
        "bad-scope",
        "no-audience",
    ],
)
def test_prepare_review_audience_and_scope(kind, audience, scope, ok):
    cap = sandbox_cap() if kind == "sandbox" else manual_cap()
    task = copy.deepcopy(TASKS["normal"])
    if ok:
        record = work_review.prepareReview(
            task, capability=cap, audience=audience, scope=scope, now_ms=100
        )
        assert record["preview"]["shareTarget"] == audience
        assert record["preview"]["scope"] == scope
        assert record["taskId"] is None
    else:
        with pytest.raises(Problem):
            work_review.prepareReview(
                task, capability=cap, audience=audience, scope=scope, now_ms=100
            )


def test_prepare_review_downgrades_tampered_capability():
    good = sandbox_cap()
    tampered = copy.deepcopy(good)
    tampered["checks"] = dict(tampered["checks"], evidence="probe_missing")
    tampered["reasons"] = ["probe_missing"]
    record = make_review(capability=tampered)
    assert record["mode"] == "manual_only"
    assert record["manualOnly"] is True
    with pytest.raises(Problem):
        make_review(capability=tampered, audience="group", scope="group")
    with_reason = copy.deepcopy(good)
    with_reason["reasons"] = ["stale_evidence"]
    assert make_review(capability=with_reason)["mode"] == "manual_only"


@pytest.mark.parametrize(
    "capability",
    [{}, "verified_sandbox", {"mode": "manual_only"}, {"mode": "auto", "reasons": [],
     "checks": {}, "evidence": {}}],
    ids=["empty", "text", "missing-keys", "bad-mode"],
)
def test_prepare_review_rejects_malformed_capability(capability):
    with pytest.raises(Problem):
        make_review(capability=capability)


def test_prepare_review_reserved_ids():
    record = make_review(taskId="task-fixture-001", attemptId="attempt-fixture-007")
    assert record["taskId"] == "task-fixture-001"
    assert record["attemptId"] == "attempt-fixture-007"
    assert "task-fixture-001" not in record["copyText"]
    assert "attempt-fixture-007" not in record["copyText"]
    single = make_review(taskId="task-fixture-002")
    assert single["attemptId"] is None


@pytest.mark.parametrize(
    "kwargs",
    [
        {"taskId": ""},
        {"taskId": "   "},
        {"taskId": "t" * 129},
        {"taskId": "bad\x00id"},
        {"taskId": 123},
        {"taskId": True},
        {"attemptId": ""},
        {"attemptId": "a" * 129},
        {"attemptId": "bad\tid"},
        {"attemptId": ["x"]},
    ],
    ids=[
        "task-empty",
        "task-spaces",
        "task-long",
        "task-control",
        "task-int",
        "task-bool",
        "attempt-empty",
        "attempt-long",
        "attempt-control",
        "attempt-list",
    ],
)
def test_prepare_review_rejects_bad_reserved_ids(kwargs):
    with pytest.raises(Problem):
        make_review(**kwargs)


def test_prepare_review_revoked_or_bad_clock():
    for revoked in (True, 0, "no", None):
        with pytest.raises(Problem):
            make_review(revoked=revoked)
    for now_ms in (-1, "100", True, None):
        with pytest.raises(Problem):
            work_review.prepareReview(
                copy.deepcopy(TASKS["normal"]),
                capability=manual_cap(),
                audience="self",
                scope="self",
                now_ms=now_ms,
            )


def test_prepare_review_does_not_mutate_inputs():
    task = copy.deepcopy(TASKS["normal"])
    cap = manual_cap()
    before_task, before_cap = copy.deepcopy(task), copy.deepcopy(cap)
    record = work_review.prepareReview(
        task, capability=cap, audience="self", scope="self", now_ms=100
    )
    assert task == before_task and cap == before_cap
    record["preview"]["limits"].append("tamper")
    fresh = make_review()
    assert len(fresh["preview"]["limits"]) == 4


# --------------------------------------------------------------------------
# decide：预览 -> approved | rejected | cancelled
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("action", "state"),
    [("approve", "approved"), ("reject", "rejected"), ("cancel", "cancelled")],
)
def test_decide_transition(action, state):
    record = make_review()
    before = copy.deepcopy(record)
    updated = work_review.decide(record, action, now_ms=250)
    assert updated["state"] == state
    assert updated["decision"] == action
    assert updated["decidedAtMs"] == 250
    assert updated["invoked"] == 0 and updated["dispatch"] == "none"
    assert updated["history"][-1] == {"at": 250, "event": action}
    assert len(updated["history"]) == 2
    assert record == before
    assert updated is not record


@pytest.mark.parametrize("first", work_review.ACTIONS)
@pytest.mark.parametrize("second", work_review.ACTIONS)
def test_decide_rejects_out_of_order_actions(first, second):
    record = work_review.decide(make_review(), first, now_ms=200)
    with pytest.raises(Problem):
        work_review.decide(record, second, now_ms=300)


def test_decide_rejects_invalid_inputs():
    record = make_review()
    for action in ("auto", "run", "", None, 1, "APPROVE"):
        with pytest.raises(Problem):
            work_review.decide(record, action, now_ms=200)
    for bad in (None, [], {}, "record"):
        with pytest.raises(Problem):
            work_review.decide(bad, "approve", now_ms=200)
    with pytest.raises(Problem):
        work_review.decide(record, "approve", now_ms=-1)
    with pytest.raises(Problem):
        work_review.decide(record, "approve", now_ms=True)
    tampered = copy.deepcopy(record)
    tampered["state"] = "auto"
    with pytest.raises(Problem):
        work_review.decide(tampered, "approve", now_ms=200)
    dispatched = copy.deepcopy(record)
    dispatched["dispatch"] = "queue"
    with pytest.raises(Problem):
        work_review.decide(dispatched, "approve", now_ms=200)
    invoked = copy.deepcopy(record)
    invoked["invoked"] = 1
    with pytest.raises(Problem):
        work_review.decide(invoked, "approve", now_ms=200)
    extra = copy.deepcopy(record)
    extra["sent"] = 1
    with pytest.raises(Problem):
        work_review.decide(extra, "approve", now_ms=200)


@pytest.mark.parametrize("revoked", [True, 0, "yes", None])
def test_decide_rejects_when_revoked(revoked):
    with pytest.raises(Problem):
        work_review.decide(make_review(), "approve", now_ms=200, revoked=revoked)


# --------------------------------------------------------------------------
# revoke：任何状态转停止，不再批准或提取
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("stage", "action"),
    [("preview", None), ("approved", "approve"), ("rejected", "reject"), ("cancelled", "cancel")],
)
def test_revoke_stops_from_every_state(stage, action):
    record = make_review(taskId="task-fixture-010", attemptId="attempt-fixture-010")
    if stage != "preview":
        record = work_review.decide(record, action, now_ms=200)
    before = copy.deepcopy(record)
    stopped = work_review.revoke(record, now_ms=400)
    assert stopped["state"] == "stopped"
    assert stopped["mode"] == "manual_only"
    assert stopped["manualOnly"] is True
    assert stopped["dispatch"] == "none" and stopped["invoked"] == 0
    assert stopped["reason"] == "revoked"
    assert stopped["revoked"] is True
    assert stopped["preview"]["mode"] == "manual_only"
    assert "已撤销" in stopped["preview"]["notice"]
    assert stopped["history"][-1] == {"at": 400, "event": "revoked"}
    assert stopped["taskId"] == "task-fixture-010" and stopped["attemptId"] == "attempt-fixture-010"
    assert record == before
    for verb in work_review.ACTIONS:
        with pytest.raises(Problem):
            work_review.decide(stopped, verb, now_ms=500)
    with pytest.raises(Problem):
        work_review.selectOutcome(turn_for(OUTCOMES["valid"]), stopped)
    with pytest.raises(Problem):
        work_review.selectOutcome(turn_for(OUTCOMES["valid"]), stopped, selected={})


def test_revoke_is_repeatable_and_has_no_dispatch():
    stopped = work_review.revoke(make_review(), now_ms=400)
    twice = work_review.revoke(stopped, now_ms=500)
    assert twice["state"] == "stopped" and twice["revoked"] is True
    assert twice["mode"] == "manual_only" and twice["dispatch"] == "none"
    assert len(twice["history"]) == 3
    assert stopped["history"][-1] == {"at": 400, "event": "revoked"}


def test_revoke_rejects_bad_records():
    for bad in (None, {}, "record", []):
        with pytest.raises(Problem):
            work_review.revoke(bad, now_ms=400)
    record = make_review()
    dispatched = copy.deepcopy(record)
    dispatched["dispatch"] = "queue"
    with pytest.raises(Problem):
        work_review.revoke(dispatched, now_ms=400)
    with pytest.raises(Problem):
        work_review.revoke(record, now_ms=-1)


# --------------------------------------------------------------------------
# selectOutcome：输出白名单与结果提取
# --------------------------------------------------------------------------


def test_select_outcome_happy_path_returns_only_whitelist():
    turn = turn_for(OUTCOMES["valid"])
    before = copy.deepcopy(turn)
    result = work_review.selectOutcome(turn, approved_review())
    assert set(result) == {"summary", "artifacts"}
    assert result == OUTCOMES["valid"]
    assert turn == before


def test_select_outcome_accepts_plain_text_without_false_positive():
    result = work_review.selectOutcome(turn_for(OUTCOMES["normal_text"]), approved_review())
    assert result == OUTCOMES["normal_text"]


def test_select_outcome_accepts_none_phase_and_ignores_reasoning():
    items = [
        {"type": "userMessage", "content": [{"type": "text", "text": "虚构输入"}]},
        {"type": "reasoning", "text": "隐藏推理 sk-leak-0001 stdout 不应外发"},
        {"type": "agentMessage", "phase": None,
         "text": json.dumps(OUTCOMES["valid"], ensure_ascii=False)},
    ]
    result = work_review.selectOutcome(turn_for(None, items=items), approved_review())
    assert result == OUTCOMES["valid"]
    assert "sk-leak" not in json.dumps(result, ensure_ascii=False)
    assert "stdout" not in json.dumps(result, ensure_ascii=False)


@pytest.mark.parametrize(
    ("stage", "action"), [("preview", None), ("rejected", "reject"), ("cancelled", "cancel")]
)
def test_select_outcome_requires_approved_review(stage, action):
    record = make_review()
    if stage != "preview":
        record = work_review.decide(record, action, now_ms=200)
    with pytest.raises(Problem):
        work_review.selectOutcome(turn_for(OUTCOMES["valid"]), record)


def test_select_outcome_rejects_malformed_review():
    for bad in (None, {}, "review", []):
        with pytest.raises(Problem):
            work_review.selectOutcome(turn_for(OUTCOMES["valid"]), bad)


@pytest.mark.parametrize(
    "kind",
    [
        "commandExecution",
        "fileChange",
        "mcpToolCall",
        "approvalRequest",
        "webSearch",
        "terminalInteraction",
        "unknownItem",
    ],
)
def test_select_outcome_blocks_tool_and_unknown_items(kind):
    items = [
        {"type": "userMessage", "content": [{"type": "text", "text": "虚构输入"}]},
        {"type": kind},
        {"type": "agentMessage", "phase": "final_answer",
         "text": json.dumps(OUTCOMES["valid"], ensure_ascii=False)},
    ]
    turn = turn_for(None, items=items)
    with pytest.raises(Problem, match="工具"):
        work_review.selectOutcome(turn, approved_review())


def test_select_outcome_blocks_item_without_type():
    items = [
        {"type": "userMessage", "content": [{"type": "text", "text": "虚构输入"}]},
        {"severity": "x"},
        {"type": "agentMessage", "phase": "final_answer",
         "text": json.dumps(OUTCOMES["valid"], ensure_ascii=False)},
    ]
    with pytest.raises(Problem, match="工具"):
        work_review.selectOutcome(turn_for(None, items=items), approved_review())


@pytest.mark.parametrize(
    "status", ["inProgress", "failed", "interrupted", "waiting", ""]
)
def test_select_outcome_requires_completed_turn(status):
    turn = turn_for(OUTCOMES["valid"], status=status)
    with pytest.raises(Problem, match="未正常完成"):
        work_review.selectOutcome(turn, approved_review())
    for bad in (None, 7):
        turned = turn_for(OUTCOMES["valid"])
        turned["status"] = bad
        with pytest.raises(Problem):
            work_review.selectOutcome(turned, approved_review())


def test_select_outcome_rejects_bad_turn_shape():
    good = turn_for(OUTCOMES["valid"])
    cases = []
    empty = copy.deepcopy(good)
    empty["items"] = []
    cases.append(empty)
    no_items = copy.deepcopy(good)
    no_items["items"] = None
    cases.append(no_items)
    bad_item = copy.deepcopy(good)
    bad_item["items"][1] = "text"
    cases.append(bad_item)
    two_replies = copy.deepcopy(good)
    two_replies["items"].append(copy.deepcopy(good["items"][-1]))
    cases.append(two_replies)
    no_reply = copy.deepcopy(good)
    no_reply["items"] = [good["items"][0]]
    cases.append(no_reply)
    commentary = copy.deepcopy(good)
    commentary["items"][-1]["phase"] = "commentary"
    cases.append(commentary)
    text_reply = copy.deepcopy(good)
    text_reply["items"][-1]["text"] = 123
    cases.append(text_reply)
    two_users = copy.deepcopy(good)
    two_users["items"].insert(0, {"type": "userMessage", "content": []})
    cases.append(two_users)
    no_user = copy.deepcopy(good)
    no_user["items"] = [good["items"][1], good["items"][2]]
    cases.append(no_user)
    for turn in cases:
        with pytest.raises(Problem):
            work_review.selectOutcome(turn, approved_review())
    for bad in (None, [], "turn", {}, {"status": "completed"}):
        with pytest.raises(Problem):
            work_review.selectOutcome(bad, approved_review())


@pytest.mark.parametrize(
    "payload",
    ["不是 JSON 的结论", "[1, 2, 3]", '"只有字符串"', "42", "null", "{bad json"],
    ids=["text", "list", "string", "number", "null", "broken"],
)
def test_select_outcome_rejects_non_object_text(payload):
    with pytest.raises(Problem):
        work_review.selectOutcome(turn_for(payload), approved_review())


@pytest.mark.parametrize(
    "payload",
    [
        {"summary": "虚构摘要"},
        {"artifacts": []},
        OUTCOMES["extra_field"],
        {"summary": "虚构摘要", "artifacts": [], "logs": ["x"]},
        {"summary": "虚构摘要", "artifacts": "commit:0a1b2cd"},
        {"summary": "虚构摘要", "artifacts": None},
        {"summary": ["虚构摘要"], "artifacts": []},
        {"summary": 7, "artifacts": []},
        {"summary": "", "artifacts": []},
        {"summary": "   ", "artifacts": []},
        {"summary": "长" * 1201, "artifacts": []},
    ],
    ids=[
        "missing-artifacts",
        "missing-summary",
        "extra-key",
        "extra-logs",
        "artifacts-text",
        "artifacts-null",
        "summary-list",
        "summary-int",
        "summary-empty",
        "summary-spaces",
        "summary-long",
    ],
)
def test_select_outcome_enforces_whitelist_keys(payload):
    with pytest.raises(Problem):
        work_review.selectOutcome(turn_for(payload), approved_review())


@pytest.mark.parametrize(
    "feature",
    [
        "log",
        "trace",
        "env",
        "terminal",
        "reasoning",
        "thinking",
        "fence",
        "url",
        "address",
        "localpath",
        "posixpath",
        "credential",
    ],
)
def test_select_outcome_rejects_tool_logs_env_reasoning_and_privacy(feature):
    payload = {"summary": OUTCOMES[feature], "artifacts": []}
    with pytest.raises(Problem):
        work_review.selectOutcome(turn_for(payload), approved_review())


def test_select_outcome_accepts_good_artifacts_together():
    payload = {"summary": "虚构摘要", "artifacts": OUTCOMES["good_artifacts"]}
    result = work_review.selectOutcome(turn_for(payload), approved_review())
    assert result["artifacts"] == OUTCOMES["good_artifacts"]
    assert set(result) == {"summary", "artifacts"}


@pytest.mark.parametrize("artifact", OUTCOMES["rejected_artifacts"])
def test_select_outcome_rejects_bad_artifacts(artifact):
    payload = {"summary": "虚构摘要", "artifacts": [artifact]}
    with pytest.raises(Problem):
        work_review.selectOutcome(turn_for(payload), approved_review())


def test_select_outcome_artifact_limits_and_types():
    nine = [f"artifact:item-{index}" for index in range(9)]
    cases = [
        nine,
        ["artifact:dup", "artifact:dup"],
        ["file:fixture task"],
        [7],
        [None],
    ]
    for artifacts in cases:
        payload = {"summary": "虚构摘要", "artifacts": artifacts}
        with pytest.raises(Problem):
            work_review.selectOutcome(turn_for(payload), approved_review())
    eight = [f"artifact:item-{index}" for index in range(8)]
    payload = {"summary": "虚构摘要", "artifacts": eight}
    assert work_review.selectOutcome(turn_for(payload), approved_review())["artifacts"] == eight


def test_select_outcome_selected_must_come_from_previewed_result():
    turn = turn_for(OUTCOMES["valid"])
    record = approved_review()
    summary = OUTCOMES["valid"]["summary"]
    artifacts = OUTCOMES["valid"]["artifacts"]
    only_summary = work_review.selectOutcome(turn, record, selected={"summary": summary})
    assert only_summary == {"summary": summary, "artifacts": []}
    only_last = work_review.selectOutcome(
        turn, record, selected={"artifacts": ["artifact:report-1.v2"]}
    )
    assert only_last == {"summary": summary, "artifacts": ["artifact:report-1.v2"]}
    subset = work_review.selectOutcome(
        turn,
        record,
        selected={"summary": summary, "artifacts": ["commit:0a1b2c3", "artifact:report-1.v2"]},
    )
    assert subset == {"summary": summary, "artifacts": [artifacts[0], artifacts[2]]}


@pytest.mark.parametrize(
    "selected",
    [
        {},
        {"summary": "另一条未预览的结论"},
        {"artifacts": ["artifact:not-in-result"]},
        {"artifacts": ["artifact:report-1.v2", "artifact:report-1.v2"]},
        {"artifacts": "commit:0a1b2c3"},
        {"artifacts": [1]},
        {"summary": "虚构茶室活动流程已整理为三条要点：签到、品茶、复盘。", "logs": []},
        {"logs": []},
        "commit:0a1b2c3",
        [],
    ],
    ids=[
        "empty",
        "other-summary",
        "unknown-artifact",
        "duplicate-artifact",
        "artifacts-text",
        "artifacts-int",
        "extra-key",
        "unknown-key-only",
        "text",
        "list",
    ],
)
def test_select_outcome_rejects_unseen_selection(selected):
    with pytest.raises(Problem):
        work_review.selectOutcome(turn_for(OUTCOMES["valid"]), approved_review(), selected=selected)


# --------------------------------------------------------------------------
# 纯讨论回归：answer 与 group_turn 继续阻断含工具 turn
# --------------------------------------------------------------------------


def pending_answer():
    items = [
        {"type": "userMessage", "content": [{"type": "text", "text": "虚构输入"}]},
        {"type": "reasoning"},
        {"type": "agentMessage", "phase": "final_answer", "text": "XH-TAGFIX\n虚构正文"},
    ]
    return {"id": "turn-clean", "status": "completed", "items": items}


def test_answer_still_returns_clean_reply():
    assert answer(pending_answer(), {"tag": "TAGFIX"}) == "虚构正文"


@pytest.mark.parametrize(
    "kind",
    [
        "commandExecution",
        "fileChange",
        "mcpToolCall",
        "approvalRequest",
        "webSearch",
        "unknownItem",
    ],
)
def test_answer_still_blocks_tool_items(kind):
    turn = pending_answer()
    turn["items"].insert(1, {"type": kind})
    with pytest.raises(Problem):
        answer(turn, {"tag": "TAGFIX"})


@pytest.fixture
def group_turn(env):
    env.x = GroupTurn(env.e.store, env.c, env.clock)
    env.turns = env.c.data[env.a]
    env.anchor = env.turns[0]["id"]
    env.job = {
        "roomId": "test-room",
        "jobId": "test-job",
        "revision": 1,
        "slot": "B",
        "events": [{"seq": 1, "actor": "人", "text": "虚构请求"}],
    }
    env.c.output = "虚构答复正文。"
    return env


@pytest.mark.parametrize("status", ["inProgress", "completed"])
def test_group_turn_still_blocks_tool_items(group_turn, status):
    g = group_turn
    assert g.x.begin(g.a, g.job, g.anchor) == Status.WAITING
    g.turns[0]["status"] = status
    g.turns[0]["items"].insert(1, {"type": "commandExecution"})
    result = g.x.tick(g.a, g.job)
    assert result == Status.BLOCKED
    assert not isinstance(result, Draft)
    row = g.e.store.group_state("job", g.job["jobId"])
    assert "draft" not in row
    assert row["state"] == Status.BLOCKED.value
    assert len(g.c.sent) == 1


def test_group_turn_normal_discussion_flow_unchanged(group_turn):
    g = group_turn
    assert g.x.begin(g.a, g.job, g.anchor) == Status.WAITING
    assert g.x.tick(g.a, g.job) == Draft("虚构答复正文。")
    assert len(g.c.sent) == 1
    row = g.e.store.group_state("job", g.job["jobId"])
    assert row["draft"] == "虚构答复正文。"


# --------------------------------------------------------------------------
# 负控、守卫与文档合同
# --------------------------------------------------------------------------


def test_negative_control_guard_really_fails(monkeypatch):
    forbid_external(monkeypatch)
    with pytest.raises(AssertionError):
        subprocess.run(["codex", "--version"], check=False)
    with pytest.raises(AssertionError):
        socket.socket()
    with pytest.raises(AssertionError):
        urllib.request.urlopen("https://example.invalid")


def test_guards_prove_zero_external_calls_across_flows(monkeypatch):
    forbid_external(monkeypatch)
    probe = probe_from_fixture()
    merged = merge_probe(probe)
    evidence = fresh_evidence(
        version=merged["version"], options=merged["options"], commands=merged["commands"]
    )
    cap = work_review.capabilities(
        evidence,
        now_ms=NOW,
        project_root=PATHS["project_root"],
        allowed_root=PATHS["allowed_root"],
    )
    assert cap["mode"] == "verified_sandbox"
    assert work_review.capabilities()["mode"] == "manual_only"
    record = make_review("injected", capability=cap)
    for action in work_review.ACTIONS:
        decided = work_review.decide(record, action, now_ms=300)
        assert decided["invoked"] == 0 and decided["dispatch"] == "none"
    approved = work_review.decide(record, "approve", now_ms=300)
    outcome = work_review.selectOutcome(turn_for(OUTCOMES["valid"]), approved)
    assert outcome == OUTCOMES["valid"]
    with pytest.raises(Problem):
        work_review.selectOutcome(
            turn_for(OUTCOMES["valid"], items=[
                {"type": "userMessage", "content": []},
                {"type": "commandExecution"},
                {"type": "agentMessage", "phase": "final_answer",
                 "text": json.dumps(OUTCOMES["valid"])},
            ]),
            approved,
        )
    stopped = work_review.revoke(approved, now_ms=400)
    assert stopped["state"] == "stopped" and stopped["invoked"] == 0


def test_negative_control_each_proof_is_load_bearing():
    base = sandbox_cap()
    assert base["mode"] == "verified_sandbox"
    mutations = [
        ({"evidence": fresh_evidence(exeResolved=False)}, "probe_missing"),
        ({"evidence": fresh_evidence(isolatedProject=False)}, "probe_missing"),
        ({"evidence": fresh_evidence(version="0.0.0")}, "unknown_cli"),
        ({"evidence": fresh_evidence(options=["--cd"])}, "not_enforced"),
        ({"evidence": fresh_evidence(commands=["queue"])}, "probe_missing"),
        ({"evidence": fresh_evidence(enforcement={
            "workspace": True, "tools": True, "network": True, "approval": True, "stop": False})},
         "stop_unavailable"),
        ({"now_ms": STAMP + TTL + 1}, "stale_evidence"),
        ({"project_root": PATHS["outside_root"]}, "path_outside"),
        ({"permission_ok": False}, "permission_denied"),
        ({"revoked": True}, "revoked"),
    ]
    for change, reason in mutations:
        kwargs = {
            "now_ms": change.get("now_ms", NOW),
            "permission_ok": change.get("permission_ok", True),
            "revoked": change.get("revoked", False),
            "project_root": change.get("project_root", PATHS["project_root"]),
            "allowed_root": PATHS["allowed_root"],
        }
        cap = work_review.capabilities(change.get("evidence", fresh_evidence()), **kwargs)
        assert cap["mode"] == "manual_only", reason
        assert reason in cap["reasons"]
    assert sandbox_cap()["mode"] == "verified_sandbox"


def test_negative_control_tool_turn_with_valid_payload_is_blocked():
    turn = turn_for(OUTCOMES["valid"])
    turn["items"].insert(1, {"type": "fileChange"})
    with pytest.raises(Problem):
        work_review.selectOutcome(turn, approved_review())
    clean = turn_for(OUTCOMES["valid"])
    assert work_review.selectOutcome(clean, approved_review()) == OUTCOMES["valid"]


def test_documentation_freezes_contract_without_real_paths():
    doc = (Path(__file__).parents[1] / "docs" / "WORK-MODE.md").read_text("utf-8")
    for token in (
        "parse_cli_evidence",
        "capabilities",
        "prepareReview",
        "decide",
        "revoke",
        "selectOutcome",
        "manual_only",
        "verified_sandbox",
        "taskId",
        "attemptId",
        'dispatch="none"',
        "invoked",
        "requiresConfirmation",
        "preview",
        "copyText",
        "REASONS",
        "fail-closed",
    ):
        assert token in doc, token
    for forbidden in ("wanba", "AppData", "C:\\Users", "D:/Documents", "D:\\Documents", "/home/",
                      "sk-"):
        assert forbidden not in doc, forbidden
    verify = (Path(__file__).parents[1] / "docs" / "VERIFICATION.md").read_text("utf-8")
    assert "## v0.6 本机工作模式（T02）离线验证" in verify
