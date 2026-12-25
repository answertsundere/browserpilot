<div align="center">

# ReplayPilot  <sub><sup>原 BrowserPilot</sup></sub>

**你自己的 Chrome，你自己的模型。教会一次，0 Token 无限复用。**

跑在 **Chrome 侧边栏**里的本地优先 AI 运营助手：既能像人一样点击（或走原生 CDP 真实输入），也能把跑通的一次流程编译成 **0 模型 Token** 的确定性技能；遇到平台硬风控时，**先替你踩刹车**，而不是把账号点进封禁。

[![Release](https://img.shields.io/github/v/release/answertsundere/replaypilot?style=flat-square&color=2563eb)](https://github.com/answertsundere/replaypilot/releases)
[![License: MIT](https://img.shields.io/github/license/answertsundere/replaypilot?style=flat-square&color=16a34a)](LICENSE)
[![CI](https://github.com/answertsundere/replaypilot/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/answertsundere/replaypilot/actions/workflows/ci.yml)
[![Manifest V3](https://img.shields.io/badge/Chrome-Manifest%20V3-4285F4?style=flat-square&logo=googlechrome&logoColor=white)](https://developer.chrome.com/docs/extensions/develop/migrate)
[![Python stdlib](https://img.shields.io/badge/后端-Python%203.10%2B%20纯标准库-0ea5e9?style=flat-square&logo=python&logoColor=white)](#-两分钟快速开始)

[English](README.md) · **[简体中文](README_ZH.md)** · [**⬇ 下载 Windows 一键包 (.zip)**](https://github.com/answertsundere/replaypilot/releases/latest) · [**🧩 获取插件包 (.zip)**](https://github.com/answertsundere/replaypilot/releases/latest) · [两分钟快速开始](#-两分钟快速开始) · [更新日志](CHANGELOG.md) · [问题反馈](https://github.com/answertsundere/replaypilot/issues)

<br>

[![ReplayPilot 真实录屏演示](docs/demo/replaypilot-demo.gif)](https://github.com/answertsundere/replaypilot/releases/latest/download/browserpilot-demo.mp4)

*Chrome 实机录制：① 自然语言搜索并采集分页数据 → ② 一键编译为确定性技能 → ③ **0 Token 回放**（全程 0 次模型调用）→ ④ 硬风控页面触发**瞬时熔断 + 20 分钟站点冷却锁**。[**▶ 观看高清 MP4（24 秒，2.2 MB）**](https://github.com/answertsundere/replaypilot/releases/latest/download/browserpilot-demo.mp4)*

</div>

> **改名说明**：本项目原名 **BrowserPilot**，为与同名高星仓库区分更名为 **ReplayPilot**。GitHub 会自动把旧仓库、旧 Release 及更新检查 API 链接跳转到新地址；`v0.37.6` 及更早打包的插件在 Chrome 工具栏里仍可能显示 `BrowserPilot`（源码 `main` 与新版本已更新为 ReplayPilot），功能与自更新跳转完全不受影响。


---

## 为什么不用普通的「截图点鼠标」Agent？

很多浏览器 Agent 演示视频很炫，真放到你自己的店铺号、后台号上跑，不是被滑块和软封禁追着跑，就是死循环重试把请求配额打爆。ReplayPilot 的设计原点只有一句话：**跑在你真正在乎的账号上**。

| 维度 | 云端浏览器 / 纯视觉 Agent | **ReplayPilot** |
|---|---|---|
| **运行位置与登录态** | 远端容器浏览器——你要么交出 Cookie，要么在别人的服务器上扫码登录 | **你自己的 Chrome 侧边栏**——Cookie、密码、登录态永远留在本机 |
| **输入拟真度** | 固定 JS `.click()`（0ms 按压、`isTrusted: false`）或脆弱像素坐标 | **双层输入引擎**：L1 拟人 DOM（轨迹移动 + 55–115ms 按压 + 安全区偏心点）/ L2 **CDP 原生输入**（`isTrusted: true`、中文走 `insertText`） |
| **重复执行成本** | 每次重跑都要重新烧一遍视觉大模型 Token | **Trace-to-Skill 2.0**：跑通一次即可编译成技能，回放 **0 Token**；哪一步选择器坏了只修哪一步并热写回 `skills.json` |
| **遇到反爬硬风控** | 继续对着滑块/处罚页猛点，直到账号被限 | **软硬风控分级**：软滑块礼貌交给你滑；硬风控（`punish` 跳转 / 限制访问横幅）→ **立即熔断、断开 CDP、锁死站点冷却**，模型没有解锁工具，只有人工能解 |
| **接口捕获方式** | 在 `MAIN` world 里 Hook `XMLHttpRequest`（页面风控脚本可检测、可覆盖） | **NetGuard `chrome.webRequest` 被动抓包** + **ISOLATED world 同源 `fetch` 重放**——零 MAIN world 全局变量、零网络函数 Hook |
| **部署门槛** | Docker / Playwright / 浏览器二进制 / 云 API Key 一堆配置 | **Windows 单文件 `.exe`**（解压双击 `start.bat`）或 **纯 Python 标准库**（`python server/standalone.py`，**不用 pip install 任何东西**） |

---

## 📸 界面实拍

<table>
  <tr>
    <td width="33.33%"><img src="docs/screenshots/09-skill-library.png" alt="确定性技能库：0 Token 回放" width="100%"></td>
    <td width="33.33%"><img src="docs/screenshots/01-hero-takeover.png" alt="侧边栏接管真实页面作业" width="100%"></td>
    <td width="33.33%"><img src="docs/screenshots/10-sentinel-monitors.png" alt="事件哨兵 7×24 值守" width="100%"></td>
  </tr>
  <tr>
    <td align="center"><b>确定性技能库</b>：编译一次，<b>0 Token</b> 反复回放</td>
    <td align="center"><b>真实侧边栏接管</b>：直接跑在你已登录的 Chrome 里</td>
    <td align="center"><b>事件哨兵</b>：后台 7×24 巡检，不抢前台焦点</td>
  </tr>
</table>

<table>
  <tr>
    <td width="33.33%" align="center"><img src="docs/screenshots/02-claude-light.png" alt="暖色浅色主题侧栏" height="420"></td>
    <td width="33.33%" align="center"><img src="docs/screenshots/03-apple-dark.png" alt="深色科技主题侧栏" height="420"></td>
    <td width="33.33%" align="center"><img src="docs/screenshots/06-workflow-record.png" alt="演示录制生成带变量工作流" height="420"></td>
  </tr>
  <tr>
    <td align="center"><b>暖色浅色主题</b>：底部三档安全护栏随时切</td>
    <td align="center"><b>深色主题</b>：顶部模型胶囊一键换模型</td>
    <td align="center"><b>录制转工作流</b>：自动提取 <code>{{变量}}</code> 参数槽</td>
  </tr>
</table>

<table>
  <tr>
    <td width="50%" align="center"><img src="docs/screenshots/05-safety-confirm.png" alt="敏感操作人工确认门" height="440"></td>
    <td width="50%" align="center"><img src="docs/screenshots/13-hard-risk-cooldown-card.png" alt="硬风控冷却锁卡片" height="440"></td>
  </tr>
  <tr>
    <td align="center"><b>人工确认门</b>：提交、付款等敏感动作先停下来问你</td>
    <td align="center"><b>硬风控冷却锁</b>：立即熔断 + 20 分钟冷却倒计时，模型无权解锁</td>
  </tr>
</table>

---

## 🚀 两分钟快速开始

只需要两样东西：跑在 `127.0.0.1:18765` 的本地小后端，加上解压加载的 Chrome 扩展。

### 方式 A：Windows 免装 Python 一键包（推荐给运营和非开发同学）

1. 打开 [**最新版本发布页（Latest）**](https://github.com/answertsundere/replaypilot/releases/latest)（认准绿色 **Latest** 标签，当前为 `v0.39.5`），下载其中的 **`browserpilot-full-<版本号>.zip`**（例如 `browserpilot-full-0.39.5.zip`），解压到普通目录（比如 `D:\replaypilot`）。
2. 双击 **`start.bat`**：它会启动内置的 `browserpilot-server-windows-x64.exe`（监听 `http://127.0.0.1:18765`）并自动打开本地管理后台 Hub。
3. 打开 Chrome：
   - 地址栏输入 `chrome://extensions`，打开右上角 **开发者模式**。
   - 点左上角 **加载已解压的扩展程序**，选中刚解压目录里的 **`extension`** 文件夹。
4. 点 Chrome 右上角工具栏的 **ReplayPilot 图标**（可点图钉固定），在侧边栏直接说话让它干活。

> 压缩包内同时附带 `start.sh`（Linux）与 `start-mac.command`（macOS）脚本。若你自己跑 Python 后端，发布页还单独提供 **`browserpilot-extension-<版本号>.zip`**（解压后直接加载）和 **`browserpilot-server-windows-x64.exe`**。
>
> 比 `v0.37.6` 更早的历史版本已统一标为 *Pre-release*，方便浏览正式发布记录；历史包仍保留可下载。

### 方式 B：从源码启动（纯 Python 标准库，零依赖安装）

要求：**Python 3.10+**、**Chrome / Chromium 116+**（Edge、Brave 等 Chromium 系浏览器同样可用）。

```bash
git clone https://github.com/answertsundere/replaypilot.git
cd replaypilot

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

### 🧩 中心组件飞轮：跨电脑挖组件、多机验证与 0 Token 卡点自愈（v0.32.0 新增，默认关闭可选开启）
当 A 电脑的 AI 在某个网站的弹窗/下拉/输入框上卡住了，B、C 电脑很可能也会踩到**同一个 UI 组件**。组件飞轮把分散在各台电脑上的卡点沉淀为**经过多台电脑验证的共享修复配方**：

- **默认关闭、自托管、隐私边界硬隔离**：开源版 `flywheelEnabled` 默认为 `false`，在 **设置（Options）→ 组件飞轮** 勾选开启。中心端点就是扩展已连接的本地/团队后端 `dash`（例如团队中心部署在公司内网一台机器上，其它电脑把扩展后端地址指向它即可），数据存在独立的 SQLite 库 `server/component_flywheel.db`（与对话记录、技能库完全分开）。
- **只收组件结构指纹，绝不收真实业务数据**：上报的只有标签名、ARIA role、清洗后的非敏感 class、选择器提示、站点模式与卡点类型；**绝不上传输入框里的值、密码、Cookie、Token、网页 HTML 原文、截图或聊天记录**（客户端与服务端双重脱敏过滤，连续数字自动打码）。强风控 Stealth 域名与密码框直接跳过。
- **中心大脑（`server/component_hub.py`）工作流**：
  1. 多机同型卡点按 `sig_id` 自动聚合成签名池，并锻造一条候选 `staging` 配方。配方只能是**白名单纯 JSON 步骤 DSL**（关非风险弹层 `dismiss_overlays`、滚动、点击一次 `click_once`、拟人输入 `type_human`、按键 `press_key`、断言 `assert` 等，**严禁任意 JS**，并内置提交/支付/删除等高风险按钮文案拦截）。
  2. 自动或手动派发跨机 `verify_recipe` 验证任务。**干跑（`dry_run`）验证纯只读**——只检测目标可见性、遮挡与弹层状态，**零点击、零输入、零关弹窗**。同一台电脑（`node_id`）只有 **1 票**（数据库主键约束 + 90 秒租约），默认凑齐 **≥2 台不同电脑**验证通过才自动转为 `active` 并打包下发（带 `sha256` 完整性校验与 HMAC 签名）。也可在 Hub 手动「派验证」或调整所需电脑数与 `live` 实战模式。
  3. **定向指定某一台电脑**：在 Hub 右上角「目标电脑」下拉选中具体电脑，可以只让它去挖当前打开页面的组件（`discover_components`）或执行验证；定向任务即使对方没开自动验证也会执行。
- **本地 0 Token 自动自愈**：`active` 配方拉取后缓存在扩展本地（`chrome.storage.local.flywheelRecipes`）。下次遇到同类卡点，扩展先用本地缓存配方做现场处理并重试原操作一次（输入框用 `${value}` 带入本次真实输入值），**不需要调用任何大模型**；结果回传中心统计。若实战反馈连续失败（失败 ≥4 次且多于成功）或在多机实战验证中 ≥2 台失败，中心自动回滚；管理员手动「回滚」后各电脑下次同步立即移除本地缓存。
- **双层组件池与可视化管理**：每台电脑本地维护组件池，同时定期或按指令把页面组件上报到中心 `component_pool`（中心组件池 `/api/ext/components/pool`）。打开 `http://127.0.0.1:18765/api/ext/hub` → **「🧩 组件飞轮」** 标签页即可看到：在线电脑节点（点电脑名可改备注名，方便认出是谁的电脑）、组件卡点签名池、配方票数与状态、配方 DSL 详情、验证记录与飞轮事件流（页面每 10 秒自动刷新）。

### 🖥 运行时控制面与可靠执行内核：多环境一个中心管、后台不抢焦点、任务可取消、断线/重启不丢不重（v0.34.0 新增，v0.35.0 强化）
当同一个后端挂着多个 Chrome 档案 / 多台电脑时，ReplayPilot 不再把它们当成匿名 `client_id`，而是注册成有名字的**环境**（`env_id` + 稳定 `client_id` + `connection_id` + 单调递增 `generation`）：
- **注册与心跳零新增轮询**：`extension/runtime_agent.js` 启动即注册（`POST /api/ext/envs/register`，按 connection 幂等）；现有 `jobs/next` 长轮询带上 `gen`/`conn`，过期 generation 直接回 `revoked`，半死的 Service Worker 永远领不到任务。
- **中心侧闸门**：`POST /api/ext/jobs/submit` 接受 `target {env_id | client_id | tags}`；被暂停 / 人工接管 / 冷却中的环境对**写操作**返回 `409 E_ENV_STATE`（只读放行），派发前校验能力与规格版本，并支持 `dedupe` 幂等键。
- **取消真的能打断**：`POST /api/ext/jobs/<id>/cancel` 立即作废 pending 任务；执行中的任务由并行控制轮询 + relay 内取消观察者打断并回传 `cancelled`；超时后迟到的结果记为 `done_late`，已取消的不复活。
- **后台模式**（设置 → 「环境注册」）：AI 开的标签页绝不抢焦点，只有运营本人的手势才置前；切换后下一个动作即生效。
- **Hub 标签「🖥 环境矩阵」**：KPI 卡、多选环境表、暂停 / 恢复 / 冷却 / 清除冷却 / 同步配方 动作与实时事件流；CDP 终端（fleet companion）走同一接口注册，出现在同一张矩阵里。
- **可靠执行内核（v0.35.0 新增，SPEC-002 F1–F8）**：`runtime.db` 持久化步骤账本（`steps` + 五元组幂等表 `idempotency`）；并发同幂等键提交只有 1 个入队、另一个得 `409 E_INFLIGHT`，已完成键重复提交直接 `replayed:true` 返回首次结果（不再触碰浏览器），上一次结果未知期间重提得 `409 E_UNKNOWN`；扩展侧第二道幂等闸（`chrome.storage.local.idem`）命中直接 `replayed:true` 不再执行 `browserOp`；结果**先落 outbox 再回传**（`chrome.storage.local.resultOutbox`），SW 被杀或中心重启后自动补投并落账 `confirmed/completed`（`late:true`）；超时与取消后回读前中止都落 `unknown` 回执（`completed + receipt.state=unknown`），绝不盲重发；旧 generation / 已顶替连接的迟到回传 `409` 拒收并记 `stale_connection_result`；租约过期环境自动落 `offline` 并关闭写闸门（旧连接心跳不会误复活）。
- **步骤账本与 CDP 终端桥**：`GET /api/ext/steps`、`GET /api/ext/steps/<id>`、`GET /api/ext/steps/summary`（含 `needs_reconcile`）、`POST /api/ext/envs/<id>/events`（companion 断网本地持久缓冲、恢复按序自动转发，终端环境恢复 `idle`）；Hub「🖥 环境矩阵」新增 unknown 步骤 KPI 与「任务步骤账本」表。
- **速度与稳定性加固（并入 v0.33.1 + v0.34.1）**：只有真实注入超时和任务硬超时才打坏标签页熔断（装饰性 settle 超时不再误熔断）；按操作分级的客户端预算与服务端中继上限对齐（批 22–50s / open|wait 28s / 其它 22s）；`open` 四分支严格校验 URL 匹配与就绪状态（`page_load_timeout` / `frame_swapped` 标 `retryable:true`）；`cancelled` 与 `cancelled_after_send` 不当作可重试超时。
- **接口**：`GET /api/ext/envs`、`GET /api/ext/envs/<id>`、`GET /api/ext/envs/events`、`GET /api/ext/envs/caps`；`POST /api/ext/envs/register`、`POST /api/ext/envs/<id>/action`。只存身份、标签、能力与状态（`server/runtime.db`），不存页面内容与凭据。测试：`python tests/test_v033_runtime.py`、`python tests/test_v035_reliability.py`。规格见 [specs/](specs/)（SPEC-001/002/003）。
- **只读 IM 原语（v0.36.0 新增，SPEC-003 M3）**：`im_map`、`im_list`、`im_open`、`im_read`、`im_watch`（`POST /api/ext/im/watch` 经 `watch_set` 下发，不占任务槽）与 `im_sync`，由 JSON 规格驱动（内置 `extension/page_specs/im_demo.json`，也支持拉取中心覆盖规格并校验 `sha256`、上报 `caps.spec_versions`，版本不足返回 `E_SPEC_STALE`）。`im_map` 只返回计数不返回正文或输入值；`im_open`/`im_list` 恢复焦点与 `scrollTop`；`im_send` 自 v0.37.0 起按 SPEC-004 策略引擎受控开放（见下条）；`policy=off` 时返回 `E_IM_SEND_DISABLED`。
- **IM 可靠事件通道与买家隔离**：内容脚本直接把按 `event_id` 去重的事件写入 `chrome.storage.local.imEventOutbox`（不怕 SW 被回收），SW 批量 ≤50 条上传 `/api/ext/im/events` 并按 5s→60s 退避重试，重读 storage 后只删已 ack 的 ID。中心 `im_store.db` `INSERT OR IGNORE` 去重（`?since=` 游标对账，保留 30 天），摘要二次脱敏手机号/邮箱/身份证并限长 60 字；事实卡强制带 `source_event_id`，`im/context` 按 `(env_id, peer_key)` 严格隔离。`queue_hint`/`queue_cancel` 现在会立即唤醒长轮询（不再空等 20s）。测试：`python tests/test_v036_im.py --no-browser`（去掉参数跑真 Chrome 全链路）。规格见 [specs/SPEC-003](specs/SPEC-003-im-event-protocol.md)。
- **受控 IM 发送与策略引擎（v0.37.0 新增，SPEC-004 M4）**：`im_send` 按环境策略 `off` / `approve`（默认）/ `draft` / `auto` 受控开放（`POST /api/ext/im/policy`）；未审批或未接地数字的消息转草稿（`GET /api/ext/im/drafts` 查询，`POST /api/ext/im/approve` 批准/编辑/驳回，Hub `#im-drafts` 审批卡）。所有入口强制 `dedupe_key`，黑名单（`E_FORBIDDEN_TEXT`）、频控上限（`E_LIMIT`）、按买家隔离的数字硬值接地、与 JS 一致的脱敏 `SendReceipt.text_hash`、扩展 F8 第二道幂等闸、动作前/后分段取消纪律，以及 `POST /api/ext/im/reconcile` 真 `im_read` 对账——超时/未知键绝不盲目重发。见 `specs/SPEC-004-im-send-policy.md`。

- **v0.37.2 Hub 审批与只读租约加固**：Hub 草稿审批卡（`#im-drafts`）自动刷新待审草稿、完整展示 `data-draft-id`，内联编辑期间不被 10s 自动刷新覆盖；只读 `im_*` 任务响应丢失时在 6s 后最多安全重投一次，写任务（`im_send`）绝不自动重投。

- v0.37.3: `im_engine` supports `spec.list.activeClass` and `data-key` list/thread signatures so customer-specific IM workbench specs can be delivered remotely from `/api/ext/im/specs` without rebuilding the extension.
- v0.37.4: `im_open` supports opt-in `spec.thread.minSettleMs` (default `0`) so async-loading IM workbenches finish fetching full history before thread stability is declared.
- v0.37.5: switch AI models any time from the side-panel model capsule or Options — grouped live model list, cross-protocol OpenAI/Ollama switching, verify-before-switch custom endpoints, and cross-origin API-key leak protection.
- v0.37.6: model switcher no longer auto-adds local Ollama (`127.0.0.1:11434`) models unless explicitly configured in `model_presets.json`, and labels the current source by preset name.

### 🔌 API Sense Replay 接口重放（第 18 个工具 `browser_api`）
- 自动记录页面自己发出的只读 XHR/fetch 模板，剔除 `Cookie`、`Authorization`、`sign`、`token` 请求头与敏感参数。
- 替换 `page` / `pageSize` 参数按 300–3000ms 间隔重放 1–10 页，遇 `401/403`、登录跳转或非 JSON 立即熔断；响应自动脱敏。
- Stealth 站点上自动切换到 **NetGuard 模板 + ISOLATED `fetch`**，不留 MAIN world 痕迹。对每次请求带动态 HMAC 签名的接口（如 `mtop` sign）不盲重放，回退 DOM 抽取或模型操作。

### 📊 有依据的操作与交付物
- **前后页面指纹探针**（URL、标题、表单值、DOM 签名）+ 顶层弹窗分析：提交、支付、删除等**非幂等点击绝不盲目重试**；失败自动截图与遮挡目标提示。
- **真实交付文件**：HTML 分析报告、`.xlsx` 表格（内置纯标准库 OOXML 生成器兜底；装有 `openpyxl` 或运行打包版 `.exe` 时自动输出带表头样式与冻结窗格的精排表格）、SVG 折线图（直线段连接），以及本地 Hub 集中管理。
- **网页工作室 Web Studio（v0.39.x）**：生成的网页/报表支持原地实时预览与三栏并排试改（默认 72% 桌面缩放适配 + 一键切回 100%，内嵌角标自动折叠不挡页面），内置无 `node` 环境可用的自动 DOM/eval 测试，以及 **`max_tokens=16384` + 正文 HTML 自动兜底转卡片**，杜绝半截代码甩到侧栏。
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
│    ├─ component_hub.py   中心组件飞轮：跨机验证、配方打包与回滚                        │
│    ├─ runtime_store.py   环境注册表 / generation / 中心闸门（runtime.db）                  │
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
| `GET/POST /api/ext/components/*` | 组件飞轮接口（`summary`/`nodes`/`recipes`/`signatures`/`reports`/`probes`/`pool`/`bundle` 查询；`report`/`probe/claim`/`probe/result`/`recipe/feedback`/`admin` 上报与管理） |
| `GET /api/ext/envs*`、`POST /api/ext/envs/register`、`POST /api/ext/envs/<id>/action` | 运行时控制面：环境注册表、事件、能力；注册 / pause_ai / resume_ai / handover / cooldown / sync_bundle |
| `POST /api/ext/im/send`、`GET /api/ext/im/policies` + `POST /api/ext/im/policy`、`GET /api/ext/im/drafts` + `POST /api/ext/im/approve`、`GET /api/ext/im/sends`、`POST /api/ext/im/reconcile` | 受控 IM 发送（SPEC-004 M4）：策略门禁（默认 `approve` 转草稿）、草稿批准/编辑/驳回、黑名单/频控/数字接地校验、`dedupe_key` 幂等与 `im_read` 对账 |
| `POST /api/ext/jobs/submit`、`POST /api/ext/jobs/<id>/cancel` | 按环境派发（`target {env_id\|client_id\|tags}`、`dedupe`）并过中心闸门；取消 pending 或执行中的任务 |

---

## 🔐 安全与隐私

- **默认只监听本机回环**：`standalone.py` 默认绑定 `127.0.0.1:18765`（改端口用环境变量 `BP_PORT`）。不要把端口直接暴露到局域网；确需暴露时务必设置 `BP_TOKEN`，所有 `/api/ext/*` 请求将强制校验 `Authorization: Bearer <token>`。
- **防跨站调用与 DNS Rebinding**：严格校验 `Origin`（仅放行扩展源 `chrome-extension://...`、回环与本机同源 `Host`），`Access-Control-Allow-Origin` 只回显受信来源，绝不回 `*`；外站网页偷偷 POST 本机接口会直接收到 **403**。
- **跨浏览器防串号**：任务领取必须带非空 `client_id`（禁止广播任务），回传结果也会核对提交者 `client_id`，两台电脑或多个 Chrome Profile 不会互相抢任务。
- **密码留在本机**：账号密码存在浏览器本地 `chrome.storage.local`；默认遇到密码框触发人工接管（`password_field`），除非你显式在账号策略里开启自动填写；录制工作流中密码一律存为 `***`，不落进技能 JSON 或 trace 明文。
- **组件飞轮默认关闭、只收结构指纹**：开源版默认 `flywheelEnabled: false`。即使开启，发往中心（`dash`）的也只有标签/role/清洗后的 class/选择器提示与卡点类型，绝不包含输入值、密码、Cookie 或截图；下发配方为纯 JSON 白名单 DSL（禁 JS）并做 SHA-256 校验与多机投票门槛。
- **控制面只存身份**：`runtime.db` 只记录 `env_id`、`client_id`、`connection_id`、generation、标签、tags、能力清单与状态词，不存页面内容、输入值或凭据；注册与动作接口和所有 `/api/ext/*` 一样受 `BP_TOKEN` 鉴权与 Origin 校验保护。
- **什么数据会发给模型**：页面快照摘要、可交互元素列表和工具返回结果会发往**你配置的模型地址（`ai_url`）**。如果数据完全不能出内网，把 `ai_url` 指向公司内网的 vLLM / Ollama 即可。

---

## 🛠 开发与测试

```bash
# CI 与无 Chrome 环境跑的无头测试（与 .github/workflows/ci.yml 完全一致）
python tests/test_suite.py --no-browser
python tests/test_v031.py --no-browser
python tests/test_v032_flywheel.py --no-browser
python tests/test_v033_runtime.py --no-browser
python tests/test_v035_reliability.py --no-browser
python tests/test_v036_im.py --no-browser
python tests/test_model_switch.py
python tests/test_v037_im_send.py --no-browser
# 打包扩展 zip 到 dist/（内置敏感词零泄漏扫描）
python build.py
```

完整历史版本更新说明见 [**CHANGELOG.md**](CHANGELOG.md)。

---

如果 ReplayPilot 帮你省下了 Token、或保护了你真正在乎的账号，欢迎点个 ⭐，让更多有同样需求的同行看到它。

## 开源许可

MIT License — 详见 [LICENSE](LICENSE)。
