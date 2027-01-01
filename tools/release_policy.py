"""Single source of truth for R01 release rules: versions, package allowlists, Qt policy,
compatibility matrix declarations and rollback stage order.

Pure standard library and side-effect free: functions only inspect the values passed in.
"""

from fnmatch import fnmatchcase

VERSION_RE = r"^\d+\.\d+\.\d+$"

FORBIDDEN_VERSIONS = ("0.6", "v0.6")


def validate_version(version, pyproject_version):
    """Return Chinese error strings; an empty list means the version is acceptable."""
    import re

    errors = []
    if not isinstance(version, str) or not re.fullmatch(VERSION_RE, version):
        errors.append(f"版本号须为 数字.数字.数字 形式：{version!r}")
        return errors
    if version in FORBIDDEN_VERSIONS or version.startswith("v"):
        errors.append(f"v0.6 只是设计编号，不能作为安装包版本：{version!r}")
    if not isinstance(pyproject_version, str) or pyproject_version != version:
        errors.append(f"xinghuan.VERSION={version!r} 与 pyproject.toml version={pyproject_version!r} 不一致")
    return errors


def artifact_names(version):
    """The four registered artifacts in SHA256SUMS order."""
    return (
        f"XinghuanDuet-{version}-x64.zip",
        f"XinghuanRelay-{version}-x64.zip",
        f"XinghuanDuet-{version}-source.zip",
        f"XinghuanDuet-{version}-x64.msi",
    )


# ---------------------------------------------------------------------------
# Source package allowlist
# ---------------------------------------------------------------------------

SOURCE_BASE_GLOBS = (
    ".gitignore",
    "pyproject.toml",
    "requirements-build.txt",
    "main.py",
    "relay.py",
    "README.md",
)
SOURCE_DIR_GLOBS = (
    "xinghuan/*.py",
    "tools/*.py",
    "tools/*.mts",
    "tools/group_events.json",
    "tests/*.py",
    "docs/*.txt",
    "docs/*.md",
    "docs/star.ico",
    "docs/star.png",
    "docs/licenses/*.txt",
    "server/README.md",
    "server/*.patch",
)


def source_globs():
    return list(SOURCE_BASE_GLOBS) + list(SOURCE_DIR_GLOBS)


FORBIDDEN_SOURCE_PARTS = frozenset(
    {".local", ".ai", "local", "__pycache__", ".venv", ".workbuddy", "build", "dist"}
)
FORBIDDEN_SOURCE_SUFFIXES = frozenset(
    {".db", ".sqlite3", ".key", ".pem", ".env", ".jsonl", ".log", ".xhd", ".lock", ".pyc", ".pyo"}
)
FORBIDDEN_SOURCE_NAMES = frozenset({".env"})


def _glob_matches(rel, pattern):
    if rel.count("/") != pattern.count("/"):
        return False
    return fnmatchcase(rel, pattern)


def source_entry_errors(rel_paths):
    """Validate source-package entry paths against the allowlist and forbidden patterns."""
    errors = []
    globs = source_globs()
    seen = set()
    for raw in rel_paths:
        if not isinstance(raw, str) or not raw:
            errors.append(f"源码包路径无效：{raw!r}")
            continue
        rel = raw.replace("\\", "/")
        if rel.startswith("/") or ".." in rel.split("/") or ":" in rel:
            errors.append(f"源码包路径不是相对路径：{raw}")
            continue
        if rel in seen:
            errors.append(f"源码包路径重复：{rel}")
            continue
        seen.add(rel)
        parts = rel.split("/")
        base = parts[-1]
        suffix = ("." + base.rsplit(".", 1)[-1]).lower() if "." in base and not base.startswith(".") else ""
        if any(p in FORBIDDEN_SOURCE_PARTS for p in parts):
            errors.append(f"源码包含禁止目录：{rel}")
            continue
        if base in FORBIDDEN_SOURCE_NAMES or base.startswith("TMP="):
            errors.append(f"源码包含禁止文件：{rel}")
            continue
        if suffix in FORBIDDEN_SOURCE_SUFFIXES:
            errors.append(f"源码包含禁止后缀：{rel}")
            continue
        if len(parts) >= 2 and parts[0] == "tests" and parts[1] == "fixtures":
            errors.append(f"源码包含 tests/fixtures 测试数据：{rel}")
            continue
        if not any(_glob_matches(rel, g) for g in globs):
            errors.append(f"源码路径不在白名单内：{rel}")
    return errors


# ---------------------------------------------------------------------------
# Executable package (desktop / relay / MSI payload) policy
# ---------------------------------------------------------------------------

DESKTOP_ROOT_ALLOWED = frozenset(
    {"XinghuanDuet.exe", "_internal", "NOTICES.txt", "START.txt", "SCENARIOS.md", "licenses"}
)
RELAY_ROOT_ALLOWED = frozenset(
    {"XinghuanRelay.exe", "_internal", "NOTICES.txt", "RELAY.md", "licenses"}
)

FORBIDDEN_PACKAGE_PARTS = frozenset(
    {"tests", "fixtures", "tools", "__pycache__", ".git", ".venv", ".pytest_cache", ".workbuddy"}
)
FORBIDDEN_PACKAGE_NAMES = frozenset({"rooms.sqlite3", "creator.key", ".env"})
FORBIDDEN_PACKAGE_SUFFIXES = frozenset(
    {".db", ".sqlite3", ".key", ".pem", ".env", ".log", ".jsonl", ".xhd", ".lock", ".pyc", ".pyo"}
)
TEXT_SCAN_SUFFIXES = frozenset({".txt", ".md", ".json", ".jsonl", ".py", ".spec", ".cfg", ".ini"})
TEST_SENTINELS = ("私密哨兵", "隔离暗号天河猫")

QT_REQUIRED_PYD = frozenset({"QtCore", "QtGui", "QtWidgets", "QtNetwork"})
QT_ALLOWED_PYD = frozenset({"QtCore", "QtGui", "QtWidgets", "QtNetwork", "QtSvg"})
QT_REQUIRED_DLL = ("Core", "Gui", "Widgets", "Network", "Svg")
# Observed with the pinned PySide6-Essentials 6.12.1 / PyInstaller 6.22.3 toolchain.
QT_ALLOWED_DLL = frozenset(
    {
        "Core",
        "Gui",
        "Widgets",
        "Network",
        "Svg",
        "OpenGL",
        "Pdf",
        "Qml",
        "QmlMeta",
        "QmlModels",
        "QmlWorkerScript",
        "Quick",
        "VirtualKeyboard",
    }
)
QT_FORBIDDEN = (
    "QtTest",
    "QtWebEngine",
    "QtWebEngineCore",
    "QtWebEngineWidgets",
    "QtSql",
    "QtMultimedia",
    "Qt3D",
    "QtCharts",
    "QtBluetooth",
    "QtPositioning",
    "QtNetworkAuth",
    "QtHttpServer",
    "QtGraphs",
    "QtQuick3D",
    "QtWebSockets",
    "QtWebChannel",
    "QtScxml",
    "QtSensors",
    "QtSerialPort",
    "QtTextToSpeech",
)
QT_PLATFORM_ALLOWED = frozenset({"qwindows.dll", "qdirect2d.dll", "qminimal.dll", "qoffscreen.dll"})
QT_PLATFORM_REQUIRED = "qwindows.dll"
QT_PYSIDE_DLL_REQUIRED = ("PySide6/pyside6.abi3.dll", "shiboken6/shiboken6.abi3.dll")
DESKTOP_FORBIDDEN_PACKAGES = frozenset({"waitress", "PIL", "pytest", "tkinter"})
RELAY_FORBIDDEN_PACKAGES = frozenset({"PySide6", "shiboken6", "nacl", "Qt6"})


def _forbidden_qt_name(base):
    stem = base.rsplit(".", 1)[0]
    for name in QT_FORBIDDEN:
        if stem == name or stem == "Qt6" + name[2:] or stem.startswith((name, "Qt6" + name[2:])):
            return name
    return None


def package_entry_errors(kind, rel_paths, read_bytes_fn=None):
    """Validate one executable package (desktop/relay) entry list and return Chinese errors."""
    errors = []
    if kind not in ("desktop", "relay"):
        return [f"未知的包类型：{kind!r}"]
    paths = sorted({str(p).replace("\\", "/") for p in rel_paths if str(p)})
    if not paths:
        return errors + [f"{kind} 包为空"]
    allowed_root = DESKTOP_ROOT_ALLOWED if kind == "desktop" else RELAY_ROOT_ALLOWED
    exe = "XinghuanDuet.exe" if kind == "desktop" else "XinghuanRelay.exe"
    doc = "START.txt" if kind == "desktop" else "RELAY.md"
    roots = {p.split("/")[0] for p in paths}
    for extra in sorted(roots - allowed_root):
        errors.append(f"根目录含未允许项：{extra}")
    for required in (exe, "NOTICES.txt", doc, "_internal", "licenses"):
        if required not in roots:
            errors.append(f"缺少必需项：{required}")
    if kind == "desktop" and "SCENARIOS.md" not in roots:
        errors.append("缺少必需项：SCENARIOS.md")
    if not any(p.startswith("licenses/") for p in paths):
        errors.append("licenses 目录为空")

    internals = []
    for p in paths:
        parts = p.split("/")
        base = parts[-1]
        suffix = ("." + base.rsplit(".", 1)[-1]).lower() if "." in base and not base.startswith(".") else ""
        if any(part in FORBIDDEN_PACKAGE_PARTS for part in parts):
            errors.append(f"包内含禁止目录：{p}")
        if base in FORBIDDEN_PACKAGE_NAMES or base.startswith("TMP="):
            errors.append(f"包内含禁止文件：{p}")
        elif suffix in FORBIDDEN_PACKAGE_SUFFIXES:
            errors.append(f"包内含禁止后缀：{p}")
        forbidden_qt = _forbidden_qt_name(base)
        if forbidden_qt:
            errors.append(f"包内含禁用 Qt 模块 {forbidden_qt}：{p}")
        if p.startswith("_internal/"):
            internals.append(p[len("_internal/") :])
        elif "/" in p and not p.startswith("licenses/"):
            # Packages only ship listed documents at the root; anything else must live in _internal.
            errors.append(f"根目录含未允许文件：{p}")
    subs = set(internals)

    if kind == "desktop":
        if not any(
            s.startswith("PySide6/") or s in QT_PYSIDE_DLL_REQUIRED for s in subs
        ):
            errors.append("缺少 PySide6 运行时")
        for name in QT_PYSIDE_DLL_REQUIRED:
            if name not in subs:
                errors.append(f"缺少必需库：_internal/{name}")
        for mod in sorted(QT_REQUIRED_PYD):
            if f"PySide6/{mod}.pyd" not in subs:
                errors.append(f"缺少必需 Qt 模块：PySide6/{mod}.pyd")
        for mod in QT_REQUIRED_DLL:
            if f"PySide6/Qt6{mod}.dll" not in subs:
                errors.append(f"缺少必需 Qt 库：PySide6/Qt6{mod}.dll")
        if f"PySide6/plugins/platforms/{QT_PLATFORM_REQUIRED}" not in subs:
            errors.append(f"缺少必需平台插件：PySide6/plugins/platforms/{QT_PLATFORM_REQUIRED}")
        if not any(
            s.rsplit("/", 1)[-1].startswith("_cffi_backend") and s.endswith(".pyd") for s in subs
        ):
            errors.append("缺少 _cffi_backend*.pyd")
        for s in sorted(subs):
            parts = s.split("/")
            if parts[0] in DESKTOP_FORBIDDEN_PACKAGES:
                errors.append(f"桌面禁止包含目录：{s}")
            if s.startswith("PySide6/plugins/platforms/"):
                base = parts[-1]
                if base not in QT_PLATFORM_ALLOWED:
                    errors.append(f"平台插件不在允许集合：{s}")
            base = parts[-1]
            if base.startswith("Qt6") and base.endswith(".dll"):
                mod = base[len("Qt6") : -len(".dll")]
                if mod not in QT_ALLOWED_DLL:
                    errors.append(f"Qt6 模块不在允许集合：{s}")
            if base.startswith("Qt") and base.endswith(".pyd") and parts[0] == "PySide6":
                mod = base[: -len(".pyd")]
                if mod not in QT_ALLOWED_PYD:
                    errors.append(f"Qt 绑定模块不在允许集合：{s}")
    else:
        for s in sorted(subs):
            parts = s.split("/")
            if parts[0] in RELAY_FORBIDDEN_PACKAGES or any(p in ("PySide6", "shiboken6", "nacl") for p in parts):
                errors.append(f"中转禁止包含：{s}")
            base = parts[-1]
            if base.startswith("Qt6") and base.endswith(".dll"):
                errors.append(f"中转禁止包含 Qt：{s}")
            if base.startswith("Qt") and base.endswith(".pyd"):
                errors.append(f"中转禁止包含 Qt：{s}")

    if read_bytes_fn is not None:
        for p in paths:
            base = p.rsplit("/", 1)[-1]
            suffix = ("." + base.rsplit(".", 1)[-1]).lower() if "." in base and not base.startswith(".") else ""
            if suffix not in TEXT_SCAN_SUFFIXES:
                continue
            try:
                data = read_bytes_fn(p)
            except OSError:
                errors.append(f"无法读取包内文件：{p}")
                continue
            if isinstance(data, str):
                text = data
            else:
                text = bytes(data).decode("utf-8", errors="ignore")
            for sentinel in TEST_SENTINELS:
                if sentinel in text:
                    errors.append(f"包内文本含测试哨兵（{sentinel}）：{p}")
    return errors


# ---------------------------------------------------------------------------
# SHA256SUMS.txt manifest checks
# ---------------------------------------------------------------------------

HEX64 = frozenset("0123456789abcdef")


def artifact_manifest_errors(names_to_digest, version=None):
    """Check the four-line artifact manifest (ordered mapping name -> sha256 hex)."""
    errors = []
    items = list(names_to_digest.items())
    if len(items) != 4:
        errors.append(f"产物清单应恰有 4 行，实际 {len(items)} 行")
    if version is not None:
        errors.extend(validate_version(version, version))
        expected = list(artifact_names(version))
    else:
        expected = None
    names = [name for name, _ in items]
    if len(set(names)) != len(names):
        errors.append("产物清单存在重复文件名")
    for name, value in items:
        if expected is not None and name not in expected:
            errors.append(f"产物文件名不在预期清单：{name}")
        if not isinstance(value, str) or len(value) != 64 or any(c not in HEX64 for c in value):
            errors.append(f"摘要格式无效（应为 64 位小写十六进制）：{name}")
        if "v0.6" in name or "0.6-" in name:
            errors.append(f"产物名不得包含设计编号 0.6/v0.6：{name}")
    if expected is not None:
        missing = [n for n in expected if n not in names]
        for name in missing:
            errors.append(f"产物清单缺少：{name}")
        if not errors and names != expected:
            errors.append("产物清单顺序应为桌面 ZIP、中转 ZIP、源码 ZIP、MSI")
    else:
        versions = set()
        for name in names:
            if name.startswith(("XinghuanDuet-", "XinghuanRelay-")):
                rest = name.split("-", 2)[2] if name.startswith("XinghuanDuet-") else name.split("-", 1)[1]
                versions.add(rest.split("-")[0])
        if len(versions) != 1:
            errors.append(f"产物清单版本不一致：{sorted(versions)}")
        else:
            only = versions.pop()
            verr = validate_version(only, only)
            errors.extend(verr)
            if not verr:
                exp = list(artifact_names(only))
                for name in names:
                    if name not in exp:
                        errors.append(f"产物文件名不在预期清单：{name}")
                for name in exp:
                    if name not in names:
                        errors.append(f"产物清单缺少：{name}")
    return errors


# ---------------------------------------------------------------------------
# Compatibility matrix and rollback stages
# ---------------------------------------------------------------------------

MATRIX_CHECKS = (
    "available",
    "unavailable",
    "legacy_flow",
    "no_tools",
    "revoke",
    "credentials_pack",
)

MATRIX = (
    {
        "id": "M1",
        "name": "新服务关闭新开关 × 旧桌面",
        "server_profile": "agentsV2",
        "client": "old-v1",
        "legacy_proxy": True,
        "checks": MATRIX_CHECKS,
    },
    {
        "id": "M2a",
        "name": "新桌面 × 新服务（仅关闭协作开关）",
        "server_profile": "agentsV2",
        "client": "new-collab",
        "legacy_proxy": False,
        "checks": MATRIX_CHECKS,
    },
    {
        "id": "M2b",
        "name": "新桌面 × 旧服务（旧 V1 形状）",
        "server_profile": "v1",
        "client": "new-collab",
        "legacy_proxy": False,
        "checks": MATRIX_CHECKS,
    },
    {
        "id": "M3",
        "name": "两端新版逐项启用",
        "server_profile": "collab",
        "client": "new-collab",
        "legacy_proxy": False,
        "checks": MATRIX_CHECKS,
    },
)

ROLLBACK_STAGES = (
    {"id": "stop_dispatch_outbound", "label": "先停派发和外发", "order": 1},
    {"id": "verify_pending_receipts", "label": "再核实未决回执", "order": 2},
    {"id": "disable_new_features", "label": "关闭新增能力", "order": 3},
    {"id": "switch_back_compatible", "label": "切回兼容客户端与服务端", "order": 4},
)

RELEASE_DOC_REQUIREMENTS = (
    ("WB_ROOM_ENABLED", "三开关登记"),
    ("WB_ROOM_AGENTS_V2", "三开关登记"),
    ("WB_ROOM_COLLAB_V1", "三开关登记"),
    ("SHA256SUMS.txt", "产物摘要登记"),
    ("隔离群", "隔离群条件"),
    ("C05", "后续 C05 复跑"),
    ("T08", "后续 T08 复跑"),
    ("复跑", "复跑同一清单"),
    ("现场放行", "打包成功不替代现场放行"),
    ("不删除数据", "回退不删除数据"),
    ("保留迁移", "回退保留迁移与历史表"),
)


def rollback_order_errors(text):
    """The four rollback stages must appear in the fixed order, both id and Chinese label."""
    errors = []
    if not isinstance(text, str):
        return ["回退清单不是文本"]
    last = -1
    for stage in ROLLBACK_STAGES:
        pos = text.find(stage["id"])
        label_pos = text.find(stage["label"])
        if pos < 0:
            errors.append(f"回退清单缺少阶段标识：{stage['id']}")
        if label_pos < 0:
            errors.append(f"回退清单缺少阶段说明：{stage['label']}")
        marker = min([p for p in (pos, label_pos) if p >= 0], default=-1)
        if marker >= 0 and marker < last:
            errors.append(f"回退阶段顺序错误：{stage['id']} 必须排在上一阶段之后")
        last = max(last, marker)
    return errors


def doc_requirement_errors(text):
    errors = []
    if not isinstance(text, str):
        return ["文档不是文本"]
    for keyword, why in RELEASE_DOC_REQUIREMENTS:
        if keyword not in text:
            errors.append(f"文档缺少关键词「{keyword}」（{why}）")
    return errors
