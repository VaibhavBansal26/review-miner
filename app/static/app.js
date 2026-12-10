/* Review Miner dashboard */
const $ = (s, r = document) => r.querySelector(s);
const esc = Charts.esc;
const KIND_COLOR = { complaint: "var(--complaint)", praise: "var(--praise)", request: "var(--request)" };
const KIND_LABEL = { complaint: "Complaint", praise: "Praise", request: "Request" };
const SLOT = ["var(--praise)", "var(--complaint)", "var(--request)"]; // compare-mode series, fixed order
const cssv = (n) => getComputedStyle(document.documentElement).getPropertyValue(n).trim();

const state = {
  product: "", kind: "", sort: "size", themes: [], asOf: null, selected: null, detail: null,
  trend: { mode: "count", smooth: true, range: 104, compare: [] },
  rv: { q: "", sentiment: "", sort: "central", offset: 0, week: "" },
  search: { q: "", offset: 0, kind: "", sentiment: "" },
};

async function api(path, opts) {
  const r = await fetch(path, opts);
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
  return r.json();
}
const qs = (o) => new URLSearchParams(Object.entries(o).filter(([, v]) => v !== "" && v != null)).toString();
const fmtN = (n) => Number(n).toLocaleString();
const fmtDate = (d) => new Date(d).toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" });
const stars = (r) => (r == null ? "" : `<span class="stars" aria-label="${r} out of 5">${"★".repeat(Math.round(r))}${"☆".repeat(5 - Math.round(r))}</span>`);
const kindBadge = (k) => `<span class="badge kind"><i class="dot ${k}"></i>${KIND_LABEL[k] || k}</span>`;
const productName = (r) => esc(r.product_title ? r.product_title.slice(0, 60) : r.product);

/* ---------------- overview, products, alerts ---------------- */
async function loadOverview() {
  const o = await api(`/api/overview?${qs({ product: state.product })}`);
  const s = o.stats;
  const mix = { complaint: 0, praise: 0, request: 0 };
  o.mix.forEach((m) => (mix[m.review_type] = (mix[m.review_type] || 0) + m.n));
  const tot = Object.values(mix).reduce((a, b) => a + b, 0) || 1;
  const pct = (k) => Math.round((mix[k] / tot) * 100);
  const run = o.last_run;
  $("#kpis").innerHTML = `
    <div class="kpi"><div class="label">Reviews</div><div class="value">${fmtN(s.n)}</div>
      <div class="sub">${s.products} product${s.products === 1 ? "" : "s"}${s.avg_rating ? ` · avg ${s.avg_rating.toFixed(2)}★` : ""}</div></div>
    <div class="kpi"><div class="label">Date range</div><div class="value" style="font-size:16px">${s.first ? fmtDate(s.first) + " – " + fmtDate(s.last) : "—"}</div>
      <div class="sub">${s.unembedded ? fmtN(s.unembedded) + " not yet processed" : "all processed"}</div></div>
    <div class="kpi"><div class="label">Themes</div><div class="value">${o.themes}</div>
      <div class="sub">${run ? `${fmtN(s.n - s.unthemed)} reviews themed · named by ${run.namer.startsWith("claude") ? "Claude" : "keywords"}` : "not discovered yet"}</div></div>
    <div class="kpi" style="grid-column: span 2"><div class="label">Review mix</div>
      <div class="legend" style="margin-top:6px">
        <span><i class="dot complaint"></i> Complaints ${pct("complaint")}%</span>
        <span><i class="dot praise"></i> Praise ${pct("praise")}%</span>
        <span><i class="dot request"></i> Requests ${pct("request")}%</span></div>
      <div class="mixbar">${["complaint", "praise", "request"].map((k) => `<span style="flex:${mix[k] || 0};background:${KIND_COLOR[k]}" title="${KIND_LABEL[k]}: ${fmtN(mix[k] || 0)}"></span>`).join("")}</div></div>`;
}

async function loadProducts() {
  const ps = await api("/api/products");
  const sel = $("#product");
  sel.innerHTML = `<option value="">All products</option>` +
    ps.map((p) => `<option value="${esc(p.product)}">${esc((p.title || p.product).slice(0, 70))} (${fmtN(p.n)})</option>`).join("");
  sel.value = state.product;
}

async function loadAlerts() {
  const a = await api(`/api/alerts?${qs({ product: state.product })}`);
  const box = $("#alerts");
  if (!a.as_of) { box.innerHTML = ""; return; }
  const chip = (s) => `<button class="alert-chip" data-theme="${s.theme_id}" data-week="${s.week}">
      <div>${kindBadge(s.kind)} <b>${esc(s.name)}</b></div>
      <div class="meta">Week of ${Charts.fmtWeek(s.week)} · ${s.count} reviews vs ~${s.baseline}/wk (${s.ratio}×)</div></button>`;
  const active = a.active, hist = a.history;
  box.innerHTML = `<details class="alert-box" ${active.length ? "open" : ""}>
    <summary>${active.length ? `<span class="alert-icon">!</span><b>${active.length} theme spike${active.length > 1 ? "s" : ""}</b> in the 12 weeks before ${Charts.fmtWeek(a.as_of)}`
      : `<span class="alert-icon calm">✓</span><span>No theme spikes in the 12 weeks up to the newest review (${Charts.fmtWeek(a.as_of)}).</span>`}
      <span class="muted small">· ${hist.length} spike${hist.length === 1 ? "" : "s"} in all history — click to ${active.length ? "toggle" : "show"}</span></summary>
    <div class="alert-rows">${(active.length ? active : hist).slice(0, 60).map(chip).join("")}</div></details>`;
  box.querySelectorAll(".alert-chip").forEach((b) => b.addEventListener("click", () => {
    showTab("themes");
    selectTheme(+b.dataset.theme, { week: b.dataset.week });
  }));
}

/* ---------------- theme list ---------------- */
async function loadThemes() {
  const r = await api(`/api/themes?${qs({ product: state.product, kind: state.kind })}`);
  state.themes = r.themes; state.asOf = r.as_of;
  renderThemes();
  if (state.selected && !state.themes.find((t) => t.id === state.selected)) state.selected = null;
  if (!state.selected && state.themes.length) selectTheme(sortedThemes()[0].id);
  else if (state.selected) selectTheme(state.selected);
  else $("#detail").innerHTML = `<div class="empty">No themes yet. Use <b>Import</b> to load reviews, then themes are discovered automatically.</div>`;
}

function sortedThemes() {
  const t = [...state.themes];
  const by = { size: (a, b) => b.size - a.size, momentum: (a, b) => (b.momentum ?? -9) - (a.momentum ?? -9),
    spikes: (a, b) => b.spikes - a.spikes || b.size - a.size, sentiment: (a, b) => a.avg_sentiment - b.avg_sentiment };
  return t.sort(by[state.sort]);
}

function renderThemes() {
  const list = sortedThemes();
  $("#themeCount").textContent = `${list.length} themes${state.asOf ? " · sparklines: last 52 wks" : ""}`;
  $("#themes").innerHTML = list.map((t) => {
    const mom = t.momentum != null && Math.abs(t.momentum) >= 0.25
      ? `<span class="badge up" title="Last 12 weeks vs the 12 before">${t.momentum > 0 ? "▲" : "▼"} ${Math.round(Math.abs(t.momentum) * 100)}%</span>` : "";
    return `<div class="theme-card ${t.id === state.selected ? "on" : ""}" data-id="${t.id}" role="button" tabindex="0">
      <div class="name"><i class="dot ${t.kind}"></i><span title="${esc(t.name)}">${esc(t.name)}</span></div>
      <div class="count">${fmtN(t.size)}</div>
      <div class="meta">${KIND_LABEL[t.kind]}${t.avg_rating ? ` · ${t.avg_rating.toFixed(1)}★` : ""}
        ${t.spike_active ? `<span class="badge spike">⚠ spiking</span>` : t.spikes ? `<span class="badge" title="Weeks flagged as spikes">${t.spikes} spike${t.spikes > 1 ? "s" : ""}</span>` : ""}${mom}</div>
      <div></div>
      ${Charts.sparkline(t.spark, KIND_COLOR[t.kind])}
    </div>`;
  }).join("") || `<div class="empty muted" style="padding:20px">No themes match.</div>`;
  $("#themes").querySelectorAll(".theme-card").forEach((c) => {
    c.addEventListener("click", () => selectTheme(+c.dataset.id));
    c.addEventListener("keydown", (e) => e.key === "Enter" && selectTheme(+c.dataset.id));
  });
}

/* ---------------- theme detail ---------------- */
async function selectTheme(id, { week = "" } = {}) {
  state.selected = id;
  state.rv = { q: "", sentiment: "", sort: week ? "recent" : "central", offset: 0, week };
  state.trend.compare = [];
  document.querySelectorAll(".theme-card").forEach((c) => c.classList.toggle("on", +c.dataset.id === id));
  const d = await api(`/api/themes/${id}?${qs({ product: state.product })}`);
  state.detail = d;
  renderDetail();
  if (week) $("#reviewsSection")?.scrollIntoView({ behavior: "smooth", block: "start" });
}

function renderDetail() {
  const d = state.detail;
  const sent = Object.fromEntries(d.sentiment.map((s) => [s.sentiment, s.n]));
  const n = d.sentiment.reduce((a, s) => a + s.n, 0);
  const others = state.themes.filter((t) => t.id !== d.id);
  $("#detail").innerHTML = `
    <div class="d-head"><div>
        <div class="muted small">${kindBadge(d.kind)}</div>
        <h2 style="margin-top:6px">${esc(d.name)}</h2></div></div>
    <p class="d-desc">${esc(d.description || "")}</p>
    <div class="chips">${(d.keywords || []).slice(0, 10).map((k) => `<span class="chip">${esc(k)}</span>`).join("")}</div>
    <div class="stat-row">
      <div class="stat"><div class="v">${fmtN(n)}</div><div class="l">reviews${state.product ? " for this product" : ""}</div></div>
      <div class="stat"><div class="v">${d.avg_rating ? d.avg_rating.toFixed(2) + "★" : "—"}</div><div class="l">avg rating</div></div>
      <div class="stat"><div class="v">${Math.round(((sent.negative || 0) / (n || 1)) * 100)}%</div><div class="l">negative</div></div>
      <div class="stat"><div class="v">${d.spikes.length}</div><div class="l">spike weeks</div></div>
      <div class="stat"><div class="v" style="font-size:14px;font-weight:500">${d.top_products.slice(0, 2).map((p) => esc((p.title || p.product).slice(0, 36))).join("<br>") || "—"}</div><div class="l">top products</div></div>
    </div>

    <div class="section">
      <div class="section-head"><h3>Weekly volume</h3>
        <div class="controls">
          <div class="seg" id="trMode"><button data-v="count">Reviews</button><button data-v="share">% of all reviews</button></div>
          <div class="seg" id="trRange"><button data-v="26">6M</button><button data-v="52">1Y</button><button data-v="104">2Y</button><button data-v="0">All</button></div>
          <label class="check small"><input type="checkbox" id="trSmooth"> 4-wk avg</label>
          <select id="trCompare" aria-label="Compare with another theme"><option value="">Compare with…</option>
            ${others.map((t) => `<option value="${t.id}">${esc(t.name)} (${KIND_LABEL[t.kind]})</option>`).join("")}</select>
        </div></div>
      <div class="legend" id="trLegend"></div>
      <div class="chart-box" id="trChart"></div>
      <p class="muted small" style="margin:4px 0 0">● Yellow dots mark spike weeks: at least 2× the trailing 8-week average, very unlikely by chance (Poisson p &lt; 0.001), and a larger share of all reviews. Click a week to read its reviews.</p>
    </div>

    <div class="section">
      <div class="section-head"><h3>Representative quotes</h3><span class="muted small">reviews closest to the theme centre · click to open</span></div>
      <div class="quotes">${d.quotes.map((q) => `<figure class="quote" data-review="${q.review_id}"><p>${esc(q.quote)}</p>
        <footer>${stars(q.rating)} · ${fmtDate(q.reviewed_at)} · ${productName(q)}</footer></figure>`).join("") || `<p class="muted">No quotes for this filter.</p>`}</div>
    </div>

    ${d.related.length ? `<div class="section"><div class="section-head"><h3>Nearby themes</h3><span class="muted small">by centroid similarity (pgvector)</span></div>
      <div class="related">${d.related.map((r) => `<button data-id="${r.id}"><i class="dot ${r.kind}"></i>${esc(r.name)} <span class="muted">${r.similarity}</span></button>`).join("")}</div></div>` : ""}

    <div class="section" id="reviewsSection">
      <div class="section-head"><h3>All matching reviews</h3>
        <div class="controls">
          <input type="search" id="rvQ" placeholder="Search within theme…" value="${esc(state.rv.q)}">
          <select id="rvSent"><option value="">Any sentiment</option><option value="negative">Negative</option><option value="neutral">Neutral</option><option value="positive">Positive</option></select>
          <select id="rvSort"><option value="central">Most typical</option><option value="recent">Newest</option><option value="negative">Most negative</option><option value="relevance">Search relevance</option></select>
        </div></div>
      <div id="rvWeek"></div>
      <div class="reviews" id="rvList"></div>
    </div>`;

  // controls
  const setSeg = (id, val) => document.querySelectorAll(`#${id} button`).forEach((b) => b.classList.toggle("on", b.dataset.v === String(val)));
  setSeg("trMode", state.trend.mode); setSeg("trRange", state.trend.range);
  $("#trSmooth").checked = state.trend.smooth;
  $("#trMode").onclick = (e) => { if (e.target.dataset.v) { state.trend.mode = e.target.dataset.v; setSeg("trMode", state.trend.mode); drawTrend(); } };
  $("#trRange").onclick = (e) => { if (e.target.dataset.v) { state.trend.range = +e.target.dataset.v; setSeg("trRange", state.trend.range); drawTrend(); } };
  $("#trSmooth").onchange = (e) => { state.trend.smooth = e.target.checked; drawTrend(); };
  $("#trCompare").onchange = async (e) => {
    const id = +e.target.value; e.target.value = "";
    if (!id || state.trend.compare.find((c) => c.id === id)) return;
    if (state.trend.compare.length >= 2) state.trend.compare.shift(); // cap at 3 lines total
    const t = state.themes.find((x) => x.id === id);
    const detail = await api(`/api/themes/${id}?${qs({ product: state.product })}`);
    state.trend.compare.push({ id, name: t.name, counts: detail.trend.counts, weeks: detail.trend.weeks, spikes: detail.spikes.map((s) => s.week) });
    drawTrend();
  };
  $("#detail").querySelectorAll(".related button").forEach((b) => b.addEventListener("click", () => selectTheme(+b.dataset.id)));
  $("#detail").querySelectorAll(".quote").forEach((q) => q.addEventListener("click", () => openReview(+q.dataset.review)));
  let t;
  $("#rvQ").oninput = (e) => { clearTimeout(t); t = setTimeout(() => { state.rv.q = e.target.value.trim(); state.rv.offset = 0;
    if (state.rv.q) { state.rv.sort = "relevance"; $("#rvSort").value = "relevance"; } loadReviews(); }, 300); };
  $("#rvSent").onchange = (e) => { state.rv.sentiment = e.target.value; state.rv.offset = 0; loadReviews(); };
  $("#rvSort").value = state.rv.sort;
  $("#rvSort").onchange = (e) => { state.rv.sort = e.target.value; state.rv.offset = 0; loadReviews(); };
  Charts.setWeekClick((w) => { state.rv.week = w; state.rv.offset = 0; state.rv.sort = "recent"; $("#rvSort").value = "recent";
    loadReviews(); $("#reviewsSection").scrollIntoView({ behavior: "smooth", block: "start" }); });
  drawTrend();
  loadReviews();
}

function rolling(arr, k) {
  return arr.map((_, i) => { const s = arr.slice(Math.max(0, i - k + 1), i + 1); return s.reduce((a, b) => a + b, 0) / s.length; });
}

function drawTrend() {
  const d = state.detail; if (!d) return;
  const { weeks, counts, total } = d.trend;
  const n = state.trend.range ? Math.min(state.trend.range, weeks.length) : weeks.length;
  const sl = (a) => a.slice(a.length - n);
  const transform = (vals) => {
    let v = state.trend.mode === "share" ? vals.map((c, i) => (total[i] ? (100 * c) / total[i] : 0)) : vals;
    return sl(state.trend.smooth ? rolling(v, 4) : v);
  };
  const comparing = state.trend.compare.length > 0;
  const series = [{ name: d.name, color: comparing ? SLOT[0] : KIND_COLOR[d.kind], values: transform(counts), spikes: new Set(d.spikes.map((s) => s.week)) }];
  state.trend.compare.forEach((c, k) => {
    const map = Object.fromEntries(c.weeks.map((w, i) => [w, c.counts[i]]));
    series.push({ name: c.name, color: SLOT[k + 1], values: transform(weeks.map((w) => map[w] || 0)), spikes: new Set(c.spikes) });
  });
  const resolved = series.map((s) => ({ ...s, color: s.color.startsWith("var(") ? cssv(s.color.slice(4, -1)) : s.color }));
  const fmt = state.trend.mode === "share" ? (v) => `${(+v).toFixed(v < 10 ? 1 : 0)}%` : (v) => (Number.isInteger(v) ? v : (+v).toFixed(1));
  const w = sl(weeks), tot = sl(total);
  Charts.lineChart($("#trChart"), { weeks: w, series: resolved, yLabel: "weekly reviews", yFormat: fmt,
    tooltipExtra: (i) => `<div class="t-row muted"><span>All reviews that week</span><b>${fmtN(tot[i])}</b></div>` });
  $("#trLegend").innerHTML = resolved.length > 1 ? resolved.map((s, k) => `<span><i class="sw" style="background:${s.color}"></i>${esc(s.name)}${k ? ` <button class="linkish" data-rm="${k - 1}">remove</button>` : ""}</span>`).join("") : "";
  $("#trLegend").querySelectorAll("[data-rm]").forEach((b) => (b.onclick = () => { state.trend.compare.splice(+b.dataset.rm, 1); drawTrend(); }));
}

function reviewHTML(r, { showTheme = false } = {}) {
  const body = r.snippet ? r.snippet : esc(r.body);
  const long = !r.snippet && r.body.length > 420;
  return `<article class="review" id="rv-${r.id}">
    <div class="r-meta">${stars(r.rating)}<span>${fmtDate(r.reviewed_at)}</span><span>${productName(r)}</span>
      <span class="sent">${r.sentiment || ""}</span>${kindBadge(r.review_type)}
      ${showTheme && r.theme_name ? `<button class="linkish" data-theme="${r.theme_id}">Theme: ${esc(r.theme_name)}</button>` : ""}</div>
    ${r.title ? `<div class="r-title">${esc(r.title)}</div>` : ""}
    <div class="r-body ${long ? "clamp" : ""}">${body}${r.snippet ? ` <button class="linkish" data-full="${r.id}">show full review</button>` : ""}</div>
    ${long ? `<button class="linkish" data-expand>show more</button>` : ""}
  </article>`;
}

function wireReviews(root, rows) {
  root.querySelectorAll("[data-expand]").forEach((b) => (b.onclick = () => { b.previousElementSibling.classList.remove("clamp"); b.remove(); }));
  root.querySelectorAll("[data-full]").forEach((b) => (b.onclick = () => {
    const r = rows.find((x) => x.id === +b.dataset.full); b.parentElement.textContent = r.body; }));
  root.querySelectorAll("[data-theme]").forEach((b) => (b.onclick = () => { showTab("themes"); selectTheme(+b.dataset.theme); }));
}

async function loadReviews() {
  const d = state.detail, rv = state.rv, limit = 20;
  const res = await api(`/api/themes/${d.id}/reviews?${qs({ product: state.product, q: rv.q, sentiment: rv.sentiment, sort: rv.sort, week: rv.week, limit, offset: rv.offset })}`);
  $("#rvWeek").innerHTML = rv.week ? `<p class="small">Showing the week of <b>${Charts.fmtWeek(rv.week)}</b> · <button class="linkish" id="clearWeek">show all weeks</button></p>` : "";
  if (rv.week) $("#clearWeek").onclick = () => { state.rv.week = ""; state.rv.offset = 0; loadReviews(); };
  const list = $("#rvList");
  list.innerHTML = res.reviews.map((r) => reviewHTML(r)).join("") +
    `<div class="pager"><span class="muted small">${res.total ? `${rv.offset + 1}–${rv.offset + res.reviews.length} of ${fmtN(res.total)}` : "No reviews match."}</span>
     <span><button class="btn" id="pgPrev" ${rv.offset ? "" : "disabled"}>Previous</button> <button class="btn" id="pgNext" ${rv.offset + limit < res.total ? "" : "disabled"}>Next</button></span></div>`;
  wireReviews(list, res.reviews);
  $("#pgPrev").onclick = () => { state.rv.offset = Math.max(0, rv.offset - limit); loadReviews(); };
  $("#pgNext").onclick = () => { state.rv.offset += limit; loadReviews(); };
}

async function openReview(id) {
  // bring a quoted review into the list: search it by id via central order is unreliable, so fetch & prepend
  const r = await api(`/api/reviews/${id}`);
  const list = $("#rvList");
  list.insertAdjacentHTML("afterbegin", reviewHTML(r));
  const node = $(`#rv-${id}`, list);
  wireReviews(node, [r]);
  node.classList.add("flash");
  node.scrollIntoView({ behavior: "smooth", block: "center" });
}

/* ---------------- search tab ---------------- */
async function runSearch() {
  const s = state.search, limit = 25;
  const res = await api(`/api/search?${qs({ q: s.q, product: state.product, kind: s.kind, sentiment: s.sentiment, limit, offset: s.offset })}`);
  $("#searchTab").classList.remove("hidden");
  showTab("search");
  const wrap = $("#tab-search");
  wrap.innerHTML = `<div class="search-grid">
    <div class="panel"><h3>Search: ${esc(s.q)}</h3><p class="muted small">${fmtN(res.total)} matching reviews (Postgres full-text search)</p>
      <h3 style="margin-top:12px">Matches by theme</h3><div class="by-theme">${res.by_theme.map((t) => `<button data-theme="${t.id}"><span><i class="dot ${t.kind}"></i> ${esc(t.name)}</span><span class="muted">${fmtN(t.n)}</span></button>`).join("") || `<p class="muted small">None of the matches belong to a theme.</p>`}</div></div>
    <div class="panel"><div class="section-head"><h3>Reviews</h3><div class="controls">
      <select id="sKind"><option value="">Any type</option><option value="complaint">Complaints</option><option value="praise">Praise</option><option value="request">Requests</option></select>
      <select id="sSent"><option value="">Any sentiment</option><option value="negative">Negative</option><option value="neutral">Neutral</option><option value="positive">Positive</option></select></div></div>
      <div class="reviews">${res.reviews.map((r) => reviewHTML(r, { showTheme: true })).join("")}</div>
      <div class="pager"><span class="muted small">${res.total ? `${s.offset + 1}–${s.offset + res.reviews.length} of ${fmtN(res.total)}` : "No matches. Try fewer words, or use quotes for phrases and - to exclude."}</span>
      <span><button class="btn" id="sPrev" ${s.offset ? "" : "disabled"}>Previous</button> <button class="btn" id="sNext" ${s.offset + limit < res.total ? "" : "disabled"}>Next</button></span></div></div></div>`;
  $("#sKind").value = s.kind; $("#sSent").value = s.sentiment;
  $("#sKind").onchange = (e) => { s.kind = e.target.value; s.offset = 0; runSearch(); };
  $("#sSent").onchange = (e) => { s.sentiment = e.target.value; s.offset = 0; runSearch(); };
  $("#sPrev").onclick = () => { s.offset = Math.max(0, s.offset - limit); runSearch(); };
  $("#sNext").onclick = () => { s.offset += limit; runSearch(); };
  wireReviews(wrap, res.reviews);
  wrap.querySelectorAll(".by-theme [data-theme]").forEach((b) => (b.onclick = () => { showTab("themes"); selectTheme(+b.dataset.theme); }));
}

/* ---------------- map tab ---------------- */
let mapPts = null;
async function loadMap() {
  mapPts = await api(`/api/map?${qs({ product: state.product })}`);
  const names = Object.fromEntries(state.themes.map((t) => [t.id, t.name]));
  const pts = mapPts.map((p) => ({ ...p, color: p.theme_id ? cssv(`--${p.kind}`) : cssv("--total"), theme: names[p.theme_id] }));
  $("#mapLegend").innerHTML = `<span><i class="sw dot" style="background:var(--complaint)"></i>Complaint</span>
    <span><i class="sw dot" style="background:var(--praise)"></i>Praise</span><span><i class="sw dot" style="background:var(--request)"></i>Request</span>
    <span><i class="sw dot" style="background:var(--total)"></i>No theme</span>
    ${state.selected ? `<span>Highlighting: <b>${esc(names[state.selected] || "")}</b></span>` : ""}`;
  const tip = $("#mapTip");
  Charts.scatter($("#mapCanvas"), pts, {
    highlight: state.selected,
    onHover: (p, x, y) => {
      if (!p) return tip.classList.add("hidden");
      tip.innerHTML = `<div class="t-head">${kindBadge(p.kind)} ${esc(p.theme || "No theme")}</div>${esc(p.text)}${p.text.length >= 140 ? "…" : ""}`;
      tip.classList.remove("hidden");
      tip.style.left = Math.min(x + 12, $("#mapCanvas").clientWidth - 330) + "px"; tip.style.top = y + 12 + "px";
    },
    onClick: (p) => { if (p.theme_id) { showTab("themes"); selectTheme(p.theme_id); } },
  });
}

/* ---------------- tabs, filters, import, jobs ---------------- */
function showTab(name) {
  document.querySelectorAll(".tabs button").forEach((b) => b.classList.toggle("on", b.dataset.tab === name));
  ["themes", "map", "search"].forEach((t) => $(`#tab-${t}`).classList.toggle("hidden", t !== name));
  if (name === "map") loadMap();
}
document.querySelectorAll(".tabs button").forEach((b) => (b.onclick = () => showTab(b.dataset.tab)));

$("#product").onchange = (e) => { state.product = e.target.value; refreshAll(); };
$("#kindFilter").onclick = (e) => {
  const b = e.target.closest("button"); if (!b) return;
  state.kind = b.dataset.kind;
  document.querySelectorAll("#kindFilter button").forEach((x) => x.classList.toggle("on", x === b));
  state.selected = null; loadThemes();
};
$("#sortThemes").onchange = (e) => { state.sort = e.target.value; renderThemes(); };
$("#searchForm").onsubmit = (e) => { e.preventDefault(); const q = $("#searchInput").value.trim(); if (!q) return;
  state.search = { q, offset: 0, kind: "", sentiment: "" }; runSearch(); };

const dlg = $("#importDialog");
$("#openImport").onclick = async () => {
  const ds = await api("/api/datasets");
  $("#dsKey").innerHTML = ds.map((d) => `<option value="${d.key}">${esc(d.label)}</option>`).join("");
  $("#importMsg").textContent = ""; dlg.showModal();
};
async function startJob(promise) {
  try { await promise; $("#importMsg").textContent = "Started. Progress shows in the top bar."; setTimeout(() => dlg.close(), 700); pollJob(); }
  catch (err) { $("#importMsg").textContent = "⚠ " + err.message; }
}
$("#csvForm").onsubmit = (e) => {
  e.preventDefault(); const fd = new FormData(e.target);
  fd.set("recluster", e.target.recluster.checked ? "true" : "false");
  startJob(api("/api/import/csv", { method: "POST", body: fd }));
};
$("#dsForm").onsubmit = (e) => {
  e.preventDefault(); const f = e.target;
  startJob(api("/api/import/dataset", { method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ key: f.key.value, limit: +f.limit.value, recluster: true }) }));
};
$("#rerunForm").onsubmit = (e) => {
  e.preventDefault(); const mcs = +e.target.mcs.value || null;
  startJob(api("/api/pipeline/run", { method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ recluster: true, min_cluster_size: mcs }) }));
};

let polling = false;
async function pollJob() {
  if (polling) return; polling = true;
  const pill = $("#jobPill");
  while (true) {
    const j = await api("/api/jobs/current").catch(() => ({}));
    if (j.state === "running") {
      pill.className = "pill";
      pill.textContent = `${j.kind}: ${j.stage}${j.total > 1 ? ` ${fmtN(j.done)}/${fmtN(j.total)}` : ""} · ${Math.round(j.elapsed)}s`;
      await new Promise((r) => setTimeout(r, 1500));
      continue;
    }
    if (j.state === "done") {
      const imp = j.result?.import;
      pill.className = "pill";
      pill.textContent = imp ? `Imported ${fmtN(imp.inserted)} new · skipped ${fmtN(imp.duplicates_in_file + imp.duplicates_in_db)} duplicates` : `Done in ${Math.round(j.elapsed)}s`;
      setTimeout(() => pill.classList.add("hidden"), 12000);
      await loadProducts(); await refreshAll();
    } else if (j.state === "error") {
      pill.className = "pill err"; pill.textContent = `⚠ ${j.error}`;
    }
    break;
  }
  polling = false;
}

async function refreshAll() {
  await Promise.all([loadOverview(), loadAlerts(), loadThemes()]);
  if (!$("#tab-map").classList.contains("hidden")) loadMap();
}

let resizeT;
addEventListener("resize", () => { clearTimeout(resizeT); resizeT = setTimeout(() => { drawTrend(); if (!$("#tab-map").classList.contains("hidden")) loadMap(); }, 200); });

(async function init() {
  await loadProducts();
  await refreshAll();
  pollJob();
})();
