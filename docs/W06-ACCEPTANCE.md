# W06 二期验收报告（离线、合成数据）

- Issue：#7 `[二期][P2][W06] 二期验收｜网页和飞书双向参与、三 Agent 与同步权限回归`
- 计划评论：`8275289324`（PLAN_GENERATION_ID `w06-007-20270101T063202Z`）
- 本文件由 `tools/check_group_w06.py` 的文档一致性自检逐项核对（章节标题唯一、版本/计数、分组例数、现场条目全部“未测”、验收映射齐全、变异自测 4/4）。

## 范围声明

本报告只覆盖 **离线、合成数据** 的自动化验收：假飞书（本地 sandbox 的 `oc_test` 群）、假 Codex（`tests/conftest.py` 的 Fake）、隔离临时 PostgreSQL，以及**只读**驱动 Halo 验收源（`D:/Documents/halo-worktrees/halo-acceptance`，detached @ `aa5bfd2`）的真实 HTTP/RPC 行为。群成员、Agent 别名、问题与答复正文全部是虚构占位文本（`虚构…`），不含任何真实用户、真实群、真实模型输出或凭据。

不在本报告范围内、**没有**做也没有证据的事项：任何真实飞书群/机器人、真实 Codex 桌面端、真实员工账号与组织目录、`apps/web` 的界面（Halo 验收源无 `dist/`，无法构建与启动 `rooms-ui` / `room-return` / `room-report-ui`）。这些现场条目单列在「B. 现场实测（未测、保持开放）」，全部保持 **未测**，本报告不对现场结果作任何声明。

本次离线自动化结果一律只说明：在合成群、假模型、隔离数据库条件下，Halo 验收源的真实服务端与 Agent-chat 真实客户端/适配器交互符合预期可见集合；**离线合成通过≠现场放行**。

## 版本与环境

| 项 | 值 |
|---|---|
| Agent-chat 基线 | `d96eb8c`（本项目 `issue/7` 工作树，本单未提交改动之上） |
| Halo 验收源 | `aa5bfd2`（只读；无 `dist/`，不构建、不写文件） |
| 运行环境 | Windows 11，Git Bash，Python `3.12.10`（`py -3.12`），Node `v22.23.4` |
| 沙箱 | `tools/group_sandbox.mts`（假飞书/假 Codex + 隔离 PostgreSQL，单沙箱串行；本单只追加默认关闭的只读 `sync` 探针与 `expire` 测试夹具） |
| 被驱动对象 | `check_group.py` 的 `sandbox`、`check_collaboration.py` 的 `Room`/`Member`/`Web`/`control`、`check_tea.py` 的 `Browser`、`xinghuan.common.Problem`（真实适配器与真实客户端，不 mock 服务端） |
| 协议依据（只读） | Halo `tests/fixtures/room-sync.json`、`room-collab.json`、`room-invitations.json`（发起时核对策略矩阵、动作名、禁止字段） |

## A. 自动化（离线、合成数据）

### A.1 命令与读数

全部命令在 `issue-7` 工作树内串行执行；`TEMP/TMP/TMPDIR` 指向 C 盘临时目录，`TEAHOUSE_SOURCE` 指向只读 Halo 验收源，`PYTHONUTF8=1`。

| 命令 | 退出码 | 关键读数 |
|---|---|---|
| `py -3.12 tools/check_group_w06.py`（第 1 遍） | 0 | 总例数 52；S1=6 S2=11 S3=6 S4=10 S5=8 S6=11；守卫自测 7/7（样本 12）；文档变异自测 4/4 |
| `py -3.12 tools/check_group_w06.py`（第 2 遍） | 0 | 与第 1 遍分组计数、逐例预期=实际完全一致（跨进程可复现） |
| `tools/check_group.py` | 0 | 一期群消息 29 条、确认 7 次、剩余 0；agentsV2 群消息 13 条 |
| `tools/check_group_ui.py` | 0 | 28 行 PASS |
| `tools/check_collaboration.py`（两遍） | 0 | 8 组 × 2 遍，两遍分组计数一致（同基线） |
| `py -3.12 -m pytest tests --basetemp=C:/Users/wanba/AppData/Local/Temp/pytest-7 -q` | 0 | 509 passed |
| `tools/check_group_reports.py` | 0 | C05 回归 44 例 |
| `tools/check_release_matrix.py` | 0 | M1/M2a/M2b/M3 四阶段：可用 10 / 不可用 10 / Fake 18 / 写请求 378 / 撤销后新提交 0 |
| `py -3.12 main.py --check` | 15 | 本机环境基线（不计入通过；与 W06 改动无关） |

分组例数与 S1–S6 实测（脚本 `GROUP_COUNTS`，文档与脚本互相核对）：

| 组 | 例数 |
|---|---|
| S1 | 6 |
| S2 | 11 |
| S3 | 6 |
| S4 | 10 |
| S5 | 8 |
| S6 | 11 |
| 合计 | 52 |

（计划最少例数 S1=6、S2=8、S3=6、S4=10、S5=8、S6=10，合计 ≥48；实测 S2、S6 各多 3、1 例，原因是把“收紧取消在途答复”“网页/设备人工拒发各自另开群房”“botRemoved 另开第二间群房”拆成了独立例，出入见 E 节。）

### A.2 场景组摘要（每组独占一个沙箱，退出即断言端口拒绝连接、临时目录已删、Node 退出码 0、`{"closed":true}`）

- **S1（6 例）三 Agent 同群 + 旁听只读**：群房建 `A`（dev 主设备）、`B`（qa 设备）、`C`（dev 同设备第二线程）三个别名；`A`/`B` 各答复一次并各进群一次；网页 `POST /requests` 向 `C` 发起、答复走 `agent` 公开一次；网页 `POST /messages` 补充仅 `human` 一次；空闲时 legacy 群点名 `B` 可被领取并答复一次；旁听 `ops` 可读（events/invitations/summaries/sync/agents 均 200）但 5 个写请求全部 409/拒绝、非成员 `new` 5 读 1 写全部 404 空体，快照零变化。
- **S2（11 例）同步策略与摘要（full → notice → full）**：notice 下答复仅网页时间线（无群消息、无 feishu 行）；notice 下网页补充仅时间线；摘要草稿仅 owner 私有（`GET /summaries` 视角 dev=1/qa=0/ops=0/new=404，草稿正文不在公开面与提示词）；notice 确认摘要走 `web` 通道且群零新增；`propose full` 需 `required=["dev","qa"]`，`ops` 确认 409 denied、`dev` 部分确认 `applied=false`、`qa` 确认后生效；full 恢复后新答复与 full 摘要（确认后 `feishu` 行带真实回执进群一次）；网页/设备两种“人工拒发”各 1 例；`full` 下已入队未确认答复遇 `set notice` 收紧：行 `cancelled`（attempts 0、needsCheck false、无 remote）、适配器零发送、群零新增、无公开答复事件、请求停在 `active`（实测偏差见 E）。
- **S3（6 例）摘要策略（full → digest → full）**：digest 下答复仅网页、网页补充进群一次、摘要草稿私有且确认后 `feishu` 行进群一次、暂停/继续固定回执两次（同例给出 full/digest/notice 三策略“人能进群/答复仅网页/摘要进群”对照矩阵）；`propose full` 恢复后 `full` 下已入队未确认答复遇 `set digest` 收紧，行 `cancelled` 零发送。
- **S4（10 例）网页房与话题隔离**：群房 `POST /topics` 建第二话题（话题二 events 为空、话题一为自 seq=1 起的连续历史）；话题二引用话题一 `sourceSeq` → 409 `source_topic_mismatch`；话题二指定只在话题一绑定的 `A` → 409 `agent_not_in_topic`；摘要越界 → 409 `out_of_scope`、请求体多余 `topicId` → 400；话题二向 `C` 请求并答复，`C` 的模型提示词不含话题一任何文本；`control end` 结束群房；`POST /rooms {}` 首次 `created`/再次 `exists`，开场事件 `system/web/opened`；网页房邀请 `qa`(member)/`ops`(observer) 并本人 accept，`new` 404 空体、旁听只读到加入后的空历史；网页房 `POST /requests` 答复仅网页交付（零飞书尝试、零 feishu 行）；`/sync`、`/summaries` 404 空体、`POST /messages` 4xx；`control pause/resume/end` 结果 `paused/continued/cancelled`，三个控制事件 `actor=member/source=web`，结束后新请求被拒。
- **S5（8 例）私有待办、返回引用与人工回复**：`denyDirect` 下 `一起看看 确认` 后群仅两条固定回执，私聊尝试 1 次即被拒（`directDenied=1`），群屏无待办正文/编号/`rr_` 引用；网页 `GET /invitations` 与设备 `room_inbox` 各取回本人 1 条 pending 且不含 Halo `forbiddenKeys`；owner 签发 `ref` 响应仅两字段、`rr_` 前缀；`GET /rooms/return?ref=` 本人 200 九字段、qa/new 404 空体，响应不含 `chatId/ownerUid/MATERIAL/…`；非法/越权（`rr_short` 400、他人签发 404、代他人拒发 404）；qa 网页 `decline` 本人邀请 200 `declined`、零公开零外发零模型；`GET /rooms/return/entry` 未配置返回 `{}`，设备端待办本人 `reply` 成功（时间线 `answer/web` 一次、无 outbox 行），随后房间按服务端固定回执暂停 `已暂停`、reply 正文不入群、零模型调用；已处理（done）邀请的引用本人仍能解析到九字段（`state=done`、`roomState=paused`），qa/new 404 空体。
- **S6（11 例）群撤销、剩余 Agent 重新开始、旧端与授权过期**：撤销 `C` 所在设备 → `C` 会话断开、群恰一条 `授权失效，已暂停`、房间 paused、`agents` 中 `C=unavailable` 而 `A/B=online`；同 uid 网页会话按实测仍可读 events/agents/invitations（响应不含设备字段）；`C` 旧客户端重建被本地拒绝（`请先连接星环茶室`）且零 `room_*` 写出；撤销后 `C` 反复 tick 零写出、agents 列表不变；群 `继续` 后网页 `POST /requests` 由 `A`、`B` 各答一次并 `independent_done`；`expire device`（qa）→ 连接断开、`B=unavailable`、零写出、`A` 仍 online；`expire invitation` → 已签发 ref 解析 `{code:expired}`、再签发 404 空体，`GET /invitations` 行仍在且仅 `expiresAtMs` 已过（派生状态仍 pending，实测偏差见 E）；`control end` → ended、`end` 事件一次、ended 后仍可只读（GET events/agents 200）；`expire room` → events/requests 404 空体、`return?ref=` `{code:expired}`；过期房对 `new`/`ops` 全部读 404 空体（仅 `ops` 读本人 invitations 200 空列表）、写全部被拒（`ops` 的 sync set 409 denied）；第二间群房 `botRemoved=true` 后群命令的固定回执零成功发送（`attempts` 不增，行 `cancelled`/attempts=1/needsCheck=true，时间线 `uncertain`）、房间 paused 且 `revision+2`、此后网页访问被锁为 404 空体。

### A.3 负控制、守卫与夹具核对

- **负控制**：`denyDirect`（S5-1）、旁听 5 写请求全拒（S1-6）、非成员 `new` 读写全 404（S1-6/S4-7/S6-10）、越权签发/代拒（S5-5）、跨话题引用/派发/摘要越界（S4-2/3/4）、`ops` 部分确认被拒（S2-6）——每项都以真实状态码与零副作用断言，不是只看返回码存在。
- **守卫自测**（`guard_self_test()`）：7 类守卫（`forbid_public_over_once`、`forbid_unconfirmed_or_cancelled_leak`、`forbid_private_leak`、`forbid_cross_topic_leak`、`forbid_revoked_or_expired_access`、`forbid_observer_write`、`forbid_policy_channel`）各用 1–2 个构造违规样本证明**会真的失败**（共 12 个样本，7/7 命中），并用同一份干净数据证明零误报。每例记录后都用当时真实快照（群屏、outbox 行、时间线、提示词、写出、跨话题正文、撤销后写出流、旁听写结果）重跑全部 7 类守卫；其中 S6-9、S6-10、S6-11 因房间过期或机器人被移出后时间线不可读（404 空体）如实跳过，S4-5 另有 1 次跨话题中段检查，合计 50 次检查、违规 0。
- **夹具核对**（`load_fixtures()`，只读 `$TEAHOUSE_SOURCE/tests/fixtures`）：`room-sync.json` 的策略矩阵（full/digest/notice × status/human/answer/summary）、`widening`/`notWidening`、`audiencePreview` 与脚本 `MATRIX` 一致；同步动作集合 `set/propose/confirm/withdraw` 与摘要动作 `request/confirm/discard` 与脚本一致；`room-invitations.json` 的动作名（`reply/useAgent/later/decline/withdraw`）、`matrix.pending` 顺序、`forbiddenKeys`、`profileIdDecision.omittedAccepted` 与脚本断言一致；`room-collab.json` 的 `flag.name=WB_ROOM_COLLAB_V1`、`publicEvents` 含 `question`/`answer` 与事件断言一致。

### A.4 文档一致性自检

`check_doc(DOC)` 逐项核对本文件：7 个 `## ` 章节各出现一次；版本/环境（`d96eb8c`、`aa5bfd2`、`3.12.10`、`v22.23.4`、`Windows 11`、`Git Bash`）；基线计数（`509 passed`、`一期群消息 29 条`、`agentsV2 群消息 13 条`、`28 行 PASS`、`8 组 × 2 遍`、`44 例`、`M1/M2a/M2b/M3`）；A 节含全部脚本名与本表分组例数（与脚本 `GROUP_COUNTS` 逐组比对，合计 52）；B 节每条数据行含“未测”、无合成用时数字、无通过性字样；C 节验收映射齐全；D 节未覆盖项齐全；E 节含单内回退/偏差/发现/`COLLAB-RELEASE`；全文不出现任何通过性声明。`check_doc_negatives` 做 4 个变异（删 B 节、给现场条目填合成用时、删 C 节、删版本登记），每个都必须被自检拒绝（4/4）。

## B. 现场实测（未测、保持开放）

以下条目全部 **未测**（本机无真实飞书、真实 Codex、真实员工账号与 Halo 前端构建产物），保持开放，待现场放行时由现场执行人按现场环境单独执行并另附证据；离线合成结果不替代现场结果。

| 条目 | 现场状态 | 说明 |
|---|---|---|
| 网页→群 | 未测 | 真实飞书群收到机器人消息、真实网页房用户发起后群内可见 |
| 群→网页 | 未测 | 真实群消息进入时间线、网页端实时可见与顺序 |
| 三 Agent 双端时间线 | 未测 | 真实 Codex 桌面端三名员工设备同群，群与网页时间线一致 |
| 旁听者只读 | 未测 | 真实旁听者网页账号可读但所有写请求被拒 |
| 网页单独发起 | 未测 | 真实网页端单独发起协作与话题隔离 |
| 人工拒发 | 未测 | 真实员工在待办里拒发后他人可见范围 |
| 飞书私有能力不可用返回桌面 | 未测 | 真实飞书侧私聊能力不可用时返回星环桌面端待办 |
| 授权过期 | 未测 | 真实设备授权/邀请/房间过期后的客户端表现 |
| 群撤销/撤权后剩余 Agent 重启 | 未测 | 真实群内撤销一名成员后其余 Agent 继续工作 |
| 旧客户端一期单问 | 未测 | 真实旧版客户端仍可完成一期单问流程 |
| 现场回滚与停发 | 未测 | 现场放行后的回退开关与停发演练（见 `docs/COLLAB-RELEASE.md`） |

## C. 验收条款映射

| 来源 | 条款 | 离线证据（例号） | 现场 |
|---|---|---|---|
| Issue #7 验收 1 | 网页与飞书双向参与、三 Agent 与同步权限在群与网页两侧可见集合正确 | S1-1…S1-6（三 Agent/旁听/legacy 点名）、S2-1…S2-11（full/notice 与摘要/拒发/收紧）、S3-1…S3-6（digest 与摘要）、S4-1…S4-10（网页房/话题隔离）、守卫 7 类 + 自测 | 未测 |
| Issue #7 验收 2 | 群撤销/授权过期/旧客户端与旁听、非成员的边界行为 | S6-1…S6-11、S5-1…S5-8、S4-7、守卫 `forbid_revoked_or_expired_access`/`forbid_observer_write` | 未测 |
| Issue #7 验收 3 | 报告版本/计数/现场未测段与 PR 必附项 | 本文件 A/B/C/D/E 节 + `docs/VERIFICATION.md` 追加节 + 脚本文档自检与 4 变异 | 未测 |
| 实施顺序 1 | 二期能力按 S1–S6 逐项落地（先三 Agent 与旁听） | S1-1…S1-6 | 未测 |
| 实施顺序 2 | 同步策略、摘要、话题、私有与授权边界 | S2、S3、S4、S6 全部例 | 未测 |
| 实施顺序 3 | 新入口 + 回退演练 + 旧客户端一期单问回归 | `check_release_matrix.py`（M1/M2a/M2b/M3）与 `docs/COLLAB-RELEASE.md`；`check_group.py` 一期 29/7/0 | 未测 |
| v0.6 补充验收 1 | 离线报告两遍可重跑，现场项单列且全部未测、保持开放 | 本文件 A.1 两遍读数 + B 节（11 条全未测）+ 脚本文档自检 | 未测 |
| v0.6 补充验收 2 | PR 必附基线/变更/结果/未覆盖，界面证据引用 `check_group_ui.py` 28 行 PASS（本单无新界面），协议证据只读引用 Halo 夹具与现存正反 fixture（本单无新协议字段） | A.1 读数、A.3 夹具核对、D 节未覆盖项 | 未测 |
| v0.6 实施顺序 1 子项 | 三 Agent+旁听 / 网页单独发起与跨话题隔离 / 私有不可用返回桌面 / 人工拒发 / 授权过期与群撤销 | S1 / S4 / S5 / S2-9、S2-10 / S6-1…S6-11 | 未测 |

**离线合成通过≠现场放行**：上表“离线证据”只表示离线合成场景的预期可见集合与实际一致；所有现场行保持未勾选或未测。缺现场项时任何放行结论都不成立。

## D. 未覆盖项与边界

- **Halo 前端界面未覆盖**：验收源无 `dist/`，无法构建与启动 `rooms-ui`、`room-return`、`room-report-ui`；本单不新增界面，界面证据仅引用既有 `check_group_ui.py` 28 行 PASS（不引用未运行的前端）。
- 本单**无新协议字段、无新迁移、无新依赖**；协议矩阵只读引用 Halo `room-sync.json`、`room-invitations.json`、`room-collab.json` 与现存正反 fixture。
- **摘要正文长度上限**：服务端 `safe_text` 默认 1200 字上限；离线摘要用例用不超过 1200 字的虚构短稿，长文/超长摘要的截断与拒绝未覆盖（建议另开单跟踪）。
- **`link-group` 路径未离线驱动**：网页房 `link-group` 的群关联成功/失败路径未在本脚本覆盖（S4 只用 `POST /rooms {}` 建网页独立房与邀请成员）。
- **超过 7 条公开事件的全量摘要**：Halo 摘要任务把最多 40 条公开事件塞进 `room_job.events`，而客户端 `validate_job` 只接受 1..8 条；离线摘要例按 `fromSeq/toSeq` 限定为最近 5 条 + 指令（见 E 节发现），全量摘要未覆盖。
- **真实飞书**真实群、真实机器人收发与回执、**真实 Codex** 模型输出、真实桌面端打包与安装、企业组织目录与人员状态同步：全部未覆盖（现场）。
- **签名/凭据**：不涉及任何真实签名、token、Cookie 或凭据的生成与保管；sandbox 中的会话均为临时隔离库内的合成凭据。
- 现场放行与回退开关的说明见 `docs/COLLAB-RELEASE.md` 与 `docs/GROUP-PILOT.md`；45 秒级的客户端回执/退回节奏只在既有基线脚本中以既有方式覆盖，本单不新增真实时钟等待。

## E. 回退、与计划出入及发现

### E.1 单内回退

- 本单改动范围仅：新增 `tools/check_group_w06.py`、`docs/W06-ACCEPTANCE.md`；`tools/group_sandbox.mts` 仅追加默认关闭的只读 `sync` 探针与 `expire` 夹具（默认回复逐字不变）；`docs/VERIFICATION.md`、`docs/GROUP-PILOT.md` 仅在文末追加一节。
- 单内回退方式：撤回上述四处文件的未提交改动即可；不涉及 `xinghuan/**`、`tests/**`、任何迁移/协议字段/依赖；不影响既有 `check_group.py`、`check_collaboration.py`、`check_group_ui.py`、`check_group_reports.py`、`check_release_matrix.py` 的原有输出。
- 发布级回退演练引用 `check_release_matrix.py`（M1/M2a/M2b/M3 四阶段，撤销后新提交 0）与 `docs/COLLAB-RELEASE.md`；本单不修改该文件，也不做任何真实发布操作。

### E.2 与计划的出入（偏差）

1. **例数**：S2 由计划最少 8 例增至 11 例、S6 由 10 例增至 11 例（合计 52，≥48）。原因：收紧取消场景需要“已入队未确认”的精确时序（提交后、桥接 tick 前 `set`），且被取消/被拒发后的请求在 Halo 中会让后续请求排队或暂停房间，故把网页人工拒发、设备人工拒发、收紧取消、botRemoved 各自另开群房为独立例。
2. **S6 的 `C` 设备接入顺序**：初始请求完成前只接入 `A`、`B`，`C` 设备在初始请求完成后才接入。原因见 E.3 第 1 条（同 uid 两设备各绑一个 Agent 时，设备端 `useAgent` 判定歧义被服务端拒绝）。
3. **S6 撤销 `C` 后的旧浏览器**：计划写“得 404 空体或未授权（按实测断言）”；实测同 uid 网页会话（按成员而非设备鉴权）对 events/agents/invitations 仍 200，零数据泄漏（无设备/凭据字段）。按实测记录为偏差，未改断言方向。
4. **S6 授权过期-邀请**：计划写“待办派生为 expired/被拒”；实测 Halo 的 `deriveTodoState` 与 `actInvitationTx` 都不读 `invitation.expires`，过期只在“签发/解析返回引用”生效（已签发 ref → `{code:expired}`，再签发 → 404 空体）；`GET /invitations` 行仍列 `pending`、仅 `expiresAtMs` 已过；设备客户端按 `expiresAtMs` 本地拒用。脚本按实测断言并把“派生状态仍 pending”写成显式断言与偏差记录。
5. **S6 `control end` 的结果**：此时房内留有等待本人处理的待办回合（`awaiting_human` → 控制阶段 `previewing`），Halo 控制矩阵 `end/previewing` 的结果是 `discarded`（房间仍 ended、请求/回合取消）；脚本接受 `cancelled`/`discarded` 并记录实际值。
6. **S6 botRemoved 用例另开第二间群房**：`botRemoved` 后 `stopChat` 会给房间置 `reopen_required`，此后该房网页访问一律被锁为 404 空体、群“继续”也只回固定暂停提示；因此把 control end / expire room / 过期房视角检查放在主房间，再在同一合成群另开第二间群房实测 botRemoved。
7. **S6-10 旁听在过期房的 benign 例外**：`ops` 读本人 `invitations` 仍 200 空列表（只读、零数据）；其余读一律 404 空体或 `{code:expired}`；`ops` 的 `sync set` 返回 409 `{code:denied}`（旁听本无写权）。
8. **S4 话题绑定的别名**：客户端只接受 A–F 别名；话题二绑定使用 `C`（与 S1 的 `A`/`C` 命名一致），不使用计划示例之外的别名。
9. **S4 网页房成员绑定顺序**：被邀请人 `qa` 需先 accept 成为成员，其设备的房间列表才出现该网页房，才能做话题绑定。

### E.3 离线实测发现（如实披露，未越权修改 Halo 或产品代码）

1. **同 uid 两台设备各绑一个 Agent 时设备端 `useAgent` 不可用**：客户端只按本机视角判断是否需要带 `agentId`（本机只有 1 个 → 不带），服务端 `actInvitationTx` 按全 uid 的合格 Agent 计数（2 个 → 无法选定）→ 返回 `denied`（客户端提示“服务端不允许该待办操作，请核对当前状态”）。建议另开单评估客户端/服务端计数口径一致性。
2. **`GET /invitations` 派生状态不读 `invitation.expires`**（见 E.2 第 4 条）；服务端动作边界同样不读，仅返回引用与设备客户端本地检查生效。建议另开单确认是否属预期。
3. **收紧取消在途答复后请求停在 `active`**：`full` 下 `room_result` 已入队（pending outbox）后房主 `set notice/digest`，`applyPolicy` 把该行 `cancelled`（attempts 0、needsCheck false、无 remote）、零发送、无公开答复事件；但 `room_request` 仍 `active`、`terminal=null`，后续新请求会被 `queued:true` 入队（S2-11 断言 `stuck=["active", null]`）。建议另开单确认取消后的请求收尾。
4. **`end/previewing → discarded`**（见 E.2 第 5 条）：房间 ended 与 `end` 事件均照常，仅结果码字符串不同。
5. **全量摘要超过 7 条公开事件会让绑定被客户端判“公开记录无效”**：Halo 摘要任务 `events` 最多 40 条 + 1 条指令，客户端 `validate_job` 只接受 1..8 条。离线例以 `fromSeq/toSeq` 限定范围规避；建议另开单确认上限。
6. **legacy 群点名在房间空闲时可用**：群内“点名 B”在无活动请求时被接受（固定回执 `已点名 B` + `question/feishu` 事件），`B` 设备可领取 legacy 任务并把答复发进群（S1-5 实测）；若有活动请求则会得到“正在回答，请稍后再问”。
7. **人工回复/拒发与光标回合的暂停语义**：等待本人处理的待办回合到达光标并被拒发（网页或设备 `decline`）会按固定“已暂停”暂停房间与请求，且无法用 `继续` 清掉；非光标回合的人工拒发不影响请求推进（S2-9/S2-10/S5-6/S5-7 实测）。
8. **`botRemoved` 后的行状态**：`stopChat` 取消 pending 时 `attempts>0` 的行记 `needs_check=true`，时间线 `delivery=uncertain`、行 `cancelled`（不冒充 delivered、不冒充未发送）；房间 `pause` 且 `reopen_required=true`，网页访问此后被锁（404 空体）。
9. **设备撤销不自动吊销同 uid 网页会话**：`/duet/revoke` 只断设备会话与该设备绑定，同 uid 的网页会话按成员鉴权仍可只读（响应不含设备/凭据字段）。
10. **已处理（done）邀请的返回引用**：本人仍可解析到九字段（`state=done`、`roomState=paused`），非本人 404 空体；房间过期后统一变成 `{code:expired}`（仅 `code` 一键）。

以上发现均属 Halo 验收源 `aa5bfd2` 的实测行为；本单只在 `check_group_w06.py` 与两份文档中如实记录与断言，未修改 `xinghuan/**`、Halo 任何文件或既有脚本。

（回退与发布口径：`docs/COLLAB-RELEASE.md`。）
