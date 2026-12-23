# SPEC-002 — 任务状态机：幂等、取消、迟到结果与对账

状态：M0 规格稿 v1（2026-12-23）。上游：`SPEC-001`。下游：`SPEC-003`（`im_send` 使用本状态机）。
实现目标：v0.33.0（取消/幂等/迟到接收）→ v0.33.x（故障矩阵全绿、崩溃恢复）。行号取自开源仓提交 `d930836`，函数名为权威。

## 1. 范围

- 中心：`_Jobs`（`server/ext_api.py:121–197`）的传输语义扩展；`runtime.db.tasks/steps/leases/idempotency` 持久化；`_run_relay`（L2083）超时后的处理。
- 扩展：`runJob`（`sw.js:2372`）逐 job 取消标志；`_stopped()`（L1405）从全局急停扩为 `global || job`；写操作永不重试。
- 节点中继：`cancelTaskCommands`（649–674）语义迁入中心后，节点中继 只转发。

**不变量**
- I1 写操作（`im_send`、提交、支付、删除、发布）在中心与扩展两侧都 `no_retry`，不依赖提示词。
- I2 同一幂等键在有效期内只产生一次副作用；重复请求返回首次结果并标 `replayed: true`。
- I3 超时不等于失败。超时后的任务进入 `unknown`，直到迟到结果或对账把它迁到 `confirmed/failed`。
- I4 取消只能阻止尚未发生的动作，不能撤回平台已接收的消息。

## 2. 幂等键

```text
key = (env_id, account_id, operation, peer_id, dedupe_key)
scope: 写操作必填 dedupe_key（调用方生成，建议 uuid4）；读操作可省略。
存储: 中心 runtime.db.idempotency（PRIMARY KEY 五元组，字段 result_json, status, created, expires_at）
      扩展 chrome.storage.local.idem（同五元组哈希 → {status, result, ts}；写操作 7 天，读操作 LRU 500）
生效: 中心 _Jobs.create 前查表；扩展在 _browserOp 写分支入口再查一次（第二道闸）。
```

重复请求响应：`{ "ok": true, "replayed": true, "first_result": {...} }`；若首次仍在进行中：`{ "ok": false, "error": "E_INFLIGHT", "job_id": "..." }`。

## 3. 状态机

### 3.1 Task（中心）与 Step

```text
queued ──leased(env)──▶ leased ──running(浏览器回传 started)──▶ running
running ──只读完成──▶ completed
running ──写操作点击前──▶ cancel_requested ──▶ cancelled
running ──写操作点击后、回读前──▶ cancel_requested ──▶ completed(写) + receipt=unknown
running ──回读确认──▶ confirmed
running ──回读不符/报错──▶ failed
running|leased ──中心等待超时──▶ unknown ──迟到结果 ok──▶ confirmed
                                   └──迟到结果 error──▶ failed
                                   └──im_sync 对账──▶ confirmed | failed | needs_reconcile
unknown ──超过 reconcile_window(24h) 无证据──▶ needs_reconcile（进入人工待办）
any ──generation 失效/env offline 超过 lease──▶ expired（可由调用方以同幂等键重新提交）
```

每个迁移落 `runtime.db.tasks` 与 `steps`（`step.status` 同步）；状态变更写 `env_events`。

### 3.2 Job（传输层 `_Jobs`）扩展

| 现状 | 改为 |
|---|---|
| `wait()` 超时把 `status` 置 `timeout`（L148），之后 `complete()` 返回 False，结果丢失 | 超时置 `timeout`，但 `complete()` 接受 `timeout` 状态的回传：记 `status=done_late`、`late_by_s`，并回调 `runtime.on_late_result(job_id, result)`；调用方已收到的 timeout 响应不变 |
| 无取消 | 新增 `cancel(jid)`：`pending` → 直接 `cancelled` 并从 `queue` 移除；`delivered` → 标 `cancel_requested`，由 `jobs/next` 的 `cancels[]` 带给浏览器 |
| 无去重 | `create(client_id, job, dedupe=None)`：有 `dedupe` 且表内 `E_INFLIGHT` 则复用同 job_id |
| 纯内存，重启丢失 | `create/next/complete/cancel` 同步写 `runtime.db.steps`；中心启动时把 `delivered` 状态的 step 置 `unknown` |

### 3.3 扩展侧取消

- `runJob` 为每个 job 维护 `_jobCancel[jobId] = true/false`；`_browserOp` 在每个 await 边界检查 `await _jobAborted(jobId)`。
- `jobs/next` 返回的 `cancels[]` 立即置标志；正在执行的写分支若已过「点击发送」检查点，只跳过后续步骤（截图/回读）并回传 `{ok:false, error:"cancelled_after_send", receipt:"unknown"}`。
- 全局急停 `_panicUntil` 保留，优先级高于 job 取消。
- 写分支入口检查 `chrome.storage.local.idem`：命中且 `status=confirmed/sent` → 直接返回首次结果，不再执行。

## 4. 取消语义表

| 取消到达时点 | 浏览器动作 | 回传 | 中心状态 |
|---|---|---|---|
| `queued`（未派发） | 无 | 无 | `cancelled` |
| `delivered`，尚未开始 | 跳过执行 | `{ok:false, error:"cancelled"}` | `cancelled` |
| `running`，点击发送前 | 停止后续步骤 | `{ok:false, error:"cancelled"}` | `cancelled` |
| `running`，点击发送后、回读前 | 停止后续步骤 | `{ok:false, error:"cancelled_after_send", receipt:"unknown"}` | `completed` + receipt `unknown` → 对账 |
| `running`，回读确认后 | 已完成 | 正常结果 | `confirmed`（取消被忽略，记 `cancel_ignored`） |

## 5. 故障矩阵（M2 验收）

| # | 故障注入 | 期望 |
|---|---|---|
| F1 | 发送后、回传前 `chrome.runtime.reload()`（SW 被杀） | 中心 step 超时 → `unknown`；SW 重启后 outbox 回放回执 → `confirmed`；`im_read` 对账一致 |
| F2 | 中心进程重启（`_Jobs` 内存丢失） | `runtime.db.steps` 恢复；`delivered` 置 `unknown`；迟到结果仍被接收 |
| F3 | 超时后迟到结果 | 调用方收到 timeout；step 由 `unknown` → `confirmed`；`env_events` 记 `late_result` |
| F4 | 同幂等键重复提交（并发 2 个） | 恰好 1 个 job 入队；另一个 `E_INFLIGHT`；浏览器只执行 1 次 |
| F5 | 取消与迟到结果竞争 | 若结果先到：`confirmed`，取消记 `cancel_ignored`；若取消先到：按 §4 |
| F6 | 同 env 新 connection 注册后旧 connection 回传 | 结果被拒（`generation` 不符），记 `stale_connection_result` |
| F7 | 节点中继 与中心断连 30 s | 节点中继 本地缓冲 `/v1/event`，恢复后按序转发；中心期间把该 env 标 `offline`，恢复后 `idle` |
| F8 | 浏览器侧 `im_send` 收到重复键（模拟中心去重失效） | 扩展第二道闸拒绝，回传 `replayed:true`，无二次发送 |

测试：`tests/test_v033_runtime.py`，复用 `test_v032_flywheel.py` 的 3 Chrome 实例框架 + 本地 `standalone.Handler` Hub；F2 通过重启测试 Hub 进程注入。

## 6. 回执与对账

```json
SendReceipt { "state": "typed|sent|delivered|failed|unknown", "text_hash": "sha256:...", "chars": 37,
              "at": 1734... , "evidence": "last_outgoing_contains|adapter:confirmSend|im_sync" }
```
- `im_send` 返回必带 `receipt`；`sent` 以上才算成功。
- 对账（`im_sync`/`im_read`）：取该 peer 最近 N 条我方气泡，匹配 `text_hash` 或前 40 字 → `confirmed`；超窗无匹配 → `failed`；有相似但不一致 → `needs_reconcile`。

## 7. 调用方契约（模型可见）

- 工具返回新增字段：`task_id, step_id, receipt, replayed`。
- `E_INFLIGHT`、`E_CANCELLED`、`E_UNKNOWN` 为可读错误；模型收到 `E_UNKNOWN` 必须先 `im_read` 对账，不得重发。
- `job_timeout`（`CFG`）保持；超时消息改为「结果未知，待对账」而非「没有回传」。

## 8. 开放问题

- Q1 `reconcile_window` 24 h 是否过长（IM 场景 2 h 足够）。
- Q2 幂等键 `account_id` 对 CDP 终端如何取（profileId 的 account 字段为空时用 `env_id` 兜底）。
- Q3 中心 `runtime.db` 与 `_Jobs` 双写的性能上限（长轮询 25 s、每 env 1 并发，预计 < 100 写/秒，SQLite WAL 足够）。
