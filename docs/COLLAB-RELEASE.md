# 协作候选发布、两仓兼容矩阵与分阶段回退（R01 / Issue #39）

本文件是 v0.6 协作候选（B04/B05/B10/B12 桌面侧/B13/C03）的离线发布说明与回退清单，和
`tools/release_policy.py`、`tools/verify_release.py`、`tools/check_release_matrix.py` 同源维护。

> **不构成发布或试点放行**：打包成功与离线校验全绿只证明产物、摘要和离线链路一致，不能替代
> 现场冒烟与负责人复核。放行仍按 [飞书群双机试点手册](GROUP-PILOT.md) 由负责人登记。
> 后续 C05（#35）、T08（#10）须复跑本清单并登记两仓 SHA、产物摘要与结果。本清单不在任何真实
> 系统执行安装、升级、卸载、回滚或删除。

## 1. 版本与命名规则

- `v0.6` 只是 Issue #30 的设计编号，**不是**安装包或产品版本，不得写进任何产物名、MSI
  ProductVersion、安装目录或 `VERSION`。
- 安装包版本取 `xinghuan.VERSION` 与 `pyproject.toml` 的 `project.version`，两者必须一致且为
  `数字.数字.数字`；本单不改版本号（当前 `1.2.1`），`validate_version` 拒绝 `0.6`、`v0.6` 与不一致。
- 候选唯一标识：Agent-chat 提交 SHA + Halo 只读验收源 SHA + `SHA256SUMS.txt` 的 4 项 SHA-256。
  同版本号重建只区分候选目录与摘要，不覆盖、不替换仓库既有 `dist/` 或任何已发布产物。

## 2. 独立空构建目录与构建顺序

所有构建必须指向独立空目录（建议 C 盘临时目录，例如
`C:/Users/<user>/AppData/Local/Temp/r01-candidate-<时间戳>`），不得把个人资料、运行记录或旧
`build/`、`dist/` 放进该目录。命令顺序固定（由仓库根执行）：

```powershell
py -3.12 tools/freeze.py --out "<空目录>"
py -3.12 tools/msi.py --out "<空目录>"
py -3.12 tools/release.py --out "<空目录>"
py -3.12 tools/verify_release.py --out "<空目录>"
```

- `--out` 必须为绝对路径、解析后等于自身、非符号链接或联接点；`freeze.py` 要求该目录不存在或
  为空，且其下不得预置 `build/`、`dist/`。不传 `--out` 时保持旧行为（仓库根），README 旧命令不变。
- 产物固定 4 项（与 `artifact_names(VERSION)` 一一对应，顺序固定）：
  `XinghuanDuet-<版本>-x64.zip`、`XinghuanRelay-<版本>-x64.zip`、`XinghuanDuet-<版本>-source.zip`、
  `XinghuanDuet-<版本>-x64.msi`，以及 4 行 `SHA256SUMS.txt`（桌面 ZIP、中转 ZIP、源码 ZIP、MSI）。
- `verify_release.py` 使用 Windows Installer 管理解包（`msiexec /a`）与打包中转回环测试，不上传、
  不发布、不注册产品、不写用户数据。默认严格：打包桌面 `--check` 必须退出 0；只有显式传入
  `--allow-codex-unavailable` 才把退出 15/16 记为**未覆盖**（打印 WARN，不计通过），11–14 一律
  失败。本机 codex-cli 0.162.1 低于 README 要求的 0.179.0，因此本机以显式标记完成结构验证，全绿
  需在具备 Codex CLI 0.179.0 的机器/流水线去掉该参数复跑。
- 可重复性口径：同一基线、依赖和命令在任一空目录生成同样的清单结构并通过同一校验；**不宣称**
  字节级可复现（时间戳、归档顺序可能不同）。可登记两次运行的摘要，要求清单项与校验结论一致。
- `tools/assets.py` 在冻结前确定性重写 `docs/star.png`、`docs/star.ico`、`docs/licenses/*.txt`，
  构建后必须确认 `git diff --exit-code -- docs/star.png docs/star.ico docs/licenses` 为空。本机
  `assets.py` 从已安装包复制许可文本时可能带来 CRLF 混合行尾（Git 规范化后内容与 HEAD 相同）：
  这不构成资产漂移，不提交生成资产变更；验证完成后可把 `docs/licenses/*.txt` 还原到 HEAD，避免
  把仅行尾不同的文件留在工作区。
- 实测输出参考（1.2.1）：`msi` 打印 `MSI XinghuanDuet-1.2.1-x64.msi payload 192 components 16`；
  `release` 打印三个 zip 名与字节数及 `SHA256SUMS.txt 4 行 已写入 <out>\dist\SHA256SUMS.txt`；
  `verify_release --allow-codex-unavailable` 逐项 PASS（桌面/中转包内容与 Qt、源码白名单 83 项、
  文档与回退顺序、中转回环、MSI 管理解包 payload 192 项与便携包一致、注册表/用户数据快照不变）
  并打印未覆盖警告、退出 0；逐行输出见 [VERIFICATION.md](VERIFICATION.md) 的 R01 节。

## 3. 候选物内容策略

`tools/release_policy.py` 是唯一策略源，`tools/verify_release.py` 对四件产物逐项断言：

- 可执行包根目录允许集合：桌面 `XinghuanDuet.exe`、`_internal/`、`NOTICES.txt`、`START.txt`、
  `SCENARIOS.md`、`licenses/`；中转 `XinghuanRelay.exe`、`_internal/`、`NOTICES.txt`、`RELAY.md`、
  `licenses/`。`START.txt`/`SCENARIOS.md`/`NOTICES.txt`/`RELAY.md`/`licenses/*` 与 `docs/` 字节一致。
- 禁止项：`tests/`、`fixtures/`、`tools/`、`__pycache__/`、`.git/`、`.venv/`、`.pytest_cache/`、
  `.workbuddy/`、`rooms.sqlite3`、`creator.key`、`.env`、`TMP=*` 与后缀
  `.db/.sqlite3/.key/.pem/.env/.log/.jsonl/.xhd/.lock/.pyc/.pyo`；可执行包内的文本文件（`.txt`、
  `.md`、`.json`、`.py` 等）不得含合成测试哨兵（如「私密哨兵」）。
- Qt 策略：必需 `PySide6/QtCore.pyd`、`QtGui.pyd`、`QtWidgets.pyd`、`QtNetwork.pyd`、
  `PySide6/Qt6Core.dll`、`Qt6Gui.dll`、`Qt6Widgets.dll`、`Qt6Network.dll`、`Qt6Svg.dll`、
  `PySide6/pyside6.abi3.dll`、`shiboken6/shiboken6.abi3.dll`、平台插件
  `PySide6/plugins/platforms/qwindows.dll` 与 `_internal/_cffi_backend*.pyd`。以
  `requirements-build.txt` 固定的 PySide6-Essentials 6.12.1 / PyInstaller 6.22.3 观察值为准，允许的
  Qt6 模块集合为 Core/Gui/Widgets/Network/Svg/OpenGL/Pdf/Qml/QmlMeta/QmlModels/QmlWorkerScript/
  Quick/VirtualKeyboard；平台插件仅允许 `qwindows/qdirect2d/qminimal/qoffscreen`。`QtTest`、
  `QtWebEngine*`、`QtSql`、`QtMultimedia`、`Qt3D*`、`QtCharts`、`QtBluetooth`、`QtPositioning`、
  `QtNetworkAuth`、`QtHttpServer`、`QtGraphs`、`QtQuick3D`、`QtWebSockets`、`QtWebChannel`、
  `QtScxml`、`QtSensors`、`QtSerialPort`、`QtTextToSpeech` 与任何未知 `Qt6*` 模块一律失败，需人工
  审查后更新策略。桌面禁止 `waitress/`、`PIL/`、`pytest/`、`tkinter/`；中转禁止 `PySide6/`、
  `shiboken6/`、`nacl/` 与任何 `Qt6*.dll`/`Qt*.pyd`。
- 源码包白名单（`source_globs`）：`.gitignore`、`pyproject.toml`、`requirements-build.txt`、
  `main.py`、`relay.py`、`README.md`、`xinghuan/*.py`、`tools/*.py`、`tools/*.mts`、
  `tools/group_events.json`、`tests/*.py`、`docs/*.txt`、`docs/*.md`、`docs/star.ico`、
  `docs/star.png`、`docs/licenses/*.txt`、`server/README.md`、`server/*.patch`。源码包可以含测试
  代码，但不含 `tests/fixtures` 数据文件、数据库、密钥、日志、缓存或本地目录（`.local/.ai/local/
  __pycache__/.venv/.workbuddy/build/dist`）。本单补齐了原白名单缺失的 `tools/group_events.json`、
  `server/README.md`、`server/*.patch`。

## 4. 迁移与开关依赖

- 桌面与中转产物不携带数据库迁移或新表；旧版本忽略未知的本机密封记录，不改写既有
  `agents/job/thread/room/topic_binding/inbox_*/report_*`。
- Halo 侧须先应用 `aa5bfd2` 的 `migrations/`（含 `room_v1.sql`、`room_rpc.sql`、`room_topics.sql`、
  `room_invitations.sql`、`room_sync.sql`、`room_reports.sql`、`room_report_delivery.sql`、
  `room_web.sql`、`room_web_origin.sql` 等）；矩阵每组从空库执行 `db.migrate()` 验证。回退时
  **保留迁移与历史表**，不删除数据、不回滚数据库。
- 功能开关与默认值：Halo `WB_ROOM_ENABLED`（群房总开关）、`WB_ROOM_AGENTS_V2`（agentsV2 路径，
  仅 `"false"` 关闭）、`WB_ROOM_COLLAB_V1`（严格 `"true"` 才启用 collabV1；协商要求请求同时
  `agentsV2:true` 与 `collabV1:true` 才回显 `collabV1`）；桌面侧 `home_watch`（B13 首页待办）、
  `todo_enable`（B05 本房待办）、`report_enable`（C03 本房进展汇报）均默认关闭、逐项显式开启。

## 5. 两仓兼容矩阵

判定标准（每组均按此核对，`release_policy.MATRIX` 与 `tools/check_release_matrix.py` 同名）：

- 可用：预期入口可发现/可操作并按既有契约产生预期结果，请求体严格为既有形状、无多余键。
- 不可用：入口不显示或失败关闭（固定中文提示/`Problem`/404/拒绝），零新增写请求、零 Codex 生成、
  不改写既有记录。
- 一期旧模式：既有 V1/agentsV2 群流程（`check_group.py` 的 29 条群消息/7 条确认回答或 agentsV2
  既有绑定/轮询）按原样通过，不依赖新开关。
- 禁工具：所有进入模型/生成的材料含 `group_turn.py` 的固定禁工具与禁泄密边界句；出现工具活动
  或额外回复即停止自动转发/不发布；禁用能力下零 Codex 调用；不为本讨论放宽权限或新增工具规则。
- 撤销：设备授权撤销后连接失效、入口不可用、零新提交/零新派发；其他设备不受影响，房间按服务端
  实际状态（暂停/提示）断言，不手写期望。
- 凭据不进包：产物侧由 `verify_release.py` 断言（无密钥/私有配置/测试数据/缓存/数据库）；矩阵
  脚本扫描捕获的所有请求体、视图与日志不含凭据或合成私密哨兵。

| 组 | 服务端 profile | 客户端 | 可用入口 | 不可用入口 | 一期旧模式 | 禁工具 | 撤销 | 凭据不进包 |
|---|---|---|---|---|---|---|---|---|
| M1 新服务关闭新开关 × 旧桌面 | `agentsV2`（`WB_ROOM_ENABLED=true`、`WB_ROOM_AGENTS_V2=true`、`WB_ROOM_COLLAB_V1` 未设） | 旧协议客户端代理（仅 V1，不协商 collabV1，非历史二进制） | V1 单问/接力/暂停恢复/成员变化全流程 | `collabV1` 不回显；`room_inbox`/`room_report_get`/`room_decide` 被拒；无首页/本房待办/汇报入口 | 29 条群消息 / 7 条确认回答全绿 | 所有 V1 模型输入含固定边界句；工具活动停止自动转发 | 撤销后连接失效、请求被拒、零新写 | 请求/提示/群消息/私聊无凭据或哨兵 |
| M2a 新桌面 × 新服务（仅关闭协作开关） | `agentsV2`（同上） | 新桌面 `GroupClient`（`home_watch` 开、尝试协商 `collabV1`） | agentsV2 既有绑定/轮询可用（一期旧模式） | 协商被拒（无 `collabV1` 回显）→ 首页 0 行失败关闭；`room_inbox` 被拒；`todo_enable`/`report_enable` 固定中文提示失败关闭；零 `room_decide`/零 `room_report_*`/零 Codex | `check_group.suite_v2` 13 条群消息 | 旧模式模型输入含边界句；新能力禁用下零生成 | 撤销新桌面设备后连接失效、零新写 | 请求/提示/日志无凭据或哨兵 |
| M2b 新桌面 × 旧服务（旧 V1 形状） | `v1`（`WB_ROOM_ENABLED=true`、`WB_ROOM_AGENTS_V2=false`、无 `WB_ROOM_COLLAB_V1`） | 新桌面 `GroupClient`（`home_watch` 开） | 探测被拒后退回 V1，V1 绑定/单问/回执可用 | 首页固定提示「当前服务端未启用话题协作，首页待办不可用」；无首页/待办/汇报入口与请求；零 `room_decide`/`room_agents`/`room_report_*` | V1 单问一轮 + 回执（4 条群消息，同 `check_group` 契约） | 模型输入含固定边界句；工具活动不发布 | 撤销设备后连接失效、零新写 | 请求/提示/日志无凭据或哨兵 |
| M3 两端新版逐项启用 | `collab`（`WB_ROOM_ENABLED=true`、`WB_ROOM_COLLAB_V1=true`、`WB_ROOM_AGENTS_V2` 未设） | 新桌面 `GroupClient`（合成 uid：dev 两台设备 — 其一仅开首页待办、不绑定话题；qa 一台；均只回环） | 逐项：① 协作基线协商成功（首页/本房待办/汇报均未启，仅 `room_list`/`room_agents`），同一服务端 V1 单问一轮通过（4 条群消息）；② `home_watch` 只读 `room_list`/`room_agents`/`room_inbox`，显示 1 条最小投影行，零 `room_decide`、零生成、未自动绑定或开启本房待办；③ `todo_enable` 核对/草稿/`reply`/`later`/`useAgent`：Fake 生成恰 1 次、输入含冻结材料/问题/边界句且不含草稿，第二条请求 `later` 后提交回执丢失→重建按原 `requestId` 核对 `settled`、公开答复恰 1 次、群消息不改写；④ `report_enable` 仅 `room_report_get{roomId,agentsV2,collabV1}`（间隔 10 秒，无重试循环）；⑤ 禁工具：首目标 dev 领取并停在生成中后注入工具活动项 → 仅提交一次 `room_result(status=blocked，无 text)`、零新公开、零新生成，群内固定提示「答复已拦截」，房间与请求 `paused`；⑥ 逐项关闭汇报→本房待办→首页待办后入口消失、零新请求，已提交台账/记录保留，协作基线仍可用 | ① 未启时零 `room_inbox`/`room_decide`/`room_report_*`；③ 提交回执丢失期间台账 `unknown`、不自动换号；④ 未在网页创建本人汇报约定 → 固定提示「尚无本人汇报约定；请先在网页创建并绑定本机 Agent 与话题」，零 `room_report_submit/decide/receipt`；⑥ 关闭后无新增协作请求；⑦ 撤销 dev 设备后连接失效、零新提交，房间按服务端实测「授权失效，已暂停」暂停，qa 待办 `useAgent` 被本地拒绝「房间已暂停或已结束，暂停期间不提交」 | 同服务端 V1 单问一轮通过（旧流程 4 条群消息） | 全部 Fake 输入含禁工具边界句；`useAgent` 生成输入不含本机草稿；注入工具活动项后仅提交 `blocked` 结果、零新公开、零新生成 | 撤销 dev 一台设备后该设备零新提交、qa 设备连接不受影响；撤销路径另由既有 G7 覆盖 | 请求体/视图/提示/群消息无凭据或合成私密哨兵 |
| 未覆盖 | — | 历史二进制（如 1.2.0 桌面/旧 Halo 部署）真机升级与回退；C03 汇报正例端到端（C05 #35）；真实两机/断网；现场放行（T08 #10） | — | — | — | — | — | — |

M1「旧桌面」与 M2b「旧服务」为**协议级离线代理**（关闭开关的 profile + 仅 V1 客户端），不是历史
版本二进制真机结果；不能据此得出跨版本升级/回退结论。M3 ④ 只验证无网页约定时的失败关闭，C03
汇报正例的客户端规则由既有 `tests/test_group_report.py` 假接口覆盖，两仓正例端到端留 C05。

## 6. 候选登记表模板（现场与 C05/T08 复跑时填写，不预填虚构现场值）

| 项 | 登记值 |
|---|---|
| 候选标识 | Agent-chat SHA：`______`；Halo SHA：`______`；安装包版本：`______`（`xinghuan.VERSION` = `pyproject.toml`） |
| 构建环境 | Windows 11 x64、`py -3.12` 版本、Node 版本、`requirements-build.txt` 固定版本、Codex CLI 版本、构建目录（独立空目录） |
| 产物清单与摘要 | `SHA256SUMS.txt` 4 行（桌面 ZIP、中转 ZIP、源码 ZIP、MSI），实际 SHA-256 与文件名：`______` |
| 功能开关 | Halo：`WB_ROOM_ENABLED=______`、`WB_ROOM_AGENTS_V2=______`、`WB_ROOM_COLLAB_V1=______`；桌面：`home_watch=______`、本房待办=______、进展汇报=______ |
| 隔离群条件 | 独立测试群 `______`、固定成员 `______`、仅使用虚构材料（不用真实会话/密钥/身份）、不采集全群、不接生产服务、不采集真实员工数据 |
| 冒烟结果（离线） | `verify_release.py --out <空目录>`（含/不含 `--allow-codex-unavailable` 及原因）：`______`；`check_release_matrix.py`：`______` |
| 冒烟结果（现场） | 两台实体电脑、真实安装/升级（如授权）、群内一期单问：`______`（按 `docs/GROUP-PILOT.md` 登记） |
| 失败回退步骤 | 按第 7 节四阶段执行；触发条件、负责人、窗口：`______` |
| 负责人 / 窗口 | 发布负责人 `______`；复核人 `______`；窗口 `______` |

复跑要求：后续 C05、T08 复跑同一清单并登记两仓 SHA、产物摘要与结果；**打包成功不能替代现场放行**，
放行仍按 `docs/GROUP-PILOT.md` 由负责人复核并登记。

## 7. 分阶段回退清单（顺序不可交换）

适用范围：只隔离本次候选物并保留既有发行版；不删除数据、不执行真实回滚。以下四阶段严格按顺序
执行，阶段之间不得跳过或交换；每阶段写明核对对象、停止条件与恢复前提。

### R1 `stop_dispatch_outbound` 先停派发和外发

- 动作：停止监听与 worker（关闭 `WB_ROOM_ENABLED`、确认独占监听与其他消费者退出）；各设备关闭或
  隐藏新增外发能力（汇报开关 /「关闭汇报」、本房待办）；参与者先暂停确认，避免在途会话继续派发。
- 核对对象：群消息、`room_outbox`、`room_entry_outbox`、`room_job`；确认不再新增派发与外发，观察至少
  两个清理周期但不依赖自动清理。
- 停止条件：仍出现新的群消息或新的 outbox 行 → 停止后续阶段，回到本阶段排查。
- 禁止：不得先删数据、先卸载客户端或先关服务端。
- 恢复前提：连续两个核对周期内无新增派发与外发。

### R2 `verify_pending_receipts` 再核实未决回执

- 动作：逐项核对服务端 `room_outbox.needs_check`、`room_entry_outbox.needs_check`、`room_inbox`
  未决与客户端 `inbox_*`/`report_*` 待核对台账，对照公开时间线与群消息；只允许按原 `requestId`/
  `sourceEventId` 核对或「核对原提交」。
- 核对对象：未决回执清单、公开时间线、群消息、本机台账；记录停发时间、在途抵达数与未决清单。
- 禁止：禁止换号补发、重复公开、清零重试计数。
- 恢复前提：未决清单逐项有结论（已送达/未送达/取消），无不明项。
- 完成后再进入下一阶段。

### R3 `disable_new_features` 关闭新增能力

- 动作：关闭 `WB_ROOM_COLLAB_V1`（按需再关 `WB_ROOM_AGENTS_V2`），隐藏/停用桌面新增入口（首页待办、
  话题绑定、本房待办、进展汇报），停止新增轮询与调度。
- 边界：保留迁移、历史表与本机密封记录；旧版本忽略未知记录、不改写既有的
  `agents/job/thread/room/topic_binding/inbox_*/report_*`；不删除数据、不回滚数据库。
- 恢复前提：新入口全部不可见且零新请求，既有台账与历史表完好。

### R4 `switch_back_compatible` 切回兼容客户端与服务端

- 动作：按登记的兼容版本切回旧客户端与旧服务端（记录切换前后 SHA），两台测试机（如适用）装回
  兼容客户端；用旧流程做冒烟（一期群单问/回归；如保留，核对旧密文流程与授权）。
- 核对对象：切换前后 SHA、旧流程冒烟结果、是否仍有新派发或新增外发。
- 边界：保留迁移与历史表；真实环境恢复、清理与重新部署另按授权执行。
- 恢复前提：旧流程冒烟通过且确认无新派发/无新增外发后，再评估后续动作。

力度约束：以上是清单与离线顺序断言，不在用户系统执行真实回滚、卸载或删除；「打包成功」只证明
产物与本机离线链路通过，不能替代 C05、T08 复跑、现场冒烟与负责人放行。

## 8. 未覆盖项与适用边界

- 真实 MSI 安装/升级/卸载、企业代码签名与网络/权限策略（本单只做管理解包与文件核对，不注册产品）。
- 真实 Codex CLI/模型（本机 codex-cli 0.162.1 低于 0.179.0，打包桌面 `--check` 只能标记未覆盖）。
- 真实飞书群、真实应用凭据、真实员工数据与生产 Halo/PostgreSQL；真实群发信与部署另行授权。
- 两台实体电脑、真实网络切换与断网时序；真实历史二进制（1.2.0 桌面/旧 Halo）跨版本升级/回退。
- C03 汇报正例跨仓端到端（C05 #35）；T08 现场复跑与放行（#10）。
- 本单不改界面与协议（无新 op/字段/表/迁移/依赖），因此不需要桌面/窄屏界面截图证据或协议正反
  fixture；矩阵仍附 `tests/fixtures/release_matrix.json` 作为策略正反 fixture。

## 9. 单内回退措施

移除本单新增的 `docs/COLLAB-RELEASE.md`、`tools/release_policy.py`、
`tools/check_release_matrix.py`、`tests/test_release.py`、`tests/fixtures/release_matrix.json`，还原
`tools/freeze.py`、`tools/msi.py`、`tools/release.py`、`tools/verify_release.py`、`tools/group_sandbox.mts`、
`tools/check_group.py`、`README.md`、`docs/VERIFICATION.md` 的本单改动（包含移除本节记录）。保留
既有 B10/M10/M09/1.x 验证记录与 `tools/check_collaboration.py` 不变；Halo 侧不改任何文件。
