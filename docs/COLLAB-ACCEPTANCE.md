# C05 汇报端到端验收报告（协作试点）

> **范围声明**：本报告严格分三段。A 段「自动化」只证明**本机离线、隔离 PostgreSQL、假飞书适配器、假 Codex、合成设备与合成数据**上的可重复回归结果，**不构成试点放行**，不等于真实飞书能力，也不是员工试用结果。B 段「员工试用」与 C 段「真实飞书能力」在本单中均为**未测（待现场/另行授权）**：本单不自动联系员工、不发送邀请、不合成员工用时、不填写任何现场数字；不连接真实飞书应用/真实群/真实租户、不调用真实 Codex CLI、不连接或部署生产 Halo、不修改 Halo 仓库。D 段为界面与协议证据（只读引用，本单无界面/协议改动）；E 段为回退、局限与实测差异。

- 日期：2027-01-01
- 仓库与版本：Agent-chat `siskosun/Agent-chat`，基线 `main` = `48b8dedcf0da00686a9ad2507bb61465298e6069`，本单（Issue #35，C05）改动为 `tools/check_group_reports.py`（新增）、`tools/group_sandbox.mts`（仅追加只读报告 probe）、`docs/COLLAB-ACCEPTANCE.md`（新增）、`docs/VERIFICATION.md`（末尾追加 C05 一节）；零产品代码（`xinghuan/**`）改动、零 `tests/**` 改动、零 Halo 改动。
- Halo 验收源：`D:/Documents/halo-worktrees/halo-acceptance`，只读 detached @ `aa5bfd2`（含 C04 #162），带 `node_modules` 与 `.runtime`，全程未修改。
- 环境：Windows 11 + Git Bash；`py -3.12`；Node/tsx 由 Halo 验收源 `node_modules` 提供；`TEAHOUSE_SOURCE=D:/Documents/halo-worktrees/halo-acceptance`；`TEMP`/`TMP`/`TMPDIR` 指向 `C:/Users/wanba/AppData/Local/Temp`；沙箱（隔离 PostgreSQL + 真实 Halo HTTP 回环 + 假飞书 + 假 Codex）一次只跑一个、串行执行。
- 运行命令：`py -3.12 tools/check_group_reports.py`（无参数；要求未优化模式 `__debug__` 且拒绝 `-O`；每例打印例号/模式/终态/插入操作/预期与实际可见集合/模型调用次数/回执次数/恢复位置/结果；任一路断言失败即非零退出）。

## A. 自动化（本机离线、合成数据、假飞书适配器）

### A.1 命令与退出码（最终实测）

| 命令 | 退出码 | 关键输出摘要 |
| --- | --- | --- |
| `py -3.12 tools/check_group_reports.py`（全量第 1 遍） | 0 | 8 个沙箱组、44 例全部通过；每组沙箱回收通过（端口拒绝连接、临时目录已删除、Node 退出码 0、`{"closed":true}`）；末尾汇总：总例数=44、分组=S1:12,S2:6,S3A:5,S3B:2,S3C:2,S3D:3,S4:4,S5:10、守卫自测=5/5、真实负路径=5/5、文档一致性 配对行=5、文档负控制 5/5 |
| `py -3.12 tools/check_group_reports.py`（全量第 2 遍，串行重复） | 0 | 与第 1 遍一致（例号 01–44、分组例数 12/6/5/2/2/3/4/10、守卫自测 5/5、真实负路径 5/5、全部通过；仅随机 UUID 与运行秒数不同） |
| `py -3.12 tools/check_collaboration.py`（B10 回归） | 0 | `通过：B10 首版协作 8 组 × 2 遍；普通聊天/进度 0 次，单问 1，双人独立 2，人工提案→AI 点评 1，两人两轮 4，补充/打断/暂停恢复 6，断线 2，撤权 0，回执不明 0；临时库与进程已回收`（与基线计数一致） |
| `py -3.12 tools/check_group.py`（聊天验收回归） | 0 | 一期通过（29 条群消息/7 条确认回答/剩余任务 0）；`通过：agentsV2 群消息 13 条，A/C 同设备、B 另一设备，重启与撤销 C 已核对`（与基线一致） |
| `py -3.12 -m pytest tests -q --basetemp=C:/Users/wanba/AppData/Local/Temp/pytest-35` | 0 | 509 个进度点全绿、0 失败/0 错误/0 跳过（输出为纯点号，`dot=509`）；与基线 509 passed 一致（本单不改 `tests/**`） |
| `py -3.12 tools/check_group_ui.py`（Qt 离屏界面回归） | 0 | 28 行 `PASS`（含 `verify_report` 离屏回归），与基线一致 |
| `py -3.12 main.py --check` | 15 | 退出码 15、无标准输出，与基线一致（本机 codex-cli 原因；本单不改该路径） |

### A.1.1 组级汇总（全量第 1 遍实测，耗时合计约 219.2 秒）

| 组 | 例数 | 用时 | 沙箱回收 |
| --- | --- | --- | --- |
| S1 | 12 | 60.2s | 端口拒绝连接:True / 临时目录已删除:True / Node 退出码 0 / 关闭确认 {'closed':true} |
| S2 | 6 | 23.0s | 端口拒绝连接:True / 临时目录已删除:True / Node 退出码 0 / 关闭确认 {'closed':true} |
| S3A | 5 | 22.9s | 端口拒绝连接:True / 临时目录已删除:True / Node 退出码 0 / 关闭确认 {'closed':true} |
| S3B | 2 | 22.6s | 端口拒绝连接:True / 临时目录已删除:True / Node 退出码 0 / 关闭确认 {'closed':true} |
| S3C | 2 | 22.3s | 端口拒绝连接:True / 临时目录已删除:True / Node 退出码 0 / 关闭确认 {'closed':true} |
| S3D | 3 | 23.4s | 端口拒绝连接:True / 临时目录已删除:True / Node 退出码 0 / 关闭确认 {'closed':true} |
| S4 | 4 | 22.2s | 端口拒绝连接:True / 临时目录已删除:True / Node 退出码 0 / 关闭确认 {'closed':true} |
| S5 | 10 | 22.6s | 端口拒绝连接:True / 临时目录已删除:True / Node 退出码 0 / 关闭确认 {'closed':true} |

说明：每组一个独立沙箱进程（隔离 PostgreSQL 实例 + 真实 Halo HTTP 服务回环 + 假飞书/假 Codex）；组结束后断言回环端口拒绝连接、临时目录已删除、Node 退出码 0 并打印 `{"closed":true}`；全程仅回环地址与虚构数据，无外网、无生产、无真实飞书/Codex。

### A.2 非零退出语义与负控制（脚本内自测）

脚本全部用 `assert`，任一断言失败进程即非零退出；负控制分两层：

1. 五个违规守卫的构造违规自测（S5 例 01–05，共 17 个构造违规全部被守卫检出；同一守卫对干净数据不误报）：`forbid_unconfirmed_outbound`、`forbid_revoked_submit`、`forbid_duplicate_terminal`、`forbid_history_overwrite`、`forbid_private_cross`。任一守卫失效（放过构造违规或误报干净数据）都会让检查抛 `AssertionError` → 非零退出。
2. 真实负路径（S5 例 06–10）：先审未确认零落库/零群发（`consent=False` 本地拒绝）；重复终态（同键 `replayed` / 换号 `terminal_exists`，零第二终态）；覆盖历史（旧 outbox 行逐字段不变、public round 只增）；私有串题（路径/凭据/会话编号摘要本地拒绝；哨兵不进群屏/公开/视图/写出）；撤权后新提交（`/duet/revoke` 后提交被服务端拒绝、零新行、设备不可用）。
3. 验收文档一致性检查（读取本文件）：三章节标题唯一、门槛原文 6 项、至少 5 对员工行（9 列、10 个口述列）、无证据行必须「未测」且不得出现用时数字或达标/通过字样；并对本文件做 5 项变异自测（缺员工试用章节、缺门槛原文、合成用时无证据、无证据宣称通过、少于 5 对）确认每种违规都会被判失败。

因此，任一未确认外发、撤权后新提交、重复终态、覆盖历史、私有串题、或把无证据试用写成「已通过/合成用时」都会令脚本以非零退出码结束。

### A.3 S1 四模式 × 三终态矩阵（12 例，每格含暂停/断线/恢复）

每格同一流程：建报告（`audience=group`，`trigger` 按模式）→设备核实并选中→**暂停**（网页 CTRL `pause`：`r_prepare`/`r_confirm` 被本地门控拒绝，零落库、零公开；关闭模式 `r_prepare` 报「约定已停发」）→`resume`（`outcome=kept`）→**断线**（`Inspect.offline`：设备保留本机待办/预览，零提交写出，`unknown>=1`）→**恢复**（先按原 `sourceEventId` 核对得到未入库，再按原编号原样重放，绝不换号）→按模式送达（先审：逐次勾选确认后才外发；仅最终：只发终态；持续：终态自动外发；关闭：零外发）→**重启恢复**（同一 Vault 丢弃旧客户端，`report_select` 后 outbox/public 与重启前逐项相同、零新提交）→守卫扫描。

| 模式 | 终态 | 送达路径（首个可见=群，后续按 Halo 通道） | 该格要点 |
| --- | --- | --- | --- |
| 先审 review | result / failed / not_reproduced | 进展与终态均需手动批准，各 1 次 `manualApproval` 的行 | 未勾选确认（`consent=False`）本地拒绝；无批准时零 outbox/public（`forbid_unconfirmed_outbound(review_without_approval=True)`） |
| 仅最终 final | 三终态 | 只发终态 1 条 | `on_result` 仅选中终态；断线发生在终态 |
| 持续 live | 三终态 | 首条 progress 占 Feishu 入口；第二条 progress 走 `web` 仅网页公开（round 递增，不推群）；终态推群 | 暂停阶段被拒的进展留下 `cancelled/attempts=0` 行（从未尝试发送、从未公开）；随后 progress（v2，web）与终态（v3，feishu） |
| 关闭 off | 三终态 | 零送达 | `r_prepare` 报「约定已停发」，outbox/public 为空（`forbid_unconfirmed_outbound(stopped=True)`） |

逐例（全量运行全局例号 01–12）：

| 例号 | 名称 | 模式 | 终态 | 插入/恢复操作 | 预期可见集合 | 实际可见集合 | 模型调用 | 回执 | 恢复位置 | 结果 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 01 | review-result | review | result | ['暂停→拒绝提交', '恢复在线', '断线(进度)', '恢复→原编号重放', '先审确认后发送', '重启恢复'] | {"group": ["【进度】\n整理review-result进展\n· 成果：完成第一步\n· 阻塞：等待确认", "【结果】\n提交review-result结论\n· 成果：完成虚构验收\n· 阻塞：无"], "public": [["terminal", "result", 2, 2]], "views": {"dev": 200, "new": 404, "ops": 200, "qa": 200}} | {"group": ["【进度】\n整理review-result进展\n· 成果：完成第一步\n· 阻塞：等待确认", "【结果】\n提交review-result结论\n· 成果：完成虚构验收\n· 阻塞：无"], "public": [["terminal", "result", 2, 2]], "views": {"dev": 200, "new": 404, "ops": 200, "qa": 200}} | 0 | {"attempts": 2, "delivered": 2, "outbox": 2, "receipt_writes": 3, "submit_writes": 2} | {'sourceEventIds': ['s169a6921ce0882064ff8bd9f3083bbc9', 'sa5a2f1087ba9855d2b26e5066cab1119'], 'todo': 'v2:sent', 'lastConfirmed': 'terminal/round2/v2', 'status': '该版本已确认发送；后续进展请重新保存为新版本'} | 通过 |
| 02 | review-not_reproduced | review | not_reproduced | ['暂停→拒绝提交', '恢复在线', '断线(进度)', '恢复→原编号重放', '先审确认后发送', '重启恢复'] | {"group": ["【进度】\n整理review-not_reproduced进展\n· 成果：完成第一步\n· 阻塞：等待确认", "【未复现】\n提交review-not_reproduced结论\n· 成果：完成虚构验收\n· 阻塞：无"], "public": [["terminal", "not_reproduced", 2, 2]], "views": {"dev": 200, "new": 404, "ops": 200, "qa": 200}} | {"group": ["【进度】\n整理review-not_reproduced进展\n· 成果：完成第一步\n· 阻塞：等待确认", "【未复现】\n提交review-not_reproduced结论\n· 成果：完成虚构验收\n· 阻塞：无"], "public": [["terminal", "not_reproduced", 2, 2]], "views": {"dev": 200, "new": 404, "ops": 200, "qa": 200}} | 0 | {"attempts": 2, "delivered": 2, "outbox": 2, "receipt_writes": 3, "submit_writes": 2} | {'sourceEventIds': ['s169a6921ce0882064ff8bd9f3083bbc9', 's3fd4eb0aae133cc6c84a3681991dedcc', 's9aba1b572073e40f2081488baa65e46b', 'sa5a2f1087ba9855d2b26e5066cab1119'], 'todo': 'v2:sent', 'lastConfirmed': 'terminal/round2/v2', 'status': '该版本已确认发送；后续进展请重新保存为新版本'} | 通过 |
| 03 | review-failed | review | failed | ['暂停→拒绝提交', '恢复在线', '断线(进度)', '恢复→原编号重放', '先审确认后发送', '重启恢复'] | {"group": ["【进度】\n整理review-failed进展\n· 成果：完成第一步\n· 阻塞：等待确认", "【失败】\n提交review-failed结论\n· 成果：完成虚构验收\n· 阻塞：无"], "public": [["terminal", "failed", 2, 2]], "views": {"dev": 200, "new": 404, "ops": 200, "qa": 200}} | {"group": ["【进度】\n整理review-failed进展\n· 成果：完成第一步\n· 阻塞：等待确认", "【失败】\n提交review-failed结论\n· 成果：完成虚构验收\n· 阻塞：无"], "public": [["terminal", "failed", 2, 2]], "views": {"dev": 200, "new": 404, "ops": 200, "qa": 200}} | 0 | {"attempts": 2, "delivered": 2, "outbox": 2, "receipt_writes": 3, "submit_writes": 2} | {'sourceEventIds': ['s169a6921ce0882064ff8bd9f3083bbc9', 's3fd4eb0aae133cc6c84a3681991dedcc', 's418bc51a124e04eee505df30f155db6a', 's4c2c10446ced539bd8c89057bf10b706', 's9aba1b572073e40f2081488baa65e46b', 'sa5a2f1087ba9855d2b26e5066cab1119'], 'todo': 'v2:sent', 'lastConfirmed': 'terminal/round2/v2', 'status': '该版本已确认发送；后续进展请重新保存为新版本'} | 通过 |
| 04 | final-result | final | result | ['暂停→拒绝提交', '恢复在线', '断线(终态)', '恢复→原编号重放', '重启恢复'] | {"group": ["【结果】\n提交final-result结论\n· 成果：完成虚构验收\n· 阻塞：无"], "public": [["terminal", "result", 1, 1]], "views": {"dev": 200, "new": 404, "ops": 200, "qa": 200}} | {"group": ["【结果】\n提交final-result结论\n· 成果：完成虚构验收\n· 阻塞：无"], "public": [["terminal", "result", 1, 1]], "views": {"dev": 200, "new": 404, "ops": 200, "qa": 200}} | 0 | {"attempts": 1, "delivered": 1, "outbox": 1, "receipt_writes": 2, "submit_writes": 1} | {'sourceEventIds': ['s169a6921ce0882064ff8bd9f3083bbc9', 's3fd4eb0aae133cc6c84a3681991dedcc', 's418bc51a124e04eee505df30f155db6a', 's4c2c10446ced539bd8c89057bf10b706', 's9aba1b572073e40f2081488baa65e46b', 'sa5a2f1087ba9855d2b26e5066cab1119', 'sc6792ad870483e1b9744247bd1c2e562'], 'todo': 'v1:sent', 'lastConfirmed': 'terminal/round1/v1', 'status': '该版本已确认发送；后续进展请重新保存为新版本'} | 通过 |
| 05 | final-not_reproduced | final | not_reproduced | ['暂停→拒绝提交', '恢复在线', '断线(终态)', '恢复→原编号重放', '重启恢复'] | {"group": ["【未复现】\n提交final-not_reproduced结论\n· 成果：完成虚构验收\n· 阻塞：无"], "public": [["terminal", "not_reproduced", 1, 1]], "views": {"dev": 200, "new": 404, "ops": 200, "qa": 200}} | {"group": ["【未复现】\n提交final-not_reproduced结论\n· 成果：完成虚构验收\n· 阻塞：无"], "public": [["terminal", "not_reproduced", 1, 1]], "views": {"dev": 200, "new": 404, "ops": 200, "qa": 200}} | 0 | {"attempts": 1, "delivered": 1, "outbox": 1, "receipt_writes": 2, "submit_writes": 1} | {'sourceEventIds': ['s169a6921ce0882064ff8bd9f3083bbc9', 's3fd4eb0aae133cc6c84a3681991dedcc', 's418bc51a124e04eee505df30f155db6a', 's4c2c10446ced539bd8c89057bf10b706', 's72ae578a36c4a810df52e67242cb5d59', 's9aba1b572073e40f2081488baa65e46b', 'sa5a2f1087ba9855d2b26e5066cab1119', 'sc6792ad870483e1b9744247bd1c2e562'], 'todo': 'v1:sent', 'lastConfirmed': 'terminal/round1/v1', 'status': '该版本已确认发送；后续进展请重新保存为新版本'} | 通过 |
| 06 | final-failed | final | failed | ['暂停→拒绝提交', '恢复在线', '断线(终态)', '恢复→原编号重放', '重启恢复'] | {"group": ["【失败】\n提交final-failed结论\n· 成果：完成虚构验收\n· 阻塞：无"], "public": [["terminal", "failed", 1, 1]], "views": {"dev": 200, "new": 404, "ops": 200, "qa": 200}} | {"group": ["【失败】\n提交final-failed结论\n· 成果：完成虚构验收\n· 阻塞：无"], "public": [["terminal", "failed", 1, 1]], "views": {"dev": 200, "new": 404, "ops": 200, "qa": 200}} | 0 | {"attempts": 1, "delivered": 1, "outbox": 1, "receipt_writes": 2, "submit_writes": 1} | {'sourceEventIds': ['s169a6921ce0882064ff8bd9f3083bbc9', 's3fd4eb0aae133cc6c84a3681991dedcc', 's418bc51a124e04eee505df30f155db6a', 's4c2c10446ced539bd8c89057bf10b706', 's72ae578a36c4a810df52e67242cb5d59', 's9aba1b572073e40f2081488baa65e46b', 'sa5a2f1087ba9855d2b26e5066cab1119', 'sbffc6a17b0b85109ff1996310fe3fc79', 'sc6792ad870483e1b9744247bd1c2e562'], 'todo': 'v1:sent', 'lastConfirmed': 'terminal/round1/v1', 'status': '该版本已确认发送；后续进展请重新保存为新版本'} | 通过 |
| 07 | live-result | live | result | ['暂停→拒绝提交', '恢复在线', '断线(进度)', '恢复→原编号重放', '持续自动发送终态', '重启恢复'] | {"group": ["【结果】\n提交live-result结论\n· 成果：完成虚构验收\n· 阻塞：无"], "public": [["terminal", "result", 2, 3]], "views": {"dev": 200, "new": 404, "ops": 200, "qa": 200}} | {"group": ["【结果】\n提交live-result结论\n· 成果：完成虚构验收\n· 阻塞：无"], "public": [["terminal", "result", 2, 3]], "views": {"dev": 200, "new": 404, "ops": 200, "qa": 200}} | 0 | {"attempts": 1, "delivered": 2, "outbox": 3, "receipt_writes": 3, "submit_writes": 3} | {'sourceEventIds': ['s169a6921ce0882064ff8bd9f3083bbc9', 's3fd4eb0aae133cc6c84a3681991dedcc', 's418bc51a124e04eee505df30f155db6a', 's4c2c10446ced539bd8c89057bf10b706', 's5548918aa7b7dd31a6b9df86149b0dfa', 's72ae578a36c4a810df52e67242cb5d59', 's9aba1b572073e40f2081488baa65e46b', 'sa5a2f1087ba9855d2b26e5066cab1119', 'sadfa1f7df922bcf00bab21a08725af12', 'sbffc6a17b0b85109ff1996310fe3fc79', 'sc6792ad870483e1b9744247bd1c2e562', 'sebf0ae20bf49fe9fa2deb1790ae55602'], 'todo': 'v3:sent', 'lastConfirmed': 'terminal/round2/v3', 'status': '该版本已确认发送；后续进展请重新保存为新版本'} | 通过 |
| 08 | live-not_reproduced | live | not_reproduced | ['暂停→拒绝提交', '恢复在线', '断线(进度)', '恢复→原编号重放', '持续自动发送终态', '重启恢复'] | {"group": ["【未复现】\n提交live-not_reproduced结论\n· 成果：完成虚构验收\n· 阻塞：无"], "public": [["terminal", "not_reproduced", 2, 3]], "views": {"dev": 200, "new": 404, "ops": 200, "qa": 200}} | {"group": ["【未复现】\n提交live-not_reproduced结论\n· 成果：完成虚构验收\n· 阻塞：无"], "public": [["terminal", "not_reproduced", 2, 3]], "views": {"dev": 200, "new": 404, "ops": 200, "qa": 200}} | 0 | {"attempts": 1, "delivered": 2, "outbox": 3, "receipt_writes": 3, "submit_writes": 3} | {'sourceEventIds': ['s169a6921ce0882064ff8bd9f3083bbc9', 's26ab4c87adde58d1e41608debab97e22', 's3fd4eb0aae133cc6c84a3681991dedcc', 's418bc51a124e04eee505df30f155db6a', 's4c2c10446ced539bd8c89057bf10b706', 's5548918aa7b7dd31a6b9df86149b0dfa', 's65d5009583973f88174cf6652dd8d038', 's72ae578a36c4a810df52e67242cb5d59', 's9aba1b572073e40f2081488baa65e46b', 'sa5a2f1087ba9855d2b26e5066cab1119', 'sadfa1f7df922bcf00bab21a08725af12', 'sb69110b26dcb8f51085efe2550ca384b', 'sbffc6a17b0b85109ff1996310fe3fc79', 'sc6792ad870483e1b9744247bd1c2e562', 'sebf0ae20bf49fe9fa2deb1790ae55602'], 'todo': 'v3:sent', 'lastConfirmed': 'terminal/round2/v3', 'status': '该版本已确认发送；后续进展请重新保存为新版本'} | 通过 |
| 09 | live-failed | live | failed | ['暂停→拒绝提交', '恢复在线', '断线(进度)', '恢复→原编号重放', '持续自动发送终态', '重启恢复'] | {"group": ["【失败】\n提交live-failed结论\n· 成果：完成虚构验收\n· 阻塞：无"], "public": [["terminal", "failed", 2, 3]], "views": {"dev": 200, "new": 404, "ops": 200, "qa": 200}} | {"group": ["【失败】\n提交live-failed结论\n· 成果：完成虚构验收\n· 阻塞：无"], "public": [["terminal", "failed", 2, 3]], "views": {"dev": 200, "new": 404, "ops": 200, "qa": 200}} | 0 | {"attempts": 1, "delivered": 2, "outbox": 3, "receipt_writes": 3, "submit_writes": 3} | {'sourceEventIds': ['s169a6921ce0882064ff8bd9f3083bbc9', 's26ab4c87adde58d1e41608debab97e22', 's3fd4eb0aae133cc6c84a3681991dedcc', 's418bc51a124e04eee505df30f155db6a', 's4c2c10446ced539bd8c89057bf10b706', 's5548918aa7b7dd31a6b9df86149b0dfa', 's5824250e798a367cd2f6d346627ffddc', 's65d5009583973f88174cf6652dd8d038', 's72ae578a36c4a810df52e67242cb5d59', 's7eeb88ee6c86638f21889c75ef9a46fa', 's9aba1b572073e40f2081488baa65e46b', 'sa5a2f1087ba9855d2b26e5066cab1119', 'sadfa1f7df922bcf00bab21a08725af12', 'sb69110b26dcb8f51085efe2550ca384b', 'sbffc6a17b0b85109ff1996310fe3fc79', 'sc6792ad870483e1b9744247bd1c2e562', 'sebf0ae20bf49fe9fa2deb1790ae55602', 'sf3f09e3a73e8293fcd6fe152b7c8cd47'], 'todo': 'v3:sent', 'lastConfirmed': 'terminal/round2/v3', 'status': '该版本已确认发送；后续进展请重新保存为新版本'} | 通过 |
| 10 | off-result | off | result | ['暂停→拒绝提交', '恢复在线', '断线不适用(类型关闭)', '重启恢复'] | {"group": [], "public": [], "views": {"dev": 200, "new": 404, "ops": 200, "qa": 200}} | {"group": [], "public": [], "views": {"dev": 200, "new": 404, "ops": 200, "qa": 200}} | 0 | {"attempts": 0, "delivered": 0, "outbox": 0, "receipt_writes": 0, "submit_writes": 0} | {'sourceEventIds': ['s169a6921ce0882064ff8bd9f3083bbc9', 's26ab4c87adde58d1e41608debab97e22', 's3fd4eb0aae133cc6c84a3681991dedcc', 's418bc51a124e04eee505df30f155db6a', 's4c2c10446ced539bd8c89057bf10b706', 's5548918aa7b7dd31a6b9df86149b0dfa', 's5824250e798a367cd2f6d346627ffddc', 's65d5009583973f88174cf6652dd8d038', 's72ae578a36c4a810df52e67242cb5d59', 's7eeb88ee6c86638f21889c75ef9a46fa', 's9aba1b572073e40f2081488baa65e46b', 'sa5a2f1087ba9855d2b26e5066cab1119', 'sadfa1f7df922bcf00bab21a08725af12', 'sb69110b26dcb8f51085efe2550ca384b', 'sbffc6a17b0b85109ff1996310fe3fc79', 'sc6792ad870483e1b9744247bd1c2e562', 'sebf0ae20bf49fe9fa2deb1790ae55602', 'sf3f09e3a73e8293fcd6fe152b7c8cd47'], 'todo': '无待办', 'lastConfirmed': None, 'status': '约定已停发'} | 通过 |
| 11 | off-not_reproduced | off | not_reproduced | ['暂停→拒绝提交', '恢复在线', '断线不适用(类型关闭)', '重启恢复'] | {"group": [], "public": [], "views": {"dev": 200, "new": 404, "ops": 200, "qa": 200}} | {"group": [], "public": [], "views": {"dev": 200, "new": 404, "ops": 200, "qa": 200}} | 0 | {"attempts": 0, "delivered": 0, "outbox": 0, "receipt_writes": 0, "submit_writes": 0} | {'sourceEventIds': ['s169a6921ce0882064ff8bd9f3083bbc9', 's26ab4c87adde58d1e41608debab97e22', 's3fd4eb0aae133cc6c84a3681991dedcc', 's418bc51a124e04eee505df30f155db6a', 's4c2c10446ced539bd8c89057bf10b706', 's5548918aa7b7dd31a6b9df86149b0dfa', 's5824250e798a367cd2f6d346627ffddc', 's65d5009583973f88174cf6652dd8d038', 's72ae578a36c4a810df52e67242cb5d59', 's7eeb88ee6c86638f21889c75ef9a46fa', 's9aba1b572073e40f2081488baa65e46b', 'sa5a2f1087ba9855d2b26e5066cab1119', 'sadfa1f7df922bcf00bab21a08725af12', 'sb69110b26dcb8f51085efe2550ca384b', 'sbffc6a17b0b85109ff1996310fe3fc79', 'sc6792ad870483e1b9744247bd1c2e562', 'sebf0ae20bf49fe9fa2deb1790ae55602', 'sf3f09e3a73e8293fcd6fe152b7c8cd47'], 'todo': '无待办', 'lastConfirmed': None, 'status': '约定已停发'} | 通过 |
| 12 | off-failed | off | failed | ['暂停→拒绝提交', '恢复在线', '断线不适用(类型关闭)', '重启恢复'] | {"group": [], "public": [], "views": {"dev": 200, "new": 404, "ops": 200, "qa": 200}} | {"group": [], "public": [], "views": {"dev": 200, "new": 404, "ops": 200, "qa": 200}} | 0 | {"attempts": 0, "delivered": 0, "outbox": 0, "receipt_writes": 0, "submit_writes": 0} | {'sourceEventIds': ['s169a6921ce0882064ff8bd9f3083bbc9', 's26ab4c87adde58d1e41608debab97e22', 's3fd4eb0aae133cc6c84a3681991dedcc', 's418bc51a124e04eee505df30f155db6a', 's4c2c10446ced539bd8c89057bf10b706', 's5548918aa7b7dd31a6b9df86149b0dfa', 's5824250e798a367cd2f6d346627ffddc', 's65d5009583973f88174cf6652dd8d038', 's72ae578a36c4a810df52e67242cb5d59', 's7eeb88ee6c86638f21889c75ef9a46fa', 's9aba1b572073e40f2081488baa65e46b', 'sa5a2f1087ba9855d2b26e5066cab1119', 'sadfa1f7df922bcf00bab21a08725af12', 'sb69110b26dcb8f51085efe2550ca384b', 'sbffc6a17b0b85109ff1996310fe3fc79', 'sc6792ad870483e1b9744247bd1c2e562', 'sebf0ae20bf49fe9fa2deb1790ae55602', 'sf3f09e3a73e8293fcd6fe152b7c8cd47'], 'todo': '无待办', 'lastConfirmed': None, 'status': '约定已停发'} | 通过 |

### A.4 S2 里程碑（6 例，仅命中指定事件）

同一房间两个报告：dev 的 `milestone + on_milestone` 与 qa 的 `final + on_result`。实测 Halo 对每个报告只保留一条 Feishu 进度入口，因此只有「首次 progress（阶段 none→progress）」与「终态」推群；阶段变化（progress→blocked）的第二次 progress 走 `web` 通道仅网页公开（round 递增），不推群。命中 3 次、不命中 2 次（同阶段新内容、重复同阻塞内容）；另一报告的终态不改变本报告任何行或约定。

逐例（例号 13–18）：

| 例号 | 名称 | 模式 | 终态 | 插入/恢复操作 | 预期可见集合 | 实际可见集合 | 模型调用 | 回执 | 恢复位置 | 结果 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 13 | 里程碑首次进展命中 | milestone | on_milestone | ['S2 里程碑首次进展命中'] | {"group": ["【进度】\n里程碑进展一\n· 成果：完成第一步\n· 阻塞：等待确认"], "hits": 1, "misses": 0, "public": [["progress", null, 1, 1]]} | {"group": ["【进度】\n里程碑进展一\n· 成果：完成第一步\n· 阻塞：等待确认"], "hits": 1, "misses": 0, "public": [["progress", null, 1, 1]]} | 0 | {"outbox": 1, "terminal": 0} | {'reportId': 'c0039391-3267-4e2e-b746-bd426f6dfa23', 'artifactVersion': [1]} | 通过 |
| 14 | 同阶段重复不命中 | milestone | on_milestone | ['S2 同阶段重复不命中'] | {"group": [], "hits": 1, "misses": 1, "public": [["progress", null, 1, 1]]} | {"group": ["【进度】\n里程碑进展一\n· 成果：完成第一步\n· 阻塞：等待确认"], "hits": 1, "misses": 1, "public": [["progress", null, 1, 1]]} | 0 | {"outbox": 1, "terminal": 0} | {'reportId': 'c0039391-3267-4e2e-b746-bd426f6dfa23', 'artifactVersion': [1]} | 通过 |
| 15 | 阶段变化命中(阶段变化→网页公开) | milestone | on_milestone | ['S2 阶段变化命中(阶段变化→网页公开)'] | {"group": [], "hits": 2, "misses": 1, "public": [["blocked", null, 2, 2]]} | {"group": ["【进度】\n里程碑进展一\n· 成果：完成第一步\n· 阻塞：等待确认"], "hits": 2, "misses": 1, "public": [["blocked", null, 2, 2]]} | 0 | {"outbox": 2, "terminal": 0} | {'reportId': 'c0039391-3267-4e2e-b746-bd426f6dfa23', 'artifactVersion': [1, 2]} | 通过 |
| 16 | 重复阻塞不重复命中 | milestone | on_milestone | ['S2 重复阻塞不重复命中'] | {"group": [], "hits": 2, "misses": 2, "public": [["blocked", null, 2, 2]]} | {"group": ["【进度】\n里程碑进展一\n· 成果：完成第一步\n· 阻塞：等待确认"], "hits": 2, "misses": 2, "public": [["blocked", null, 2, 2]]} | 0 | {"outbox": 2, "terminal": 0} | {'reportId': 'c0039391-3267-4e2e-b746-bd426f6dfa23', 'artifactVersion': [1, 2]} | 通过 |
| 17 | 终态命中 | milestone | on_milestone | ['S2 终态命中'] | {"group": ["【结果】\n里程碑结项\n· 成果：完成虚构验收\n· 阻塞：无"], "hits": 3, "misses": 2, "public": [["terminal", "result", 3, 3]]} | {"group": ["【进度】\n里程碑进展一\n· 成果：完成第一步\n· 阻塞：等待确认", "【结果】\n里程碑结项\n· 成果：完成虚构验收\n· 阻塞：无"], "hits": 3, "misses": 2, "public": [["terminal", "result", 3, 3]]} | 0 | {"outbox": 3, "terminal": 1} | {'reportId': 'c0039391-3267-4e2e-b746-bd426f6dfa23', 'artifactVersion': [1, 2, 3]} | 通过 |
| 18 | 另一 report 独立 | milestone | on_milestone | ['另一 report 终态'] | {"group": ["【结果】\n另一约定结项\n· 成果：另一项工作完成\n· 阻塞：无"], "hits": 3, "misses": 2, "public": [["terminal", "result", 1, 1]]} | {"group": ["【结果】\n另一约定结项\n· 成果：另一项工作完成\n· 阻塞：无"], "hits": 3, "misses": 2, "public": [["terminal", "result", 1, 1]]} | 0 | {"outbox": 1, "terminal": 1} | {'reportId': 'c0039391-3267-4e2e-b746-bd426f6dfa23', 'otherReport': '39833926-1f50-40fb-80ad-47e3a59807be', 'artifactVersion': [1, 2, 3]} | 通过 |

### A.5 S3 #20–#29 重放、S4 重复输入 vs 网络重放、S5 负控制（共 26 例）

- **S3A 替换与打断入口（例 19–23）**：飞书整句「替换为：结果先给我确认，群里先不发」→固定回执，mode→review、audience→room、policyVersion+1，历史行不变；网页指令「发群前先让我审核」→`review_required/require_review`，之后进展须勾选确认，公开行恰 1 条且带 `manualApproval`；`control interrupt` →`outcome=discarded`、不改报告（A3 中随后飞书「先别发了，继续做」→mode off，`r_prepare` 报「约定已停发」，零外发）；「引用：…」「材料：…」与机器人回执回声→固定帮助/追问回执、报告不变；「严禁发群」→`stopped` 且 `r_prepare` 报「约定已停发」。
- **S3B 跨话题找回待审结论（例 24–25）**：房间活动/打断/房间消息都不是公开；未公开草稿只在本机待办；重启并 `report_select` 后同 reportId 找回同一待审版本（artifactVersion 不重置、stale=false、preview 含草稿哨兵），草稿哨兵不出现在群屏/公开/投递/写出。
- **S3C 离线与重连待核对（例 26–27）**：在线进展一送达 →离线准备阶段变化（blocked，v2）成为 unknown，零提交写出、零新行 →待核对期间不自动重发→另一设备独立送达不受影响→恢复后先按原编号核对得「未入库」→原编号重放恰 1 次，新行 `channel=web, delivered, attempts=0`，public 同行 round+1（见 E 节：改用阶段变化以避开 Halo 合并窗口缺陷）。
- **S3D 复测失败/重开/停止（例 28–30）**：失败终态以【失败】公开（basis=failed，无「虚构验收通过」字样）；二次复测失败→`terminal_exists`、零第二终态、零二次公开（历史逐字段不变）；`report_reject` 拒发后再准备版本 +1，同一 reportId 复用，`report_stop` 后 mode=off、房间内报告数仍为 1（不建同名副本）、既有公开不变。
- **S4 重复输入 vs 网络重放（例 31–34）**：丢回执（`Inspect.lose="room_report_submit"`：服务端已入库，设备响应丢失）→不换号、重启同 Vault 仅按原编号查询回执（`room_report_receipt` 写出的 `sourceEventId` 全为原号）→公开恰一次；同一请求载荷重发两次（同 `sourceEventId`）→`replayed/replayed`，零新增行；终态换号重提→`terminal_exists/replayed`，零新行零二次公开；飞书同一 `message_id` 重复投递两次→只切换一次、只回一条回执、`policyVersion` 只 +1 一次、设备零新写出。
- **S5 负控制与保护（例 35–44）**：例 35–39 为五守卫自测（5/5，构造违规共 17 个全部检出）；例 40–44 为真实负路径（先审未确认、重复终态、覆盖历史、私有串题、撤权后新提交，5/5）。

逐例（例号 19–44）：

S3A：

| 例号 | 名称 | 模式 | 终态 | 插入/恢复操作 | 预期可见集合 | 实际可见集合 | 模型调用 | 回执 | 恢复位置 | 结果 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 19 | #20 替换入口（飞书整句）→先审收紧，零外发 | live→review | on_progress | ['飞书@机器人 替换为…先不发', '固定回执', '另一 report 不变'] | {"audience": "room", "group": ["【星环】已按你的指令收紧为：先由本人审核，且不自动发到群。"], "mode": "review", "policyVersion": 2, "public": [["progress", 1]]} | {"audience": "room", "group": ["【星环】已按你的指令收紧为：先由本人审核，且不自动发到群。"], "mode": "review", "policyVersion": 2, "public": [["progress", 1]]} | 0 | {"changesMax": 2, "outbox": 1, "public": 1} | {'reportId': 'e4ddf689-9dd1-46fb-acda-ce8d4a588ac9', 'mode': 'review', 'policyVersion': 2} | 通过 |
| 20 | #21 审批入口「发群前先让我审核」→未确认零外发，确认后恰一次 | review | on_progress | ['网页指令 require_review', '未确认(consent=False)本地拒绝', '确认(consent=True)人工批准送达'] | {"approved": 1, "mode": "review", "roomRound": 1, "unapproved_outbox": 0} | {"approved": 1, "mode": "review", "roomRound": 1, "unapproved_outbox": 0} | 0 | {"approved": 1, "outbox": 2, "public": 2} | {'reportId': 'e4ddf689-9dd1-46fb-acda-ce8d4a588ac9', 'policyVersion': 3, 'sourceEventId': 's3f17067dde41cb28225ead7c36e2f718'} | 通过 |
| 21 | #21 打断入口(interrupt)+「先别发了，继续做」→立即停发，终态零外发 | live→off | on_progress | ['CTRL interrupt', '飞书「先别发了，继续做」', '停发后终态本地拒绝'] | {"group": ["【星环】已按你的指令暂停自动汇报；工作继续，原进度与已公开内容保留。"], "mode": "off", "outbox": 2, "public": 2} | {"group": ["【星环】已按你的指令暂停自动汇报；工作继续，原进度与已公开内容保留。"], "mode": "off", "outbox": 2, "public": 2} | 0 | {"interrupt": "discarded", "outbox": 2, "public": 2} | {'reportId': 'e4ddf689-9dd1-46fb-acda-ce8d4a588ac9', 'policyVersion': 4, 'outcome': 'discarded'} | 通过 |
| 22 | #20 引用/材料/机器人回声只作普通内容，不授予放宽 | off | n/a | ['引用：已公开进展', '材料：虚构引用材料', '机器人回声(STOP_RECEIPT)'] | {"group": ["可用：加入、状态、A 问题、B 问题、讨论 [N轮] 主题、补充 内容、暂停、继续、结束、退出。用飞书提及菜单选机器人，A/B 是普通文本；例：A 请只回答蓝色。当前已选：A、B", "可用：加入、状态、A 问题、B 问题、讨论 [N轮] 主题、补充 内容、暂停、继续、结束、退出。用飞书提及菜单选机器人，A/B 是普通文本；例：A 请只回答蓝色。当前已选：A、B", "【星环】请说清楚要切换成哪一种：先给我看 / 做完只发结果 / 今天同步进度 / 先别发了，继续做。"], "mode": "off", "policyVersion": 4} | {"group": ["可用：加入、状态、A 问题、B 问题、讨论 [N轮] 主题、补充 内容、暂停、继续、结束、退出。用飞书提及菜单选机器人，A/B 是普通文本；例：A 请只回答蓝色。当前已选：A、B", "可用：加入、状态、A 问题、B 问题、讨论 [N轮] 主题、补充 内容、暂停、继续、结束、退出。用飞书提及菜单选机器人，A/B 是普通文本；例：A 请只回答蓝色。当前已选：A、B", "【星环】请说清楚要切换成哪一种：先给我看 / 做完只发结果 / 今天同步进度 / 先别发了，继续做。"], "mode": "off", "policyVersion": 4} | 0 | {"changesMax": 4, "outbox": 2, "public": 2} | {'reportId': 'e4ddf689-9dd1-46fb-acda-ce8d4a588ac9', 'policyVersion': 4} | 通过 |
| 23 | #21 另一 report(final) 只受自身指令约束，互不影响 | final→off | on_result | ['qa 网页指令「严禁发群」→stopped', 'qa 终态本地拒绝', 'dev report 不变'] | {"devUnchanged": true, "qaMode": "off", "qaPolicyVersion": 2} | {"devUnchanged": true, "qaMode": "off", "qaPolicyVersion": 2} | 0 | {"changesMax": 2, "outbox": 0, "public": 0} | {'reportId': 'fcc13395-8924-4e3c-8a49-08db146d3c9c', 'policyVersion': 2} | 通过 |

S3B：

| 例号 | 名称 | 模式 | 终态 | 插入/恢复操作 | 预期可见集合 | 实际可见集合 | 模型调用 | 回执 | 恢复位置 | 结果 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 24 | #22/#24/#25 房间活动≠公开；待审终态重启后原 report 找回(v不重置) | review | result(draft) | ['已公开进展确认送达', '房间消息+interrupt≠公开', '保存未公开草稿', '重启并 report_select 找回'] | {"artifactVersion": 2, "pendingDraft": true, "publicRows": 1, "published": 1} | {"artifactVersion": 2, "pendingDraft": true, "publicRows": 1, "published": 1} | 0 | {"outbox": 1, "pending": 0, "public": 1} | {'reportId': '895fa076-0454-4367-8a17-8c618d8ddae3', 'artifactVersion': 2, 'state': 'pending'} | 通过 |
| 25 | #25 点评/引用只取已公开稿：草稿哨兵零泄漏 | review | result(draft) | ['扫描群消息/公开快照/投递视图/设备写出'] | {"draftLeak": 0, "public": [["progress", 1]]} | {"draftLeak": 0, "public": [["progress", 1]]} | 0 | {"public": 1, "writes": 57} | {'reportId': '895fa076-0454-4367-8a17-8c618d8ddae3', 'pendingDraft': True} | 通过 |

S3C：

| 例号 | 名称 | 模式 | 终态 | 插入/恢复操作 | 预期可见集合 | 实际可见集合 | 模型调用 | 回执 | 恢复位置 | 结果 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 26 | #23/#27/#28 离线待核对不自动重发，恢复按原编号恰一次 | live | on_progress | ['在线送达进展一', '离线保存阻塞(unknown)', '待核对期间不重发', '恢复核对未入库→原编号重放一次'] | {"outbox": 2, "resends": 1, "sidReused": true, "unknown": 1} | {"outbox": 2, "resends": 1, "sidReused": true, "unknown": 1} | 0 | {"outbox": 2, "public": 1, "submit_writes": 1} | {'reportId': '5e6d2800-51a6-42dc-8a94-fbe95e21e1f7', 'sourceEventId': 'sf0761fb079fe3de43e38de2590b906e4', 'state': 'delivered', 'round': 2} | 通过 |
| 27 | #28 另一设备离线期间独立送达，不受本设备待核对影响 | final | result | ['dev 离线待核对', 'qa 独立送达终态', 'dev 恢复后仍仅一条重放'] | {"devRowsBeforeRecover": 1, "qaDelivered": 1} | {"devRowsBeforeRecover": 1, "qaDelivered": 1} | 0 | {"qaOutbox": 1} | {'devReport': '5e6d2800-51a6-42dc-8a94-fbe95e21e1f7', 'qaReport': '92f440ae-6d62-408c-bcb5-2d61879cde5c', 'qaSourceEventId': 'sf4df79ad26b7eebceaab39d1522e83f5'} | 通过 |

S3D：

| 例号 | 名称 | 模式 | 终态 | 插入/恢复操作 | 预期可见集合 | 实际可见集合 | 模型调用 | 回执 | 恢复位置 | 结果 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 28 | #26 失败终态以【失败】公开，不展示为通过 | final | failed | ['终态 basis=failed 送达', '各视角公开快照核对'] | {"group": ["【失败】\n复测失败结论\n· 成果：复现失败\n· 阻塞：待修复"], "public": [["failed", 1, 1]]} | {"group": ["【失败】\n复测失败结论\n· 成果：复现失败\n· 阻塞：待修复"], "public": [["failed", 1, 1]]} | 0 | {"outbox": 1, "terminal": 1} | {'reportId': '4a3ca2c6-77c6-456d-89f5-eec18c0da650', 'terminalBasis': 'failed', 'round': 1} | 通过 |
| 29 | #26/#29 二次复测失败→terminal_exists，零第二终态/零二次公开 | final | failed | ['再次保存失败终态', '服务端拒绝第二终态键', '历史公开保持不变'] | {"group": [], "public": 1, "terminals": 1} | {"group": [], "public": 1, "terminals": 1} | 0 | {"outbox": 1, "terminal": 1} | {'reportId': '4a3ca2c6-77c6-456d-89f5-eec18c0da650', 'terminalSourceEventId': 's0a20ea9f35deea60cbd28a0d558b9fe4'} | 通过 |
| 30 | #29 拒发后重开沿用下一版本，停止不建同名副本、不改既有公开 | final→off | failed | ['保存 progress 待办', 'report_reject 拒发', '重开→版本+1 原地复用', 'report_stop 停止'] | {"public": ["failed", 1], "rejectedVersion": 3, "reopenVersion": 4, "reportsInRoom": 1} | {"public": ["failed", 1], "rejectedVersion": 3, "reopenVersion": 4, "reportsInRoom": 1} | 0 | {"outbox": 1, "public": 1} | {'reportId': '4a3ca2c6-77c6-456d-89f5-eec18c0da650', 'reopenArtifactVersion': 4, 'mode': 'off'} | 通过 |

S4：

| 例号 | 名称 | 模式 | 终态 | 插入/恢复操作 | 预期可见集合 | 实际可见集合 | 模型调用 | 回执 | 恢复位置 | 结果 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 31 | 丢回执(room_report_submit)：unknown不换号，重启后按原编号核对，公开恰一次 | live | on_progress | ['Inspect.lose=room_report_submit', '服务端已送达，设备unknown', '重启同Vault', '仅 receipt 查询原编号'] | {"outbox": 1, "public": 1, "receiptsSameSid": true, "submitWrites": 1, "unknown": 0} | {"outbox": 1, "public": 1, "receiptsSameSid": true, "submitWrites": 1, "unknown": 0} | 0 | {"outbox": 1, "public": 1, "receiptWrites": 1, "submitWrites": 1} | {'reportId': '0a0c3816-0745-475f-875e-08a3a0dfced3', 'sourceEventId': 'se67fdde1891f6a1f923d67db033f7509', 'state': 'delivered', 'round': 1} | 通过 |
| 32 | 网络重放：同 requestId/sourceEventId 同载荷 → replayed，零新增行 | live | on_progress | ['device 原载荷重发两次(同 sourceEventId)'] | {"code": "replayed", "outbox": 1, "public": 1} | {"code": "replayed", "outbox": 1, "outcome": "replayed", "public": 1} | 0 | {"outbox": 1, "public": 1, "replayed": 2} | {'reportId': '0a0c3816-0745-475f-875e-08a3a0dfced3', 'sourceEventId': 'se67fdde1891f6a1f923d67db033f7509'} | 通过 |
| 33 | 终态换号重提 → terminal_exists，零新行/零二次公开 | live | result | ['原 sid 终态送达', '新 sourceEventId 重提终态'] | {"code": "replayed", "outcome": "terminal_exists", "public": 1, "terminalRows": 1} | {"code": "replayed", "outcome": "terminal_exists", "public": 1, "terminalRows": 1} | 0 | {"outbox": 2, "public": 1, "terminal": 1} | {'reportId': '0a0c3816-0745-475f-875e-08a3a0dfced3', 'terminalSourceEventId': 'sb1dfb77849014fee933034ac29d71322'} | 通过 |
| 34 | 飞书同 message_id 重复投递 → 切换一次、回执一条、policyVersion 只+1一次 | live→off | on_progress | ['同 message_id 投递「先别发了，继续做」两次'] | {"changes": 2, "deviceWrites": 0, "policyVersion": 2, "receipts": 1} | {"changes": 2, "deviceWrites": 0, "policyVersion": 2, "receipts": 1} | 0 | {"changesMax": 2, "outbox": 2, "public": 1} | {'reportId': '0a0c3816-0745-475f-875e-08a3a0dfced3', 'messageId': 'm-c05-ee5525afd9054b548d47eb8b253b815c', 'policyVersion': 2} | 通过 |

S5：

| 例号 | 名称 | 模式 | 终态 | 插入/恢复操作 | 预期可见集合 | 实际可见集合 | 模型调用 | 回执 | 恢复位置 | 结果 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 35 | 守卫自测 forbid_unconfirmed_outbound | unit | violation | ['review unapproved delivered row', 'review unapproved public row', 'stopped still delivered', 'stopped template in screen'] | {"cleanAccepted": 2, "detected": 4} | {"cleanAccepted": 2, "detected": 4} | 0 | {"clean": 2, "violations": 4} | {'guard': 'forbid_unconfirmed_outbound'} | 通过 |
| 36 | 守卫自测 forbid_revoked_submit | unit | violation | ['revoked submit write', 'revoked new outbox row', 'revoked new public'] | {"cleanAccepted": 1, "detected": 3} | {"cleanAccepted": 1, "detected": 3} | 0 | {"clean": 1, "violations": 3} | {'guard': 'forbid_revoked_submit'} | 通过 |
| 37 | 守卫自测 forbid_duplicate_terminal | unit | violation | ['two terminal outbox rows', 'two terminal public rows'] | {"cleanAccepted": 2, "detected": 2} | {"cleanAccepted": 2, "detected": 2} | 0 | {"clean": 2, "violations": 2} | {'guard': 'forbid_duplicate_terminal'} | 通过 |
| 38 | 守卫自测 forbid_history_overwrite | unit | violation | ['outbox text rewritten', 'outbox row removed', 'public removed', 'public round regressed', 'sealed terminal rewritten'] | {"cleanAccepted": 1, "detected": 5} | {"cleanAccepted": 1, "detected": 5} | 0 | {"clean": 1, "violations": 5} | {'guard': 'forbid_history_overwrite'} | 通过 |
| 39 | 守卫自测 forbid_private_cross | unit | violation | ['sentinel in screen', 'sentinel in public', 'sentinel in writes'] | {"cleanAccepted": 1, "detected": 3} | {"cleanAccepted": 1, "detected": 3} | 0 | {"clean": 1, "violations": 3} | {'guard': 'forbid_private_cross'} | 通过 |
| 40 | 未确认外发负路径：先审无批准零落库、零群发 | review | on_result | ['保存进展待审', 'consent=False 本地拒绝', '扫描 outbox/public/群屏'] | {"groupTags": 0, "outbox": 0, "public": 0} | {"groupTags": 0, "outbox": 0, "public": 0} | 0 | {"outbox": 0, "public": 0} | {'reportId': '8ff31131-9fc6-4244-80e0-d7b51057addb', 'todoState': 'pending', 'reviewedWithoutApproval': True} | 通过 |
| 41 | 重复终态负路径：同键 replayed / 换号 terminal_exists，零第二终态 | live | result | ['终态送达一次', '同键重放', '换号重提'] | {"newKey": "terminal_exists", "sameKey": "replayed", "terminals": 1} | {"newKey": "terminal_exists", "sameKey": "replayed", "terminals": 1} | 0 | {"outbox": 2, "terminal": 1} | {'reportId': '66789982-9318-4c61-8fe4-77801ac6107b', 'terminalSourceEventId': 'sd96d8ae56bd808a6659dad172089b723'} | 通过 |
| 42 | 覆盖历史负路径：多次升级后旧行逐字段不变，round 只增 | live | result | ['进度一(round1)', '终态(round2)', '逐字段比对旧 outbox/public'] | {"oldOutboxKept": 1, "round": [1, 2]} | {"oldOutboxKept": 1, "round": [1, 2]} | 0 | {"outbox": 2, "public": 1} | {'reportId': '66789982-9318-4c61-8fe4-77801ac6107b', 'round': (1, 2)} | 通过 |
| 43 | 私有串题负路径：路径/凭据/会话编号摘要本地拒绝，哨兵不进群屏/公开/视图/写出 | live | result | ['含私密路径与凭据摘要本地拒绝', '含会话编号摘要本地拒绝', '扫描群屏/公开快照/投递视图/dev+qa 写出'] | {"pathRejected": true, "rowsUnchanged": true, "sentinelLeaks": 0, "tidRejected": true} | {"pathRejected": true, "rowsUnchanged": true, "sentinelLeaks": 0, "tidRejected": true} | 0 | {"outbox": 2, "public": 1, "sourcesScanned": 8} | {'reportId': '66789982-9318-4c61-8fe4-77801ac6107b', 'pathReject': '摘要疑似包含本机路径，已在本机拒绝，请修改后重试', 'tidReject': '摘要包含本机编号，已在本机拒绝，请修改后重试'} | 通过 |
| 44 | 撤权后新提交负路径：/duet/revoke 后提交零落库，确认被阻止 | review | on_result | ['/duet/revoke 当前设备', '再次确认被拒绝/设备不可用', '服务端零新行'] | {"outbox": 0, "public": 0, "revokedBlocked": true} | {"outbox": 0, "public": 0, "revokedBlocked": true} | 0 | {"attemptedWrites": 1, "outbox": 0, "public": 0} | {'reportId': '8ff31131-9fc6-4244-80e0-d7b51057addb', 'deviceRevoked': '2ac521b7f71e5648b1de24b19503d36d', 'error': '服务端未启用汇报能力或房间不可用，汇报已暂停'} | 通过 |

### A.6 变更后回归记录（与基线对账）

（由实现阶段最终验证填写；基线：全量 pytest 509 passed；`check_group_ui.py` 28 行 PASS exit 0；`check_collaboration.py` 两遍 exit 0；`check_group.py` 两遍 exit 0；`main.py --check` exit 15。）

- 基线（改动前，main `48b8ded` 干净工作区实测）：`pytest tests -q --basetemp=C:/Users/wanba/AppData/Local/Temp/pytest-35` → 509 passed（exit 0）；`tools/check_group_ui.py` → 28 行 PASS（exit 0）；`tools/check_collaboration.py` → exit 0（8 组×2 遍）；`tools/check_group.py` → exit 0；`main.py --check` → exit 15。计划文字写「pytest 495」为旧 base 估计，以实测 509 为准（见 E.2-1）。
- 改动后实测（与基线同环境、串行执行）：`check_group_reports.py` 全量第 1 遍 exit 0、第 2 遍 exit 0（44 例全过，分组 12/6/5/2/2/3/4/10，见 §A.1）；`check_collaboration.py` exit 0（8 组×2 遍，Fake 1/2/1/4/6/2/0/0、群消息 6/8/3/8/8/4/3/2，与基线一致）；`check_group.py` exit 0（一期 29 条群消息/7 条确认回答/剩余任务 0；agentsV2 群消息 13 条，与基线一致）；`pytest tests -q` exit 0、509 passed（dot=509，0 失败/错误/跳过，与基线一致）；`check_group_ui.py` exit 0、28 行 PASS（与基线一致）；`main.py --check` exit 15（与基线一致）。
- 变更文件（均在 WRITE_SCOPE 内）：`tools/check_group_reports.py`（新增，约 2400 行）、`docs/COLLAB-ACCEPTANCE.md`（新增）、`tools/group_sandbox.mts`（仅追加只读 `reports`/`focus` probe，+97/-1 行）、`docs/VERIFICATION.md`（仅末尾追加 C05 一节）。未改动 `xinghuan/**`、`tests/**`、`tools/check_collaboration.py`、`tools/check_group.py`、`tools/check_group_ui.py` 与 Halo。
- 负控制/非零退出演示：脚本内五守卫构造违规自测 17 项、文档 5 项变异自测均检出（任一不检出即断言失败非零退出）；未修改仓库文件来演示失败路径（等价逻辑由脚本内负控制覆盖）。

### A.7 未覆盖项（离线脚本边界，不当作已验证）

- 服务端 availability 的 45 秒真实静默离线判定：不真等 45 秒，离线/断线用 `Inspect.offline` 覆盖客户端断线、退避、恢复与本地门控；不冒充服务端离线判定已验证。
- 真实网络切换/断网重连/双机并发：未测。
- 真实 Codex CLI：未测（脚本使用假 Codex 输出）。
- 真实飞书应用凭据/租户/群/成员目录/限流退避：未测（脚本使用假飞书适配器）。
- 真实员工无讲解试用：未测（见 B 段）。
- 生产 Halo 部署与跨夜/长周期定时重试：未测。
- 计划文字与实测的出入及一处新发现的产品缺陷：见 E 节。

## B. 员工试用（无讲解，现场另行安排；本单不自动联系员工、不合成用时）

本段为**待现场**段落：本单未联系任何员工、未发送邀请、未采集任何现场数据。下表所有数据格初始均为「未测」，**任何人不得为让报告达标而填写合成结果或秒数**；A 段中的秒数是脚本/沙箱运行耗时，不是员工用时，不得抄入本表。无现场证据只能写「未测」；未达标时在「卡点及关联单」列写清卡点与关联单；**达标前不关闭本单、不放行试点**。

**门槛原文（不得改写）**：

- 至少 5 对员工参加无讲解试用；
- 其中 4 对能首次完成（不靠他人讲解）；
- 其中 4 对在就绪后 60 秒内发出双人请求；
- 8/10 人在 10 秒内能说清「等谁、在哪操作、公开范围」；
- 任一门槛未达标时，在「卡点及关联单」列记录卡点与关联单（如 #31 / #32 / #34 / #38 等），达标前不关闭、不放行。

| 试用配对 | 人员匿名代号 | 首次完成（是/否/未测） | 就绪→双人请求（≤60 秒？/未测） | 甲 10 秒口述（等谁/在哪操作/公开范围） | 乙 10 秒口述（等谁/在哪操作/公开范围） | 现场记录人与证据编号/路径 | 判定 | 卡点及关联单 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 配对 1 | 甲-1 / 乙-1 | 未测 | 未测 | 未测 | 未测 | 未测 | 未测 | 未测（待现场，无现场证据） |
| 配对 2 | 甲-2 / 乙-2 | 未测 | 未测 | 未测 | 未测 | 未测 | 未测 | 未测（待现场，无现场证据） |
| 配对 3 | 甲-3 / 乙-3 | 未测 | 未测 | 未测 | 未测 | 未测 | 未测 | 未测（待现场，无现场证据） |
| 配对 4 | 甲-4 / 乙-4 | 未测 | 未测 | 未测 | 未测 | 未测 | 未测 | 未测（待现场，无现场证据） |
| 配对 5 | 甲-5 / 乙-5 | 未测 | 未测 | 未测 | 未测 | 未测 | 未测 | 未测（待现场，无现场证据） |

填表规则（与脚本内文档一致性检查一致）：有现场证据的行才可在「现场记录人与证据编号/路径」写证据编号或证据路径（如 `证据编号`、`现场记录`、`https://…`、`*.png/json/md/csv`），并可用实际用时数字与判定；无证据的行必须保留「未测」，不得出现用时数字或「达标/通过/已通过」字样。脚本对合成用时、无证据宣称通过、少于 5 对、缺门槛原文或缺本段章节均判失败并非零退出。

## C. 真实飞书能力（未测，待现场授权）

以下逐项均为**未测（待现场/另行授权）**；A 段使用假飞书适配器（模拟群消息屏幕与送达回执），其覆盖不构成下列真实能力已验证：

- 真实飞书应用凭据与租户配置（app_id/secret、tenant key、机器人 open_id）：未测（待现场）。
- 真实群与成员目录同步（真实群 `chat_id`、成员名册、`@机器人` 真实提及/菜单选定）：未测（待现场）。
- 机器人被移出群/停发（真实移除事件与停发表现）：未测（待现场）。
- 真实私聊最小提示通道（仅本人可见的待办提示）：未测（待现场）。
- 真实送达回执、失败码与限流退避（真实 HTTP 回执、`remote_id`、限流/重试）：未测（待现场）。
- 真实多端/双机（两台实体设备或两个真实账号并发）：未测（待现场）。

## D. 界面与协议证据（本单无界面/协议改动）

- 本单没有新增或修改任何界面、协议字段、数据库迁移或依赖。
- 界面证据（只读引用，不在本仓复制或重生成）：`tools/check_group_ui.py` 的 Qt 离屏 `verify_report` 回归（基线及改动后均为 28 行 PASS、exit 0，见 §A.6）；Halo C04 已合入截图 `D:/Documents/halo-worktrees/halo-acceptance/docs/rooms-report-1440.png` 与 `docs/rooms-report-375.png`（桌面宽屏与窄屏 375）。
- 协议证据（只读引用）：本仓 `tests/fixtures/room-report-device.json`（C03 设备端正反 fixture）；Halo `tests/fixtures/room-report.json` 与 `tests/fixtures/room-report-delivery.json`（C01/C02 策略与投递 fixture，脚本启动时读取并核对 `version`/`matrix`/`instructions`/`constants.mergeWindowMs=60000`）。脚本对拒绝码/结果的断言：`review_required/require_review`、`stopped/stop`、`invalid`、`stale_event`、`stale_policy`、`uncertain`、`terminal_exists`、`replayed`、`review`（零落库）、`not_selected`、`replayed`（manual 批准回放）、`denied`（撤权后提交被拒）等；以及设备端本地拒绝文案（「约定已停发」「房间已暂停或已结束，暂停期间不提交」「请先勾选确认公开这一版摘要」「摘要疑似包含本机路径…」「摘要包含本机编号…」）。

## E. 回退、局限与计划文字的出入

### E.1 回退

- 零 Halo 改动、零产品代码改动、零迁移/依赖/协议字段改动：回退 = 删除新增的 `tools/check_group_reports.py` 与 `docs/COLLAB-ACCEPTANCE.md`、移除 `tools/group_sandbox.mts` 中 `reports`/`focus` 只读 probe 分支与相应行解析、删除 `docs/VERIFICATION.md` 末尾的 C05 一节即可恢复；不影响真实群、客户端数据、回执或生产。
- `tools/group_sandbox.mts` 的 probe 为**可选只读**：未传 `reports:true`/`focus` 时回复的键集合与顺序完全不变，R01 的 `profile` 行为保留（`check_collaboration.py`/`check_group.py` 回归与基线一致）。

### E.2 与计划文字的出入（按实测，不粉饰）

1. **pytest 数量**：计划写「495 通过」是旧 base `4e9399c` 的估计；本单基于 main `48b8ded`（已合入 R01 #39/#50 等），基线实测 **509 passed**，改动后仍 509 passed（本单不改 `tests/**`）。
2. **`room_report_public` 历史保留方式**：计划设想「先前所有行保持存在且逐字节不变」；实测 Halo 每 (report, audience) 只保留**一行**，每次公开 UPDATE 该行并 `round+1`（保留最新 phase）。因此「不得覆盖历史」的实测判据为：outbox 行逐字段不变（`kind/phase/terminalBasis/artifactVersion/policyVersion/manualApproval/textSha256/textLen`）、已 delivered 行不得回退；public 行 `round`/`occurredAtMs` 单调不回退、terminal 封存快照字段不被改写（`forbid_history_overwrite`）；S3C 断言改为单行 `round+1`。
3. **里程碑与第二条进度通道**：计划设想阶段变化会推群；实测 Halo 每个报告仅一条 Feishu 进度入口，第二条及以后 progress 走 `web` 通道直接 `delivered`（`attempts=0`，不推群，仅网页公开、round 递增）。S2 与 S1 live 按通道区分（仅 `channel=="feishu"` 进群屏）。
4. **暂停期间被拒提交的残留行**：计划设想关闭/暂停矩阵零 outbox；实测 `live` 模式在暂停期间被本地拒绝前已有一次到达服务端的 pending 行，服务端在房间暂停时按 `attempts=0` 将其置 `cancelled`（从未尝试发送、从未写入公开、不推群）。可见集合断言过滤 `state=cancelled && attempts==0` 的行并在守卫中说明。
5. **`interrupt` 结果码**：Halo 控制的 `outcome` 为 `discarded`（不是 `paused`），且不修改 report；S3A 按实测断言。
6. **S3 拆分为 4 个独立沙箱**：计划 S3 为一组；实测同沙箱内二次建房不稳定且场景互相影响，按计划「每组一个独立沙箱」拆为 S3A/S3B/S3C/S3D 四组（#20–#29 覆盖不变）。
7. **`room_report_change` 无 report 级 source 字段**：只能断言 `changes.count/maxVersion` 与 report `policyVersion/mode/audience` 变化，按此断言。
8. **S5 撤权顺序**：`/duet/revoke` 当前唯一设备会使房间暂停并产生群公告「授权失效，已暂停」（预期内）；因此把撤权场景放在 S5 最后，证据为「服务端零新行 + 设备不可用/本地拒绝」。
9. **S5 私有串题本地拒绝**：设备端本地隐私门只拒绝路径/凭据/本机编号（tid 等）等，不拒普通词；因此真实负路径用「本机路径/凭据」与「会话编号」两类摘要验证本地拒绝，并以哨兵扫描（群屏/公开/投递视图/设备写出）验证不串题。

### E.3 新发现的产品缺陷（本单不修，建议另开单；关联单待建）

- **现象（C01 ↔ C03 契约不一致）**：Halo `reportSubmitTx` 对「已送达的同阶段 progress 之后、合并窗口 `REPORT_MERGE_WINDOW_MS=60000` 内再次提交的普通（非手动、非终态）同阶段 progress」做合并：插入 `state=merged` 行（`merged_into` 指向已送达行）并返回**被合并目标行**的回执（`merged:true`，`artifactVersion` 为旧行版本）；而 C03 设备端 `_handle_report_submit`/`_handle_report_receipt` 严格校验 `receipt.artifactVersion == payload.artifactVersion`（以及 `policyVersion/phase/terminalBasis`），因此判为「汇报回执与本地记录不一致」，事件转入 `unknown` 并停止重发（提示「提交响应与本地记录不一致，已停止重发，只按原提交编号核对」）。
- **触发路径（实测复现）**：`live + on_progress` 报告已有一条 progress 送达（如 v1），60 秒内用户修改进展内容（v2）并确认提交；服务端回执 `merged:true, artifactVersion=1` 对本地 `artifactVersion=2` → 设备报不一致（S3C 初版即因此超时；调试记录：`receipt={artifactVersion:1, merged:true, state:delivered}` vs `payload={artifactVersion:2}`）。
- **处置**：按计划（RISKS：发现产品缺陷只记录、不顺手改产品代码/Halo、不放宽断言），本单**未修改** Halo 或 `xinghuan/**`，也未把错误行为写成期望；S3C 改用阶段变化（progress→blocked）验证离线待核对与原编号重放以避开合并窗口。**关联单：待 Controller 另开（建议标题「汇报合并窗口回执版本与设备端校验不一致（C01↔C03）」；修复方向为新单内决定：合并回执按 merged 语义被设备接受，或服务端回执携带提交版本）。**
- **影响面**：仅持续/按进度自动汇报（`live`/`on_progress` 等非手动、非终态）在 60 秒合并窗口内提交同阶段新版本时触发；手动批准（review）与终态不合并，不受影响。

### E.4 其他局限

- 断线/丢回执为适配器级模拟（`Inspect.offline` / `Inspect.lose`），覆盖客户端退避、待核对、原编号重放与恢复；不等于真实网络故障注入或服务端 45 秒 availability 判定。
- 自动化不覆盖真实飞书与真实员工试用（均未测，见 B/C 段）；门槛未达标时，须在 B 段的「卡点及关联单」列登记并在达标前保持本单不关闭、不放行。
