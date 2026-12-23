# SPEC-001 — 控制面与身份模型

状态：M0 规格稿 v1（2026-12-23）。上游：`CONTEXT.md`。下游：`SPEC-002`（任务状态机）、`SPEC-003`（IM 事件）。
实现目标版本：v0.33.0（M1）。所有锚点行号取自开源仓 `D:\project\browserpilot` 提交 `d930836`（v0.32.0；工作区可能已被并行任务改动，行号仅导航，函数名为权威）；私有仓以函数名定位。

## 1. 目标 / 非目标

**目标**
1. 任何执行终端（MV3 扩展实例、经 节点中继 的 CDP 终端）在中心有一张统一的环境注册表。
2. 身份四元组稳定、可校验，旧连接不能抢新连接的任务。
3. 能力握手 + 版本门禁：不兼容的终端不接收对应任务，而不是执行到一半报「unknown op」。
4. `env.mode = background` 时整个任务（含失败分支）不改变用户当前激活标签。
5. 旧协议向后兼容：0.29–0.32 的扩展不改一行也能继续被派发普通 `browser` job。

**非目标**：多环境 AI 对话并发限流算法（M2）、IM 规格内容（SPEC-003）、Hub 面板视觉稿（M2 末）。

## 2. 身份模型

```text
env_id         稳定的逻辑身份。扩展：sha256(installId)[:16]，installId 首次安装写入 chrome.storage.local；
               CDP 终端：sha256(profileId)[:16]，profileId 沿用 "<host>/<port>"。
connection_id  每次注册新生成（uuid）。SW 回收再唤醒 = 新 connection。
client_id      现有传输标识，原样保留：扩展 ext-xxxxxxxx（sw.js clientId() L27）；CDP 终端 "cdp:<profileId>"。
generation     中心侧 per env 单调递增；注册响应返回；jobs/next 请求必须携带；不等于当前值 → 不派发。
```

**不变量**
- I1：同一 `env_id` 同一时刻只有一个 `generation` 为 current；旧 connection 的长轮询立即得到 `{revoked: true}` 并退出。
- I2：`client_id` 全局唯一，`envs.client_id` 有 UNIQUE 约束；`_Jobs.next()` 的严格匹配逻辑（`ext_api.py:172–186`）不改。
- I3：`env_id` 不可由客户端随意改写；改名只允许改 `label/tags`。

## 3. 注册与心跳

### 3.1 扩展实例 `POST /api/ext/envs/register`

```json
请求 { "env_id", "connection_id", "client_id", "generation_hint"?: 0,
       "label", "tags": { "platform"?: "", "shop"?: "", "business"?: "" },
       "mode": "background|focus", "watch": { "<spec_id>": {...} },
       "caps": { "extension_version": "0.33.0", "protocol_version": 3,
                 "tools": ["click","type","im_list","im_send"],
                 "spec_versions": { "im_1688": 7 },
                 "background_capture": true, "persistent_outbox": true,
                 "transports": ["extension"] } }
响应 { "ok": true, "env_id", "generation": 12, "server_time", "lease_ms": 60000,
       "control": { "cancels": [], "watch_set": [] }, "policy": { "min_protocol": 3 } }
```

- 幂等：同 `connection_id` 重复注册返回同 `generation`；新 `connection_id` → `generation+1`。
- 首次注册（`env_id` 不存在）自动写入 `envs` 行，`status=online`。

### 3.2 心跳（复用现有长轮询，零新端点）

`GET /api/ext/jobs/next?client_id=...&wait=20` 新增可选查询参数 `gen=<generation>`、`conn=<connection_id>`：

```json
响应（无任务）{ "ok": true, "job": null, "gen": 12, "cancels": ["<job_id>", ...],
                "watch_set": [{ "op": "set", "spec": "im_1688", "peers": "*", "kinds": ["msg_in"] }],
                "revoked": false, "lease_ms": 60000 }
响应（有任务）{ "ok": true, "job": { "id","kind","request","client_id","task_id","step_id","no_retry": true }, "gen": 12, "cancels": [] }
```

- 老客户端不传 `gen`：行为与 0.32 完全一致（`job` 字段不变，其余字段忽略）。
- `gen` 不等于 current：返回 `revoked: true`，SW 必须停止当前 job 并重新注册。
- 心跳超时：`last_seen` 超过 `lease_ms` → `status=offline`（沿用中继协议「60 s 未见心跳显示 stale」语义，不静默删除）。

### 3.3 CDP 终端经 节点中继 上游注册

节点中继 新增上游客户端：对每个 `profiles` 条目调用中心 `POST /api/ext/envs/register`，`caps.transports=["cdp-terminal"]`，`tools` 取 `cdp-terminal.mjs` 支持集（ping/read/find/open/shot/observe/click/type/key/scroll/eval/tabs/switch/wait/pick/inspect），`background_capture: true`（CDP `Page.captureScreenshot` 不需置前）。中心下发的 job 由 节点中继 转成 `/v1/command`（`kind: web.eval` 包装现有指令），回传 `/v1/event` → `POST /api/ext/jobs/<id>/result`。
节点中继 本地 `/v1/task`、`/v1/plan*` 在 M1 冻结（返回 `410 deprecated` 需在 M2 末，M1 仅打日志）。

## 4. 能力握手与版本门禁

### 4.1 `caps` 字段

| 字段 | 必填 | 说明 |
|---|---|---|
| `extension_version` | 是 | 语义版本 |
| `protocol_version` | 是 | 本规格 = 3 |
| `tools[]` | 是 | 该终端能执行的 `_browserOp` 名称集合 |
| `spec_versions{}` | 否 | 已加载的 IM 规格版本 |
| `background_capture` | 否 | 能否后台截图（CDP 或 `chrome.tabs.captureVisibleTab` 置前） |
| `persistent_outbox` | 否 | 是否实现 outbox（SPEC-003 事件通道前提） |
| `transports[]` | 是 | `extension` / `cdp-terminal` |

### 4.2 门禁矩阵（中心派发前校验，失败即拒绝，不下发）

| 条件 | 允许的 job.kind / op | 拒绝时的错误码 |
|---|---|---|
| `protocol_version < policy.min_protocol` | `ping`、`status`、`flywheel_pull`、所有 0.32 已有 op（兼容模式） | `E_PROTOCOL` 仅对 v3 新 op（`im_*`、`env_*`） |
| `op ∉ caps.tools` | — | `E_CAP_MISSING {op}` |
| `spec_versions[spec] < spec.min_version` | — | `E_SPEC_STALE {spec, have, need}` |
| `env.status ∈ {offline, cooldown, human}` | 只读 op（`status/snapshot/extract/im_list/im_read`） | `E_ENV_STATE {status}` |
| `env.mode = background` 且 op 需要置前且 `background_capture=false` | — | `E_NEEDS_FOCUS`（调用方决定改派或等待） |

旧版本（如 0.29.0）扩展：兼容模式下继续跑旧 op；任何 `im_*`/`env_*` 在中心侧被拒并提示升级，不会到浏览器才失败。

## 5. 路由（谁执行）

派发入口统一为 `target`：
```json
{ "target": { "env_id": "..." } }
{ "target": { "client_id": "ext-xxxx" } }              // 兼容旧调用
{ "target": { "tags": { "platform": "1688", "shop": "03" }, "require": "online" } }
```
规则：`env_id` > `client_id` > `tags`；`tags` 必须恰好命中 1 个在线 env，否则返回 `E_TARGET_AMBIGUOUS {candidates[]}`，绝不随机选。

## 6. 环境状态机

```text
offline ──register/heartbeat──▶ online(idle)
idle ──lease task──▶ running ──done/failed──▶ idle
idle|running ──operator "人工接管"──▶ human ──operator "交还"──▶ idle
idle|running|human ──hard risk / slider──▶ cooldown ──冷却到期 or 手动解除──▶ idle
any ──lease 超时──▶ offline
```
- `human`：中心不派任何写 op；已 leased 的任务收到 `cancel`。
- `cooldown`：复用现有硬风控冷却锁（`sw.js triggerCooldown`）上报。

## 7. 后台模式：全路径不置前

`env.mode = background` 时，SW 内所有 `chrome.tabs.update(..., {active: true})` 经统一入口 `_bringToFront(tabId, reason)`，在该模式下改为 no-op 并记录 `focus_suppressed`。必须覆盖（开源仓行号）：`followTab` L403、`open` 复用/新建 L1615/L1639、`vision` L2248、失败截图 L2563、特效/录制 L2701–2703；`open` 的 `active: a.active !== false` 默认由 `env.mode` 决定（L1615 附近）。

截图降级链（后台模式）：CDP `Page.captureScreenshot`（复用 `cdp_input.js` session；需实测 `Emulation.setFocusEmulationEnabled` 对后台标签渲染节流的影响）→ `chrome.tabs.captureVisibleTab` 不可用（需置前）→ DOM 文本快照（无像素）并在结果里声明 `vision: "dom_only"`。F12 占用导致 `chrome.debugger` 失败沿用现有降级。

**验收 A7**：任务及其所有失败分支结束后，`chrome.tabs.query({active:true, windowId})` 返回的 `tabId` 与开始前一致。

## 8. 数据落点（中心 `runtime.db`，独立于 `component_flywheel.db`）

```sql
CREATE TABLE envs ( env_id TEXT PRIMARY KEY, client_id TEXT UNIQUE NOT NULL, label TEXT, tags_json TEXT,
  mode TEXT DEFAULT 'focus', status TEXT DEFAULT 'offline', generation INTEGER DEFAULT 0,
  caps_json TEXT, node_id TEXT, first_seen REAL, last_seen REAL, lease_ms INTEGER DEFAULT 60000,
  op_count INTEGER DEFAULT 0, cooldown_until REAL );
CREATE TABLE connections ( connection_id TEXT PRIMARY KEY, env_id TEXT, generation INTEGER, transport TEXT,
  started REAL, ended REAL, end_reason TEXT );
CREATE TABLE env_events ( id INTEGER PRIMARY KEY, ts REAL, env_id, kind TEXT, detail_json TEXT );
```

## 9. API 清单

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/ext/envs/register` | 注册/续约（§3.1） |
| GET | `/api/ext/envs` | 列表（Hub 矩阵数据源）：`{ok, envs:[...], server_time}` |
| GET | `/api/ext/envs/<env_id>` | 详情含 connections 最近 20 条、当前任务 |
| POST | `/api/ext/envs/<env_id>/action` | `{action: "pause_ai"|"resume_ai"|"handover"|"handback"|"sync_bundle"}` |
| GET | `/api/ext/jobs/next` | 扩展参数 `gen/conn`，响应扩展字段（§3.2，向后兼容） |
| POST | `/api/ext/jobs/<id>/cancel` | SPEC-002 §4 |
| GET | `/api/ext/envs/caps` | 中心当前 `policy`（`min_protocol` 等） |

鉴权沿用：`standalone.py` 外层 `_auth_ok` + `origin_allowed`，`ext_api` 内 `_origin_guard`。

## 10. 迁移步骤（M1 顺序）

1. 中心：`runtime.db` 建库、`envs` 表、注册/列表/动作 API；`jobs/next` 增加可选字段（兼容）。
2. 扩展：`installId`/`env_id` 生成；启动时注册；`relayLoop` 带 `gen/conn`，处理 `revoked/cancels/watch_set`；`_bringToFront` 统一入口与 `env.mode`。
3. 节点中继：上游注册 + 长轮询代理 + 结果转发；`/v1/fleet` 增加 `env_id` 字段。
4. Hub：环境矩阵只读表（名称/标签/状态/当前任务/操作数/冷却）；动作按钮在 M2。
5. 门禁：派发前校验矩阵；`E_*` 错误码进入 `/api/ext/jobs/submit` 响应。

## 11. 验收标准

- A1 两个 Chrome 配置目录各自注册，`env_id` 不同、`client_id` 不同；重启浏览器后 `env_id` 不变、`generation` 递增。
- A2 旧 connection 在新 connection 注册后继续长轮询，收到 `revoked: true`。
- A3 伪造 `gen`（旧值）请求 `jobs/next`，不返回任务。
- A4 `caps.tools` 不含 `im_send` 的终端被派 `im_send`，中心返回 `E_CAP_MISSING`，浏览器侧无任何动作。
- A5 0.29.0 旧扩展（模拟：不传 `gen`）仍能完成 `browser.click` 兼容流程。
- A6 `tags` 命中 2 个在线 env 时返回 `E_TARGET_AMBIGUOUS`。
- A7 后台模式验收（§7）。
- A8 节点中继 上游注册后，`/api/ext/envs` 能看到 `<host>/93xx` 终端，`transports=cdp-terminal`。

## 12. 开放问题

- Q1 `env_id` 是否需要支持「同一配置目录在两台机器各一份」？（倾向：不允许，`installId` 复制即视为同 env，后注册者 `generation+1` 并把前者踢下线。）
- Q2 后台 CDP 截图在 headful 后台标签的可用性需在 171 终端实测后再定 `background_capture` 默认值。
- Q3 节点中继 冻结 `/v1/task`、`/v1/plan*` 的时点（M2 末还是 M5）。
