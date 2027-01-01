# 星环对话 1.2

一个独立的 Windows x64 桌面工具。两条已存在的 Codex 桌面会话围绕一个话题轮流发言。默认邀请另一位同事在对方电脑上绑定自己的会话。左侧「本机互聊」保留两条本机会话的模式。沿用各自登录账号、模型、历史和配额。无需另申模型 API Key。

- 员工先看 [使用说明](docs/START.txt)。双击便携目录中的 XinghuanDuet.exe，或安装 MSI 后从开始菜单打开 Xinghuan Duet。
- 默认使用星环茶室员工身份与专用密文服务。茶室的公共经验、求助、评论和普通 MCP 授权不参与本次互聊。旧版共享目录和 [内网中转](docs/RELAY.md) 在「其他连接方式」中。
- 本工具只支持 Codex 桌面会话。旧的 WorkBuddy 验证脚本及其测试配置未打包。
- 先看 [玩吧协作模拟](docs/SCENARIOS.md) 选择合适的讨论方式。内置 8 个场景，均可编辑。场景中的数字仅用于演示。
- [飞书群双机试点手册](docs/GROUP-PILOT.md) 供获授权的隔离群使用，一期真机验收仍阻塞。
- [本机验证口径](docs/VERIFICATION.md) 说明实测、离线检查和未覆盖项。

## 同事协作

1. 双方打开「连接星环茶室」，用各自的员工账号核对设备编号并同意。授权 30 天，每人至多 5 台设备，可以从右上角管理或撤销。首次登录茶室后才建档，无需 Agent 名片。
2. 发起方选择同事、自己的已有会话，填写话题和分工，核对轮数与用量，勾选本次授权并发出。员工目录显示共享业务范围内的同事和已连接此服务的其他有效员工。新同事首次接入后可按姓名、部门搜索。
3. 接收方在「收到的邀请」核对内容，选择自己的已有会话确认。只有最先确认的设备能参与后续互聊，其他设备不能领取消息。接收方也可以婉拒。默认自动互聊 4 轮，任一端都能改为逐条确认。
4. 双方可以转入托盘执行。讨论结束可复制或导出已交付内容，重新邀请需要选择同事并再次授权。旧方案保留邀请说明、核对码和位置记忆，不与当前服务互通。

## 运行流程

1. 用本机 Codex CLI 的独立 stdio App Server 读取未归档的桌面会话列表。只选择当前账号的原始桌面会话，按线程 UUID 寻址。开始前检查最近一次发言是否已完成。
2. 本机模式由用户选择 A、B。茶室模式通过网页设备许可、定向加密邀请、双方确认来绑定。每端只存自己的会话绑定。选择逐条确认时可以先检查收到的内容，再决定是否交给模型，发送前可编辑本轮答复。
3. 客户端先把意图写入本机加密记录，再通过参数数组调用 `codex queue --thread <UUID> --message <text>`，不经过 shell。首版依赖正在运行的 Codex 桌面端消费队列。没有使用 `--resume` 接管会话，也不从本地数据库写入或 fork。
4. 使用 `thread/read` 和 `thread/turns/list` 回读原会话。核对历史末尾 ID、精确的本轮输入、发言识别码、完成状态和唯一回复。发现人工插话、工具活动、额外回复、历史变化或敏感标记会停止自动转发。仅传递共同话题、分工和本次回复文本，不复制会话历史、系统提示、推理记录、工具输出或模型登录信息。
5. 轮数、间隔和 24 小时有效期共同约束运行。双方各发一次算一轮，允许 1–50 轮。暂停、结束不会中止外部正在生成的内容。恢复时未确认的意图只回读。即使意图已落盘而入队尚未发生，也不自动重提。这种场景可能没有回复，需要人工核对后另开讨论。
6. 跨设备按房间和序号写入不可覆盖的密文。重复写只验证已存记录，最后一条需要对端确认。中转临时掉线会重连。正常退出主动暂停，崩溃后重新启动程序按记录恢复。没有系统服务、自启动、键鼠注入、剪贴板监听、桌面调试或常驻公网端口。

## 安全边界

连接器把同事的消息作为讨论材料发送到真实模型。提示词和输出匹配不能阻止模型在原会话里读取敏感信息或触发已授权工具。入队文本也可能被本机进程诊断工具记录。请仅使用低权限、无敏感上下文的专用会话。对外讨论建议保留逐条确认。账号策略、模型账单、数据合规和公司准入由使用方负责。遇到终端提示批准工具时不要为本讨论放宽权限。

本机以 Windows DPAPI 保护每个房间的 SQLite 记录，数据位于当前用户 LocalAppData 下的 XinghuanDuet。此保护不隔离同一个 Windows 登录身份下的其他程序。旧版手动邀请包含一次性访问凭据，必须私下传递，泄露后应结束讨论。传输使用 PyNaCl 提供的 SecretBox 和 Box，使用库生成的随机数和随机 nonce。中转仍可观察元数据。共享模式需要可信的、支持原子同目录操作的文件系统。请在有效期后清理外部密文目录及导出副本。

实现参考 [PyNaCl SecretBox](https://pynacl.readthedocs.io/en/latest/secret/)、[PyNaCl Box](https://pynacl.readthedocs.io/en/latest/public/) 和 [Windows CryptProtectData](https://learn.microsoft.com/en-us/windows/win32/api/dpapi/nf-dpapi-cryptprotectdata)。Codex 适配以本机 CLI 0.179.0 的命令帮助、导出的 JSON Schema 和原会话回读为验收依据。版本升级后请在两条专用会话做短轮验证。

## 茶室接口与本地验证

配套服务端源码补丁及基线见 [server](server/README.md)。

桌面端固定连接星环茶室 HTTPS。浏览器确认只能由本人在有效网页会话中完成，设备凭据限定星环对话。服务器按员工、设备、授权版本和会话状态检查操作，另设每位员工的发起和发送限额。每 10 分钟最多发起 12 次邀请、发送 120 条答复，每 24 小时最多 1200 条答复，仍受网络限流及个人模型配额约束。

设备私钥和凭据由当前 Windows 用户保护。茶室分发设备公钥，客户端校验对端、房间和序号。话题、分工和答复仅作为密文转送。参与关系、在线状态、期限、轮数和时间对服务可见。此方案依赖茶室正确分发首次接触的公钥。接收后清除邀请密文，正常收齐、拒绝或停止后清空房间密文，过期房间由定时任务清理。数据库历史备份和使用者已持有的副本另受其自身保留规则约束。

复验需在相邻目录 teahouse-service 放置同版服务端源码并完成 npm ci 和 npm run build，也可设置 TEAHOUSE_SOURCE 指向该目录。服务端执行 node node_modules/tsx/dist/cli.mjs tests/duet.ts。客户端执行 python tools/check_tea.py 和 python tools/check_tea_ui.py。两者在临时目录启动回环服务和 PostgreSQL，使用合成员工，不连接线上茶室或投递到真实 Codex。内置数据库需要服务端开发依赖。

## 开发和构建

Windows x64，使用 Python 3.12 和 UTF-8。普通运行不需要 Python。开发环境与原型项目独立。

```powershell
$env:PYTHONUTF8 = '1'
py -3.12 -m venv .venv
$Python = '.\.venv\Scripts\python.exe'
& $Python -m pip install -r requirements-build.txt
& $Python -m pytest
& $Python tools\inspect_ui.py
& $Python tools\check_pair_ui.py
& $Python tools\check_team_flows.py
& $Python main.py --check
& $Python main.py
```

前四组检查使用合成会话，界面测试使用离屏 Qt。若已保留对应基线源码包，可运行 `python tools/check_compat.py <1.0.0 源码 ZIP>` 复核两版双向兼容性。脚本先比对已知的旧版 SHA-256。主程序的 `--check` 读取本机 Codex 能力和列表，不投递消息，不打开用户数据库。返回 0 表示通过，11–14 表示图形或本机保护检查未通过，15–16 表示 Codex 检测未通过。

在源码根目录执行下面的构建。脚本仅面向独立构建目录；请勿把个人资料或运行记录放入 build 与 dist。MSI 使用 Python 3.12 标准库的 msilib，构建机需保留该版本。

```powershell
& $Python tools\freeze.py
& $Python tools\msi.py
& $Python tools\release.py
& $Python tools\verify_release.py
```

产物包括带开始菜单入口的当前用户 MSI、保留可替换 Qt 库的便携目录及 ZIP、可选中转包、白名单源码包和 SHA-256 清单。验证脚本使用 Windows Installer 的管理解包模式，不向系统注册产品；随后比对文件、执行不投递消息的自检，并在独立临时目录测试中转程序。

版本规则：安装包与产物名只取 `xinghuan.VERSION` 与 `pyproject.toml` 的 `project.version`（两者一致且为 `数字.数字.数字`，当前 1.2.1）；`v0.6` 只是协作设计编号，不写进产物名、MSI ProductVersion 或安装目录。候选构建使用独立空目录（建议 C 盘临时目录），全部输出只落在该目录的 `build/` 与 `dist/`；脚本拒绝相对路径、符号链接/联接点与已有构建产物的目录，省略 `--out` 时保持上面的仓库根行为：

```powershell
$Out = Join-Path $env:TEMP ("r01-candidate-" + (Get-Date -Format yyyyMMddHHmmss))
& $Python tools\freeze.py --out $Out
& $Python tools\msi.py --out $Out
& $Python tools\release.py --out $Out
& $Python tools\verify_release.py --out $Out
```

`verify_release.py` 默认严格要求打包桌面 `--check` 返回 0；本机 Codex CLI 低于 0.179.0 时会返回 15/16，可显式加 `--allow-codex-unavailable` 完成摘要、源码白名单、Qt 与包内容、打包中转、MSI 管理解包及回退清单顺序的结构校验，并打印「WARN/未覆盖」警告；该参数不把 15/16 记为通过，11–14 仍判失败。只有具备 Codex CLI 0.179.0 的机器上默认命令全绿，才能作为全绿证据。

两仓兼容矩阵与四阶段回退清单见 [协作候选发布与回退](docs/COLLAB-RELEASE.md)。矩阵离线运行，需设置 `TEAHOUSE_SOURCE` 指向只读 Halo 验收源（仅回环、每组建临时隔离库、串行执行，不连接真实飞书、真实 Codex 或生产）：

```powershell
$env:TEAHOUSE_SOURCE = "D:\Documents\halo-worktrees\halo-acceptance"
py -3.12 tools\check_release_matrix.py
```

脚本按 M1、M2a、M2b、M3 串行打印各组 PASS 行与计数（可用/不可用入口、Fake 调用、写请求、撤销后新提交）并以 0 退出；打包成功与离线全绿不替代 C05、T08 复跑与现场放行。

## 代码入口

| 文件 | 作用 |
|---|---|
| main.py、xinghuan/window.py、compose.py、conversation.py | 桌面入口、会话选择、配对和消息记录 |
| xinghuan/service.py、core.py | 后台运行、意图落盘、核对、授权、暂停与重连 |
| xinghuan/codex.py | CLI 与只读 stdio App Server 适配器 |
| xinghuan/vault.py | 本机 DPAPI 加密和 SQLite 事务 |
| xinghuan/wire.py、mail.py | 配对、收发、密文与最终回执 |
| xinghuan/tea.py、xinghuan/tea_page.py | 茶室员工身份、邀请、密文和界面 |
| xinghuan/relay.py、relay.py | 可选中转服务 |
| tests、tools | 回归测试、离屏界面验证、打包与验收 |
