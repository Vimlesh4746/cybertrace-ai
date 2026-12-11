const $ = (s, r = document) => r.querySelector(s);
let TOKEN = localStorage.getItem("ct_token"), USER = null, CHARTS = [], MAP = null, POLL = null;
const COL = { Low: "#22c55e", Medium: "#f59e0b", High: "#ef4444" };
const PAL = ["#14b8a6", "#2563eb", "#f59e0b", "#8b5cf6", "#ef4444", "#06b6d4", "#84cc16", "#ec4899"];
const fmt = n => n == null ? "—" : Number(n).toLocaleString(undefined, { maximumFractionDigits: 2 });
const pct = n => n == null ? "—" : (n * 100).toFixed(1) + "%";
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const NOTICE = `<div class="notice">Model outputs are statistical <b>risk estimates for aggregate analysis and human review</b>. They are not evidence of criminal activity and must not be used to target individuals, accounts or cardholders.</div>`;

async function api(path, opt = {}) {
  const h = { Authorization: "Bearer " + TOKEN }; let body = opt.body;
  if (body && !(body instanceof FormData)) { h["Content-Type"] = "application/json"; body = JSON.stringify(body); }
  const r = await fetch("/api" + path, { method: opt.method || "GET", headers: h, body });
  if (r.status === 401) { logout(true); throw new Error("Session expired"); }
  if (opt.blob) { if (!r.ok) throw new Error("Download failed"); return r.blob(); }
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(typeof j.detail === "string" ? j.detail : JSON.stringify(j.detail || j));
  return j;
}
const toast = m => alert(m);
async function download(path, name) { const b = await api(path, { blob: true }); const a = document.createElement("a"); a.href = URL.createObjectURL(b); a.download = name; a.click(); }
function chart(id, type, labels, datasets, opt = {}) {
  const c = new Chart($("#" + id), { type, data: { labels, datasets }, options: Object.assign({ responsive: true, maintainAspectRatio: false, plugins: { legend: { display: datasets.length > 1 } } }, opt) }); CHARTS.push(c); return c;
}
const ds = (label, data, i = 0, extra = {}) => Object.assign({ label, data, backgroundColor: PAL[i % 8] + "cc", borderColor: PAL[i % 8], borderWidth: 2, tension: .3, pointRadius: 0 }, extra);
const box = (id, title) => `<div class="card"><h3>${title}</h3><div class="chartbox"><canvas id="${id}"></canvas></div></div>`;
const tag = s => `<span class="tag ${esc(s)}">${esc(s)}</span>`;
function table(cols, rows) { return `<div class="wrap"><table><tr>${cols.map(c => `<th>${c}</th>`).join("")}</tr>${rows.map(r => `<tr>${r.map(c => `<td>${c ?? ""}</td>`).join("")}</tr>`).join("") || `<tr><td colspan="${cols.length}" class="muted">No data</td></tr>`}</table></div>`; }
const can = p => USER && (USER.permissions.includes("*") || USER.permissions.includes(p));

/* ---------------- auth ---------------- */
let regMode = false;
$("#toggle").onclick = e => { e.preventDefault(); regMode = !regMode; $(".reg").classList.toggle("hidden", !regMode); $("#l_btn").textContent = regMode ? "Register" : "Sign in"; $("#toggle").textContent = regMode ? "Back to sign in" : "Create a new organization account"; };
$("#lf").onsubmit = async e => {
  e.preventDefault(); $("#lerr").textContent = "";
  try {
    const r = regMode ? await fetch("/api/auth/register", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ name: $("#r_name").value, email: $("#l_email").value, password: $("#l_pw").value, organization: $("#r_org").value }) })
      : await fetch("/api/auth/login", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ email: $("#l_email").value, password: $("#l_pw").value }) });
    const j = await r.json(); if (!r.ok) throw new Error(typeof j.detail === "string" ? j.detail : "Check your input (password 8+ chars, valid email)");
    TOKEN = j.token; localStorage.setItem("ct_token", TOKEN); start();
  } catch (err) { $("#lerr").textContent = err.message; }
};
async function logout(silent) { try { if (!silent) await api("/auth/logout", { method: "POST" }); } catch (e) { } localStorage.removeItem("ct_token"); TOKEN = null; location.reload(); }
$("#logout").onclick = () => logout();
$("#mclose").onclick = () => $("#modal").classList.add("hidden");
const modal = html => { $("#mbody").innerHTML = html; $("#modal").classList.remove("hidden"); };

/* ---------------- shell ---------------- */
const PAGES = [["overview", "Overview", "view"], ["geo", "Geographic Intelligence", "view"], ["forecast", "Risk Forecasting", "view"], ["tx", "Transaction Analytics", "view"], ["banks", "Bank Analytics", "view"],
["cases", "Incident Management", "view"], ["datasets", "Dataset Management", "upload"], ["lab", "ML Model Laboratory", "view"], ["history", "Prediction History", "view"], ["reports", "Investigation Reports", "view"],
["users", "User Management", "manage_users"], ["audit", "Audit Logs", "audit"], ["settings", "Settings", "view"]];
async function start() {
  try { USER = await api("/auth/me"); } catch (e) { $("#login").classList.remove("hidden"); $("#app").classList.add("hidden"); return; }
  $("#login").classList.add("hidden"); $("#app").classList.remove("hidden");
  $("#who").innerHTML = `<b>${esc(USER.name)}</b><br>${esc(USER.email)}<br><span class="muted">${esc(USER.role)} · ${esc(USER.org)}</span>`;
  $("#nav").innerHTML = PAGES.filter(p => can(p[2])).map((p, i) => `<a data-p="${p[0]}">${i + 1}. ${p[1]}</a>`).join("");
  $("#nav").onclick = e => { if (e.target.dataset.p) location.hash = e.target.dataset.p; };
  $("#notif").onclick = showNotifs; refreshNotifs(); route();
}
window.onhashchange = () => USER && route();
async function refreshNotifs() { try { const n = await api("/notifications"); $("#notif").textContent = n.length; } catch (e) { } }
async function showNotifs() { const n = await api("/notifications"); modal("<h3>Notifications</h3>" + table(["Time", "Type", "Message"], n.map(x => [x.created.slice(0, 19).replace("T", " "), x.kind, esc(x.message)]))); }
async function route() {
  const p = location.hash.slice(1) || "overview"; clearInterval(POLL); CHARTS.forEach(c => c.destroy()); CHARTS = []; if (MAP) { MAP.remove(); MAP = null; }
  const pg = PAGES.find(x => x[0] === p && can(x[2])) || PAGES[0]; document.querySelectorAll("nav a").forEach(a => a.classList.toggle("on", a.dataset.p === pg[0]));
  $("#title").textContent = pg[1]; $("#view").innerHTML = "<p class='muted'>Loading…</p>";
  try { await VIEWS[pg[0]](); } catch (e) { $("#view").innerHTML = `<div class="card err">${esc(e.message)}</div>`; }
  refreshNotifs();
}
const q = o => Object.entries(o).filter(([, v]) => v).map(([k, v]) => `${k}=${encodeURIComponent(v)}`).join("&");
async function filters(onGo, banks = true) {
  const b = banks ? await api("/banks") : [];
  return `<div class="row"><label>From<input type="date" id="f_s"></label><label>To<input type="date" id="f_e"></label>${banks ? `<label>Bank<select id="f_b"><option value="">All</option>${b.map(x => `<option>${esc(x)}</option>`).join("")}</select></label>` : ""}<button class="btn" id="f_go">Apply</button></div>`;
}
const F = () => q({ start: $("#f_s")?.value, end: $("#f_e")?.value, bank: $("#f_b")?.value });

const VIEWS = {
  async overview() {
    $("#view").innerHTML = NOTICE + await filters() + `<div id="ov"></div>`;
    const go = async () => {
      const o = await api("/dashboard/overview?" + F()), k = o.kpi;
      const K = (l, v, sm) => `<div class="card kpi"><div class="l">${l}</div><div class="v ${sm ? "sm" : ""}">${v}</div></div>`;
      $("#ov").innerHTML = `<div class="grid g4">${K("Total historical records", fmt(k.records))}${K("Reported incidents (complaints)", fmt(k.incidents))}${K("Geographic areas analysed", fmt(k.cells))}${K("High-risk areas (next week)", fmt(k.high_risk_areas))}
      ${K("Predictions generated", fmt(k.predictions))}${K("Model accuracy (held-out test)", pct(k.model_accuracy))}${K("Active dataset", esc(k.active_dataset || "none"), 1)}${K("Last model training", k.last_training ? k.last_training.slice(0, 16).replace("T", " ") : "—", 1)}</div>
      ${k.champion ? `<p class="muted">Published model: <b>${esc(k.champion)}</b> · forecast week starting ${o.forecast_week}</p>` : `<div class="notice">No published model yet. Train models in the ML Laboratory and publish one (administrator).</div>`}
      <div class="grid g2">${box("c1", "Monthly reported incidents")}${box("c2", "Hour-wise incident pattern")}${box("c3", "Withdrawal amount distribution")}${box("c4", "Bank-wise incident frequency")}${box("c5", "Incidents by region / location (top 12)")}${box("c6", "Predicted risk categories (next week, all cells)")}</div>
      ${o.historical_vs_predicted ? box("c7", "Historical vs predicted: number of HIGH-risk cells per week (held-out test period)") : ""}`;
      if (!o.monthly) return;
      chart("c1", "line", o.monthly.labels, [ds("Incidents", o.monthly.values, 0, { fill: true })]);
      chart("c2", "bar", [...Array(24).keys()], [ds("Incidents", o.hourly, 1)]);
      chart("c3", "bar", o.amount_dist.labels, [ds("Records", o.amount_dist.values, 2)]);
      chart("c4", "bar", o.banks.labels, [ds("Incidents", o.banks.values, 3)]);
      chart("c5", "bar", o.locations.labels, [ds("Incidents", o.locations.values, 0)], { indexAxis: "y" });
      const rd = o.risk_distribution, ks = ["Low", "Medium", "High"];
      chart("c6", "doughnut", ks, [{ data: ks.map(x => rd[x] || 0), backgroundColor: ks.map(x => COL[x]) }], { plugins: { legend: { display: true } } });
      if (o.historical_vs_predicted) { const s = o.historical_vs_predicted; chart("c7", "line", s.map(x => x.week), [ds("Actual high cells", s.map(x => x.actual_high), 1), ds("Predicted high cells", s.map(x => x.predicted_high), 4, { borderDash: [6, 4] })]); }
    };
    $("#f_go").onclick = go; go();
  },

  async geo() {
    const banks = await api("/banks");
    $("#view").innerHTML = NOTICE + `<div class="row"><label>From<input type="date" id="f_s"></label><label>To<input type="date" id="f_e"></label><label>Bank<select id="f_b"><option value="">All</option>${banks.map(b => `<option>${esc(b)}</option>`).join("")}</select></label>
    <label>Forecast week (any date)<input type="date" id="f_w"></label><button class="btn" id="f_go">Apply</button></div>
    <div class="legend"><span><i style="background:#22c55e"></i>Low (predicted)</span><span><i style="background:#f59e0b"></i>Medium</span><span><i style="background:#ef4444"></i>High</span><span><i style="background:#2563eb"></i>Historical cell (blue circle = incident count)</span></div>
    <div class="mapwrap"><div id="map"></div><div class="card" id="panel"><h3>Cell details</h3><p class="muted">Click a cell or circle on the map. Only aggregated cell data is shown (no individual transaction coordinates).</p></div></div>`;
    MAP = L.map("map").setView([28.9, 77.1], 8);
    L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", { attribution: "© OpenStreetMap" }).addTo(MAP);
    let layers = {}, ctl = null;
    const go = async () => {
      Object.values(layers).forEach(l => MAP.removeLayer(l)); if (ctl) MAP.removeControl(ctl);
      const [cells, risk] = await Promise.all([api("/geo/cells?" + F()), api("/geo/risk-map?" + q({ week: $("#f_w").value }))]);
      const mx = Math.max(1, ...cells.map(c => c.count));
      const hist = L.layerGroup(cells.map(c => L.circleMarker([c.lat, c.lon], { radius: 4 + 14 * Math.sqrt(c.count / mx), color: "#2563eb", fillColor: "#2563eb", fillOpacity: .45, weight: 1 }).on("click", () => cell(c.cell_id)).bindTooltip(`${c.region}: ${c.count} incidents`)));
      const heat = L.heatLayer(cells.map(c => [c.lat, c.lon, c.count / mx]), { radius: 28, blur: 22 });
      const pred = L.layerGroup(risk.cells.map(c => L.rectangle(c.bounds, { color: COL[c.risk], weight: 1, fillColor: COL[c.risk], fillOpacity: c.risk === "Low" ? .12 : c.risk === "Medium" ? .3 : .5 }).on("click", () => cell(c.cell_id)).bindTooltip(`${c.cell_id}: ${c.risk} (P(high)=${(c.probabilities.High * 100).toFixed(0)}%)`)));
      const hi = L.layerGroup(risk.cells.filter(c => c.risk === "High").map(c => L.rectangle(c.bounds, { color: "#b91c1c", weight: 3, fill: false })));
      layers = { hist, heat, pred, hi }; hist.addTo(MAP); pred.addTo(MAP);
      ctl = L.control.layers(null, { "HISTORICAL: incident cells": hist, "HISTORICAL: heatmap": heat, [`PREDICTED: risk grid (week ${risk.week || "n/a"})`]: pred, "PREDICTED: high-risk outlines / cluster boundaries": hi }, { collapsed: false }).addTo(MAP);
      if (cells.length) MAP.fitBounds(L.latLngBounds(cells.map(c => [c.lat, c.lon])).pad(.1));
    };
    async function cell(id) {
      try {
        const c = await api("/geo/cell/" + id), p = c.prediction;
        $("#panel").innerHTML = `<h3>Cell ${c.cell_id}</h3><p><b>${esc(c.region)}</b> · centre ${c.lat.toFixed(3)}, ${c.lon.toFixed(3)}</p>
        <h4>Historical (observed)</h4><p>${fmt(c.incidents)} incidents · ${c.first} → ${c.last}<br>Total ${fmt(c.total_amount)} · avg ${fmt(c.avg_amount)} · median ${fmt(c.median_amount)}<br>Top banks: ${Object.entries(c.top_banks).map(([k, v]) => `${esc(k)} (${v})`).join(", ")}</p>
        ${p ? `<h4>Predicted (model estimate)</h4><p>Week ${p.target_week}: ${tag(p.risk)} confidence ${pct(p.confidence)}<br>L ${pct(p.probabilities.Low)} · M ${pct(p.probabilities.Medium)} · H ${pct(p.probabilities.High)}</p>
        <b>Top influencing features</b>${p.explanation.slice(0, 5).map(e => `<div class="small">${e.feature} = ${fmt(e.value)} <span style="color:${e.contribution > 0 ? "#ef4444" : "#16a34a"}">${e.contribution > 0 ? "+" : ""}${e.contribution.toFixed(3)}</span></div>`).join("")}
        <p class="muted small">Model ${esc(p.model)} · updated ${p.updated.slice(0, 19).replace("T", " ")}<br>Contributions describe model sensitivity, not causation.</p>` : "<p class='muted'>No published model.</p>"}
        ${can("case_edit") ? `<button class="btn small blue" id="mkcase">Open review case</button>` : ""}`;
        const b = $("#mkcase"); if (b) b.onclick = async () => { await api("/cases", { method: "POST", body: { title: "Review cell " + c.cell_id, category: "Geographic hotspot", region: c.region, cell_id: c.cell_id } }); toast("Case created"); };
      } catch (e) { $("#panel").innerHTML = `<p class="muted">${esc(e.message)}</p>`; }
    }
    $("#f_go").onclick = go; go();
  },

  async forecast() {
    const hs = (await api("/geo/hotspots?n=15")).historical;
    $("#view").innerHTML = NOTICE + `<div class="grid g2"><div class="card"><h3>Run prediction (cell + future week)</h3>
    <div class="row"><label>Latitude<input id="p_lat" type="number" step="0.001" placeholder="28.62"></label><label>Longitude<input id="p_lon" type="number" step="0.001" placeholder="77.20"></label></div>
    <div class="row"><label>…or known cell<select id="p_cell"><option value="">— use lat/lon —</option>${hs.map(h => `<option value="${h.cell_id}">${h.cell_id} · ${esc(h.region)} (${h.count})</option>`).join("")}</select></label>
    <label>Target date<input id="p_date" type="date"></label></div><button class="btn" id="p_run" ${can("predict") ? "" : "disabled title='Analyst role required'"}>Run prediction</button>
    <p class="muted small">Features (lags, density, amount statistics, distance to hotspots) are computed on the server from stored history before the target week.</p><div id="p_err" class="err"></div></div><div class="card" id="p_out"><h3>Result</h3><p class="muted">No prediction yet.</p></div></div>`;
    $("#p_run").onclick = async () => {
      $("#p_err").textContent = "";
      try {
        const body = { date: $("#p_date").value }; if ($("#p_cell").value) body.cell_id = $("#p_cell").value; else { body.lat = parseFloat($("#p_lat").value); body.lon = parseFloat($("#p_lon").value); }
        const r = await api("/ml/predict", { method: "POST", body }), P = r.probabilities;
        $("#p_out").innerHTML = `<h3>Result · cell ${r.cell_id}</h3><p style="font-size:20px">${tag(r.risk)} <b>${pct(r.confidence)}</b> probability</p>
        ${["Low", "Medium", "High"].map(k => `<div class="small">${k} ${pct(P[k])}</div><div class="bar"><i style="width:${P[k] * 100}%;background:${COL[k]}"></i></div>`).join("")}
        ${r.warnings.map(w => `<div class="notice">${esc(w)}</div>`).join("")}<h4>Top contributing features</h4>${table(["Feature", "Value", "Contribution", "Meaning"], r.explanation.map(e => [e.feature, fmt(e.value), (e.contribution > 0 ? "+" : "") + e.contribution.toFixed(3), esc(e.meaning)]))}
        <p class="muted small">Model ${esc(r.model)} · week ${r.target_week} · ${r.created.slice(0, 19).replace("T", " ")} UTC · saved as #${r.prediction_id}<br>${esc(r.disclaimer)}</p>`;
      } catch (e) { $("#p_err").textContent = e.message; }
    };
  },

  async tx() {
    $("#view").innerHTML = await filters() + `<div id="tx"></div>`;
    const go = async () => {
      const a = await api("/analytics/transactions?" + F()); if (!a.stats) { $("#tx").innerHTML = "<p class='muted'>No data. Import a dataset first.</p>"; return; }
      CHARTS.forEach(c => c.destroy()); CHARTS = []; const s = a.stats;
      $("#tx").innerHTML = `<div class="card"><h3>Statistical summary</h3>${table(["Count", "Mean", "Median", "Std", "Min", "Max", "P95", "Total"], [[fmt(s.count), fmt(s.mean), fmt(s.median), fmt(s.std), fmt(s.min), fmt(s.max), fmt(s.p95), fmt(s.total)]])}
      <button class="btn small ghost" id="exp" style="margin-top:8px">Export filtered CSV (anonymised, no coordinates)</button></div>
      <div class="grid g2">${box("t1", "Amount distribution")}${box("t2", "Transactions by hour")}${box("t3", "Transactions by weekday (Mon–Sun)")}${box("t4", "Daily frequency")}</div>
      <div class="card"><h3>Anomaly exploration: amounts more than 3 standard deviations above the mean</h3>${table(["Txn ID", "Time", "Amount", "Bank", "Cell", "z"], a.anomalies.map(x => [x.transaction_id, x.ts, fmt(x.amount), x.bank_id, x.cell_id, x.z.toFixed(1)]))}</div>`;
      chart("t1", "bar", a.histogram.labels, [ds("Count", a.histogram.values, 0)]); chart("t2", "bar", [...Array(24).keys()], [ds("Count", a.hourly, 1)]);
      chart("t3", "bar", ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"], [ds("Count", a.weekday, 2)]); chart("t4", "line", a.daily.labels, [ds("Daily", a.daily.values, 3)]);
      $("#exp").onclick = () => download("/analytics/transactions/export?" + F(), "transactions_anonymized.csv");
    };
    $("#f_go").onclick = go; go();
  },

  async banks() {
    const b = await api("/analytics/banks"); if (!b.summary) { $("#view").innerHTML = "<p class='muted'>No data.</p>"; return; }
    $("#view").innerHTML = `<p class="muted">Bank identifiers are anonymised.</p><div class="grid g2">${box("b1", "Incidents per bank")}${box("b2", "Monthly incident trend by bank")}${box("b3", "Incident category breakdown by bank (stacked)")}${box("b4", "Year-over-year comparison")}</div>
    <div class="card"><h3>Bank summary</h3>${table(["Bank", "Incidents", "Total amount", "Avg amount", "Distinct cells"], b.summary.map(r => [r.bank_id, fmt(r.count), fmt(r.total), fmt(r.mean), r.cells]))}</div>`;
    chart("b1", "bar", b.summary.map(r => r.bank_id), [ds("Incidents", b.summary.map(r => r.count), 0)]);
    chart("b2", "line", b.months, Object.keys(b.trend).map((k, i) => ds(k, b.trend[k], i)));
    chart("b3", "bar", b.types.banks, b.types.cols.map((c, i) => ds(c, b.types.data.map(r => r[i]), i)), { scales: { x: { stacked: true }, y: { stacked: true } } });
    const yrs = Object.keys(b.yearly); chart("b4", "bar", b.summary.map(r => r.bank_id), yrs.map((y, i) => ds(y, b.summary.map(r => b.yearly[y][r.bank_id] || 0), i + 1)));
  },

  async cases() {
    const [cs, inc] = await Promise.all([api("/cases"), api("/analytics/incidents")]);
    $("#view").innerHTML = NOTICE + `<div class="grid g2">${inc.by_type ? box("i1", "Incident category breakdown") : ""}${inc.by_region ? box("i2", "Incidents by region") : ""}</div>
    ${can("case_edit") ? `<div class="card"><h3>New review case</h3><div class="row"><label>Title<input id="c_t"></label><label>Category<input id="c_c" value="Geographic hotspot"></label><label>Region<input id="c_r"></label><button class="btn" id="c_add">Create</button></div></div>` : ""}
    <div class="card"><h3>Review workspace (aggregate review — no person, account or transaction is flagged as criminal)</h3>${table(["ID", "Title", "Category", "Region/Cell", "Status", "Notes", "Actions"], cs.map(c => [c.id, esc(c.title), esc(c.category), esc(c.region + " " + c.cell_id), tag(c.status),
      c.notes.map(n => `<div class="small"><b>${esc(n.user)}</b>: ${esc(n.text)}</div>`).join(""), can("case_edit") ? `<select data-cs="${c.id}">${["New", "Under Review", "Reviewed", "Closed"].map(s => `<option ${s === c.status ? "selected" : ""}>${s}</option>`).join("")}</select> <button class="btn small ghost" data-note="${c.id}">Add note</button>` : ""]))}</div>`;
    if (inc.by_type) { chart("i1", "doughnut", Object.keys(inc.by_type), [{ data: Object.values(inc.by_type), backgroundColor: PAL }], { plugins: { legend: { display: true } } }); chart("i2", "bar", Object.keys(inc.by_region), [ds("Incidents", Object.values(inc.by_region), 1)]); }
    const add = $("#c_add"); if (add) add.onclick = async () => { await api("/cases", { method: "POST", body: { title: $("#c_t").value, category: $("#c_c").value, region: $("#c_r").value } }); route(); };
    document.querySelectorAll("[data-cs]").forEach(s => s.onchange = async () => { await api("/cases/" + s.dataset.cs, { method: "PATCH", body: { status: s.value } }); route(); });
    document.querySelectorAll("[data-note]").forEach(b => b.onclick = async () => { const t = prompt("Analyst note"); if (t) { await api(`/cases/${b.dataset.note}/notes`, { method: "POST", body: { text: t } }); route(); } });
  },

  async datasets() {
    const list = await api("/datasets");
    $("#view").innerHTML = `<div class="card"><h3>Upload dataset (CSV / Excel / JSON)</h3><div class="row"><input type="file" id="u_f" accept=".csv,.xlsx,.xls,.json"><button class="btn" id="u_go">Upload &amp; validate</button><button class="btn blue" id="u_demo">Load SYNTHETIC demo dataset</button></div>
    <p class="muted small">Pipeline: upload → column mapping → validation (missing values, duplicates, invalid coordinates/amounts, outliers) → import → grid-cell assignment → model training.</p></div>
    <div class="card"><h3>Datasets &amp; import history</h3>${table(["ID", "Name", "Status", "Rows", "Valid", "Invalid", "Dups", "Created", "Actions"], list.map(d => [d.id, esc(d.name) + (d.synthetic ? " <span class='tag'>SYNTHETIC</span>" : ""), tag(d.status), d.quality?.total, d.quality?.valid, d.quality?.invalid, d.quality?.duplicates, d.created.slice(0, 16).replace("T", " "),
      `<button class="btn small ghost" data-rep="${d.id}">Quality report</button> ${d.status === "validated" ? `<button class="btn small" data-imp="${d.id}">Import</button>` : ""} <button class="btn small red" data-del="${d.id}">Archive</button>`]))}</div>`;
    $("#u_go").onclick = async () => { const f = $("#u_f").files[0]; if (!f) return toast("Choose a file"); const fd = new FormData(); fd.append("file", f); try { await api("/datasets/upload", { method: "POST", body: fd }); route(); } catch (e) { toast(e.message); } };
    $("#u_demo").onclick = async () => { await api("/datasets/load-demo", { method: "POST" }); route(); };
    document.querySelectorAll("[data-imp]").forEach(b => b.onclick = async () => { b.disabled = true; try { await api(`/datasets/${b.dataset.imp}/import`, { method: "POST" }); route(); } catch (e) { toast(e.message); b.disabled = false; } });
    document.querySelectorAll("[data-del]").forEach(b => b.onclick = async () => { if (confirm("Archive dataset and remove its imported records?")) { await api("/datasets/" + b.dataset.del, { method: "DELETE" }); route(); } });
    document.querySelectorAll("[data-rep]").forEach(b => b.onclick = async () => {
      const d = await api("/datasets/" + b.dataset.rep), r = d.quality;
      modal(`<h3>Data-quality report · ${esc(d.name)}</h3>${(r.errors || []).map(e => `<div class="notice">${esc(e)}</div>`).join("")}${(r.warnings || []).map(e => `<div class="notice">${esc(e)}</div>`).join("")}
      ${table(["Total", "Valid", "Invalid", "Duplicates", "Outliers (IQR)", "Date coverage", "Weeks", "Grid cells"], [[r.total, r.valid, r.invalid, r.duplicates, r.outliers_iqr, (r.date_range || []).join(" → "), r.weeks_covered, r.distinct_cells]])}
      <h4>Column mapping</h4>${table(["Logical field", "Source column"], Object.entries(r.mapping || {}).map(([k, v]) => [k, esc(v)]))}<h4>Missing values</h4>${table(["Column", "Missing"], Object.entries(r.missing_values || {}))}
      <p class="small">Target labels available: ${Object.entries(r.labels_available || {}).map(([k, v]) => k + (v ? " ✓" : " ✗")).join(", ")}<br>${esc(r.note || "")}</p><h4>Preview</h4>${d.preview.length ? table(Object.keys(d.preview[0]), d.preview.map(x => Object.values(x).map(esc))) : ""}`);
    });
  },

  async lab() {
    const ms = await api("/ml/models"), run = ms.some(m => m.status === "training");
    $("#view").innerHTML = `<div class="notice">Evaluation is on a chronological held-out TEST period (train 60% → validation 20% → test 20% of weeks). If the dataset is synthetic, metrics say nothing about real-world accuracy.</div>
    <div class="row">${can("train") ? `<button class="btn" id="tr">Train 3 models (async)</button>` : ""}<button class="btn ghost" id="cmp">Compare selected</button>${run ? "<span class='tag training'>training in progress…</span>" : ""}</div>
    <div class="card"><h3>Model registry</h3>${table(["", "ID", "Run", "Model", "Ver", "Status", "Val macro-F1", "Test acc", "Test macro-F1", "", "Actions"], ms.map(m => [`<input type="checkbox" data-cmp="${m.id}">`, m.id, m.run_id, esc(m.name), m.version, tag(m.status) + (m.error ? " " + esc(m.error) : ""), fmt(m.val_f1_macro), pct(m.accuracy), fmt(m.f1_macro),
      (m.is_champion ? "<span class='tag champ'>CHAMPION</span> " : "") + (m.recommended ? "<span class='tag'>recommended</span>" : ""), `<button class="btn small ghost" data-view="${m.id}">Details</button> ${can("publish") && m.status === "trained" && !m.is_champion ? `<button class="btn small" data-pub="${m.id}">Publish</button>` : ""}`]))}</div><div id="detail"></div>`;
    if (run) POLL = setInterval(route, 4000);
    const tr = $("#tr"); if (tr) tr.onclick = async () => { try { await api("/ml/train", { method: "POST", body: {} }); route(); } catch (e) { toast(e.message); } };
    document.querySelectorAll("[data-pub]").forEach(b => b.onclick = async () => { await api(`/ml/models/${b.dataset.pub}/publish`, { method: "POST" }); route(); });
    $("#cmp").onclick = async () => {
      const ids = [...document.querySelectorAll("[data-cmp]:checked")].map(x => +x.dataset.cmp); if (ids.length < 2) return toast("Select 2+ models");
      const r = await api("/ml/compare", { method: "POST", body: { ids } }); const ks = ["accuracy", "precision_macro", "recall_macro", "f1_macro", "roc_auc", "pr_auc", "topk"];
      $("#detail").innerHTML = box("cc", "Model comparison (test)") + table(["Model", ...ks, "Brier"], r.map(x => [esc(x.name), ...ks.map(k => fmt(x[k])), fmt(x.brier)]));
      chart("cc", "bar", ks, r.map((x, i) => ds(x.name, ks.map(k => x[k]), i)));
    };
    document.querySelectorAll("[data-view]").forEach(b => b.onclick = async () => {
      const m = await api("/ml/models/" + b.dataset.view), t = m.metrics?.test; if (!t) return toast("No metrics yet"); const v = m.metrics.val, cm = t.confusion_matrix, L = ["Low", "Medium", "High"];
      CHARTS.forEach(c => c.destroy()); CHARTS = [];
      $("#detail").innerHTML = `<div class="card"><h3>${esc(m.name)} v${m.version}: held-out results</h3>${table(["Split", "Accuracy", "Precision (macro)", "Recall (macro)", "Macro F1", "ROC-AUC (OvR)", "PR-AUC", "Brier", "ECE (High)", "High FPR", "High FNR"],
        [["Validation", v, 0], ["TEST", t, 1]].map(([n, x]) => [n, pct(x.accuracy), fmt(x.precision_macro), fmt(x.recall_macro), fmt(x.f1_macro), fmt(x.roc_auc_ovr), fmt(x.pr_auc_macro), fmt(x.brier), fmt(x.ece_high), fmt(x.high_fpr), fmt(x.high_fnr)]))}
        <p class="small">Top-${t.topk.k} hotspot precision per test week: <b>model ${fmt(t.topk.model_precision)}</b> · persistence baseline (rank by last-4-week average) ${fmt(t.topk.persistence_baseline_precision)} · random ${fmt(t.topk.random_baseline_precision)}.
        Geographic coverage of test incidents by modelled cells: ${pct(m.metrics.test_geographic_coverage)} (${m.metrics.n_cells} cells). Label thresholds from train period: low ≤ ${m.metrics.thresholds.t_low}, medium ≤ ${m.metrics.thresholds.t_high}, high above (incidents per cell-week).<br>
        Class distribution: ${Object.entries(m.metrics.label_distribution).map(([s, d]) => `${s}: ${Object.entries(d).map(([k, n]) => k + " " + n).join("/")}`).join(" · ")}</p></div>
        <div class="grid g2"><div class="card"><h3>Confusion matrix (TEST, rows = actual)</h3>${table(["", ...L.map(l => "pred " + l)], cm.map((r, i) => ["<b>actual " + L[i] + "</b>", ...r]))}
        <h4>Per-class</h4>${table(["Class", "Precision", "Recall", "F1", "Support"], L.map(l => [l, fmt(t.per_class[l].precision), fmt(t.per_class[l].recall), fmt(t.per_class[l].f1), t.per_class[l].support]))}</div>${box("d1", "Feature importance")}</div>${box("d2", "Test period: actual vs predicted HIGH cells per week")}
        <div class="card"><h3>Parameters</h3><pre class="small">${esc(JSON.stringify(m.params, null, 1))}</pre><p class="small muted">Features: ${m.features.join(", ")}. Attribution on the Forecast page uses occlusion (replace a feature with its training mean and observe the probability change); SHAP is not used.</p></div>`;
      chart("d1", "bar", m.metrics.importance.map(i => i.feature), [ds("Importance", m.metrics.importance.map(i => i.importance), 0)], { indexAxis: "y" });
      chart("d2", "line", t.series.map(s => s.week), [ds("Actual", t.series.map(s => s.actual_high), 1), ds("Predicted", t.series.map(s => s.predicted_high), 4, { borderDash: [6, 4] })]);
      $("#detail").scrollIntoView();
    });
  },

  async history() {
    $("#view").innerHTML = `<div class="row"><label>Search cell<input id="h_q"></label><label>Risk<select id="h_r"><option value="">All</option><option>Low</option><option>Medium</option><option>High</option></select></label><button class="btn" id="h_go">Filter</button><button class="btn ghost" id="h_exp">Export CSV</button></div><div id="h"></div>`;
    const go = async () => {
      const p = await api("/predictions?" + q({ q: $("#h_q").value, risk: $("#h_r").value }));
      $("#h").innerHTML = `<div class="card">${table(["ID", "Created", "Cell", "Week", "Risk", "Top probability", "Model ver. ID", "Review"], p.map(x => [x.id, x.created.slice(0, 16).replace("T", " "), x.cell_id, x.target_week, tag(x.risk), pct(x.probability), x.model_version_id,
        can("case_edit") ? `<select data-rv="${x.id}">${["Unreviewed", "Reviewed", "Dismissed"].map(s => `<option ${s === x.review_status ? "selected" : ""}>${s}</option>`).join("")}</select>` : x.review_status]))}</div>`;
      document.querySelectorAll("[data-rv]").forEach(s => s.onchange = () => api("/predictions/" + s.dataset.rv, { method: "PATCH", body: { review_status: s.value } }));
    };
    $("#h_go").onclick = go; $("#h_exp").onclick = () => download("/predictions/export", "predictions.csv"); go();
  },

  async reports() {
    const r = await api("/reports");
    $("#view").innerHTML = `${can("report") ? `<div class="row"><button class="btn" id="g_pdf">Generate PDF report</button><button class="btn blue" id="g_xlsx">Generate Excel report</button></div>` : ""}<div class="card"><h3>Generated reports</h3>${table(["ID", "Type", "File", "Created", "By", ""], r.map(x => [x.id, x.kind, x.filename, x.created.slice(0, 16).replace("T", " "), x.by, `<button class="btn small" data-dl="${x.id}" data-fn="${x.filename}">Download</button>`]))}</div>`;
    for (const k of ["pdf", "xlsx"]) { const b = $("#g_" + k); if (b) b.onclick = async () => { b.disabled = true; try { await api("/reports/generate", { method: "POST", body: { kind: k } }); route(); } catch (e) { toast(e.message); b.disabled = false; } }; }
    document.querySelectorAll("[data-dl]").forEach(b => b.onclick = () => download(`/reports/${b.dataset.dl}/download`, b.dataset.fn));
  },

  async users() {
    const u = await api("/users"), roles = ["org_admin", "data_scientist", "analyst", "viewer"];
    $("#view").innerHTML = `<div class="card"><h3>Add user</h3><div class="row"><label>Name<input id="n_n"></label><label>Email<input id="n_e"></label><label>Password (8+)<input id="n_p" type="password"></label><label>Role<select id="n_r">${roles.map(r => `<option>${r}</option>`).join("")}</select></label><button class="btn" id="n_go">Add</button></div></div>
    <div class="card">${table(["Name", "Email", "Role", "Active"], u.map(x => [esc(x.name), esc(x.email), `<select data-ur="${x.id}">${roles.map(r => `<option ${r === x.role ? "selected" : ""}>${r}</option>`).join("")}</select>`, `<input type="checkbox" data-ua="${x.id}" ${x.active ? "checked" : ""}>`]))}</div>`;
    $("#n_go").onclick = async () => { try { await api("/users", { method: "POST", body: { name: $("#n_n").value, email: $("#n_e").value, password: $("#n_p").value, role: $("#n_r").value } }); route(); } catch (e) { toast(e.message); } };
    document.querySelectorAll("[data-ur]").forEach(s => s.onchange = () => api("/users/" + s.dataset.ur, { method: "PATCH", body: { role: s.value } }));
    document.querySelectorAll("[data-ua]").forEach(s => s.onchange = () => api("/users/" + s.dataset.ua, { method: "PATCH", body: { active: s.checked } }));
  },

  async audit() { const a = await api("/audit"); $("#view").innerHTML = `<div class="card">${table(["Time", "User", "Action", "Detail"], a.map(x => [x.created.slice(0, 19).replace("T", " "), esc(x.email), x.action, esc(x.detail)]))}</div>`; },

  async settings() {
    const h = await api("/health");
    $("#view").innerHTML = NOTICE + `<div class="card"><h3>System</h3><p>Status: ${h.status} · XGBoost: ${h.xgboost} · Grid cell: 0.05° (~5.5 km) · Prediction unit: grid cell + ISO week · API docs: <a href="/docs" target="_blank">/docs</a></p></div>
    <div class="card"><h3>Method &amp; limitations</h3><ul><li>Risk classes (Low/Medium/High) are derived from historical weekly incident counts per grid cell using thresholds computed on the training period only.</li><li>Features use only data from before the target week (verified by an automated leakage test).</li><li>Chronological 60/20/20 split; metrics shown are from the held-out test period.</li><li>Bank-level features are not used by the model (bank analytics are descriptive).</li><li>Synthetic demo data proves the software pipeline only, not real-world predictive accuracy.</li></ul></div>`;
  }
};
start();
