# 验证记录

## R01 Windows 候选包、两仓兼容与分阶段回退（Issue #39）

**不构成发布或试点放行**：本节只记录离线、合成数据下的可复现证据；打包成功与离线全绿不能替代 C05（#35）、T08（#10）复跑、现场冒烟与负责人复核，放行仍按 [飞书群双机试点手册](GROUP-PILOT.md) 登记。完整发布说明、候选登记表模板与回退清单原文见 [协作候选发布与回退](COLLAB-RELEASE.md)。

基线与环境（Windows 11 x64 + Git Bash）：

- Agent-chat 基线 `4e9399cbc3d49be76d998eacb18e663d85660fc4`；Halo 只读验收源 `aa5bfd278acc4cee2a906d1eeb8e7e5ed90a243b`（`git status --short` 为空，未改任何 Halo 文件）。
- `py -3.12` = 3.12.10；Node v22.23.4；PyInstaller 6.22.3、PySide6-Essentials 6.12.1（`requirements-build.txt` 未改）；安装包版本取 `xinghuan.VERSION` = `pyproject.toml` = 1.2.1，`v0.6` 仅为设计编号。
- 全量 pytest：基线 495 项；本单新增 `tests/test_release.py` 11 项，合计 **506 passed**（退出 0）；`ruff check` 对新增/修改工具与测试无告警。
- `py -3.12 main.py --check` 本机**退出 15**：11–14（图形离屏/DPAPI/PyNaCl/异常）阶段未触发，15 为 Codex 检测失败——本机 `codex-cli 0.162.1` 缺少 README 要求的 0.179.0 的队列能力。这是环境事实与未覆盖项，不记为通过，也不代表打包结构失败。
- 两仓回归：`tools/check_group.py` 两遍均退出 0（一期 29 条群消息与 agentsV2 既有计数不变）；`tools/check_release_matrix.py` 两遍均退出 0（见下表）；既有 `tools/check_collaboration.py` 在本 worktree 与未改动的 main 基线（`4e9399c`）上均于 G1 的 `todo_decide(reply)` 抛出 `Problem: 授权已撤销，已停止新生成，请求已保留`（退出 1），属既有基线/环境问题、非本单改动引入（该脚本、`xinghuan/**`、既有测试与 Halo 均未改，`tools/group_sandbox.mts` 仅新增可选 `profile` 且缺省路径等价），记为未覆盖项、不计通过。
- 既有 M09/M10/B10 记录与基线脚本 `tools/check_group.py`、`tools/check_collaboration.py`、`tools/check_group_ui.py` 的语义不变。

候选构建（独立空目录；输出只落 `<out>/build` 与 `<out>/dist`，不联网、不上传、不发布、不注册产品）：

```powershell
py -3.12 tools\freeze.py --out "<C 盘空目录>"
py -3.12 tools\msi.py --out "<C 盘空目录>"
py -3.12 tools\release.py --out "<C 盘空目录>"
py -3.12 tools\verify_release.py --out "<C 盘空目录>" --allow-codex-unavailable
```

实测（C 盘两个独立空目录各按三命令构建一次，均退出 0）：`freeze` 在 `<out>/dist` 生成 `XinghuanDuet`（192 个文件）与 `XinghuanRelay`（30 个文件）；`msi` 打印 `MSI XinghuanDuet-1.2.1-x64.msi payload 192 components 16`；`release` 打印三个 zip 名与字节数（桌面约 51.2 MB、中转约 8.83 MB、源码约 556 KB，随构建时间戳略有差异）与 `SHA256SUMS.txt 4 行 已写入 <out>\dist\SHA256SUMS.txt`（顺序：桌面 ZIP、中转 ZIP、源码 ZIP、MSI）。两次构建的产物名、4 行清单格式与归档条目数一致（桌面 192、中转 30、源码 83，源码包 83 项内容 CRC 完全相同）；两次摘要值不同（可执行文件内嵌构建时间戳与归档时间），不要求相等、不宣称字节级可复现；两次摘要登记见实现 Handoff/PR。`assets.py` 会确定性重写受版本控制资产：`git diff --exit-code -- docs/star.png docs/star.ico docs/licenses` 为空；本机 `assets.py` 从已安装包复制许可文本（含 CRLF 混合行尾，与仓库 LF 规范化后内容一致），验证完成后已把这 5 个许可文件还原到 HEAD，避免把生成资产噪声留在工作区；仓库无 `dist/`、`build/` 残留。

`verify_release.py` 断言与实测：

- 默认严格模式要求打包桌面 `--check` 退出 0；本机 `codex-cli 0.162.1` 下严格模式退出 1（`AssertionError: 桌面 --check 失败 exit=15`，此前已 PASS 产物/摘要、源码包与白名单、文档与回退顺序、桌面与中转包内容），未放宽。显式 `--allow-codex-unavailable` 时退出 0，并打印 `WARN/未覆盖：Codex CLI 未就绪（--check=15），已按 --allow-codex-unavailable 标记未覆盖，不计通过`（便携桌面与 MSI payload 各一次）及 `WARN/未覆盖：Codex CLI 未就绪时的打包桌面 --check（exit 15/16）不计通过`；11–14 一律结构失败。全绿需在具备 Codex CLI 0.179.0 的机器/流水线去掉该参数复跑。
- 实测 PASS 行（两个空目录构建的候选均退出 0）：`产物清单与摘要：版本 1.2.1（semver 且与 pyproject.toml 一致，拒绝 0.6/v0.6），4 行 SHA256SUMS.txt 与实际文件一致`；`源码包与白名单逐一相等（83 个文件，含 tools/group_events.json、server/README.md、server/*.patch）`；`源码包禁止项为空，docs/COLLAB-RELEASE.md 与 docs/VERIFICATION.md 存在，回退四阶段顺序正确`；`desktop 包内容与 Qt 策略通过（192 个文件，根目录与 _internal 允许集合、禁止项、哨兵均为空）`；`relay 包内容与 Qt 策略通过（30 个文件，根目录与 _internal 允许集合、禁止项、哨兵均为空）`；`打包中转 init/serve/health/重复写/清理`；`MSI 管理解包 payload 与便携包 manifest 相等（192 个文件），未注册产品`；`注册表 HKCU\Software\Xinghuan\Duet 与用户数据目录快照未变化`；`回退清单顺序：先停派发和外发 → 再核实未决回执 → 关闭新增能力 → 切回兼容客户端与服务端`；`通过：R01 发布校验（离线、结构断言全部通过）`。
- 结构断言：`SHA256SUMS.txt` 恰 4 行且名称/顺序/摘要与实际文件一致、`dist` 无未登记产物、版本 semver 且与 `pyproject.toml` 一致并拒绝 `0.6`/`v0.6`；源码包 manifest 与 `release.sources()` 逐一相等（含 `tools/group_events.json`、`server/README.md`、`server/*.patch`、`docs/COLLAB-RELEASE.md`），禁止项为空；桌面/中转/MSI 管理解包 payload 的根目录允许集合、必需文档字节一致、Qt 必需模块/平台插件存在且允许集外 Qt6 模块为零、`_cffi_backend*.pyd` 存在、无测试数据/缓存/私有配置/密钥/数据库/哨兵文本；`--check` 前后解包目录 manifest 不变；打包中转 `init/serve/health/重复写/清理` 通过；`msiexec /a` 管理解包 payload 与便携桌面 manifest 相等；`HKCU\Software\Xinghuan\Duet` 与 `%LOCALAPPDATA%\XinghuanDuet` 快照不变。
- 负控制实测（临时副本，不改仓库/候选；均退出 1 并指出具体项）：`SHA256SUMS.txt` 删一行 → `SHA256SUMS.txt 应为 4 行，实际 3 行`；中转 ZIP 追加 1 字节 → `摘要不匹配：XinghuanRelay-1.2.1-x64.zip`；桌面包与便携目录同时放入 `private.key`/`tests/fixtures/a.json`/`__pycache__/x.pyc` 并更新摘要 → `('desktop', ['根目录含未允许项：__pycache__', '根目录含未允许项：private.key', '根目录含未允许项：tests', '包内含禁止目录：tests/fixtures/a.json', …])`；源码包追加 `.env` 并更新摘要 → `('源码包清单与白名单不一致', ['.env'])`。

两仓兼容矩阵实测（`py -3.12 tools/check_release_matrix.py`，需 `TEAHOUSE_SOURCE` 指向只读 Halo；仅回环、每组建独立临时 PG 库与 Vault、串行；退出 0，连续两遍计数一致）：

| 组 | 服务端 profile / 客户端 | 可用入口 | 不可用入口 | 一期旧模式 | 禁工具 | 撤销 | 凭据不进包 | 实测计数 |
|---|---|---|---|---|---|---|---|---|
| M1 新服务关闭新开关 × 旧桌面 | `agentsV2` / 仅 V1 旧协议客户端代理 | V1 单问/接力/暂停恢复/成员变化全流程 | `collabV1` 不回显；`room_inbox`/`room_report_get`/`room_decide` 被拒；无首页/本房待办/汇报入口 | 29 条群消息 / 7 条确认回答 | 全部 V1 模型输入含固定边界句 | 撤销后连接失效、请求被拒、零新写 | 请求/提示/群消息/私聊无凭据或哨兵 | 可用 1，不可用 4，Fake 9，写请求 103，撤销后新提交 0 |
| M2a 新桌面 × 新服务（仅关闭协作开关） | `agentsV2` / 新桌面 `GroupClient`（`home_watch` 开） | agentsV2 既有绑定/轮询（`check_group.suite_v2` 13 条群消息） | 协商无 `collabV1` 回显→首页 0 行固定提示失败关闭；`room_inbox` 被拒；`todo_enable`/`report_enable` 固定提示「请先绑定话题 Agent」；零 `room_decide`/零 Codex | 13 条群消息 | 旧模式输入含边界句；禁用能力零生成 | 撤销后连接失效、零新写 | 请求/提示/日志无凭据或哨兵 | 可用 1，不可用 4，Fake 5，写请求 93，撤销后新提交 0 |
| M2b 新桌面 × 旧服务（旧 V1 形状） | `v1` / 新桌面 `GroupClient`（`home_watch` 开） | 探测被拒后退回 V1，V1 绑定/单问/回执可用 | 首页固定提示「当前服务端未启用话题协作，首页待办不可用」；零 `room_agents`/`room_decide`/`room_report_*` | V1 单问 + 回执 4 条群消息 | 模型输入含边界句 | 撤销后连接失效、零新写 | 请求/提示/日志无凭据或哨兵 | 可用 1，不可用 1，Fake 1，写请求 21，撤销后新提交 0 |
| M3 两端新版逐项启用 | `collab` / 新桌面 `GroupClient`（dev 两台设备、qa 一台） | ① 协作基线（仅 `room_list`/`room_agents`）与同服务端 V1 单问 4 条群消息；② 首页待办只读 1 条最小投影行；③ 本房待办核对/草稿/`reply`/`later`/`useAgent`（Fake 恰 1 次，输入含材料/问题/边界句、不含草稿），回执丢失后按原 `requestId` 核对 `settled`、公开答复恰 1 次、群消息不改写；④ 仅 `room_report_get{roomId,agentsV2,collabV1}`（10 秒间隔，无重试循环）；⑤ 注入工具活动后仅提交一次 `room_result(status=blocked，无正文)`；⑥ 逐项关闭后入口消失、零新请求、已提交台账/记录保留、协作基线仍可用 | ① 未启时零 `room_inbox`/`room_decide`/`room_report_*`；③ 丢回执期台账 `unknown` 不换号；④ 未在网页创建本人约定→固定提示「尚无本人汇报约定；请先在网页创建并绑定本机 Agent 与话题」，零 `room_report_submit/decide/receipt`；⑤ 群内固定提示「答复已拦截」，房间/请求 `paused`，零新公开、零新生成；⑦ 撤销 dev 后设备失效、群内「授权失效，已暂停」、qa 设备不受影响、qa 待办被拒「房间已暂停或已结束，暂停期间不提交」 | 同服务端 V1 单问一轮通过（4 条群消息） | 全部 Fake 输入含边界句；工具活动只提交 `blocked` 结果 | 撤销 dev 一台设备后零新提交，另一设备连接不受影响 | 请求体/视图/提示/群消息无凭据或哨兵 | 可用 7，不可用 1，Fake 3，写请求 161，撤销后新提交 0 |
| 合计 | 四组串行 | — | — | — | — | — | — | 可用 10，不可用 10，Fake 18，写请求 378，撤销后新提交 0；端口与临时目录已回收 |

- M1「旧桌面」与 M2b「旧服务」是**协议级离线代理**（关闭开关的服务端 profile + 仅 V1 客户端），不是历史版本二进制真机；不能据此断言跨版本升级/回退。
- M3 ④ 只覆盖未创建网页约定时的失败关闭；C03 汇报正例端到端由 C05 #35 覆盖（客户端规则仍由 `tests/test_group_report.py` 覆盖）。
- 矩阵附带 `tests/fixtures/release_matrix.json` 正反 fixture（策略函数级），不替代两仓脚本结果。

回退顺序（与 `tools/release_policy.py` 的 `ROLLBACK_STAGES` 及 `docs/COLLAB-RELEASE.md` 第 7 节同源，顺序不可交换）：

1. `stop_dispatch_outbound` 先停派发和外发：停止监听与 worker（关闭 `WB_ROOM_ENABLED`），各设备关闭/隐藏新增外发能力并暂停确认；核对群消息、`room_outbox`、`room_entry_outbox`、`room_job` 至少两个周期无新增。不得先删数据、先卸载客户端或先关服务端。
2. `verify_pending_receipts` 再核实未决回执：逐项核对服务端 `room_outbox.needs_check`、`room_entry_outbox.needs_check`、`room_inbox` 未决与客户端 `inbox_*`/`report_*` 待核对台账，对照公开时间线与群消息；只允许按原 `requestId`/`sourceEventId` 核对，禁止换号补发、重复公开或清零重试计数。
3. `disable_new_features` 关闭新增能力：关闭 `WB_ROOM_COLLAB_V1`（按需再关 `WB_ROOM_AGENTS_V2`），隐藏/停用首页待办、话题绑定、本房待办、进展汇报，停止新增轮询与调度；保留迁移、历史表与本机密封记录，不删除数据、不回滚数据库。
4. `switch_back_compatible` 切回兼容客户端与服务端：按登记的兼容版本与 SHA 切回旧客户端与旧服务端，用旧流程（一期群单问/回归）冒烟，确认无新派发与外发；保留迁移与历史表，真实恢复/清理另按授权。

C05、T08 复跑与登记：后续 C05（#35）、T08（#10）须复跑 `docs/COLLAB-RELEASE.md` 同一清单，登记两仓 SHA、`SHA256SUMS.txt` 四项摘要、功能开关（`WB_ROOM_ENABLED`/`WB_ROOM_AGENTS_V2`/`WB_ROOM_COLLAB_V1` 与桌面 `home_watch`/本房待办/进展汇报）、隔离群条件（独立测试群、固定成员、仅虚构材料、不连接生产）、离线/现场冒烟结果；**打包成功与离线全绿不能替代现场放行**，放行仍按 `docs/GROUP-PILOT.md` 由负责人复核。

未覆盖项：真实 Codex CLI ≥0.179.0 下 `--check` 全绿（本机为 15 的未覆盖标记）、真实 MSI 安装/升级/卸载与代码签名、真实飞书群/真实 Codex/真实员工数据、两台实体电脑与断网时序、历史二进制旧桌面/旧服务真机升级与回退、C03 汇报正例跨仓端到端（C05）、生产 Halo/PostgreSQL 部署、现场放行（T08）；既有 `tools/check_collaboration.py` 在本机与 main 基线的 G1 失败（非本单改动，见基线说明）。

单内回退措施：移除本节记录与新增的 `docs/COLLAB-RELEASE.md`、`tools/release_policy.py`、`tools/check_release_matrix.py`、`tests/test_release.py`、`tests/fixtures/release_matrix.json`，还原 `tools/freeze.py`、`tools/msi.py`、`tools/release.py`、`tools/verify_release.py`、`tools/group_sandbox.mts`、`tools/check_group.py`、`README.md` 的本单改动；不改既有 B10/M10/M09/1.x 记录，不改 `xinghuan/**` 与 Halo 任何文件。

## v0.6 首个可用版本（B10）离线验收

范围：只用合成飞书事件、两个 Fake Codex、两个员工设备（另加一名旁观者）、隔离的临时 PostgreSQL 与真实 Halo HTTP 服务；不连接真实飞书、真实 Codex 或任何外网，不发实群消息，也不调用真实模型。脚本为 `tools/check_collaboration.py`（本单新增）。**本记录不构成试点放行**：真实群、真实 Codex、两台实体电脑、权限与断网演练均为待现场。

版本：Agent-chat 改动基于 `bb60b28`（本单工作区改动，合并后以合并提交为准）；Halo `fa04bbf`（只读验收源，未改 Halo 任何文件）。

前置：Node.js 22.13 或更高（本机 v22.23.4）、`py -3.12`（3.12.10，断言开启）、Halo 检出内 `npm ci` 已完成并含 `node_modules/tsx/dist/loader.mjs` 与 `@embedded-postgres/windows-x64`、星环 `py -3.12 -m pip install -r requirements-build.txt`。从星环 worktree 根目录执行，环境变量 `TEAHOUSE_SOURCE` 指向 Halo 检出；PG 沙箱串行运行，不要并发启动两个沙箱。旧 `docs/VERIFICATION.md` 中的 M09/M10 命令（`python`）在本机需改写为 `py -3.12`。

```powershell
$env:TEAHOUSE_SOURCE = (Resolve-Path ../halo-acceptance).Path
py -3.12 tools/check_collaboration.py   # 退出 0
py -3.12 tools/check_collaboration.py   # 退出 0（跨进程重复可复现）
py -3.12 tools/check_group.py           # 退出 0（一期回归）
py -3.12 tools/check_group.py           # 退出 0
py -3.12 tools/check_group.py --check-timeout   # 预期退出 1，含预期超时文案
py -3.12 tools/check_group_ui.py        # 退出 0
py -3.12 tools/check_tea.py             # 退出 0
py -3.12 -m pytest                      # 与基线一致
```

命令与预期计数：

| 命令 | 预期输出与退出码 |
|---|---|
| `py -3.12 tools/check_collaboration.py` | 每组打印「B10 检查 …」并逐条比对群内可见消息序列；每遍 G1–G8 的 Fake 调用依次为 1、2、1、4、6、2、0、0（每遍共 16 次），群消息依次为 6、8、3、8、8、4、3、2（每遍共 42 条）；两组循环（`for run in (1, 2)`）后打印「通过：B10 首版协作 8 组 × 2 遍；普通聊天/进度 0 次，单问 1，双人独立 2，人工提案→AI 点评 1，两人两轮 4，补充/打断/暂停恢复 6，断线 2，撤权 0，回执不明 0；临时库与进程已回收」，退出 0 |
| `py -3.12 tools/check_group.py` | 「通过：一期群消息 29 条，确认回答 7 条，剩余任务 0」与「通过：agentsV2 群消息 13 条，…」，退出 0；一期输出含一次 `room reject unavailable` |
| `py -3.12 tools/check_group.py --check-timeout` | 退出码 1，含「预期超时，已确认临时库退出、目录移除、对照库仍可查询」 |
| `py -3.12 tools/check_group_ui.py`、`py -3.12 tools/check_tea.py`、`py -3.12 -m pytest` | 退出 0；本单不改这些覆盖代码，作为回归执行 |

脚本内部：每组独占一次 `sandbox(collab=True)`（独立 PG 集群/库、独立临时目录、独立 Node 进程、独立 Vault）；沙箱退出后再断言该端口拒绝连接、临时目录已删除、Node 退出码 0 且回执 `{"closed": true}`（G9）；`group_sandbox.mts` 保留仅回环连接与禁用 `fetch` 的禁网断言，并保留 `receive_id === "oc_test"`、`msg_type === "text"` 与私聊 `receive_id_type=user_id` 分流断言。

覆盖场景（每组末尾均核对 `jobs==0`、`outgoing==0`、`incoming==0`、期望 Fake 调用数，`screen` 与期望序列逐条相等，`Fake.sent` 总次数，且「私密哨兵」/线程编号/草稿/其他成员答复不进入写出、模型输入、群与私聊）：

| 组 | 场景 | 关键断言 |
|---|---|---|
| G1 | 普通聊天与反例事件零派发、无房进度；先人工手写、后单问（1 次 Fake） | 反例事件见 `tools/group_events.json` 的 `collab.ignored`（闲聊、手打 @、非白名单群、机器人回声、私聊）均 0 派发 0 私聊；提案/确认回执固定文案与材料预览；确认后 1 个房间、`independent` 2 次、2 条 pending 邀请、0 任务、仅两条最小私聊提示且按 uid 发给两位参与者；`todo_save` 草稿只在 Vault，不进群、不进私聊；手写答复只出现在公开时间线（`GET /rooms/:id/events`），不推送群、不调用模型；进度文案「已回答 1/2 次…」；林澄交本机 Agent 的输入含冻结材料与问题、不含陈屿答复与草稿；答复以「【B · Codex】」公开一次，`independent_done`，进度「已完成（2/2）」 |
| G2 | 三人群点名；旁观者仅见获准内容；两人独立各 1 次（2 次 Fake）；同房另一条请求拒绝反例 | 无点名默认句得固定提示「请点名两位参与者…」；点名句仅 dev、qa 有邀请；旁观者 `ops` 的网页 `/rooms/:id/invitations`、`/rooms/:id/events` 返回 404 空体、`/rooms` 无该房、`room_list(agentsV2:true)` 无该房、`room_inbox` 报 `Problem`；隐私串扫描不含 roomId/topicId/邀请号/uid/tid；两条 Agent 输入互不含对方草稿与答复；同房第二条请求确认后林澄 `decline` 只把自己邀请置 `declined`，不产生新任务/新生成/新答复，已公开答复与进度（0/2 等待 1 人）不变 |
| G3 | 人工提案 → AI 点评（chain，点评 1 次） | `chain`、2 次；陈屿手写答复 0 模型，只记时间线；林澄点评输入含已送达提案正文，不含草稿、未送达文本；公开顺序 陈屿 → 林澄；`chain_done` |
| G4 | 两人两轮讨论（discuss，2 人 × 2 轮，4 次 Fake） | `discuss`、2 轮、4 次；第 N 次输入含冻结材料、问题原句与本主题已送达的全部答复，不含后续与本轮并列文本；中途进度「已回答 2/4 次，等待 2 人…」且不调用模型；公开顺序 陈屿、林澄、陈屿、林澄；`rounds_completed`，进度「已完成（4/4）…不再派发」 |
| G5 | 先后追加两条、主动打断、暂停与恢复（6 次 Fake） | append 两条写入公开时间线、房间修订不变、在途生成不中止、不新增任务/生成（Halo fa04bbf 语义）；打断使旧任务作废、修订 +1、同槽派发新 jobId，新输入含两条追加、不含旧稿，该槽只公开一次新答复；林澄完成第一条；同房另起一条后林澄（普通成员）暂停：房间 `paused`、修订 +1、未提交任务取消、无新任务，两人 `todo_decide` 被本地拒绝「房间已暂停或已结束，暂停期间不提交」且不写出 `room_decide`，不新增生成；房主陈屿继续后从原槽位以新 jobId 重发一次，旧稿不外发，请求 `total_turns` 仍为 2、最终 `independent_done`，答复不重复 |
| G6 | 断线（2 次 Fake） | 设备离线时 `todo_decide(useAgent)` 不写出、退避等待、不生成，恢复在线后以同一 `requestId` 提交一次（只出现一次 `room_decide`，只建一个任务）；预览后确认时掉线：请求不达服务端、无任务台账、无新生成，恢复后本机预览仍在，重新确认后按同一任务编号只公开一次；另一设备离线期间无新派发、不生成，恢复后各答一次，`independent_done`；全部 `room_result` 共用同一任务编号 |
| G7 | 撤权（0 次 Fake） | `POST /duet/revoke` 后设备 `tea.sync()` 连接失效、本地无可用绑定、待办操作被拒「请先连接星环茶室」；Halo 因授权失效把房间暂停并在群内推送「授权失效，已暂停」，请求 `paused`；林澄（普通成员）待办被本地拒绝且不写出；零新任务、零新答复、零生成 |
| G8 | 回执不明后重启核对（0 次 Fake） | 陈屿先手写答复；林澄手写 `todo_decide(reply)` 时 `Inspect.lose = "room_decide"`：服务端已应用（`answers` +1、公开时间线 1 条 `answer`、邀请 `done`），客户端台账与发布状态为 `unknown`、提示「提交结果未确认…」、不自动换号；丢弃旧客户端、同一 Vault 新建 `GroupClient` 并刷新后按原 `requestId` 核对：台账 `settled`，全部 `room_decide` 共用同一提交编号，公开答复恰出现一次；`outboxOpen`/`needsCheck`/`outgoing` 为 0，群内可见消息未被改写，待办结清 |

控制动作的通道：Halo `fa04bbf` 的飞书群入口只有「一起看看」的发起、确认、取消、进度（`packages/db/room-entry.ts`）。`补充/打断/暂停/继续` 属于同一 CTRL 控制服务（`packages/db/room-controls.ts`），脚本经网页入口 `POST /rooms/:id/controls`（`apps/server/room-web.ts`，请求体 `{agentsV2: true, collabV1: true, control: {roomId, topicId, requestId, expectedRevision, action, text?}}`）调用：陈屿（发起人/房主）可 `append`/`interrupt`/`resume`，林澄（普通成员）可 `pause`。这不是实群命令，脚本与本文均不把它冒充实群控制。据 `fa04bbf` 实测：这些控制记录写入公开时间线（`GET /rooms/:id/events`，kind 为 `append`/`interrupt`/`pause`/`resume`），**不推送飞书群**；群内可见消息只有发起/确认/进度等固定回执、Agent 答复（`【别名 · Codex】`）以及授权失效时的「授权失效，已暂停」。手写答复同理只进公开时间线。与计划的出入按实测断言并在此标明：① append 不递增 `room.revision`（打断/暂停/继续才 +1）；② 人工答复与各控制动作不出现在群消息里；③ chain 点评输入只注入已送达的上游答复（不含冻结材料与问题）；④ independent 请求按目标顺序推进，林澄须在陈屿答复之后才可提交；⑤ G8 让陈屿先手写答复后再测林澄丢回执；⑥ 设备离线判定依赖服务端 45 秒未见，离线场景按客户端实际行为（退避、不写出、不生成、恢复后按原编号只生效一次）断言，固定拒绝提示由 G6 的待办不可用提示与 G7 的撤权路径覆盖。

「已模拟／待现场」：

| 已离线模拟（本机、合成数据） | 待现场核实 |
|---|---|
| 飞书群消息事件（含白名单群、私聊、机器人回声、非白名单群过滤）、群回执与私聊最小提示文案 | 真实飞书应用、真实群成员名单与目录核验、机器人被移出时的停发 |
| 两个 Fake Codex：领取、预览、提交、各场景的模型调用次数与输入内容 | 真实 Codex 桌面端与真实模型输出质量、额度与延迟 |
| 同一 PG 实例上的两名员工设备与一名旁观者；断线、回执丢失、重启、撤权、暂停恢复 | 两台实体电脑、真实网络切换与重连、桌面端界面操作 |
| 网页 `/rooms/:id/controls` 的控制动作与公开时间线 | 网页/桌面端实际用户操作与权限界面、真实群内的控制入口（当前无群内控制命令） |
| 临时库、端口、临时目录与 Node 进程的回收 | Windows 安装包、服务部署、系统级权限与网络策略 |

回退步骤：撤掉 `tools/check_collaboration.py`、`tools/group_events.json` 的 `collab` 段、`tools/group_sandbox.mts` 的 `collab` 分支与 `call` 按 path 分流改动、`tools/check_group.py` 的 `sandbox()` 透传参数与 suite_v2 的最小适配，并移除本节记录；保留一期回归（`check_group.py` 的 29 条群消息 / 7 条确认回答）与本期已脱敏报告。Halo 侧关闭 `WB_ROOM_COLLAB_V1` 与 `WB_ROOM_ENABLED` 即退回旧行为；本单不涉及数据库迁移或历史数据清理。**本记录不构成试点放行**，放行状态见 [双机试点手册](GROUP-PILOT.md) 的放行记录。

## M10 试点前离线复验

Windows，星环 37a843f，Halo ad7d3a1（M08），本机 codex-cli 0.162.1。按下节配置已构建的 Halo 路径后，两次执行 `py -3.12 tools/check_group.py` 均退出 0，每次群消息 24 条、确认回答 5 条、剩余任务 0，均出现预期的 `room reject unavailable`。未调用真实 CLI。部署与实群待核实，按[双机试点手册](GROUP-PILOT.md)另记现场版本及结果。

## M09 群聊离线验收

在 Windows 上准备两个检出目录。Halo 需包含 M08，并使用 Node.js 22.13 或更高版本。星环使用已激活的 Python 3.12 环境，安装依赖后，验收脚本只需要本机回环网络。以下 PowerShell 命令从星环根目录执行，可按实际位置替换 Halo 路径。

```powershell
$env:TEAHOUSE_SOURCE = (Resolve-Path ../halo).Path
Push-Location $env:TEAHOUSE_SOURCE
try {
    npm ci
    if ($LASTEXITCODE) { throw "Halo 安装失败" }
    npm run build
    if ($LASTEXITCODE) { throw "Halo 构建失败" }
} finally { Pop-Location }
python -m pip install -r requirements-build.txt
if ($LASTEXITCODE) { throw "星环依赖安装失败" }

foreach ($run in 1..2) {
    python tools/check_group.py
    if ($LASTEXITCODE) { throw "第 $run 次群聊验收失败" }
}
python tools/check_tea.py
if ($LASTEXITCODE) { throw "茶室回归失败" }
python -m pytest
```

验收使用**模拟飞书与模拟 Codex**、两个空 Vault、临时 PostgreSQL 和真实 Halo HTTP 服务。无需飞书密钥、真实账号或桌面聊天记录。每次应看到 29 条群消息，其中 7 条为确认回答，剩余任务 0。新增场景让 A 的旧轮跨多次轮询运行，连续补充两次后由 A 按最新要求重答一次，B 引用该答复，剩余次数从 2 降至 1 再归零。回执丢失用例会打印一次 `room reject unavailable`，同一条消息重试后只展示一次。所有步骤通过且临时库退出后才打印通过计数。

若返回非零，先看最后一个“检查”步骤及断言。可在临时检出中将 `tools/group_events.json` 的单问从 A 改成 B，验证单问步骤失败。此时只有 A 绑定设备。该检查不覆盖真实群、真实 Codex 或双机网络。

另可运行 `python tools/check_group.py --check-timeout`。它会启动两套独立的 Windows 沙箱，让其中一套建库后挂起。预期退出码为 1，且必须同时看到“预期超时，已确认临时库退出、目录移除、对照库仍可查询”。若系统无法分配独立作业对象，脚本会在建库前失败。

## 1.2 茶室默认互聊

2026 年 12 月 29 日在一台 Windows 电脑、同一 Codex 账号上，创建 A、B 两条专用桌面会话，各自先完成一次初始化。A 仅掌握虚构的启动时间和发送端代号，B 仅掌握样本数和接收端代号。两套独立客户端连接回环茶室和临时 PostgreSQL，使用两个虚构员工身份。Qt 在离屏窗口中操作邀请与确认，真实桌面会话通过原有队列接收。

接收方确认前投递 0 条。确认后约 85.14 秒完成 4 轮 8 条自动发言，两个原始会话各 5 次回复（含初始化）。逐条核对入队输入、答复识别码、原会话编号、完成状态和两边收件记录。两边最后的答复都包含四个条件。两条测试会话已归档，并查验不再可选。未使用真实同事账号或两台物理电脑，不据此估算跨网段性能。

另用离屏浏览器验证编号核对与确认、跨站请求防护、设备凭据不能读普通首页接口、重启后继续、主动撤销和人员授权版本失效。合成测试包括无名片成员、晚接入、婉拒、两个设备同时认领、无关员工无法访问、12 条连续答复、断网、重启恢复、最后一条回执丢失后恢复、主动停止。代码不模拟系统键鼠，不保证其他软件或 Codex 自身的通知不会影响前台。

## 1.1 同事协作优先

2026 年 12 月 29 日另建两条独立的 Codex 测试会话，使用虚构的玩吧案例。首轮分别放入互补条件，之后共 16 条正式发言。四个场景两边的正文和原会话逐条吻合，各会话 9 次回复。两条均已归档，在当前账号可选列表复查均不可见。与下面 1.0 验证单独计算。

完整条件、确认次数、实际耗时及适用边界见 [玩吧同事协作模拟](SCENARIOS.md)。真实互聊包含一次共享目录双人手动、一次共享目录单方自动和两次回环中转双端自动。配对前没有发言。3360 次前台窗口采样中出现 1 次变化，不能归因。未操作真实员工账号和电脑。

- 98 项回归用例包含全部 8 个场景、四种自动与人工组合、同事备注隔离、常用位置保存与删除、旧记录读取及原有投递、恢复和异常处理。
- 桌面离屏操作通过双窗口控件完成，覆盖新建、粘贴整段邀请和纯码、错误位置、预览失效、会话搜索、核对码错误与纠正、未授权拦截、待处理跳转、长消息、暂停恢复、导出、双方再次邀请。界面脚本不操作系统输入设备或真实剪贴板。
- 对比 858 × 610、875 × 635、1000 × 700、1100 × 750、1130 × 776 五种尺寸的共享目录邀请表单。新版本纵向滚动范围均为 0。内网中转、长预览、字体缩放和更小屏幕可能需要滚动。
- 使用已校验的 1.0 源码包与本版在临时目录轮流发起，核对密文交换、最后回执和历史记录读回。两种发起顺序均通过。未验证两台实体机器间的升级或网络策略。
- 实测模型后优化了邀请预览、长消息、托盘提示、再次邀请和确认次数展示。这些界面变动用合成回归及真实发言回放检查。没有在系统托盘实际弹出或操作窗口。

## 1.0 本机连接与中断恢复

2026 年 12 月 29 日，北京时间。实际环境为 Windows x64、Codex CLI 0.179.0、已登录的 Codex 桌面端。只使用两个获准的合成测试会话。测试后均已归档，并核对可选列表已排除它们。

| 场景 | 方法 | 结果 |
|---|---|---|
| 本机双会话 | 在两条空闲原会话间交替发送，第三条入队后让测试进程退出，外层测试脚本 12 秒后重新启动它 | 5 轮、10 次发言，约 114 秒。恢复先读回第三条，没有重复入队 |
| 独立中转 | 两个离屏桌面客户端、独立本机数据库、一个回环中转进程。首条入队后关停中转约 7 秒 | 两端均观测到离线，服务重启后自动继续。2 轮、4 次发言，末条有回执，两端正文一致 |
| 共享目录 | 两个独立操作系统进程，在同一本机目录交换密文，发言间隔 26 秒 | 2 轮、4 次发言，两个进程均正常退出，正文一致且有最后回执 |
| 原会话核验 | 从两个原线程分别读回全部轮次，逐条复核原始输入、上一条回复、唯一输出、识别码及代号 | 初始化各一次，正式互聊 18 次，每条都与持久化记录一致，共 18 个不同队列回执。原线程各 10 次回复，未观察到分叉 |
| 桌面影响 | 对比前台窗口句柄变化次数，不捕获键值或其他应用正文 | 本机组 1858 次采样、0 次变化。共享目录组 1664 次采样、2 次变化，原因未归属。程序无模拟键盘、鼠标操作；不能据此断言所有环境下焦点变化恒为零 |

最终客户端通过 71 项合成回归，覆盖会话占用、历史干扰、无回执、异常恢复、手动收发确认、暂停、结束、邀请撤销、消息损坏、过期、断线和 50 轮上限等。桌面界面另做本机与双客户端离屏交互检查。Windows 构建单独执行文件解包、组件加载和只读 CLI 检查。真实回复验证后，跨设备的手动模式增加了收件确认，空闲时改为复用未变动的界面记录。另补测了切换讨论后的草稿隔离、加入请求已写入但回执丢失时的撤销，以及检查对端期间授权到期。这些改动使用合成测试验证，没有再次消耗模型回复额度。可选中转还在本机通过临时 HTTPS 代理测试了子路径访问，客户端拒绝了未受信任的证书，仅在测试进程信任临时证书后成功读写。这些检查与上述实际模型回复分开计算。

## 适用范围

- 双端实测都在同一台电脑、同一登录账号下完成。未把邀请码或消息发给真实员工，未在两台实体设备、跨账号、实际 SMB、公司网关或生产服务上联调。
- 中断的是自建测试中转和本地连接器进程。没有断开整机网络、重启 Codex 或测试跨夜休眠。进程意外退出后需要重新启动工具，没有在 Windows 注册看门狗。
- 24 小时是单次授权的截止时间，50 轮是可设上限。没有进行 24 小时的真实模型负载测试。服务离线或模型额度不足会延迟或暂停。
- 打包程序未经企业代码签名。MSI 只做管理解包与文件核对，未在用户系统执行安装、升级或卸载。正式分发前应由企业验证签名、网络及权限策略。

## v0.6 汇报端到端回归（C05）离线验收

2027-01-01。范围声明：本节只证明**本机离线、隔离 PostgreSQL、假飞书适配器、假 Codex、合成设备与合成数据**上的汇报端到端回归可重复通过；不构成试点放行，不等于真实飞书能力，也不是员工试用结果。真实员工试用与真实飞书能力均未测（待现场/另行授权），逐项见 `docs/COLLAB-ACCEPTANCE.md` 的 B、C 两段。零产品代码改动、零 `tests/**` 改动、零 Halo 修改。

- 版本：Agent-chat `main` 基线 `48b8dedcf0da00686a9ad2507bb61465298e6069` + 本单（Issue #35）改动（`tools/group_sandbox.mts` 追加只读报告 probe、新增 `tools/check_group_reports.py`、新增 `docs/COLLAB-ACCEPTANCE.md`、本文件末尾追加本节）；Halo 验收源 `D:/Documents/halo-worktrees/halo-acceptance` 只读 detached @ `aa5bfd2`（含 C04 #162）。
- 前置：Windows 11 + Git Bash；`py -3.12`；`export TEAHOUSE_SOURCE=D:/Documents/halo-worktrees/halo-acceptance`；`TEMP`/`TMP`/`TMPDIR` 指向 `C:/Users/wanba/AppData/Local/Temp`；pytest 用 `--basetemp=C:/Users/wanba/AppData/Local/Temp/pytest-35`；沙箱/PG 脚本必须串行、一次只跑一个。
- 命令与预期（从 Agent-chat 根目录）：
  - `py -3.12 tools/check_group_reports.py`（无参数、要求 `__debug__` 且拒绝 `-O`）：退出 0，串行重复第二遍仍退出 0；每例打印例号/模式/终态/插入操作/预期与实际可见集合/模型调用次数/回执次数/恢复位置/结果；每组打印沙箱回收（端口拒绝连接、临时目录已删除、Node 退出码 0、`{"closed":true}`）；末尾打印总例数与汇总，并对 `docs/COLLAB-ACCEPTANCE.md` 做一致性检查（三章节、门槛原文、≥5 对员工行、未测纪律、无证据不得出现用时数字或达标字样）。
  - 回归：`py -3.12 tools/check_collaboration.py`（8 组×2 遍，退出 0）、`py -3.12 tools/check_group.py`（一期 29 条群消息/7 条确认回答/剩余任务 0；agentsV2 13 条，退出 0）、`py -3.12 tools/check_group_ui.py`（28 行 PASS，退出 0）、`py -3.12 -m pytest tests -q --basetemp=C:/Users/wanba/AppData/Local/Temp/pytest-35`（509 passed，退出 0）、`py -3.12 main.py --check`（基线与改动后均为退出 15，本机 codex-cli 原因）。
  - 本单未修改仓库文件来演示失败路径；非零退出语义由脚本内负控制自测覆盖（任何一条断言失败即非零退出，见下）。
- 矩阵与场景（全量 44 例，分 8 个独立沙箱组）：S1 四模式（先审 review / 仅最终 final / 持续 live / 关闭 off）× 三终态（result / failed / not_reproduced）共 12 例，每格含暂停、断线（`Inspect.offline`）、恢复（按原 `sourceEventId` 核对未入库后原样重放、不换号）与同 Vault 重启恢复；S2 里程碑 `mode=milestone, trigger=on_milestone` 6 例（首次进展命中、同阶段不命中、阶段变化命中但走 `web` 通道仅网页公开、重复阻塞不重复、终态命中、另一报告互不影响）；S3A 替换与打断入口 5 例（飞书整句替换、网页「发群前先让我审核」、`interrupt`、引用/材料/回执回声、严禁发群）；S3B 跨话题找回待审结论 2 例；S3C 离线与重连待核对 2 例；S3D 复测失败/重开/停止 3 例；S4 丢回执、网络重放、终态换号 `terminal_exists`、飞书同 `message_id` 重复投递 4 例；S5 五个违规守卫自测（`forbid_unconfirmed_outbound`、`forbid_revoked_submit`、`forbid_duplicate_terminal`、`forbid_history_overwrite`、`forbid_private_cross`，构造违规 17 项全部检出）与现实负路径 5 例（先审未确认、重复终态、覆盖历史、私有串题、撤权后新提交）。
- 负控制与非零退出语义：任一未确认外发、撤权后新提交、重复终态、覆盖历史、私有串题，或把无现场证据的试用写成「已通过/合成用时」、试用表少于 5 对、缺门槛原文或章节，都会让脚本以非零退出码结束；本单还以 5 项文档变异自测确认文档检查会判失败。
- 输出字段：每例输出含例号、模式、终态、插入操作（暂停/断线/恢复/重放等）、预期可见集合与实际可见集合（群消息、`room_report_public` 末行、`/delivery` 每行状态与次数、各视角 200/404）、模型调用次数、回执次数（outbox 行数、delivered 数、attempts 合计、`room_report_submit`/`room_report_receipt` 写出数）、恢复位置（原 `sourceEventId` 集合、本机待办版本与状态、最近确认的 phase/round/version、提示文本）、结果。
- 实测结果：`check_group_reports.py` 全量第 1 遍退出 0、第 2 遍退出 0（44 例全过，分组 S1:12,S2:6,S3A:5,S3B:2,S3C:2,S3D:3,S4:4,S5:10；每组沙箱回收通过；文档一致性 配对行=5、文档负控制 5/5；单遍约 3.7 分钟）。回归均与基线一致：`check_collaboration.py` 退出 0（Fake 1/2/1/4/6/2/0/0、群消息 6/8/3/8/8/4/3/2）；`check_group.py` 退出 0；`check_group_ui.py` 退出 0（28 行 PASS）；`pytest tests -q` 退出 0、509 passed（与基线 509 一致；计划文字 495 是旧 base 估计）；`main.py --check` 退出 15。
- 未覆盖项：服务端 availability 的 45 秒真实静默离线判定（以 `Inspect.offline`/`Inspect.lose` 覆盖客户端断线、待核对、退避与原编号重放）、真实网络切换/双机并发、真实 Codex CLI、真实飞书应用/群/成员目录/回执与限流退避、生产 Halo、真实员工无讲解试用。
- 回退：删除 `tools/check_group_reports.py`、`docs/COLLAB-ACCEPTANCE.md` 与本节，并移除 `tools/group_sandbox.mts` 中 `reports`/`focus` 只读 probe 分支即可；该 probe 缺省时不改变回复键集合与顺序（保留 R01 `profile` 行为），Halo 零改动。
- 与计划文字的出入（实测为准，详见 `docs/COLLAB-ACCEPTANCE.md` E 节）：pytest 以实测 509 为准（计划 495 为旧 base 估计）；`room_report_public` 实测每 (report, audience) 单行 UPDATE 且 `round+1`（不是保留多行），历史不可覆盖改判为 outbox 行逐字段不变 + public `round`/`occurredAtMs` 不回退 + terminal 封存字段不变；里程碑/持续模式的第二条进度走 `web` 通道仅网页公开（不推群）；`live` 暂停期间被拒的提交在服务端留 `cancelled/attempts=0` 行（从未尝试、从未公开），可见集合按此过滤；`interrupt` 的 `outcome` 为 `discarded`；S3 拆为 S3A–S3D 四个独立沙箱。
- 新发现产品缺陷（未修，建议另开单）：Halo 合并窗口（`REPORT_MERGE_WINDOW_MS=60000`）对已送达同阶段 progress 后 60 秒内再次提交的同阶段进度做合并，并返回**被合并目标行**的回执（`merged:true`、旧 `artifactVersion`）；C03 设备端严格校验 `receipt.artifactVersion == payload.artifactVersion`，因此判「汇报回执与本地记录不一致」并转入 `unknown` 停止重发（真实触发：持续模式已发进展后 60 秒内修改进展并确认提交）。本单不放宽守卫、不改 Halo 与 `xinghuan/**`；S3C 改用阶段变化（progress→blocked）验证离线待核对与原编号重放。关联单待 Controller 另开（建议标题：汇报合并窗口回执版本与设备端校验不一致（C01↔C03））。
- 详细报告：`docs/COLLAB-ACCEPTANCE.md`（A 自动化 / B 员工试用（未测）/ C 真实飞书能力（未测）/ D 界面与协议证据 / E 回退与局限）。

## v0.6 二期验收（W06）离线验收

2027-01-01。范围声明：本节只证明**本机离线、隔离 PostgreSQL、假飞书适配器、假 Codex、合成设备与合成数据**上的二期验收（Issue #7，网页与飞书双向参与、三 Agent 与同步权限回归）可重复运行且符合预期可见集合；不构成试点放行，不等于真实飞书能力或真实 Codex 行为，现场项全部未测（保持开放）。本单不改 `xinghuan/**`、`tests/**`、既有脚本、Halo 任何文件；不新增依赖、迁移、协议字段或 `WB_*` 环境变量；除纯追加外不改既有文档节。

- 版本：Agent-chat `main` 基线 `d96eb8c8d6901c48bee505e5b4ddc31c16dd2b0e` + 本单（Issue #7）改动（新增 `tools/check_group_w06.py`、`docs/W06-ACCEPTANCE.md`；`tools/group_sandbox.mts` 追加默认关闭的只读 `sync` 探针与 `expire` 测试夹具分支、默认回复逐字不变；本文件末尾追加本节；`docs/GROUP-PILOT.md` 文末追加「二期验收（W06）」一节）；Halo 验收源 `D:/Documents/halo-worktrees/halo-acceptance` 只读 detached @ `aa5bfd2`（无 `dist/`，不构建、不写文件）。
- 前置：Windows 11 + Git Bash；`py -3.12`（3.12.10）；Node `v22.23.4`；`export TEMP=... TMP=... TMPDIR=C:/Users/wanba/AppData/Local/Temp`（逐条 export）；`export TEAHOUSE_SOURCE=D:/Documents/halo-worktrees/halo-acceptance`；`export PYTHONUTF8=1`；pytest 用 `--basetemp=C:/Users/wanba/AppData/Local/Temp/pytest-7`；沙箱/PG 脚本必须串行、一次只跑一个。
- 命令与实际读数（从 Agent-chat 根目录，全部真实退出码）：
  - `py -3.12 tools/check_group_w06.py`（无参数、要求 `__debug__` 且拒绝 `-O`）：第 1 遍退出 0、第 2 遍退出 0；总例数 52，分组 S1:6 S2:11 S3:6 S4:10 S5:8 S6:11（计划最少 6/8/6/10/8/10、合计 ≥48，出入见报告 E）；两遍逐例“实际可见集合”经 uuid 归一后完全一致；每组打印沙箱回收（端口拒绝连接=True、临时目录已删除=True、Node 退出码=0、`{"closed":true}`）与产出例数；守卫自测 7/7 命中（12 个违规样本）、场景例守卫共检查 50 次（S6-9/S6-10/S6-11 因时间线不可读如实跳过、S4-5 另有 1 次跨话题中段检查）、违规 0；末尾打印分组计数与文档一致性（分组与脚本一致、现场条目 11 条全部未测、变异自测 4/4、验收映射齐全）。
  - 回归（均与基线一致）：`py -3.12 tools/check_group.py` 退出 0（一期群消息 29 条、确认回答 7 条、剩余任务 0；agentsV2 群消息 13 条）；`py -3.12 tools/check_group_ui.py` 退出 0（28 行 PASS）；`py -3.12 tools/check_collaboration.py` 两遍退出 0（8 组 × 2 遍，两遍末尾汇总逐字一致：普通聊天/进度 0 次，单问 1，双人独立 2，人工提案→AI 点评 1，两人两轮 4，补充/打断/暂停恢复 6，断线 2，撤权 0，回执不明 0）；`py -3.12 -m pytest tests --basetemp=C:/Users/wanba/AppData/Local/Temp/pytest-7` 退出 0（509 passed）；`py -3.12 tools/check_group_reports.py` 退出 0（44 例，分组 S1:12,S2:6,S3A:5,S3B:2,S3C:2,S3D:3,S4:4,S5:10；文档配对行=5、负控制 5/5）；`py -3.12 tools/check_release_matrix.py` 退出 0（M1/M2a/M2b/M3 四组串行：可用入口 10、不可用入口 10、Fake 调用 18 次、写请求 378 次、撤销后新提交 0）；`py -3.12 main.py --check` 退出 15（本机环境基线，与基线及本单改动无关，不计为通过）。
- 场景组与负控制（每例打印例号/策略/场景/步骤、预期可见集合与实际可见集合；每组独占一个沙箱）：S1（6）三 Agent 同群（A/C 同设备、B 另一设备）+ 网页发起 + 网页补充 + 空闲时 legacy 点名 B + 旁听 5 写全拒/非成员 5 读 1 写 404 空体；S2（11）full/notice 与摘要、`propose full` 需 dev+qa 双方确认（ops 被拒）、网页与设备两种人工拒发、full 下已入队未确认答复遇 `set notice` 取消（行 cancelled、零发送、无公开答复事件、请求留在 active）；S3（6）digest 下答复仅网页、网页补充与摘要进群、暂停/继续固定回执与三策略对照、`set digest` 取消在途答复；S4（10）群房第二话题与话题隔离（REST events 只含 seq 连续的本话题历史、话题二为空）、跨话题 `source_topic_mismatch`/`agent_not_in_topic`、摘要越界 `out_of_scope` 与多余字段 400、话题二模型提示词不含话题一、`control end`、网页独立房 `created/exists` + 开场事件、邀请 qa(member)/ops(observer) 与只读边界、网页房答复仅 web 交付零飞书行、`/sync`/`/summaries` 404 空体、`control pause/resume/end` 三事件（actor=member、source=web）与结束态拒新请求；S5（8）`denyDirect` 群仅两条固定回执且私聊 1 次即拒、本人待办与禁止字段、`rr_` 引用签发/解析九字段/越权 404/非法 400、qa 网页拒发、入口未配置 `{}`、设备端本人 reply（时间线 answer/web 无 outbox 行）后固定“已暂停”、已处理邀请引用仍 200 九字段（state=done）；S6（11）撤销 C 设备（`授权失效，已暂停`、C unavailable、A/B online）、同 uid 网页会话按实测仍可只读、C 旧客户端本地拒绝零写出、群“继续”后剩余 A/B 各答一次、`expire device`、`expire invitation`（引用 expired、再签发 404）、`control end`（previewing 阶段结果 discarded、ended 后仍可只读）、`expire room`（读/写 404 空体、`return` expired）、过期房 new/ops 视角（仅 ops 读本人 invitations 200 空列表、ops sync 409 denied）、第二间群房 `botRemoved`（固定回执零成功发送、status 行 cancelled/attempts=1/needsCheck=true、时间线 uncertain、房间 paused + reopen_required、网页访问被锁 404 空体）。
- 负控制与守卫：`tools/check_group_w06.py` 内置 7 类守卫（`forbid_public_over_once`、`forbid_unconfirmed_or_cancelled_leak`、`forbid_private_leak`、`forbid_cross_topic_leak`、`forbid_revoked_or_expired_access`、`forbid_observer_write`、`forbid_policy_channel`），自测以 12 个构造违规样本证明每个守卫都会真的失败，并用同一份干净样例证明零误报；每个场景例记录后以真实快照（群屏、outbox 行、时间线、提示词、写出、跨话题正文、撤销设备写出流、旁听写结果）重跑全部守卫；任一条断言失败即非零退出。只读核对 `$TEAHOUSE_SOURCE/tests/fixtures/` 的 `room-sync.json`（策略矩阵/widening/notWidening/audiencePreview/动作名）、`room-invitations.json`（动作、`matrix.pending`、`forbiddenKeys`、`profileIdDecision.omittedAccepted`）、`room-collab.json`（v1、`flag.name`、`publicEvents` 含 question/answer）。
- 未覆盖项：Halo 前端界面（`rooms-ui`、`room-return`、`room-report-ui`；验收源无 `dist/`，无法构建启动）；`link-group` 路径；超过 1200 字（`safe_text` 默认上限）的摘要正文；超过 7 条公开事件的全量摘要（客户端 `validate_job` 上限 1..8）；真实飞书群/机器人/回执/成员目录、真实 Codex CLI 与桌面端、真实员工账号、真实签名与凭据、真实网络切换。
- 单内回退：撤回 `tools/check_group_w06.py`、`docs/W06-ACCEPTANCE.md` 两处新增，移除 `tools/group_sandbox.mts` 中 `sync`/`expire` 分支，并移除本文件与 `docs/GROUP-PILOT.md` 文末两节即可；`sync`/`expire` 缺省时不改变回复键集合与顺序，Halo 零改动。发布级回退演练见 `check_release_matrix.py`（撤销后新提交 0）与 `docs/COLLAB-RELEASE.md`。
- 与计划文字的出入与实测发现（详见 `docs/W06-ACCEPTANCE.md` E 节）：S6 例数 11（计划最少 10）且 botRemoved 另开第二间群房；收紧取消在途答复后请求停在 `active`（后续请求 `queued:true`）；`invitation.expires` 只在返回引用路径生效（`deriveTodoState`/`actInvitationTx` 不读，`GET /invitations` 行仍 pending），设备客户端按 `expiresAtMs` 本地拒用；同 uid 两台设备各绑一个 Agent 时设备端 `useAgent` 因本机/服务端计数口径不一致被拒（S6 因此让 C 设备在初始请求完成后接入）；撤销设备不吊销同 uid 网页会话；`end/previewing` 结果为 `discarded`；已处理（done）邀请的引用本人仍可解析；全量摘要超过 7 条公开事件会被客户端判记录无效（摘要例按 `fromSeq/toSeq` 限定范围）。以上均未修改产品代码或 Halo，建议另开单跟踪。
- 详细报告：`docs/W06-ACCEPTANCE.md`（范围声明 / 版本与环境 / A 自动化（离线、合成数据）/ B 现场实测（未测、保持开放）/ C 验收条款映射 / D 未覆盖项与边界 / E 回退、与计划出入及发现）。

## v0.6 本机工作模式（T02）离线验证

2027-01-01。范围声明：本节只证明**本机离线、纯逻辑、合成样例**上的 T02 本机工作模式合同（Issue #8）可重复通过；不构成试点放行，不等于真实 Codex CLI 受限执行或真机隔离验证，现场项全部未测（保持开放）。本单新增 `xinghuan/work_review.py`、`tests/test_work_review.py`、`tests/fixtures/work-review.json`、`docs/WORK-MODE.md` 并在本文件文末追加本节；不改 `xinghuan/codex.py`、`common.py`、`group_turn.py` 或其他既有产品文件、既有测试、既有 `tools/**`、依赖（`requirements-build.txt`/`pyproject.toml`）、`README.md` 与 Halo 任何文件；不新增 `tools/check_*.py`，不接 Halo，不发网络请求，不调用真实 Codex CLI。

- 版本：Agent-chat `main` 基线 `bde701ec6a63b969b6e8cb5bd48ae27296d9b103`（W06 #7 合入）+ 本单（Issue #8）改动；实施在分支 `issue/8` 的独立 worktree，未改动主检出。
- 前置：Windows 11 + Git Bash；`py -3.12` = Python 3.12.10；`export PYTHONUTF8=1`；pytest 带独立 `--basetemp=<C 盘临时目录>/pytest-8-*`；不启动沙箱或 PostgreSQL，不连真实飞书/生产，不调用真实 Codex；所有材料为虚构合成样例。
- 本机 CLI 能力核对（只读帮助，2027-01-01 实测，详见 `docs/WORK-MODE.md` 第 2 节）：`codex-cli 0.162.1`；`codex exec --help` 暴露 `-s/--sandbox {read-only,workspace-write,danger-full-access}`、`--approve-for-me`、`--dangerously-bypass-approvals-and-sandbox`、`-C/--cd`、`--skip-git-repo-check`、`--ignore-user-config`、`--output-schema`、`--json`、`-o/--output-last-message`；`codex sandbox --help` 为 Windows 受限令牌运行命令的说明；`codex queue --help` 含 `--thread`/`--message`。这些只是帮助文本声明，**不是强制隔离证据**。
- `py -3.12 main.py --check`：真实退出码 **15**（本机环境基线，不计通过，与基线一致）。实测失败点在 `diagnostics.run()` → `codex.find_exe()` 只接受固定目录或 PATH 上的 `codex.exe`，而本机 codex 是 npm shim（`codex.CMD`），`shutil.which("codex.exe")` 为 None。该原因与旧记录「缺 queue」不同，以本次实测为准；本单不改 `codex.py`，是否另开单修复 `find_exe()` 由 Controller 决定。
- 命令、真实退出码与计数（在 issue/8 worktree 内串行执行）：
  - `py -3.12 -m pytest tests/test_work_review.py --basetemp=C:/Users/wanba/AppData/Local/Temp/pytest-8-a -q`：退出 0，231 passed（新增用例；含能力判定正反、预览校验、外部伪指令、批准/拒绝/取消/重复/乱序、撤销与停止、路径越界、权限不足、未知 CLI、白名单与禁止项逐类、纯讨论回归）。
  - `py -3.12 -m pytest tests/test_work_review.py tests/test_group_turn.py --basetemp=C:/Users/wanba/AppData/Local/Temp/pytest-8-targeted -q`：退出 0，360 passed（129 + 231）。
  - `py -3.12 -m pytest tests --basetemp=C:/Users/wanba/AppData/Local/Temp/pytest-8 -q`：退出 0，740 passed（基线 509 + 新增 231；无既有用例减少或跳过）。
  - `py -3.12 -m ruff check xinghuan/work_review.py tests/test_work_review.py`：退出 0，`All checks passed!`；`py -3.12 -m ruff check xinghuan tests` 仍为既有 24 条基线（`tests/test_group_client.py` 6、`tests/test_group_inbox.py` 8、`xinghuan/group_client.py` 5、`xinghuan/group_inbox.py` 5），无新增且未修既有。
- 覆盖与实际断言（详见 `tests/test_work_review.py` 与 `tests/fixtures/work-review.json`）：`capabilities` fail-closed 正反矩阵（证据完整→`verified_sandbox`；缺证据、只有帮助文本、未知版本、缺 `exec`/`--sandbox`/`--cd`、`exeResolved=false`、`isolatedProject=false`、五项强制项逐项失效、多键/少键/类型不符、证据过期或时钟不可证、权限不足、撤销、路径越界/`..`/相等根/盘符切换/UNC/混合分隔符→`manual_only` 并给闭集原因码）；`prepareReview` 记录字段与恒定值（`dispatch="none"`、`invoked=0`、`requiresConfirmation=True`）、任务文本（含外部伪指令）只作不可信材料不改模式/状态/白名单、`audience`/`scope` 闭集与能力范围、被篡改的 `verified_sandbox` 能力降级、`taskId`/`attemptId` 预留与非法输入拒绝；`decide` 三种动作、重复/乱序/篡改/撤销一律 `Problem` 且不改输入；`revoke` 四种状态转 `stopped`+`manual_only`、拒绝再批准与新成果提取；`selectOutcome` 与 `common.answer` 同语义阻断任何工具/审批/未知 item（含 turn 有工具但文本为合法白名单对象时仍阻断），并逐类拒绝工具日志、环境键值、隐藏推理、历史（多条 `userMessage`）、原始终端输出（ANSI、围栏、`$ `）、URL、IPv4、Windows/POSIX 路径、凭据与额外字段；`artifacts` 逐条拒绝盘符/绝对路径/`..`/反斜杠/`//`/尾随斜杠/空格/重复/超 8 条/未知前缀，合法 `commit:`、`file:`、`artifact:` 形式通过；`selected` 只能是本轮白名单结果的子集（摘要一致、引用子集、无额外键、非空）。
- 纯讨论回归与非降级：`common.answer` 对插入 `commandExecution`/`fileChange`/`mcpToolCall`/`approvalRequest`/`webSearch`/未知 item 的 turn 仍抛 `Problem`，干净 turn 照常返回正文；`GroupTurn.tick` 在 `inProgress` 与 `completed` 两种状态插入工具 item 均返回 `Status.BLOCKED`、不产出 `Draft`、不落草稿；普通讨论流程仍返回同一 `Draft`。全套既有 `tests/test_group_turn.py` 未改动并全部通过。
- 零调用与模块纯净度：测试把 `subprocess.Popen/run/call`、`socket.socket`、`urllib.request.urlopen` 替换为一调用即失败的守卫，跑完「证据→判定→预览→批准/拒绝/取消→提取→阻断→撤销」全流程仍通过；负控用例先证明守卫自身会真的失败（调用即 `AssertionError`）；另有 AST 检查确认模块只 import `__future__`、`copy`、`json`、`re`、`unicodedata` 与 `.common`，无 `open/eval/exec/__import__`，且不暴露任何执行/队列/审批应答 API。负控还逐项证明每条证明都是承重的：基线为 `verified_sandbox`，把 `exeResolved`、`isolatedProject`、`version`、`options`、`commands`、任一强制项、期限、路径、权限、撤销各自破坏后都真的退为 `manual_only` 且给对应原因码。
- 文档安全：`docs/WORK-MODE.md` 与 fixture 只用虚构样例（路径样例 `C:\fixture\...`、`/fixture/...` 与「虚构」文本），公开记录不含真实会话、身份、设备标识、凭据或本机路径；测试断言文档不含真实本机路径字样与 `sk-` 特征，并冻结公开符号与返回键。
- 未覆盖项：真实 Codex CLI 的受限执行与隔离临时项目验证（含 Windows 上 `exec --sandbox` 的实际强制效果、网络与审批边界、停止能力）；真机 `verified_sandbox` 正样本（只在合成证据上验证判定逻辑，本机结论为 `manual_only`）；真实符号链接解析（零 I/O 模块只做词法包含，调用方需传入已规范化且确认非符号链接的路径，见 `docs/WORK-MODE.md` 第 9 节）；真实工具审批应答（模块无此 API）；T06 实际接单/派发与界面展示；Halo T01/T04 联动；真实员工试用与现场放行。
- 与计划文字的出入（均为 WRITE_SCOPE 内最小调整）：符号链接无法在零 I/O 模块内判定，改为词法包含加调用方规范化假设；`parse_cli_evidence` 只返回四个探测字段，缺隔离验证字段的证据一律 `evidence_invalid`；证据有效期取 1 小时且 `now_ms=None` 视为 `stale_evidence`；`manual_only` 的 `scope` 限于 `self`/`room` 且 `audience` 不得超出 `scope`；`prepareReview(revoked=True)` 直接 `Problem`；`selectOutcome` 的「经本人预览」实现为记录须已 `approve` 且 `selected` 只能是本轮白名单结果的子集；未新增 `probe_cli()`（计划默认不加）。
- 单内回退：删除新增的 `xinghuan/work_review.py`、`tests/test_work_review.py`、`tests/fixtures/work-review.json`、`docs/WORK-MODE.md` 并移除本节即可；不改既有产品文件/测试/工具，无迁移、无数据、无协议与依赖变更，下游尚未接线，回退无残留。现场层面若后续 T06 已接线，先停新派发与自动执行、核对在途与回执、再关闭新能力并保留记录（见 `docs/COLLAB-RELEASE.md`）。

## v0.6 桌面接单与成果确认（T06）离线验证

2027-01-02。范围声明：本节只证明**本机离线、纯逻辑、假设备端口（FakeTaskAPI）、离屏 Qt、合成样例**上的 T06 桌面接单与成果确认（Issue #9）可重复通过；不构成试点放行，不等于真实 Halo T04 设备端口回环、真实 Codex CLI/飞书/员工现场或真机 `verified_sandbox` 验证，现场项全部未测（保持开放）。本单新增 `xinghuan/work_client.py`、`xinghuan/work_page.py`、`tests/test_work_client.py`、`tests/fixtures/work-dispatch.json`；修改 `xinghuan/service.py`、`xinghuan/group_page.py`、`xinghuan/group_client.py`（仅 `reserved()` 增 `work_thread` 占用检查）、`tools/check_group_ui.py`（仅追加 `verify_work` 与末尾调用，既有 28 行 `PASS` 逐字不变）、`docs/WORK-MODE.md`（文末追加第 10 节）与本节；不改 `xinghuan/work_review.py`、`vault.py`、`tea.py`、`codex.py`、`core.py`、`common.py`、`window.py`、`main.py`、`tools/group_sandbox.mts`、`requirements-build.txt`、`pyproject.toml`、`README.md`、`docs/W06-ACCEPTANCE.md` 与 Halo 任何文件；不新增真实依赖、不新增 `tools/check_*.py`、不接真实飞书/生产 Halo/真实 Codex CLI。

- 版本：Agent-chat `main` 基线 `ee11b8d89af0b85374206c6d02c943deab1acbe0` + 本单（Issue #9）改动；实施在独立 worktree `D:/Documents/agent-chat-worktrees/issue-9`（分支 `issue/9`，未提交、未推送），HEAD 仍为基线 `ee11b8d8`；主检出与 Halo 目录均未改动。T04 合同只读对齐 Halo main `82adbf72`（`docs/room-tasks.md` 与 `tests/fixtures/room-dispatch.json` v1，设备侧 6 op 与严格信封）；验收回归只读使用 `D:/Documents/halo-worktrees/halo-acceptance`。
- 前置：Windows 11 + Git Bash；`py -3.12`（Python 3.12.10）；`export PYTHONUTF8=1`；`export QT_QPA_PLATFORM=offscreen`；`export TEMP=TMP=TMPDIR=C:/Users/wanba/AppData/Local/Temp`（逐条 export，临时文件只落 C 盘）；pytest 带 `--basetemp=C:/Users/wanba/AppData/Local/Temp/pytest-9*`；`export TEAHOUSE_SOURCE=D:/Documents/halo-worktrees/halo-acceptance`；全部验证串行执行（沙箱/PG 一次只跑一个），不连真实飞书/生产 Halo/真实 Codex。
- 命令、真实退出码与计数（均在 issue/9 worktree 内串行执行）：
  - `py -3.12 -m pytest tests/test_work_client.py --basetemp=C:/Users/wanba/AppData/Local/Temp/pytest-9-repair-targeted -q`：退出 **0**，**316 passed**（修复轮 2 后最终计数，collect-only 316；含严格解析正反、6 op 信封与无多余键、16 类错误码映射、未确认零调用、同意失效、讨论/工作线程互斥双向、假时钟 30s 心跳/120s 租约/边界过期/单飞、暂停不续租与「已请求停止（未回报）」≠「已停止（已回报）」、release、取消/撤权/过期/失联、离线/超时/畸形 200 网络不明→只读恢复→同 `requestId` 显式核对→不重新运行、重启只确认继续、加密保存字段与密文落盘、T02 `capabilities`/`prepareReview`/`decide`/`revoke`/`selectOutcome` 复用、短 commit 不扩展、本地路径链接拒绝、提交前修改/拒绝零 `task_submit`、抓取请求键逐键白名单、模块纯净度 AST、在途只读被本人命令抢占、重启恢复，以及关闭房间守卫回归：修复轮 1 的 4 项（运行中/已领取与已请求停止/已回报未核对/提交后）+ 修复轮 2 的 `lease_expired` 与 `failed`（心跳被拒、心跳 404、任务离开列表共 4 例））。
  - `py -3.12 -m pytest tests --collect-only -q --basetemp=C:/Users/wanba/AppData/Local/Temp/pytest-9-repair-collect -p no:cacheprovider`：退出 **0**，合计 **1056**（基线 740 + 新增 316；分文件含 `test_work_client.py: 316`、`test_work_review.py: 231` 等，既有用例不减少、不跳过）。
  - `py -3.12 -m pytest tests --basetemp=C:/Users/wanba/AppData/Local/Temp/pytest-9-repair -q`：退出 **0**（1056 个点、0 F/E/s；`pyproject.toml` 的 `-q` 叠加致 summary 行不打印，以退出 0 + collect-only 1056 为准）。
  - `py -3.12 main.py --check`：退出 **15**（本机既有环境基线：`diagnostics.run()` → `codex.find_exe()` 只认 `codex.exe`，本机为 npm shim；不计通过，与改动前一致）。
  - `py -3.12 tools/check_group_ui.py`（离屏）：退出 **0**，**31 行 `PASS`**＝既有 **28 行逐字不变** + 新增 3 行：`PASS work panel hidden/zero task ops before enable and consent`、`PASS work receive/reject/claim/preview/submit/returned/stale/paused/offline unknown`、`PASS work bounds 565x760 / 480x760 inside page; page min height 1681 1681`。
  - `py -3.12 tools/check_group.py`（`TEAHOUSE_SOURCE=...`，串行）：退出 **0**（一期群消息 29 条、确认回答 7 条、剩余任务 0；agentsV2 群消息 13 条；与基线一致）。
  - `py -3.12 tools/check_collaboration.py`（同环境，串行两遍）：两遍均退出 **0**，8 组 × 2 遍；两遍末尾汇总逐字一致（普通聊天/进度 0 次，单问 1，双人独立 2，人工提案→AI 点评 1，两人两轮 4，补充/打断/暂停恢复 6，断线 2，撤权 0，回执不明 0；临时库与进程已回收）。
  - `py -3.12 tools/check_group_reports.py`（同环境，串行）：退出 **0**，总例数 **44**（分组 S1:12,S2:6,S3A:5,S3B:2,S3C:2,S3D:3,S4:4,S5:10；守卫自测 5/5、真实负路径 5/5、文档配对行=5、全部通过；与基线一致）。
  - `py -3.12 tools/check_group_w06.py`（同环境，串行，回归确认）：退出 **0**，总例数 **52**（分组 S1:6,S2:11,S3:6,S4:10,S5:8,S6:11；守卫自测 7/7（样本 12）、每例守卫检查 50 次违规 0、文档变异自测 4/4；与基线一致，未受 T06 影响）。
  - `py -3.12 -m ruff check xinghuan/work_client.py xinghuan/work_page.py tests/test_work_client.py`：退出 **0**，`All checks passed!`；`py -3.12 -m ruff check xinghuan tests`：退出 **1**，仍为既有 **24** 条基线（`tests/test_group_client.py` 6、`tests/test_group_inbox.py` 8、`xinghuan/group_client.py` 5、`xinghuan/group_inbox.py` 5），无新增且未顺手修既有；`tools/check_group_ui.py` 仅剩该文件基线原有的 2 条（I001、S110），本次新增代码零告警。
- 覆盖与实际断言（详见 `tests/test_work_client.py`、`tests/fixtures/work-dispatch.json`、`docs/WORK-MODE.md` 第 10 节与 `tools/check_group_ui.py::verify_work`）：
  - 设备侧 6 op（`task_offers`/`task_todo`/`task_claim`/`task_heartbeat`/`task_submit`/`task_release`）全部经 `Tea.call` 发严格信封：固定 `op`、`roomId`、`agentsV2:true`、`collabV1:true`、`requestId` 匹配 `^[A-Za-z0-9_-]{1,128}$`、`expectedVersion` 为 1..2147483647 整数、UUID 字段合法、无未知键；响应逐操作严格解析（缺键/多键/类型不符/房间或任务不一致一律拒绝并忽略只读结果或转失败），请求键集合与 Halo fixture `examples.*.requestKeys` 逐键相等（`claim` 7 键、`heartbeat` 8 键、`submit` 13 键含可选 `commitSha`、`release` 10 键）。
  - 状态机与同意：默认关闭、未开启/未同意零 `task_*`；同意绑定任务签名，任务视图变化即失效；领取前校验 `accepted` + `claimable`，领取后逐次确认精确输入版本（`inputs` 服务端固定不可改）；`task_heartbeat` 每 30s、租约 120s，`stopRequested` 后不再续租并显示「已请求停止（未回报）」，仅 `task_release(reason=stopped)` 后显示「已停止（已回报）」；`returned` 后旧尝试不可再提交，须重新同意并以新尝试领取。
  - 提交与预览：复用 T02 `capabilities`（默认 `manual_only`）与 `prepareReview`（`dispatch:"none"`、`invoked:0`、`requiresConfirmation:True`）、`decide`、`revoke`、`selectOutcome`；面板支持修改/拒绝预览且零 `task_submit`；`save` 校验 `verify`/`limits`/`summary`/`ref`/`commitSha`，拒绝本机路径链接、非 HTTPS/带凭据或端口链接、短 commit 不自动补全；`task_submit` 二次确认后只发白名单字段，不含线程 id、`file:`/`C:/` 或未选 artifact；过时 `expectedVersion` 被拒（`stale_revision`）不自动重发，本人「继续」后以新 `requestId` 提交成功。
  - 网络不明与重启：服务端已应用但回执丢失/超时/畸形 200 → 账本 `unknown`、任务 `needs_check_unknown`、停止心跳与新提交并提示「网络不明…不会再次运行」；恢复后只读核对，经本人点击「核对原提交」以**原 `requestId` 原载荷**重放成功；重启后活动尝试保持 `hold=True`「需本人确认继续」，不自动心跳/重发，本人点「继续」后才恢复心跳排程；撤权/解绑/失联 `device_lost()` 停心跳、禁新提交并撤销预览。
  - 关闭房间守卫（修复轮 1 MAJOR-1 + 修复轮 2 MAJOR-2）：`enable on=False` 与面板「关闭本房任务」在该房间存在活动阶段记录（`CLOSE_BLOCKING_PHASES`：`claiming/claimed/running_local/stop_requested/submitting/needs_check_unknown`）或仍 `threadHeld=True`（尚未只读核对释放专用线程）的记录时拒绝关闭并提示先回报已停止（`task_release`）或完成只读核对，`view()["heldRooms"]` 向面板暴露该集合；终态记录（`submitted`/`stopped`/`blocked`/`revoked`，以及本地到期核对到 `blocked(lease_expired)` 后的 `lease_expired`、心跳被拒/404 或任务离开进行列表核对后的 `failed`）在 `threadHeld=False` 后不再阻止关闭。回归覆盖：运行中/已领取/已请求停止/已回报未核对被拒绝且心跳持续（推进 124s 仍 4 次心跳、租约有效、`work_thread` 保留、`reserved()` 为真）；`lease_expired` 与 `failed`（心跳被拒 `invalid_transition`、心跳 404、任务离开列表）在核对前（`threadHeld=True`）仍被拒且房间保持开启，只读核对释放线程后 `heldRooms==[]`、`work_thread` 删除、`reserved()` 为假、`enable on=False` 成功、密封记录保留且之后 120s 零请求、`refresh` 被拒；只读核对释放线程后允许关闭并保留密封记录；提交后（线程已释放）允许关闭且零请求；负控：在 C 盘临时副本恢复旧守卫（`HOLDING_PHASES or threadHeld`）后 4 例新增回归全部失败（`heldRooms` 仍含房间，退出 1；修复轮 1 的 4 项仍通过），把守卫放宽为去掉 `threadHeld` 后 4 例核对前拒绝断言 `DID NOT RAISE Problem`（退出 1）；修复轮 1 在修复前源码上 4 项回归全失败（3 项 `DID NOT RAISE Problem` + 1 项缺少 `heldRooms`），离屏 `verify_work` 在修复前源码上以拒绝提示等待超时失败。
  - 加密与本地面板：记录写入既有 `Vault.group_state`（`group_turns`，索引仅 `sha256(pack([kind,key]))`，值经当前 Windows 用户 DPAPI 密封），`work_room`/`work_task`/`work_ledger`/`work_outcome`/`work_offers`/`work_todo`/`work_thread` 全部在 `Vault.group_write()` 单事务先落盘后发送；注入可逆 `codec` 验证落盘非明文且不存日志/路径/凭据。`WorkPanel` 默认隐藏任务区、点击开启后仅只读；`GroupPage` 内嵌并随 `service.work_changed` 渲染；离屏 `verify_work` 走真实 `Service`→`dispatch`→worker→`WorkClient` 链路，覆盖面板隐藏零请求、开启/刷新、勾选同意、领取、输入版本确认、本机手工标记、预览批准/拒绝/修改、二次确认提交、退回、过时提交与继续、暂停与回报停止、断网不明与核对原提交、重启只确认继续，并断言 565×760/480×760 可见控件均在页面内；`reserved()` 增加 `work_thread` 占用后，工作线程排除群/话题/本地配对与 Picker 选择（正向与反向占用各有用例与真实失败负控）。
  - 负控：Fake 设备注入拒绝码/协议畸形/离线/回执丢失/暂停/过期/撤权与离屏面板注入过时版本与断网，先证明被阻断路径真的会失败（无自动重试、无自动重发、无新 `requestId`、无重新运行）。`verify_work` 的运行断言包含 `task_submit` 计数恰为 1/2/3/4/5 次（其中第 4 次为回执丢失的同一请求，第 5 次为同 `requestId` 核对重放，载荷逐键相同）。
- 未覆盖项：真实 Halo T04 设备端口回环（真实网络延迟、服务端 2s sweeper、真实 409 `lease_expired`/`stale_revision`/`attempt_mismatch` 响应、真实租约时钟偏差与离线重连）；真实飞书群/机器人/成员目录、真实员工账号与凭据；真实 Codex CLI 与桌面端窗口系统（离屏 Qt 非真实桌面合成器）；真机 `verified_sandbox` 正样本（本机不可得，仅合成证据验证判定分支，实机仅 `manual_only`）；系统休眠/挂起与真实多设备并发抢领；T04 跨仓 e2e 验收源升级（默认不做，另待 Controller 决定）。
- 与计划文字的出入与实现发现（均在 WRITE_SCOPE 内，未扩协议/未改 Halo）：
  - 本人命令可抢占在途只读：`WorkClient.command()` 在 `pending` 为只读（`task_offers`/`task_todo`）时丢弃只读结果并立即执行本人动作（下次只读重新核对），避免后台只读轮询与点击之间的「请等待上次操作完成」竞态；在途为变更类请求时仍单飞拒绝，不改变「先落盘后发送」与幂等账本。
  - 重启恢复延迟到身份可用之后：真实 `Service` 启动时 `WorkClient` 构造早于 `tea.sync()`（`tea.info` 尚未填充），因此 `_restore()` 在首次 `_identity()` 可用后的下一轮 `tick()` 只执行一次；此前不发任何 `task_*`，也不会自动心跳/提交。
  - 面板适配 480×760：同意勾选框文案缩短为「已核对本任务，同意领取（每任务单独同意，任务变化即失效）」；范围/对象下拉设最小宽度并将内容策略改为 `AdjustToMinimumContentsLengthWithIcon`，使面板最小宽由 556 降到 ≤480，不改变命令语义与字段（离屏实证 565×760/480×760 不越界）。
  - 计划未决项按默认口径处理并在交付披露：`tea.py` 404 业务码丢失不修（另开单待办）；T04 跨仓 e2e 验收源升级默认不做；`verified_sandbox` 本机不可得（仅合成证据）；`check_group_ui.py` 的 `PASS` 行数 28→31 仅为文本计数（仓内无运行断言）。
- 单内回退：先停新领取/提交，确认并回报（或等待 ≤120s 过期）所有活动工作租约、核对已运行外部操作；然后删除 `xinghuan/work_client.py`、`xinghuan/work_page.py`、`tests/test_work_client.py`、`tests/fixtures/work-dispatch.json` 与本节，还原 `xinghuan/service.py`、`xinghuan/group_page.py`、`xinghuan/group_client.py`（`reserved()` 的 `work_thread` 检查）、`tools/check_group_ui.py`（`verify_work` 与末尾调用）及 `docs/WORK-MODE.md` 第 10 节即可；无数据库迁移、无 Halo 改动、无依赖/配置变更，遗留 `work_*` 密封记录无害（代码不回读）。回退后讨论/汇报/群聊回归应回到基线 740 passed、28 行 `PASS`。

## v0.6 本机有限次自动接力（D02）离线验证

2027-01-02。范围声明：本节只证明**本机离线、纯逻辑、Fake 适配器/假时钟/合成证据、录制式 Fake 端口**
上的 D02 本机有限次自动接力（Issue #36）可重复通过；不构成试点放行，不等于真实 Halo D01 跨仓联调、
真实受限适配器/真实 Codex 执行、真实飞书/生产网络或真机 `verified_sandbox` 验证，现场项全部未测
（保持开放）。本单新增 `xinghuan/relay_runner.py`、`tests/test_relay_runner.py`、
`tests/fixtures/relay-runner.json`；仅在文末追加 `docs/WORK-MODE.md` 第 11 节与本节；不改
`xinghuan/work_client.py`、`work_review.py`、`group_report.py`、`vault.py`、`group_client.py`、
`group_page.py`、`service.py`、`work_page.py`、`common.py`、`main.py`、`tools/check_group_ui.py`、
既有 `tools/check_*.py` 与 `tests/**` 既有文件、`requirements-build.txt`、`pyproject.toml`、Halo 任何
文件（含只读验收源 `D:/Documents/halo-worktrees/halo-acceptance`）；不新增真实依赖、不连接真实飞书/
生产 Halo/真实 Codex CLI。

- 版本与基线：Agent-chat `main` 基线 `a286cdcd54feb6fd8f30287994c7cdf87905194a` + 本单（Issue #36）
  未提交工作区改动；实施在独立 worktree `D:/Documents/agent-chat-worktrees/issue-36`（分支 `issue/36`，
  未提交、未推送），HEAD 仍为基线 `a286cdc`；主检出 `D:/Documents/agent-chat` 与 Halo 目录均未改动。
  计划评论 8290528915（`PLAN_GENERATION_ID d02-036-20270101T202117Z`）。前置合同只读对照：D01（Halo
  main `19a44ff`，`docs/room-relay.md`、`packages/domain/room-relay.ts`）、T06（`work_client.py`）、
  T02（`work_review.py`）、C03（`group_report.py`）。
- 环境：Windows 11 + Git Bash；`py -3.12`（Python 3.12.10）；`export PYTHONUTF8=1`；临时文件只落
  `C:/Users/wanba/AppData/Local/Temp`；pytest 带 `--basetemp=C:/Users/wanba/AppData/Local/Temp/pytest-36*`；
  跨仓脚本设 `TEAHOUSE_SOURCE=D:/Documents/halo-worktrees/halo-acceptance` 且 `TEMP/TMP/TMPDIR` 指向
  C 盘；全部命令串行执行（沙箱/PG 一次只跑一个）。
- 命令、真实退出码与计数（均在 issue/36 worktree 内串行执行）：
  - `py -3.12 -m pytest tests/test_relay_runner.py tests/test_work_review.py tests/test_work_client.py tests/test_group_report.py --basetemp=C:/Users/wanba/AppData/Local/Temp/pytest-36-targeted -q`：
    退出 **0**，**710 passed**（collect-only：`test_relay_runner.py: 121` + `test_work_review.py: 231` +
    `test_work_client.py: 316` + `test_group_report.py: 42`；既有 589 项零减少/零跳过）。
  - `py -3.12 -m pytest tests --collect-only -q --basetemp=C:/Users/wanba/AppData/Local/Temp/pytest-36-collectall`：
    退出 **0**，合计 **1177**（基线 1056 + 新增 121）。
  - `py -3.12 -m pytest tests -q --basetemp=C:/Users/wanba/AppData/Local/Temp/pytest-36`：退出 **0**
    （1177 个点、0 F/E/s；`pyproject.toml` 的 `-q` 叠加致 summary 行不打印，以退出 0 + collect-only 1177
    为准）。
  - `py -3.12 main.py --check`（默认环境）：退出 **15**（本机既有环境基线：codex 为 npm shim，T02 实测
    结论 `manual_only`；不计通过，与改动前一致）。
  - `QT_QPA_PLATFORM=offscreen py -3.12 tools/check_group_ui.py`：退出 **0**，**31 行 `PASS`** 逐字不变
    （本单无界面改动，仅回归）。
  - `py -3.12 tools/check_collaboration.py`（`TEAHOUSE_SOURCE=...`，串行两遍）：两遍均退出 **0**，8 组 × 2 遍；
    两遍末行汇总逐字一致（普通聊天/进度 0 次，单问 1，双人独立 2，人工提案→AI 点评 1，两人两轮 4，
    补充/打断/暂停恢复 6，断线 2，撤权 0，回执不明 0；临时库与进程已回收）。
  - `py -3.12 tools/check_group.py`（同环境，串行）：退出 **0**；一期群消息 29 条、确认回答 7 条、剩余
    任务 0；agentsV2 群消息 13 条；与基线一致。
  - `py -3.12 tools/check_group_reports.py`（同环境，串行）：退出 **0**，总例数 **44**（分组
    S1:12,S2:6,S3A:5,S3B:2,S3C:2,S3D:3,S4:4,S5:10；守卫自测 5/5、真实负路径 5/5、文档配对行=5，全部通过；
    与基线一致）。
  - `py -3.12 tools/check_group_w06.py`（同环境，串行）：退出 **0**，总例数 **52**（分组
    S1:6,S2:11,S3:6,S4:10,S5:8,S6:11；守卫自测 7/7（样本 12）、每例守卫检查 50 次违规 0、文档变异自测
    4/4；与基线一致）。
  - `py -3.12 -m ruff check xinghuan/relay_runner.py tests/test_relay_runner.py`：退出 **0**，
    `All checks passed!`；`py -3.12 -m ruff check xinghuan tests`：退出 **1**，仍为既有 **24** 条基线
    （`tests/test_group_client.py` 6、`tests/test_group_inbox.py` 8、`xinghuan/group_client.py` 5、
    `xinghuan/group_inbox.py` 5），无新增且未顺手修既有。
  - 变更文件与行数（工作区相对基线，未提交）：新增 `xinghuan/relay_runner.py`（3083 行）、
    `tests/test_relay_runner.py`（2351 行，54 个测试函数 → 121 个参数化用例）、
    `tests/fixtures/relay-runner.json`（490 行）；文末追加 `docs/WORK-MODE.md` 第 11 节与本节。
- 覆盖与实际断言（详见 `tests/test_relay_runner.py`、`tests/fixtures/relay-runner.json`、
  `docs/WORK-MODE.md` 第 11 节）：
  - 协议对齐 D01：fixture 11 条有效请求覆盖 5 个 op，经 `check_relay_envelope` 通过且与 `propose_request/
    confirm_request/result_request/control_request/get_request` 构造结果逐键相等；27 条非法请求（缺
    `agentsV2`/`collabV1` 字面量、未知键、坏 `requestId`/`expectedVersion`/`limit`/`people`/`participants`/
    `steps`、`consent:false`、未知 `outcome`、短 SHA `artifactId`、`control cancel`、`get` 多余键等）全部
    被拒；结果码闭集/HTTP 映射、阶段与 `summaryPhase/terminalBasis` 13 例矩阵、`RelayView` 21 必填 +
    4 可选 = 25 键白名单与缺键/多键/非小写 UUID/阻塞字段不一致/轮次不递增/`outcome` 缺 `closedAtMs`/
    不合规 `evidenceEventIds` 等拒绝；`parse_relay_response` 严格性（`get` 恰含 `relay` 或 `relays` 之一、
    未知键/坏码/拒绝码 `denied` 拒绝）。
  - 核实层能力表：基线 `verify_scope` 三步中仅当前轮次对应步骤 `retest` 为 `verified_sandbox`，`check`
    （`phase_mismatch`）与 `fix`（`identity_mismatch`+`phase_mismatch`）为 `manual_only`；`NEG_CASES`
    32 个参数化负例逐项证明本人/角色/设备/线程/目录（越界、相等根、混合分隔符、UNC/`..`）/工具（通配/
    未知/空/步骤缺失/非子集）/可交付材料（未列/空/路径样）/版本（未批准）/阶段（paused/blocked/stopped/
    limit_reached）/期限/参与方确认/适配器（缺失、未验证）/撤销/权限/能力缺失或篡改 任一不满足即降级
    `manual_only` 并带对应原因码；`local` 缺键/错类型与 `capability` 缺形状、伪造 `verified_sandbox`
    均 fail-closed；`manual_entry` 为纯函数：`dispatch:"none"`、`invoked:0`、证据 `manual_only`（
    `provesAutomaticExecution=false`）、4 条清单、敏感路径/凭据/聊天哨兵不出现在 `copyText`、非本人角色
    步骤与未知步骤拒绝；`manual_only` runner 路径适配器调用恒 0、端口 0 写、`submit_work` 被拒。
  - 领取与动作键：`on_claimed` 在 Vault 事务内落盘 `attemptId/attemptNo/输入版本/actionKey/mode/reasons/
    externalState/events`，`actionKey=action_key_for(ROOM, RELAY, 3, "retest", "retest", FIX_ART, 2)` 且
    不含 `attemptId`；同 attempt 重放、同轮新 attempt 均因同 `actionKey` 被拒且步骤数保持 1；错误角色、
    已关闭轮次步骤（`check`）、空/不含本轮输入 `inputs`、坏 `attemptNo`/缺字段 claim、非当前步骤、未批准
    版本、验收人设备、已终止阶段均拒绝且零落盘；落盘记录经 XOR codec 断言密文不含 `relay_`/接力/房间/
    路径/线程/成员明文，且只写 `relay_*` kind/仅 `group_write()` 事务内写、同 `requestId` 异摘要冲突拒绝。
  - 分派与断电/未知退出（验收 1）：`dispatch` 需 `confirm=True`；请求键集合逐键等于 12 键白名单且 blob 不含
    线程 ID、成员标识、goal/shell/cmd/command/chat/log；正常完成 → `completed`+`stop_confirmed`+白名单
    `{summary, artifacts}`+`simulation_only` 证据，再次 `dispatch` 不增调用；未登记/未验证/拒绝占位适配器
    降级 `manual_only` 且零调用；适配器异常/`unknown`/`failed` → `needs_check`+`externalState=unknown`、
    不重试、重启 `tick` 后计数仍为 1；坏 turn/含路径 turn → `blocked(outcome_blocked)`+`needs_check` 事件、
    `externalState=stop_confirmed`、不重试不增调用。断电三断点（`ready→dispatching` 写前崩溃、适配器调用
    抛 `PowerLoss`、写回前崩溃）均保留 `dispatching` 写前状态，重启后 `needs_check`+`restart_needs_check`
    且计数不增；`check_external` 仅 `probe` 不启动不增副作用。
  - 回传与提交（验收 1 的版本不符/迟到回执）：`task_relay_result` 需 `confirm=True`，先写 `relay_ledger
    (pending)` 再发送（`expectedVersion`=观察版本），`ok`/`replayed` 才记 `done`（`replayed` 原码返回、
    不重发），`conflict` 记 `refused` 并阻塞不重试；断电后账本 `pending→unknown/interrupted`，重启后
    拒绝新回传、只允许 `reconcile` 同 `requestId` 同载荷（第二次写入载荷逐键等于第一次）；`Offline`/畸形
    200 记 `unknown` 且不换号；写请求失联立即止损并记 `unknown`。版本闸门矩阵（旧版本、错 artifact、缺
    批准、本地当前版本不一致、结果类型不符、轮次不符/已关闭轮、短 SHA）全部在发送前被拒、零写入并阻塞；
    负控：monkeypatch 去掉 `verify_result_ready` 后同请求成功写出（证明闸门承重）。`submit_work`：未确认/
    摘要与白名单结论不一致/`file://`/路径链接/短 commit/未知键/缺字段均零调用；正常路径 `task_submit`
    13 键严格信封且 blob 不含线程/路径/`file:`，写前账本 → `submitted`+`done`；断电后 `pending→unknown`
    只可 `reconcile` 且步骤转 `submitted`；`offline`/畸形 → `unknown`，明确拒绝（`artifact_invalid`）→
    `refused` 并阻塞 `result_refused`。重复 `on_claimed` 与重复命令不增适配器调用（负控：monkeypatch
    `_existing_step` 使重复 claim 放行并在移除写前 `dispatching` 后重启可再次调用适配器，计数由 1 变 2，
    证明两处守卫承重）。
  - 止损、交接、公开结论与证据分离（验收 2、验收 3 的协议 fixture 部分）：`paused/stopped/blocked
    (unauthorized|disconnected|environment_failed|version_mismatch)/limit_reached` 经 `tick` 或只读刷新
    立即停止并阻止 `consent/control/dispatch/result/submit_work/reconcile` 与新领取（零端口写入、零适配器
    调用）；失联/`lost`/撤销/权限/任务 `blocked`（revoked|permission_changed|device_disconnected|
    lease_expired|stopped|其他）与期限到期均停止；`externalState` 三态证明：`not_started`（未调用）、
    `stop_unconfirmed`（已调用但未确认，提示「可能仍在运行…不自动中止未经确认的其他本机进程」，`stop`
    从未被调用）、`stop_confirmed`（仅适配器 `probe=="stopped"` 或完成回执后）。`handoff` 仅向
    `responsibleRole/Uid` 返回 13 键白名单，含精确输入/交付版本、`environmentDigest=sha256(pack(evidence))`、
    排序 `allowedTools`、3 条期望核对项与期限；摘要/预览经 C03 校验且不含线程/路径/设备/成员/成果标识
    与敏感哨兵；步骤名称含敏感路径时拒绝生成（fail-closed）。`public_conclusion` 13 例阶段矩阵与 D01
    `summary.phase/terminalBasis` 逐一相符、`reportSubmitted=false`、不改写摘要、不含任何标识/路径/
    成员数据（`relayId` 仅作结构化引用字段，正文/预览不含）、与 `handoff` 字段互不混入、全程零端口调用；
    `manual_only` 与 `verified_sandbox` 证据分别记录。`simulation_only`/`manual_only`/`verified_sandbox`
    三值字段分离：`manual_only` `provesManualPath=true`、`provesAutomaticExecution=false`；合成
    `verified_sandbox` `branchVerifiedWithSynthetic=true`、`provesAutomaticExecution=false`；把 manual
    证据改标 `verified_sandbox` 被 `check_evidence`/`relabel_evidence`/`evidence_summary` 三处拒绝；仅改
    `evidenceKind` 字段的伪造记录亦被拒。
  - 写入范围与模块纯净度：一次完整流程（claim→dispatch→submit_work→manual_entry→handoff→
    public_conclusion）后，Vault 写入 kind ⊆ `{relay_index, relay_room, relay_view, relay_step,
    relay_ledger}` 且全部以 `relay_` 开头；relay 端口零调用、任务端口仅 `task_submit`；源码不含
    `room_report_submit/room_report_outbox/room_outbox/feishu/approve_room/task_relay_approve`；
    AST 断言只导入 `__future__/hashlib/re/time` 与 `common/work_review/work_client/group_report`，无
    `open/eval/exec/compile/__import__/os/subprocess/socket/urllib/pathlib` 名称，源码不含外部进程/网络/
    界面库/外部 CLI 字样；默认（无端口、无适配器）runner 零网络零适配器副作用。
- 验收证据分表登记（三值互不替代，不把 manual 路径写成自动执行通过）：

  | 证据分类 | 本单来源 | 证明了什么 | 不证明什么 |
  | --- | --- | --- | --- |
  | 仅模拟 `simulation_only` | Fake 适配器 + 假时钟 + 录制式 Fake 端口 + 合成 fixture（`synthetic=True` 的记录器） | 分支逻辑、闸门、断电/版本/重复 claim/失联等路径按设计工作 | 真实执行、真机能力 |
  | `manual_only` | 本机 T02 真能力结论（`main.py --check` exit 15）与 `manual_entry`/`manual_only` 路径 | 手动入口零适配器调用、零自动写、零成功回执；不可证明自动执行 | 自动接力可运行 |
  | `verified_sandbox`（合成证据） | 合成能力证据（仅验证判定与调用分支，`branchVerifiedWithSynthetic=true`、`provesAutomaticExecution=false`） | `verified_sandbox` 判定、调用与证据字段 | 真机隔离执行 |
  | `verified_sandbox`（真机） | 本机不可得，未产生任何记录 | — | — |

- 未覆盖项：真实 Halo D01 跨仓联调（只读验收源 `halo-acceptance@aa5bfd2` 不含 T04/D01/T05，本单不改
  验收源；建议 Controller 另以授权步骤把验收源更新到含 T04/T05/D01 的 Halo 提交，留待 D04/T08 真机回环）；
  真实受限适配器与真实 Codex CLI 执行、真机 `verified_sandbox` 正样本（本机 T02 实测为 `manual_only`）；
  真实飞书群/机器人/成员目录与生产网络；真实多设备并发抢领、系统休眠/挂起；真实 `task_relay_*` 回执
  时序、时钟偏差与 `stale_revision`/`blocked_reason` 服务端行为；真实桌面窗口系统（本单无界面改动）。
- 与计划文字的出入与新发现（均在 WRITE_SCOPE 内，未扩协议、未改既有文件）：
  - 步骤到轮次的绑定：D01 的 `scope.steps` 只有 `id/label/ownerRole/artifactRef`，未显式绑定轮次。本单
    采用保守约定「步骤 `id` 与轮次 `kind` 同名（`check`/`fix`/`retest`）且只有当前进行中未关闭轮次对应
    步骤可为 `verified_sandbox`」，其余步骤标 `phase_mismatch` 转人工；`on_claimed` 同时要求
    `stepId == 当前轮次 kind`。该约定守住了「复测阶段不得自动执行已关闭首测轮步骤」的越权口子，待在
    D04/T08 联调确认或由后续合同显式化。
  - 白名单输出未通过时：记录 `needs_check` 并阻塞接力（`outcome_blocked`），`externalState` 记
    `stop_confirmed`（适配器已正常返回，进程不再运行）；适配器异常/非零/未知退出则仅记录
    `needs_check`+`externalState=unknown` 不阻塞整条接力（该步不可再 `dispatch`）。
  - 被拒写回执一律阻塞：除 `paused/expired/closed/limit_reached/blocked_reason/version_mismatch/
    acceptance_pending/stale_revision/conflict/invalid_transition` 的显式映射外，其余明确拒绝码（含
    `task_submit` 的 `artifact_invalid`）统一阻塞为 `result_refused`，交本人核对，不自动重试或改写。
  - `claim.inputs` 按「非空且包含本轮固定输入 artifactId」校验，空列表按输入版本不符拒绝（更严格于
    T06 仅透传服务端 `inputs`）。
  - `submit_work` 在 T06 `validate_outcome_fields` 之上再经 `common.safe_text` 检查四个文本字段，因此
    `kind:"text"` 的 `ref` 为 `file:///…` 或含本机路径/凭据哨兵也会被本地拒绝（T06 原文校验仅对链接
    类型拒绝 `file:`）。
  - 计划未决项按默认口径处理并在此披露：`halo-acceptance@aa5bfd2` 缺 T04/D01/T05，只做离线 Fake 验证；
    本机无真机 `verified_sandbox` 证据；验收源更新留待 D04/T08。
- 单内回退：删除新增 `xinghuan/relay_runner.py`、`tests/test_relay_runner.py`、
  `tests/fixtures/relay-runner.json` 并移除 `docs/WORK-MODE.md` 第 11 节与本节即可；不改任何既有产品
  模块/测试/工具/Halo/依赖/迁移，遗留 `relay_*` 密封记录无代码回读、无害。回退后定向回归应回到既有
  `589 passed`、全量 `1056 passed`、离屏 31 行 `PASS`、协作/群组/汇报 44/W06 52 与 `main.py --check`
  exit 15 不变。现场回退见计划 ROLLBACK（关闭自动命令入口、保留手动核对入口与全部 `relay_*`/`work_*`
  记录、不中止未经确认的其他本机进程）。

## v0.6 跨仓自动接力故障演练（D04）离线验证

2027-01-02。范围声明：本节只证明**本机回环、隔离 PostgreSQL、假飞书传输、合成设备、执行器替身、
合成能力证据**上的 D04 跨仓自动接力故障演练（Issue #37）可重复通过，且真实 Halo D01/D03/T03/T04
服务与已合入的 D02 桌面执行器在演练路径上行为符合合同；不构成试点放行，不等于真实自动执行可用、
真实飞书能力或真机 `verified_sandbox`，现场项全部未测（保持开放）。本单新增
`tools/check_relay_flow.py`；共享改动为 `tools/group_sandbox.mts` 追加默认关闭的只读 `relay` 探针
与显式 `relayTick` 夹具（缺省时既有回复键集合与顺序逐字不变）、`tools/check_group_reports.py`
追加默认无感的群屏守卫 `forbid_relay_process`（含 `RELAY_PROCESS_MARKERS` 常量与 `Lab._settle`
等值路径一行调用）、`docs/WORK-MODE.md` 文末追加第 12 节与本节；不改 `xinghuan/**`、`tests/**`、
既有脚本行为、`requirements-build.txt`、`pyproject.toml`、`README.md` 与 Halo 任何文件。

- 版本与基线：Agent-chat `main` 基线 `6efc4f098594fc8200b54e2c432e7142442e20a1` + 本单（Issue #37）
  未提交工作区改动；实施在独立 worktree `D:/Documents/agent-chat-worktrees/issue-37`（分支
  `issue/37`，未提交、未推送），HEAD 仍为基线；主检出与 Halo 目录均未改动。前置合同只读对照：
  D01（Halo `docs/room-relay.md`、`packages/domain/room-relay.ts`、`packages/db/room-relay.ts`）、
  D02（`xinghuan/relay_runner.py`）、T06（`work_client.py`）、T02（`work_review.py`）、
  C03（`group_report.py`）。
- 环境：Windows 11 + Git Bash；`py -3.12`（3.12.10）；Node v22.23.4；Halo 只读验收源
  `D:/Documents/halo-worktrees/halo-acceptance-d04`（detached @ `a4aff56`，含 D01/T04/T05/D03；
  `npm ci` 退出 0（366 包）、`npm run build` 退出 0，`git status --short` 为空，未改/未暂存/未提交
  任何 Halo 文件）；`export PYTHONUTF8=1`、`TEAHOUSE_SOURCE=...`、`TEMP/TMP/TMPDIR` 指向 C 盘；
  沙箱/PG 串行、一次只跑一个；不连真实飞书/生产/真实 Codex。
- 命令、真实退出码与读数（从 Agent-chat 根目录串行执行）：
  - `py -3.12 tools/check_relay_flow.py`：退出 **0**。守卫自测 4/4 命中、零误报；A/B 两遍各
    **14 例**（G1 S1–S4、G2a–G2d、G3 N1–N5、WRAP）UUID 归一后逐例一致（不依赖遗留数据）；
    每遍替身调用 **8** 次、失败原因枚举 **17** 条、13 个房间、群屏 41 条全部为飞书入口固定通知与
    T03 交付固定文案（接力过程文本 0）；证据 `simulation_only`=14、`manual_only`=6、
    `verified_sandbox`=0，全部 `provesAutomaticExecution=false`；每例沙箱回收断言通过；单遍约 35 秒。
  - `py -3.12 tools/check_group_reports.py`：退出 **0**（44 例，分组 S1:12,S2:6,S3A:5,S3B:2,S3C:2,
    S3D:3,S4:4,S5:10；守卫自测 5/5、文档配对行=5；与本单改动前基线一致，`_settle` 新增守卫无告警）。
  - `py -3.12 tools/check_group.py`：退出 **0**（一期群消息 29 条、确认回答 7 条、剩余任务 0；
    agentsV2 13 条；与基线一致，含本单 `group_sandbox.mts` 改动的缺省路径回归）。
  - `py -3.12 -m pytest`：退出 **0**（**1177 passed**，基线 1177 零增减零跳过）。
  - `py -3.12 main.py --check`：退出 **15**（本机既有环境基线：codex 为 npm shim，T02 实测
    `manual_only`；不计通过，与改动前一致）。
- 覆盖与实际断言（详见 `tools/check_relay_flow.py` 与 `docs/WORK-MODE.md` 第 12 节）：
  - 语义链（G1，真实 Halo 状态机 + 真实 `/duet/rpc` 严格信封 + 真实 T04/T03 + D02 runner）：
    S1 零修复 passed（`handoff`/`public_conclusion` 仅本机候选、`reportSubmitted=false`）；S2/S3
    「测（qa）→ defect_confirmed → 修订（lead，另一位）→ 交付 → 复核轮替身分支自动执行并提交 →
    T03 验收 → `relayTick` 交付核对 → 验收回传」通过（attempt 1/2）；S4 两次失败 →
    `limit_reached`（rounds=5、第三次修复请求被服务端 `limit_reached` 拒绝、`handoff.to`=发起人、
    runner 止损 `limit_reached`）。
  - 权限与角色（G2）：G2a scope.devices 登记他机 → `device_unproven` 全人工且零替身调用；
    G2b `permission_ok=false` → `permission_denied`、未记录领取的 dispatch 被拒；G2c 交换角色
    （tester=lead/fixer=qa）复核轮替身分支通过；G2d 访谈资料核对样例（inventory/tidy/audit 与轮次
    不同名）→ `phase_mismatch` 全人工走完并通过。
  - 故障注入（G3，领取后/提交前后/回执前后）：N1 提交前离线 → 账本 `unknown`、重试被拒、显式
    `reconcile` 以同 `requestId` 同载荷补发恰一次（载荷逐键等于账本）后 `passed`；N2 领取后暂停 →
    `phase_paused` 止损、替身零新增调用、attemptId 前后一致、恢复后止损粘滞、既有 T06 信封手动提交
    完成；N3 回执前注入旧版本 → 服务端 `stale_revision` → 账本 `refused` + `result_refused` 阻塞、
    tick 后零新增（无自动重试）；N4 重复 `on_claimed`（`重复领取` 拒绝、替身计数不变）、重复
    `task_submit`（同 requestId 同载荷 `replayed`、异载荷 `conflict` 且零新增成果）、重复
    `relayTick`（tasks/rounds/artifacts/events 快照零新增）、重复 `task_relay_result`（`replayed`
    且当前 relay 零二次推进）；N5 撤销设备 → 只读刷新 `Disconnected` → 失联止损、dispatch 拒绝、
    服务端租约/任务状态与 attemptId 保持原样（不虚报终止）、发起人 `control stop` 后终态、rounds=1。
  - 守卫与判定：群屏只允许飞书入口固定通知与 T03 `taskNoticeText` 固定文案（实测 Halo 桥按房间
    版本 CAS 投递 status 行，被后续推进取消的行不投递，故群屏为"真实交付事实子集"，逐条白名单
    校验）；每例记录开始次数、attemptId 关联（本机 `relay_step` = 服务端 `room_task_lease`）、
    实际版本（round delivered 对 == 本地提交对 == T03 批准对）、群可见计数与失败原因枚举；全部
    结论 `reportSubmitted=false`。
- 验收证据分表登记（三值互不替代，不把 manual/模拟写成自动执行通过）：

  | 证据分类 | 本单来源 | 证明了什么 | 不证明什么 |
  | --- | --- | --- | --- |
  | 仅模拟 `simulation_only` | 替身 + 合成能力证据 + 真 Halo 状态机/端口（`synthetic=True`） | 分支逻辑、止损、幂等与故障路径在真实跨仓合同下按设计工作 | 真实执行、真机能力 |
  | `manual_only` | 本机 T02 真能力结论与 `manual_entry`/人工路径 | 手动入口零替身调用、零自动写、零成功回执；`provesManualPath=true` | 自动接力可运行 |
  | `verified_sandbox`（合成/真机） | 本单未产生任何 `verified_sandbox` 记录（`synthetic=True` 时一律 `simulation_only`） | — | 真机隔离执行 |

- 跨仓合同发现（实测，未修，建议另开单）：① D01 首测/修订轮 `task_claim` 返回 `inputs=[]`
  （`depends_on=[]`），D02 `on_claimed` 的非空 inputs 约定使这两类轮次无法自动执行（演练中该
  拒绝被显式断言并枚举为 `claim_inputs_empty`）；② D02 `_step_by_id` 以 stepId 取首条记录，第 2
  次复核轮 `dispatch` 无法定位新尝试（`dispatch_ambiguous_step`）；③ Halo `task_submit` 幂等重放
  响应含额外 `replayed:true` 键，`work_client.parse_submit` 严格形状拒绝（`replayed_shape_mismatch`）；
  ④ `task_relay_result` request 账本重放返回首次响应视图（历史 version/phase），D02 `reconcile`
  恢复该视图会写入过期视图（`replay_view_stale`）。另实测 Halo 桥对 status 通知按房间版本 CAS
  取消旧行（群屏只见最新交付事实），演练按"固定文案子集"核对。
- 未覆盖项：真实 Halo 2s room-tasks worker（演练以显式 `relayTick` 夹具等价驱动 `sweepRelayTx`，
  worker 节拍/选主/租约扫描未测）、真实受限适配器与真机 `verified_sandbox`、真实 Codex CLI、
  真实飞书群/成员目录/回执、生产 Halo 与真实网络切换、C02 结论真实投递（`reportSubmitted` 恒
  false）、Halo 网页接力界面（D03 页面未驱动浏览器）、双机/休眠/时钟偏差/并发抢领。
- 与计划文字的出入（实测为准，均在 WRITE_SCOPE 内）：演练设备直接经 `Tea` 严格信封与 T03 网页
  动作驱动（未接 T06 `WorkClient` 面板链路，`submit_work` 的 work 端口以同一严格信封注入）；
  每例独立房间并以网页 `control end` 收尾（飞书入口一群仅允许一间进行中房间）；故障恢复
  （resume/stop）在 D02 本地止损粘滞后改经原始严格信封由发起人显式执行，本机止损记录不回滚——
  均已在脚本内注明。
- 单内回退：删除新增 `tools/check_relay_flow.py`，移除 `tools/group_sandbox.mts` 的 `relay` 探针
  与 `relayTick` 夹具分支、`tools/check_group_reports.py` 的 `forbid_relay_process`/
  `RELAY_PROCESS_MARKERS` 常量与 `Lab._settle` 等值路径一行调用，并移除 `docs/WORK-MODE.md`
  第 12 节与本节即可；不改 `xinghuan/**`、既有测试/工具行为、依赖与 Halo 任何文件，无迁移、
  无数据残留（沙箱临时库自清理）。回退后各回归应回到基线：`check_group_reports.py` 44 例退出 0、
  `check_group.py` 退出 0、`pytest` 1177 passed、`main.py --check` exit 15 不变。
