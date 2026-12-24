# CONTEXT — 多环境管理与通用 IM（v0.33–v0.36）

状态：M0 规格稿 v1（2026-12-23）；M1（v0.34.0）、M2（v0.35.0）、M3（v0.36.0）、M4（v0.37.0）已落地发布。本文件定义领域语言、权威边界、数据红线与非目标。
配套：`SPEC-001` 控制面与身份模型 · `SPEC-002` 任务状态机 · `SPEC-003` IM 事件协议。
规格先于代码：M1 之前的任何实现以本目录为准；实现与规格冲突时先改规格再改代码。

## 1. 一句话目标

在**唯一控制面**（中心 `ext_api`）之下，统一管理两类执行终端——MV3 扩展实例与 CDP 终端——并提供平台无关的 IM 内核（列表/读取/监听/起草/受控发送），1688、WhatsApp 等只以「JSON 规格 + 可选平台适配器」接入。

## 2. 现状事实（2026-12-23 实测，开源仓锚点）

| 实体 | 位置 | 已有能力 | 已知问题 |
|---|---|---|---|
| 中心 `ext_api` | `server/ext_api.py` | AI 对话 `run_chat`（L2228）、`_Jobs`（L121–197）、技能、飞轮、Hub | `_Jobs` 纯内存、无幂等、无取消、超时后迟到结果被 `complete()` 拒收（L162 只接受 `pending/delivered`） |
| 扩展 SW | `extension/sw.js` | `relayLoop`（L2396）长轮询 `/api/ext/jobs/next?client_id=&wait=20`（L2404）→ `runJob`（L2372）；`_stopped()`（L1405）全局急停；跨域帧 `_frameMap` | 多处置前：`followTab` L403、`open` L1615/L1639、`vision` L2248、失败截图 L2563、L2701 |
| 节点中继（可选） | 采集机上的 node 进程（团队版参考实现） | 每终端命令队列、命令 TTL、任务落盘、取消语义、Plan 编排 | 若自建会成为第二套调度权威；本规格把它降级为中继 |
| CDP 终端 | 采集机上已开调试端口的 Chrome（`<host>/<port>`） | 注册到中继，执行 ping/read/find/open/shot/observe/click/type/key/scroll/eval 等 | 身份 = 调试端口，无 env 概念 |
| 扩展实例 | `client_id=ext-xxxxxxxx`（`clientId()` L27） | 每 Chrome 配置目录独立 | 旧版本扩展连新版本中心时只能到浏览器侧才报错 |
## 3. 术语表

| 术语 | 定义 | 派生/存储 |
|---|---|---|
| **中心 (Center)** | 唯一控制面：环境注册、全局调度、取消/幂等、事件存储、人工待办 | 中心 `ext_api` + `runtime.db` + `im_store.db` |
| **环境 (env)** | 一个可执行浏览器身份（一个 Chrome 配置目录 / 一个 CDP 调试端口） | `env_id` 稳定；注册表 `envs` |
| **连接 (connection)** | 环境的一次接入会话；SW 回收、浏览器重启都会换 | `connection_id` 每次注册生成 |
| **`client_id`** | 现有传输层标识，继续用于 `_Jobs` 派发 | 扩展 `ext-xxxxxxxx`；CDP 终端 `cdp:<profileId>` |
| **generation** | 中心侧每个 env 单调递增；只有最新 generation 可领任务 | `envs.generation` |
| **节点 (node)** | 机器上的 节点中继 进程；CDP 终端的协议中继 | `node_id = <host>/<port>`，沿用 profileId |
| **Job** | 一次工具调用的传输邮箱记录（`_Jobs`） | 不承载业务语义 |
| **Task** | 中心的业务执行单元（一次 `run_chat` 的一步、一个飞轮探测、一次 `im_send`） | `runtime.db.tasks` |
| **Step** | Task 内一个原子动作，映射到一个 Job | — |
| **Outbox** | 扩展侧持久化待发队列（事件/回执） | `chrome.storage.local.outbox` |
| **cursor** | 中心对每个 `(env_id, stream)` 的已确认位置 | `im_store.db.streams` |
| **Peer / Thread** | 一个对话对方 / 与其的消息线 | `peer_key` 由规格或适配器解析 |
| **SendReceipt** | 发送回执：`typed → sent → delivered`，异常 `failed/unknown` | 见 SPEC-003 |
| **Hub** | 人看的总控台（`hub_studio.py`） | 新增「环境矩阵」面板 |
| **墙 (Wall)** | Cua Spaces HUD，只收状态与摘要 | 继承中继协议的隐私规则（墙不收 Cookie/密码/页面正文） |

## 4. 权威边界（裁定）

```text
                    ┌──────────── 中心 ext_api ────────────┐
                    │ envs 注册表 · 全局调度 · 取消/幂等 · 事件存储 │
                    │ runtime.db（环境/任务/租约/幂等）             │
                    │ im_store.db（IM 事件/事实卡/待办）            │
                    └──────┬──────────────────────┬───────────────┘
   扩展实例（MV3 SW）       │ jobs/next 长轮询      │ 上游注册 + 代理长轮询
   transport=extension      │ （协议向后兼容）      │
   client_id = ext-xxxx     │                      │
                            │              ┌───────┴────────────────┐
                            │              │ 节点中继（采集机）│
                            │              │ 只做：本机连接、离线缓冲、 │
                            │              │ 协议转换、心跳转发        │
                            │              └───────┬────────────────┘
                            │                      │ 现有 /v1/register|heartbeat|commands|event
                            │              CDP 终端 <host>/93xx
```

1. **中心是唯一调度权威。** 跨环境选谁执行、并发上限、取消、幂等、重试策略都在中心。
2. **节点中继 降级为节点中继。** 保留：`profiles` 注册转发、长轮询代理、离线缓冲、`/v1/health`、`/v1/fleet` 只读视图。**冻结**：`/v1/task`、`/v1/plan*`、终端评分与多步 Plan 编排不再新增能力；迁移期结束后删除（M5 评估）。`cancelTaskCommands` 的「运行中立即结束、迟到事件不复活任务」语义迁入中心 `SPEC-002`。
3. **`_Jobs` 退化为传输邮箱。** 只负责投递与回传，不承担业务编排；按 `SPEC-002` 增加取消、迟到接收与去重钩子，旧客户端不传新字段仍可工作。
4. **扩展侧不做跨环境决策。** 只执行、只上报；重试策略（写操作永不重试）在扩展与中心两侧强制。

## 5. 数据落点与保留

| 库 | 内容 | 保留期 | 禁止进入 |
|---|---|---|---|
| `runtime.db`（新，中心） | `envs, connections, tasks, steps, leases, idempotency, events` | 任务 30 天，幂等键 7 天 | 页面正文、消息正文、Cookie |
| `im_store.db`（新，中心） | `peers, facts, events, streams, todos` | 事件 30 天，事实卡 180 天，待办至关闭 | 不进入 `component_flywheel.db`、`fixtures/`、`trace-*.jsonl`、共享墙 |
| `component_flywheel.db`（现有，`ext_api.py:202`） | 结构指纹、配方、验证票 | 现有策略 | 任何 IM 正文、输入值、URL query 值 |
| 扩展 `chrome.storage.local` | `env, outbox, idem, watch, imCache` | outbox 已确认即删；`idem` 写操作 7 天 | 不存 Cookie、密码明文（沿用 DPAPI 计划） |

**PII 红线（继承并加严 团队版中继协议的隐私规则）**：墙/Hub/钉钉通知只收状态、一行摘要、`needs_human` 的 `question` 与裁剪图；IM 正文只在 `im_store.db` 与当前 `conversation_id` 上下文内出现；日志对 `peer_id` 哈希化显示。

## 6. 非目标

- 不做全局键鼠监控；「人工让位」只检测当前 env 对应窗口/页面的活动或显式「人工接管」按钮。
- 不维护 节点中继 Plan 与中心 `run_chat` 两套编排。
- 不在引擎里硬编码任何平台选择器；平台差异只经规格与适配器。
- 不让模型直接书写价格/库存/交期数字（模板 + 硬值接地，数字正则仅兜底）。
- 对任何真实账号的自动写发送默认关闭（未显式配置策略的环境固定为 `approve` 草稿审批；真实账号启用 `auto` 须单独授权与验收）。

## 7. 版本映射

| 里程碑 | 版本 | 覆盖规格 |
|---|---|---|
| M1 环境底座 | v0.34.0（内部阶段号 v0.33.0） | SPEC-001 全部 + SPEC-002 的取消/幂等/迟到接收（已发布） |
| M2 可靠执行内核 | v0.35.0 | SPEC-002 故障矩阵 F1–F8 + Hub 步骤账本 + 并入 v0.34.1 稳定性修复（已发布） |
| M3 只读 IM | v0.36.0 | SPEC-003 `im_map/list/open/read/watch/sync`（因 v0.33.x/v0.34.x 已用于热修与控制面而顺延） |
| M4 起草与受控发送 | v0.37.6 | SPEC-003/SPEC-004 `im_send` + SendReceipt + 策略引擎 + 模型切换面板（去除默认本机 Ollama 隐式注入、当前源显示预设名）与跨源 Key 保护（已发布 v0.37.6） |
| M5 平台扩展 | v0.38.0 | 1688 规格/适配器达标后接 WhatsApp（顺延） |
