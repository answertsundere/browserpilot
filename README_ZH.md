<div align="center">

# BrowserPilot

**你自己的 Chrome，你自己的模型。教会一次，0 Token 无限复用。**

跑在 **Chrome 侧边栏**里的本地优先 AI 运营助手：既能像人一样点击（或走原生 CDP 真实输入），也能把跑通的一次流程编译成 **0 模型 Token** 的确定性技能；遇到平台硬风控时，**先替你踩刹车**，而不是把账号点进封禁。

[![Release](https://img.shields.io/github/v/release/answertsundere/browserpilot?style=flat-square&color=2563eb)](https://github.com/answertsundere/browserpilot/releases)
[![License: MIT](https://img.shields.io/github/license/answertsundere/browserpilot?style=flat-square&color=16a34a)](LICENSE)
[![CI](https://github.com/answertsundere/browserpilot/actions/workflows/ci.yml/badge.svg)](https://github.com/answertsundere/browserpilot/actions/workflows/ci.yml)
[![Manifest V3](https://img.shields.io/badge/Chrome-Manifest%20V3-4285F4?style=flat-square&logo=googlechrome&logoColor=white)](https://developer.chrome.com/docs/extensions/develop/migrate)
[![Python stdlib](https://img.shields.io/badge/后端-Python%203.10%2B%20纯标准库-0ea5e9?style=flat-square&logo=python&logoColor=white)](#-两分钟快速开始)

[English](README.md) · **中文文档** · [**⬇ Windows 免装 Python 一键包**](https://github.com/answertsundere/browserpilot/releases/latest) · [快速开始](#-两分钟快速开始) · [更新日志](CHANGELOG.md) · [问题反馈](https://github.com/answertsundere/browserpilot/issues)

<br>

[![BrowserPilot 真实录屏演示](docs/demo/browserpilot-demo.gif)](https://github.com/answertsundere/browserpilot/releases/download/v0.31.0/browserpilot-demo.mp4)

*Chrome 实机录制：① 自然语言搜索并采集分页数据 → ② 一键编译为确定性技能 → ③ **0 Token 回放**（全程 0 次模型调用）→ ④ 硬风控页面触发**瞬时熔断 + 20 分钟站点冷却锁**。[**▶ 观看高清 MP4（24 秒，2.2 MB）**](https://github.com/answertsundere/browserpilot/releases/download/v0.31.0/browserpilot-demo.mp4)*

</div>

---

## 为什么不用普通的「截图点鼠标」Agent？

很多浏览器 Agent 演示视频很炫，真放到你自己的店铺号、后台号上跑，不是被滑块和软封禁追着跑，就是死循环重试把请求配额打爆。BrowserPilot 的设计原点只有一句话：**跑在你真正在乎的账号上**。

| 维度 | 云端浏览器 / 纯视觉 Agent | **BrowserPilot** |
|---|---|---|
| **运行位置与登录态** | 远端容器浏览器——你要么交出 Cookie，要么在别人的服务器上扫码登录 | **你自己的 Chrome 侧边栏**——Cookie、密码、登录态永远留在本机 |
| **输入拟真度** | 固定 JS `.click()`（0ms 按压、`isTrusted: false`）或脆弱像素坐标 | **双层输入引擎**：L1 拟人 DOM（轨迹移动 + 55–115ms 按压 + 安全区偏心点）/ L2 **CDP 原生输入**（`isTrusted: true`、中文走 `insertText`） |
| **重复执行成本** | 每次重跑都要重新烧一遍视觉大模型 Token | **Trace-to-Skill 2.0**：跑通一次即可编译成技能，回放 **0 Token**；哪一步选择器坏了只修哪一步并热写回 `skills.json` |
| **遇到反爬硬风控** | 继续对着滑块/处罚页猛点，直到账号被限 | **软硬风控分级**：软滑块礼貌交给你滑；硬风控（`punish` 跳转 / 限制访问横幅）→ **立即熔断、断开 CDP、锁死站点冷却**，模型没有解锁工具，只有人工能解 |
| **接口捕获方式** | 在 `MAIN` world 里 Hook `XMLHttpRequest`（页面风控脚本可检测、可覆盖） | **NetGuard `chrome.webRequest` 被动抓包** + **ISOLATED world 同源 `fetch` 重放**——零 MAIN world 全局变量、零网络函数 Hook |
| **部署门槛** | Docker / Playwright / 浏览器二进制 / 云 API Key 一堆配置 | **Windows 单文件 `.exe`**（解压双击 `start.bat`）或 **纯 Python 标准库**（`python server/standalone.py`，**不用 pip install 任何东西**） |

---

## 🚀 两分钟快速开始

只需要两样东西：跑在 `127.0.0.1:18765` 的本地小后端，加上解压加载的 Chrome 扩展。

### 方式 A：Windows 免装 Python 一键包（推荐给运营和非开发同学）

1. 从 [**v0.31.0 发布页**](https://github.com/answertsundere/browserpilot/releases/tag/v0.31.0) 下载 **`browserpilot-full-0.31.0.zip`**，解压到一个不含特殊权限的目录（比如 `D:\browserpilot`）。
2. 双击 **`start.bat`**：它会启动内置的 `browserpilot-server-windows-x64.exe`（监听 `http://127.0.0.1:18765`）并自动打开本地管理后台 Hub。
3. 打开 Chrome：
   - 地址栏输入 `chrome://extensions`，打开右上角 **开发者模式**。
   - 点左上角 **加载已解压的扩展程序**，选中刚解压目录里的 **`extension`** 文件夹。
4. 点 Chrome 右上角工具栏的 **BrowserPilot 图标**（可点图钉固定），在侧边栏直接说话让它干活。

> 压缩包内同时附带 `start.sh`（Linux）与 `start-mac.command`（macOS）脚本。

### 方式 B：从源码启动（纯 Python 标准库，零依赖安装）

要求：**Python 3.10+**、**Chrome / Chromium 116+**（Edge、Brave 等 Chromium 系浏览器同样可用）。

```bash
git clone https://github.com/answertsundere/browserpilot.git
cd browserpilot

# OpenAI 兼容接口（OpenAI、DeepSeek、Kimi、通义千问、vLLM、LM Studio 等）
export OPENAI_BASE_URL=https://api.openai.com/v1
export OPENAI_API_KEY=sk-你的Key
export OPENAI_MODEL=gpt-4.1-mini

python server/standalone.py
```

Windows PowerShell 写法：

```powershell
$env:OPENAI_BASE_URL = "https://api.deepseek.com/v1"   # 或 https://api.openai.com/v1 等
$env:OPENAI_API_KEY  = "sk-你的Key"
$env:OPENAI_MODEL    = "deepseek-chat"
python server/standalone.py
```

也可以直接用命令行参数启动，或者启动后在 **扩展选项 → AI 模型与技能** 里填（保存即热更新 `/api/ext/config`，**不用重启 Python**）：

```bash
# DeepSeek 示例（ai_url 写不带 /v1 的域名也会自动补全）
python server/standalone.py --ai-url https://api.deepseek.com --api-key sk-你的Key --model deepseek-chat --protocol openai

# 本机 Ollama（原生 Ollama 协议）
python server/standalone.py --ai-url http://127.0.0.1:11434 --protocol ollama --model qwen2.5:14b
```

启动后在 `chrome://extensions` 开启开发者模式 → **加载已解压的扩展程序** → 选择仓库下的 `extension` 目录即可。

### 上手先跑这三件事

1. **侧边栏直接下指令**（确认侧边栏顶部显示已连接到 `http://127.0.0.1:18765`）：
   > *在这个商城页面搜索「无线键盘」，把第一页前 10 个商品的价格和库存整理成 Excel 表格给我。*
2. **编译成确定性技能**：回答底部点 **🧬 编译为技能**。下次换关键词直接 `/skill 无线鼠标` 或在保存的工作流卡片点 **0 Token 直跑**，全程不再消耗大模型 Token，除非某一步定位失效才会触发自愈。
3. **打开本地 Hub**：浏览器访问 `http://127.0.0.1:18765/api/ext/hub`，查看实时执行轨迹、问题库、SOP、**⚡ 确定性技能库**和 **📡 事件哨兵**。

---

## ✨ 核心能力一览

### 🧬 Trace-to-Skill 2.0：会自愈的 0 Token 确定性回放
- **多来源编译**：从对话工具轨迹（`compile_conversation`）、录制步骤（`from_record` / `from_steps`）或磁盘 trace JSONL（`compile_trace`）一键编译。
- **参数槽位自动识别**：把输入值提升为 `{{keyword}}` 等参数槽，支持自然语言 `key=value`、引号短语和数字 ID 自动绑定。
- **单步局部自愈 + 热写回**：网站改版导致某一步点不到时，先用定位器备选链重试，再让高速小模型（`model_heal` / `model_fast`）只修这一步（最多 3 轮小工具集），修好后原子写回 `skills.json` 并记录变更历史，从下一步继续回放；彻底修不好才把完整上下文交给主模型接管，绝不从头重跑。
- **密码与滑块断点续跑**：遇到密码框或活体滑块时保存精确步骤游标（`_CHECKPOINTS`），你在页面完成操作后点一下「继续」就从断点接着跑。

### 🛡️ 双层输入引擎与防封护栏（v0.31.0 重磅升级）

| 模块 | 能力说明 |
|---|---|
| **L1 拟人 DOM（`backend: "dom"`）** | 普通网站默认走这层，**无调试器黄条**。模拟指针曲线轨迹、**55–115ms 按压间隔**、落在控件 25%–75% 安全区内的偏心坐标（部分遮挡时自动切换 `alt_point` 备选点），保留指针移动事件序列。 |
| **L2 CDP 原生输入（`backend: "cdp"`）** | 通过 `chrome.debugger` 发送 `Input.dispatchMouseEvent` / `Input.insertText` / `Input.dispatchKeyEvent`，事件 **`isTrusted: true`**。中文输入统一走 `Input.insertText`（绝不用 `dispatchKeyEvent` 逐字打中文），`Ctrl+A` 等组合键不会把 `a` 重复敲进去，且**全程零 `Runtime.*` 调用**。会话池按 tab 单飞 attach、空闲 `cdpIdleSec` 秒后自动 detach；**attach 稳定后重新测量坐标**（补偿调试器提示条压缩视口高度导致的坐标偏移）；遇到 F12 DevTools 已占用调试器时自动降级回 L1 并标注 `cdp_fallback: true`。 |
| **强风控站点 Stealth 模式** | 内置 `stealthDomains`（`taobao.com`、`tmall.com`、`alipay.com`、`alimama.com`）+ 设置页自定义 `stealthDomainsExtra`（保存即生效，无需重启）。命中页面做到：**零接管光晕 DOM**（改用扩展图标角标显示状态）、**零 MAIN world Hook 与全局变量**（`api_sense.js` 改为 `chrome.scripting.registerContentScripts` 动态注册，用 `excludeMatches` 把自定义 Stealth 域名在运行时同样排除掉）、**默认走 L2 CDP 原生输入**并在批操作中自动加入节拍间隔。 |
| **NetGuard 被动网络感知** | 用 `chrome.webRequest` 在后台被动观察请求，**完全不碰页面的 `XMLHttpRequest` 和 `fetch`**。实时统计在途 XHR/fetch 让 `waitready` 网络空闲判断更准；执行 **单标签每分钟请求配额保护**（`quotaPerMin` 默认 180，超量拦截批量重放）；捕获脱敏只读请求模板供 `browser_api` 在 **ISOLATED world 发起同源 `fetch` 重放**（自动带 Cookie，token/sign/手机号自动脱敏，非只读 URL 拒绝，POST 查询需显式 `allow_post: true`）。 |
| **软硬风控分级 + 硬冷却锁** | 快照 `capabilities.risk_level` 输出 `none` / `soft` / `hard`。**软风控**＝活体滑块/验证弹窗 → 走原有礼貌人工接管。**硬风控**＝`_____tmd_____`/`/punish` 处罚跳转或「【安全提示】…限制访问 / 异常访问行为」横幅 → **立即对当前 host 写入冷却锁**（`hardCooldownMin` 默认 20 分钟，持久化在 `chrome.storage.session`）、**自动断开 CDP**、拦截 `click`/`type`/`key`/`eval`/`api` 重放（只读 `snapshot`/`extract`/`tabs` 放行）、**`run_chat` 当场 `break` 熔断**（不再让模型反复重试烧 Token），侧栏渲染红色**冷却保护卡**（实时倒计时 + 唯一人工按钮「我已了解风险 · 解除冷却并继续」）。**模型没有任何工具可以解除冷却锁**。 |

### 📡 Event Sentinel 事件哨兵：7×24 小时浏览器本地盯盘
- 监控规则绑定到指定的在线浏览器 `client_id`（或 `agent_id` 标签路由），Cookie 和登录态不出浏览器。
- 用后台静默临时标签（或复用已打开的同源标签，**绝不抢前台焦点**）定时读取 CSS 选择器或正文文本。
- 4 种条件：`change`（内容变化）、`contains`（包含关键词）、`not_contains`（关键词消失）、`regex`（正则匹配）；关键词类均为 **False→True 上升沿触发**（持续满足不刷屏），间隔 30 秒起。
- 触发时点亮浏览器扩展图标红色「警」角标（30 秒）并写入告警历史；勾选「自动执行预案」可命中后自动跑一段指令或 `/skill` 确定性技能。

### 🔌 API Sense Replay 接口重放（第 18 个工具 `browser_api`）
- 自动记录页面自己发出的只读 XHR/fetch 模板，剔除 `Cookie`、`Authorization`、`sign`、`token` 请求头与敏感参数。
- 替换 `page` / `pageSize` 参数按 300–3000ms 间隔重放 1–10 页，遇 `401/403`、登录跳转或非 JSON 立即熔断；响应自动脱敏。
- Stealth 站点上自动切换到 **NetGuard 模板 + ISOLATED `fetch`**，不留 MAIN world 痕迹。对每次请求带动态 HMAC 签名的接口（如 `mtop` sign）不盲重放，回退 DOM 抽取或模型操作。

### 📊 有依据的操作与交付物
- **前后页面指纹探针**（URL、标题、表单值、DOM 签名）+ 顶层弹窗分析：提交、支付、删除等**非幂等点击绝不盲目重试**；失败自动截图与遮挡目标提示。
- **真实交付文件**：HTML 分析报告、`.xlsx` 表格（内置纯标准库 OOXML 生成器兜底；装有 `openpyxl` 或运行打包版 `.exe` 时自动输出带表头样式与冻结窗格的精排表格）、SVG 折线图（直线段连接），以及本地 Hub 集中管理。
- **三档安全模式**：`readonly`（只读）、`confirm`（敏感步骤人工确认）、`auto`（护栏内自主执行），侧边栏一键切换，也可一键 **停止** 当前所有操作。

---

## 🧱 系统架构

```
┌──────────────────────── Chrome（你的浏览器档案，你的 Cookie）──────────────────────┐
│  侧边栏 (sidepanel.js)  ── SSE ──┐                                                  │
│  后台 Service Worker (sw.js)     │   chrome.runtime.sendMessage / chrome.scripting │
│    ├─ L1: page_ops.js (ISOLATED) │   ├─ NetGuard (webRequest) · 零 MAIN Hook       │
│    ├─ L2: CdpInput (cdp_input.js)│   └─ api_sense.js (MAIN，非 Stealth 域才注入)    │
│    └─ 任务队列 (client_id 绑定)  │                                                  │
└──────────────────────────────────┼──────────────────────────────────────────────────┘
                                   │ HTTP + SSE（127.0.0.1:18765，Origin 白名单防护）
┌──────────────────────────────────▼──────────────────────────────────────────────────┐
│  server/standalone.py（纯标准库 ThreadingHTTPServer，默认只绑 127.0.0.1）             │
│    ├─ ext_api.py         18 个工具 · 确认门 · run_chat 主循环 · 硬风控熔断            │
│    ├─ skill_engine.py    Trace-to-Skill 2.0 编译 / 槽位绑定 / 单步自愈                │
│    ├─ sentinel.py        事件哨兵边沿触发规则与后台巡检派发                           │
│    ├─ hub_studio.py      本地 Hub 管理台（/api/ext/hub）                             │
│    └─ artifact_studio.py HTML / XLSX（纯标准库 OOXML 兜底）/ SVG 交付物               │
└─────────────────────────────────────────────────────────────────────────────────────┘
```

| 接口路径 | 作用 |
|---|---|
| `GET /health`、`GET /api/ext/status` | 健康检查（`version`、`profile`、`tools`）与在线浏览器列表 |
| `POST /api/ext/ai/chat`（SSE） | 流式对话主循环（`step`、`think`、`delta`、`handoff`、`skill_*`、`answer`、`done`） |
| `POST /api/ext/ai/stop`、`POST /api/ext/ai/decision` | 停止当前回合；确认门放行/拒绝 |
| `GET/POST /api/ext/skills`、`GET /api/ext/skills/detail` | 技能列表、编译、指定 `client_id` 运行、启停、修改、删除 |
| `GET/POST /api/ext/sentinel` | 哨兵规则与告警（`create`/`update`/`toggle`/`delete`/`run_now`/`clear_alerts`） |
| `GET/POST /api/ext/config`、`GET /api/ext/tools` | 热更新模型/Stealth/冷却参数与工具 schema |
| `GET /api/ext/hub` | 本地 Hub 页面（动态、问题、成员、SOP、技能、哨兵） |
| `GET /api/ext/release`、`GET /api/ext/release/download` | 扩展自更新元数据与安装包下载 |

---

## 🔐 安全与隐私

- **默认只监听本机回环**：`standalone.py` 默认绑定 `127.0.0.1:18765`（改端口用环境变量 `BP_PORT`）。不要把端口直接暴露到局域网；确需暴露时务必设置 `BP_TOKEN`，所有 `/api/ext/*` 请求将强制校验 `Authorization: Bearer <token>`。
- **防跨站调用与 DNS Rebinding**：严格校验 `Origin`（仅放行扩展源 `chrome-extension://...`、回环与本机同源 `Host`），`Access-Control-Allow-Origin` 只回显受信来源，绝不回 `*`；外站网页偷偷 POST 本机接口会直接收到 **403**。
- **跨浏览器防串号**：任务领取必须带非空 `client_id`（禁止广播任务），回传结果也会核对提交者 `client_id`，两台电脑或多个 Chrome Profile 不会互相抢任务。
- **密码留在本机**：账号密码存在浏览器本地 `chrome.storage.local`；默认遇到密码框触发人工接管（`password_field`），除非你显式在账号策略里开启自动填写；录制工作流中密码一律存为 `***`，不落进技能 JSON 或 trace 明文。
- **什么数据会发给模型**：页面快照摘要、可交互元素列表和工具返回结果会发往**你配置的模型地址（`ai_url`）**。如果数据完全不能出内网，把 `ai_url` 指向公司内网的 vLLM / Ollama 即可。

---

## 🛠 开发与测试

```bash
# 完整测试：防泄漏审计、JS/Python 语法检查、v0.30+v0.31 契约测试、HTTP 防跨站测试、真 Chrome E2E
python -X utf8 tests/test_suite.py
python -X utf8 tests/test_v031.py

# CI / 无 Chrome 服务器（与 GitHub Actions 完全一致的命令）
python tests/test_suite.py --no-browser
python tests/test_v031.py --no-browser

# 打包扩展 zip 到 dist/（内置敏感词零泄漏扫描）
python build.py
```

完整历史版本更新说明见 [**CHANGELOG.md**](CHANGELOG.md)。

## 开源许可

MIT License — 详见 [LICENSE](LICENSE)。
