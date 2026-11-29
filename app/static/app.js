/* icon 按鈕的提示：用 Bootstrap Tooltip（Tabler 內含），以委派方式涵蓋 Alpine 動態產生的元素 */
document.addEventListener("DOMContentLoaded", () => {
  const Tooltip = window.tabler && window.tabler.Tooltip;
  if (Tooltip) {
    new Tooltip(document.body, { selector: "[data-tip]", title: function () { return this.getAttribute("data-tip"); } });
  }
});

async function api(method, url, body) {
  const r = await fetch(url, {
    method, headers: body ? { "Content-Type": "application/json" } : {},
    body: body ? JSON.stringify(body) : undefined,
  });
  let data = {};
  try { data = await r.json(); } catch (e) {}
  if (!r.ok) {
    const e = new Error(typeof data.detail === "string" ? data.detail : (data.error || `錯誤 ${r.status}`));
    e.status = r.status; e.data = data;
    throw e;
  }
  return data;
}
function initData(id) { return JSON.parse(document.getElementById(id || "init").textContent); }
function fmt(n) { return n === null || n === undefined || n === "" ? "—" : Number(n).toLocaleString(); }

const LEVEL_LABEL = { pack: "每袋/盒", box: "每箱", pallet: "每架" };

/* 新增包材的小視窗（總表編輯用） */
function materialModal() {
  return {
    mm: { open: false, name: "", category: "外箱", spec: "", unit: "個", target: null, err: "" },
    openMaterial(target, text) {
      const cat = /棧板|pallet/i.test(text) ? "棧板" : /袋/.test(text) ? "小袋" : /盒/.test(text) ? "小盒" : /箱/.test(text) ? "外箱" : "附屬耗材";
      this.mm = { open: true, name: text || "", category: cat, spec: "", unit: "個", target, err: "" };
    },
    async saveMaterial() {
      try {
        const m = await api("POST", "/api/materials", { name: this.mm.name, category: this.mm.category, spec: this.mm.spec, unit: this.mm.unit });
        this.materials.push(m);
        if (this.mm.target) this.mm.target.material_id = m.id;
        this.mm.open = false;
      } catch (e) { this.mm.err = e.message; }
    },
  };
}

function masterEditor() {
  const d = initData();
  return {
    ...materialModal(),
    sheet: d.sheet, rows: d.rows, materials: d.materials, customers: d.customers,
    warnings: d.warnings || [], error: d.error || "", saving: false, msg: "", dup: null, conflicts: null,
    LEVEL_LABEL,
    blankRow() {
      return { spec: "", item_code: "", item_desc: "", pack_type: "袋裝", pcs_per_pack: 0, packs_per_box: 0,
        pcs_per_box: 0, boxes_per_pallet: 48, total_qty: null, order_ref: "", note: "", materials: [], used: false };
    },
    addRow() { this.rows.push({ ...this.blankRow(), _edit: true }); },
    rowBad(r) {  // 這一列有沒有還沒填好的欄位（跟 problems() 同一套規則）
      return !r.spec || !(r.pcs_per_box > 0) || (r.pack_type !== "散裝" && !(r.pcs_per_pack > 0)) || this.boxMismatch(r)
        || r.materials.some(m => !m.material_id);
    },
    editing(r) { return r._edit || this.rowBad(r); },  // 有問題的列一直展開
    matTexts(r) {
      const unit = { pack: r.pack_type === "盒裝" ? "盒" : "袋", box: "箱", pallet: "架" };
      return r.materials.map(m => `${this.matName(m.material_id) || m.material_text || "?"} ×${m.qty_per}/${unit[m.level] || m.level}`);
    },
    removeRow(i) { if (!this.rows[i].used) this.rows.splice(i, 1); },
    addRule(row) { row.materials.push({ material_id: null, material_text: "", level: "box", qty_per: 1 }); },
    matName(id) { const m = this.materials.find(m => m.id === id); return m ? m.name : ""; },
    missing() {  // 還沒對應到包材的原文（去重）
      return [...new Set(this.rows.flatMap(r => r.materials.filter(m => !m.material_id && m.material_text).map(m => m.material_text.trim())))];
    },
    askAiMaterials() {
      const list = this.missing().map(t => `- ${t}`).join("\n");
      window.dispatchEvent(new CustomEvent("ai-ask", { detail:
        "這份總表有以下包材在包材清單裡找不到，請幫我新增（分類依名稱判斷；名稱用「分類 尺寸」格式；source_text 填下面的原文）。" +
        "如果清單裡其實已經有同一種（只是寫法不同），就不要新增，告訴我是哪一個：\n" + list }));
    },
    init() { this.autoMap(); },
    autoMap(extra = []) {  // 還沒對應的包材：原文跟某個包材名稱（或 AI 新增時記下的原文）只差空白、大小寫就自動對應
      const norm = t => String(t || "").replace(/\s+/g, "").toLowerCase();
      const names = new Map(this.materials.map(m => [norm(m.name), m.id]));
      extra.forEach(([text, id]) => names.set(norm(text), id));
      for (const r of this.rows) for (const m of r.materials)
        if (!m.material_id && names.has(norm(m.material_text))) m.material_id = names.get(norm(m.material_text));
    },
    applyAi(actions) {  // AI 新增包材後：加進選單，並對應到原文相同的列
      const extra = [];
      for (const a of actions) {
        if (!a.ok || !a.material) continue;
        if (!this.materials.some(m => m.id === a.material.id)) this.materials.push(a.material);
        if (a.source_text) extra.push([a.source_text, a.material.id]);
      }
      this.autoMap(extra);
    },
    boxMismatch(r) { return r.pack_type !== "散裝" && r.pcs_per_pack > 0 && r.pcs_per_pack * (r.packs_per_box || 0) !== r.pcs_per_box; },
    calcBox(row) { if (row.pack_type !== "散裝" && row.pcs_per_pack && row.packs_per_box) row.pcs_per_box = row.pcs_per_pack * row.packs_per_box; },
    problems() {
      const p = [];
      if (!this.sheet.name) p.push("請填寫總表名稱");
      if (!this.sheet.customer_id) p.push("請選擇客戶");
      this.rows.forEach((r, i) => {
        if (!r.spec) p.push(`第 ${i + 1} 列缺少規格`);
        if (!(r.pcs_per_box > 0)) p.push(`第 ${i + 1} 列每箱支數必須大於 0`);
        if (r.pack_type !== "散裝" && !(r.pcs_per_pack > 0)) p.push(`第 ${i + 1} 列每袋/盒支數必須大於 0`);
        else if (this.boxMismatch(r)) p.push(`第 ${i + 1} 列 ${r.pcs_per_pack} 支 × ${r.packs_per_box || 0} 袋/盒 ≠ 每箱 ${r.pcs_per_box || 0} 支`);
        if (r.materials.some(m => !m.material_id)) p.push(`第 ${i + 1} 列有包材尚未對應`);
      });
      return p;
    },
    async save(merge = !!this.sheet.merge_into) {
      if (this.problems().length) return;
      this.saving = true; this.msg = ""; this.dup = null;
      try {
        const resolutions = Object.fromEntries((this.conflicts || []).filter(c => c.choice)
          .map(c => [c.index, c.choice === "replace" && c.total === "unlimited" ? "replace_unlimited" : c.choice]));
        const body = { sheet: this.sheet, rows: this.rows, merge, resolutions };
        const res = this.sheet.id ? await api("PUT", `/api/master-sheets/${this.sheet.id}`, body)
                                  : await api("POST", "/api/master-sheets", body);
        const ref = res.refreshed?.length ? `；${res.refreshed.length} 張還沒出貨的包裝單已依新的總表重算包材用量（${res.refreshed.slice(0, 5).join("、")}${res.refreshed.length > 5 ? " 等" : ""}）` : "";
        if (res.added === undefined) { location.href = `/masters/${res.id}?` + (ref ? "msg=" + encodeURIComponent("已儲存" + ref) : "saved=1"); return; }
        const names = res.skipped.slice(0, 5).join("、") + (res.skipped.length > 5 ? " 等" : "");
        const skip = res.skipped.length ? `，${res.skipped.length} 列已經有了沒重複加入（${names}）` : "";
        const rep = res.replaced ? `、以新的取代 ${res.replaced} 列` : "";
        location.href = `/masters/${res.id}?msg=` + encodeURIComponent(`已併入：新增 ${res.added} 列${rep}${skip}${ref}`);
      } catch (e) {
        if (e.status === 409 && e.data.exists) this.dup = e.data.exists;  // 這個客戶已有總表：問要併入還是取消
        else if (e.status === 409 && e.data.conflicts) this.conflicts = e.data.conflicts.map(c => ({ ...c, choice: "", total: "" }));  // 跟既有列衝突：逐列選
        else this.msg = e.message;
        this.saving = false;
      }
    },
  };
}

function packingReview() {
  const d = initData();
  d.items.forEach(it => { it.qty_m = it.qty / 1000; it.preview = null; });
  return {
    photo_id: d.photo_id, h: d.header, items: d.items, customers: d.customers, pallets: d.pallets || [], rows: [],
    warnings: d.warnings || [], error: d.error || "", notes: d.notes || "",
    nc: { open: false, code: "", name: "", err: "" }, busy: "", msg: "",
    async init() {
      if (this.customer()) await this.loadRows();
      this.preview();
    },
    customer() { return this.customers.find(c => c.code === (this.h.customer_code || "").toUpperCase()); },
    async loadRows() {
      const c = this.customer();
      this.rows = c ? await api("GET", `/api/customers/${c.id}/master-rows`) : [];
    },
    async addCustomer() {
      try {
        const c = await api("POST", "/api/customers", { code: this.nc.code, name: this.nc.name, default_pallet_id: this.nc.pallet });
        this.customers.push(c); this.h.customer_code = c.code; this.nc.open = false;
        await this.loadRows();
      } catch (e) { this.nc.err = e.message; }
    },
    async rematch() {
      const c = this.customer(); if (!c) return;
      this.busy = "match";
      try {
        const res = await api("POST", "/api/packing/match", { customer_id: c.id, items: this.items.map(i => ({ ...i, qty: Math.round(i.qty_m * 1000) })) });
        res.items.forEach((r, k) => { this.items[k].master_row_id = r.master_row_id; this.items[k].match_reason = r.match_reason; });
        await this.preview();
      } catch (e) { this.msg = e.message; }
      this.busy = "";
    },
    async preview() {
      const body = { items: this.items.map(i => ({ master_row_id: i.master_row_id, qty: Math.round((i.qty_m || 0) * 1000) })) };
      try {
        const res = await api("POST", "/api/packing/preview", body);
        res.items.forEach((p, k) => this.items[k].preview = p);
      } catch (e) {}
    },
    packMismatch(it) {  // 單上的包裝方式要跟對應的總表列一致（同 app/routes/packing.py pack_mismatch）
      const r = this.rows.find(r => r.id === it.master_row_id);
      if (!r || !it.pack_type) return "";
      const txt = (t, n) => t === "散裝" ? t : `${t} ${n ? fmt(n) + " 支/" + (t === "袋裝" ? "袋" : "盒") : ""}`.trim();
      if (it.pack_type !== r.pack_type || (it.pack_type !== "散裝" && it.pcs_per_pack > 0 && it.pcs_per_pack !== r.pcs_per_pack))
        return `單上是${txt(it.pack_type, it.pcs_per_pack)}，對應的總表列是${txt(r.pack_type, r.pcs_per_pack)}，請確認對應的列或單上的包裝`;
      return "";
    },
    addItem() {
      const n = String((this.items.length + 1) * 10).padStart(4, "0");
      this.items.push({ order_no: this.items[0]?.order_no || "", line_no: n, spec: "", cust_part: "", description: "", qty_m: 0,
        pack_type: "", pcs_per_pack: 0, delivery_date: "", master_row_id: null, match_reason: "", preview: null });
    },
    problems() {
      const p = [];
      if (!this.customer()) p.push("請先選擇客戶");
      if (!this.items.length) p.push("至少要有一個項次");
      this.items.forEach(i => {
        if (!i.order_no) p.push(`項次 ${i.line_no} 缺少訂單號碼`);
        if (!(i.qty_m > 0)) p.push(`項次 ${i.line_no} 數量必須大於 0`);
        if (!i.master_row_id) p.push(`項次 ${i.line_no} 尚未對應到總表列，請選擇或到總表新增`);
        else if (this.packMismatch(i)) p.push(`項次 ${i.line_no} ${this.packMismatch(i)}`);
      });
      return p;
    },
    async confirm() {
      if (this.problems().length) return;
      this.busy = "save";
      try {
        const res = await api("POST", "/api/packing", {
          photo_id: this.photo_id, customer_id: this.customer().id, header: this.h,
          items: this.items.map(i => ({ ...i, qty: Math.round(i.qty_m * 1000), preview: undefined })),
        });
        location.href = `/packing/${res.id}?saved=1`;
      } catch (e) { this.msg = e.message; this.busy = ""; }
    },
  };
}

/* 多頁總表上傳：一張一張累積照片，送出時才放進表單的 files 欄位 */
function pageUpload() {
  return {
    pages: [], busy: false, cid: "", sheets: initData("sheets"), ask: null, merge: "",
    add(e) {
      for (const f of e.target.files) this.pages.push({ file: f, url: URL.createObjectURL(f) });
      e.target.value = "";  // 同一張可以再選一次
    },
    remove(i) { URL.revokeObjectURL(this.pages[i].url); this.pages.splice(i, 1); },
    estimate() {  // 每 3 頁一批，每批約 1～3 分鐘
      const b = Math.ceil(this.pages.length / 3);
      return `${b}～${b * 3} 分鐘`;
    },
    submit(e) {
      if (!this.pages.length) { e.preventDefault(); return; }
      const exist = this.sheets[this.cid];
      if (exist && !this.merge) { e.preventDefault(); this.ask = exist; return; }  // 已有總表：先問併入或取消
      const dt = new DataTransfer();
      this.pages.forEach(p => dt.items.add(p.file));
      this.$refs.out.files = dt.files;
      this.busy = true;
    },
    confirmMerge() {
      const form = this.$refs.out.form;  // 先取表單：對話框關掉後按鈕就不在畫面上了
      this.merge = "1"; this.ask = null;
      this.$nextTick(() => form.requestSubmit());
    },
  };
}

/* 右下角 AI 助理：對話只存在這個頁面的記憶體裡，重新整理或換頁就清空 */
function chatBox() {
  return {
    open: new URLSearchParams(location.search).has("chat"), log: [], q: "", busy: false,
    md(text) {  // 助理回覆是 Markdown（多半是表格），轉成安全的 HTML 並套 Tabler 表格樣式
      const html = DOMPurify.sanitize(marked.parse(text || ""));
      return html.replace(/<table>/g, '<div class="table-responsive"><table class="table table-sm table-bordered table-vcenter mb-2">')
                 .replace(/<\/table>/g, "</table></div>");
    },
    scroll() { this.$nextTick(() => { const b = this.$refs.body; if (b) b.scrollTop = b.scrollHeight; }); },
    ask(q) { this.open = true; this.q = q; this.send(); },
    init() { window.addEventListener("ai-ask", e => this.ask(e.detail)); },
    async send() {
      const q = this.q.trim(); if (!q || this.busy) return;
      const history = this.log.filter(m => !m.error).map(m => ({ role: m.role, content: m.text }));
      this.log.push({ role: "user", text: q }); this.q = ""; this.busy = true; this.scroll();
      try {
        const r = await api("POST", "/api/query", { question: q, history });
        this.log.push({ role: "assistant", text: r.answer, queries: r.queries, actions: r.actions || [] });
        if ((r.actions || []).some(a => a.ok)) window.dispatchEvent(new CustomEvent("ai-actions", { detail: r.actions }));
      } catch (e) { this.log.push({ role: "assistant", text: "錯誤：" + e.message, error: true }); }
      this.busy = false; this.scroll();
    },
  };
}

function backupNow(init) {
  // 「立即備份」：送出要求後每秒問一次狀態，直到主機跑完
  return {
    b: init, busy: false, done: false, sentAt: 0,
    init() { if (this.b.state !== "idle") this.poll(); },
    stuck() { return this.sentAt && Date.now() - this.sentAt > 15000; },
    async run() {
      this.busy = true; this.done = false;
      try { this.b = await api("POST", "/api/backup/request"); this.sentAt = Date.now(); } finally { this.busy = false; }
      this.poll();
    },
    poll() {
      setTimeout(async () => {
        try { this.b = await api("GET", "/api/backup/status"); } catch (e) {}
        if (this.b.state !== "idle") return this.poll();
        if (this.sentAt) this.done = true;
      }, 1000);
    },
  };
}

function gdriveLogin(init) {
  return {
    s: init, busy: false, relink: false, timer: null,
    onHost: ["localhost", "127.0.0.1", "[::1]"].includes(location.hostname),
    init() { if (this.s.status === "waiting") this.poll(); },
    async login() {
      this.busy = true;
      try { this.s = await api("POST", "/api/gdrive/login"); } catch (e) { this.s = { ...this.s, error: e.message }; }
      this.busy = false;
      if (this.s.status === "waiting") this.poll();
    },
    poll() {
      clearTimeout(this.timer);
      this.timer = setTimeout(async () => {
        try { this.s = await api("GET", "/api/gdrive/status"); } catch (e) {}
        if (this.s.status === "waiting") this.poll(); else this.relink = false;
      }, 2000);
    },
    async cancel() { clearTimeout(this.timer); this.s = await api("POST", "/api/gdrive/cancel"); },
    confirmOut: false,  // 頁面上直接確認，不用瀏覽器的 confirm()（有些內嵌瀏覽器會直接當成取消）
    async logout() {
      this.s = await api("POST", "/api/gdrive/logout"); this.relink = false; this.confirmOut = false;
    },
  };
}

/* 即時更新：每 5 秒問一次資料版本（/api/live），別人或 AI 助理改了資料，就把頁面內容換成最新的，不用重新整理。
   正在打字、改到一半、開著對話框時先等，空下來再換；核對辨識結果這類頁面（data-live="manual"）只提示，不自動換。 */
function liveRefresh() {
  return {
    v: null, stale: false, dirty: false, timer: null, swapping: false,
    box() { return document.getElementById("live"); },
    mode() { return this.box()?.dataset.live || "off"; },
    init() {
      if (this.mode() === "off") return;
      const box = this.box();
      ["input", "change"].forEach(t => box.addEventListener(t, e => { if (e.isTrusted) this.dirty = true; }));
      document.addEventListener("submit", () => { this.dirty = false; });
      document.addEventListener("visibilitychange", () => { if (!document.hidden) this.check(); });
      window.addEventListener("ai-actions", () => this.check());
      this.check();
    },
    busy() {
      const box = this.box(), a = document.activeElement;
      return this.dirty
        || (a && box.contains(a) && a.matches("input, select, textarea, [contenteditable]"))
        || !!document.querySelector(".modal.show, .modal.d-block, .dropdown-menu.show")
        || !!box.querySelector(".row-edit")
        || !!String(getSelection() || "");
    },
    async check() {
      clearTimeout(this.timer);
      if (document.hidden) return;
      let v;
      try {
        const r = await fetch("/api/live", { cache: "no-store" });
        if (r.status === 401) return;  // 登出了就不再問
        v = (await r.json()).v;
      } catch (e) { v = this.v; }      // 網路斷一下就下次再試
      if (this.v === null) this.v = v;
      else if (v !== this.v) this.stale = true;
      if (this.stale && this.mode() === "auto" && !this.swapping && !this.busy() && await this.swap()) { this.v = v; this.stale = false; }
      this.timer = setTimeout(() => this.check(), 5000);
    },
    async swap() {
      this.swapping = true;
      try {
        const r = await fetch(location.href, { cache: "no-store" });
        if (!r.ok || r.redirected) return false;
        const doc = new DOMParser().parseFromString(await r.text(), "text/html");
        const fresh = doc.getElementById("live"), box = this.box();
        if (!fresh || this.busy()) return false;  // 抓的時候使用者開始動作了：下次再換
        const open = [...box.querySelectorAll("details")].map(d => d.open), y = scrollY;
        try { Alpine.destroyTree(box); } catch (e) {}  // x-for 產生的列有時清不乾淨，不影響換上新內容
        box.replaceChildren(...fresh.childNodes);
        box.querySelectorAll("details").forEach((d, i) => { if (open[i] !== undefined) d.open = open[i]; });
        Alpine.initTree(box);
        // 換上去的內容不要再播一次進場動畫（進度條、圖表長出來那些）
        box.getAnimations({ subtree: true }).forEach(a => {
          try { if (a.effect?.getComputedTiming().iterations !== Infinity) a.finish(); } catch (e) {}
        });
        scrollTo(0, y);
        document.title = doc.title;
        return true;
      } catch (e) { return false; } finally { this.swapping = false; }
    },
  };
}
