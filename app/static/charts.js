/* Small dependency-free SVG/canvas charts: sparkline, trend line with crosshair, scatter map. */
const Charts = (() => {
  const NS = "http://www.w3.org/2000/svg";
  const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  const fmtWeek = (w) => new Date(w + "T00:00:00Z").toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric", timeZone: "UTC" });
  const fmtMonth = (w) => new Date(w + "T00:00:00Z").toLocaleDateString(undefined, { month: "short", year: "2-digit", timeZone: "UTC" });

  function el(tag, attrs = {}, parent) {
    const n = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
    if (parent) parent.appendChild(n);
    return n;
  }

  function niceMax(v) {
    if (v <= 0) return 1;
    const p = Math.pow(10, Math.floor(Math.log10(v)));
    for (const m of [1, 2, 2.5, 5, 10]) if (m * p >= v) return m * p;
    return 10 * p;
  }

  /* Sparkline: thin 2px line, spike weeks get a small warning dot. */
  function sparkline(values, color, { width = 340, height = 28, spikeIdx = [] } = {}) {
    if (!values.length) return "";
    const max = Math.max(1, ...values);
    const step = width / Math.max(1, values.length - 1);
    const y = (v) => height - 2 - (v / max) * (height - 6);
    const d = values.map((v, i) => `${i ? "L" : "M"}${(i * step).toFixed(1)},${y(v).toFixed(1)}`).join("");
    const dots = spikeIdx.map((i) =>
      `<circle cx="${(i * step).toFixed(1)}" cy="${y(values[i]).toFixed(1)}" r="3" fill="var(--warning)" stroke="var(--surface)" stroke-width="1.5"/>`).join("");
    return `<svg viewBox="0 0 ${width} ${height}" preserveAspectRatio="none" height="${height}" aria-hidden="true">
      <line x1="0" x2="${width}" y1="${height - 1}" y2="${height - 1}" stroke="var(--grid)" stroke-width="1"/>
      <path d="${d}" fill="none" stroke="${color}" stroke-width="1.5" vector-effect="non-scaling-stroke" stroke-linejoin="round"/>${dots}</svg>`;
  }

  /* Line chart over weeks. series: [{name, color, values, spikes:Set<week>, dashed}] */
  function lineChart(container, { weeks, series, yLabel = "", yFormat = (v) => v, tooltipExtra }) {
    container.innerHTML = "";
    const W = container.clientWidth || 700, H = 240;
    const m = { t: 12, r: 16, b: 26, l: 44 };
    const iw = W - m.l - m.r, ih = H - m.t - m.b;
    const svg = el("svg", { viewBox: `0 0 ${W} ${H}`, height: H, role: "img", "aria-label": yLabel }, container);
    const allVals = series.flatMap((s) => s.values);
    const tickStep = niceMax(Math.max(...allVals, 0) * 1.05 / 4);
    const ymax = tickStep * 4;
    const x = (i) => m.l + (weeks.length <= 1 ? iw / 2 : (i / (weeks.length - 1)) * iw);
    const y = (v) => m.t + ih - (v / ymax) * ih;

    // grid + y ticks
    for (let k = 0; k <= 4; k++) {
      const v = tickStep * k, yy = y(v);
      el("line", { x1: m.l, x2: W - m.r, y1: yy, y2: yy, stroke: k ? css("--grid") : css("--axis"), "stroke-width": 1 }, svg);
      const t = el("text", { x: m.l - 6, y: yy + 4, "text-anchor": "end", "font-size": 11, fill: css("--ink-2"), style: "font-variant-numeric: tabular-nums" }, svg);
      t.textContent = yFormat(v);
    }
    // x ticks: ~6 labels
    const every = Math.max(1, Math.ceil(weeks.length / 6));
    weeks.forEach((w, i) => {
      if (i % every) return;
      const t = el("text", { x: x(i), y: H - 6, "text-anchor": "middle", "font-size": 11, fill: css("--ink-2") }, svg);
      t.textContent = fmtMonth(w);
    });
    // lines
    series.forEach((s) => {
      const d = s.values.map((v, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(v).toFixed(1)}`).join("");
      el("path", { d, fill: "none", stroke: s.color, "stroke-width": 2, "stroke-linejoin": "round",
        "stroke-dasharray": s.dashed ? "4 3" : "none" }, svg);
    });
    // spike markers (status: warning, with ring) – drawn above lines
    series.forEach((s) => {
      if (!s.spikes) return;
      weeks.forEach((w, i) => {
        if (!s.spikes.has(w)) return;
        el("circle", { cx: x(i), cy: y(s.values[i]), r: 5, fill: css("--warning"), stroke: css("--surface"), "stroke-width": 2 }, svg);
      });
    });
    // crosshair + tooltip
    const cross = el("line", { y1: m.t, y2: m.t + ih, stroke: css("--axis"), "stroke-width": 1, visibility: "hidden" }, svg);
    const dots = series.map((s) => el("circle", { r: 4, fill: s.color, stroke: css("--surface"), "stroke-width": 2, visibility: "hidden" }, svg));
    const hit = el("rect", { x: m.l, y: m.t, width: iw, height: ih, fill: "transparent" }, svg);
    const tip = document.getElementById("tooltip");
    hit.addEventListener("mousemove", (ev) => {
      const r = svg.getBoundingClientRect();
      const px = (ev.clientX - r.left) * (W / r.width);
      const i = Math.max(0, Math.min(weeks.length - 1, Math.round(((px - m.l) / iw) * (weeks.length - 1))));
      cross.setAttribute("x1", x(i)); cross.setAttribute("x2", x(i)); cross.setAttribute("visibility", "visible");
      series.forEach((s, k) => { dots[k].setAttribute("cx", x(i)); dots[k].setAttribute("cy", y(s.values[i])); dots[k].setAttribute("visibility", "visible"); });
      const rows = series.map((s) => `<div class="t-row"><span><i class="legend sw" style="background:${s.color}"></i>${esc(s.name)}${s.spikes && s.spikes.has(weeks[i]) ? " <span class='badge spike'>spike</span>" : ""}</span><b>${yFormat(s.values[i])}</b></div>`).join("");
      tip.innerHTML = `<div class="t-head">Week of ${fmtWeek(weeks[i])}</div>${rows}${tooltipExtra ? tooltipExtra(i) : ""}`;
      tip.classList.remove("hidden");
      const tx = ev.clientX + 14 + tip.offsetWidth > innerWidth ? ev.clientX - tip.offsetWidth - 14 : ev.clientX + 14;
      tip.style.left = tx + "px"; tip.style.top = ev.clientY + 12 + "px";
    });
    hit.addEventListener("mouseleave", () => {
      tip.classList.add("hidden"); cross.setAttribute("visibility", "hidden"); dots.forEach((d) => d.setAttribute("visibility", "hidden"));
    });
    if (series.length > 0 && onWeekClick) hit.addEventListener("click", (ev) => {
      const r = svg.getBoundingClientRect();
      const px = (ev.clientX - r.left) * (W / r.width);
      const i = Math.max(0, Math.min(weeks.length - 1, Math.round(((px - m.l) / iw) * (weeks.length - 1))));
      onWeekClick(weeks[i]);
    });
  }
  let onWeekClick = null;

  /* Scatter on canvas (thousands of points). pts: [{x,y,color,...}] */
  function scatter(canvas, pts, { highlight = null, onHover, onClick } = {}) {
    const dpr = devicePixelRatio || 1;
    const W = canvas.clientWidth, H = canvas.clientHeight;
    canvas.width = W * dpr; canvas.height = H * dpr;
    const ctx = canvas.getContext("2d");
    ctx.scale(dpr, dpr);
    const xs = pts.map((p) => p.x), ys = pts.map((p) => p.y);
    // scale to the 1st-99th percentile so a few outliers don't squash the map
    const q = (a, f) => { const s = [...a].sort((m, n) => m - n); return s[Math.floor(f * (s.length - 1))]; };
    const [x0, x1, y0, y1] = [q(xs, 0.01), q(xs, 0.99), q(ys, 0.01), q(ys, 0.99)];
    const pad = 16;
    const sx = (v) => pad + ((v - x0) / (x1 - x0 || 1)) * (W - 2 * pad);
    const sy = (v) => H - pad - ((v - y0) / (y1 - y0 || 1)) * (H - 2 * pad);
    const proj = pts.map((p) => ({ ...p, px: sx(p.x), py: sy(p.y) }));
    const draw = (hoverIdx = -1) => {
      ctx.clearRect(0, 0, W, H);
      for (const p of proj) {
        const dim = highlight != null && p.theme_id !== highlight;
        ctx.globalAlpha = dim ? 0.08 : (highlight != null ? 0.9 : 0.55);
        ctx.fillStyle = p.color;
        ctx.beginPath(); ctx.arc(p.px, p.py, highlight != null && !dim ? 3 : 2.2, 0, 6.283); ctx.fill();
      }
      ctx.globalAlpha = 1;
      if (hoverIdx >= 0) {
        const p = proj[hoverIdx];
        ctx.strokeStyle = css("--ink"); ctx.lineWidth = 2;
        ctx.beginPath(); ctx.arc(p.px, p.py, 6, 0, 6.283); ctx.stroke();
      }
    };
    draw();
    const nearest = (ev) => {
      const r = canvas.getBoundingClientRect();
      const mx = ev.clientX - r.left, my = ev.clientY - r.top;
      let best = -1, bd = 64;
      proj.forEach((p, i) => { const d = (p.px - mx) ** 2 + (p.py - my) ** 2; if (d < bd) { bd = d; best = i; } });
      return { best, mx, my };
    };
    canvas.onmousemove = (ev) => { const { best, mx, my } = nearest(ev); draw(best); onHover && onHover(best >= 0 ? proj[best] : null, mx, my); };
    canvas.onmouseleave = () => { draw(); onHover && onHover(null); };
    canvas.onclick = (ev) => { const { best } = nearest(ev); if (best >= 0 && onClick) onClick(proj[best]); };
  }

  function esc(s) { return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])); }

  return { sparkline, lineChart, scatter, esc, fmtWeek, setWeekClick: (f) => (onWeekClick = f) };
})();
