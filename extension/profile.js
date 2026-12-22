// BrowserPilot Open-Source Edition — Pluggable Profile & Dual-Theme Controller
"use strict";
(() => {
  const ICONS = {
    browser: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M3.6 9h16.8M3.6 15h16.8M12 3a13 13 0 0 0 0 18M12 3a13 13 0 0 1 0 18"/></svg>',
    chat: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>'
  };

  window.__AGENT_PROFILE = {
    edition: "open",
    brandShort: "BP",
    brandName: "BrowserPilot",
    brandFull: "BrowserPilot — AI Browser Copilot",
    defaultDash: "http://127.0.0.1:18765",
    defaultMode: "browser",
    footerText: "BrowserPilot · Open-Source AI Browser Copilot (MIT)",
    accountPlaceholder: {
      label: "e.g. GitHub / Admin Portal",
      domains: "github.com, app.example.com"
    },
    capabilities: [
      "<b>智能浏览器接管</b>：打开多标签页、结构化读取、点击、输入、滚动与批量执行；操作时有棱镜呼吸光晕、纯矢量 SVG 光标与可随时停止的灵动岛。",
      "<b>深度结构化抽取 &amp; API Sense</b>：一键抽取表格、KPI、规格选项组与分页状态；零额外请求被动捕获页面 JSON/JSONP 并自动递归脱敏。",
      "<b>实时流式思考 &amp; 三档安全护栏</b>：思考过程实时流式展开并同步灵动岛；支持「全自动 / 需确认 / 只读」三档权限与域名只读锁。",
      "<b>演示录制 &amp; 快捷工作流卡片</b>：像演示一样录制网页步骤（密码严格脱敏为 <code>{{密码}}</code>），支持 <code>{{变量}}</code> 参数占位一键复跑。",
      "<b>本地隐私优先</b>：站点账号密码仅保存在本机 <code>chrome.storage.local</code>，多会话历史与账本保存在本机 IndexedDB，支持连接任意 OpenAI 兼容或 Ollama 本地模型。"
    ],
    idleText: {
      browser: "待命中 · 在右侧栏告诉我操作哪个页面",
      chat: "待命中 · BrowserPilot 已连接"
    },
    modes: {
      browser: {
        label: "智能浏览",
        sub: "自动浏览、点击、抽表与录制",
        icon: ICONS.browser,
        placeholder: "让 AI 打开、点击、输入或抽取网页数据…",
        desc: "支持多标签操作、结构化抽表、只读 API Sense、本机账号自动登录与 Set-of-Mark 视觉识别；遇验证码会停下交给你。",
        title: "今天让 AI 帮你完成什么？",
        welcome: "直接描述目标即可，AI 会可视化地打开网页、读取结构、点击/输入并实时汇总数据。底部护盾可随时切换<b>全自动 / 需确认 / 只读</b>。",
        items: [
          ["读当前页", "读取当前网页的标题、核心指标、表格和可操作按钮", ""],
          ["抓趋势榜", "打开 GitHub Trending，提取今日前 10 个项目名称、语言和新增 Star", ""],
          ["资讯摘要", "打开 Hacker News 首页，总结前 10 条热门标题与链接", ""],
          ["多标签汇总", "列出当前打开的所有标签页，汇总每个页面的核心信息", ""]
        ]
      },
      chat: {
        label: "网页问答",
        sub: "围绕当前页深度阅读与分析",
        icon: ICONS.chat,
        placeholder: "问我关于当前页面或研究任务的问题…",
        desc: "基于当前页面内容、圈选截图与已采集账本进行问答、对比和总结。",
        title: "想分析什么内容？",
        welcome: "可直接对当前页面提问，或点底部「<b>圈选</b>」框出图表/表格区域让 AI 精准解读。",
        items: [
          ["总结页面", "用 3 个要点总结当前页面的核心信息与关键数据", ""],
          ["提取表格", "提取当前页面所有表格并整理成清晰的 Markdown 表格", ""],
          ["对比分析", "对比我已打开的几个页面内容，列出差异与结论", ""],
          ["转成工作流", "帮我把刚才的查询步骤整理成可复用的工作流指令", ""]
        ]
      }
    }
  };

  // Dual-Theme Controller: claude / apple + auto / light / dark
  const VALID_THEMES = new Set(["claude", "apple"]);
  const VALID_SCHEMES = new Set(["auto", "light", "dark"]);
  let curTheme = "claude";
  let curScheme = "auto";
  const listeners = [];

  function apply(theme, scheme) {
    curTheme = VALID_THEMES.has(theme) ? theme : "claude";
    curScheme = VALID_SCHEMES.has(scheme) ? scheme : "auto";
    document.documentElement.dataset.theme = curTheme;
    document.documentElement.dataset.scheme = curScheme;
    listeners.forEach((fn) => { try { fn(curTheme, curScheme); } catch (_) {} });
    return { theme: curTheme, scheme: curScheme };
  }

  async function save(theme, scheme) {
    const next = apply(theme != null ? theme : curTheme, scheme != null ? scheme : curScheme);
    try {
      if (typeof chrome !== "undefined" && chrome.storage && chrome.storage.local) {
        await chrome.storage.local.set({ uiTheme: next.theme, uiScheme: next.scheme });
      }
    } catch (_) {}
    return next;
  }

  async function load() {
    let t = "claude", s = "auto";
    try {
      if (typeof chrome !== "undefined" && chrome.storage && chrome.storage.local) {
        const res = await chrome.storage.local.get({ uiTheme: "claude", uiScheme: "auto" });
        t = res.uiTheme;
        s = res.uiScheme;
      }
    } catch (_) {}
    return apply(t, s);
  }

  function onChange(fn) { if (typeof fn === "function") listeners.push(fn); }

  if (typeof chrome !== "undefined" && chrome.storage && chrome.storage.onChanged) {
    chrome.storage.onChanged.addListener((ch, area) => {
      if (area !== "local") return;
      if (ch.uiTheme || ch.uiScheme) {
        apply(
          ch.uiTheme ? ch.uiTheme.newValue : curTheme,
          ch.uiScheme ? ch.uiScheme.newValue : curScheme
        );
      }
    });
  }

  window.__agentTheme = { load, save, apply, onChange, get: () => ({ theme: curTheme, scheme: curScheme }) };
  apply(curTheme, curScheme);
})();
