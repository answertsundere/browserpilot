"use strict";
(() => {
  const $ = (s) => document.querySelector(s);
  const RC = window.__RUNTIME_CFG || { edition: "open", brandName: "ReplayPilot", defaultDash: "http://127.0.0.1:18765", enableFleet: false };
  const PROFILE = window.__AGENT_PROFILE || { edition: RC.edition || "open", brandName: RC.brandName || "ReplayPilot", defaultDash: RC.defaultDash || "http://127.0.0.1:18765" };
  const DEF = { dash: PROFILE.defaultDash || RC.defaultDash || "http://127.0.0.1:18765", token: "", clientId: "", operatorName: "", safetyMode: "auto", readonlyDomains: "", inputBackend: "auto", stealthDomainsExtra: "", hardCooldownMin: 20, quotaPerMin: 180, cdpIdleSec: 25, siteExtremeStealth: false, flywheelEnabled: true, flywheelAutoProbe: true, flywheelDomains: "", flywheelNodeLabel: "", envLabel: "", envTags: "", envMode: "" };
  const THEME = window.__agentTheme;

  document.title = (PROFILE.brandFull || PROFILE.brandName || "ReplayPilot") + " · 设置";
  if ($("#opt-brand")) $("#opt-brand").textContent = PROFILE.brandName || "ReplayPilot";
  if ($("#dash")) $("#dash").placeholder = DEF.dash;
  const acctPh = PROFILE.accountPlaceholder || RC.accountPlaceholder || { label: "如：管理后台 · 主账号", domains: "app.example.com, login.example.com" };
  if ($("#acct-label")) $("#acct-label").placeholder = acctPh.label || "";
  if ($("#acct-domains")) $("#acct-domains").placeholder = acctPh.domains || "";
  if ($("#opt-footer") && (PROFILE.footerText || RC.footerText)) $("#opt-footer").textContent = PROFILE.footerText || RC.footerText;
  if (!RC.enableFleet) {
    if ($("#fleet-card")) $("#fleet-card").style.display = "none";
    const fn = document.querySelector('nav.side-nav a[href="#fleet-card"]');
    if (fn) fn.style.display = "none";
  }
  if (Array.isArray(PROFILE.capabilities) && $("#cap-list")) {
    $("#cap-list").innerHTML = PROFILE.capabilities.map((x) => "<li>" + x + "</li>").join("");
  }

  // 双主题控制与侧栏同步
  function syncThemeCards() {
    if (!THEME) return;
    const { theme, scheme } = THEME.get();
    document.querySelectorAll("[data-opt-theme]").forEach((b) => b.classList.toggle("active", b.dataset.optTheme === theme));
    document.querySelectorAll("[data-opt-scheme]").forEach((b) => b.classList.toggle("active", b.dataset.optScheme === scheme));
  }
  if (THEME) {
    THEME.onChange(syncThemeCards);
    THEME.load().then(syncThemeCards);
  }
  document.querySelectorAll("[data-opt-theme]").forEach((b) => b.addEventListener("click", () => THEME && THEME.save(b.dataset.optTheme, null)));
  document.querySelectorAll("[data-opt-scheme]").forEach((b) => b.addEventListener("click", () => THEME && THEME.save(null, b.dataset.optScheme)));

  // 左侧导航高亮
  const navLinks = Array.from(document.querySelectorAll("nav.side-nav a"));
  navLinks.forEach((a) => a.addEventListener("click", () => {
    navLinks.forEach((x) => x.classList.remove("active"));
    a.classList.add("active");
  }));
  if (typeof IntersectionObserver !== "undefined") {
    const io = new IntersectionObserver((entries) => {
      const vis = entries.filter((e) => e.isIntersecting).sort((a, b) => b.intersectionRatio - a.intersectionRatio)[0];
      if (!vis) return;
      const id = "#" + vis.target.id;
      navLinks.forEach((a) => a.classList.toggle("active", a.getAttribute("href") === id));
    }, { rootMargin: "-20% 0px -65% 0px", threshold: [0.1, 0.5] });
    document.querySelectorAll("main.content section[id]").forEach((s) => io.observe(s));
  }

  $("#ver").textContent = chrome.runtime.getManifest().version;

  // ---- v0.32.0 组件飞轮设置面板
  (function initFlywheelCard() {
    const $f = (id) => document.getElementById(id);
    if (!$f("flywheel-save")) return;
    const fwDefaults = {
      flywheelEnabled: true,
      flywheelAutoProbe: true,
      flywheelDomains: "", flywheelNodeLabel: "", flywheelNodeId: ""
    };
    function fillStatus(extraText) {
      chrome.runtime.sendMessage({ type: "flywheelStatus" }, (st) => {
        if (!st || !st.ok) { $f("flywheel-status").textContent = extraText || "无法读取后台状态（确认扩展已重载）"; return; }
        const lp = st.lastPull && st.lastPull.ts ? new Date(st.lastPull.ts).toLocaleTimeString() : "尚未同步";
        $f("flywheel-status").textContent =
          "本机节点 ID：" + st.nodeId + (st.nodeLabel ? "（" + st.nodeLabel + "）" : "") + "\n" +
          "飞轮开关：" + (st.enabled ? "已开启" : "未开启（本地仍可用‘挖掘当前网页组件’做本地只读查看）") +
          " · 跨机验证：" + (st.autoProbe ? "参与" : "不参与") + "\n" +
          "已缓存生效配方：" + st.cachedRecipes + " 个 · 待上报队列：" + st.queuedReports + " 条 · 上次同步：" + lp +
          (st.lastPull && st.lastPull.error ? "（" + st.lastPull.error + "）" : "") +
          (extraText ? "\n" + extraText : "");
      });
    }
    chrome.storage.local.get(fwDefaults, (fs) => {
      $f("flywheel-enabled").checked = !!fs.flywheelEnabled;
      $f("flywheel-auto-probe").checked = !!fs.flywheelAutoProbe;
      $f("flywheel-domains").value = Array.isArray(fs.flywheelDomains) ? fs.flywheelDomains.join(", ") : (fs.flywheelDomains || "");
      $f("flywheel-node-label").value = fs.flywheelNodeLabel || "";
      fillStatus();
    });
    $f("flywheel-save").onclick = () => {
      const val = {
        flywheelEnabled: $f("flywheel-enabled").checked,
        flywheelAutoProbe: $f("flywheel-auto-probe").checked,
        flywheelDomains: $f("flywheel-domains").value || "",
        flywheelNodeLabel: $f("flywheel-node-label").value.trim()
      };
      chrome.storage.local.set(val, () => {
        $f("flywheel-msg").textContent = "已保存并即时生效";
        setTimeout(() => { $f("flywheel-msg").textContent = ""; }, 2500);
        fillStatus();
      });
    };
    $f("flywheel-mine-now").onclick = () => {
      $f("flywheel-msg").textContent = "正在扫描当前网页组件…";
      chrome.runtime.sendMessage({ type: "flywheelMineNow", report: $f("flywheel-enabled").checked }, (r) => {
        if (chrome.runtime.lastError) { $f("flywheel-msg").textContent = "调用失败：" + chrome.runtime.lastError.message; return; }
        if (r && r.ok) {
          const brief = (r.components || []).slice(0, 12).map(c => c.family + " " + c.selector + " [" + c.status + "]").join("\n");
          fillStatus("当前网页共识别 " + r.count + " 个可见组件，本次上报 " + (r.reported || 0) + " 条：\n" + brief);
          $f("flywheel-msg").textContent = "挖掘完成";
        } else {
          $f("flywheel-msg").textContent = "挖掘失败：" + ((r && (r.error || r.message)) || "请先切换到普通网页标签页");
        }
      });
    };
    $f("flywheel-pull-now").onclick = () => {
      chrome.runtime.sendMessage({ type: "flywheelPullNow" }, (r) => {
        if (r && r.ok) fillStatus("已从中心拉取生效配方 " + r.recipes + " 个，待执行验证任务 " + r.probes + " 个（后台异步执行）");
        else fillStatus("同步未成功：" + ((r && r.error) || "中心未开启或不可达"));
      });
    };
  })();


  // ---- v0.33.0 环境注册卡片
  (function initEnvCard() {
    const $f = (id) => document.getElementById(id);
    if (!$f("env-save")) return;
    function fillStatus(extra) {
      chrome.runtime.sendMessage({ type: "envStatus" }, (st) => {
        if (!st || !st.ok) { $f("env-status").textContent = extra || "无法读取注册状态（确认扩展已重载）"; return; }
        $f("env-status").textContent =
          "环境 ID：" + st.env_id + " · 代数：" + st.generation + " · 连接：" + (st.connection_id || "（未注册）") + "\n" +
          "client_id：" + st.client_id + " · 模式：" + st.mode + (st.mode === "background" ? "（AI 不置前）" : "") + "\n" +
          "中心注册：" + (st.registered ? "已注册" : "未注册（看板地址保存后会自动注册）") + (st.revoked ? " · 曾被新连接顶替，已重新注册" : "") +
          " · 协议 v" + st.protocol_version + " · 扩展 v" + st.extension_version + (extra ? "\n" + extra : "");
      });
    }
    chrome.storage.local.get({ envLabel: "", envTags: "", envMode: "" }, (es) => {
      $f("env-label").value = es.envLabel || "";
      $f("env-tags").value = es.envTags || "";
      $f("env-mode-background").checked = es.envMode === "background";
      fillStatus();
    });
    $f("env-save").onclick = () => {
      const mode = $f("env-mode-background").checked ? "background" : "focus";
      chrome.storage.local.set({ envLabel: $f("env-label").value.trim(), envTags: $f("env-tags").value.trim(), envMode: mode }, () => {
        chrome.runtime.sendMessage({ type: "envSetMode", mode }, (r) => {
          $f("env-msg").textContent = (r && r.ok) ? "已保存，环境 " + mode + " 模式生效" : "保存失败";
          setTimeout(() => { $f("env-msg").textContent = ""; }, 2500);
          setTimeout(fillStatus, 800);
        });
      });
    };
    $f("env-status-btn").onclick = () => fillStatus();
  })();

  chrome.storage.local.get(DEF, (s) => {
    $("#dash").value = s.dash; $("#token").value = s.token; $("#operator").value = s.operatorName || ""; $("#cid").textContent = s.clientId || "(首次运行时生成)";
    syncSafetyUI(s.safetyMode || "auto");
    if ($("#readonly-domains")) $("#readonly-domains").value = s.readonlyDomains || "";
    if ($("#input-backend")) {
      $("#input-backend").value = s.inputBackend || "auto";
      $("#stealth-domains-extra").value = Array.isArray(s.stealthDomainsExtra) ? s.stealthDomainsExtra.join(", ") : (s.stealthDomainsExtra || "");
      $("#hard-cooldown-min").value = s.hardCooldownMin || 20;
      $("#quota-per-min").value = s.quotaPerMin || 180;
      $("#cdp-idle-sec").value = s.cdpIdleSec || 25;
      $("#site-extreme-stealth").checked = !!s.siteExtremeStealth;
      if (RC.enableSitePanel) $("#exec-site-box").style.display = "";
    }
  });


  // ---- v0.31.0 执行引擎与隐身设置（写 chrome.storage.local，SW storage.onChanged 实时生效）
  if ($("#exec-save")) {
    const renderCdList = async () => {
      try {
        const r = await chrome.runtime.sendMessage({ type: "getCooldowns" });
        const list = (r && r.cooldowns) || [];
        const box = $("#exec-cooldowns");
        box.innerHTML = "";
        if (!list.length) { box.textContent = "当前没有处于冷却锁定中的站点（运行正常）。"; return; }
        list.forEach((c) => {
          const line = document.createElement("div");
          line.style.cssText = "display:flex;gap:8px;align-items:center;justify-content:space-between;padding:5px 8px;border:1px solid rgba(220,38,38,.25);border-radius:8px;margin-bottom:4px;background:rgba(254,242,242,.5)";
          const t = document.createElement("span");
          const leftMin = Math.max(1, Math.ceil((Number(c.cooldown_sec || 0)) / 60));
          t.textContent = c.host + " · 剩余约 " + leftMin + " 分钟（" + (c.reason || "硬风控") + "）";
          const b = document.createElement("button");
          b.type = "button"; b.className = "ghost"; b.style.cssText = "padding:2px 8px;font-size:11px";
          b.textContent = "解除";
          b.onclick = async () => { await chrome.runtime.sendMessage({ type: "clearCooldown", host: c.host }); renderCdList(); };
          line.appendChild(t); line.appendChild(b); box.appendChild(line);
        });
      } catch (e) { $("#exec-cooldowns").textContent = "读取冷却状态失败：" + (e && e.message || e); }
    };
    $("#exec-save").onclick = () => {
      const mm = Math.max(5, Math.min(Number($("#hard-cooldown-min").value) || 20, 120));
      const qp = Math.max(30, Math.min(Number($("#quota-per-min").value) || 180, 600));
      const ci = Math.max(10, Math.min(Number($("#cdp-idle-sec").value) || 25, 120));
      const val = {
        inputBackend: $("#input-backend").value || "auto",
        stealthDomainsExtra: $("#stealth-domains-extra").value || "",
        hardCooldownMin: mm, quotaPerMin: qp, cdpIdleSec: ci,
        siteExtremeStealth: !!$("#site-extreme-stealth").checked
      };
      chrome.storage.local.set(val, () => {
        $("#exec-msg").textContent = "已保存并即时生效";
        setTimeout(() => { $("#exec-msg").textContent = ""; }, 3000);
      });
    };
    if ($("#exec-refresh-cd")) $("#exec-refresh-cd").onclick = renderCdList;
    renderCdList();
  }

  // ---- AI 模型与技能配置（v0.37.5 支持预设下拉、即时拉取、真实对话验证、深度思考自动降级）
  async function aiDashJson(path, method, bodyObj, timeoutMs) {
    const r = await chrome.runtime.sendMessage({
      type: "dash", path, method: method || "GET",
      body: bodyObj ? JSON.stringify(bodyObj) : undefined,
      timeoutMs: timeoutMs || 30000
    });
    if (r && r.data) return r.data;
    return { ok: false, error: (r && (r.error || r.text)) || "请求失败（请先在看板连接卡片保存并测试看板地址）" };
  }
  function aiEscHtml(x) {
    return String(x == null ? "" : x).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  }
  function aiMsgSet(t, kind) {
    const m = $("#ai-msg");
    if (!m) return;
    m.textContent = t || "";
    m.className = "msg" + (kind ? " " + kind : "");
  }
  let aiPresetCache = null;
  function aiFillModelOptions(models, details) {
    const ms = Array.isArray(models) ? models : [];
    if ($("#ai-models-dl")) $("#ai-models-dl").innerHTML = ms.map((m) => '<option value="' + aiEscHtml(m) + '"></option>').join("");
    const sel = $("#ai-model-select");
    if (sel) {
      const cur = $("#ai-model").value.trim();
      const thMap = {};
      (details || []).forEach((d) => { if (d && d.id) thMap[d.id] = d.thinking; });
      sel.innerHTML = '<option value="">下拉选模型（共 ' + ms.length + ' 个）</option>' + ms.map((m) => '<option value="' + aiEscHtml(m) + '">' + aiEscHtml(m) + (thMap[m] === true ? " · 思考" : "") + '</option>').join("");
      if (ms.includes(cur)) sel.value = cur;
    }
  }
  function aiRenderGroupsPreview(ov) {
    const box = $("#ai-groups-preview");
    if (!box || !ov) return;
    const groups = ov.groups || [];
    box.innerHTML = groups.map((g, i) => {
      const dotC = g.reachable ? "var(--ok)" : "var(--err)";
      return '<span style="display:inline-flex;align-items:center;gap:5px;padding:3px 8px;border:1px solid var(--border-subtle);border-radius:999px;background:var(--bg-surface)">' +
        '<span style="width:6px;height:6px;border-radius:50%;background:' + dotC + '"></span>' + aiEscHtml(g.label) + '（' + (g.models || []).length + ' 个）</span>';
    }).join("");
  }
  async function loadAiPresetOptions() {
    if (!$("#ai-preset")) return;
    const ov = await aiDashJson("/api/ext/models", "GET", null, 20000);
    if (!ov || !ov.ok) return;
    aiPresetCache = ov;
    aiRenderGroupsPreview(ov);
    const opts = ['<option value="">选择预设自动填入（也可手动填写下方地址）</option>'];
    (ov.groups || []).forEach((g) => {
      opts.push('<option value="' + aiEscHtml(g.ai_url) + '" data-proto="' + aiEscHtml(g.ai_protocol) + '" data-preset="' + aiEscHtml(g.matched_preset_id || g.preset_id || "") + '" data-models="' + aiEscHtml((g.models || []).join("\n")) + '">' + aiEscHtml(g.label) + (g.reachable ? "" : "（当前离线）") + '</option>');
    });
    (ov.templates || []).forEach((t) => {
      opts.push('<option value="' + aiEscHtml(t.ai_url) + '" data-proto="' + aiEscHtml(t.ai_protocol) + '" data-preset="' + aiEscHtml(t.preset_id || "") + '" data-models="">' + aiEscHtml(t.label) + '</option>');
    });
    $("#ai-preset").innerHTML = opts.join("");
  }
  async function loadAiCfg() {
    if (!$("#ai-model")) return;
    const cfg = await aiDashJson("/api/ext/config", "GET", null, 15000);
    if (!cfg || !cfg.ok) { aiMsgSet("未能连接后端（请先在上方保存并测试看板连接）", "err"); return; }
    $("#ai-protocol").value = cfg.ai_protocol === "ollama" ? "ollama" : "openai";
    $("#ai-url").value = cfg.ai_url || "";
    $("#ai-model").value = cfg.model || "";
    $("#ai-key").value = "";
    $("#ai-key").placeholder = cfg.has_api_key ? "已设置 API Key（留空表示不修改）" : "sk-...（本地服务可留空）";
    if ($("#ai-model-fast")) $("#ai-model-fast").value = cfg.model_fast || "";
    if ($("#ai-model-heal")) $("#ai-model-heal").value = cfg.model_heal || "";
    if ($("#ai-think")) $("#ai-think").checked = cfg.think !== false;
    if ($("#ai-vision")) $("#ai-vision").checked = cfg.vision_enabled !== false;
    if ($("#ai-skills-enabled")) $("#ai-skills-enabled").checked = cfg.skills_enabled !== false;
    if ($("#ai-skill-heal")) $("#ai-skill-heal").checked = cfg.skill_auto_heal !== false;
    if ($("#ai-auto-login")) $("#ai-auto-login").checked = cfg.allow_login_auto !== false;
    // also prefill dropdown for current endpoint (best-effort, no UI noise)
    aiDashJson("/api/ext/config", "POST", { action: "probe_models", ai_url: cfg.ai_url, ai_protocol: cfg.ai_protocol }, 12000).then((r) => {
      if (r && r.ok && (r.models || []).length) aiFillModelOptions(r.models, r.model_details);
    }).catch(() => {});
    loadAiPresetOptions();
  }
  if ($("#ai-save")) {
    loadAiCfg();
    if (location.hash === "#ai-card") {
      setTimeout(() => { const c = $("#ai-card"); if (c) c.scrollIntoView({ behavior: "smooth", block: "start" }); }, 120);
    }
    $("#ai-preset").addEventListener("change", () => {
      const sel = $("#ai-preset");
      const opt = sel.options[sel.selectedIndex];
      if (!opt || !opt.value) return;
      $("#ai-url").value = opt.value;
      $("#ai-protocol").value = opt.getAttribute("data-proto") === "ollama" ? "ollama" : "openai";
      const ms = (opt.getAttribute("data-models") || "").split("\n").map((x) => x.trim()).filter(Boolean);
      if (ms.length) $("#ai-model").value = ms[0];
      aiFillModelOptions(ms, []);
      $("#ai-key").value = "";
      $("#ai-key").placeholder = opt.getAttribute("data-preset") ? "预设已配内置访问方式（也可覆盖填入自己的 Key）" : "填入该接口的 API Key（可留空）";
      aiMsgSet("已填入预设「" + opt.textContent.replace(/（.*$/, "") + "」到表单（尚未保存生效），可点「保存 AI 配置」或先「测试连接 / 拉取模型」", "");
    });
    if ($("#ai-model-select")) {
      $("#ai-model-select").addEventListener("change", () => {
        const v = $("#ai-model-select").value;
        if (v) $("#ai-model").value = v;
      });
    }
    $("#ai-save").addEventListener("click", async () => {
      aiMsgSet("保存中…", "");
      const body = {
        ai_url: $("#ai-url").value.trim(), ai_protocol: $("#ai-protocol").value, model: $("#ai-model").value.trim(),
        model_fast: ($("#ai-model-fast") || {}).value || "", model_heal: ($("#ai-model-heal") || {}).value || "",
        think: !!($("#ai-think") || {}).checked, vision_enabled: !!($("#ai-vision") || {}).checked,
        skills_enabled: !!($("#ai-skills-enabled") || {}).checked, skill_auto_heal: !!($("#ai-skill-heal") || {}).checked,
        allow_login_auto: !!($("#ai-auto-login") || {}).checked, persist: true, persist_key: !!($("#ai-persist-key") || {}).checked
      };
      if ($("#ai-key").value.trim()) body.ai_api_key = $("#ai-key").value.trim();
      const selP = $("#ai-preset");
      const selOpt = selP && selP.selectedIndex >= 0 ? selP.options[selP.selectedIndex] : null;
      if (selOpt && selOpt.getAttribute("data-preset") && selOpt.value === body.ai_url && (selOpt.getAttribute("data-proto") || "openai") === body.ai_protocol) {
        body.preset_id = selOpt.getAttribute("data-preset");
      }
      const r = await aiDashJson("/api/ext/config", "POST", body, 20000);
      if (r && r.ok) { aiMsgSet("已保存并立即生效 · 模型 " + r.model + "（思考 " + (r.think ? "开" : "关") + " · API Key " + (r.has_api_key ? "已设置" : "未设置") + "）", "ok"); loadAiCfg(); loadAiPresetOptions(); }
      else aiMsgSet("保存失败：" + ((r && r.error) || "未知错误"), "err");
    });
    $("#ai-probe").addEventListener("click", async () => {
      aiMsgSet("正在用当前表单里的地址与 Key 探测模型列表（无需先保存）…", "");
      const body = { action: "probe_models", ai_url: $("#ai-url").value.trim(), ai_protocol: $("#ai-protocol").value };
      if ($("#ai-key").value.trim()) body.ai_api_key = $("#ai-key").value.trim();
      const r = await aiDashJson("/api/ext/config", "POST", body, 25000);
      const pr = (r && r.probe) || {};
      if (r && pr.ok) {
        const ms = r.models || [];
        aiFillModelOptions(ms, r.model_details);
        if (!$("#ai-model").value.trim() && ms.length) $("#ai-model").value = ms[0];
        aiMsgSet("AI 连接成功（" + (pr.ms || 0) + "ms）· 可用对话模型 " + ms.length + " 个" + (ms.length ? "：" + ms.slice(0, 6).join(", ") + (ms.length > 6 ? " …" : "") : ""), "ok");
      } else {
        aiMsgSet("AI 连接异常：" + ((r && r.error) || pr.error || "请检查地址、协议与 API Key"), "err");
      }
    });
    if ($("#ai-ping")) {
      $("#ai-ping").addEventListener("click", async () => {
        const m = $("#ai-model").value.trim();
        if (!m) { aiMsgSet("请先填写模型名", "err"); return; }
        aiMsgSet("正在向模型 " + m + " 发起一次最小真实对话验证（新模型首次加载可能需十几秒）…", "");
        const body = { action: "probe_models", ai_url: $("#ai-url").value.trim(), ai_protocol: $("#ai-protocol").value, ping_model: m };
        if ($("#ai-key").value.trim()) body.ai_api_key = $("#ai-key").value.trim();
        const r = await aiDashJson("/api/ext/config", "POST", body, 55000);
        if (r && r.ping && r.ping.ok) {
          aiMsgSet("真实对话验证通过！模型 " + r.ping.model + " 用时 " + r.ping.ms + "ms 回复：「" + (r.ping.sample || "") + "」。点「保存 AI 配置」即可应用。", "ok");
        } else {
          aiMsgSet("真实对话验证未通过：" + ((r && (r.ping && r.ping.error || r.error)) || "返回空内容") + "（地址/Key 连不上或模型名不对）", "err");
        }
      });
    }
  }

  let curSafety = "auto";
  function syncSafetyUI(val) {
    curSafety = ["auto", "confirm", "readonly"].includes(val) ? val : "auto";
    document.querySelectorAll("[data-opt-safety]").forEach((b) => b.classList.toggle("active", b.dataset.optSafety === curSafety));
  }
  document.querySelectorAll("[data-opt-safety]").forEach((b) => b.addEventListener("click", () => syncSafetyUI(b.dataset.optSafety)));
  if ($("#safety-save")) {
    $("#safety-save").addEventListener("click", async () => {
      const doms = ($("#readonly-domains").value || "").trim();
      await chrome.storage.local.set({ safetyMode: curSafety, readonlyDomains: doms });
      $("#safety-msg").textContent = "已保存安全策略";
      $("#safety-msg").className = "msg ok";
    });
  }
  const save = async () => { await chrome.storage.local.set({ dash: $("#dash").value.trim().replace(/\/$/, ""), token: $("#token").value.trim(), operatorName: $("#operator").value.trim().slice(0, 40) }); };
  $("#save").addEventListener("click", async () => { await save(); $("#tres").textContent = "已保存"; $("#tres").className = "msg ok"; });
  $("#open").addEventListener("click", () => chrome.tabs.create({ url: $("#dash").value.trim() || DEF.dash }));
  $("#test").addEventListener("click", async () => {
    await save(); $("#tres").textContent = "连接中…"; $("#tres").className = "msg";
    const r = await chrome.runtime.sendMessage({ type: "dash", path: "/api/ext/status" });
    if (r && r.ok && r.data) { $("#tres").textContent = "连接正常 · 模型 " + (r.data.model || "") + " · AI " + (r.data.ai && r.data.ai.ok ? "在线" : "离线"); $("#tres").className = "msg ok"; }
    else { $("#tres").textContent = (r && r.error) || ("失败 HTTP " + (r && r.status)); $("#tres").className = "msg err"; }
  });
  $("#check").addEventListener("click", async () => {
    const out = {};
    out.version = chrome.runtime.getManifest().version;
    out.clientId = (await chrome.storage.local.get({ clientId: "" })).clientId;
    const ping = await chrome.runtime.sendMessage({ type: "ping" }); out.serviceWorker = ping && ping.ok ? "运行中" : "无响应"; out.relayLoop = ping && ping.relay ? "已启动" : "未启动";
    const st = await chrome.runtime.sendMessage({ type: "dash", path: "/api/ext/status" }); out.dash = st && st.ok ? st.data : { error: st && st.error, status: st && st.status };
    if (RC.diagTabPattern) {
      const tabs = await chrome.tabs.query({ url: [RC.diagTabPattern] });
      out.diagTabs = tabs.map((t) => ({ id: t.id, url: t.url, status: t.status }));
      if (RC.diagCookieDomain) {
        try { const cs = await chrome.cookies.getAll({ domain: RC.diagCookieDomain, name: RC.diagCookieName || "session" }); out.diagCookie = cs.length ? "已检测到" : "未检测到（未登录）"; } catch (e) { out.diagCookie = String(e); }
      }
    }
    try { const sp = await chrome.sidePanel.getOptions({}); out.sidePanelEnabled = !!(sp && sp.enabled); } catch (e) { out.sidePanelEnabled = String(e); }
    $("#st").style.display = ""; $("#st").textContent = JSON.stringify(out, null, 2);
  });

  // ---- 站点账号管理（密码仅存本机 chrome.storage.local）
  let acctEditId = "";
  const amsg = (t, k) => { $("#acct-msg").textContent = t || ""; $("#acct-msg").className = "msg" + (k ? " " + k : ""); };
  function resetAcctForm() {
    acctEditId = "";
    $("#acct-label").value = "";
    $("#acct-domains").value = "";
    $("#acct-user").value = "";
    $("#acct-pass").value = "";
    $("#acct-pass").placeholder = "仅存本机 chrome.storage.local";
    $("#acct-note").value = "";
    $("#acct-save").textContent = "保存账号";
    $("#acct-cancel").hidden = true;
  }
  async function loadAccounts() {
    const res = await chrome.runtime.sendMessage({ type: "accountsList" }).catch(() => null);
    const arr = (res && Array.isArray(res.accounts)) ? res.accounts : [];
    $("#acct-allow").checked = !res || res.allowPasswordAutoFill !== false;
    const tb = $("#acct-tbody");
    tb.innerHTML = "";
    $("#acct-table").style.display = arr.length ? "" : "none";
    $("#acct-empty").style.display = arr.length ? "none" : "";
    for (const a of arr) {
      const tr = document.createElement("tr");
      for (const v of [a.label || "—", (a.domains || []).join(", "), a.username || "", a.note || "—"]) {
        const td = document.createElement("td");
        td.textContent = v;
        tr.appendChild(td);
      }
      const ops = document.createElement("td");
      const be = document.createElement("button");
      be.className = "ghost";
      be.textContent = "编辑";
      be.style.marginRight = "6px";
      be.addEventListener("click", () => {
        acctEditId = a.id;
        $("#acct-label").value = a.label || "";
        $("#acct-domains").value = (a.domains || []).join(", ");
        $("#acct-user").value = a.username || "";
        $("#acct-pass").value = "";
        $("#acct-pass").placeholder = "留空则保留原密码";
        $("#acct-note").value = a.note || "";
        $("#acct-save").textContent = "更新账号";
        $("#acct-cancel").hidden = false;
        amsg("正在编辑「" + (a.label || "") + "」", "");
      });
      const bd = document.createElement("button");
      bd.className = "ghost";
      bd.textContent = "删除";
      bd.addEventListener("click", async () => {
        await chrome.runtime.sendMessage({ type: "accountsDelete", id: a.id });
        if (acctEditId === a.id) resetAcctForm();
        amsg("已删除", "ok");
        await loadAccounts();
      });
      ops.appendChild(be);
      ops.appendChild(bd);
      tr.appendChild(ops);
      tb.appendChild(tr);
    }
  }
  $("#acct-allow").addEventListener("change", async (e) => {
    await chrome.runtime.sendMessage({ type: "accountsSetPolicy", allowPasswordAutoFill: !!e.target.checked });
    amsg(e.target.checked ? "已开启自动填写密码登录" : "已关闭密码自动填写", "ok");
  });
  $("#acct-cancel").addEventListener("click", () => { resetAcctForm(); amsg("", ""); });
  $("#acct-save").addEventListener("click", async () => {
    const r = await chrome.runtime.sendMessage({
      type: "accountsSave",
      account: {
        id: acctEditId,
        label: $("#acct-label").value,
        domains: $("#acct-domains").value,
        username: $("#acct-user").value,
        password: $("#acct-pass").value,
        note: $("#acct-note").value,
        autoLogin: true
      }
    });
    if (!r || !r.ok) { amsg((r && r.error) || "保存失败", "err"); return; }
    resetAcctForm();
    amsg("已保存到本机账号库", "ok");
    await loadAccounts();
  });
  loadAccounts();

  // ---- 蜂群终端
  const FDEF = { "fleet.companion": "http://127.0.0.1:8788", "fleet.token": "", "fleet.profile": "", "fleet.platform": "", "fleet.account": "" };
  chrome.storage.local.get(FDEF, (s) => { $("#fleet-companion").value = s["fleet.companion"]; $("#fleet-token").value = s["fleet.token"]; $("#fleet-profile").value = s["fleet.profile"]; $("#fleet-platform").value = s["fleet.platform"]; $("#fleet-account").value = s["fleet.account"]; });
  const fleetMsg = (t, k) => { $("#fleet-msg").textContent = t || ""; $("#fleet-msg").className = "msg" + (k ? " " + k : ""); };
  $("#fleet-save").addEventListener("click", async () => {
    await chrome.storage.local.set({ "fleet.companion": $("#fleet-companion").value.trim().replace(/\/$/, ""), "fleet.token": $("#fleet-token").value.trim(), "fleet.profile": $("#fleet-profile").value.trim(), "fleet.platform": $("#fleet-platform").value.trim(), "fleet.account": $("#fleet-account").value.trim() });
    const r = await chrome.runtime.sendMessage({ type: "fleet", action: "start" });
    fleetMsg(r && r.ok ? "已启动" : ((r && r.error) || "启动失败"), r && r.ok ? "ok" : "err");
  });
  $("#fleet-stop").addEventListener("click", async () => { await chrome.runtime.sendMessage({ type: "fleet", action: "stop" }); fleetMsg("已停止", ""); });
  $("#fleet-status").addEventListener("click", async () => { const r = await chrome.runtime.sendMessage({ type: "fleet", action: "status" }); fleetMsg(r ? "运行中=" + r.running + " · " + (r.profile || "未配置") : "无响应", r && r.running ? "ok" : ""); });

  // ---- 版本与自动更新
  $("#ver2").textContent = chrome.runtime.getManifest().version;
  const umsg = (t, k) => { $("#upd-msg").textContent = t || ""; $("#upd-msg").className = "msg" + (k ? " " + k : ""); };
  async function showUpd(st) {
    if (st && st.latest) $("#latest").textContent = "v" + st.latest.version + (st.available ? "（可更新）" : "");
    if (!st) return;
    if (st.busy) umsg("更新中…", "");
    else if (st.error) umsg("上次更新失败：" + st.error, "err");
    else if (st.available) umsg("有新版本 v" + st.latest.version + "，点「立即检查更新」后到侧栏点「立即更新」", "");
    else if (st.applied) umsg("已是最新（最近更新到 v" + st.applied + "）", "ok");
    else umsg("已是最新", "ok");
  }
  $("#upd-check").addEventListener("click", async () => {
    umsg("检查中…", "");
    const r = await chrome.runtime.sendMessage({ type: "updateCheck" });
    if (r && r.ok) { await showUpd(r.state); if (!r.state || !r.state.available) umsg("已是最新（看板 v" + (r.state && r.state.latest ? r.state.latest.version : "?") + "）", "ok"); }
    else umsg((r && r.error) || "检查失败", "err");
  });
  $("#upd-dir").addEventListener("click", async () => {
    try {
      const h = await window.showDirectoryPicker({ id: "installDir", mode: "readwrite", startIn: "drive" });
      const db = await new Promise((res, rej) => { const q = indexedDB.open("browserpilot-updater", 1); q.onupgradeneeded = () => q.result.createObjectStore("kv"); q.onsuccess = () => res(q.result); q.onerror = () => rej(q.error); });
      await new Promise((res, rej) => { const t = db.transaction("kv", "readwrite"); t.objectStore("kv").put(h, "installDir"); t.oncomplete = res; t.onerror = () => rej(t.error); });
      umsg("已记住安装目录：" + (h.name || ""), "ok");
    } catch (e) { if ((e && e.name) !== "AbortError") umsg("选择失败：" + ((e && e.message) || e), "err"); }
  });
  chrome.runtime.sendMessage({ type: "updateStatus" }).then((r) => showUpd(r && r.state));
})();
