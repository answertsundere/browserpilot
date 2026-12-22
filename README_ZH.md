<div align="center">

# BrowserPilot

**开源通用 AI 浏览器副驾 · 旗舰级双主题 UI（Claude 暖雅 &amp; Apple 极简）**

*可视化接管 · 视角跟随与智能标签页复用 · 实时流式思考 · 零额外请求 API Sense · 交付物工坊（数值标注直线折线图/Excel/HTML 报表） · Hub Studio 控制台 · 三档安全护栏 · 演示录制与工作流卡片*

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Manifest V3](https://img.shields.io/badge/Chrome%20%2F%20Edge-MV3%20116%2B-0d9488.svg)](extension/manifest.json)
[![Python 3.9+](https://img.shields.io/badge/Backend-Zero--Dep%20Python%203.9%2B-3776ab.svg)](server/standalone.py)

[English](README.md) · [简体中文](README_ZH.md)

<br/>

<img src="docs/screenshots/01-hero-takeover.png" alt="BrowserPilot 可视化接管与灵动岛" width="92%" />

<sub><em>可视化接管层：全视口棱镜呼吸光晕、高 DPI 纯矢量 SVG 光标、HUD 目标锁定框与可悬停急停的灵动岛。</em></sub>

</div>

---

## 核心界面一览

<table>
  <tr>
    <th width="50%">Claude 暖雅编辑风（浅色）</th>
    <th width="50%">Apple 极简科技风（深色）</th>
  </tr>
  <tr>
    <td align="center"><img src="docs/screenshots/02-claude-light.png" alt="Claude 暖雅浅色" width="320" /></td>
    <td align="center"><img src="docs/screenshots/03-apple-dark.png" alt="Apple 极简深色" width="320" /></td>
  </tr>
</table>

<table>
  <tr>
    <th width="50%">实时流式思考 + 实时采集账本</th>
    <th width="50%">三档安全护栏 + L2 确认卡</th>
  </tr>
  <tr>
    <td align="center"><img src="docs/screenshots/04-streaming-think-ledger.png" alt="实时流式思考与账本" width="320" /></td>
    <td align="center"><img src="docs/screenshots/05-safety-confirm.png" alt="安全护栏与确认卡" width="320" /></td>
  </tr>
</table>

<table>
  <tr>
    <th width="34%">演示录制与快捷工作流卡片</th>
    <th width="33%">交付物工坊（图表 / Excel / HTML）</th>
    <th width="33%">双栏设置页与本机账号库</th>
  </tr>
  <tr>
    <td align="center"><img src="docs/screenshots/06-workflow-record.png" alt="快捷工作流卡片" width="240" /></td>
    <td align="center"><img src="docs/screenshots/08-artifacts-studio.png" alt="交付物工坊：直线折线图、Excel 与 HTML 报表" width="240" /></td>
    <td align="center"><img src="docs/screenshots/07-options-vault.png" alt="双栏设置页" width="320" /></td>
  </tr>
</table>

---

## v0.29.0 核心升级亮点

- **智能标签页复用与视角跟随**：默认复用已有同域标签页避免乱开窗口；侧栏内置可点击的 `AI: <标签页>` 聚焦胶囊与紧凑型视角跟随开关。
- **常驻多轮上下文与自主兜底**：跨请求与服务端重启自动恢复最近对话历史（`history_turns`），提取受阻时自主切换策略兜底，不再动辄中断等待人工“三选一”。
- **数值标注直线折线图（交付物工坊）**：零依赖生成**严格直线段 SVG 折线/面积图**（禁止平滑曲线），支持全点位彩色数值标注、多序列防重叠堆叠、视口钳制峰值角标、虚线参考线与底部汇总脚标，同时支持 `.xlsx`（UTF-8 BOM CSV 兜底）与沙箱 HTML 报表。
- **Hub Studio 运维控制台（`/api/ext/hub`）**：内置零依赖 Web 控制台（`http://127.0.0.1:8765/api/ext/hub`），提供全员实时动态流、侧滑步骤回放抽屉、卡点聚类诊断与批量标记已解决、成员别名管理及一键导出 CSV。

---

## 快速开始（30 秒启动）

### 1. 启动零依赖独立服务端

```bash
# 本地 Ollama
python server/standalone.py --ai-url http://127.0.0.1:11434 --protocol ollama --model qwen2.5:14b

# 任意 OpenAI 兼容接口（OpenAI / DeepSeek / vLLM / LM Studio）
python server/standalone.py --ai-url https://api.openai.com --api-key sk-YOUR_KEY --model gpt-4o
```

默认监听 `http://127.0.0.1:8765`。

### 2. 加载浏览器扩展

1. 打开 `chrome://extensions`（或 `edge://extensions`），开启「**开发者模式**」。
2. 点击「**加载已解压的扩展程序**」，选中 `extension/` 目录。
3. 点击工具栏 **BrowserPilot** 图标打开侧栏。

---

## 实机深度压测结果

使用真实 Chrome + 真实 `qwen4-35b-a3b`（OpenAI 流式 + 原生深度思考 + 视觉标注）完成端到端压测：

| 压测场景 | 结果 | 核心实测指标 |
|---|---|---|
| **A. 双层遮挡弹窗 + 6 个交互 SKU 遍历 + API Sense 脱敏** | **PASS** | `6/6` 实时现价与划线价全部准确，首字思考 `0.5s`（`16` 片流式 `think_delta`），敏感 token 零泄漏 |
| **B. 「只读研究」安全护栏硬拦截** | **PASS** | `2.69s` 内拦截危险按钮 `#danger-btn` 点击，服务端真实点击计数 **`0`** |
| **C. Set-of-Mark `browser_vision` 视觉标注** | **PASS** | 正常生成编号红框截图与坐标清单 |
| **D. 全仓防泄漏审计 &amp; 自包含测试套件** | **PASS** | JS/Python 语法、单测契约、Chrome 端到端、录制密码脱敏全部通过 |

---

## 隐私与安全边界

- 站点账号密码仅存本机 `chrome.storage.local`，绝不进入快照、轨迹或服务端日志。
- `api_sense.js` 与服务端 `redact()` 自动递归脱敏密码、Token、Cookie、手机号、银行卡号与邮箱。
- 演示录制模式永不读取 `type="password"` 明文，统一替换为 `{{密码}}`。

## 开源协议

基于 [MIT License](LICENSE) 开源。欢迎提交 Issue / PR！
