"use strict";
(() => {
  const $ = (s) => document.querySelector(s);
  const RC = window.__RUNTIME_CFG || { edition: "open", brandName: "BrowserPilot", defaultDash: "http://127.0.0.1:8765", enableFleet: false };
  const PROFILE = window.__AGENT_PROFILE || { edition: RC.edition || "open", brandName: RC.brandName || "BrowserPilot", defaultDash: RC.defaultDash || "http://127.0.0.1:8765" };
  const DEF = { dash: PROFILE.defaultDash || RC.defaultDash || "http://127.0.0.1:8765", token: "", clientId: "", operatorName: "", safetyMode: "auto", readonlyDomains: "" };
  const THEME = window.__agentTheme;

  document.title = (PROFILE.brandFull || PROFILE.brandName || "BrowserPilot") + " · 设置";
  if ($("#opt-brand")) $("#opt-brand").textContent = PROFILE.brandName || "BrowserPilot";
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
  chrome.storage.local.get(DEF, (s) => {
    $("#dash").value = s.dash; $("#token").value = s.token; $("#operator").value = s.operatorName || ""; $("#cid").textContent = s.clientId || "(首次运行时生成)";
    syncSafetyUI(s.safetyMode || "auto");
    if ($("#readonly-domains")) $("#readonly-domains").value = s.readonlyDomains || "";
  });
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
      const db = await new Promise((res, rej) => { const q = indexedDB.open("yh-ops-updater", 1); q.onupgradeneeded = () => q.result.createObjectStore("kv"); q.onsuccess = () => res(q.result); q.onerror = () => rej(q.error); });
      await new Promise((res, rej) => { const t = db.transaction("kv", "readwrite"); t.objectStore("kv").put(h, "installDir"); t.oncomplete = res; t.onerror = () => rej(t.error); });
      umsg("已记住安装目录：" + (h.name || ""), "ok");
    } catch (e) { if ((e && e.name) !== "AbortError") umsg("选择失败：" + ((e && e.message) || e), "err"); }
  });
  chrome.runtime.sendMessage({ type: "updateStatus" }).then((r) => showUpd(r && r.state));
})();
