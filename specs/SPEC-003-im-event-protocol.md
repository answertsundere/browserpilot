# SPEC-003 — IM 事件协议：归一化模型、规格与适配器边界、可靠事件通道

状态：M0 规格稿 v1（2026-12-23）；只读原语与事件通道已在 v0.36.0 实现。上游：`SPEC-001`（身份/门禁）、`SPEC-002`（状态机/回执）。
实现目标：v0.34.0（只读：`im_map/list/open/read/watch/sync`）→ v0.35.0（`im_send` + 策略）→ v0.36.0（平台专项）。行号取自开源仓提交 `d930836`，函数名为权威。

## 1. 目标 / 非目标

**目标**
1. 引擎平台无关：列表遍历、虚拟滚动、消息归一化、发送确认状态机、事件去重全部在通用层。
2. 平台差异只经两种载体：**JSON 规格**（选择器/URL/滚动/输入/限制）与**可选平台适配器**（身份解析、消息 ID、发送确认、系统事件）。
3. 事件通道可靠：SW 回收、浏览器重启、中心不可达、页面重载、虚拟列表卸载、重复上报——全部有确定行为。
4. 买家级上下文隔离，事实卡持久化并带来源。

**非目标**：自动回复策略细节（v0.35 规格另立 SPEC-004）；任何平台在 M4 前的写操作。

## 2. 分层与边界

```text
IMEngine（通用，扩展内置）
├── 列表遍历：滚动策略 scroll_until(stable | found(peer_key) | maxPages)
├── 消息归一化：Peer / Thread / Message / Event
├── 发送确认状态机：typed → sent → delivered
├── 事件去重：event_id = sha256(env_id, peer_key, message_id, kind)
└── 限速：minSendGapMs / maxMsgLen / burst 合并
JSON Spec（extension/page_specs/im_<platform>.json，热加载，版本号 spec.version）
Platform Adapter（可选；extension/im_adapters/<platform>.js，随扩展包发布，白名单导出）
```

**适配器硬规则**：只允许导出 `resolvePeerKey(el, spec)`、`resolveMessageId(el, spec, ctx)`、`confirmSend(page, spec, text)`、`parseSystemEvent(el, spec)` 四个纯函数；**不得远程下发 JS**（与飞轮「只下发签名 JSON 配方」红线一致），适配器随扩展版本发布并经 `caps.spec_versions` 声明。

**何时需要适配器（判定表）**

| 能力 | 仅 JSON 够用 | 需要适配器 |
|---|---|---|
| `peer_key` | 元素有稳定 `data-*`/`href` 属性 | 仅显示名（WhatsApp 联系人改名）、需从 URL/内存映射解析 |
| `message_id` | 气泡带 `id`/`data-id` | 无 id、连续重复文本（DOM 文本+时间哈希不可靠） |
| 发送确认 | 最后我方气泡含文本即可 | 本地待发送气泡与已发送外观相同（WhatsApp 勾号）、需读平台状态属性 |
| 已读/未读 | 角标文本 | 置顶/归档/免打扰语义各异 |
| 系统事件 | 无 | 「对方撤回」「订单卡片」等 |

## 3. 归一化模型

```json
Peer    { "peer_key": "<stable>", "name": "张三", "unread": 2, "last_text": "...", "last_ts": 1734..., "pinned": false }
Thread  { "peer_key", "messages": [Message], "has_more": true, "loaded_span": [ts0, ts1] }
Message { "message_id": "<stable per env>", "peer_key", "from_me": false, "text": "...",
          "ts": 1734..., "kind": "text|image|file|system|order_card", "raw_hint": "..." }
Event   { "event_id", "env_id", "spec_id", "peer_key", "kind": "msg_in|msg_out|unread|peer_added|peer_removed|system|error",
          "message_id?", "ts", "observed_at", "summary" }
SendReceipt（见 SPEC-002 §6）
```

- `Message.text` 最长 2,000 字，超出截断并标 `truncated:true`；图片/文件只带类型与文件名，不带内容。
- `Event.summary` 用于 Hub/墙/钉钉：≤ 60 字，手机号/邮箱正则脱敏。

## 4. 规格文件 schema（草案）

```json
{
  "id": "im_1688", "label": "1688 询价", "kind": "im", "version": 1, "min_extension": "0.34.0",
  "urlPattern": "air\\.1688\\.com|work\\.1688\\.com",
  "frame": { "selector": "iframe[src*='wangwang']", "waitFor": "body" },
  "list": {
    "item": ".conversation-item",
    "peerKey": { "strategy": "attr", "attr": "data-peer", "adapter": null },
    "name": ".name", "unread": ".unread-badge", "last": ".last-msg",
    "virtualized": true, "scroll": { "container": ".list", "step": 600, "stableMs": 500, "maxPages": 20 }
  },
  "thread": {
    "bubble": ".msg", "fromMe": "self:has(.mine)", "text": ".content",
    "messageId": { "strategy": "attr", "attr": "data-id", "adapter": null },
    "stableMs": 600, "loadMore": "scroll:top"
  },
  "input": {
    "selector": "[contenteditable]", "mode": "contenteditable|input|textarea",
    "send": "enter|button:.send-btn",
    "confirm": { "strategy": "last_outgoing_contains|adapter", "stableMs": 800 }
  },
  "watch": { "target": ".list|.thread", "mutation": "childList|subtree|characterData" },
  "limits": { "minSendGapMs": 8000, "maxMsgLen": 500, "burstMergeMs": 15000, "dailyMaxPerPeer": 40 },
  "privacy": { "forbidSelectors": ["input[type=password]"], "redact": ["phone", "email", "idcard"] }
}
```

现有 `page_specs`（`sw.js:1233–1252` 的 `loadPageSpecs` 只读内置 JSON 并按 URL 匹配）**复用其注册与匹配机制**；`kind: "im"` 的规格由 IMEngine 消费，不走表格抽取路径。规格可由中心 `GET /api/ext/im/specs` 拉取覆盖（签名校验沿用飞轮 `sha256 + HMAC`），`caps.spec_versions` 上报已加载版本。

## 5. 原语契约

| 原语 | 只读 | 输入 | 输出 | 失败码 |
|---|---|---|---|---|
| `im_map` | 是 | `{tab_id?, spec_id?}` | 候选选择器命中率、frame 信息、虚拟列表迹象、输入框类型；不返回消息正文（只计数） | `E_NO_SPEC`, `E_FRAME` |
| `im_list` | 是 | `{spec_id, search?: "", limit?: 50}` | `Peer[]`；虚拟列表按需滚动，命中 `search` 即停 | `E_LIST_STUCK`（滚动 3 页无新增） |
| `im_open` | 是 | `{spec_id, peer_key}` | `{ok, peer_key, thread_ready_ms}`；等待 `thread.stableMs` | `E_PEER_NOT_FOUND`, `E_THREAD_UNSTABLE` |
| `im_read` | 是 | `{spec_id, peer_key, limit?: 30, before_ts?}` | `Thread` | `E_PEER_NOT_FOUND` |
| `im_send` | **否** | `{spec_id, peer_key, text, dedupe_key}` | `{ok, receipt, message_id?}`；受 SPEC-002 状态机与幂等约束 | `E_INFLIGHT`, `E_CANCELLED`, `E_UNKNOWN`, `E_LIMIT` |
| `im_watch` | 是（订阅） | 由 `watch_set` 控制消息设置，不是 job | 不占 per-env 串行槽 | — |
| `im_sync` | 是 | `{spec_id, peer_key}` | 按 cursor 补拉 `Event[]` 并对账（SPEC-002 §6） | — |

调用入口：`page_ops.js` 在 `return { ok: false, error: "unknown page op: " + op };`（L2306）前新增 `op === "im_*"` 分支；`sw.js _browserOp` 新增对应 `case`。`im_send` 的 `dedupe_key` 必填，中心与扩展两侧校验。

## 6. 可靠事件通道

```text
页面观察（ISOLATED content script，MutationObserver per watch.target）
  → 直接写 chrome.storage.local.outbox（内容脚本可写；SW 被回收不丢）
     event_id = sha256(env_id, peer_key, message_id, kind)；同 id 覆盖不追加
  → SW（alarms + 事件唤醒）批量 POST /api/ext/im/events { env_id, gen, events[≤50] }
  → 中心校验 gen、INSERT OR IGNORE im_events(event_id PRIMARY KEY)，返回 { ack: [event_id...], cursor }
  → SW 删除已确认；失败/超时保留，指数退避 5s→60s
  → 断线恢复后按 cursor 续传；中心 GET /api/ext/im/events?since=<cursor> 供对账
兜底：im_sync 轮询（默认 120 s）覆盖 MutationObserver 看不到的虚拟列表区与后台标签节流
```

订阅控制：`env.watch = { "<spec_id>": { "peers": "*" | [peer_key], "kinds": ["msg_in","unread"] } }`，通过 `jobs/next` 的 `watch_set[{op:"set"|"clear", spec, peers, kinds}]` 下发；页面重载后内容脚本从 `chrome.storage.local.watch` 恢复订阅。

去重三层：扩展 outbox `event_id`；中心 `INSERT OR IGNORE`；模型侧 `im_read` 以 `message_id` 去重。

## 7. 上下文与事实卡

- `conversation_id = "im:{env_id}:{peer_key}"`；`_conversations`（`ext_api.py:719–740`，内存、>300 淘汰）只作短期上下文，**不作事实库**。
- `im_store.db`：
```sql
CREATE TABLE peers ( env_id, peer_key, name, first_seen, last_seen, facts_json, PRIMARY KEY(env_id, peer_key) );
CREATE TABLE facts ( id INTEGER PRIMARY KEY, env_id, peer_key, kind TEXT, value TEXT, source_event_id TEXT, confidence REAL, created REAL, updated REAL );
CREATE TABLE events ( event_id TEXT PRIMARY KEY, env_id, spec_id, peer_key, kind, message_id, ts, observed_at, summary );
CREATE TABLE streams ( env_id, spec_id, cursor INTEGER, updated REAL, PRIMARY KEY(env_id, spec_id) );
CREATE TABLE todos ( id INTEGER PRIMARY KEY, env_id, peer_key, reason, question, created, status DEFAULT 'open' );
```
- 事实卡字段：`{sku, qty, quoted_price(只读自数据接口), requirements, deadline}`，每条带 `source_event_id` 与 `updated`。
- 每轮模型上下文只注入当前 `peer_key` 的事实卡与最近 30 条消息；验收：买家 A 的报价数字在买家 B 的上下文出现次数 = 0。

## 8. 数据边界

- IM 正文、`Event.summary` 原文不进入 `fixtures/`、`trace-*.jsonl`、飞轮池、共享墙；`needs_human` 推送只带 `question` + 裁剪图（继承 `fleet-protocol.md:29,46`）。
- 规格里 `privacy.redact` 在 `im_list/im_read` 返回前执行；`forbidSelectors` 命中的元素不进快照。
- 保留期：事件 30 天、事实卡 180 天、`raw_hint` 不持久化。

## 9. 验收

- V1 mock IM 页（含虚拟列表 500 会话、`contenteditable`、异步重绘、连续重复消息、未渲染会话）：`im_list` 命中第 480 个会话；`im_read` 重复文本消息 `message_id` 不冲突。
- V2 3 Chrome 实例：A 页面新消息 → 中心 `im_events` ≤ 2 s 收到；SW `reload()` 后 outbox 不丢；中心停 60 s 再恢复，事件按 cursor 全部到达且无重复（`COUNT(*) = COUNT(DISTINCT event_id)`）。
- V3 版本门禁：`caps.spec_versions.im_demo < spec.min_version` 的终端被派 `im_*` 返回 `E_SPEC_STALE`。
- V4 只读性：`im_map/list/open/read/watch/sync` 执行前后页面 `document.activeElement`、输入框内容、网络 POST 计数均不变。
- V5 `im_send`（mock）：正常 → `receipt=sent`；点击后 SW 被杀 → F1 路径；重复键 → `replayed`；`limits` 超限 → `E_LIMIT`。
- V6 隔离：V7 验收中的「A 的价格不出现在 B 上下文」。
- V7 `im_map` 对真实 1688 只读测绘产出 `im_1688.json` 草稿（零点击零输入，仅 `.122` 或 171 终端已登录卖家号的浏览器）。

## 10. 开放问题

- Q1 `im_watch` 在后台标签被 Chrome 节流（定时器 ≥ 1 s）是否影响 ≤ 2 s 目标；必要时后台模式要求 `background_capture` 终端或 `chrome.tabs` 激活一次。
- Q2 WhatsApp Web 的 `message_id` 无稳定属性时适配器方案（读取 React fiber key 是否违反「不读页面内存」纪律）。
- Q3 事实卡是否需要多买家合并（同一买家多账号）—— 首版不合并。

## 变更记录

- `v2 · 2026-12-23 · im_send 由 M3 硬拒绝转为 M4 策略门禁开放（默认策略 approve，详见 SPEC-004）；E_IM_SEND_DISABLED 仅在策略 off 等情形返回；V5 验收细则指向 SPEC-004 §8 · 承接 M4（v0.37.0）实现`
