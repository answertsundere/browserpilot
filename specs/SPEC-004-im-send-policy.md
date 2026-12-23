# SPEC-004 · IM 受控发送与策略引擎（M4 · v0.37.0）

> 状态：v1 · 2026-12-23 定稿（M4 实现基准）（v0.37.2 已发布实现并加固 Hub 审批与只读租约恢复）
> 依赖：`SPEC-001`（身份、`caps` 门禁、环境状态机）· `SPEC-002`（五元组幂等、取消、迟到结果、`SendReceipt`、F1–F8）· `SPEC-003`（`im_send` 契约、`input`/`limits`、`msg_out` 事件、PII 边界）
> 版本映射：`min_extension = "0.37.0"`，`caps.spec_versions["SPEC-004"] = 1`，协议版本沿用 `3`（`im_` 原语门禁要求 `protocol_version ≥ 3`）

## 1. 范围与硬边界

1. 本规格定义 `im_send` 的**策略裁决、草稿与审批、数字硬值接地、发送执行、回执确认、幂等与对账**。
2. **默认策略 `approve`**：未显式配置策略的环境发送请求一律先生成草稿（`drafted: true`），不触碰浏览器；只有显式配置为 `auto` 且通过全部门禁的策略才直接派发。
3. **LLM 工具表不变**：`t_browser_*` 仍为 18 个工具；`im_send` **不进入 LLM 直接工具表**，只通过 `POST /api/ext/im/send`（或 `POST /api/ext/im/invoke {"op":"im_send"}`）与策略引擎调用，业务侧策略规则在中心侧强制执行。
4. **不硬编码平台选择器**：输入框、发送方式、气泡与确认选择器全部来自 JSON `spec.input` / `spec.thread`；扩展侧只实现通用 DOM 动作与本地白名单适配器（不允许远程 JS）。
5. **真实账号写操作授权边界**：M4 代码与测试全部在本地合成页面与 `smoke-` 测试环境验收；对真实买卖家/店铺会话启用 `auto` 策略仍须用户单独拍板，代码上线不自动打开任何真实环境 `auto`。

## 2. 规格字段（JSON Spec 扩展）

### 2.1 `spec.input`（`im_send` 必填段）

```json
"input": {
  "selector": "#composer",
  "mode": "contenteditable",          // contenteditable | input | textarea（缺省按 DOM 实际类型推断）
  "send": "enter",                    // "enter" 或 "button:<css selector>"；也可用 input.sendButton 写选择器
  "sendButton": "",                   // 可选：发送按钮选择器（优先于 send 的 button: 前缀）
  "confirm": {
    "strategy": "last_outgoing_contains", // last_outgoing_contains | composer_cleared
    "stableMs": 600,
    "timeoutMs": 8000
  }
}
```

- `validate_spec` 校验：`input` 存在时必须是对象；`mode`（若写）只能取三值；`send`（若写）只能是 `"enter"` 或 `"button:<非空选择器>"`；`sendButton`（若写）为非空字符串；`confirm`（若写）必须是对象且 `strategy`（若写）只能是 `last_outgoing_contains` / `composer_cleared`，`stableMs`/`timeoutMs`（若写）为非负数值。只读 spec 可以没有 `input`。
- 执行 `im_send` 时 `input.selector` 缺失 → 中心/扩展返回 `E_NO_INPUT`（HTTP `422` / 页面结果 `ok:false, code:"E_NO_INPUT"`），不触碰页面。

### 2.2 `spec.limits` 与策略级 `limits`（策略级覆盖 spec 级同名项）

| 字段 | 默认 | 口径与违反行为 |
|---|---|---|
| `maxMsgLen` | `500` | `len(text.strip()) > maxMsgLen`（`maxMsgLen <= 0` 表示不限）→ `429 E_LIMIT`（`limit:"maxMsgLen"`），不建草稿、不入队 |
| `minSendGapMs` | `8000` | 同 `(env_id, peer_key)` 距上一次**进入发送执行阶段且未被判定 failed/cancelled-before-act 的完成时间（`im_sends.finished_at`）**不足 `minSendGapMs`（`0` 表示不限）→ `429 E_LIMIT`（`limit:"minSendGapMs"`，附 `retry_after_ms`），不建草稿、不入队 |
| `dailyMaxPerPeer` | `40` | 同 `(env_id, peer_key)` 滚动 `24h` 内状态在 `('pending','dispatched','sent','confirmed','unknown')` 的 `im_sends` 条数 `>= dailyMaxPerPeer`（`<=0` 表示不限）→ `429 E_LIMIT`（`limit:"dailyMaxPerPeer"`），不建草稿、不入队 |
| `burstMergeMs` | `15000` | 同 `(env_id, peer_key)` 距上一次**已成功确认（`status='confirmed'`）发送完成时间**小于 `burstMergeMs`（`<=0` 表示关闭合并窗），且请求未显式带 `allow_burst: true` → **强制转草稿**（即使策略为 `auto`），返回 `drafted:true, forced_by:"burst_merge"`（reason `burst_merge`），不入队 |

`limits` 检查顺序：`maxMsgLen` → `minSendGapMs` → `dailyMaxPerPeer` → `burstMergeMs`。`limits` 在 **提交请求时** 与 **草稿批准放行时** 各检查一次（批准时重检仍可能因并发/时间窗变化触发 `E_LIMIT` 或 `burst_merge`）。

## 3. 策略引擎（Policy Engine）

### 3.1 策略存储与解析

- 存储于 `im_store.db` 表 `send_policies`：`env_id TEXT PRIMARY KEY, policy_json TEXT NOT NULL, updated REAL NOT NULL`。
- 解析优先级：请求显式 `policy` 参数（仅允许合法四值之一，仍需过 `gate` 与内容红线）> `send_policies[env_id].mode` > 默认 `"approve"`。
- 策略字段：
  ```json
  {
    "mode": "approve",                // auto | approve | draft | off
    "forbid_words": ["涉敏词"],        // 子串黑名单（忽略大小写）
    "forbid_regex": ["100\\s*折"],     // Python/JavaScript 兼容正则列表（编译失败的正则忽略并记入 last_error，不影响其他规则）
    "allowed_numbers": ["7"],         // 策略级额外允许的数字 token
    "ungrounded_action": "draft",     // draft（转草稿 + 写 todos 待办）| reject（直接 422 E_NUMBER_UNGROUNDED）
    "needs_human_ttl_s": 3600,        // 草稿/待审批有效期秒数（默认 3600，上限 7 天），超时状态变 expired
    "limits": {}                      // 覆盖 spec.limits 同名项
  }
  ```
- 四模式语义：
  - `off`：`403 E_IM_SEND_DISABLED`，不建草稿、不碰浏览器（`im_policy` 返回 `code="E_IM_SEND_DISABLED"`）。
  - `draft`：无论是否含数字接地问题，均创建草稿（`status="pending"`），返回 `202 {"ok":true,"drafted":true,"draft_id":"drf_...","status":"pending","reason":"policy_draft"}`；若同时存在未接地数字，附 `grounded:false, ungrounded_numbers:[...]` 并写 `todos`（`reason="im_send_ungrounded"`）。
  - `approve`：内容红线（§3.2）通过且数字接地通过后创建待审批草稿（`status="pending"`），返回 `202 drafted:true`；若有未接地数字，同样创建草稿并在响应与草稿行标记 `reason="number_ungrounded", grounded:false` + 写 `todos`。
  - `auto`：内容红线与 `limits` 硬拒绝类通过、数字接地通过 → 直接派发浏览器执行（同步等待 `timeout` 秒，默认 `28.0`，可传 `timeout` 范围 `2..60`）；若 `ungrounded_action="draft"` 且存在未接地数字 → 转草稿（`reason="number_ungrounded"`，`202 drafted:true`）；若 `ungrounded_action="reject"` → `422 E_NUMBER_UNGROUNDED`。

### 3.2 内容红线（先于 `gate` 还是后于 `gate` 的固定顺序）

固定校验顺序（保证失败码确定性）：
1. **入参基础校验**：`text` 非空字符串、`peer_key` 非空、`dedupe_key` 为 `1..120` 字非空字符串（去首尾空白后非空且长度合规）→ 否则 `400`：`E_DEDUPE_REQUIRED`（`dedupe_key` 缺失/非法时码必为 `E_DEDUPE_REQUIRED`）、`E_TEXT_REQUIRED`、`E_PEER_REQUIRED`。
2. **目标解析与 `gate`**：解析 `target` / `env_id` / `client_id` → 不存在 `404 E_ENV_UNKNOWN` / `409 E_TARGET_UNKNOWN`；`gate(env, "im_send", spec_id, spec_min_version)` → 非 `ok` 时 HTTP 用 `gate` 返回码（通常 `409`），`code` 与 `error_code` 取 `error` 前缀（如 `E_CAP_MISSING`、`E_SPEC_STALE`、`E_ENV_STATE`）。`off` 模式的 `E_IM_SEND_DISABLED`（403）在 `gate` 之前短路（显式关停优先）。
3. **规格解析与 `input` 检查**：`input.selector` 缺失 → `422 E_NO_INPUT`。
4. **黑名单（中心侧）**：`forbid_words` 子串（lower 包含）或 `forbid_regex` 正则命中 → `422 E_FORBIDDEN_TEXT`（`code="E_FORBIDDEN_TEXT"`），不建草稿、不碰页面。草稿 `approve` 时同样重检（编辑后的文本若命中黑名单同样 `422 E_FORBIDDEN_TEXT` 且草稿状态不变仍为 `pending`，调用方可再改）。
5. **`limits` 硬拒绝项**：`maxMsgLen` / `minSendGapMs` / `dailyMaxPerPeer` 违反 → `429 E_LIMIT`。
6. **数字硬值接地**：提取文本中全部数字 token（正则 `\d+(?:\.\d+)?`，比较时按数值 `float` 相等判定，`"88.0"` 与 `"88"` 视为相等）。
   - 允许来源 = 请求 `grounding`（数组元素或字符串中出现的数字 token）∪ 策略 `allowed_numbers` ∪ **当前 `(env_id, peer_key)`** `get_facts_map` 中所有 fact `value` 及 `kind` 中出现的数字 token。
   - **严格按 `(env_id, peer_key)` 隔离**：其他 peer 或其他 env 的 facts 绝不参与接地。若 `grounding` 或 facts 存在但文本数字不在其中 → 未接地列表 `ungrounded_numbers` 非空；文本不含数字时 `grounded = true`。
   - 未接地且按 §3.1 应 reject → `422 E_NUMBER_UNGROUNDED`；应 draft → 转草稿并写 `todos`（`reason="im_send_ungrounded"`, `question` 为脱敏后 ≤120 字摘要，不写入 `runtime.db`）。
7. **写操作环境状态与门禁已通过**后，按模式分派（`off` 已在第 2 步短路）。

### 3.3 `draft` 与审批 API

表 `send_drafts`（建在 `im_store.db`）：
`draft_id TEXT PRIMARY KEY`（`drf_<12hex>`）`, env_id, peer_key, spec_id, text, text_hash, dedupe_key, source, reason, mode, grounding_json, allow_burst INTEGER, limits_json, status TEXT`（`pending | dispatched | sent | failed | rejected | expired | cancelled | unknown`）`, job_id, result_json, created REAL, updated REAL, decided_by, decided_at REAL, expires_at REAL`。

草稿查询时惰性过期：`status='pending' AND expires_at < now` → 自动置 `expired`（并若已存在 open `todos` 对应草稿不重复插入）。

HTTP 端点（全部在 `/api/ext/im/` 下，复用 `ext_api` 既有同源/CSRF 校验，跨源写请求 `403`）：
- `POST /api/ext/im/policy` `{env_id | target, mode, ...}` → 校验 `mode ∈ {auto,approve,draft,off}` 与 `env` 存在（不存在 `404 E_ENV_UNKNOWN`）→ 幂等 upsert，返回 `{ok:true, env_id, policy}`。
- `GET /api/ext/im/policies?env_id=` → `{ok:true, policies:[...], default_mode:"approve"}`。
- `POST /api/ext/im/send` body `{env_id|client_id|target, peer_key, text, dedupe_key, spec_id, spec?, policy?, grounding?, allow_burst?, timeout?, account_id?}` → 走 §3.2 完整流程。
  - `auto` 直接派发成功/失败返回 HTTP `200`（业务执行失败 `ok:false` 仍 HTTP `200` 并携带 `code`/`error_code`/`receipt`，若被 `E_INFLIGHT`/`E_UNKNOWN` 拦截则 HTTP `409`，`code="E_INFLIGHT"` / `"E_UNKNOWN"`；`replayed` 返回 HTTP `200`）。
- `POST /api/ext/im/invoke` body `{"op":"im_send", ...}` → 委托同一 `handle_send`（M3 的 403 硬编码移除）。`im_watch` 仍返回 `400 E_USE_WATCH_ENDPOINT`。
- `POST /api/ext/jobs/submit` 当 `request.op == "im_send"` → 提取 `request` 与顶层字段合并调 `handle_send`（其中 `body.request` 内 `text/peer_key/dedupe_key/spec_id` 均可读取），不再硬编码 `E_IM_SEND_DISABLED`，也不走普通 `jobs/submit` 的无策略直派路径（绕过策略直派 `im_send` 被禁止）。若 `body["force_raw_job"]` 不存在——本规格不提供绕过策略的 HTTP 参数。
- `GET /api/ext/im/drafts?status=&env_id=&limit=` → `{ok:true, drafts:[...], count}`（`text` 字段允许在中心管理端点返回供审批者审阅；`GET` 响应的 `summary` 字段为脱敏 ≤60 字摘要）。
- `POST /api/ext/im/approve` body `{draft_id, decision: "approve"|"reject"|"edit", text?, actor?, timeout?, allow_burst?}`：
  - `draft_id` 不存在 `404 E_DRAFT_UNKNOWN`；草稿非 `pending` → `409 E_DRAFT_NOT_PENDING`（附当前 `status`）。`decision` 非法 → `400 E_DECISION`。
  - `reject`：原子置 `status='rejected'`、`decided_by=actor`、`decided_at=now`，返回 `{ok:true, rejected:true, draft_id}`，不入队、不碰浏览器；同草稿重复 reject → `409 E_DRAFT_NOT_PENDING`。
  - `edit`：要求 `text` 非空且 ≠ 草稿原文（或显式允许覆盖）——统一语义为「编辑后批准」：`text` 缺省取原草稿文本；**更新草稿文本与 `text_hash` 后按 §3.2 步骤 4–7 重跑 `limits` / 黑名单 / 接地重检**（`policy` 取当前 env 策略，接地用原 `grounding` + 新 `text`），通过后**新建派发任务**并将草稿 `status='dispatched'`（完成回调更新为 `sent`/`failed` 等），返回 `{ok:true, approved:true, edited:true, job_id, step_id, ...终端执行结果}`（同步等待 `timeout` 秒；若重检不过按 §3.2 返回对应 `429/422` 错误码，草稿保持 `pending` 可再次修改）。
  - `approve`：`text` 若提供则视为与 `edit` 相同的覆盖；不修改文本时直接以草稿原文按 §3.2 步骤 4–7 重检并派发，草稿置 `dispatched` → 完成同步更新 `sent`/`failed`/`unknown` 等。`approve` 成功后同 `dedupe_key` 幂等仍然生效。
- `GET /api/ext/im/sends?env_id=&peer_key=&status=&limit=` → `{ok:true, sends:[...]}`（`sends` 列表默认只返回 `preview`（脱敏 ≤40 字）与 `text_hash`，不批量吐全文；单条详情 `GET /api/ext/im/send/get?job_id=` 或 `send_id=` 返回 `receipt` 与 `text_hash`）。

### 3.4 幂等键与双道闸（SPEC-002 §2）

- 五元组：`key = idem_key(env_id, account_id or env_id, "im_send", peer_key, dedupe_key)`。
- `auto` 派发（或草稿批准后的实际派发）调用 `JOBS.create_ex(cid, job, idem=key, env_id=env_id, task_id=...)`：
  - `create_ex` 自动设置 `req["idem"] = {"key": idem_sha(key), "write": True}`（扩展第二道闸 `chrome.storage.local.idem` 生效，命中回放时 `replayed:true` 不执行 DOM）。
  - `replay` 分支：
    - `replayed` → HTTP `200 {"ok":bool(first_ok),"replayed":true,"first_ok":...,"job_id":...,"step_id":...,"first_result":...,"idem_key":...}`，不新建 `im_sends` 行（若同 `dedupe_key` 已有 `im_sends` 行则返回原行信息）。
    - `E_INFLIGHT` → HTTP `409 {"ok":false,"error":"E_INFLIGHT","code":"E_INFLIGHT","job_id":...}`。
    - `E_UNKNOWN` → HTTP `409 {"ok":false,"error":"E_UNKNOWN","code":"E_UNKNOWN","needs_reconcile":true,"job_id":...}`（提示先 `reconcile` 或 `im_read`，禁止盲目重发）。
- 下发给扩展的 `request` 含：`op="im_send", peer_key, text, spec_id, spec（中心权威 spec 快照）, spec_version, env_id, dedupe_key, limits（合并后）, forbid_words/forbid_regex（供扩展二次拦截）, confirm_timeout_ms, idem`。扩展 `im_send` 结果**绝不回传完整明文 `text`**（只回 `receipt{text_hash, chars, preview(脱敏≤40字), state, at, message_id, evidence}`），因此 `runtime.db.steps.result_json` 与 `idempotency.result_json` 不落完整正文；完整正文仅存于 `im_store.db` 的 `im_sends.text` / `send_drafts.text`。

## 4. 扩展执行契约（`im_engine.js` `imSend` + `sw.js`）

### 4.1 SW 侧 `im_send` 路径

- `runtime_agent.js` `TOOLS` 增加 `"im_send"`，`spec_versions` 增加 `"SPEC-004": 1`。
- `sw.js`：
  - `_browserOp` `case "im_send"` 调 `_imSendBrowserOp(op, a)`（与只读 `_imBrowserOp` 分离，**不**在 `browserOp` 冷却白名单、**不**在 `_PAGEJS_OPS` 只读短路名单、**不**设置 `r.readonly = true`）。
  - `_imSendBrowserOp`：`_resolveImSpec` 校验规格版本与 `min_extension` → 目标 `tab_id`（缺省 `activeTabId()`）与 `specMatches` URL 匹配（不匹配返回 `E_FRAME`）→ `imSendAct` 清理旧键并注入 `["im_engine.js", "page_ops.js"]` → `executeScript({func: _imPageRun, args: ["im_send", payload]})` 包 `_withTimeout(..., toMs=26000, "im_op_timeout")`。
  - 超时与预算阶梯（严格递增）：
    - 页面 `imSend` 内部 `confirm.timeoutMs` 默认 `8000`（上限 `15000`），总页面预算 ≤ `22000ms`；
    - SW `runJob` `budgetMs`：`im_send` 为 **`28000`**（`if (_opB === "im_send") return 28000;` 放在 `im_list` 分支之后、`_opB.indexOf("im_")` 通用分支之前）；
    - `_imSendBrowserOp` `toMs`：`26000`（小于 `runJob` `budgetMs` 28000，大于页面内部预算上限；若 `a.timeout_ms` 显式指定则取 `Math.min(26000, Math.max(4000, timeout_ms))`）；
    - 中心 `JOBS.wait` 默认 `timeout = 28.0s` 吗？**为避免与 `runJob` 28000 撞车，中心 `im_policy` 默认 `wait_s = 32.0s`（可传 `timeout` 覆盖，范围 `2..60`）**。正常情况扩展在 `27s` 内返回终态或确认超时结果，中心在 `32s` 才兜底超时。
- 扩展侧二次拦截（即使有人绕过中心直接往 `jobs/submit` 塞带 `op:"im_send"` 的任务——虽然中心 `jobs/submit` 已拦截，但扩展仍需自卫）：
  - `im_engine.js` `imSend` 执行前检查 `payload.forbid_words` / `payload.forbid_regex` → 命中返回 `{ok:false, error:"E_FORBIDDEN_TEXT", code:"E_FORBIDDEN_TEXT"}` 不碰输入框；
  - 检查 `payload.limits.maxMsgLen`（若 `>0` 且超长）→ `{ok:false, error:"E_LIMIT", code:"E_LIMIT"}`；
  - `dedupe_key` 非空检查（缺失返回 `E_DEDUPE_REQUIRED`）；
  - 环境状态自卫：`chrome.storage.local` 若存在 SW 维护的当前环境状态缓存且为 `human`/`paused`？不依赖页面本地缓存猜测环境状态（中心 `gate` 与 `revoked` 已负责），但 `im_send` **在中心派单时不走广播**（必须指定 `client_id`）。

### 4.2 `imSend(payload)` 页面执行步骤（ISOLATED world，规格驱动）

1. 校验 `spec.input.selector`、`peer_key`、`text` 非空、`dedupe_key` 非空、`forbid_words`/`forbid_regex`/`maxMsgLen` → 任一失败立即返回结构化 `{ok:false, code, error:code, retryable:false}`（此时 `code` 用小写还是大写统一：**`error` 与 `code` 字段都放大写错误码字符串**如 `"E_FORBIDDEN_TEXT"`，同时附 `message` 中文可读说明）。
2. 调 `imOpen({spec, peer_key, frame_id, timeout_ms})` 打开目标会话（内部已恢复焦点、等待 `thread.stableMs` 稳定）。失败直接透传错误（`E_PEER_NOT_FOUND` 等），不碰输入框。
   - 会话核对：打开后读 `activePeer = currentPeerKey(doc, spec)`；若 `activePeer` 非空且 `activePeer !== peer_key` → 返回 `{ok:false, error:"E_PEER_MISMATCH", code:"E_PEER_MISMATCH", active_peer:activePeer}`，**绝不写输入框**。
   - 输入框存在性：`el = qs(doc, spec.input.selector)` 不存在 → `E_NO_INPUT`。
3. 取消检查（双保险，解决 `Promise.race` 不打断底层 `opP` 的问题）：
   - `imSend` 在开始写输入框前、派发发送动作前各 `await isImCancelled(jobId)`（读 `chrome.storage.local.imSendCancel[jobId]`）；在 `imOpen` 后 `spinUntil` 循环内也检查。
   - `sw.js` `_jobCancelSet(id)` 除维护内存 `_jobCancelled` 外，同步把 `chrome.storage.local.imSendCancel[id] = Date.now()` 持久化（异步 fire-and-forget，保留最近 200 条防膨胀）。
   - 写输入框前发现取消 → 若尚未写输入框，返回 `{ok:false, error:"cancelled", cancelled:true, phase:"before_act"}`（若已写输入框但未点发送 → 清空/恢复原草稿 `prevComposer` 后返回 `cancelled`，保证「取消前未发出、草稿恢复原样」）。
4. 写输入框（不触发发送）：
   - 先记录原输入值 `prevComposer = composerVal(el)` 与当前 `from_me` 匹配计数 `preMatchCount`（见步骤 6）与气泡快照数。
   - `mode` 为 `input`/`textarea`（或 tag 为 `INPUT`/`TEXTAREA`）：使用原生 prototype `value` setter 设置 `el.value = text`，派发 `input`（`InputEvent`，`inputType:"insertText"`，`data:text`）与 `change` 事件。
   - `contenteditable`（或 `isContentEditable`）：`el.focus()` 后设 `el.textContent = text`（换行保留在 textContent），派发 `InputEvent("input", {bubbles:true, cancelable:false, inputType:"insertText", data:text})` 与 `Event("change", {bubbles:true})`。
   - 若设置后 `composerVal(el)` 规范化后为空且 `text` 非空（如某些受控组件回滚了非信任写入）→ 尝试 `execCommand("insertText")` 兜底一次；仍为空 → 返回 `E_INPUT_REJECTED`（不写发送动作）。
5. **写发送前持久化锚点**（原子副作用分界点）：
   - 立即 `await chrome.storage.local` 写 `imSendAct[job_id] = {ts: Date.now(), peer_key, text_hash, state: "sending", env_id}`（清理超过 24h 的旧键，最多保留 200 个）。**必须 `await` 成功落盘后才派发发送事件**——这就是 `cancelled_after_send` 的判定依据。
   - 派发发送动作（选择 `sendButton` 选择器优先，其次 `send` 形如 `button:...`）：
     - 按钮模式：再次核对 `currentPeerKey`（非空且 ≠ `peer_key` → `E_PEER_MISMATCH`），对按钮派发 `pointerdown/mousedown/pointerup/mouseup/click`（`bubbles:true, cancelable:true, composed:true`）不可信序列；按钮找不到 → 返回 `E_SEND_BUTTON_NOT_FOUND`（此时未点击发送，`imSendAct` 标 `state:"not_sent"`，可安全清输入草稿并返回 `E_SEND_BUTTON_NOT_FOUND`，`receipt` 不带或 `state:"failed"`）。
     - `"enter"` 模式：对输入框派发 `keydown` / `keypress` / `keyup`（`key:"Enter", code:"Enter", keyCode:13, which:13, bubbles:true, cancelable:true`）。
   - 派发后立即更新 `imSendAct[job_id].state = "confirming"`。
6. 确认回执（`confirm.strategy`）：
   - 目标规范化哈希 `th` = 对 `redactText(text, redactRules(spec))` 再 `\s+` → 单空格并 `trim` 后的字符串做 `sha256Hex`（`text_hash = "sha256:" + th`）。
   - 注意：气泡 `msgTextOf` 已经用相同 `redactRules` 脱敏并压缩了空白 → 气泡侧同样计算 `redactText(m.text, rules)` + 压缩空白即与 `normForHash(text)` 一致（Python `im_policy.norm_for_hash` 使用与 JS `redactText` **逐字相同的正则与替换顺序**：idcard→`[IDCARD]`、phone→`[PHONE]`、email→`[EMAIL]` 按 `redactRules` 过滤，再 `\s+` → `' '` strip）。
   - `last_outgoing_contains`（默认）：在 `deadline = now + min(15000, max(1000, confirm.timeoutMs || 8000))` 内每 ~150ms（用 `spinUntil`/宏任务让出防后台节流）扫描 `qsa(doc, spec.thread.bubble)`，统计 `from_me` 且规范化文本 `=== normForHash(text)` 的气泡数 `curMatchCount`：
     - 若 `curMatchCount > preMatchCount`（或 `spec.thread.virtualized` 且出现 `ts >= sentAtSec - 5` 且未在发送前 id 集合中的匹配气泡）：取该气泡 `message_id`；继续等待 `stableMs`（默认 600ms）确认气泡持续存在且未被撤回/替换（期间若再次出现不一致的同位置尾部则继续等至 timeout）；稳定后写 `imSendAct[job_id]` `{state:"done", ok:true, result: res}` 并返回 `res = {ok:true, peer_key, message_id, spec_id, spec_version, receipt:{state:"sent", text_hash, chars:text.length, at:nowSec, message_id, preview:summaryText(text,40), evidence:"outgoing_bubble_confirmed"}}`。
   - `composer_cleared`：输入框值清空并持续 `stableMs` → 返回 `ok:true, receipt:{state:"sent", ..., evidence:"composer_cleared"}`。
   - 超时未确认：
     - 若当前输入框值规范化后仍等于 `normForHash(text)`（文本还躺在输入框里根本没发出去）→ `receipt.state = "typed"`，`error/code = "E_SEND_TYPED_NOT_SENT"`，`ok:false, retryable:false`；
     - 否则（输入框已清空但气泡未出现/未确认，或确认回执超时）→ `receipt.state = "unknown"`，`unknown:true`，`error/code = "E_UNKNOWN"`（保留 `reason_detail:"im_send_confirm_timeout"` 供诊断），`retryable:false`。
     - 两种超时都把 `imSendAct[job_id]` 写为 `{state:"done", ok:false, result: res}`。
     - 该结果经 `/result` 回传后：中心 `_step_final_for` 对 `receipt` state ∈ `("unknown","typed")` 或 `unknown:true`（且非 `cancelled`）返回 **`"unknown"`** → `step_transition(..., "unknown")`（非终态）+ `idem_finish(..., ok=False)`（`receipt_state` 为 `unknown`/`typed` → `idempotency.status='unknown'`，**幂等键保留不释放**）；若稍后迟到成功结果到达 `/result`，`JOBS.late` 正常将其落账为 `done_late` → `step confirmed` + `idem_finish` → `idempotency.status='done'`（SPEC-002 F3 闭环）。
7. 取消分界（`_cancelResultFor` 对 `im_send`）：
   - `req.op === "im_send"`：读 `chrome.storage.local.imSendAct[req._job_id]`（`runJob` 在 `_req` 注入 `_job_id = job.id`）：
     - 若有 `entry.result`（页面已完成）：直接返回 `entry.result`（真实完成结果优先于取消）；
     - 若有 `entry` 且 `entry.ts >= jobStartTs - 200` 且 `entry.state ∈ ("sending","confirming")`：返回 `{ok:false, error:"cancelled_after_send", cancelled_after_send:true, unknown:true, phase:"after_act", act_ts:entry.ts, receipt:{state:"unknown", text_hash:entry.text_hash, at:Math.floor(entry.ts/1000), evidence:"send_dispatched_cancel_before_receipt"}}`；
     - 否则（无 `entry` 或早于 `jobStartTs`）：返回 `{ok:false, error:"cancelled", cancelled:true, phase:"before_act"}`。
   - 中心 `_step_final_for` 首分支对 `cancelled_after_send` 返回 `"completed"`，`step_transition` 把 `receipt.state="unknown"` 写进 `receipt_json`，`idem_finish(ok=False)` 使 `idempotency.status='unknown'`（不释放键！），随后调用 `reconcile` 按 `im_read` 定案。
8. `msg_out` 事件（§6 闭环）：
   - `imSend` 在确认 `state="sent"` 时构造事件并调用 `pushOutboxEvents(envId, spec, [ev])`：
     `ev = {event_id: eventIdFor(envId, peer_key, message_id || sha256Hex(text), "msg_out"), env_id, spec_id, peer_key, kind:"msg_out", message_id, ts: 消息气泡ts || 当前秒, observed_at: Date.now()/1000, summary: summaryText(text)}`。
   - 因为 `event_id` 公式与 watch `msg_out`（`eventIdFor(envId, curPeer, m.message_id || sha256Hex(m.text), "msg_out")`）**完全一致**，watch 再扫到同一条我方气泡时同 `event_id` 在扩展 outbox 覆盖、在中心 `INSERT OR IGNORE` 去重 → 中心 `msg_out` 精确一次。即使未订阅 `msg_out` watch，`imSend` 直接推入 outbox 仍保证「发出去的消息有事件留痕」。注意 `envId` 取 `payload.env_id || await getEnvId()`。

## 5. 中心落账联动与对账（Reconcile）

### 5.1 `im_sends` 账本（`im_store.db`）

列：`send_id TEXT PRIMARY KEY`（`snd_<12hex>`）`, draft_id, job_id, env_id, client_id, peer_key, spec_id, spec_version, text, text_hash, dedupe_key, idem_tuple_json, status, receipt_json, error, created, updated, finished_at REAL`。

- `status` ∈ `pending | dispatched | confirmed | unknown | failed | cancelled | needs_reconcile`。
- 状态联动（双保险）：
  1. 事件 hook：`ext_api.py` `_finish(...)` 末尾与 `late(...)` 成功后调用 `_im_policy_on_finish(jid, res, final)`（try/except 包裹，绝不影响主落账），以及 `_Jobs.wait` 超时将 step 置 `unknown` 处调用 `_im_policy_on_timeout(jid)` → 同步 `im_sends.status`（`ok && receipt.state in ('sent','delivered','confirmed')` → `confirmed`；`cancelled_after_send` 或 `receipt.state in ('unknown','typed')` 或 `final=='unknown'` → `unknown`；`final=='cancelled'` → `cancelled`；其它 `ok:false` → `failed`），写 `receipt_json`、`finished_at`；若关联了 `draft_id` 则同步 `send_drafts` 状态（`confirmed`→`sent`，`cancelled`→`cancelled`，`unknown`→`unknown`，其余非成功→`failed`）。
  2. 读取对齐：查询单条/列表 `im_sends` 时若 `status in ('pending','dispatched')` 且 `job_id` 存在，读取 `step_get(job_id)` 的 `status`/`result_json`/`receipt_json` 做一次性惰性校准（处理进程重启或 hook 未覆盖分支）。

### 5.2 对账 `POST /api/ext/im/reconcile`

输入：`{job_id | send_id, limit?, messages?, final?, timeout?}`。
1. 找 `im_sends` 行（`job_id` 或 `send_id` 定位；`404 E_SEND_UNKNOWN` 若无）。
2. 若已是 `confirmed` 且未要求强制重算 → 返回 `{ok:true, state:"confirmed", reconciled:false, already_confirmed:true, receipt}`。
3. 取会话消息列表：
   - `messages` 为调用方提供的数组时直接使用（便于离线/单元对账）；
   - 否则调用中心 `im_store.invoke_primitive({"op":"im_read", "env_id", "peer_key", "limit": limit || 20, "spec_id", "timeout": timeout or 25})` 真只读读取目标页（要求 `im_read` 过 `gate`；失败返回 `409 {"ok":false,"error":"E_RECONCILE_READ_FAILED", "detail":...}`，不改 `im_sends` 与 `idempotency` 状态）。
4. 纯函数判定 `evaluate_reconcile(row, messages, spec)`：
   - 目标哈希 `target_norm = row.text_hash`（去掉 `sha256:` 前缀后比较 hex，或统一用 `norm_for_hash` 字符串相等判定）；只看 `from_me == true` 的消息，且 `m.ts`（若有）不小于 `row.created - 300`（容忍时钟与秒截断偏差）。
   - **命中（`confirmed`）**：存在 `norm_for_hash(m.text, spec) == row_target_norm_str`（直接比较规范化文本字符串，避免任何编码歧义）：
     - 更新 `im_sends.status='confirmed'`、`receipt` 更新为 `{state:"sent", text_hash:row.text_hash, chars:..., at:..., message_id:m.message_id, preview:summaryText(m.text,40), evidence:"reconcile_im_read", reconciled:true}`；
     - 更新 `steps`（若当前 step `status` 不在 `STEP_FINAL` 且不是已 `done_late` 落账，则 `step_transition(job_id, "confirmed", result={ok:true, receipt, reconciled:true})`；若已是 `cancelled` 终态不覆盖 step，但 `im_sends` 可记录 `confirmed`——注意：若 `step.status == "cancelled"` 说明中心确认未派发/发送前取消，页面若出现了消息则以 `im_sends` 为准并返回 `note:"step_cancelled_but_message_found"`）；
     - 释放/完成幂等：`if row.idem_tuple_json: _RS.idem_finish(tuple(...), job_id, {ok:true, receipt}, True)`（`idem_finish` 按 `job_id` 匹配行，将 `unknown` 更新为 `done` 并写入 `result_json`）；
     - 同步 `send_drafts`（若有 `draft_id`）为 `sent`；
     - 补写 `msg_out` 事件（`INSERT OR IGNORE` 到 `events` 表，`event_id` 公式同上，`summary` 脱敏 ≤60 字）；
     - 返回 `{ok:true, state:"confirmed", reconciled:true, message_id, receipt}`。
   - **超窗无匹配（`failed`）**：当满足任一条件——① `body.final` 为真；② 当前时间距 `row.created` 超过 `body.window_s`（默认 `120s`）——且 `mine` 列表非空（已能读到会话气泡）或 `body.final` 显式确认：
     - `im_sends.status='failed'`；
     - 若 step 未终结则 `step_transition(job_id, "failed", result={ok:false, error:"E_SEND_RECONCILE_NOT_FOUND", receipt:{state:"failed", text_hash, ...}})`；
     - `_RS.idem_finish(tuple, job_id, {ok:false, error:"E_SEND_RECONCILE_NOT_FOUND", receipt:{state:"failed",...}}, False)` → `receipt_state` 为 `"failed"` 不在 `("unknown","typed")` → `idempotency.status='failed'`，`create_ex` 对 `st=='failed'` 返回 `replayed`（注意！`create_ex` 对 `st in ("done","failed")` 都会 `replayed:true` 回放首次结果，这符合 I2「同键绝不重复产生副作用」）；
     - 返回 `{ok:true, state:"failed", reconciled:true, reason:"not_found_in_thread"}`。
   - **超窗未至且未确认（保持 `unknown`）**：返回 `{ok:true, state:"unknown", reconciled:false, needs_more_time:true}`，**不改 `idempotency`**（保持 `unknown` 占位）。
   - **相似不一致（`needs_reconcile`）**：存在 `from_me` 消息（优先取最新一条）规范化文本与目标规范化文本满足 `difflib.SequenceMatcher(None, a, b).ratio() >= 0.65` 或公共前缀长度 ≥ 8 但**不完全相等** → `im_sends.status='needs_reconcile'`，写 `todos`（`reason="im_send_needs_reconcile"`, `question` = 脱敏 ≤120 字差异摘要），`idempotency` 保持 `unknown`（禁止盲目重发），返回 `{ok:true, state:"needs_reconcile", reconciled:false, needs_human:true, candidate_preview:summaryText(m.text,40), candidate_message_id}`（相似判定放在精确匹配失败之后、超窗 `failed` 之前执行）。

## 6. SW 重启与故障矩阵映射（衔接 SPEC-002 F1–F8）

| 场景 | 行为与结果 | 幂等键 |
|---|---|---|
| `im_send` 执行前（`pending`）被取消 | `JOBS.cancel` → step `cancelled`，`im_sends` 同步 `cancelled`（未产生任何页面副作用） | 幂等行清理（见下） |

#### 取消/零副作用失败后的幂等行清理规则

`create_ex` 对 `idempotency.status` 为 `done` 或 `failed` 的行都会返回 `replayed`（回放首次结果）。为保证「未发生任何页面副作用的失败/取消可同 `dedupe_key` 干净重提、已越过发送动作点的绝不盲重发」，本规格明确规定：

- **允许清理（删除该行 `idempotency`）**：仅当 `steps` 最终状态为 `cancelled`，或结果属于明确零副作用错误码（`E_FORBIDDEN_TEXT`、`E_LIMIT`、`E_NO_INPUT`、`E_SEND_BUTTON_NOT_FOUND`、`E_NO_SPEC`、`E_SPEC_STALE`、`E_CAP_MISSING`）且未产生 `receipt.state` 为 `unknown/typed/sent` 时，`im_policy` 回调在确认 `idempotency.status == 'failed'` 且该行 `job_id == 本任务 job_id` 后删除该 `idempotency` 行。
- **绝不清理（保持保留）**：一旦结果 `receipt.state ∈ ('sent','unknown','typed')`、或 `error == 'cancelled_after_send'`、或 `ok == true`，幂等行只允许是 `done` 或 `unknown`：前者重提返回 `replayed:true`，后者重提返回 `409 E_UNKNOWN`（引导先 `reconcile`）。

| 故障场景 | 终态链路 | 验收要点 |
|---|---|---|
| F1：已点发送、结果回传前网络/SW 中断，但结果已入 `resultOutbox` | `resultOutbox` 持久化 → SW 恢复后 `_outboxFlush` 回放 `/result` → `complete` 或 `late`（`done_late`）→ step `confirmed`、`im_sends` `confirmed` | 页面消息恰好 1 条；同键重提 `replayed:true` |
| F3：中心 `wait` 超时或页面确认超时先落 `unknown`，随后结果才到 | step 先 `unknown` + `idempotency` `unknown` → 迟到 `/result` `late()` 接受 → `done_late` → step `confirmed` + `idempotency` `done` | 超时窗口内同键重提返回 `E_UNKNOWN`；迟到后重提 `replayed:true`；消息只发 1 次 |
| SW 在 `imSend` 页面执行途中被杀（结果未产生） | 扩展不重发（页面 `imSend` 随上下文销毁终止）；中心 `wait` 超时或 `step` `unknown` → `im_sends` `unknown` → `reconcile` 调 `im_read` 按 `text_hash` 匹配气泡 → `im_sends=confirmed`、`idempotency` 补写 `done` | 消息只发 1 次；`reconcile` 后同键重提 `replayed:true` 不再发送 |
| F8：中心去重被绕过（直接向扩展 SW 发两次同 `req.idem.key` 的 `runJob`） | 扩展 `chrome.storage.local.idem` 第二次命中 → 返回 `replayed:true` | 页面只发 1 次 |
| `im_send` 在 `imOpen` 或确认阶段被取消 | 前段取消：`cancelled`、草稿恢复、页面发送数不变；点击发送后取消：`cancelled_after_send`（step `completed`、`receipt.state='unknown'`）→ `reconcile` 定案 | `before_act` / `after_act` 语义明确 |

## 7. 安全与审计

- 所有新写端点复用 `ext_api.py` 同源/CSRF 守卫（跨源 `Origin` POST → `403`）。
- 日志、`env_events`、`todos`、`msg_out.summary`、`SendReceipt.preview` 一律使用脱敏文本；`peer_id` 在日志中只记哈希前 12 位或不记。`im_sends.text` / `send_drafts.text` 仅存于 `im_store.db`。
- Hub IM 面板扩展「策略与待审批」区块（`id="im-send-card"`、`id="im-drafts"`）：显示默认策略说明与各 env 策略、待审批草稿数、每条 `draft_id` / `env_id` / `peer_key` / 预览文本 / `reason` 与「批准」「编辑批准」（prompt 输入新文本）「驳回」按钮（经 `jpost` 调 `/api/ext/im/approve`），带 `SPEC-004` 标识；Hub 读文本仅供当前管理员在 Hub 页面审阅，不写 URL、不进第三方分析。

## 8. 验收标准（`tests/test_v037_im_send.py`）

- **U 组（不启浏览器）**：
  - `dedupe_key` 必填 `400 E_DEDUPE_REQUIRED`（HTTP 与 `/invoke` 与 `jobs/submit` 三路一致）；`E_CAP_MISSING`（`caps.tools` 不含 `im_send` → `409 E_CAP_MISSING` 且不入队）；`E_SPEC_STALE`（规格版本门禁 409）；`pause_ai` 后 `gate` `E_ENV_STATE` 409 且只读 `im_read` 仍可过 `gate`。
  - 四模式矩阵：`off`→`403 E_IM_SEND_DISABLED`；`draft`/`approve`→`202 drafted:true` 且 `JOBS.queue` 不增长；`auto` 在内容合法且接地通过时创建 `kind='browser'`、`op='im_send'` 的 job（默认 `wait:false` 或短 `timeout` 下轮询回收，测试用短 `timeout` + 后台假扩展回结果或 `wait` 模式）。`policy` 非法值 `400`。
  - `limits` 四项各自精确触发：`maxMsgLen`/`minSendGapMs`/`dailyMaxPerPeer` → `429 E_LIMIT` 带对应 `limit` 字段；`burstMergeMs` → `auto` 也强制 `drafted:true`（`forced_by=="burst_merge"`），`allow_burst:true` 绕过合并窗但受 `minSendGapMs` 约束。
  - 黑名单 `forbid_words` / `forbid_regex` → `422 E_FORBIDDEN_TEXT`；正则编译失败不崩溃。
  - 数字硬值接地：文本数字不在 `grounding`/facts 中 → `auto` 下默认转 `drafted:true`（`reason=="number_ungrounded"`）并写入 `todos`（`reason="im_send_ungrounded"`）；`ungrounded_action="reject"` → `422 E_NUMBER_UNGROUNDED`；`grounding` 命中或 `(env_id,peer_key)` facts 命中 → 放行（`auto` 下发入队）；**跨 peer 事实不接地**（peer B 有 88，peer A 发 88 被拦）。
  - 草稿 `approve` / `edit` / `reject`：审批时重检 `limits` 与黑名单；`reject` 后状态 `rejected` 且无 job；重复审批 `409 E_DRAFT_NOT_PENDING`；草稿超 TTL 变 `expired`。
  - 对账纯函数/端点（`messages` 显式传入）：精确命中 → `confirmed` + `im_sends` + `idempotency` 变 `done`；相似文本（ratio≥0.65 但不同）→ `needs_reconcile` + `todos` + 幂等保持 `unknown`；`final:true` 且无匹配 → `failed`；未超窗无匹配 → 保持 `unknown` 且幂等不动；已 `confirmed` 幂等返回 `already_confirmed`。
  - 规格校验：`input` 非法 `mode`/`send`/`confirm.strategy` 拒收；`im_demo.json` 保持 `version=1, min_version=1` 原 sha 不变（M3 测试兼容）；`caps.spec_versions["SPEC-004"]==1` 源码校验；`im_sends`/`send_drafts`/`send_policies` 三表在隔离 `BP_IM_STORE_DB` 中建出；Hub HTML 含 `id="im-drafts"`；`im_store.handle_get` `/api/ext/im/status` 保留 `read_only: True`。
  - CSRF：带 `Origin: https://evil.example` 的 `/api/ext/im/send`、`/approve`、`/policy`、`/reconcile` POST → `403`。

- **E2E 组（真 Chrome 加载未打包扩展 + 本地合成 IM 页，单 Chrome 顺序执行）**：
  - 环境准备：扩展加载、`dash` 指向本地测试 Hub、`envLabel` 独立、`caps.tools` 含 `im_send` 与 `SPEC-004:1`（`E1`）。
  - 测试规格：上传独立测试规格 `im_send_mock`（`min_extension:"0.37.0"`, `input.selector:"#composer"`, `send` 支持 `enter` 或 `button:.send-btn` 变体，`thread` 对齐 mock 页 `.msg`/`.msg-text`/`data-id`/`.mine`），`im_list` 等只读仍正常。
  - 策略默认 `approve`：`im_send` 未配置策略返回 `drafted:true` 且 mock 发送数不变（`E2`）。批准后（`approve`）真正发到 mock 页 → `receipt.state=="sent"`、`text_hash` 与 Python 端 `norm_for_hash` 一致、`receipt` 不含明文手机号、`steps` 终态 `confirmed`、`im_sends` `confirmed`、中心 `events` 收到 `msg_out`（含 watch 同时开启也不重复，`E3`–`E6`）。
  - 双输入模式：`send="button:.send-btn"` 点按钮发出与 `"enter"` 发出均 `ok:true`（`E7`）。
  - `limits` 页面/策略拦截生效（`E8` 单位/联调）；数字接地与黑名单端到端（`E9`–`E10`）。
  - F3 式中心超时→迟到→对账：调 `/im/send` 带 `timeout:3` 且 mock 页设置 `confirmDelayMs=7000`（气泡延迟 7s 出现，页面确认超时 `timeoutMs:12000`）→ 中心 3s 超时返回 `unknown`/超时结果、step `unknown`、`idempotency` `unknown`、此时同 `dedupe_key` 再发返回 `409 E_UNKNOWN` 且页面不多发；等气泡出现并回传（若扩展内部确认在 12s 内完成，扩展正常回传 `/result` 走 `late` → `done_late`/`confirmed`）→ step `confirmed`、`im_sends` `confirmed`、同键再发 `replayed:true` 页面仍只发 1 次（`E11`–`E14`）。
  - F1 式 `resultOutbox` 回放：Hub 侧对 `/result` 临时返回 503（只拦 `POST /api/ext/jobs/*/result`，不影响轮询与事件）→ `/im/send` `auto` 发送成功（页面已发 1 条，结果卡进扩展 `resultOutbox`）→ `Target.closeTarget` 杀掉 SW（模拟回传前崩溃）→ 校验 `resultOutbox` 有条目、中心尚未 `confirmed` → 经 `options.html` 唤醒新 SW 并解除 503 → 自动回放 → step `confirmed` / `im_sends` `confirmed` / 页面该消息仍只 1 条 / 同键重提 `replayed:true`（`E15`–`E20`）。
  - SW 在 `imSend` 执行途中被杀 → `reconcile` 真实 `im_read`：mock 页把 `confirm.timeoutMs` 配大到 20s 且气泡正常发出（如 3s 后出现），在点击发送后立刻 `Target.closeTarget` 杀 SW → 唤醒 SW → 旧 job step `unknown`、`idempotency` `unknown`（页面消息实际已发 1 条）→ 调 `POST /api/ext/im/reconcile {job_id}`（内部真跑 `im_read`）→ 返回 `state:"confirmed"` 且 `im_sends` `confirmed`、`idempotency` `done` → 同键重提 `replayed:true`、页面该文本仍恰好 1 条（`E21`–`E26`）。
  - 取消两段语义：① `imOpen` 拉长（mock 列表 500 项虚拟滚动目标在远端或 `stableMs` 较大）期间 `POST /api/ext/jobs/cancel`（或 `/jobs/<jid>/cancel` 既有路由）→ `cancelled`（`before_act`）、mock `sent` 计数不增、输入框草稿恢复（`E27`–`E28`）；② mock 页 `confirmDelayMs` 拉长到 6s（发送动作已派发、气泡尚未出现）时取消 → 结果为 `cancelled_after_send`（`receipt.state=="unknown"`，step `completed`），随后 `reconcile`（可传 `final:true` 等气泡出现后，或等气泡出现后 `reconcile`）→ `confirmed`，且未确认前同键重提被拒 `E_UNKNOWN`（`E29`–`E33`）。
  - 扩展第二道闸 F8：在 SW 上下文直接 `runJob` 两次携带同一 `request.idem = {key:"idem-e2e-f8-test", write:true}` 且 `op:"im_send"` 的伪造 job → 两次都 `ok:true`，第二次 `replayed:true`，mock 页只发 1 条（`E34`）。
  - `enter` 与 `button` 混发、PII 手机号文本 `text_hash` 与 `msg_out.summary` 均不含原始手机号（`E35`）。CSRF 403（`E36`）。Hub 页面含 `id="im-drafts"`（`E37`）。

## 变更记录

- `v1 · 2026-12-23 · 初版定稿 SPEC-004（M4 v0.37.0）：定义 input/limits、策略四模式（默认 approve）、黑名单与数字硬值接地（严格按 env_id+peer_key 隔离）、草稿与审批 API、im_sends 账本、text_hash 与 Python/JS 完全一致的脱敏规范化、双道幂等与取消分界（imSendAct/imSendCancel）、超时 unknown→迟到 done_late 与 reconcile 对账契约 · 承接 SPEC-003 im_send 留口，确保默认安全不自动发消息`
v1.1 · 2026-12-23 · 顶部状态更新为已随 v0.37.0 发布，并同步 `.github/workflows/ci.yml` 与测试入口（策略契约不变） · 与实现/发布状态对齐
