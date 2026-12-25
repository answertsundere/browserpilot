/* 浏览器接管的页面操作原语。由 sw.js 通过 chrome.scripting 注入，避免 MV3 Service Worker 的 eval CSP。
 * 0.6.0：
 *   - snapshot 增 page_hash（整页可见内容 FNV 哈希）、regions（标题/地标/主体/表格语义摘要）、
 *     diff（与该页上次快照比 items 的 added/removed/unchanged）；
 *   - pick 增 near 级（MultiAnchorLocator）：selector → index → near（同容器锚点文字）→ text；
 *   - 新增 waitready：MutationObserver + 轮询探测页面就绪（readyState=complete 且可选 selector/text、静默 quiet_ms），
 *     返回 Promise（chrome.scripting.executeScript 会等它 resolve）。
 * 0.8.0：新增 patch（UiPatchDSL 声明式子集）——hide 选择器隐藏、badges 在命中元素后追加纯文本徽标；
 *   clear=true 或 op="unpatch" 撤销本扩展施加的全部补丁。只接受选择器与纯文本，不注入 HTML、不执行脚本。
 * 0.11.0 通用网页适配：
 *   - collect 递归遍历 open shadow root 与同源 iframe，select 列表统一（编号仍 1-based，与 click/marks 同源）；
 *   - snapshot/marks 把这次的元素快照存进 state.lastEls，后续 index 定位优先命中上次快照的同一个元素（DOM 重排后只要还连着就仍有效）；
 *   - desc 增 role / ctx（最近标题）/ ph（placeholder）/ dis（禁用）/ exp（aria-expanded）；
 *   - pageText 先读 main/[role=main]/article/#content 主内容，再补全页其余文本（避免导航先占满 3500 字）；
 *   - type 对 contenteditable 用 execCommand('insertText')（Lexical/ProseMirror 能识别），失败回退 textContent，并且 submit=true 时发 Enter；
 *   - click 在 mousedown 前补 pointer 事件序列。
 * 0.12.0 通用网页适配（第二轮）：
 *   - marks 改加权排序：视口内、主内容容器内、语义角色（button/input/select/editable）、操作文案加分，
 *     nav/header/footer 内的链接降权，同 href 链接去重后再截前 N 个；返回 total/unmarked 提示漏标数量；
 *   - 主内容识别改「链接密度」打分（不再用 120 字阈值），短页/列表页也能选出主内容；
 *   - snapshot 返回 capabilities（open shadow 根数、iframe 数与疑似跨域数量）与 text_source。
 * 0.13.0 回归语料驱动修正（tests/web_corpus.py + tests/corpus_score.py 暴露）：
 *   - label 按控件语义取值：select 用 aria-label/title/关联 label/选中项（不再输出「华东 华北 华南」全部选项拼接）；
 *     复选/单选优先 aria-label/关联 label（不再输出原生 value 的 "on"）；文本输入优先 aria-label/placeholder/title/关联 label；
 *     contenteditable 优先 aria-label/placeholder（不再把正文当控件名）；
 *   - desc 对 checkbox/radio 增 chk（是否选中）。
 * 0.14.0 操作可靠性 + 控件矩阵 + 快照分级：
 *   - pick 自愈：index 绑定的元素失效后在本次收集里按上次标签/文案重新找（anchor="heal", healed=true）；
 *   - click/type 检测遮挡（covered/by=遮挡元素）；type 回读 value_ok/text_ok/checked 判定是否写入成功；
 *   - snapshot 增 query（按文案/role/ctx/placeholder/href/sel 过滤）、tier（2 去坐标、3 只留序号/标签/文本）、
 *     delta（只回新增项 + 标记 d="+"）、capabilities.hints；state.lastTexts 保存上次标签供自愈；
 * 0.15.0 自进化底座 + 跨域 iframe 可操作：
 *   - frame_items：在跨域 iframe 内收集可点元素（SW 用 allFrames 注入，全局编号→帧内 local 映射由 SW 维护）；
 *   - marks 支持起始编号 base（跨域帧接着主帧编号，截图里编号连续）；type 遇 password 框直接 blocked；
 *   - snapshot spec.main：服务端下发的本站主内容选择器（自进化 patterns.json 提炼）优先于 mainPick 打分；
 *   - page_html：动作失败时按 trace_dom 取脱敏页面 HTML，供自进化蒸馏成回归夹具。
 *   - 新 op：hover（pointerover/mouseover/mouseenter/mousemove）、drag（from→to 指针序列+click）；
 *   - scroll 支持 container（滚动指定可滚动容器）并返回 scrollTop/scrollHeight。
 * 0.16.0 可推进功能全量：
 *   - capabilities.sensitive：password_inputs / payment_form / captcha_hint / otp_inputs（服务端按内容升级拦截，不只看 URL）。
 *   - snapshot 在 text_source=body 时返回 main_candidates（前 3 个候选主内容选择器 + 分数），供蒸馏一键确认。
 *   - snapshot auto_scroll=1~3：自动向下滚动并合并新出现的可点元素（带 page 标；最终 DOM 已不存在的标 stale）。
 *   - rankScored：帧内（frame_items）元素同样按重要性排序并带 score，SW 合并主帧与帧做全局加权编号。
 *   - type 遇 input[type=file] 直接 blocked/file_input（文件由运营手动选择）。
 */
(() => {
  if (window.__yhOpsPageApi2026) return;
  const state = { lastSnap: null, lastEls: [], lastTexts: [], mainSel: "" };
  // 0.8.0 UiPatchDSL 运行时（声明式、可撤销）：只接受 CSS 选择器与纯文本，绝不注入 HTML / 脚本
  const patched = { displays: [], badges: [] };
  function patchApply(spec) {
    spec = spec && typeof spec === "object" ? spec : {};
    if (spec.clear || spec.revert) patchClear();
    let hidden = 0, badges = 0; const errors = [];
    for (const sel of (Array.isArray(spec.hide) ? spec.hide.slice(0, 20) : [])) {
      let els; try { els = document.querySelectorAll(String(sel)); } catch (_) { errors.push("bad selector: " + sel); continue; }
      for (const el of Array.from(els).slice(0, 200)) {
        if (el.hasAttribute("data-yh-patched")) continue;
        patched.displays.push({ el, prev: el.style.getPropertyValue("display"), prio: el.style.getPropertyPriority("display") });
        el.setAttribute("data-yh-patched", "hide");
        el.style.setProperty("display", "none", "important");
        hidden++;
      }
    }
    for (const b of (Array.isArray(spec.badges) ? spec.badges.slice(0, 20) : [])) {
      if (!b || !b.selector) continue;
      let els; try { els = document.querySelectorAll(String(b.selector)); } catch (_) { errors.push("bad selector: " + b.selector); continue; }
      for (const el of Array.from(els).slice(0, 50)) {
        if (el.querySelector('span[data-yh-patched="badge"]')) continue;
        const sp = document.createElement("span");
        sp.setAttribute("data-yh-patched", "badge");
        sp.textContent = String(b.text == null ? "" : b.text).slice(0, 40);
        sp.style.cssText = "display:inline-block;margin-left:6px;padding:0 5px;border-radius:4px;background:#1354e4;color:#fff;font:600 11px/16px sans-serif;vertical-align:middle;white-space:nowrap;pointer-events:none";
        el.appendChild(sp); patched.badges.push(sp); badges++;
      }
    }
    return { ok: true, hidden, badges, total_hidden: patched.displays.length, total_badges: patched.badges.length, errors };
  }
  function patchClear() {
    for (const d of patched.displays) { try { if (d.prev) d.el.style.setProperty("display", d.prev, d.prio); else d.el.style.removeProperty("display"); d.el.removeAttribute("data-yh-patched"); } catch (_) {} }
    for (const b of patched.badges) { try { b.remove(); } catch (_) {} }
    const n = patched.displays.length + patched.badges.length;
    patched.displays = []; patched.badges = [];
    return n;
  }
  function hashStr(str) {
    let h = 0x811c9dc5;
    for (let i = 0; i < str.length; i++) { h ^= str.charCodeAt(i); h = Math.imul(h, 0x01000193); }
    return (h >>> 0).toString(36);
  }
  window.__yhOpsPageApi2026 = async function pageOperation(op, a, b, c, d, e, f, g, h) {
    function winOf(el) { try { return (el.ownerDocument && el.ownerDocument.defaultView) || window; } catch (_) { return window; } }
    function vis(el) { const r = el.getBoundingClientRect(); if (r.width < 2 || r.height < 2) return false; const s = winOf(el).getComputedStyle(el); return s.visibility !== "hidden" && s.display !== "none" && s.opacity !== "0"; }
    // 0.13.0 控件标签按语义取值：select/复选/单选优先 aria-label / 关联 label 文本（原生 value 的 "on" 与全部选项拼接都不是名字），
    // 文本输入框优先 aria-label / placeholder / title / 关联 label，可编辑区优先 aria-label / placeholder（而不是正文内容）
    function label(el) {
      const tag = (el.tagName || "").toLowerCase(), g = (n) => { try { return el.getAttribute(n) || ""; } catch (_) { return ""; } };
      let out = "";
      try {
        const lb = el.labels && el.labels.length ? (el.labels[0].innerText || "").replace(/\s+/g, " ").trim() : "";
        const ty = (g("type") || "").toLowerCase();
        if (tag === "select") {
          out = g("aria-label") || g("title") || lb || g("name") || ((el.options && el.options[el.selectedIndex]) ? el.options[el.selectedIndex].text : "") || el.innerText;
        } else if (tag === "input" && (ty === "checkbox" || ty === "radio")) {
          const v = el.value || "";
          out = g("aria-label") || g("title") || lb || g("name") || (v && v !== "on" && v !== "off" ? v : "");
        } else if (tag === "input" || tag === "textarea") {
          out = g("aria-label") || g("placeholder") || g("title") || lb || g("name") || el.value || g("alt");
        } else if (el.isContentEditable) {
          out = g("aria-label") || g("placeholder") || g("title") || el.innerText;
        } else {
          out = el.innerText || el.value || g("aria-label") || g("title") || g("placeholder") || g("name") || g("alt");
        }
      } catch (_) { out = el.innerText || el.value || ""; }
      return String(out || "").replace(/\s+/g, " ").trim().slice(0, 60);
    }
    function short(el) { const id = el.id ? "#" + CSS.escape(el.id) : ""; let cls = ""; try { cls = Array.from(el.classList).filter((x) => !/\d{3,}/.test(x)).slice(0, 2).map((x) => "." + CSS.escape(x)).join(""); } catch (_) {} return el.tagName.toLowerCase() + id + cls; }
    // 0.11.0 深根：顶层 document → 每个 open shadow root / 同源 iframe 的 document（BFS，按发现顺序）；0.12.0 排除扩展自身蒙层 host
    function ownFx(el) { try { const id = el.id || ""; return id === "__yhMarks" || id === "__yhPick" || id.indexOf("__yh-") === 0; } catch (_) { return false; } }
    function deepRoots() {
      const roots = [document], seen = new Set([document]);
      for (let i = 0; i < roots.length && roots.length < 40; i++) {
        let all = [];
        try { all = roots[i].querySelectorAll("*"); } catch (_) { continue; }
        for (const el of all) {
          if (ownFx(el)) continue;
          try { if (el.shadowRoot && !seen.has(el.shadowRoot)) { seen.add(el.shadowRoot); roots.push(el.shadowRoot); } } catch (_) {}
          try { const t = el.tagName; if ((t === "IFRAME" || t === "FRAME") && el.contentDocument && !seen.has(el.contentDocument)) { seen.add(el.contentDocument); roots.push(el.contentDocument); } } catch (_) {}
        }
      }
      return roots;
    }
    function normTxt(s) {
      return String(s || "").replace(/\s+/g, " ").trim().toLowerCase().replace(/^[\s×✕✖·•›»‹«▸▾▲▼→←↓↑]+|[\s×✕✖·•›»‹«▸▾▲▼→←↓↑]+$/g, "").trim();
    }
    const CLICK_SEL = 'a[href],button,input,select,textarea,[role=button],[role=link],[role=tab],[role=menuitem],[role=option],[role=combobox],[role=radio],[role=checkbox],[role=switch],[role=treeitem],[role=gridcell],[role=slider],[onclick],[contenteditable=true],[tabindex]:not([tabindex="-1"]),[aria-haspopup],[aria-controls],[aria-expanded],summary,label[for],[class*=btn],[class*=button],[class*=tab-item],[class*=menu-item],[class*=close i],[class*=dismiss i],[class*=dropdown i],[class*=trigger i],[class*=avatar i]';
    function _pointerEligible(el, seen, vw, vh) {
      if (seen.has(el) || ownFx(el)) return false;
      if (el.closest && el.closest("#__yhMarks,#__yhPick")) return false;
      if (!vis(el)) return false;
      let s; try { s = winOf(el).getComputedStyle(el); } catch (_) { return false; }
      if (s.cursor !== "pointer") return false;
      const r = el.getBoundingClientRect();
      if (r.width < 8 || r.height < 8 || r.width * r.height > 240000 || r.width >= vw * 0.92) return false;
      const lb = label(el);
      const myLen = (el.innerText || "").trim().length;
      const isSubMenuItem = (anc) => {
        try {
          if (!anc || anc === document.body || anc === document.documentElement) return false;
          const aLen = (anc.innerText || "").trim().length;
          return r.height <= 64 && r.width <= 420 && lb.length >= 1 && lb.length <= 36 && aLen > myLen * 1.8 && (anc.children ? anc.children.length >= 2 : false);
        } catch (_) { return false; }
      };
      const p = el.parentElement;
      if (p) {
        try {
          if (winOf(p).getComputedStyle(p).cursor === "pointer" && !isSubMenuItem(p)) return false;
        } catch (_) {}
      }
      // 不要把已收录可点控件的祖先或子孙重复收进来（但允许「下拉菜单多子项容器」里的单行子项单独收录）
      for (let anc = el.parentElement; anc && anc !== document.body; anc = anc.parentElement) {
        if (seen.has(anc) && !isSubMenuItem(anc)) return false;
      }
      if (lb && lb.length >= 1 && lb.length <= 60) return true;
      if (r.width <= 56 && r.height <= 56) return true;
      return false;
    }
    function collectAll(cap) {
      const seen = new Set(), out = [];
      const roots = deepRoots();
      for (const root of roots) {
        let list = [];
        try { list = root.querySelectorAll(CLICK_SEL); } catch (_) { continue; }
        for (const el of list) {
          if (seen.has(el)) continue; seen.add(el);
          if (ownFx(el)) continue;
          if (el.closest && el.closest("#__yhMarks,#__yhPick")) continue;
          if (!vis(el)) continue;
          out.push(el);
          if (out.length >= cap) return out;
        }
      }
      // 0.19.0 通用 cursor:pointer 扫描：捕获 React/Vue/AntD/MUI/Element 等框架用 div/span/li 实现的可点击控件
      for (const root of roots) {
        let list = [];
        try { list = root.querySelectorAll("div,span,li,label,i,svg,img,p,section,figure,dt,dd,td"); } catch (_) { continue; }
        const vw = (root.defaultView && root.defaultView.innerWidth) || window.innerWidth || 1280;
        const vh = (root.defaultView && root.defaultView.innerHeight) || window.innerHeight || 800;
        for (const el of list) {
          if (!_pointerEligible(el, seen, vw, vh)) continue;
          seen.add(el);
          out.push(el);
          if (out.length >= cap) return out;
        }
      }
      // 0.20.1 若有非风控顶层弹窗，显式补收其关闭/忽略按钮与右上角图标（即便缺少 button/cursor:pointer）
      try {
        const tl = detectTopLayer();
        if (tl && !isVerifyOverlay(tl)) {
          for (const dt of findDismissTargetEls(tl, null)) {
            if (!dt || seen.has(dt) || ownFx(dt) || !vis(dt)) continue;
            seen.add(dt);
            out.push(dt);
            if (out.length >= cap) return out;
          }
        }
      } catch (_) {}
      return out;
    }
    function collect(max) { return collectAll(max); }
    // 0.19.0 / 0.20.1 通用顶层弹窗/对话框检测（不依赖任何站点类名；同时扫描语义 dialog 与高 z-index 弹层并按有效 z 排序）
    function _effZ(el, fallback) {
      let best = fallback;
      let cur = el;
      for (let i = 0; i < 6 && cur && cur.nodeType === 1 && cur !== document.body && cur !== document.documentElement; i++, cur = cur.parentElement) {
        try {
          const z = parseInt(winOf(cur).getComputedStyle(cur).zIndex, 10);
          if (Number.isFinite(z) && z > best) best = z;
        } catch (_) {}
      }
      return best;
    }
    function _isBackdropOnly(el) {
      try {
        const cls = String(el.className || "") + " " + String(el.id || "");
        if (/(backdrop|mask|dimmer|scrim)/i.test(cls)) {
          const tx = String(el.innerText || "").replace(/\s+/g, " ").trim();
          const hasCtrl = !!el.querySelector('button,a[href],input,select,textarea,[role=button],[class*="close" i],svg,i');
          if (!tx && !hasCtrl) return true;
        }
      } catch (_) {}
      return false;
    }
    function detectTopLayer() {
      const vw = window.innerWidth || 1280, vh = window.innerHeight || 800;
      const cands = [];
      const seenEl = new Set();
      const _isFullBackdropParent = (el) => {
        try {
          const p = el.parentElement;
          if (!p || p === document.body || p === document.documentElement) return false;
          const pr = p.getBoundingClientRect();
          if (pr.width >= vw * 0.94 && pr.height >= vh * 0.94) {
            const bg = String(winOf(p).getComputedStyle(p).backgroundColor || "").replace(/\s+/g, "");
            if (/^rgba\(\d+,\d+,\d+,0?\.\d+\)$/.test(bg)) return true;
          }
          for (const sib of p.children || []) {
            if (sib === el || !vis(sib)) continue;
            if (_isBackdropOnly(sib)) return true;
          }
        } catch (_) {}
        return false;
      };
      const push = (el, baseZ, forceCenter) => {
        if (!el || ownFx(el) || !vis(el) || seenEl.has(el)) return;
        if (el.closest && el.closest("#__yhMarks,#__yhPick,#__yh-agent-takeover__")) return;
        if (_isBackdropOnly(el)) return;
        const r = el.getBoundingClientRect();
        if (r.width < 180 || r.height < 100) return;
        // 排除全宽吸顶/吸底固定导航栏（≤110px）
        if (r.top <= 8 && r.height <= 110 && r.width >= vw * 0.7) return;
        if (r.bottom >= vh - 8 && r.height <= 110 && r.width >= vw * 0.7) return;
        const s = winOf(el).getComputedStyle(el);
        const ez = _effZ(el, baseZ);
        // 排除全屏透明 wrapper：若几乎铺满视口且背景透明（或半透明遮罩），优先找内部真正的弹窗卡片
        const bg = String(s.backgroundColor || "").replace(/\s+/g, "");
        const isTransparent = (bg === "rgba(0,0,0,0)" || bg === "transparent");
        const isFull = r.width >= vw * 0.94 && r.height >= vh * 0.94;
        if (isFull && (isTransparent || /^rgba\(\d+,\d+,\d+,0?\.\d+\)$/.test(bg))) {
          let inner = null;
          try {
            inner = el.querySelector('[role="dialog"],[role="alertdialog"],[aria-modal="true"],[class*="modal-content" i],[class*="dialog" i],[class*="next-overlay-inner" i]');
            if (!inner || !vis(inner) || inner === el) {
              for (const ch of el.children || []) {
                if (!vis(ch) || _isBackdropOnly(ch)) continue;
                const cr = ch.getBoundingClientRect();
                if (cr.width >= 180 && cr.height >= 100 && cr.width < vw * 0.95) { inner = ch; break; }
              }
            }
          } catch (_) {}
          if (inner && vis(inner) && inner !== el) { push(inner, ez, forceCenter); return; }
          if (isTransparent) return;
        }
        const tx = ((el.innerText || "").replace(/\s+/g, " ").trim());
        const hasCtrl = !!el.querySelector('button,a[href],input,select,textarea,[role=button],[class*="close" i],svg');
        if (!tx && !hasCtrl) return;
        const blocksCenter = (forceCenter || (r.left < vw * 0.65 && r.right > vw * 0.35 && r.top < vh * 0.65 && r.bottom > vh * 0.35) || _isFullBackdropParent(el)) ? 1 : 0;
        seenEl.add(el);
        cands.push({ el, z: ez, bc: blocksCenter, order: cands.length });
      };
      try {
        for (const el of document.querySelectorAll('[role="dialog"],[role="alertdialog"],[aria-modal="true"],dialog[open]')) {
          push(el, 500, false);
        }
      } catch (_) {}
      // 0.20.1 / 0.22.0 始终同时扫描固定定位高 z 弹层与组件库 overlay wrapper，居中遮挡弹层优先于高 z 角落卡片
      try {
        for (const el of document.querySelectorAll('[class*="next-overlay-wrapper" i],[class*="next-dialog" i],[class*="ant-modal-wrap" i],[class*="el-overlay" i],div,section,aside,form')) {
          if (ownFx(el)) continue;
          const s = window.getComputedStyle(el);
          const isWrap = /next-overlay-wrapper|next-dialog|ant-modal-wrap|el-overlay/i.test(String(el.className || ""));
          if (s.position !== "fixed" && !isWrap) continue;
          const z = parseInt(s.zIndex, 10);
          if (!isWrap && (!Number.isFinite(z) || z < 100)) continue;
          const r = el.getBoundingClientRect();
          if (r.width < 180 || r.height < 100) continue;
          if (r.top <= 8 && r.height <= 110 && r.width >= vw * 0.7) continue;
          if (r.bottom >= vh - 8 && r.height <= 110 && r.width >= vw * 0.7) continue;
          push(el, Number.isFinite(z) ? z : 100, false);
        }
      } catch (_) {}
      // 0.22.0 屏幕正中命中探针：兜底捕获未写 role=dialog、但确实盖在视口中央的高 z 广告/活动弹窗
      try {
        let hit = document.elementFromPoint(vw / 2, vh / 2);
        for (let i = 0; i < 8 && hit && hit.nodeType === 1 && hit !== document.body && hit !== document.documentElement; i++, hit = hit.parentElement) {
          if (ownFx(hit) || hit.tagName === "MAIN" || hit.tagName === "ARTICLE") break;
          const r = hit.getBoundingClientRect();
          if (r.width >= 180 && r.width < vw * 0.95 && r.height >= 100 && r.height < vh * 0.95 && _effZ(hit, 0) >= 50) {
            const s = window.getComputedStyle(hit);
            const isOverlayLike = s.position === "fixed" || s.position === "absolute" || /dialog|modal|overlay|popup|layer/i.test(String(hit.className || ""));
            if (isOverlayLike) push(hit, _effZ(hit, 50), true);
          }
        }
      } catch (_) {}
      if (!cands.length) return null;
      cands.sort((a, b) => (b.bc - a.bc) || (b.z - a.z) || (b.order - a.order));
      return cands[0].el;
    }
    const DISMISS_TEXT_RE = /^(×|✕|✖|x|关闭|忽略|知道了|我知道了|跳过|稍后再说|暂不|以后再说|取消)$/i;
    function _isDismissAttr(el) {
      try {
        const meta = [
          el.className && typeof el.className === "string" ? el.className : (el.getAttribute && el.getAttribute("class") || ""),
          el.getAttribute && el.getAttribute("aria-label") || "",
          el.getAttribute && el.getAttribute("title") || "",
          el.id || ""
        ].join(" ");
        return /close|关闭|dismiss/i.test(meta);
      } catch (_) { return false; }
    }
    function _isDismissEl(el, tl) {
      if (!el || el.nodeType !== 1) return false;
      if (_isDismissAttr(el)) return true;
      const nt = normTxt(label(el));
      if (nt && DISMISS_TEXT_RE.test(nt)) return true;
      if (tl) {
        try {
          const tr = tl.getBoundingClientRect();
          const r = el.getBoundingClientRect();
          if (r.width >= 10 && r.width <= 56 && r.height >= 10 && r.height <= 56 && r.right >= tr.right - 90 && r.top <= tr.top + 80) {
            const tag = el.tagName.toLowerCase();
            if (tag === "svg" || tag === "i" || tag === "button" || tag === "a" || el.querySelector("svg,i")) return true;
            const cs = winOf(el).getComputedStyle(el).cursor;
            if (cs === "pointer") return true;
          }
        } catch (_) {}
      }
      return false;
    }
    function findDismissTargetEls(tl, cov) {
      const roots = [];
      if (tl) roots.push(tl);
      if (cov && cov.parentElement && cov.parentElement !== document.body && cov.parentElement !== document.documentElement) {
        if (!tl || !tl.contains(cov)) roots.push(cov.parentElement);
      }
      if (!roots.length) return [];
      const pri1 = [], pri2 = [];
      const seen = new Set();
      for (const root of roots) {
        let tr;
        try { tr = root.getBoundingClientRect(); } catch (_) { continue; }
        let nodes = [];
        try {
          nodes = root.querySelectorAll('[class*="close" i],[aria-label*="关闭"],[aria-label*="close" i],[title*="关闭"],[title*="close" i],button,a,[role="button"],i,svg,span,div');
        } catch (_) { continue; }
        for (const rawEl of nodes) {
          let el = rawEl;
          if (seen.has(el) || ownFx(el) || !vis(el)) continue;
          let r = el.getBoundingClientRect();
          // 图标字体 <i> 常见 0x0 盒模型：尝试吸附到紧凑直接父级
          if ((r.width < 8 || r.height < 8) && el.parentElement && /^(button|a|span|div)$/i.test(el.parentElement.tagName || "")) {
            const pr = el.parentElement.getBoundingClientRect();
            if (pr.width >= 8 && pr.width <= 56 && pr.height >= 8 && pr.height <= 56 && !seen.has(el.parentElement)) {
              el = el.parentElement;
              r = pr;
            }
          }
          if (r.width < 8 || r.height < 8 || r.width > Math.max(260, tr.width * 0.65) || r.height > 120) continue;
          const cx = r.x + r.width / 2, cy = r.y + r.height / 2;
          const topHit = isCovered(el, cx, cy);
          if (topHit && topHit !== cov && !el.contains(topHit)) continue;
          const nt = normTxt(el.innerText || "");
          const attrHit = _isDismissAttr(el) || _isDismissAttr(rawEl);
          const txtHit = !!nt && nt.length <= 10 && DISMISS_TEXT_RE.test(nt) && /^(button|a|i|svg|span|div)$/.test(el.tagName.toLowerCase());
          const rawRoleHit = (el.getAttribute && el.getAttribute("role") === "button") && nt && nt.length <= 10 && DISMISS_TEXT_RE.test(nt);
          if (attrHit || txtHit || rawRoleHit) {
            seen.add(el);
            pri1.push({ el, cx, cy, area: r.width * r.height, p: 1 });
            continue;
          }
          // Priority 2: 弹窗右上角紧凑图标按钮（无文字/无 close 类名的裸 SVG/i/button）
          if (r.width >= 8 && r.width <= 56 && r.height >= 8 && r.height <= 56 && r.right >= tr.right - 110 && r.top <= tr.top + 100) {
            const tag = el.tagName.toLowerCase();
            const hasIcon = !!(tag === "svg" || tag === "i" || (el.querySelector && el.querySelector("svg,i")));
            const cs = (() => { try { return winOf(el).getComputedStyle(el).cursor; } catch (_) { return ""; } })();
            if (hasIcon || cs === "pointer" || tag === "button" || tag === "a") {
              seen.add(el);
              pri2.push({ el, cx, cy, area: r.width * r.height, p: 2 });
            }
          }
        }
      }
      // 去重父子重叠项：优先保留 button/a/role=button，否则保留更紧凑的图标节点
      const raw = pri1.concat(pri2);
      const picked = [];
      for (const c of raw) {
        const dupIdx = picked.findIndex((p) => {
          const dist = Math.hypot(p.cx - c.cx, p.cy - c.cy);
          return dist < 14 || p.el.contains(c.el) || c.el.contains(p.el);
        });
        if (dupIdx < 0) {
          picked.push(c);
        } else {
          const prev = picked[dupIdx];
          const isClickTag = (el) => /^(button|a)$/.test(el.tagName.toLowerCase()) || (el.getAttribute && el.getAttribute("role") === "button");
          const preferCur = (c.p < prev.p) || (c.p === prev.p && isClickTag(c.el) && !isClickTag(prev.el)) || (c.p === prev.p && isClickTag(c.el) === isClickTag(prev.el) && c.area < prev.area);
          if (preferCur) picked[dupIdx] = c;
        }
        if (picked.length >= 6) break;
      }
      picked.sort((a, b) => (a.p - b.p) || (a.area - b.area));
      return picked.slice(0, 3).map((x) => x.el);
    }
    function findDismissTargets(tl, cov) {
      return findDismissTargetEls(tl, cov).map((el) => {
        const r = el.getBoundingClientRect();
        return {
          text: String(label(el) || "").slice(0, 30),
          sel: cssSel(el),
          x: Math.round(r.x + r.width / 2),
          y: Math.round(r.y + r.height / 2),
        };
      });
    }
    function topLayerTitle(tl) {
      if (!tl) return "";
      try {
        const h = tl.querySelector('h1,h2,h3,h4,[role="heading"],[class*="title" i],[class*="header" i]');
        const t = h ? (h.innerText || "").replace(/\s+/g, " ").trim() : "";
        if (t) return t.slice(0, 40);
      } catch (_) {}
      return String(tl.innerText || "").replace(/\s+/g, " ").trim().slice(0, 40);
    }
    // 0.19.1 通用风控/人机验证弹层识别（绝不自动关闭或绕过，遇即停手交人工）
    const VERIFY_ATTR_RE = /baxia-dialog|baxia-punish|nc_wrapper|nc_scale|slide-verify|captcha|geetest|cf-turnstile|h-captcha|g-recaptcha|sec-verify|waf-verify/i;
    const VERIFY_TEXT_RE = /请拖动滑块|拖动滑块|滑动验证|安全验证|人机验证|扫码验证|请完成验证|访问受限|流量异常/;
    const VERIFY_IFRAME_SEL = 'iframe[src*="punish" i],iframe[src*="baxia" i],iframe[src*="captcha" i],iframe[src*="recaptcha" i],iframe[src*="hcaptcha" i],iframe[src*="turnstile" i]';
    function _ovLiveContent(box) {
      if (!box) return false;
      try {
        const selfTag = String(box.tagName || "").toUpperCase();
        if (selfTag === "IFRAME" || selfTag === "CANVAS") {
          if (!vis(box)) return false;
          const r0 = box.getBoundingClientRect();
          if (!r0 || r0.width < 36 || r0.height < 28) return false;
          if (selfTag === "IFRAME") {
            const src = String(box.getAttribute("src") || "");
            if (!src || /^about:blank$|^javascript:/i.test(src)) {
              try { if (!box.contentDocument || !box.contentDocument.body || !box.contentDocument.body.children.length) return false; } catch (_) {}
            }
          }
          return true;
        }
        if (!vis(box)) return false;
        const r = box.getBoundingClientRect();
        if (!r || r.width < 20 || r.height < 20) return false;
        const tx0 = String(box.innerText || "").replace(/\s+/g, " ").trim();
        if (/验证成功|验证通过|已通过验证|已完成验证|verification (?:passed|complete|succeeded)|successfully verified/i.test(tx0) && !/滑块|拖动|向右|拼图|点选|click all|drag the/i.test(tx0)) return false;
        const cs = box.querySelectorAll("iframe, canvas, input[type='text'], input[type='tel'], input[type='range'], input:not([type]), button, [role='button'], [role='slider'], [class*='nc_iconfont'], [class*='btn_slide'], [class*='slide-btn'], [class*='slider-btn'], [class*='geetest_slider'], [id*='nc_']");
        const lim = Math.min(cs.length, 60);
        for (let i = 0; i < lim; i++) {
          const c = cs[i];
          if (!vis(c)) continue;
          const cr = c.getBoundingClientRect();
          if (cr.width < 8 || cr.height < 8) continue;
          if (c.tagName === "IFRAME" || c.tagName === "CANVAS") { if (_ovLiveContent(c)) return true; continue; }
          const cls = String(c.className || "");
          if (/baxia-dialog|baxia-punish|mask|overlay|wrapper/i.test(cls) && String(c.tagName) === "DIV" && cr.width > r.width * 0.95) continue;
          return true;
        }
        // Div-drawn / text-instruction verification dialogs (including cross-origin slider iframe not yet painted):
        // 对话框容器（role=dialog 或 baxia/nc/geetest 容器）且含明确滑块/验证指令、无“验证成功”残留字样、尺寸足够 → 活体滑块弹层
        const isDlgBox = box.getAttribute("role") === "dialog" || /baxia-dialog|baxia-punish|nc_wrapper|geetest|slide-verify/i.test(String(box.className || ""));
        const txNoPass = tx0 && !/验证成功|验证通过|已通过验证|已完成验证/i.test(tx0);
        if (isDlgBox && txNoPass && r.width >= 160 && r.height >= 80 && tx0.length <= 400 && /拖动滑块|请拖动|向右滑|按住滑|滑动验证|滑动完成|安全验证|拼图|点选|请点击.*字|drag the|click all|slide to verify/i.test(tx0)) {
          return true;
        }
        // 其它自绘拼图/文字点选提示：要求挑战指令文案且至少多个可见子块（含 <p>）
        if (txNoPass && tx0.length <= 320 && /拖动|向右滑|按住滑|点选|请点击.*字|选择所有|拼[图块]|drag the|click all|select all|slide to verify/i.test(tx0)) {
          const kids = box.querySelectorAll("div, span, button, li, p");
          let visibleBlocks = 0;
          for (let j = 0; j < Math.min(kids.length, 30); j++) {
            const k = kids[j], kr = k.getBoundingClientRect();
            if (vis(k) && kr.width >= 16 && kr.height >= 16) visibleBlocks++;
            if (visibleBlocks >= 2) return true;
          }
        }
        return false;
      } catch (_) { return false; }
    }
    function isVerifyOverlay(el) {
      if (!el) return false;
      let cur = el;
      for (let i = 0; i < 4 && cur && cur.nodeType === 1 && cur !== document.body; i++, cur = cur.parentElement) {
        try {
          if (!vis(cur)) return false;
          const idCls = String(cur.id || "") + " " + String(typeof cur.className === "string" ? cur.className : (cur.getAttribute && cur.getAttribute("class") || ""));
          if (VERIFY_ATTR_RE.test(idCls) && _ovLiveContent(cur)) return true;
          const vf = cur.querySelector && cur.querySelector(VERIFY_IFRAME_SEL);
          if (vf && _ovLiveContent(vf)) return true;
          const isModalLike = (cur.getAttribute && (cur.getAttribute("role") === "dialog" || cur.getAttribute("aria-modal") === "true")) || /mask|dialog|modal|overlay|punish|verify/i.test(idCls);
          if (isModalLike && _ovLiveContent(cur)) {
            const tx = String(cur.innerText || "").replace(/\s+/g, " ").trim();
            if (tx && tx.length <= 400 && VERIFY_TEXT_RE.test(tx)) return true;
            // v0.32.1 防误报：普通搜索/筛选/登录对话框（如 GitHub Quick search）也有 input/button/iframe，
            // 必须含滑块专属角色/类名/滑块把手才判验证，不能仅凭「弹窗里有输入框或按钮」触发人工接管停轮。
            if (cur.querySelector && cur.querySelector("[role='slider'], [class*='slide-btn'], [class*='btn_slide'], [class*='slider-btn'], [class*='nc_iconfont'], [id*='nc_'], [class*='geetest_slider'], [class*='slider-captcha'], [class*='drag-verify'], [class*='baxia-']")) return true;
          }
          const ns = cur.nextElementSibling;
          if (ns && vis(ns) && /baxia|punish|captcha|verify/i.test(String(ns.className || "") + " " + String(ns.id || "")) && _ovLiveContent(ns)) return true;
        } catch (_) {}
      }
      return false;
    }
    // 0.12.0 页面能力盘点：供 snapshot.capabilities 告诉模型哪些内容能进（open shadow / iframe），跨域 iframe 读不到
    function rootInfo() {
      let openShadow = 0, iframes = 0, rootCount = 0;
      try {
        const roots = deepRoots(); rootCount = roots.length;
        for (const root of roots) {
          let list = [];
          try { list = root.querySelectorAll("iframe,frame"); } catch (_) {}
          iframes += list.length;
          if (root === document) { const all = document.querySelectorAll("*"); for (const el of all) { try { if (el.shadowRoot && !ownFx(el)) openShadow++; } catch (_) {} } }
        }
      } catch (_) {}
      let cross = 0, total = 0;
      try {
        for (const fr of document.querySelectorAll("iframe,frame")) {
          total++;
          let d = null; try { d = fr.contentDocument; } catch (_) {}
          if (!d) cross++;
        }
      } catch (_) { total = iframes; }
      // 0.16.0 内容级敏感盘点（URL 关键词之外的第二道）：密码框 / 支付表单 / 验证码 / 短信验证码输入
      let pw = 0, pay = false, cap = false, otp = 0;
      try {
        pw = document.querySelectorAll('input[type="password"]').length;
        pay = Array.from(document.querySelectorAll("form")).some((f) => {
          // v0.32.1 防误判支付表单：去掉通用 UI 卡片类名（ant-card 等），只认真实卡号/CVV/银行卡/收银台字段
          const cls = String(f.className || "").replace(/\b(ant|el|ivu|next|bc|mui|at)-card\b/gi, " ");
          const inputs = Array.from(f.querySelectorAll("input,select")).filter((i) => { const tp = String(i.type || "").toLowerCase(); return tp !== "hidden" && tp !== "submit" && tp !== "button"; });
          const fMeta = (f.id + " " + cls + " " + (f.getAttribute("name") || "") + " " + (f.getAttribute("action") || "")).slice(0, 400);
          const iMeta = inputs.map((i) => (i.getAttribute("name") || "") + " " + (i.getAttribute("placeholder") || "") + " " + (i.id || "") + " " + String(i.getAttribute("autocomplete") || "")).join(" ").slice(0, 600);
          return /(cvv|ccv|cvc|bankcard|bank[-_ ]card|card[-_ ]?num(ber)?|cc[-_ ]?num(ber)?|cc-number|cardnumber|exp[-_ ]?(month|year|date)|cc-exp|iban|alipay|wxpay|unionpay|支付宝|银行卡|信用卡|支付密码)/i.test(fMeta + " " + iMeta);
        });
        cap = Array.from(document.querySelectorAll('[id*="captcha" i],[class*="captcha" i],[id*="verify" i],[class*="verify-code" i],[class*="nc_icon" i],[class*="slide-verify" i],[id*="geetest" i],[class*="geetest" i],[class*="baxia-dialog" i],[class*="baxia-punish" i],[class*="nc_wrapper" i],[class*="cf-turnstile" i],[class*="g-recaptcha" i],[class*="h-captcha" i],[class*="sec-verify" i],[class*="waf-verify" i],iframe[src*="captcha" i],iframe[src*="punish" i],iframe[src*="baxia" i],iframe[src*="recaptcha" i],iframe[src*="hcaptcha" i],iframe[src*="turnstile" i],[class*="vcode" i],[id*="vcode" i]')).some((el) => { try { if (!vis(el)) return false; const tg = String(el.tagName || '').toUpperCase(); return tg === 'IFRAME' || /iframe/i.test(el.tagName) ? _ovLiveContent(el) : isVerifyOverlay(el); } catch (_) { return false; } });
        otp = Array.from(document.querySelectorAll("input[maxlength]")).filter((i) => {
          if (!vis(i)) return false;
          const ml = Number(i.getAttribute("maxlength")) || 0;
          const nm = (i.getAttribute("name") || "") + " " + (i.id || "") + " " + (i.getAttribute("placeholder") || "");
          return ml >= 4 && ml <= 6 && /code|otp|verify|captcha|验证码|动态码|短信/i.test(nm);
        }).length;
      } catch (_) {}
      const sensitive = { password_inputs: pw, payment_form: !!pay, captcha_hint: !!cap, otp_inputs: otp };
      const hints = [];
      if (pay) hints.push("页面含支付/银行卡表单：AI 不自动提交，支付由运营手动确认");
      if (cap || otp) hints.push("页面有验证码：验证码由运营手动完成，AI 不填不提交");
      if (cross > 0) hints.push("有 " + cross + " 个跨域 iframe：正文经全帧读取补进 text，其内部可点击元素已并入 items/marks（全局连续编号，带 frame 字段，按 index 直接操作）");
      if (openShadow > 0) hints.push("有 " + openShadow + " 个 open shadow root：内部文本与控件可读");
      let topLayer = null, verifyOverlay = false;
      try {
        const tl = detectTopLayer();
        if (tl) {
          topLayer = { present: true, title: topLayerTitle(tl) };
          if (isVerifyOverlay(tl)) verifyOverlay = true;
          else {
            const dismiss = findDismissTargets(tl, null).slice(0, 2);
            if (dismiss.length) topLayer.dismiss = dismiss;
            hints.push("当前页面有顶层弹层/对话框" + (topLayer.title ? "「" + topLayer.title + "」" : "") + "，弹层内控件已置顶" + (dismiss.length ? "；可直接点击 top_layer.dismiss（x,y 或 sel）逐层关闭弹层" : "；若需操作底层页面请先关闭弹层或按 Escape"));
          }
        }
        if (!verifyOverlay) {
          for (const ve of document.querySelectorAll('[class*="baxia-dialog" i],[class*="baxia-punish" i],[class*="nc_wrapper" i],[class*="cf-turnstile" i],[class*="g-recaptcha" i],[class*="h-captcha" i],[class*="sec-verify" i],[class*="waf-verify" i],' + VERIFY_IFRAME_SEL)) {
            if (vis(ve) && (String(ve.tagName || '').toUpperCase() === 'IFRAME' ? _ovLiveContent(ve) : isVerifyOverlay(ve))) { verifyOverlay = true; break; }
          }
        }
        if (verifyOverlay) hints.push("页面正被风控/安全验证弹层遮挡：切勿尝试关闭或绕过，请立即提醒运营手动完成验证");
      } catch (_) {}
      const out = { open_shadow: openShadow, iframes: total, cross_origin_iframes: cross, roots: rootCount, hints, sensitive };
      if (topLayer) out.top_layer = topLayer;
      const _risk = _detectRiskLevel();
      if (verifyOverlay && _risk.level !== "hard") out.verification_overlay = true;
      if (_risk.level === "hard") { out.risk_level = "hard"; out.hard_risk = true; if (_risk.reason) out.risk_reason = _risk.reason; hints.push("页面检测到平台硬风控/限制访问提示（非普通滑块），禁止继续点击，需进入冷却保护"); }
      else out.risk_level = verifyOverlay ? "soft" : (_risk.level || "none");
      return out;
    }
    // 0.12.0 主内容打分：文字量 × (1 - 链接密度惩罚)，语义标签加权；不再依赖 120 字阈值
    function textStats(el) {
      const t = (el.innerText || "").replace(/\s+/g, " ").trim();
      const total = t.length;
      if (!total) return { total: 0, link: 0, ratio: 0 };
      let link = 0;
      try { for (const x of el.querySelectorAll("a")) { const s = (x.innerText || "").trim(); if (s) link += s.length; } } catch (_) {}
      return { total, link, ratio: Math.min(1, link / total) };
    }
    function mainPick() {
      // 0.15.0 自进化：服务端按站点下发的 main 选择器优先（patterns.json → browser_snapshot spec.main）
      if (state.mainSel) { try { const forced = document.querySelector(state.mainSel); if (forced && vis(forced)) return forced; } catch (_) {} }
      let best = null, bestScore = 0;
      const seen = new Set();
      for (const root of deepRoots()) {
        let list = [];
        try { list = root.querySelectorAll("main,[role=main],article,#content,#main,.content,.article"); } catch (_) { continue; }
        for (const el of list) {
          if (el === document.body || seen.has(el)) continue; seen.add(el);
          if (!vis(el)) continue;
          const st = textStats(el);
          if (st.total < 20) continue;
          let score = st.total * (1 - st.ratio * 0.9);
          const tag = el.tagName.toLowerCase();
          if (tag === "main" || (el.getAttribute("role") || "") === "main") score *= 1.25;
          if (st.ratio > 0.6) score *= 0.5;                         // 链接墙不当正文
          if (el.querySelector("main,article,[role=main]")) score *= 0.8; // 嵌套外层略降
          if (score > bestScore) { best = el; bestScore = score; }
        }
        if (best) break;                                           // 主文档已找到就不再从 iframe 抢
      }
      return best;
    }
    function cssSel(el) {
      // 0.16.0 给元素生成尽量稳定的 CSS 选择器：#id 唯一 → tag.class 路径（≤4 层）唯一 → short()
      try {
        if (el.id && !/\d{3,}/.test(el.id)) { const s = "#" + CSS.escape(el.id); if (document.querySelectorAll(s).length === 1) return s; }
        const parts = [];
        let cur = el, depth = 0;
        while (cur && cur.nodeType === 1 && depth < 4 && cur !== document.body && cur !== document.documentElement) {
          let s = cur.tagName.toLowerCase();
          const cls = Array.from(cur.classList).filter((c) => !/\d{3,}|^(active|selected|hover|focus|open|show|hide|hidden|collapsed|expanded)$/i.test(c)).slice(0, 2);
          if (cls.length) s += "." + cls.map((c) => CSS.escape(c)).join(".");
          parts.unshift(s);
          const sel = parts.join(" > ");
          if (document.querySelectorAll(sel).length === 1) return sel;
          cur = cur.parentElement; depth++;
        }
      } catch (_) {}
      return short(el).split(" ")[0];
    }
    function mainCandidates() {
      // 0.16.0 正文未命中（text_source=body）时给服务端/蒸馏前 3 个候选主内容选择器，人工确认后进 patterns.json
      const out = [], seen = new Set();
      for (const root of deepRoots()) {
        let list = [];
        try { list = root.querySelectorAll("main,[role=main],article,section,div,#content,#main,.content,.article,[class*=content],[class*=article],[class*=detail]"); } catch (_) { continue; }
        for (const el of list) {
          if (el === document.body || el === document.documentElement || seen.has(el) || !vis(el)) continue;
          if (out.some((o) => o.el.contains(el))) continue;   // 已接受祖先的子孙不再重复候选
          seen.add(el);
          const raw = el.textContent || "";
          if (raw.length < 80 || !el.querySelector("p,div,li,tr,h1,h2,h3,article,section")) continue;
          const st = textStats(el);
          if (st.total < 80 || st.ratio > 0.7) continue;
          out.push({ el, sel: cssSel(el), score: Math.round(st.total * (1 - st.ratio * 0.9)), tag: el.tagName.toLowerCase() });
        }
        if (out.length) break;
      }
      out.sort((a, b) => b.score - a.score);
      return out.slice(0, 3).map((o) => ({ sel: o.sel, score: o.score, tag: o.tag }));
    }
    // 0.12.0 给 marks 用的重要性排序（稳定：同分保持文档顺序）；0.19.0 叠加顶层弹层置顶与遮挡降权
    function rankScored(all) {
      const mp = mainPick();
      const tl = detectTopLayer();
      const seenHref = new Set();
      const list = all.map((el, idx) => {
        let s = 0, inViewport = false, covered = false;
        try {
          const r = el.getBoundingClientRect();
          const w = winOf(el), vw = w.innerWidth || innerWidth || 1, vh = w.innerHeight || innerHeight || 1;
          inViewport = r.bottom > 0 && r.top < vh && r.right > 0 && r.left < vw;
          if (inViewport) {
            s += 25;
            const cx = r.x + r.width / 2, cy = r.y + r.height / 2;
            if (cx >= 0 && cx <= vw && cy >= 0 && cy <= vh && isCovered(el, cx, cy)) covered = true;
          }
          const area = Math.min(Math.max(r.width * r.height, 0), 400000);
          s += Math.min(10, Math.sqrt(area) / 12);
        } catch (_) {}
        const tag = el.tagName.toLowerCase();
        if (tag === "button" || tag === "select" || tag === "textarea") s += 14;
        else if (tag === "input" || el.isContentEditable) s += 12;
        else if (roleOf(el) === "tab" || roleOf(el) === "menuitem" || roleOf(el) === "button") s += 12;
        else if (tag === "a") s += 4;
        try { if (el.closest("nav,header,footer,[role=navigation],[role=banner],[role=contentinfo]")) s -= 18; } catch (_) {}
        try { if (mp && mp.contains(el)) s += 16; } catch (_) {}
        if (tl) {
          let inTl = false;
          try { inTl = tl.contains(el); } catch (_) {}
          if (inTl) {
            s += 60;
            if (_isDismissEl(el, tl)) s += 25;
          } else if (covered) s -= 90;
        } else if (covered) {
          s -= 40;
        }
        const tx = label(el);
        if (/(关闭|取消|跳过|知道了|搜索|查询|确定|提交|保存|登录|退出|下一步|继续|加入|购买|结算|发送|确认|search|submit|save|login|logout|close|cancel|dismiss|next|add|buy|checkout|send|confirm)/i.test(tx)) s += 5;
        try {
          if (tag === "a") {
            const h = (el.getAttribute("href") || "").trim();
            if (h && h !== "#" && h.toLowerCase().indexOf("javascript:") !== 0) {
              if (seenHref.has(h)) s -= 60; else seenHref.add(h);
            }
          }
        } catch (_) {}
        return { el, idx, s };
      });
      return list.sort((a, b) => (b.s - a.s) || (a.idx - b.idx));
    }
    function rankEls(all) { return rankScored(all).map((x) => x.el); }
    function roleOf(el) {
      const r = el.getAttribute && el.getAttribute("role");
      if (r) return r;
      const t = el.tagName.toLowerCase();
      if (t === "a") return "link";
      if (t === "select" || t === "textarea") return t;
      if (t === "input") { const ty = (el.getAttribute("type") || "text").toLowerCase(); return (ty === "checkbox" || ty === "radio") ? ty : "input"; }
      if (el.isContentEditable) return "editable";
      return t;
    }
    // 同根里元素前面最近的一个标题（h1-h6/[role=heading]/legend），给同名按钮做「在哪个区块」消歧
    function ctxOf(el) {
      try {
        const root = el.getRootNode ? el.getRootNode() : document;
        const hs = root.querySelectorAll ? root.querySelectorAll("h1,h2,h3,h4,h5,h6,[role=heading],legend") : [];
        let best = "";
        for (const h of hs) {
          const pos = h.compareDocumentPosition(el);
          if (!(pos & Node.DOCUMENT_POSITION_FOLLOWING)) continue;
          if (pos & Node.DOCUMENT_POSITION_CONTAINS) continue;
          const t = (h.innerText || "").replace(/\s+/g, " ").trim().slice(0, 24);
          if (t) best = t;
        }
        return best;
      } catch (_) { return ""; }
    }
    function desc(el, i) {
      const r = el.getBoundingClientRect();
      const d = { i: i || 0, tag: el.tagName.toLowerCase(), type: el.getAttribute("type") || "", text: label(el), href: (el.getAttribute("href") || "").slice(0, 80), sel: short(el), x: Math.round(r.x + r.width / 2), y: Math.round(r.y + r.height / 2), w: Math.round(r.width), h: Math.round(r.height) };
      const role = roleOf(el); if (role) d.role = role;
      const ph = el.getAttribute("placeholder"); if (ph && ph !== d.text) d.ph = ph.slice(0, 40);
      const ctx = ctxOf(el); if (ctx) d.ctx = ctx;
      if (el.disabled || el.getAttribute("aria-disabled") === "true") d.dis = true;
      const exp = el.getAttribute("aria-expanded"); if (exp === "true" || exp === "false") d.exp = exp;
      const ty2 = (el.getAttribute("type") || "").toLowerCase();
      if (d.tag === "input" && (ty2 === "checkbox" || ty2 === "radio")) d.chk = !!el.checked;
      // v0.39.3：识别现代网页开关/选中状态（aria-pressed / aria-checked / aria-selected / data-state / 选中类名），避免 AI 误把已开启的开关（如「深度思考」）点关
      try {
        const pressed = el.getAttribute("aria-pressed"); if (pressed === "true" || pressed === "false") d.pressed = (pressed === "true");
        const aChk = el.getAttribute("aria-checked"); if (aChk === "true" || aChk === "false") d.chk = (aChk === "true");
        const aSel = el.getAttribute("aria-selected"); if (aSel === "true" || aSel === "false") d.selected = (aSel === "true");
        const dState = String(el.getAttribute("data-state") || "").toLowerCase();
        const isToggleLike = (d.tag === "button" || /^(switch|tab|option|checkbox|radio|menuitemcheckbox|menuitemradio)$/i.test(role || "") || !!dState || el.hasAttribute("data-active") || el.hasAttribute("data-selected"));
        if (isToggleLike && d.pressed !== false && d.chk !== false && d.selected !== false) {
          const cls = (typeof el.className === "string" ? el.className : (el.getAttribute("class") || ""));
          if (/^(on|checked|active|selected)$/.test(dState) || el.getAttribute("data-active") === "true" || el.getAttribute("data-selected") === "true" || /(?:^|[\s_-])(?:active|selected|checked)(?:$|[\s_-])|(?:--selected|--active|--checked)\b/i.test(cls)) {
            d.active = true;
          }
        }
      } catch (_) {}
      return d;
    }
    function _isUncovered(el) {
      try {
        const r = el.getBoundingClientRect();
        const vw = winOf(el).innerWidth || innerWidth || 1280, vh = winOf(el).innerHeight || innerHeight || 800;
        const cx = r.x + r.width / 2, cy = r.y + r.height / 2;
        if (cx < 0 || cx > vw || cy < 0 || cy > vh) return true;
        return !isCovered(el, cx, cy);
      } catch (_) { return true; }
    }
    function _matchPick(pool, raw, getter) {
      const t = String(raw || "").trim().toLowerCase();
      const tn = normTxt(raw);
      if (!t && !tn) return null;
      const tiers = [
        (el) => getter(el).trim().toLowerCase() === t,
        (el) => tn && normTxt(getter(el)) === tn,
        (el) => getter(el).toLowerCase().includes(t),
        (el) => tn && normTxt(getter(el)).includes(tn),
      ];
      for (const fn of tiers) {
        const hits = pool.filter((el) => { try { return fn(el); } catch (_) { return false; } });
        if (hits.length) return hits.find(_isUncovered) || hits[0];
      }
      return null;
    }
    function byText(pool, text) {
      return _matchPick(pool, text, (el) => String(el.innerText || el.value || ""));
    }
    // near 锚点：先用锚点文字找到它，再爬到最近的「同时含其它可操作元素」的容器（行/卡片），只在容器里找目标
    function nearScope(nearText, els) {
      const anchor = byText(els, nearText);
      if (!anchor) return null;
      let box = anchor.parentElement;
      for (let i = 0; i < 6 && box && box !== document.body; i++, box = box.parentElement) {
        const inner = els.filter((el) => el !== anchor && box.contains(el));
        if (inner.length >= 1) return { box, anchor, inner };
      }
      return null;
    }
    function byName(pool, text) {
      return _matchPick(pool, text, (el) => label(el));
    }
    function _leafTextFallback(text) {
      const t = String(text || "").trim().toLowerCase();
      const tn = normTxt(text);
      if (!t && !tn) return null;
      const hits = [];
      for (const root of deepRoots()) {
        let all = [];
        try { all = root.querySelectorAll("div,span,li,a,button,label,p,h1,h2,h3,h4,h5,h6,td,th,dt,dd,summary"); } catch (_) { continue; }
        for (const el of all) {
          if (ownFx(el) || !vis(el)) continue;
          if (el.closest && el.closest("#__yhMarks,#__yhPick")) continue;
          const raw = String(el.innerText || "").replace(/\s+/g, " ").trim();
          if (!raw || raw.length > 80) continue;
          const rl = raw.toLowerCase(), rn = normTxt(raw);
          const matchRank = (rl === t) ? 0 : ((tn && rn === tn) ? 1 : (rl.includes(t) ? 2 : ((tn && rn.includes(tn)) ? 3 : -1)));
          if (matchRank < 0) continue;
          const r = el.getBoundingClientRect();
          hits.push({ el, matchRank, uncovered: _isUncovered(el) ? 0 : 1, area: r.width * r.height });
        }
      }
      if (!hits.length) return null;
      hits.sort((a, b) => (a.uncovered - b.uncovered) || (a.matchRank - b.matchRank) || (a.area - b.area));
      let best = hits[0].el;
      // 向上 3 层吸附到面积合理的 cursor:pointer 父容器（若存在）
      let p = best.parentElement;
      for (let i = 0; i < 3 && p && p !== document.body; i++, p = p.parentElement) {
        try {
          const r = p.getBoundingClientRect();
          if (r.width * r.height <= 40000 && winOf(p).getComputedStyle(p).cursor === "pointer") {
            best = p;
          }
        } catch (_) {}
      }
      return best;
    }
    function pickAt(x, y) {
      const px = Number(x), py = Number(y);
      if (!Number.isFinite(px) || !Number.isFinite(py)) return null;
      let el = null;
      try { el = document.elementFromPoint(px, py); } catch (_) { el = null; }
      for (let depth = 0; depth < 6 && el && el.shadowRoot; depth++) {
        let inner = null;
        try { inner = el.shadowRoot.elementFromPoint(px, py); } catch (_) { inner = null; }
        if (!inner || inner === el) break;
        el = inner;
      }
      if (!el || ownFx(el)) return null;
      return { el, anchor: "coord", healed: false, x: px, y: py };
    }
    // 0.14.0 遮挡检测：在元素中心点看最上层命中的是不是自己（或其子孙/祖先）
    function topAt(el, x, y) {
      try {
        const root = el.getRootNode && el.getRootNode();
        if (root && root.elementFromPoint) return root.elementFromPoint(x, y);
        return el.ownerDocument.elementFromPoint(x, y);
      } catch (_) { return null; }
    }
    function isCovered(el, x, y) {
      const t = topAt(el, x, y);
      if (!t) return null;
      if (t === el || el.contains(t) || (t.contains && t.contains(el))) return null;
      return t;
    }
    function pick(index, selector, text, near) {
      if (selector) { try { const el = document.querySelector(selector); if (el) return { el, anchor: "css", healed: false }; } catch (_) {} }
      const els = collect(3000);
      if (index) {
        // 0.11.0：优先命中上一次 snapshot/marks 记下的同一个元素（DOM 顺序变了也还指得准），失效才回退重新收集
        const cached = state.lastEls && state.lastEls[Number(index) - 1];
        if (cached && cached.isConnected !== false && vis(cached)) return { el: cached, anchor: "index", healed: false };
        // 0.14.0 自愈：原元素失效（重排/重渲染）→ 在本轮收集里按上次标签文案重新找同名控件
        const want = state.lastTexts && state.lastTexts[Number(index) - 1];
        if (want) { const e3 = byName(els, want) || byText(els, want); if (e3) return { el: e3, anchor: "heal", healed: true }; }
        const el = els[Number(index) - 1]; if (el) return { el, anchor: "index", healed: false };
      }
      if (near) {
        const sc = nearScope(near, els);
        if (sc) { const e2 = text ? byText(sc.inner, text) : sc.inner[0]; if (e2) return { el: e2, anchor: "near", healed: false }; }
      }
      if (text) {
        const e2 = byName(els, text) || byText(els, text);
        if (e2) {
          const ntWant = normTxt(text), ntGot = normTxt(e2.innerText || label(e2));
          if (ntWant && ntGot.length > ntWant.length * 2 + 4) {
            const e3 = _leafTextFallback(text);
            if (e3 && e3 !== e2 && normTxt(e3.innerText || "").length < ntGot.length) {
              return { el: e3, anchor: "leaf", healed: false };
            }
          }
          return { el: e2, anchor: "text", healed: false };
        }
        const e3 = _leafTextFallback(text);
        if (e3) return { el: e3, anchor: "leaf", healed: false };
      }
      return null;
    }

    // ---- 不可见文本剔除：display:none / visibility / opacity:0 / clip / 零尺寸（含祖先）以及 viewport 模式下的视口外内容都不进快照。
    // 既省 Token，也去掉页面里藏给模型看的「指令」——间接提示词注入的主要载体就是用户看不见的文本。
    function hiddenEl(el) {
      try {
        const s = winOf(el).getComputedStyle(el), r = el.getBoundingClientRect();
        if (s.visibility === "hidden" || s.visibility === "collapse" || s.opacity === "0") return true;
        if (/^(hidden|collapse)$/.test(s.contentVisibility || "")) return true;
        if (s.clip && s.clip !== "auto") return true;
        if (/inset\(\s*(50%|100%)/.test(s.clipPath || "")) return true;
        if (r.width === 0 && r.height === 0) return true;                       // display:none 的祖先、未布局节点
        if (s.overflow === "hidden" && (r.width < 2 || r.height < 2)) return true;   // sr-only 式 1px 裁切
      } catch (_) {}
      return false;
    }
    function shown(el, anc, viewport) {
      for (let p = el; p && p.nodeType === 1; p = p.parentElement) {
        let v = anc.get(p);
        if (v === undefined) { v = !hiddenEl(p); anc.set(p, v); }
        if (!v) return false;
      }
      if (!viewport) return true;
      const r = el.getBoundingClientRect(), vw = winOf(el);
      return r.bottom > 0 && r.top < vw.innerHeight && r.right > 0 && r.left < vw.innerWidth;
    }
    function pageText(maxChars, viewport) {
      const body = document.body;
      if (!body) return { text: "", more: false };
      // 0.12.0：主内容按链接密度打分选取（mainPick），不再用 120 字阈值；再补全页其余文本
      let mainEl = null;
      try { mainEl = mainPick(); } catch (_) {}
      const anc = new Map(), out = [], seq = { n: 0 };
      let total = 0, more = false, stop = false, lastBlock = null;
      const walk = (root, skip) => {
        const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, { acceptNode: (n) => ((n.nodeValue || "").trim() ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_REJECT) });
        let n;
        while ((n = walker.nextNode())) {
          if (stop) return;
          const p = n.parentElement;
          if (!p || (skip && skip(p)) || !shown(p, anc, viewport)) continue;
          const t = n.nodeValue.replace(/\s+/g, " ").trim();
          if (!t) continue;
          if (total >= maxChars) { more = true; stop = true; return; }
          const row = p.closest("tr,[role=row]");
          const block = row || p.closest("li,p,h1,h2,h3,h4,h5,h6,pre,blockquote,button,label,a,[role=button],[role=link],[role=menuitem],[role=tab]") || p;
          if (block !== lastBlock) {
            if (out.length) { out.push("\n"); total += 1; }
            lastBlock = block;
            // 表格行/列表项含数字时打一个短编号并写到 DOM 的 data-ai-ref，模型和人都能引用「第 t12 行」
            const keyed = row || (block.tagName === "LI" ? block : null);
            if (keyed && /\d/.test(keyed.textContent || "") && !keyed.hasAttribute("data-ai-ref")) {
              const ref = "t" + (++seq.n); keyed.setAttribute("data-ai-ref", ref); out.push("[" + ref + "] "); total += ref.length + 3;
            }
          } else { out.push(" "); total += 1; }
          out.push(t); total += t.length;
        }
      };
      if (mainEl) {
        walk(mainEl, null);
        if (!stop) { lastBlock = null; walk(body, (p) => mainEl.contains(p)); }
      } else walk(body, null);
      // 0.11.0：同源 iframe 里的正文也要读（顶层 TreeWalker 进不去 iframe 的 document）
      try {
        for (const fr of document.querySelectorAll("iframe")) {
          if (stop) break;
          let d = null; try { d = fr.contentDocument; } catch (_) {}
          if (d && d.body) { lastBlock = null; walk(d.body, null); }
        }
      } catch (_) {}
      return { text: out.join("").slice(0, maxChars), more, source: mainEl ? "main" : "body" };
    }
    function regionsOf() {
      const out = [];
      const reg = (sel, kind, lim) => {
        let n = 0;
        try {
          for (const el of document.querySelectorAll(sel)) {
            if (!vis(el)) continue;
            const tx = label(el) || (el.innerText || "").replace(/\s+/g, " ").trim().slice(0, 40);
            if (!tx) continue;
            out.push(kind + ":" + tx);
            if (++n >= lim) break;
          }
        } catch (_) {}
      };
      reg("h1,h2,h3", "标题", 3);
      reg("nav,header,footer", "区域", 3);
      reg("main,form", "主体", 2);
      reg("table", "表", 2);
      return out;
    }

    if (op === "snapshot") {
      const maxClicks = a || 80, maxChars = b || 3500;
      const spec = (c && typeof c === "object") ? c : { viewport: false };
      if (Number(spec.auto_scroll || 0) > 0) return autoScrollSnapshot(maxClicks, maxChars, spec);
      state.mainSel = String(spec.main || "").trim().slice(0, 200);
      const query = String(spec.query || "").trim().toLowerCase();
      const tier = Math.max(1, Math.min(Number(spec.tier || 1) || 1, 3));
      const wantDelta = !!spec.delta;
      const all = collectAll(3000);
      const tl = detectTopLayer();
      let els = (all.length > maxClicks || tl) ? rankEls(all).slice(0, maxClicks) : all.slice(0, maxClicks);
      let queryEmpty = false, fallbackEls = [];
      if (query) {
        const matched = all.filter((el) => {
          const t = label(el).toLowerCase(), h = (el.getAttribute("href") || "").toLowerCase(), r = roleOf(el).toLowerCase();
          const cx = ctxOf(el).toLowerCase(), p = (el.getAttribute("placeholder") || "").toLowerCase(), s = short(el).toLowerCase();
          return t.indexOf(query) >= 0 || h.indexOf(query) >= 0 || r === query || cx.indexOf(query) >= 0 || p.indexOf(query) >= 0 || s.indexOf(query) >= 0;
        });
        if (matched.length) {
          els = matched.slice(0, maxClicks);
        } else {
          queryEmpty = true;
          els = [];
          fallbackEls = rankEls(all).slice(0, Math.min(20, maxClicks));
        }
      }
      state.lastEls = els;   // 0.11.0：index 定位绑定到这次快照里的具体元素
      state.lastTexts = els.map((el) => label(el));   // 0.14.0：供 pick 自愈按标签找回
      const pt = pageText(maxChars, !!spec.viewport);
      const mc = (pt.source || "body") === "body" ? mainCandidates() : [];
      const title = document.title, url = location.href;
      const keys = els.map((el) => el.tagName.toLowerCase() + "|" + label(el));
      let items = els.map((el, k) => desc(el, k + 1));
      if (tier === 2) items = items.map((d) => { const o = Object.assign({}, d); delete o.x; delete o.y; delete o.w; delete o.h; delete o.href; return o; });
      else if (tier === 3) items = items.map((d) => { const o = { i: d.i, tag: d.tag, text: d.text }; if (d.role) o.role = d.role; if (d.dis) o.dis = true; if (d.chk != null) o.chk = d.chk; return o; });
      const hash = hashStr(title + "\n" + keys.join("\n") + "\n" + pt.text);
      let diff = null;
      const prev = state.lastSnap;
      if (prev && prev.url === url) {
        const pk = new Set(prev.keys), nk = new Set(keys);
        const added = keys.filter((k) => !pk.has(k)).slice(0, 20);
        const removed = prev.keys.filter((k) => !nk.has(k)).slice(0, 20);
        diff = { added: added.slice(0, 8), removed: removed.slice(0, 8), unchanged: prev.hash === hash && !added.length && !removed.length };
        if (wantDelta) {
          // 0.14.0 变化模式：只回新增/未见过的条目，并标 d="+"
          items = items.filter((d) => !pk.has(d.tag + "|" + d.text)).map((d) => Object.assign({ d: "+" }, d));
        }
      } else if (wantDelta) {
        items = items.map((d) => Object.assign({ d: "+" }, d));
      }
      state.lastSnap = { url, hash, keys };
      const fallbackItems = queryEmpty ? fallbackEls.map((el, k) => desc(el, k + 1)) : undefined;
      const bodyShort = String(pt.text || "").trim();
      const pageNotFound = bodyShort.length < 600 && /页面未找到|页面不存在|404\s*not\s*found|page\s*not\s*found/i.test(bodyShort);
      return { title, url, scrollY: Math.round(window.scrollY), vw: window.innerWidth, vh: window.innerHeight, items, items_total: els.length, text: pt.text, text_more: pt.more,
               text_source: pt.source || "body", capabilities: rootInfo(),
               page_hash: hash, regions: regionsOf(), diff, query: query || undefined, query_empty: queryEmpty || undefined, unfiltered_total: queryEmpty ? all.length : undefined,
               fallback_items: fallbackItems, page_not_found: pageNotFound || undefined,
               note: queryEmpty ? "关键词未命中任何元素，已附带 fallback_items（按重要性排前 20）供参考" : undefined,
               tier: tier, delta: wantDelta || undefined,
               main_candidates: mc.length ? mc : undefined };
    }
    async function autoScrollSnapshot(maxClicks, maxChars, spec) {
      // 0.16.0 虚拟列表 / 无限滚动：自动向下滚动 N 次（每次 350ms），把每一步新出现的可点元素合并进 items（page 标；最终 DOM 已不存在的标 stale，只能按 text/sel 定位）
      const n = Math.max(1, Math.min(Number(spec.auto_scroll || 0), 3));
      const seen = new Set(), merged = [];
      const grab = (page) => {
        for (const el of collectAll(3000)) {
          const k = short(el) + "|" + label(el);
          if (seen.has(k)) continue;
          seen.add(k);
          merged.push({ el, page });
        }
      };
      grab(0);
      for (let k = 1; k <= n; k++) {
        const before = window.scrollY;
        window.scrollTo(0, (document.documentElement && document.documentElement.scrollHeight) || document.body.scrollHeight);
        await new Promise((r) => setTimeout(r, 350));
        grab(k);
        if (window.scrollY === before) break;
      }
      const fin = pageOperation("snapshot", maxClicks, maxChars, Object.assign({}, spec, { auto_scroll: 0 }));
      const live = new Set(collectAll(3000));
      const keys = new Set((fin.items || []).map((d) => d.tag + "|" + d.text));
      const extra = merged.filter((m) => !keys.has(m.el.tagName.toLowerCase() + "|" + label(m.el))).map((m) => {
        const d = desc(m.el, 0);
        d.page = m.page;
        if (!m.el.isConnected || !live.has(m.el)) d.stale = true;
        return d;
      });
      let i = (fin.items || []).length;
      fin.items = (fin.items || []).concat(extra.map((d) => Object.assign({}, d, { i: ++i })));
      fin.items_total = fin.items.length;
      fin.auto_scrolled = n;
      return fin;
    }
    if (op === "waitready") {
      const spec = a || {};
      const timeout = Math.max(0, Math.min(Number(b != null ? b : (spec.ms || spec.timeout_ms || 2500)) || 0, 15000));
      return new Promise((resolve) => {
        const t0 = Date.now(); let last = Date.now(), done = false, obs = null, iv = null, to = null;
        let lastNet = Date.now(), netCount = 0, poNet = null, netIv = null;
        const netIdleMs = (spec.network_idle === false || spec.net_idle_ms === 0) ? 0 : (spec.net_idle_ms != null ? Math.max(0, Number(spec.net_idle_ms) || 0) : (spec.use_net_idle === true ? 300 : 0));
        if (netIdleMs > 0) {
          try {
            netCount = (performance.getEntriesByType("resource") || []).length;
            poNet = new PerformanceObserver((list) => {
              try {
                const es = list.getEntries();
                for (const e of es) {
                  const it = String(e.initiatorType || "");
                  if (it === "xmlhttprequest" || it === "fetch" || it === "beacon" || it === "script" || it === "link" || it === "img") { lastNet = Date.now(); netCount++; }
                }
              } catch (_) {}
            });
            poNet.observe({ type: "resource", buffered: false });
          } catch (_) {
            try {
              netIv = setInterval(() => { try { const n = (performance.getEntriesByType("resource") || []).length; if (n !== netCount) { netCount = n; lastNet = Date.now(); } } catch (_) {} }, 100);
            } catch (__) {}
          }
        }
        const finish = (ok, extra) => {
          if (done) return; done = true;
          try { if (obs) obs.disconnect(); if (poNet) poNet.disconnect(); if (netIv) clearInterval(netIv); clearInterval(iv); clearTimeout(to); } catch (_) {}
          resolve(Object.assign({ ok, ready: ok, ms: Date.now() - t0, net_idle_ms: netIdleMs, net_requests: netCount }, extra || {}));
        };
        const ready = () => {
          if (spec.interactive === false ? document.readyState !== "complete" : (document.readyState !== "complete" && document.readyState !== "interactive")) return false;
          if (spec.selector) { try { if (!document.querySelector(String(spec.selector))) return false; } catch (_) { return false; } }
          if (spec.text) { try { if (!((document.body && document.body.innerText) || "").includes(String(spec.text))) return false; } catch (_) { return false; } }
          return true;
        };
        const check = () => {
          if (!ready()) return;
          const q = Number(spec.quiet_ms != null ? spec.quiet_ms : (netIdleMs > 0 ? 80 : 0)) || 0;
          if (q > 0 && Date.now() - last < q) return;
          if (netIdleMs > 0 && Date.now() - lastNet < netIdleMs) return;
          finish(true, { net_idle: true });
        };
        const _isFxNode = (n) => {
          try {
            const el = n && (n.nodeType === 1 ? n : n.parentElement);
            return !!(el && el.closest && el.closest("#__yh-agent-takeover__,#__yhMarks,[data-bp-fx]"));
          } catch (_) { return false; }
        };
        try {
          obs = new MutationObserver((ms) => {
            for (let i = 0; i < ms.length; i++) { if (!_isFxNode(ms[i].target)) { last = Date.now(); return; } }
          });
          obs.observe(document.documentElement || document, { subtree: true, childList: true, characterData: true });
        } catch (_) {}
        iv = setInterval(check, 80);
        to = setTimeout(() => finish(false, { error: "timeout", readyState: document.readyState }), timeout);
        check();
      });
    }
    if (op === "locate") {
      const p = (e != null && f != null && !a && !b && !c && !d) ? pickAt(e, f) : pick(a, b, c, d);
      if (!p) return { ok: false, error: "not_found" };
      if (p.anchor !== "coord") p.el.scrollIntoView({ block: "center", inline: "center" });
      const lo = { ok: true, target: desc(p.el, 0), anchor: p.anchor };
      if (p.anchor === "coord") { lo.target.x = Math.round(p.x); lo.target.y = Math.round(p.y); }
      if (p.healed) lo.healed = true;
      return lo;
    }
    // ===== v0.31.0 L1 拟人化 DOM 执行层 + CDP 坐标预测量 + 软硬风控分级 =====
    function _yr(min, max) { return min + Math.random() * (max - min); }
    function _ysleep(ms) { return new Promise(function (res) { setTimeout(res, ms); }); }

    function _yrPoint(r) {
      // 避开正中 50%/正点：落在 32%~68% 且带微小二次随机偏移
      const fx = 0.32 + Math.random() * 0.36, fy = 0.32 + Math.random() * 0.36;
      return { x: r.x + r.width * fx, y: r.y + r.height * fy };
    }

    function _ypDispatchClickAsync(el, cx, cy, dbl) {
      return (async function () {
        const t0 = performance.now();
        const vw = window.innerWidth || 1280, vh = window.innerHeight || 800;
        const ox = Math.max(6, Math.min(vw - 6, cx + (Math.random() < 0.5 ? -1 : 1) * _yr(14, 38)));
        const oy = Math.max(6, Math.min(vh - 6, cy + (Math.random() < 0.5 ? -1 : 1) * _yr(10, 28)));
        const startEl = document.elementFromPoint(cx, cy) || el;
        for (let k = 0; k < 3; k++) {
          const t = (k + 1) / 4;
          const px = ox + (cx - ox) * t, py = oy + (cy - oy) * t + Math.sin(t * Math.PI) * _yr(-3, 3);
          const mo = { bubbles: true, cancelable: true, composed: true, view: winOf(el), clientX: px, clientY: py, button: 0, buttons: 0 };
          try { startEl.dispatchEvent(new MouseEvent("mousemove", mo)); } catch (_) {}
          await _ysleep(_yr(8, 18));
        }
        function _evs(target, cx2, cy2) {
          const o = { bubbles: true, cancelable: true, composed: true, view: winOf(el), clientX: cx2, clientY: cy2, button: 0 };
          const po = { bubbles: true, cancelable: true, composed: true, view: winOf(el), clientX: cx2, clientY: cy2, button: 0, buttons: 1, pointerId: 1, pointerType: "mouse", isPrimary: true };
          const roundPos = (ev) => { try { Object.defineProperty(ev, "clientX", { value: Math.round(cx2), configurable: true }); Object.defineProperty(ev, "clientY", { value: Math.round(cy2), configurable: true }); } catch (_) {} return ev; };
          return { target, o, po, roundPos };
        }
        function fireDown(target, cx2, cy2) {
          const E = _evs(target, cx2, cy2);
          try { E.target.dispatchEvent(new PointerEvent("pointerover", E.po)); } catch (_) {}
          E.target.dispatchEvent(E.roundPos(new MouseEvent("mouseover", E.o)));
          try { E.target.dispatchEvent(E.roundPos(new PointerEvent("pointerdown", E.po))); } catch (_) {}
          E.target.dispatchEvent(E.roundPos(new MouseEvent("mousedown", E.o)));
          try { if (typeof target.focus === "function") target.focus({ preventScroll: true }); } catch (_) {}
        }
        function fireUp(target, detail, cx2, cy2) {
          const E = _evs(target, cx2, cy2);
          try { E.target.dispatchEvent(new PointerEvent("pointerup", Object.assign({}, E.po, { buttons: 0 }))); } catch (_) {}
          E.target.dispatchEvent(E.roundPos(new MouseEvent("mouseup", Object.assign({}, E.o, { detail: detail || 1 }))));
          E.target.dispatchEvent(E.roundPos(new MouseEvent("click", Object.assign({}, E.o, { detail: detail || 1 }))));
        }
        const pressMs = Math.round(_yr(55, 115));
        try { window.__yhLastActTs = Date.now(); } catch (_) {}
        fireDown(el, cx, cy);
        await _ysleep(pressMs);
        const upTarget = el.isConnected ? el : (document.elementFromPoint(cx, cy) || el);
        fireUp(upTarget, 1, cx, cy);
        if (dbl === true) {
          await _ysleep(_yr(70, 115));
          const t2El = el.isConnected ? el : (document.elementFromPoint(cx, cy) || el);
          fireDown(t2El, cx, cy);
          await _ysleep(Math.round(_yr(50, 90)));
          fireUp(t2El, 2, cx, cy);
          try { t2El.dispatchEvent(new MouseEvent("dblclick", { bubbles: true, cancelable: true, composed: true, view: winOf(el), clientX: Math.round(cx), clientY: Math.round(cy), detail: 2 })); } catch (_) {}
        }
        return { press_ms: pressMs, total_ms: Math.round(performance.now() - t0) };
      })();
    }

    function _ypHasSoftVerify() {
      try {
        for (const box of document.querySelectorAll(".baxia-dialog,.geetest_panel,.yidun_modal,[class*='verify-dialog'],[class*='slider-verify'],iframe[src*='captcha'],iframe[src*='verify']")) {
          if (vis(box) && (String(box.tagName).toUpperCase() === "IFRAME" ? _ovLiveContent(box) : isVerifyOverlay(box))) return true;
        }
      } catch (_) {}
      return false;
    }

    function _ypRiskLevel() {
      if (_detectRiskLevel().level === "hard") return "hard";
      return _ypHasSoftVerify() ? "soft" : "none";
    }

    function _resolveTypeTarget(a, b, c, g, h) {
      const p = pick(a, b, c, g); if (!p) return { ok: false, error: "not_found" };
      let el = p.el;
      const anchor = p.anchor;
      const isEditable = (n) => {
        if (!n || !n.tagName) return false;
        const tg = n.tagName.toLowerCase();
        return tg === "input" || tg === "textarea" || tg === "select" || !!n.isContentEditable;
      };
      if (!isEditable(el)) {
        let inner = null;
        try {
          if (el.tagName && el.tagName.toLowerCase() === "label") {
            inner = el.control || (el.htmlFor ? el.ownerDocument.getElementById(el.htmlFor) : null);
          }
          if (!inner && el.querySelector) {
            inner = el.querySelector("input:not([type=hidden]):not([disabled]),textarea:not([disabled]),select:not([disabled]),[contenteditable='true'],[contenteditable='']");
          }
          if (!inner && el.closest) {
            const wrap = el.closest(".next-input,.ant-input-affix-wrapper,.ant-select,.el-input,[class*='input'],[class*='search']");
            if (wrap && wrap.querySelector) inner = wrap.querySelector("input:not([type=hidden]):not([disabled]),textarea:not([disabled]),select:not([disabled]),[contenteditable='true']");
          }
        } catch (_) {}
        if (inner && isEditable(inner)) el = inner;
        else return { ok: false, error: "not_editable", tag: String((el.tagName || "").toLowerCase()), target: desc(el, 0), anchor, hint: "目标不是可输入控件，请定位内部的 input 或 textarea" };
      }
      if ((el.tagName || "").toLowerCase() === "input" && (el.type || "").toLowerCase() === "file") {
        return { ok: false, blocked: true, reason: "file_input", target: desc(el, 0), anchor, note: "文件选择框需人工手动选择文件" };
      }
      const isPassInput = (el.tagName || "").toLowerCase() === "input" && (el.type === "password" || /pass|pwd/i.test(el.name || ""));
      if (isPassInput && !h) {
        return { ok: false, blocked: true, reason: "password_field", target: desc(el, 0), anchor, note: "密码框未放开自动填写策略" };
      }
      return { ok: true, el, anchor, healed: !!p.healed, is_password: isPassInput };
    }

    function _detectRiskLevel() {
      try {
        const url = String(location.href || "");
        // URL punish / 滑块处罚链（阿里 _____tmd_____/punish 属会话级风控硬信号）
        if (/_____tmd_____/i.test(url) || /[?&/]punish(?:[?=&/]|$)/i.test(url)) {
          return { level: "hard", reason: "punish_url" };
        }
        // 检查可见弹层 / 提示层 / 页面顶部安全提示：硬风控特征短语 vs 软滑块特征短语
        const cand = [];
        try {
          const tl = detectTopLayer();
          if (tl) cand.push(tl);
        } catch (_) {}
        try {
          document.querySelectorAll("[role='alert'],[role='dialog'],.baxia-dialog,.next-dialog,.ant-modal,.el-dialog,div[class*='modal'],div[class*='dialog']").forEach((el) => {
            if (cand.length < 16 && vis(el)) cand.push(el);
          });
        } catch (_) {}
        for (const box of cand) {
          if (!box || !vis(box)) continue;
          const tx = String(box.innerText || "").replace(/\s+/g, " ").trim();
          if (!tx || tx.length > 900) continue;
          // 硬风控：限制访问、安全提示（非验证引导）、账号/IP 异常访问行为
          if (/(?:【\s*安全提示\s*】|安全提示\s*[：:]).*(?:限制访问|异常访问|存在风险|访问行为)/.test(tx) ||
              /限制访问[：:]/.test(tx) ||
              /异常访问行为/.test(tx) ||
              /(?:账号|账户).*(?:存在风险|安全限制|被限制登录)/.test(tx) && !/滑块|拖动|向右/.test(tx)) {
            return { level: "hard", reason: tx.slice(0, 60) };
          }
        }
        // 页面顶部横幅式安全提示（非 dialog 角色也覆盖）
        try {
          const bodyTop = String(document.body ? (document.body.innerText || "").slice(0, 1600) : "").replace(/\s+/g, " ");
          if (/(?:【\s*安全提示\s*】|安全提示\s*[：:]).*(?:限制访问|异常访问)/.test(bodyTop) || /限制访问[：:]/.test(bodyTop)) {
            const m = bodyTop.match(/(?:【\s*安全提示\s*】|限制访问[：:])[^。！\n]{0,60}/);
            return { level: "hard", reason: (m ? m[0] : "限制访问").slice(0, 60) };
          }
        } catch (_) {}
      } catch (_) {}
      return { level: "none", reason: "" };
    }

    function _measureClickCommon(a, b, c, d, e, f) {
      const p = (e != null && f != null && !a && !b && !c && !d) ? pickAt(e, f) : pick(a, b, c, d);
      if (!p) return { ok: false, error: "not_found" };
      const el = p.el;
      // 硬风控页面上拒绝一切点击（不给风险分叠加）
      const hr0 = _detectRiskLevel();
      if (hr0.level === "hard") {
        return { ok: false, error: "hard_risk_block", needs_human: "hard_risk", hard_risk: true, risk_level: "hard", risk_reason: hr0.reason, target: desc(el, 0), message: "页面检测到平台硬风控/限制访问提示（" + hr0.reason.slice(0, 40) + "），已停止自动点击。" };
      }
      if (p.anchor !== "coord") el.scrollIntoView({ block: "center", inline: "center" });
      const r = el.getBoundingClientRect();
      const rp = p.anchor === "coord" ? { x: Number(p.x), y: Number(p.y) } : _yrPoint(r);
      let cx = rp.x, cy = rp.y, altPoint = false;
      if (p.anchor !== "coord") {
        const cov = isCovered(el, cx, cy);
        if (cov) {
          const covRisk = _detectRiskLevel();
          if (covRisk.level === "hard" || isVerifyOverlay(cov)) {
            if (covRisk.level === "hard") {
              return { ok: false, error: "hard_risk_block", needs_human: "hard_risk", hard_risk: true, risk_level: "hard", risk_reason: covRisk.reason || label(cov).slice(0, 40), covered: true, target: desc(el, 0), message: "目标被平台硬风控提示遮挡（非普通滑块），已停止点击并进入保护策略。" };
            }
            return {
              ok: false, error: "verification_overlay", covered: true, needs_human: "verification",
              by: short(cov), by_text: label(cov).slice(0, 30), target: desc(el, 0), anchor: p.anchor,
              message: "页面弹出风控/安全验证弹层（" + short(cov) + "），请在当前页面手动完成验证，完成后点击「已完成验证 · 继续任务」。"
            };
          }
          try {
            const win = winOf(el), vw = win.innerWidth || innerWidth || 1280, vh = win.innerHeight || innerHeight || 800;
            const cr = cov.getBoundingClientRect ? cov.getBoundingClientRect() : null;
            const isLocalObstacle = !cr || (cr.width < vw * 0.85 || cr.height < vh * 0.85);
            if (isLocalObstacle && r.width >= 24 && r.height >= 16) {
              const cands = [[0.26, 0.44], [0.74, 0.56], [0.56, 0.28], [0.44, 0.72], [0.32, 0.62]];
              for (const [fx, fy] of cands) {
                const px = r.x + r.width * fx, py = r.y + r.height * fy;
                if (px < 0 || py < 0 || px > vw || py > vh) continue;
                if (!isCovered(el, px, py)) { cx = px; cy = py; altPoint = true; break; }
              }
            }
          } catch (_) {}
          if (!altPoint) {
            const tl = detectTopLayer();
            const dismiss = findDismissTargets(tl, cov);
            const cb = { ok: false, error: "covered", covered: true, by: short(cov), by_text: label(cov).slice(0, 30), target: desc(el, 0), anchor: p.anchor };
            if (tl) cb.top_layer_title = topLayerTitle(tl);
            if (dismiss.length) {
              cb.dismiss_targets = dismiss;
              const d0 = dismiss[0];
              cb.hint = "存在遮挡弹层，请先点击关闭目标（如 browser_click(x=" + d0.x + ", y=" + d0.y + ") 或 selector=\"" + d0.sel + "\"）；若有多层堆叠弹窗请逐层关闭后再重试原操作。";
            }
            if (p.healed) cb.healed = true;
            return cb;
          }
        }
      }
      return { ok: true, el, cx, cy, altPoint, anchor: p.anchor, healed: p.healed, desc: desc(el, 0) };
    }

    if (op === "measure_click") {
      const m = _measureClickCommon(a, b, c, d, e, f);
      if (!m.ok) return m;
      return { ok: true, x: Math.round(m.cx * 10) / 10, y: Math.round(m.cy * 10) / 10, target: m.desc, anchor: m.anchor, risk_level: _ypRiskLevel(), alt_point: m.altPoint || undefined, healed: m.healed || undefined };
    }
    if (op === "measure_type") {
      const hrT = _detectRiskLevel();
      if (hrT.level === "hard") {
        return { ok: false, error: "hard_risk_block", needs_human: "hard_risk", hard_risk: true, risk_level: "hard", risk_reason: hrT.reason, message: "页面存在硬风控提示，已暂停输入。" };
      }
      const t = _resolveTypeTarget(a, b, c, g, h);
      if (!t.ok) return t;
      const el = t.el;
      el.scrollIntoView({ block: "center", inline: "center" });
      const r = el.getBoundingClientRect();
      const rp = _yrPoint(r);
      const tag = (el.tagName || "").toLowerCase();
      const kind = tag === "select" ? "select" : ((tag === "input" && (el.type === "checkbox" || el.type === "radio")) ? "check" : "text");
      return { ok: true, kind, x: Math.round(rp.x * 10) / 10, y: Math.round(rp.y * 10) / 10, is_password: t.is_password, target: desc(el, 0), anchor: t.anchor, healed: t.healed || undefined };
    }
    if (op === "read_type_value") {
      // a=index b=selector c=locate_text d=near e=expected_text f=is_password
      let el = null;
      const ae = document.activeElement;
      const aeEditable = ae && (ae.isContentEditable || ae.tagName === "INPUT" || ae.tagName === "TEXTAREA");
      if (aeEditable && (!a && !b && !c)) el = ae;
      if (!el && aeEditable && b) {
        try { if (ae.matches && ae.matches(String(b))) el = ae; } catch (_) {}
      }
      if (!el) { try { const p = pick(a, b, c, d); if (p && p.el) el = p.el; } catch (_) {} }
      if (!el) el = ae;
      if (!el) return { ok: false, error: "no_active_element" };
      const isCE = !!el.isContentEditable;
      const cur = String(isCE ? (el.textContent || "") : (el.value != null ? el.value : ""));
      if (f) {
        // 密码不回传内容，仅比对长度一致
        return { ok: true, value_ok: cur.length === String(e || "").length, len: cur.length };
      }
      if (isCE) return { ok: true, text_ok: !e || cur.indexOf(String(e).slice(0, 20)) >= 0, len: cur.length };
      return { ok: true, value_ok: cur === String(e != null ? e : ""), len: cur.length };
    }
    if (op === "measure_key") {
      const hrK = _detectRiskLevel();
      if (hrK.level === "hard") {
        return { ok: false, error: "hard_risk_block", needs_human: "hard_risk", hard_risk: true, risk_level: "hard", risk_reason: hrK.reason };
      }
      if (c || d) {
        const p = pick(c || 0, d || "", "", "");
        if (p && p.el) { try { p.el.focus({ preventScroll: true }); } catch (_) {} }
      }
      return { ok: true };
    }
    if (op === "click") {
      const m = _measureClickCommon(a, b, c, d, e, f);
      if (!m.ok) return m;
      return _ypDispatchClickAsync(m.el, m.cx, m.cy, g === true).then(function (r) {
        const out = { ok: true, backend: "dom", humanized: true, press_ms: r.press_ms, total_ms: r.total_ms, target: m.desc, anchor: m.anchor, risk_level: _ypRiskLevel() };
        out.target = Object.assign({}, out.target, { x: Math.round(m.cx), y: Math.round(m.cy) });
        if (m.altPoint) out.alt_point = true;
        if (g === true) out.double = true;
        if (m.healed) out.healed = true;
        return out;
      });
    }
    if (op === "click_fallback") {
      // 0.21.1 点击未生效时的安全升级策略：mode="native"（原生 focus+click / 祖先可点控件）| "coord_native"（坐标命中节点原生 click）
      const mode = String(g || "native");
      const p = (mode === "coord_native" && e != null && f != null) ? pickAt(e, f) : ((e != null && f != null && !a && !b && !c && !d) ? pickAt(e, f) : pick(a, b, c, d));
      if (!p) return { ok: false, error: "not_found" };
      const el = p.el;
      const r0 = el.getBoundingClientRect();
      const cx0 = p.anchor === "coord" ? Number(p.x) : (r0.x + r0.width / 2);
      const cy0 = p.anchor === "coord" ? Number(p.y) : (r0.y + r0.height / 2);
      const cov0 = isCovered(el, cx0, cy0);
      if (cov0 && isVerifyOverlay(cov0)) {
        return {
          ok: false, error: "verification_overlay", covered: true, needs_human: "verification",
          by: short(cov0), target: desc(el, 0), anchor: p.anchor,
          message: "页面弹出风控/安全验证弹层（" + short(cov0) + "），请在当前页面手动完成验证，完成后点击「已完成验证 · 继续任务」。"
        };
      }
      let t = el;
      if (mode === "native" && /^(svg|path|span|i|img|em|b|strong)$/i.test(el.tagName || "")) {
        const vw = (winOf(el).innerWidth || window.innerWidth || 1280);
        let cur = el.parentElement;
        for (let i = 0; i < 4 && cur && cur.nodeType === 1 && cur !== document.body && cur !== document.documentElement; i++, cur = cur.parentElement) {
          const isClickAnc = /^(button|a|label)$/i.test(cur.tagName || "") || /^(button|tab|menuitem)$/i.test(String((cur.getAttribute && cur.getAttribute("role")) || ""));
          if (isClickAnc && cur.getBoundingClientRect().width < vw * 0.85) { t = cur; break; }
        }
      }
      try { t.scrollIntoView({ block: "center", inline: "center" }); } catch (_) {}
      try { if (typeof t.focus === "function") t.focus({ preventScroll: true }); } catch (_) {}
      try { if (typeof t.click === "function") t.click(); } catch (_) {
        try { t.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true, composed: true, view: winOf(t) })); } catch (__) {}
      }
      if (mode === "coord_native") {
        const hit = topAt(t, cx0, cy0);
        if (hit && hit !== t && t.contains(hit) && typeof hit.click === "function") {
          try { hit.click(); } catch (_) {}
        }
      }
      return { ok: true, target: desc(t, 0), fallback: mode, escalated_ancestor: t !== el };
    }
    if (op === "hover") {
      const p = pick(a, b, c, d); if (!p) return { ok: false, error: "not_found" };
      const el = p.el; el.scrollIntoView({ block: "center", inline: "center" });
      const r = el.getBoundingClientRect(), o = { bubbles: true, cancelable: true, composed: true, view: winOf(el), clientX: r.x + r.width / 2, clientY: r.y + r.height / 2 };
      try { el.dispatchEvent(new PointerEvent("pointerover", Object.assign({}, o, { pointerId: 1, pointerType: "mouse", isPrimary: true }))); } catch (_) {}
      el.dispatchEvent(new MouseEvent("mouseover", o));
      try { el.dispatchEvent(new PointerEvent("pointerenter", Object.assign({}, o, { bubbles: false, pointerId: 1, pointerType: "mouse", isPrimary: true }))); } catch (_) {}
      el.dispatchEvent(new MouseEvent("mouseenter", Object.assign({}, o, { bubbles: false })));
      el.dispatchEvent(new MouseEvent("mousemove", o));
      const out = { ok: true, target: desc(el, 0), anchor: p.anchor };
      if (p.healed) out.healed = true;
      return out;
    }
    if (op === "drag") {
      const s = (a && typeof a === "object") ? a : {};
      // 0.14.0：拖拽目标常常不是可点元素（div/li/画布），先 css 再 pick，最后按可见文本在普通元素里找
      const dragFind = (idx, sel, txt, near) => {
        if (sel) { try { const q = document.querySelector(String(sel)); if (q) return { el: q, anchor: "css", healed: false }; } catch (_) {} }
        const p0 = pick(idx || 0, "", txt || "", near || "");
        if (p0) return p0;
        const t = String(txt || "").trim();
        if (t) {
          for (const root of deepRoots()) {
            let all = []; try { all = root.querySelectorAll("div,span,section,article,li,td,th,label,p,img"); } catch (_) { continue; }
            for (const el of all) { if (!vis(el)) continue; if ((el.innerText || "").replace(/\s+/g, " ").trim() === t) return { el, anchor: "text", healed: false }; }
          }
        }
        return null;
      };
      const fromP = dragFind(s.from_index || 0, s.from_selector || "", s.from_text || "", s.from_near || "");
      const toP = dragFind(s.to_index || 0, s.to_selector || "", s.to_text || "", s.to_near || "");
      if (!fromP) return { ok: false, error: "not_found_from" };
      if (!toP) return { ok: false, error: "not_found_to" };
      const el = fromP.el, to = toP.el;
      el.scrollIntoView({ block: "center", inline: "center" });
      const r = el.getBoundingClientRect(), rt = to.getBoundingClientRect();
      const sx = r.x + r.width / 2, sy = r.y + r.height / 2, tx = rt.x + rt.width / 2, ty = rt.y + rt.height / 2;
      const win = winOf(el);
      const base = { bubbles: true, cancelable: true, composed: true, view: win, button: 0 };
      const mk = (t) => Object.assign({}, base, { clientX: sx + (tx - sx) * t, clientY: sy + (ty - sy) * t, buttons: 1 });
      // 0.14.0：同时走两条常见拖拽路径——指针事件（滑块/画布）与 HTML5 DragEvent（可拖拽排序、拖进投放区）
      let dt = null; try { dt = new DataTransfer(); } catch (_) { dt = null; }
      try { el.dispatchEvent(new PointerEvent("pointerdown", Object.assign(mk(0), { pointerId: 1, pointerType: "mouse", isPrimary: true }))); } catch (_) {}
      el.dispatchEvent(new MouseEvent("mousedown", mk(0)));
      if (dt) { try { el.dispatchEvent(new DragEvent("dragstart", { bubbles: true, cancelable: true, view: win, dataTransfer: dt })); } catch (_) {} }
      for (const t of [0.25, 0.5, 0.75, 1]) {
        try { el.dispatchEvent(new PointerEvent("pointermove", Object.assign(mk(t), { pointerId: 1, pointerType: "mouse", isPrimary: true }))); } catch (_) {}
        el.dispatchEvent(new MouseEvent("mousemove", mk(t)));
        if (dt) { try { to.dispatchEvent(new DragEvent("dragover", { bubbles: true, cancelable: true, view: win, clientX: mk(t).clientX, clientY: mk(t).clientY, dataTransfer: dt })); } catch (_) {} }
        try { to.dispatchEvent(new PointerEvent("pointermove", Object.assign(mk(t), { pointerId: 1, pointerType: "mouse", isPrimary: true }))); } catch (_) {}
      }
      if (dt) {
        try { to.dispatchEvent(new DragEvent("drop", { bubbles: true, cancelable: true, view: win, clientX: tx, clientY: ty, dataTransfer: dt })); } catch (_) {}
        try { el.dispatchEvent(new DragEvent("dragend", { bubbles: true, cancelable: true, view: win, dataTransfer: dt })); } catch (_) {}
      }
      try { to.dispatchEvent(new PointerEvent("pointerup", Object.assign(mk(1), { pointerId: 1, pointerType: "mouse", isPrimary: true, buttons: 0 }))); } catch (_) {}
      to.dispatchEvent(new MouseEvent("mouseup", Object.assign(mk(1), { buttons: 0 })));
      to.dispatchEvent(new MouseEvent("click", Object.assign({}, base, { clientX: tx, clientY: ty })));
      const out = { ok: true, from: desc(el, 0), to: desc(to, 0), anchor: fromP.anchor };
      if (fromP.healed || toP.healed) out.healed = true;
      return out;
    }
    if (op === "type") {
      const hrTy = _detectRiskLevel(); if (hrTy.level === "hard") return { ok: false, error: "hard_risk_block", needs_human: "hard_risk", hard_risk: true, risk_level: "hard", risk_reason: hrTy.reason, message: "页面存在平台硬风控提示，已暂停输入。" };
      const tTy = _resolveTypeTarget(a, b, c, g, h);
      if (!tTy.ok) return tTy;
      const elTy = tTy.el;
      const anchorTy = tTy.anchor;
      const tagTy = String(elTy.tagName || "").toLowerCase();
      const preTy = { target: desc(elTy, 0), anchor: anchorTy };
      if (tTy.healed) preTy.healed = true;
      if (tagTy === "select") {
        const opts = Array.from(elTy.options), v = String(d);
        const o = opts.find((x) => x.value === v) || opts.find((x) => (x.text || "").trim() === v.trim()) || opts.find((x) => (x.text || "").includes(v));
        if (!o) return { ok: false, error: "option_not_found", options: opts.map((x) => ({ value: x.value, text: x.text })).slice(0, 50) };
        elTy.value = o.value; elTy.dispatchEvent(new Event("input", { bubbles: true })); elTy.dispatchEvent(new Event("change", { bubbles: true }));
        return Object.assign(preTy, { ok: true, selected: { value: o.value, text: o.text }, value_ok: elTy.value === o.value });
      }
      if ((tagTy === "input" || tagTy === "textarea") && (elTy.type === "checkbox" || elTy.type === "radio")) {
        const want = d === true || d === "true" || d === "1" || d === "on";
        elTy.checked = want; elTy.dispatchEvent(new Event("input", { bubbles: true })); elTy.dispatchEvent(new Event("change", { bubbles: true }));
        return Object.assign(preTy, { ok: true, checked: elTy.checked, value_ok: elTy.checked === want });
      }
      // L1 拟人化文本输入：原生鼠标点击聚焦 + 可选清空 + 逐字符 input 事件 + 随机击键间隔
      elTy.scrollIntoView({ block: "center", inline: "center" });
      const rTy = elTy.getBoundingClientRect();
      const rpTy = _yrPoint(rTy);
      await _ypDispatchClickAsync(elTy, rpTy.x, rpTy.y, false);
      try { elTy.focus({ preventScroll: true }); } catch (_) {}
      const sVal = String(d != null ? d : "");
      const isPassTy = !!tTy.is_password;
      const wTy = winOf(elTy);
      const protoTy = tagTy === "textarea" ? wTy.HTMLTextAreaElement.prototype : wTy.HTMLInputElement.prototype;
      const descValTy = Object.getOwnPropertyDescriptor(protoTy, "value");
      const setNative = (val) => { if (!elTy.isContentEditable && descValTy && descValTy.set) descValTy.set.call(elTy, val); else if (!elTy.isContentEditable) elTy.value = val; };
      const fireInput = (data, inputType) => {
        try { elTy.dispatchEvent(new InputEvent("input", { bubbles: true, composed: true, data: data == null ? null : String(data), inputType: inputType || "insertText" })); }
        catch (_) { elTy.dispatchEvent(new Event("input", { bubbles: true })); }
      };
      const insertAtCursor = (ch) => {
        try { window.__yhLastActTs = Date.now(); } catch (_) {}
        if (elTy.isContentEditable) {
          let okE = false;
          try { okE = document.execCommand("insertText", false, ch); } catch (_) {}
          if (!okE) { elTy.textContent = String(elTy.textContent || "") + ch; fireInput(ch, "insertText"); }
          return;
        }
        const cur = String(elTy.value != null ? elTy.value : "");
        let st = cur.length, en = cur.length;
        try { if (typeof elTy.selectionStart === "number") st = elTy.selectionStart; if (typeof elTy.selectionEnd === "number") en = elTy.selectionEnd; } catch (_) {}
        if (en < st) { const tmp = st; st = en; en = tmp; }
        const next = cur.slice(0, st) + ch + cur.slice(en);
        setNative(next);
        try { if (typeof elTy.setSelectionRange === "function") elTy.setSelectionRange(st + ch.length, st + ch.length); } catch (_) {}
        fireInput(ch, "insertText");
      };
      const keyCodeFor = (ch) => {
        const up = String(ch).toUpperCase();
        if (up.length === 1 && up >= "A" && up <= "Z") return up.charCodeAt(0);
        if (up.length === 1 && up >= "0" && up <= "9") return up.charCodeAt(0);
        return 0;
      };
      if (f !== false) {
        // 清空：与真实键盘一致先发 Ctrl/Meta+A 与 Backspace 事件，再清空内容触发 deleteContentBackward
        const kFlags = { bubbles: true, cancelable: true, composed: true, key: "a", code: "KeyA", keyCode: 65, which: 65, ctrlKey: true };
        try { elTy.dispatchEvent(new KeyboardEvent("keydown", kFlags)); } catch (_) {}
        try { elTy.dispatchEvent(new KeyboardEvent("keyup", kFlags)); } catch (_) {}
        const bk = { bubbles: true, cancelable: true, composed: true, key: "Backspace", code: "Backspace", keyCode: 8, which: 8 };
        try { elTy.dispatchEvent(new KeyboardEvent("keydown", bk)); } catch (_) {}
        try { elTy.dispatchEvent(new KeyboardEvent("keyup", bk)); } catch (_) {}
        if (elTy.isContentEditable) {
          try {
            const sv = wTy.getSelection && wTy.getSelection(), rg = elTy.ownerDocument.createRange();
            rg.selectNodeContents(elTy);
            if (sv) { sv.removeAllRanges(); sv.addRange(rg); }
            if (!document.execCommand("delete", false)) { elTy.textContent = ""; fireInput(null, "deleteContentBackward"); }
          } catch (_) { elTy.textContent = ""; fireInput(null, "deleteContentBackward"); }
        } else {
          setNative("");
          fireInput(null, "deleteContentBackward");
        }
        await _ysleep(_yr(25, 65));
      }
      const chars = Array.from(sVal);
      const longText = chars.length > 80;
      const tk0 = performance.now();
      for (let i = 0; i < chars.length; i++) {
        const ch = chars[i];
        const codeCh = keyCodeFor(ch);
        let kdEv;
        try { kdEv = new KeyboardEvent("keydown", { bubbles: true, cancelable: true, composed: true, key: ch, code: codeCh ? (/^[A-Z]$/.test(String(ch).toUpperCase()) ? "Key" + String(ch).toUpperCase() : "Digit" + codeCh) : "", keyCode: codeCh, which: codeCh }); } catch (_) { kdEv = null; }
        let prevented = false;
        if (kdEv) { elTy.dispatchEvent(kdEv); prevented = kdEv.defaultPrevented; }
        if (!prevented) {
          try { elTy.dispatchEvent(new KeyboardEvent("keypress", { bubbles: true, cancelable: true, composed: true, key: ch, charCode: ch.charCodeAt(0), keyCode: ch.charCodeAt(0) })); } catch (_) {}
          insertAtCursor(ch);
        }
        try { elTy.dispatchEvent(new KeyboardEvent("keyup", { bubbles: true, cancelable: true, composed: true, key: ch, keyCode: codeCh, which: codeCh })); } catch (_) {}
        if (i < chars.length - 1) {
          if (longText) await _ysleep(_yr(12, 28));
          else if (/[^ -]/.test(ch)) await _ysleep(_yr(38, 88));
          else await _ysleep(_yr(24, 68));
        }
      }
      elTy.dispatchEvent(new Event("change", { bubbles: true }));
      if (e) {
        await _ysleep(_yr(40, 90));
        const ko = { key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true, cancelable: true };
        const kdEnter = new KeyboardEvent("keydown", ko);
        try { window.__yhLastActTs = Date.now(); } catch (_) {}
        elTy.dispatchEvent(kdEnter);
        try { elTy.dispatchEvent(new KeyboardEvent("keypress", Object.assign({}, ko, { charCode: 13 }))); } catch (_) {}
        elTy.dispatchEvent(new KeyboardEvent("keyup", ko));
        if (!kdEnter.defaultPrevented && elTy.form && elTy.form.requestSubmit) {
          try { elTy.form.requestSubmit(); } catch (_) {}
        }
      }
      const txtEnd = String(elTy.isContentEditable ? (elTy.textContent || "") : (elTy.value != null ? elTy.value : ""));
      const outType = Object.assign(preTy, {
        ok: true, backend: "dom", humanized: true,
        press_ms: 0,
        type_ms: Math.round(performance.now() - tk0),
        is_password: isPassTy || undefined,
      });
      if (!outType.is_password) delete outType.is_password;
      if (elTy.isContentEditable) outType.text_ok = sVal ? txtEnd.indexOf(sVal.slice(0, Math.min(20, sVal.length))) >= 0 : true;
      else outType.value_ok = txtEnd === sVal;
      outType.len = txtEnd.length;
      // BP_STUCK_GUARD_V1 BEGIN —— 区分「提交后已清空（已发出）」与「提交后仍残留（卡在输入框未点发送）」
      outType.submit = !!e;
      if (e) {
        const _remTrim = txtEnd.replace(/\s+/g, "").length;
        const _wantLen = String(sVal || "").trim().length;
        if (!isPassTy && _remTrim === 0) {
          outType.submitted = true;
          outType.unsubmitted = false;
        } else if (_remTrim >= Math.min(_wantLen, 4) || outType.value_ok === true || outType.text_ok === true) {
          outType.submitted = false;
          outType.unsubmitted = true;
          outType.warning = "文字已填入输入框，但按 Enter 后输入框内仍有残留文字，消息尚未确认发出。请检查发送按钮（如 button[type=submit] 或页面发送按钮）并点击发送。";
        } else {
          outType.submitted = null;
          outType.unsubmitted = false;
        }
      }
      // BP_STUCK_GUARD_V1 END
      return outType;
    }
    if (op === "scroll") {
      // 0.14.0：e=container（CSS 选择器，滚动该可滚动容器的 scrollTop）
      if (e) {
        let box = null; try { box = document.querySelector(String(e)); } catch (_) {}
        if (!box) return { ok: false, error: "container_not_found" };
        if (c === "top") box.scrollTop = 0; else if (c === "bottom") box.scrollTop = box.scrollHeight; else box.scrollTop = (box.scrollTop || 0) + (b || 0);
        return { ok: true, scrollY: Math.round(window.scrollY), container: short(box), scrollTop: Math.round(box.scrollTop), scrollHeight: Math.round(box.scrollHeight) };
      }
      if (c === "top") window.scrollTo(0, 0); else if (c === "bottom") window.scrollTo(0, Math.max(document.body.scrollHeight, document.documentElement.scrollHeight));
      else if (d) { const el = document.querySelector(d); if (el) el.scrollIntoView({ block: "center" }); } else window.scrollBy(a || 0, b || 0);
      return { ok: true, scrollY: Math.round(window.scrollY) };
    }
    if (op === "probe") {
      // 0.15.0 动作前后指纹：点击/输入前后各读一次，比较 url/标题/正文/表单值/元素数，给模型「页面变没变」的确定答案
      let tx = ""; try { tx = ((document.body && document.body.innerText) || "").replace(/\s+/g, " ").trim(); } catch (_) {}
      let vsum = 0; try {
        let vh = 2166136261;
        for (const el of document.querySelectorAll("input,textarea,select")) {
          const v = String(el.value || "");
          for (let i = 0; i < v.length; i++) { vh ^= v.charCodeAt(i); vh = Math.imul(vh, 16777619); }
          vh = Math.imul(vh ^ (el.checked ? 1 : 0) ^ (el.disabled ? 2 : 0), 16777619);
        }
        vsum = vh >>> 0;
      } catch (_) {}
      let n = 0; try { n = document.getElementsByTagName("*").length; } catch (_) {}
      return { ok: true, url: location.href, title: document.title, len: tx.length, head: tx.slice(0, 160), vsum: vsum,
               sig: hashStr(location.href + "\n" + document.title + "\n" + tx.length + "\n" + tx + "\n" + vsum + "\n" + n), n };
    }
    if (op === "check") { const found = a ? !!document.querySelector(a) : (document.body && document.body.innerText || "").includes(String(b || "")); return { ok: true, found }; }
    if (op === "patch") return patchApply(a);
    if (op === "unpatch") { const n = patchClear(); return { ok: true, cleared: n }; }
    // 0.9.0 Set-of-Mark：给可点击元素画编号框（编号与 collect/snapshot/click 的 index 一致，截图后由调用方 marks_clear 撤掉）
    if (op === "marks") {
      const old = document.getElementById("__yhMarks"); if (old) old.remove();
      // 0.12.0：先收全量（上限 600）再按重要性排序取前 max 个；0.19.0：存在顶层弹窗时过滤外部被遮挡元素
      const base = Math.max(0, Number(b || 0) || 0), max = Math.max(1, Math.min(Number(a || 24), 60)), all = collectAll(600);
      const tl = detectTopLayer();
      let pool = all;
      if (tl) {
        const insideOrUncovered = all.filter((el) => {
          try { if (tl.contains(el)) return true; } catch (_) {}
          return _isUncovered(el);
        });
        if (insideOrUncovered.some((el) => { try { return tl.contains(el); } catch (_) { return false; } })) pool = insideOrUncovered;
      }
      const els = rankEls(pool).slice(0, max), out = [];
      state.lastEls = els;   // 0.11.0：marks 的编号 i 与 click 的 index 用同一批元素
      const box = document.createElement("div"); box.id = "__yhMarks";
      box.style.cssText = "position:fixed;left:0;top:0;width:100vw;height:100vh;pointer-events:none;z-index:2147483647";
      const mp2 = mainPick();
      els.forEach((el, k) => {
        const r = el.getBoundingClientRect(), i = base + k + 1;   // 0.15.0：跨域帧接着主帧编号
        const mo = { i, tag: el.tagName.toLowerCase(), text: label(el).slice(0, 40), x: Math.round(r.left), y: Math.round(r.top), w: Math.round(r.width), h: Math.round(r.height) };
        try { if (mp2 && mp2.contains(el)) mo.main = true; } catch (_) {}
        out.push(mo);
        if (r.bottom <= 0 || r.right <= 0 || r.top >= innerHeight || r.left >= innerWidth) return;
        const d = document.createElement("div");
        d.style.cssText = "position:fixed;left:" + Math.max(0, r.left) + "px;top:" + Math.max(0, r.top) + "px;width:" + Math.min(r.width, innerWidth) + "px;height:" + Math.min(r.height, innerHeight) + "px;border:2px solid #e0453a;border-radius:4px;box-sizing:border-box";
        const b = document.createElement("span"); b.textContent = String(i);
        b.style.cssText = "position:absolute;left:-2px;top:-18px;background:#e0453a;color:#fff;font:700 12px/16px system-ui;padding:0 4px;border-radius:3px";
        d.appendChild(b); box.appendChild(d);
      });
      (document.body || document.documentElement).appendChild(box);
      return { ok: true, marks: out, count: out.length, total: all.length, unmarked: Math.max(0, all.length - els.length), vw: window.innerWidth, vh: window.innerHeight };
    }
    if (op === "marks_clear") { const old = document.getElementById("__yhMarks"); if (old) old.remove(); return { ok: true }; }
    if (op === "frame_items") {
      // 0.15.0：在跨域 iframe 内运行（SW allFrames 注入）：收集本帧可点元素，local 编号绑定 state.lastEls 供帧内 click/type；
      // b = 与 snapshot 相同的 spec（query / tier / delta），各帧口径与主帧一致后再由 SW 接全局编号
      if (document.readyState === "loading") return { ok: false, not_ready: true };   // 帧还在加载：SW 会稍后重试
      if (window === window.top) return { ok: true, skip: true, top: true };   // 主帧由 snapshot/marks 自己编号；这里不能碰主帧 state.lastEls（否则 click 按 index 会错位）
      if (window !== window.top) { try { void window.parent.document; return { ok: true, skip: true, same_origin: true }; } catch (_) {} }
      const spec = (b && typeof b === "object") ? b : {};
      const query = String(spec.query || "").trim().toLowerCase();
      const tier = Math.max(1, Math.min(Number(spec.tier || 1) || 1, 3));
      const wantDelta = !!spec.delta;
      const cap = Math.max(1, Math.min(Number(a || 60) || 60, 200));
      let scored = rankScored(collectAll(Math.max(cap, 400))).slice(0, cap), els = scored.map((x) => x.el);
      if (query) {
        els = collectAll(2000).filter((el) => {
          const t = label(el).toLowerCase(), h = (el.getAttribute("href") || "").toLowerCase(), r = roleOf(el).toLowerCase();
          const cx = ctxOf(el).toLowerCase(), p = (el.getAttribute("placeholder") || "").toLowerCase(), s = short(el).toLowerCase();
          return t.indexOf(query) >= 0 || h.indexOf(query) >= 0 || r === query || cx.indexOf(query) >= 0 || p.indexOf(query) >= 0 || s.indexOf(query) >= 0;
        }).slice(0, cap);
      }
      state.lastEls = els; state.lastTexts = els.map((el) => label(el));
      const keys = els.map((el) => el.tagName.toLowerCase() + "|" + label(el));
      let items = els.map((el, k) => { const d = desc(el, k + 1); if (!query) d.score = scored[k].s; return d; });
      if (tier === 2) items = items.map((d) => { const o = Object.assign({}, d); delete o.x; delete o.y; delete o.w; delete o.h; delete o.href; return o; });
      else if (tier === 3) items = items.map((d) => { const o = { i: d.i, tag: d.tag, text: d.text }; if (d.role) o.role = d.role; if (d.dis) o.dis = true; if (d.chk != null) o.chk = d.chk; if (d.score != null) o.score = d.score; return o; });
      let diff = null;
      const pk = state.lastFrameKeys instanceof Set ? state.lastFrameKeys : null;
      if (pk) {
        const nk = new Set(keys);
        diff = { added: keys.filter((k) => !pk.has(k)).slice(0, 8), removed: Array.from(pk).filter((k) => !nk.has(k)).slice(0, 8), unchanged: pk.size === nk.size && keys.every((k) => pk.has(k)) };
        if (wantDelta) items = items.filter((d) => !pk.has(d.tag + "|" + d.text)).map((d) => Object.assign({ d: "+" }, d));
      } else if (wantDelta) items = items.map((d) => Object.assign({ d: "+" }, d));
      state.lastFrameKeys = new Set(keys);
      return { ok: true, url: String(location.href || "").slice(0, 200), title: document.title, items, total: els.length, diff, query: query || undefined, tier, delta: wantDelta || undefined };
    }
    if (op === "login_state") {
      // 0.17.0 只读登录态探测：密码框是否存在、是否出现验证码/滑块/二次验证、页面短错误提示
      let hasPass = false, errHint = "";
      let pageTxt = "";
      try {
        for (const root of deepRoots()) {
          let pws = [];
          try { pws = root.querySelectorAll('input[type="password"]'); } catch (_) {}
          for (const el of pws) { if (vis(el)) { hasPass = true; break; } }
          if (hasPass) break;
        }
        pageTxt = ((document.body && document.body.innerText) || "").replace(/\s+/g, " ").trim();
      } catch (_) {}
      const ri = rootInfo();
      const sens = ri.sensitive || {};
      const capTextRe = /请拖动滑块|拖动滑块|拖动下方滑块|向右滑动验证|滑动验证|安全验证|短信验证码|手机验证码|输入验证码|图形验证码|拼图验证|请完成验证|人机验证|请使用手机淘宝扫码|请扫码验证/;
      let visCapEl = false;
      try {
        for (const root of deepRoots()) {
          const list = root.querySelectorAll('[id*="captcha" i],[class*="captcha" i],[class*="verify-code" i],[class*="nc_icon" i],[class*="slide-verify" i],[id*="geetest" i],[class*="geetest" i],iframe[src*="captcha" i],[class*="vcode" i],[id*="vcode" i]');
          for (const el of list) { if (vis(el)) { visCapEl = true; break; } }
          if (visCapEl) break;
        }
      } catch (_) {}
      const hasCap = !!(visCapEl || (sens.otp_inputs > 0) || /_____tmd_____|punish/i.test(location.href) || capTextRe.test(pageTxt.slice(0, 4000)));
      try {
        const errs = document.querySelectorAll('[class*="error" i],[class*="err-msg" i],[class*="login-error" i],[role="alert"]');
        for (const el of errs) {
          if (!vis(el)) continue;
          const t = String(el.innerText || "").replace(/\s+/g, " ").trim();
          if (t && t.length <= 120) { errHint = t; break; }
        }
      } catch (_) {}
      return { ok: true, url: location.href, has_password_input: hasPass, has_captcha: hasCap, error_hint: errHint };
    }
    if (op === "login_fill") {
      // 0.17.0 自动登录填表：a=username, b=password, c=submit !== false；永不返回明文密码
      const userVal = String(a == null ? "" : a), passVal = String(b == null ? "" : b), doSubmit = c !== false;
      const setNativeVal = (el, val) => {
        const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set;
        try { el.focus(); } catch (_) {}
        try { el.scrollIntoView({ block: "center" }); } catch (_) {}
        setter.call(el, val);
        el.dispatchEvent(new Event("input", { bubbles: true }));
        el.dispatchEvent(new Event("change", { bubbles: true }));
        try { el.blur(); } catch (_) {}
        return el.value === val;
      };
      let passEl = null, passRoot = document;
      for (const root of deepRoots()) {
        let pws = [];
        try { pws = root.querySelectorAll('input[type="password"]'); } catch (_) {}
        for (const el of pws) { if (vis(el)) { passEl = el; passRoot = root; break; } }
        if (passEl) break;
      }
      if (!passEl) {
        for (const root of deepRoots()) {
          let ins = [];
          try { ins = root.querySelectorAll("input"); } catch (_) {}
          for (const el of ins) {
            if (!vis(el)) continue;
            const meta = (el.name || "") + " " + (el.id || "") + " " + (el.getAttribute("placeholder") || "") + " " + (el.getAttribute("aria-label") || "");
            if (/pass|pwd|密码/i.test(meta)) { passEl = el; passRoot = root; break; }
          }
          if (passEl) break;
        }
      }
      if (!passEl) return { ok: false, no_password_input: true };
      const pickScope = (selector) => {
        if (passEl.form) {
          try { const l = Array.from(passEl.form.querySelectorAll(selector)); if (l.length) return l; } catch (_) {}
        }
        let anc = passEl.parentElement;
        for (let step = 0; step < 6 && anc && anc !== document.body && anc !== passRoot; step++, anc = anc.parentElement) {
          try {
            const ins = anc.querySelectorAll("input");
            if (ins.length >= 2 && ins.length <= 40) return Array.from(anc.querySelectorAll(selector));
          } catch (_) {}
        }
        try { return Array.from(passRoot.querySelectorAll(selector)); } catch (_) { return []; }
      };
      const userHintRe = /user|account|login|name|phone|mobile|email|账号|用户名|手机|邮箱/i;
      const candInputs = pickScope("input").filter((el) => {
        if (el === passEl || !vis(el) || el.disabled || el.readOnly) return false;
        const ty = String(el.getAttribute("type") || "text").toLowerCase();
        return ty === "" || ty === "text" || ty === "email" || ty === "tel" || ty === "search";
      });
      let userEl = candInputs.find((el) => userHintRe.test((el.name || "") + " " + (el.id || "") + " " + (el.getAttribute("placeholder") || "") + " " + (el.getAttribute("aria-label") || ""))) || null;
      if (!userEl && candInputs.length) {
        const before = candInputs.filter((el) => (el.compareDocumentPosition(passEl) & Node.DOCUMENT_POSITION_FOLLOWING));
        userEl = before.length ? before[before.length - 1] : candInputs[0];
      }
      let userOk = false, passOk = false;
      if (userVal && userEl) userOk = setNativeVal(userEl, userVal);
      if (passVal) passOk = setNativeVal(passEl, passVal);
      let btnEl = null, btnClicked = false;
      if (doSubmit) {
        const candBtns = pickScope("button,input[type=submit],input[type=button],[role=button],a").filter((el) => {
          if (!vis(el) || el.disabled || el.getAttribute("aria-disabled") === "true") return false;
          return true;
        });
        const exactRe = /^(登\s*录|登\s*陆|sign\s*in|log\s*in|login|submit)$/i;
        const partRe = /登录|登陆|sign\s*in|log\s*in/i;
        btnEl = candBtns.find((el) => exactRe.test(label(el).trim()))
             || candBtns.find((el) => partRe.test(label(el)))
             || candBtns.find((el) => String(el.getAttribute("type") || "").toLowerCase() === "submit")
             || null;
        if (btnEl) {
          try { btnEl.scrollIntoView({ block: "center", inline: "center" }); } catch (_) {}
          const br = btnEl.getBoundingClientRect();
          const o = { bubbles: true, cancelable: true, composed: true, view: winOf(btnEl), clientX: Math.round(br.x + br.width * (0.34 + Math.random() * 0.32)), clientY: Math.round(br.y + br.height * (0.34 + Math.random() * 0.32)), button: 0 };
          const po = Object.assign({}, o, { buttons: 1, pointerId: 1, pointerType: "mouse", isPrimary: true });
          try { btnEl.dispatchEvent(new PointerEvent("pointerover", po)); } catch (_) {}
          btnEl.dispatchEvent(new MouseEvent("mouseover", o));
          try { btnEl.dispatchEvent(new PointerEvent("pointerdown", po)); } catch (_) {}
          btnEl.dispatchEvent(new MouseEvent("mousedown", o));
          try { btnEl.dispatchEvent(new PointerEvent("pointerup", Object.assign({}, po, { buttons: 0 }))); } catch (_) {}
          btnEl.dispatchEvent(new MouseEvent("mouseup", o));
          btnEl.dispatchEvent(new MouseEvent("click", o));
          btnClicked = true;
        } else {
          const ko = { key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true, cancelable: true };
          passEl.dispatchEvent(new KeyboardEvent("keydown", ko));
          passEl.dispatchEvent(new KeyboardEvent("keyup", ko));
          if (passEl.form && passEl.form.requestSubmit) { try { passEl.form.requestSubmit(); } catch (_) {} }
          btnClicked = true;
        }
      }
      return {
        ok: true,
        filled_user: !!userOk,
        filled_pass: !!passOk,
        clicked_submit: !!btnClicked,
        target_user: userEl ? desc(userEl, 0) : null,
        target_pass: desc(passEl, 0),
        target_btn: btnEl ? desc(btnEl, 0) : null,
        value_ok: passOk
      };
    }
    if (op === "key") {
      // v0.31.0 L1 拟人键盘原语：按住时长 25~60ms、修饰键配对、单字符可信前驱事件与插入语义、Escape 关闭弹窗
      const hrKy = _detectRiskLevel(); if (hrKy.level === "hard") return { ok: false, error: "hard_risk_block", needs_human: "hard_risk", hard_risk: true, risk_level: "hard", risk_reason: hrKy.reason, message: "页面存在平台硬风控提示，已暂停按键。" };
      const keyRaw = String(a || "").trim();
      if (!keyRaw) return { ok: false, error: "key_required" };
      const keyMap = {
        esc: ["Escape", "Escape", 27], escape: ["Escape", "Escape", 27],
        enter: ["Enter", "Enter", 13], return: ["Enter", "Enter", 13],
        tab: ["Tab", "Tab", 9], space: [" ", "Space", 32], " ": [" ", "Space", 32],
        backspace: ["Backspace", "Backspace", 8], delete: ["Delete", "Delete", 46],
        arrowdown: ["ArrowDown", "ArrowDown", 40], down: ["ArrowDown", "ArrowDown", 40],
        arrowup: ["ArrowUp", "ArrowUp", 38], up: ["ArrowUp", "ArrowUp", 38],
        arrowleft: ["ArrowLeft", "ArrowLeft", 37], left: ["ArrowLeft", "ArrowLeft", 37],
        arrowright: ["ArrowRight", "ArrowRight", 39], right: ["ArrowRight", "ArrowRight", 39],
        home: ["Home", "Home", 36], end: ["End", "End", 35],
        pageup: ["PageUp", "PageUp", 33], pagedown: ["PageDown", "PageDown", 34],
      };
      const km = keyMap[keyRaw.toLowerCase()];
      const keyName = km ? km[0] : keyRaw.slice(0, 1);
      const code = km ? km[1] : (/^[a-z]$/i.test(keyName) ? "Key" + keyName.toUpperCase() : (/^[0-9]$/.test(keyName) ? "Digit" + keyName : keyName));
      const keyCode = km ? km[2] : (keyName.length === 1 ? keyName.toUpperCase().charCodeAt(0) : 0);
      const mods = Array.isArray(b) ? b.map((x) => String(x || "").toLowerCase()) : [];
      const flags = {
        ctrlKey: mods.includes("ctrl") || mods.includes("control"),
        altKey: mods.includes("alt"),
        shiftKey: mods.includes("shift"),
        metaKey: mods.includes("meta") || mods.includes("cmd") || mods.includes("command"),
      };
      let target = null;
      if (c || d) {
        const p = pick(c || 0, d || "", "", "");
        if (p && p.el) {
          target = p.el;
          try { target.scrollIntoView({ block: "center" }); const rr = target.getBoundingClientRect(); const rp = _yrPoint(rr); await _ypDispatchClickAsync(target, rp.x, rp.y, false); } catch (_) {}
          try { target.focus({ preventScroll: true }); } catch (_) {}
        }
      }
      target = target || document.activeElement || document.body || document.documentElement;
      // 修饰键先按下
      const modDefs = [];
      if (flags.ctrlKey) modDefs.push(["Control", "ControlLeft", 17]);
      if (flags.altKey) modDefs.push(["Alt", "AltLeft", 18]);
      if (flags.shiftKey) modDefs.push(["Shift", "ShiftLeft", 16]);
      if (flags.metaKey) modDefs.push(["Meta", "MetaLeft", 91]);
      for (const [mk, mc, mv] of modDefs) {
        try { target.dispatchEvent(new KeyboardEvent("keydown", { key: mk, code: mc, keyCode: mv, which: mv, bubbles: true, cancelable: true })); } catch (_) {}
      }
      const evInit = Object.assign({ key: keyName, code, keyCode, which: keyCode, bubbles: true, cancelable: true, composed: true }, flags);
      const kd = new KeyboardEvent("keydown", evInit);
      try { window.__yhLastActTs = Date.now(); } catch (_) {}
      target.dispatchEvent(kd);
      if (keyName === "Escape" && target !== document) { try { document.dispatchEvent(new KeyboardEvent("keydown", evInit)); } catch (_) {} }
      const pressMs = Math.round(_yr(25, 62));
      await _ysleep(pressMs);
      if (!kd.defaultPrevented) {
        if (keyName.length === 1 || keyName === "Enter") {
          try { target.dispatchEvent(new KeyboardEvent("keypress", Object.assign({}, evInit, { charCode: keyName === "Enter" ? 13 : keyCode }))); } catch (_) {}
        }
        // 无修饰键的可打印单字符 / Backspace：若目标为输入框则同步更新 value 与 input 事件（对齐浏览器默认动作）
        const tgTag = String((target && target.tagName) || "").toLowerCase();
        const isInputLike = tgTag === "input" || tgTag === "textarea";
        if ((flags.ctrlKey || flags.metaKey) && (keyName === "a" || keyName === "A") && isInputLike) {
          try { if (typeof target.select === "function") target.select(); } catch (_) {}
        } else if (!flags.ctrlKey && !flags.metaKey && !flags.altKey && (keyName.length === 1 || keyName === "Backspace") && (isInputLike || target.isContentEditable)) {
          const wK = winOf(target), tagK = tgTag === "textarea" ? "HTMLTextAreaElement" : "HTMLInputElement";
          if (isInputLike && target.type !== "checkbox" && target.type !== "radio" && target.type !== "select-one") {
            const dvK = Object.getOwnPropertyDescriptor(wK[tagK].prototype, "value");
            const curK = String(target.value != null ? target.value : "");
            let stK = curK.length, enK = curK.length;
            try { if (typeof target.selectionStart === "number") stK = target.selectionStart; if (typeof target.selectionEnd === "number") enK = target.selectionEnd; } catch (_) {}
            if (enK < stK) { const t0 = stK; stK = enK; enK = t0; }
            let nextK = curK, caretK = stK;
            if (keyName === "Backspace") {
              if (stK === enK && stK > 0) { nextK = curK.slice(0, stK - 1) + curK.slice(stK); caretK = stK - 1; }
              else { nextK = curK.slice(0, stK) + curK.slice(enK); caretK = stK; }
            } else {
              nextK = curK.slice(0, stK) + keyName + curK.slice(enK); caretK = stK + keyName.length;
            }
            if (dvK && dvK.set) dvK.set.call(target, nextK); else target.value = nextK;
            try { if (typeof target.setSelectionRange === "function") target.setSelectionRange(caretK, caretK); } catch (_) {}
            try { target.dispatchEvent(new InputEvent("input", { bubbles: true, inputType: keyName === "Backspace" ? "deleteContentBackward" : "insertText", data: keyName === "Backspace" ? null : keyName })); } catch (_) { target.dispatchEvent(new Event("input", { bubbles: true })); }
          } else if (target.isContentEditable && keyName.length === 1) {
            try { document.execCommand("insertText", false, keyName); } catch (_) {}
          }
        }
      }
      target.dispatchEvent(new KeyboardEvent("keyup", evInit));
      for (const [mk, mc, mv] of modDefs) {
        try { target.dispatchEvent(new KeyboardEvent("keyup", { key: mk, code: mc, keyCode: mv, which: mv, bubbles: true, cancelable: true })); } catch (_) {}
      }
      if (keyName === "Escape") {
        try { document.dispatchEvent(new KeyboardEvent("keyup", evInit)); } catch (_) {}
        try {
          for (const dlg of document.querySelectorAll("dialog[open]")) {
            try { dlg.close(); } catch (_) { dlg.removeAttribute("open"); }
          }
        } catch (_) {}
      }
      if (keyName === "Enter" && !kd.defaultPrevented && target && target.tagName === "INPUT" && target.form && target.form.requestSubmit) {
        try { target.form.requestSubmit(); } catch (_) {}
      }
      return { ok: true, key: keyName, modifiers: mods, backend: "dom", humanized: true, press_ms: pressMs, target: target && target.tagName ? short(target) : "document", risk_level: _ypRiskLevel() };
    }    if (op === "extract") {
      // 0.20.0 通用结构化抽取：表格（含分离表头/表体 SPA 表格与 role=table/grid）+ 指标卡（KPI / KV）
      const spec = (a && typeof a === "object") ? a : {};
      const maxTables = Math.max(1, Math.min(Number(spec.max_tables) || 5, 10));
      const tableOffset = Math.max(0, Math.min(Number(spec.table_offset) || 0, 500));
      const maxRows = Math.max(1, Math.min(Number(spec.max_rows) || 60, 200));
      const maxMetrics = Math.max(1, Math.min(Number(spec.max_metrics) || 40, 100));
      const clean = (s, lim) => String(s || "").replace(/\s+/g, " ").trim().slice(0, lim || 120);
      const readRowCells = (tr, sel) => Array.from(tr.querySelectorAll(sel || "th,td")).filter((c) => c.closest("tr,[role=row]") === tr).map((c) => clean(c.innerText || c.textContent, 120));
      const tables = [], seenT = new Set();
      let tablesTotal = 0;
      for (const root of deepRoots()) {
        let els = [];
        try { els = Array.from(root.querySelectorAll("table,[role=table],[role=grid]")); } catch (_) { continue; }
        for (let idx = 0; idx < els.length; idx++) {
          const el = els[idx];
          if (seenT.has(el) || ownFx(el) || !vis(el)) continue;
          if (el.closest && el.closest("#__yhMarks,#__yhPick")) continue;
          seenT.add(el);
          const tag = (el.tagName || "").toLowerCase();
          let caption = "", headers = [], rows = [];
          if (tag === "table") {
            const cap = el.querySelector("caption");
            caption = cap ? clean(cap.innerText, 60) : clean(el.getAttribute("aria-label") || "", 60);
            const theadTrs = Array.from(el.querySelectorAll("thead tr"));
            if (theadTrs.length) headers = readRowCells(theadTrs[theadTrs.length - 1], "th,td");
            const bodyTrs = Array.from(el.querySelectorAll("tbody tr")).filter((tr) => tr.closest("table") === el);
            const allTrs = bodyTrs.length ? bodyTrs : Array.from(el.querySelectorAll("tr")).filter((tr) => tr.closest("table") === el && !tr.closest("thead"));
            for (const tr of allTrs) {
              const cells = readRowCells(tr, "td,th");
              if (!cells.length || cells.every((c) => !c)) continue;
              if (!headers.length && tr.querySelector("th") && !tr.querySelector("td")) { headers = cells; continue; }
              rows.push(cells);
            }
            // 兼容 AntD / Element / vxe-table 分离表头：当前 table 只有表头没有数据行，且紧邻下一个 table 只有数据行
            if (headers.length && !rows.length) {
              for (let j = idx + 1; j < Math.min(idx + 3, els.length); j++) {
                const nxt = els[j];
                if (seenT.has(nxt) || !vis(nxt) || (nxt.tagName || "").toLowerCase() !== "table") continue;
                const sameWrap = (el.parentElement === nxt.parentElement) || (el.parentElement && nxt.parentElement && el.parentElement.parentElement === nxt.parentElement.parentElement);
                if (!sameWrap) continue;
                const nxtHead = nxt.querySelectorAll("thead tr th").length;
                const nxtBody = Array.from(nxt.querySelectorAll("tbody tr")).filter((tr) => tr.closest("table") === nxt);
                if (nxtBody.length && nxtHead === 0) {
                  for (const tr of nxtBody) {
                    const cells = readRowCells(tr, "td,th");
                    if (cells.length && cells.some((c) => c)) rows.push(cells);
                  }
                  seenT.add(nxt);
                  break;
                }
              }
            }
          } else {
            caption = clean(el.getAttribute("aria-label") || "", 60);
            const rList = Array.from(el.querySelectorAll("[role=row]")).filter((tr) => tr.closest("[role=table],[role=grid]") === el);
            for (const tr of rList) {
              const hCells = Array.from(tr.querySelectorAll("[role=columnheader]")).map((c) => clean(c.innerText, 120));
              if (hCells.length && !headers.length) { headers = hCells; continue; }
              const dCells = Array.from(tr.querySelectorAll("[role=gridcell],[role=cell]")).map((c) => clean(c.innerText, 120));
              if (dCells.length && dCells.some((c) => c)) rows.push(dCells);
            }
          }
          if (!headers.length && !rows.length) continue;
          if (rows.length === 0 && headers.length < 2) continue;
          tablesTotal++;
          if (tablesTotal > tableOffset && tables.length < maxTables) {   // v0.38.2：table_offset 跳过前 N 张表（翻到后面的表）
            tables.push({ caption, headers: headers.slice(0, 30), rows: rows.slice(0, maxRows).map((r) => r.slice(0, 30)), total_rows: rows.length });
          }
        }
      }
      // 指标卡 / KV 抽取：扫描紧凑卡片容器内「短标签 + 含数字/金额/百分比值」
      const kv = [], seenK = new Set();
      const numValRe = /^(?:[¥￥$€£+\-−]?\s*[\d,]+(?:\.\d+)?\s*(?:万|亿|元|%|人|件|单|次|天|倍|笔|个|s|ms|px)?|[\d:]+\s*)$/;
      for (const root of deepRoots()) {
        let cards = [];
        try { cards = root.querySelectorAll("dl,[class*='metric' i],[class*='stat' i],[class*='kpi' i],[class*='card' i],[class*='summary' i],[class*='overview' i]"); } catch (_) { continue; }
        for (const c of cards) {
          if (kv.length >= maxMetrics) break;
          if (ownFx(c) || !vis(c)) continue;
          if (c.closest && c.closest("#__yhMarks,#__yhPick,table")) continue;
          if ((c.tagName || "").toLowerCase() === "dl") {
            const dts = Array.from(c.querySelectorAll("dt")), dds = Array.from(c.querySelectorAll("dd"));
            for (let i = 0; i < Math.min(dts.length, dds.length); i++) {
              const k = clean(dts[i].innerText, 24), v = clean(dds[i].innerText, 40);
              if (k && v && /\d/.test(v) && !seenK.has(k + "=" + v)) { seenK.add(k + "=" + v); kv.push({ label: k, value: v }); }
            }
            continue;
          }
          const leaves = Array.from(c.children || []).filter((ch) => vis(ch) && ch.children.length <= 2);
          if (leaves.length === 2 || leaves.length === 3) {
            const texts = leaves.map((ch) => clean(ch.innerText, 48)).filter(Boolean);
            if (texts.length >= 2) {
              const k = texts[0], v = texts[1];
              if (k.length >= 1 && k.length <= 20 && !/\d{4,}/.test(k) && v.length >= 1 && v.length <= 40 && /\d/.test(v) && (numValRe.test(v) || /[¥￥$元%]/.test(v))) {
                const sig = k + "=" + v;
                if (!seenK.has(sig)) { seenK.add(sig); kv.push({ label: k, value: v }); }
              }
            }
          }
        }
      }
      // 0.24.0 通用深度结构化感知：option_groups（SKU/规格/标签/筛选项组）、price_hints（主价格区分划线价）、pagination（分页）
      const noiseRe = /(?:^|[\s_-])(comment|review|evaluate|rate|feedback|recommend|guess|footer|breadcrumb|question|ask)(?:$|[\s_-])|评价|评论|问大家|猜你喜欢|推荐商品/i;
      const inNoiseRegion = (el) => {
        let cur = el, d = 0;
        while (cur && cur.nodeType === 1 && d < 5) {
          const sig = ((cur.id || "") + " " + (typeof cur.className === "string" ? cur.className : "") + " " + (cur.getAttribute && cur.getAttribute("aria-label") || ""));
          if (noiseRe.test(sig)) return true;
          cur = cur.parentElement; d++;
        }
        return false;
      };
      const selAttrTrue = (el) => el.getAttribute("aria-selected") === "true" || el.getAttribute("aria-checked") === "true" || el.getAttribute("aria-pressed") === "true" || (el.getAttribute("aria-current") && el.getAttribute("aria-current") !== "false");
      const selClsRe = /(?:^|[\s_-])(active|selected|checked|current|on|cur|chosen|picked)(?:$|[\s_-])|selected|active|checked/i;
      const disClsRe = /disabled|sold[-_]?out|no[-_]?stock|out[-_]?of[-_]?stock|unavailable/i;
      const isOptInteractive = (el) => {
        if (!el || el.nodeType !== 1) return false;
        const tag = (el.tagName || "").toLowerCase();
        if (tag === "button" || tag === "a" || tag === "label") return true;
        const role = (el.getAttribute("role") || "").toLowerCase();
        if (role === "radio" || role === "tab" || role === "option" || role === "button") return true;
        if (el.hasAttribute("onclick") || el.hasAttribute("data-sku") || el.hasAttribute("data-value") || el.hasAttribute("data-id") || el.hasAttribute("data-spec")) return true;
        try { return getComputedStyle(el).cursor === "pointer"; } catch (_) { return false; }
      };
      const rawGroups = [];
      const seenC = new Set();
      for (const root of deepRoots()) {
        let containers = [];
        try { containers = Array.from(root.querySelectorAll("div,ul,ol,section,[role=radiogroup],[role=tablist],[role=listbox]")); } catch (_) { continue; }
        for (const c of containers) {
          if (seenC.has(c) || ownFx(c) || !vis(c)) continue;
          if (c.closest && c.closest("#__yhMarks,#__yhPick,table,nav,header,footer")) continue;
          if (inNoiseRegion(c)) continue;
          const kids = Array.from(c.children || []).filter((ch) => vis(ch) && !ownFx(ch));
          if (kids.length < 2 || kids.length > 40) continue;
          const opts = [];
          let interCnt = 0, textSet = new Set(), allDigits = true, pagerLike = 0;
          for (const ch of kids) {
            const cTag = (ch.tagName || "").toLowerCase();
            let target = ch;
            if ((cTag === "li" || cTag === "div") && !isOptInteractive(ch) && ch.children.length === 1 && isOptInteractive(ch.firstElementChild)) {
              target = ch.firstElementChild;
            }
            const r = target.getBoundingClientRect();
            if (r.width < 20 || r.width > 420 || r.height < 18 || r.height > 140) continue;
            const txt = clean(target.innerText || target.textContent || target.getAttribute("title") || target.getAttribute("aria-label") || "", 60);
            if (!txt || txt.length > 60) continue;
            if (/^(上一页|下一页|首页|末页|prev|next)$/i.test(txt)) pagerLike++;
            if (!/^\d+$/.test(txt)) allDigits = false;
            const inter = isOptInteractive(target) || isOptInteractive(ch);
            if (inter) interCnt++;
            let bColor = "";
            try { bColor = getComputedStyle(target).borderTopColor || ""; } catch (_) {}
            opts.push({ el: target, wrap: ch, text: txt, r, inter, bColor });
            textSet.add(txt);
          }
          if (opts.length < 2 || interCnt < 2 || textSet.size < 2) continue;
          if (allDigits || pagerLike > 0) continue;
          if (textSet.size / opts.length < 0.5) continue;
          // 跳过普通卡片列表里混入的长段落容器，仅保留紧凑选项组
          if (opts.length !== kids.length && opts.length < Math.min(2, kids.length * 0.5)) continue;
          // 统计多数边框色，识别“靠高亮边框表示选中态”的混淆类名组件
          const bCounts = {};
          for (const o of opts) bCounts[o.bColor] = (bCounts[o.bColor] || 0) + 1;
          let majBorder = "", majN = 0;
          for (const k in bCounts) { if (bCounts[k] > majN) { majN = bCounts[k]; majBorder = k; } }
          let lbl = "";
          const prev = c.previousElementSibling;
          if (prev && vis(prev)) {
            const pt = clean(prev.innerText || prev.textContent, 26).replace(/[:：]\s*$/, "");
            if (pt && pt.length <= 20 && !/\d{5,}/.test(pt)) lbl = pt;
          }
          if (!lbl && c.parentElement && c.parentElement.children.length <= 3) {
            const pFirst = c.parentElement.firstElementChild;
            if (pFirst && pFirst !== c && vis(pFirst)) {
              const pt = clean(pFirst.innerText || pFirst.textContent, 26).replace(/[:：]\s*$/, "");
              if (pt && pt.length <= 20 && !/\d{5,}/.test(pt)) lbl = pt;
            }
          }
          let selText = "";
          const built = opts.slice(0, 30).map((o) => {
            const cls = (typeof o.el.className === "string" ? o.el.className : "") + " " + (typeof o.wrap.className === "string" ? o.wrap.className : "");
            const borderDiff = (opts.length >= 2 && majN >= Math.ceil(opts.length / 2) && o.bColor && o.bColor !== majBorder && !/rgba?\(0,\s*0,\s*0,\s*0\)|transparent/i.test(o.bColor));
            const selected = !!(selAttrTrue(o.el) || selAttrTrue(o.wrap) || selClsRe.test(cls) || borderDiff);
            const disabled = !!(o.el.disabled || o.el.getAttribute("aria-disabled") === "true" || o.wrap.getAttribute("aria-disabled") === "true" || disClsRe.test(cls));
            if (selected && !selText) selText = o.text;
            let sel = "";
            try { sel = cssSel(o.el); } catch (_) {}
            return { text: o.text, sel, x: Math.round(o.r.left + o.r.width / 2), y: Math.round(o.r.top + o.r.height / 2), selected, disabled };
          });
          const cRect = c.getBoundingClientRect();
          seenC.add(c);
          rawGroups.push({ el: c, label: lbl, selected_text: selText, options: built, y: Math.round(cRect.top), count: built.length });
        }
      }
      // 去重嵌套组：保留最内层紧匹配的选项容器
      const tightGroups = rawGroups.filter((g) => !rawGroups.some((o) => o !== g && g.el.contains(o.el)));
      tightGroups.sort((a, b) => {
        const sc = (g) => (g.y >= 0 && g.y < 1400 ? 30 : 0) + (g.label ? 20 : 0) + (g.selected_text ? 18 : 0) + (g.count >= 2 && g.count <= 15 ? 10 : 0);
        return sc(b) - sc(a) || a.y - b.y;
      });
      const optionGroups = tightGroups.slice(0, 8).map(({ label, selected_text, options }) => ({ label, selected_text, options }));

      // 主价格探测（区分现价与划线原价）
      const priceHints = [], seenP = new Set();
      const curRe = /[¥￥$€£]\s*\d[\d,]*(?:\.\d{1,2})?/;
      const plainNumRe = /^\d[\d,]*(?:\.\d{1,2})?$/;
      for (const root of deepRoots()) {
        let els = [];
        try { els = Array.from(root.querySelectorAll("span,div,strong,em,b,del,s,p")); } catch (_) { continue; }
        for (const el of els) {
          if (ownFx(el) || !vis(el) || el.children.length > 2) continue;
          if (el.closest && el.closest("#__yhMarks,#__yhPick,script,style")) continue;
          if (inNoiseRegion(el)) continue;
          const t = clean(el.innerText || el.textContent, 32);
          if (!t) continue;
          const sig = ((el.id || "") + " " + (typeof el.className === "string" ? el.className : ""));
          const m = t.match(curRe);
          let val = m ? m[0].replace(/\s+/g, "") : "";
          if (!val && /price/i.test(sig) && plainNumRe.test(t)) val = t;
          if (!val) continue;
          let st = null;
          try { st = getComputedStyle(el); } catch (_) {}
          const eTag = (el.tagName || "").toLowerCase();
          const strike = eTag === "del" || eTag === "s" || !!(el.closest && el.closest("del,s")) || !!(st && /line-through/i.test(st.textDecorationLine || st.textDecoration || ""));
          const fs = st ? (parseFloat(st.fontSize) || 14) : 14;
          const y = Math.round(el.getBoundingClientRect().top);
          const pk = val + "|" + (strike ? 1 : 0);
          if (seenP.has(pk)) continue;
          seenP.add(pk);
          priceHints.push({ value: val, font_size: Math.round(fs), strikethrough: strike, y });
        }
      }
      priceHints.sort((a, b) => (a.strikethrough - b.strikethrough) || (b.font_size - a.font_size) || (a.y - b.y));

      // 分页探测
      let pagination = null;
      for (const root of deepRoots()) {
        let pBox = null;
        try { pBox = root.querySelector("[class*='pagin' i],[class*='pager' i],[role='navigation'][aria-label*='page' i],[aria-label*='分页']"); } catch (_) {}
        if (pBox && vis(pBox) && !ownFx(pBox)) {
          const pTxt = clean(pBox.innerText || "", 120);
          const curEl = pBox.querySelector("[aria-current='page'],.active,.current,.next-current,.ant-pagination-item-active");
          const curTxt = curEl ? clean(curEl.innerText, 12) : "";
          const nums = (pTxt.match(/\b\d+\b/g) || []).map(Number).filter((n) => n > 0 && n < 10000);
          const nxt = Array.from(pBox.querySelectorAll("a,button,li")).find((x) => vis(x) && /(下一页|下页|next)/i.test(clean(x.innerText || x.getAttribute("aria-label") || "", 20)));
          const nxtDis = nxt ? !!(nxt.disabled || nxt.getAttribute("aria-disabled") === "true" || disClsRe.test(String(nxt.className || ""))) : true;
          let nxtSel = "";
          if (nxt && !nxtDis) { try { nxtSel = cssSel(nxt); } catch (_) {} }
          pagination = { current: curTxt || (nums.length ? String(nums[0]) : ""), total: nums.length ? String(Math.max(...nums)) : "", has_next: !!(nxt && !nxtDis), next_text: nxt ? clean(nxt.innerText, 20) : "", next_sel: nxtSel };
          break;
        }
      }
      if (!pagination) {
        for (const root of deepRoots()) {
          let btns = [];
          try { btns = Array.from(root.querySelectorAll("a,button,[role=button]")); } catch (_) { continue; }
          const nxt = btns.find((x) => vis(x) && !ownFx(x) && /^(下一页|next(\s*page)?)$/i.test(clean(x.innerText || x.getAttribute("aria-label") || "", 20)));
          if (nxt) {
            const nxtDis = !!(nxt.disabled || nxt.getAttribute("aria-disabled") === "true" || disClsRe.test(String(nxt.className || "")));
            let nxtSel = "";
            if (!nxtDis) { try { nxtSel = cssSel(nxt); } catch (_) {} }
            pagination = { current: "", total: "", has_next: !nxtDis, next_text: clean(nxt.innerText, 20), next_sel: nxtSel };
            break;
          }
        }
      }

      return { ok: true, title: document.title, url: location.href, tables, tables_total: tablesTotal, table_offset: tableOffset || undefined, kv_metrics: kv.slice(0, maxMetrics), option_groups: optionGroups, price_hints: priceHints.slice(0, 10), pagination };
    }
    if (op === "page_html") {
      // 0.15.0 自进化：失败时取页面 HTML（去密码框 value），由服务端脱敏后落盘成回归夹具；
      // 0.19.0：先剔除 <style>/<script>/<noscript>/注释/超长 data:image，避免 SPA 内联 CSS 占满 200KB 导致截不到 <body>
      try {
        let h = document.documentElement ? document.documentElement.outerHTML : "";
        h = h.replace(/<style\b[^>]*>[\s\S]*?<\/style>/gi, "<style>[STRIPPED]</style>");
        h = h.replace(/<script\b[^>]*>[\s\S]*?<\/script>/gi, "<script>[STRIPPED]</script>");
        h = h.replace(/<noscript\b[^>]*>[\s\S]*?<\/noscript>/gi, "");
        h = h.replace(/<!--[\s\S]*?-->/g, "");
        h = h.replace(/data:image\/[^"'\s>]{200,}/gi, "data:image/[STRIPPED]");
        h = h.replace(/(<input[^>]*type=["']?password["']?[^>]*?)value=["'][^"']*["']/gi, "$1");
        return { ok: true, url: location.href, title: document.title, html: h.slice(0, 200000), truncated: h.length > 200000 };
      } catch (e) { return { ok: false, error: String(e && e.message || e) }; }
    }
    if (op === "replay_step") {
      // v0.31.0 Trace-to-Skill deterministic step primitive (async-aware for L1 humanized click/type)
      const s = a || {};
      const sub = String(s.op || "click");
      const locs = Array.isArray(s.locators) && s.locators.length ? s.locators.slice(0, 4) : [{ selector: s.selector || "", text: s.text || s.locate_text || "", near: s.near || "" }];
      const tries = [];
      for (let li = 0; li < locs.length; li++) {
        const loc = locs[li] || {};
        const selector = String(loc.selector || "");
        const ltxtPre = String(loc.text || loc.locate_text || "");
        if (li > 0 && !selector && !ltxtPre && loc.index == null) continue;
        const index = li === 0 ? Number(s.index || loc.index || 0) : Number(loc.index || 0);
        const ltxt = sub === "type" ? String(loc.text || loc.locate_text || s.locate_text || "") : String(loc.text || "");
        const near = String(loc.near || s.near || "");
        try {
          let r = null;
          if (sub === "click") {
            r = await window.__yhOpsPageApi2026("click", index, selector, ltxt, near, s.x != null ? s.x : null, s.y != null ? s.y : null, !!s.double);
          } else if (sub === "type") {
            const val = String(s.value != null ? s.value : (s.text_value != null ? s.text_value : s.text_input != null ? s.text_input : ""));
            r = await window.__yhOpsPageApi2026("type", index, selector, ltxt, val, !!s.submit, s.clear !== false, near, !!s.allow_password);
          } else if (sub === "key") {
            r = await window.__yhOpsPageApi2026("key", String(s.key || ""), Array.isArray(s.modifiers) ? s.modifiers : [], index, selector);
          } else {
            const tArgs = { open: [s.url || ""], wait: [s.ms || 800], scroll: [s.dx || 0, s.dy || 0], extract: [s.spec || s] }[sub] || [index, selector, ltxt, near];
            r = await window.__yhOpsPageApi2026(sub, ...(Array.isArray(tArgs) ? tArgs : []));
          }
          tries.push({ li, ok: !!(r && r.ok), error: r && r.error });
          if (r && r.ok) { r.heal_locator_index = li; return r; }
        } catch (e) { tries.push({ li, error: String(e && e.message || e) }); }
        const lastErr = String((tries[tries.length - 1] || {}).error || "");
        if (/hard_risk_block|cooldown_active/.test(lastErr)) return { ok: false, error: lastErr, needs_human: "hard_risk", hard_risk: true, tries };
        if (s.stop_on_covered !== false && tries[tries.length - 1] && /covered|verification_overlay/.test(lastErr)) break;
      }
      return { ok: false, error: "replay_step_failed", op: sub, tries };
    }
    // v0.36.0 SPEC-003 只读 IM 原语：委托 im_engine.js（ISOLATED 世界，幂等 __yhIM），本文件不解析任何 IM DOM、不派发输入
    if (op === "im_map" || op === "im_list" || op === "im_open" || op === "im_read") {
      if (!window.__yhIM || typeof window.__yhIM.run !== "function") return { ok: false, error: "E_IM_ENGINE_MISSING", code: "E_IM_ENGINE_MISSING" };
      return await window.__yhIM.run(op, a || {});
    }
    return { ok: false, error: "unknown page op: " + op };
  };
})();
