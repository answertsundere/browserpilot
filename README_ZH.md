# BrowserPilot

> 开源、本地优先的 Chrome AI 浏览器副驾驶（Manifest V3）。
> 把自然语言目标变成真实网页操作与交付物，并把重复流程编译成 **0 Token 确定性技能**。

**当前版本：** `0.30.0` · **许可证：** MIT · **Chrome：** 116+

[English README](README.md) · [Releases 下载](https://github.com/answertsundere/browserpilot/releases) · [问题反馈](https://github.com/answertsundere/browserpilot/issues)

![BrowserPilot 侧栏](docs/screenshots/01-hero-takeover.png)

---

## 为什么选 BrowserPilot

很多浏览器 Agent 要么靠截图盲猜点击，要么抓了半屏 HTML 开始编数据。BrowserPilot 采用 **本地 Python 后端 + Chrome 侧栏扩展** 架构：

- **真实执行、诚实验证**：每次操作前后对比页面指纹（URL、标题、表单值、DOM 特征），识别顶层弹窗与遮挡原因；提交/支付/删除类非幂等点击**绝不盲目重试**。
- **Trace-to-Skill 2.0（0 Token 回放 + 局部自愈）**：把跑成功的一轮任务或录制的操作编译成带参数槽位的确定性脚本，重跑**不花一个模型 Token**；网页改版导致某一步定位失败时，只让模型修这一步，并把新选择器**热更新回技能库**。
- **Event Sentinel（7×24 浏览器后台哨兵）**：把监控规则绑定到一台指定的在线浏览器（`client_id`）。扩展按计划在不抢前台焦点的后台标签（或复用已打开的同源标签）读取页面或指定 CSS 选择器文本，按上升沿条件（内容变化 / 出现关键词 / 关键词消失 / 正则）触发角标告警，并可自动执行后续预案指令或 `/skill` 技能。
- **API Sense 分页重放（`browser_api`）**：自动捕获页面自己发出的只读请求模板（剥掉 Cookie/Authorization/sign 头），替换 `page`/`pageSize` 参数温和重放（限速、同源、脱敏），不再一页页死滚。
- **Artifacts Studio 交付物工坊**：一句话生成真正的 `.xlsx` Excel 文件、HTML 报告和**直线连接**（非曲线平滑）的 SVG 折线图，数据点上方标注数值。
- **本地优先与安全护栏**：账号密码只存在你自己浏览器的 `chrome.storage.local`；三档安全模式（`readonly` 只读 / `confirm` 确认 / `auto` 自动）+ 敏感页面拦截 + 一键急停。

---

## v0.30.0 核心升级

1. **Trace-to-Skill 2.0 确定性技能引擎（`server/skill_engine.py`）**
   - 支持从对话轨迹、磁盘 JSONL 日志或录制步骤一键编译（`compile_conversation` / `compile_trace` / `from_record`）。
   - 自动抽取参数槽位（如关键词、商品/订单 ID），运行时支持 `key=value`、引号文本、数字 ID 自动绑定。
   - **单步自愈热更新**：某一步点击/输入失败时，先用多组备选定位器（selector / 文本 / 位置）重试，再用高速模型做局部重定位（限 3 轮小工具集），成功后原子写回 `skills.json` 并记录历史，后续步骤继续 0 Token 回放；自愈仍失败才把断点上下文交给完整模型接管。
   - **密码/验证断点续跑**：遇到密码框或滑块验证码时保存当前步骤游标（`_CHECKPOINTS`），你在页面完成登录或验证后点一下「继续」，从断点恢复而不是重头再跑。
   - **UI 入口**：侧栏回答底部新增 **🧬 编译为技能**；工作流卡片新增 **0 Token 直跑**；Hub 新增 **⚡ 确定性技能库** 标签页（搜索、启停、编辑步骤、试运行）。
2. **Event Sentinel 事件哨兵（`server/sentinel.py` + Hub 📡 事件哨兵标签页）**
   - 绑定指定在线浏览器的 `client_id` 执行巡检（登录态与 Cookie 留在该浏览器本地，不上传后端）；后台静默新开临时标签或复用已打开的同源标签读取页面/选择器文本，读完自动关闭临时标签，绝不抢你的鼠标焦点。
   - 支持按 CSS 选择器精确盯某个模块，4 种条件：`change`（内容变化）、`contains`（出现关键词）、`not_contains`（关键词消失）、`regex`（正则匹配）。除变化外均采用 **False→True 上升沿触发**（首次满足才告警，持续满足不刷屏），巡检间隔 30 秒起。
   - 触发时点亮浏览器扩展图标红色「警」角标（30 秒）并记入告警历史；勾选「自动执行预案」并填写指令（支持直接写 `/skill 技能名`），命中后自动驱动该浏览器执行后续操作。
3. **API Sense Replay（第 18 个工具 `browser_api`）**
   - 页面自己发出的 XHR/fetch 自动记录为脱敏请求模板（`Cookie`/`Authorization`/`token`/`sign` 请求头一律不保存，URL/body 含敏感字段自动跳过）。
   - `list` 动作查看捕获到的分页接口；`replay` 动作替换页码/每页条数重放 1~10 页（间隔 300~3000ms 限速），遇 `401/403`、跳登录页或非 JSON 立即熔断停止；响应经 `compactJson` 深度脱敏。
   - 说明：带每次请求动态签名（如加密 sign 参数）的接口不适合盲重放，扩展会自动回退到 DOM 提取或模型操作。
4. **感知与执行地基修复**
   - **网络空闲智能等待**：`waitready` 通过 `PerformanceObserver` 跨世界感知 fetch/XHR/脚本资源加载，DOM 与网络都静默后再返回，不再每次点击死等 1.5 秒。
   - **验证弹层活体判定 + 防死循环**：`isVerifyOverlay` 必须确认容器内存在可见滑块/画布/输入框/验证 iframe 才算验证码弹窗，已滑完的「验证成功」残留壳不再误报；服务端对同一指纹重复 handoff 做熔断，前端 handoff 卡先独立 snapshot 复核再决定是否继续。
   - **`pageEval` 作用域修复**：代码包进独立 `AsyncFunction` 执行，支持顶层 `return` 与 `await`，杜绝 `Illegal return statement` 和 `const` 全局重名冲突。
   - **跨浏览器防串号**：`clientId` 改为原子单飞分配（SW 与侧栏共用同一 ID，写后二次回读）；服务端任务领取严格匹配 `client_id`，回传结果也校验提交者身份。
   - **SSE 断流与「断点续跑」修复**：服务端/代理干净关闭连接（FIN，没发 `answer`/`done` 就 EOF）或网络异常中断时，现在都会标记未完结并显示内联「断点续跑」按钮；修掉了原先在 `busy=true` 时计算按钮隐藏状态、`finally` 里又不刷新的竞态 bug。
   - **本机服务防跨站劫持（CSRF / DNS Rebinding）**：`standalone.py` 与 `ext_api` 统一校验 `Host`（仅本机/回环）与 `Origin`（仅 Chrome 扩展、`null`、localhost 来源或白名单），拒绝外站网页偷偷调用你本机的 `/api/ext/ai/ask` 接管浏览器。默认端口改为 **`18765`**（避开本机常见 8765 开发服务占用）。
5. **OpenAI 兼容与模型分层 + Options 可视化配置**
   - `ai_url` 带不带 `/v1` 都能自动规范化；非标准字段 `chat_template_kwargs` 改为默认不发送（vLLM/Ollama 需要时设 `OPENAI_CHAT_TEMPLATE_KWARGS=1` 开启）；同时识别 `reasoning_content` 与 `reasoning` 思考流；API 报错返回具体 `error.message` 而不是干巴巴的 `HTTP Error 400`；新版 OpenAI 模型不支持 `max_tokens` 时自动降级重试 `max_completion_tokens`；模型不支持图片输入（400）时自动去掉截图重试。
   - 支持 `model_fast`（收尾/轻量步）、`model_heal`（自愈重定位）与 `model_routes` 分层配置；设 `BP_TIERED_EXECUTION=1` 可按难度自动分流。
   - 在 `chrome://extensions` → BrowserPilot → 详情 → 扩展程序选项 → **AI 模型与技能** 中直接改模型地址、协议、Key（默认仅存内存不落盘，也可勾选持久化）并一键测试连接，**不用重启 Python**。

---

## 截图预览

| | |
|---|---|
| ![Claude 浅色主题](docs/screenshots/02-claude-light.png) | ![Apple 深色主题](docs/screenshots/03-apple-dark.png) |
| ![流式思考与采集账本](docs/screenshots/04-streaming-think-ledger.png) | ![安全确认门](docs/screenshots/05-safety-confirm.png) |
| ![流程录制](docs/screenshots/06-workflow-record.png) | ![账号库与选项页](docs/screenshots/07-options-vault.png) |
| ![Artifacts Studio 交付物](docs/screenshots/08-artifacts-studio.png) | ![确定性技能库](docs/screenshots/09-skill-library.png) |

![事件哨兵监控](docs/screenshots/10-sentinel-monitors.png)

![选项页 AI 模型配置](docs/screenshots/11-options-ai-config.png)

---

## 30 秒快速开始

### 第一步：启动本地后端（Python 3.10+，零第三方依赖）

`standalone.py` 本身只用 Python 标准库（只有跑浏览器 E2E 测试才需要 Playwright）。

默认监听 `http://127.0.0.1:18765`（可用 `--port` 或环境变量 `BP_PORT` 修改）。

**方式 A：本地 Ollama（OpenAI 兼容模式）**

```bash
python server/standalone.py --ai-url http://127.0.0.1:11434 --protocol openai --model qwen2.5:14b
```

**方式 B：OpenAI / DeepSeek 等云端 API**

```bash
# OpenAI 官方
python server/standalone.py --ai-url https://api.openai.com --ai-key sk-你的KEY --model gpt-4o

# DeepSeek
python server/standalone.py --ai-url https://api.deepseek.com --ai-key sk-你的KEY --model deepseek-chat
```

**方式 C：Ollama 原生协议**

```bash
python server/standalone.py --ai-url http://127.0.0.1:11434 --protocol ollama --model qwen2.5:14b
```

> 地址写 `https://api.openai.com` 或 `https://api.openai.com/v1` 都可以，程序会自动补全 `/v1/chat/completions`。

也可以用环境变量（参考 `.env.example`，在终端 export / set 后启动）：

- `BP_PORT`（默认 `18765`）、`BP_HOST`（默认 `127.0.0.1`）、`BP_TOKEN`（局域网开放时必设的访问令牌）
- `OPENAI_BASE_URL`、`OPENAI_API_KEY`、`OPENAI_MODEL`、`AI_PROTOCOL`（`openai` 或 `ollama`）
- `BP_MODEL_FAST` / `BP_MODEL_HEAL`（高速/自愈模型分层）、`BP_TIERED_EXECUTION=1`（启用分层路由）
- `BP_SKILLS_ENABLED=0`（关闭自动匹配技能）、`BP_SKILL_AUTO_HEAL=0`（关闭单步自愈）

启动后如果想换模型或填 Key，直接到 **扩展选项 → AI 模型与技能** 修改并保存，立即生效。

### 第二步：安装 Chrome 扩展

**方式 1：直接装 Release 压缩包（最简单）**

1. 从 [GitHub Releases](https://github.com/answertsundere/browserpilot/releases) 下载 `browserpilot-extension-0.30.0.zip`。
2. 解压到一个文件夹，确认文件夹里能直接看到 `manifest.json`。
3. 浏览器地址栏打开 `chrome://extensions`，右上角打开「开发者模式」，点「加载已解压的扩展程序」，选中刚解压的文件夹。

**方式 2：从源码目录加载**

1. 打开 `chrome://extensions` → 开启「开发者模式」→「加载已解压的扩展程序」。
2. 选择本仓库里的 `extension/` 目录。
3. 点浏览器右上角工具栏的 BrowserPilot 图标打开侧栏。

### 第三步：体验 0 Token 技能与事件哨兵

- **编译技能**：让 AI 完成一个多步网页任务后，点回答下方的 **🧬 编译为技能**；或者点侧栏录制按钮手动演示一遍，保存为工作流（会自动同步编译成确定性技能）。
- **0 Token 直跑**：展开侧栏「工作流」面板，点技能卡片上的 **0 Token 直跑**；也可以直接在对话框输入「运行技能 + 名称」。遇到页面改版会自动做单步自愈；遇到密码框会暂停让你登录（或用本机已存账号自动登录），完成后接着跑剩下的步骤。
- **API 分页重放**：让 AI「用 API Sense 看一下当前列表的分页接口并重放前 3 页」，它会先用 `browser_api` 列出模板再重放汇总。
- **事件哨兵**：浏览器打开 `http://127.0.0.1:18765/api/ext/hub` 进入进化总控台，切到 **📡 事件哨兵** 新建监控规则。先在「成员与版本」标签页复制你本机浏览器的 `client_id` 填入（或保持该浏览器扩展在线），设置巡检 URL、CSS 选择器（可选）、触发条件、关键词与间隔秒数即可。

### 自动更新机制

当扩展连接着运行中的 `standalone.py` 时，侧栏的「检查更新 / 自动更新」会请求 `/api/ext/release`：
1. 优先检查后端目录下 `server/static/browserpilot-extension-X.Y.Z.zip`；
2. 若本地没有静态包，自动回退查询 GitHub Releases 最新版本（下载经本地后端代理并校验 SHA-256）；
3. 通过浏览器 File System Access 目录授权原地覆盖更新并 `chrome.runtime.reload()` 重载，不用手动重新加载扩展。

---

## 安全与隐私说明

- **密码不出本机**：账号密码存在你自己浏览器的 `chrome.storage.local` 里。发给大模型的只有脱敏账号元信息（标签、域名、用户名、是否允许自动登录），绝不包含密码明文。录制脚本中的密码输入会被替换为 `{{密码}}` 并在执行时从本机账号库读取或暂停交给你手动输入。
- **防网页偷调本机接口**：本机后端校验 `Origin` 与 `Host`，拒绝普通网页跨站发请求调用 `/api/ext/*` 控制你的浏览器。若要绑定 `0.0.0.0` 给局域网其他电脑用，请务必加 `--token`（或 `BP_TOKEN`）。
- **安全模式**：侧栏可随时切换 **自动 / 确认 / 只读** 三档；支付/验证码/收银台等敏感页面自动禁止 `eval` 提交与回车提交。

---

## 开发与测试

```bash
# 完整测试（零泄漏扫描、语法检查、v0.30 核心契约、服务端单测、本地 HTTP 检查、真 Chrome E2E）
python tests/test_suite.py

# 无 Chrome 环境下只跑前 4+1 段
python tests/test_suite.py --no-browser

# 单独跑 v0.30 契约测试
python tests/test_v030.py

# 打包扩展 zip（输出到 dist/，内置防泄漏审计）
python build.py
```

## 开源许可

MIT — 详见 [LICENSE](LICENSE)。
