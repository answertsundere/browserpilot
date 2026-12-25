/* 网页工作室 · Mode B 多方案分屏编排页（运行在 chrome-extension:// 页面）
 * 3 个并排 iframe 各自加载 ?id=<aid>&studio=1&branch=1|2|3，每个 iframe 内的控制器独立工作。
 * 本页用 contentWindow.postMessage 精确逐栏发送命令，靠 e.source 匹配路由响应与事件，互不串扰。
 */
(() => {
  "use strict";
  const qs = new URLSearchParams(location.search);
  const AID = String(qs.get("id") || "").trim().toLowerCase();
  const $ = (s) => document.querySelector(s);
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

  if (!/^[a-f0-9]{16}$/.test(AID)) {
    document.body.innerHTML = "<div style='padding:40px;font-size:14px'>缺少有效的网页 id 参数（应形如 studio_lab.html?id=xxxxxxxxxxxxxxxx）</div>";
    return;
  }

  const COLORS = ["#2563eb", "#e11d48", "#059669"];
  $("#aidLabel").textContent = "ID: " + AID;

  function swSend(msg, timeoutMs = 20000) {
    return new Promise((resolve) => {
      let done = false;
      const timer = setTimeout(() => { if (!done) { done = true; resolve({ ok: false, error: "timeout" }); } }, timeoutMs);
      try {
        chrome.runtime.sendMessage(msg, (r) => {
          if (done) return;
          done = true;
          clearTimeout(timer);
          const err = chrome.runtime.lastError;
          resolve(err ? { ok: false, error: err.message } : (r || { ok: true }));
        });
      } catch (e) { if (!done) { done = true; clearTimeout(timer); resolve({ ok: false, error: String(e) }); } }
    });
  }

  let dash = (typeof window.__RUNTIME_CFG !== "undefined" && window.__RUNTIME_CFG.defaultDash) || "http://127.0.0.1:8765";
  let myTabId = 0;
  const cols = [];
  let reqSeq = 0;
  const pending = new Map(); // reqId -> {col, resolve, timer}
  let running = false;

  async function loadDash() {
    try {
      const st = await chrome.storage.local.get({ dash });
      dash = String(st.dash || dash).replace(/\/$/, "");
    } catch (_) { dash = dash.replace(/\/$/, ""); }
  }

  function colUrl(branch) {
    return dash + "/api/ext/artifact?id=" + AID + "&studio=1&studio_embed=1&branch=" + branch + "&_r=" + Date.now();
  }

  function sendTo(col, cmdObj, timeoutMs = 240000) {
    return new Promise((resolve) => {
      const reqId = "sl" + (++reqSeq) + "_" + Math.random().toString(36).slice(2, 6);
      const timer = setTimeout(() => {
        if (!pending.has(reqId)) return;
        pending.delete(reqId);
        resolve({ ok: false, error: "分屏响应超时（" + Math.round(timeoutMs / 1000) + "s）" });
      }, timeoutMs);
      pending.set(reqId, { col, resolve, timer });
      try {
        col.iframe.contentWindow.postMessage(Object.assign({ ns: "yh-studio", type: "cmd", reqId }, cmdObj), "*");
      } catch (e) {
        clearTimeout(timer);
        pending.delete(reqId);
        resolve({ ok: false, error: String(e && e.message || e) });
      }
    });
  }

  function colLog(col, text, color) {
    col.logEl.classList.add("show");
    const d = document.createElement("div");
    if (color) d.style.color = color;
    d.textContent = String(text || "").slice(0, 160);
    col.logEl.appendChild(d);
    while (col.logEl.children.length > 30) col.logEl.removeChild(col.logEl.firstChild);
    col.logEl.scrollTop = col.logEl.scrollHeight;
  }

  function onEvent(col, ev) {
    if (!ev) return;
    if (ev.kind === "ready") {
      col.ready = true;
      col.version = ev.version || col.version;
      col.stEl.textContent = "就绪 · v" + col.version;
    } else if (ev.kind === "plan") {
      col.versionBeforeRun = col.version;
      col.stEl.textContent = "规划中：" + String(ev.summary || "").slice(0, 24);
      colLog(col, "方案：" + (ev.summary || ""), COLORS[col.idx]);
    } else if (ev.kind === "log" || ev.kind === "task" || ev.kind === "ok" || ev.kind === "fail" || ev.kind === "error" || ev.kind === "saved") {
      if (ev.text) {
        colLog(col, ev.text, ev.color);
        if (ev.kind === "task" || ev.kind === "ok") col.stEl.textContent = String(ev.text).slice(0, 36);
      }
    } else if (ev.kind === "saved") {
      col.version = ev.version || col.version;
    } else if (ev.kind === "test_report" && ev.report) {
      col.stEl.textContent = "测试 " + ev.report.passed + "/" + ev.report.total + (ev.report.all_pass ? " ✅" : "");
      col.testReport = ev.report;
    } else if (ev.kind === "done") {
      col.running = false;
      col.version = ev.version || col.version;
      const r = ev.report || {};
      col.lastDone = r;
      const allPass = r.all_pass || (ev.ok && r.test_report && r.test_report.all_pass);
      col.stEl.textContent = (allPass ? "✅ 测试全过" : "⚠ 完成·部分未过") + " · v" + col.version;
      colLog(col, (allPass ? "✅ " : "⚠ ") + (r.summary || "") + "（本栏预览完成，未写入正式版 v" + col.version + "；点「采用」后生效）", allPass ? "#059669" : "#d97706");
      col.adoptBtn.disabled = false;
    }
  }

  window.addEventListener("message", (ev) => {
    const d = ev.data;
    if (!d || d.ns !== "yh-studio") return;
    if (d.type === "resp" && d.reqId) {
      const p = pending.get(d.reqId);
      if (!p) return;
      if (ev.source !== p.col.iframe.contentWindow) return;
      pending.delete(d.reqId);
      clearTimeout(p.timer);
      p.resolve(d.result);
      return;
    }
    if (d.type === "event" && d.event) {
      for (const col of cols) {
        if (col.iframe.contentWindow === ev.source) { onEvent(col, d.event); break; }
      }
    }
  });

  function buildCols() {
    const board = $("#board");
    board.innerHTML = "";
    cols.length = 0;
    for (let i = 0; i < 3; i++) {
      const b = String(i + 1);
      const colDiv = document.createElement("div");
      colDiv.className = "col";
      colDiv.innerHTML =
        '<div class="col-head">' +
          '<span class="badge" style="background:' + COLORS[i] + '">方案 ' + b + '</span>' +
          '<span class="st">正在注入工作室控制器…</span>' +
          '<button class="adopt">✅ 采用此方案</button>' +
          '<button class="opentab" title="单独打开这一方案标签页">↗</button>' +
        '</div>' +
        '<div class="col-log"></div>' +
        '<div class="col-frame-wrap"><iframe sandbox="allow-scripts allow-forms allow-modals allow-popups"></iframe></div>';
      board.appendChild(colDiv);
      const col = {
        idx: i,
        branch: b,
        div: colDiv,
        iframe: colDiv.querySelector("iframe"),
        stEl: colDiv.querySelector(".st"),
        logEl: colDiv.querySelector(".col-log"),
        adoptBtn: colDiv.querySelector(".adopt"),
        openBtn: colDiv.querySelector(".opentab"),
        ready: false,
        running: false,
        version: 1,
      };
      col.iframe.src = colUrl(b);
      col.adoptBtn.addEventListener("click", () => adoptBranch(col));
      col.openBtn.addEventListener("click", async () => {
        await swSend({ type: "studioOpen", url: dash + "/api/ext/artifact?id=" + AID, artifactId: AID, focus: true, extraQuery: "branch=" + b });
      });
      cols.push(col);
    }
  }

  async function ensureInjected(col) {
    for (let attempt = 0; attempt < 6; attempt++) {
      await sleep(600);
      const pong = await sendTo(col, { cmd: "ping" }, 2500);
      if (pong && pong.ok) { col.ready = true; col.version = pong.version || col.version; return true; }
      if (myTabId) await swSend({ type: "studioInject", tabId: myTabId, allFrames: true }, 15000);
    }
    return false;
  }

  async function adoptBranch(col) {
    col.adoptBtn.disabled = true;
    col.stEl.textContent = "正在发布方案 " + col.branch + "…";
    const res = await sendTo(col, { cmd: "publishBranch" }, 60000);
    if (res && res.ok) {
      col.stEl.textContent = "🎉 已采用为正式 v" + res.version;
      colLog(col, "已设为正式最新版本 v" + res.version + "，其它分栏正在同步…", "#059669");
      $("#statusBar").textContent = "已采用方案 " + col.branch + " 为正式 v" + res.version + "。";
      // 其余分栏重载到最新版本，并打开正式预览标签
      setTimeout(async () => {
        for (const other of cols) {
          if (other !== col) other.iframe.src = colUrl(other.branch);
        }
        await swSend({ type: "studioOpen", url: dash + "/api/ext/artifact?id=" + AID, artifactId: AID, focus: false }, 20000);
      }, 900);
    } else {
      col.adoptBtn.disabled = false;
      col.stEl.textContent = "发布失败：" + String((res && res.error) || "").slice(0, 20);
      colLog(col, "发布失败：" + ((res && res.error) || "未知错误"), "#dc2626");
    }
  }

  async function startShow() {
    if (running) return;
    const ins = $("#taIns").value.trim();
    if (!ins) { $("#taIns").focus(); return; }
    running = true;
    $("#bStart").disabled = true;
    $("#statusBar").textContent = "正在确保 3 个分屏都已注入工作室控制器…";
    for (const col of cols) {
      col.running = true;
      col.adoptBtn.disabled = true;
      col.logEl.innerHTML = "";
      col.stEl.textContent = "准备中…";
    }
    await Promise.all(cols.map((col) => ensureInjected(col)));
    $("#statusBar").textContent = "3 栏已就绪，按顺序获取 AI 方案、并行开演光标与测试…";

    const bhInputs = Array.from(document.querySelectorAll("input[data-bh]"));
    // 串行获取 LLM 方案（避免挤占共享推理 GPU），拿到一个立即在该栏开演（不等其它栏）
    const execPromises = [];
    const planResults = [];
    for (let i = 0; i < cols.length; i++) {
      const col = cols[i];
      const branchHint = (bhInputs[i] && bhInputs[i].value) || "";
      col.stEl.textContent = "AI 规划方案 " + col.branch + " 中…";
      colLog(col, "正在请求 AI 规划（方向：" + branchHint.slice(0, 20) + "…）", COLORS[i]);
      // 先清掉点选/旧状态，开启多光标
      await sendTo(col, { cmd: "setOptions", multiCursor: true }, 8000);
      const planRes = await sendTo(col, { cmd: "studioPlanOnly", instruction: ins, branchHint }, 240000);
      if (planRes && planRes.ok && planRes.plan) {
        colLog(col, "方案已出，开始并行开演！", COLORS[i]);
        col.stEl.textContent = "执行修改中…";
        planResults.push({ col, ok: true, plan: planRes.plan });
        // 立即在页面执行方案（不阻塞后续栏规划）
        execPromises.push(sendTo(col, { cmd: "execPlan", instruction: ins, plan: planRes.plan, branchHint }, 420000).then((r) => {
          planResults.push({ col, execResult: r });
          return r;
        }));
      } else {
        col.running = false;
        col.stEl.textContent = "规划失败（可重试）";
        col.adoptBtn.disabled = false;
        colLog(col, "规划失败：" + String((planRes && (planRes.error || planRes.detail)) || "未知错误").slice(0, 120), "#dc2626");
      }
    }
    await Promise.all(execPromises);
    const doneCount = cols.filter((c) => !c.running).length;
    $("#statusBar").textContent = "本轮演示结束。查看 3 栏实际效果与测试报告，点击满意的「✅ 采用此方案」。";
    running = false;
    $("#bStart").disabled = false;
  }

  const bZoom = $("#bZoom");
  if (bZoom) {
    bZoom.addEventListener("click", () => {
      const board = $("#board");
      const fit = board.classList.toggle("zoom-fit");
      bZoom.textContent = fit ? "🔍 桌面缩放: 72%" : "🔍 真实尺寸: 100%";
    });
  }
  $("#bStart").addEventListener("click", startShow);
  $("#bReloadAll").addEventListener("click", () => {
    for (const col of cols) { col.ready = false; col.stEl.textContent = "重新加载…"; col.iframe.src = colUrl(col.branch); }
  });
  $("#bOpenMain").addEventListener("click", async () => {
    await swSend({ type: "studioOpen", url: dash + "/api/ext/artifact?id=" + AID, artifactId: AID, focus: true }, 20000);
  });

  // 监听新 iframe load 自动补注入（用户手动点全部刷新后）
  setInterval(() => {
    for (const col of cols) {
      if (!col.ready) ensureInjected(col).catch(() => {});
    }
  }, 4000);

  (async function boot() {
    try { const t = await chrome.tabs.getCurrent(); if (t && t.id) myTabId = t.id; } catch (_) {}
    await loadDash();
    buildCols();
    setTimeout(() => cols.forEach((c) => ensureInjected(c)), 800);
  })();
})();
