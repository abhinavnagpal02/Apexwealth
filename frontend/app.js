// ApexWealth frontend — plain JS, no build step. Talks to the FastAPI
// backend over fetch(). Auth token is kept in localStorage (this is a
// standalone app the user runs on their own machine, not a hosted preview).

let state = {
  token: localStorage.getItem("apexwealth_token") || null,
  user: JSON.parse(localStorage.getItem("apexwealth_user") || "null"),
  stocks: [],
  sectors: [],
};

let authMode = "login"; // or "register"

// ---------------- API helper ----------------
async function api(path, { method = "GET", body } = {}) {
  const headers = { "Content-Type": "application/json" };
  if (state.token) headers["Authorization"] = "Bearer " + state.token;

  const res = await fetch(API_BASE + path, {
    method,
    headers,
    body: body ? JSON.stringify(body) : undefined,
  });

  let data = null;
  try { data = await res.json(); } catch (_) { /* no body */ }

  if (!res.ok) {
    const detail = data && data.detail ? data.detail : res.statusText;
    // Token expired/invalid (logins last JWT_EXPIRE_MINUTES): send the user
    // back to the login screen instead of leaving every tab silently broken.
    if (res.status === 401 && state.token) {
      logout();
      showMsg("auth-msg", "Your session has expired. Please log in again.");
    }
    throw new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
  }
  return data;
}

// ---------------- Auth ----------------
function showMsg(elId, text, type = "error") {
  const el = document.getElementById(elId);
  el.innerHTML = text ? `<div class="msg ${type}">${text}</div>` : "";
}

function toggleAuthMode() {
  authMode = authMode === "login" ? "register" : "login";
  document.getElementById("auth-title").textContent =
    authMode === "login" ? "Log in to ApexWealth" : "Create an ApexWealth account";
  document.getElementById("auth-submit").textContent =
    authMode === "login" ? "Log In" : "Register";
  // Full name and password confirmation are only collected (and required) when registering.
  const isRegister = authMode === "register";
  for (const rowId of ["auth-fullname-row", "auth-confirm-row"]) {
    document.getElementById(rowId).hidden = !isRegister;
    document.getElementById(rowId).style.display = isRegister ? "flex" : "";
  }
  applyAuthRequired();
  showMsg("auth-msg", "");
  document.getElementById("auth-switch-text").innerHTML =
    authMode === "login"
      ? `Don't have an account? <a id="auth-switch-link">Register</a>`
      : `Already have an account? <a id="auth-switch-link">Log in</a>`;
  document.getElementById("auth-switch-link").addEventListener("click", toggleAuthMode);
}
document.getElementById("auth-switch-link").addEventListener("click", toggleAuthMode);

document.getElementById("auth-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const username = document.getElementById("auth-username").value.trim();
  const password = document.getElementById("auth-password").value;
  const full_name = document.getElementById("auth-fullname").value.trim();

  if (authMode === "register") {
    // Whether username/full name may be blank comes from the database
    // (applyDbRules sets `required`), so only app-level rules are checked here.
    const confirm = document.getElementById("auth-password-confirm").value;
    const problem =
      username && username.length < 3 ? "Username must be at least 3 characters." :
      password.length < 6 ? "Password must be at least 6 characters." :
      password !== confirm ? "Passwords do not match." : null;
    if (problem) {
      showMsg("auth-msg", problem);
      return;
    }
    try {
      await api("/auth/register", {
        method: "POST",
        body: { username: username || null, password, full_name: full_name || null },
      });
      // Registering doesn't log in: send them to a clean login form.
      document.getElementById("auth-form").reset();
      toggleAuthMode();
      showMsg("auth-msg", "Registered successfully. Please log in.", "success");
    } catch (err) {
      showMsg("auth-msg", err.message);
    }
    return;
  }

  try {
    const data = await api("/auth/login", { method: "POST", body: { username, password } });
    state.token = data.access_token;
    state.user = data.user;
    localStorage.setItem("apexwealth_token", state.token);
    localStorage.setItem("apexwealth_user", JSON.stringify(state.user));
    showMsg("auth-msg", "");
    enterApp();
  } catch (err) {
    showMsg("auth-msg", err.message);
  }
});

function logout() {
  state.token = null;
  state.user = null;
  localStorage.removeItem("apexwealth_token");
  localStorage.removeItem("apexwealth_user");
  // Start the next person on a blank login form, not the previous user's entries.
  document.getElementById("auth-form").reset();
  if (authMode === "register") toggleAuthMode();
  showMsg("auth-msg", "");
  document.getElementById("app-shell").style.display = "none";
  document.getElementById("auth-shell").style.display = "block";
}

// ---------------- Tabs ----------------
document.querySelectorAll("nav button").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll("nav button").forEach((b) => b.classList.remove("active"));
    document.querySelectorAll(".tab").forEach((t) => t.classList.remove("active"));
    btn.classList.add("active");
    document.getElementById("tab-" + btn.dataset.tab).classList.add("active");
    refreshTab(btn.dataset.tab);
  });
});

async function refreshTab(tab) {
  refreshUserInfo();
  if (tab === "dashboard") await loadDashboard();
  if (tab === "trade") await loadTrade();
  if (tab === "targets") await loadTargets();
  if (tab === "alerts") await loadAlerts();
  if (tab === "market") await loadMarket();
  if (tab === "pnl") await loadPnl();
}

// ---------------- Dashboard ----------------
async function loadDashboard() {
  const summary = await api("/portfolio/summary");
  const holdings = await api("/portfolio/holdings");

  const stats = document.getElementById("summary-stats");
  stats.innerHTML = `
    <div class="stat"><div class="label">Cash Balance</div><div class="value">$${fmt(summary.cash_balance)}</div></div>
    <div class="stat"><div class="label">Holdings Value</div><div class="value">$${fmt(summary.holdings_value)}</div></div>
    <div class="stat"><div class="label">Total Portfolio Value</div><div class="value">$${fmt(summary.total_value)}</div></div>
  `;

  const bars = document.getElementById("sector-bars");
  const invested = Number(summary.holdings_value) > 0;
  bars.innerHTML = summary.sectors.map((s) => {
    const pct = Number(s.current_percent).toFixed(1);
    const target = s.target_percent != null ? `target ${Number(s.target_percent).toFixed(1)}%` : "no target set";
    const warn = s.out_of_tolerance ? "warn" : "";
    const pill = s.target_percent == null
      ? ""
      : !invested
        ? `<span class="pill">nothing invested yet</span>`
      : s.out_of_tolerance
        ? `<span class="pill warn">drift ${Number(s.drift_percent).toFixed(1)}%</span>`
        : `<span class="pill ok">in tolerance</span>`;
    return `
      <div style="margin-bottom:14px;">
        <div style="display:flex;justify-content:space-between;font-size:14px;">
          <strong>${s.sector_name}</strong>
          <span class="muted">${pct}% &middot; ${target} ${pill}</span>
        </div>
        <div class="bar-track"><div class="bar-fill ${warn}" style="width:${Math.min(pct, 100)}%"></div></div>
      </div>`;
  }).join("");

  document.getElementById("holdings-body").innerHTML = holdings.map((h) => `
    <tr>
      <td>${h.ticker}</td><td>${h.company_name}</td><td>${h.sector_name}</td>
      <td>${h.quantity}</td><td>$${fmt(h.current_price)}</td><td>$${fmt(h.market_value)}</td>
    </tr>`).join("") || `<tr><td colspan="6" class="muted">No holdings yet — place a trade.</td></tr>`;
}

function fmt(n) { return Number(n).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 }); }

// ---------------- Trade ----------------
async function loadTrade() {
  await loadStocksAndSectors();
  const select = document.getElementById("order-stock");
  select.innerHTML = state.stocks.map((s) => `<option value="${s.stock_id}">${s.ticker} — ${s.company_name} ($${fmt(s.current_price)})</option>`).join("");
  updatePriceHint();
  select.onchange = updatePriceHint;

  const orders = await api("/orders");
  document.getElementById("orders-body").innerHTML = orders.map((o) => `
    <tr>
      <td>${new Date(o.created_at).toLocaleString()}</td>
      <td>${o.ticker || o.stock_id}</td>
      <td>${o.order_type}</td>
      <td>${o.quantity}</td>
      <td>$${fmt(o.price_at_trade)}</td>
      <td><span class="pill ${o.status === 'EXECUTED' ? 'ok' : 'warn'}">${o.status}</span></td>
    </tr>`).join("") || `<tr><td colspan="6" class="muted">No orders yet.</td></tr>`;
}

function updatePriceHint() {
  const id = Number(document.getElementById("order-stock").value);
  const stock = state.stocks.find((s) => s.stock_id === id);
  document.getElementById("stock-price-hint").textContent = stock
    ? `Current price: $${fmt(stock.current_price)} · Sector: ${stock.sector_name}`
    : "";
}

document.getElementById("order-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const stock_id = Number(document.getElementById("order-stock").value);
  const order_type = document.getElementById("order-type").value;
  const quantity = Number(document.getElementById("order-qty").value);

  try {
    const preview = await api("/orders/preview", { method: "POST", body: { stock_id, order_type, quantity } });
    if (preview.warning && !(await confirmAllocationWarning(preview, order_type, quantity, stock_id))) {
      showMsg("trade-msg", "Order cancelled.", "error");
      return;
    }

    const order = await api("/orders", { method: "POST", body: { stock_id, order_type, quantity } });
    if (order.status === "REJECTED") {
      showMsg("trade-msg", `Order rejected: ${order.reason}`, "error");
    } else {
      showMsg("trade-msg", `Order executed: ${order.order_type} ${order.quantity} @ $${fmt(order.price_at_trade)}`, "success");
    }
    await Promise.all([loadTrade(), refreshUserInfo()]);
    checkNewAlerts().catch(() => {});
  } catch (err) {
    showMsg("trade-msg", err.message);
  }
});

// Shows the allocation-warning modal; resolves true if the user chooses to
// place the order anyway, false on Cancel / Escape / backdrop click.
function confirmAllocationWarning(p, order_type, quantity, stock_id) {
  const stock = state.stocks.find((s) => s.stock_id === stock_id);
  const pct = (v) => `${Number(v).toFixed(1)}%`;
  const low = Number(p.target_percent) - Number(p.tolerance_percent);
  const high = Number(p.target_percent) + Number(p.tolerance_percent);
  const direction = Number(p.projected_percent) > high ? "above" : "below";

  return showConfirm({
    title: "This trade goes against your target allocation",
    okText: "Place order anyway",
    danger: true,
    body: `
    <p>${order_type === "BUY" ? "Buying" : "Selling"} ${quantity} ${stock ? stock.ticker : ""} shares would put
       <strong>${p.sector_name}</strong> ${direction} your allowed range of
       ${pct(Math.max(low, 0))}–${pct(Math.min(high, 100))}.</p>
    <table>
      <tr><td>Target</td><td>${pct(p.target_percent)} ± ${pct(p.tolerance_percent)}</td></tr>
      <tr><td>Now</td><td>${pct(p.current_percent)}</td></tr>
      <tr><td>After this order</td><td><strong>${pct(p.projected_percent)}</strong></td></tr>
    </table>
    <p>Do you still want to continue?</p>`,
  });
}

// Generic confirm dialog: resolves true on OK, false on Cancel / Escape / backdrop click.
function showConfirm({ title, body, okText, danger = false }) {
  document.getElementById("confirm-title").textContent = title;
  document.getElementById("confirm-body").innerHTML = body;
  const ok = document.getElementById("confirm-ok");
  ok.textContent = okText;
  ok.classList.toggle("danger", danger);

  const modal = document.getElementById("confirm-modal");
  const cancel = document.getElementById("confirm-cancel");
  modal.hidden = false;
  cancel.focus();

  return new Promise((resolve) => {
    const close = (result) => {
      modal.hidden = true;
      ok.onclick = cancel.onclick = modal.onclick = document.onkeydown = null;
      resolve(result);
    };
    ok.onclick = () => close(true);
    cancel.onclick = () => close(false);
    modal.onclick = (e) => { if (e.target === modal) close(false); };
    document.onkeydown = (e) => { if (e.key === "Escape") close(false); };
  });
}

// ---------------- Targets ----------------
async function loadTargets() {
  await loadStocksAndSectors();
  document.getElementById("target-sector").innerHTML =
    state.sectors.map((s) => `<option value="${s.sector_id}">${s.sector_name}</option>`).join("");

  const targets = await api("/targets");
  document.getElementById("targets-body").innerHTML = targets.map((t) => `
    <tr>
      <td>${t.sector_name}</td>
      <td>${Number(t.target_percent).toFixed(2)}%</td>
      <td>${Number(t.tolerance_percent).toFixed(2)}%</td>
      <td><button class="primary danger" onclick="deleteTarget(${t.target_id})">Remove</button></td>
    </tr>`).join("") || `<tr><td colspan="4" class="muted">No targets set yet.</td></tr>`;
}

document.getElementById("target-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const sector_id = Number(document.getElementById("target-sector").value);
  // Blank = null, so the backend falls back to the column's DEFAULT.
  const num = (id) => { const v = document.getElementById(id).value; return v === "" ? null : Number(v); };
  const target_percent = num("target-percent");
  const tolerance_percent = num("target-tolerance");
  try {
    await api("/targets", { method: "POST", body: { sector_id, target_percent, tolerance_percent } });
    showMsg("target-msg", "Target saved.", "success");
    await loadTargets();
    checkNewAlerts().catch(() => {});
  } catch (err) {
    showMsg("target-msg", err.message);
  }
});

async function deleteTarget(id) {
  try {
    await fetch(`${API_BASE}/targets/${id}`, { method: "DELETE", headers: { Authorization: "Bearer " + state.token } });
    await loadTargets();
  } catch (err) {
    showMsg("target-msg", err.message);
  }
}

// ---------------- Alerts ----------------
// ---------------- Market ----------------
const lastSeenPrice = {}; // stock_id -> price at previous render, to flash rows that moved

function trendClass(n) {
  return n > 0 ? "up" : n < 0 ? "down" : "flat";
}

function signedPct(n) {
  return `${n > 0 ? "+" : ""}${n.toFixed(2)}%`;
}

function sparkline(values, cls) {
  const w = 120, h = 32, pad = 2;
  if (values.length < 2) return `<span class="muted">—</span>`;
  const min = Math.min(...values), max = Math.max(...values);
  const range = max - min || 1;
  const pts = values.map((v, i) =>
    `${(pad + (i / (values.length - 1)) * (w - 2 * pad)).toFixed(1)},${(h - pad - ((v - min) / range) * (h - 2 * pad)).toFixed(1)}`
  ).join(" ");
  return `<svg class="spark ${cls}" width="${w}" height="${h}" viewBox="0 0 ${w} ${h}" aria-hidden="true"><polyline points="${pts}"/></svg>`;
}

async function loadMarket() {
  const stocks = await api("/stocks/live");

  document.getElementById("market-body").innerHTML = stocks.map((s) => {
    const price = Number(s.current_price);
    const chg = Number(s.change), chgPct = Number(s.change_percent), winPct = Number(s.window_change_percent);
    const arrow = chg > 0 ? "▲" : chg < 0 ? "▼" : "";
    const seen = lastSeenPrice[s.stock_id];
    const flash = seen !== undefined && seen !== price ? (price > seen ? "flash-up" : "flash-down") : "";
    lastSeenPrice[s.stock_id] = price;
    return `
      <tr class="${flash}">
        <td><strong>${s.ticker}</strong></td>
        <td>${s.company_name}</td>
        <td>${s.sector_name}</td>
        <td class="num"><strong>$${fmt(price)}</strong></td>
        <td class="num ${trendClass(chg)}">${arrow} ${chg >= 0 ? "+" : "-"}$${fmt(Math.abs(chg))} (${signedPct(chgPct)})</td>
        <td class="num ${trendClass(winPct)}">${signedPct(winPct)}</td>
        <td>${sparkline(s.history.map(Number), trendClass(winPct))}</td>
      </tr>`;
  }).join("") || `<tr><td colspan="7" class="muted">No stocks.</td></tr>`;

  const first = stocks.find((s) => s.window_start);
  document.getElementById("market-window-head").textContent = first
    ? `Since ${new Date(first.window_start).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}`
    : "Trend";
  const latest = stocks.map((s) => s.updated_at).filter(Boolean).sort().pop();
  document.getElementById("market-updated").textContent = latest
    ? `Last price move: ${new Date(latest).toLocaleTimeString()} · updates automatically`
    : "";
}

// ---------------- Profit & Loss ----------------
// "+$1,234.56" / "-$12.00", coloured by sign; optional % underneath.
function money(n, pct) {
  const v = Number(n);
  const p = pct == null ? "" : ` <span class="small">(${signedPct(Number(pct))})</span>`;
  return `<span class="${trendClass(v)}">${v > 0 ? "+" : v < 0 ? "-" : ""}$${fmt(Math.abs(v))}${p}</span>`;
}

async function loadPnl() {
  const perf = await api("/portfolio/performance");

  document.getElementById("pnl-stats").innerHTML = `
    <div class="stat"><div class="label">Invested (open positions)</div><div class="value">$${fmt(perf.total_cost_basis)}</div></div>
    <div class="stat"><div class="label">Market Value</div><div class="value">$${fmt(perf.total_market_value)}</div></div>
    <div class="stat"><div class="label">Unrealized P/L</div><div class="value">${money(perf.total_unrealized_pl, perf.total_unrealized_pl_percent)}</div></div>
    <div class="stat"><div class="label">Realized P/L</div><div class="value">${money(perf.total_realized_pl)}</div></div>
    <div class="stat"><div class="label">Total P/L</div><div class="value">${money(perf.total_pl)}</div></div>
  `;

  document.getElementById("pnl-body").innerHTML = perf.stocks.map((s) => `
    <tr>
      <td><strong>${s.ticker}</strong></td>
      <td>${s.company_name}</td>
      <td class="num">${s.quantity === 0 ? `<span class="muted">sold</span>` : s.quantity}</td>
      <td class="num">${s.avg_cost == null ? "—" : "$" + fmt(s.avg_cost)}</td>
      <td class="num">$${fmt(s.current_price)}</td>
      <td class="num">${s.quantity === 0 ? "—" : "$" + fmt(s.cost_basis)}</td>
      <td class="num">${s.quantity === 0 ? "—" : "$" + fmt(s.market_value)}</td>
      <td class="num">${s.quantity === 0 ? "—" : money(s.unrealized_pl, s.unrealized_pl_percent)}</td>
      <td class="num">${money(s.realized_pl)}</td>
      <td class="num"><strong>${money(s.total_pl)}</strong></td>
    </tr>`).join("") || `<tr><td colspan="10" class="muted">No trades yet — buy something on the Trade tab.</td></tr>`;

  document.getElementById("pnl-foot").innerHTML = perf.stocks.length ? `
    <tr>
      <th colspan="5">Total</th>
      <th class="num">$${fmt(perf.total_cost_basis)}</th>
      <th class="num">$${fmt(perf.total_market_value)}</th>
      <th class="num">${money(perf.total_unrealized_pl, perf.total_unrealized_pl_percent)}</th>
      <th class="num">${money(perf.total_realized_pl)}</th>
      <th class="num">${money(perf.total_pl)}</th>
    </tr>` : "";
}

async function loadAlerts() {
  const [alerts, suggestions] = await Promise.all([api("/alerts"), api("/portfolio/rebalance-suggestions")]);
  renderSuggestionCard(suggestions);
  document.getElementById("alerts-body").innerHTML = alerts.map((a) => `
    <tr>
      <td>${new Date(a.triggered_at).toLocaleString()}</td>
      <td>${a.sector_name}</td>
      <td>${Number(a.target_percent).toFixed(2)}%</td>
      <td>${Number(a.current_percent).toFixed(2)}%</td>
      <td><span class="pill warn">${Number(a.drift_percent).toFixed(2)}%</span>${a.seen_at ? "" : ` <span class="pill new">new</span>`}</td>
    </tr>`).join("") || `<tr><td colspan="5" class="muted">No alerts yet — set a target and trade to see rebalancing alerts appear here.</td></tr>`;
}

function renderSuggestionCard(s) {
  const button = document.getElementById("execute-suggestions");
  button.hidden = !s.trades.length;
  document.getElementById("suggest-body").innerHTML = s.trades.length
    ? `${suggestionTable(s.trades)}
       <p class="muted">Trades that bring every sector back to its exact target at current prices. Sells fund the buys, so your cash stays about the same.</p>`
    : `<p class="muted">Your portfolio is on target — no trades needed.</p>`;
}

document.getElementById("execute-suggestions").addEventListener("click", async () => {
  const button = document.getElementById("execute-suggestions");
  let s;
  try {
    s = await api("/portfolio/rebalance-suggestions");
  } catch (err) {
    showMsg("suggest-msg", err.message);
    return;
  }
  if (!s.trades.length) {
    renderSuggestionCard(s);
    return;
  }
  const ok = await showConfirm({
    title: "Execute suggested trades?",
    okText: `Place ${s.trades.length} order${s.trades.length === 1 ? "" : "s"}`,
    body: `
      <p>These orders will be placed now, at market price:</p>
      ${suggestionTable(s.trades)}
      <p class="muted">Prices move every few seconds, so share counts are recalculated the moment you confirm to land exactly on target.</p>`,
  });
  if (!ok) return;

  button.disabled = true;
  try {
    const orders = await api("/portfolio/rebalance", { method: "POST" });
    const executed = orders.filter((o) => o.status === "EXECUTED");
    const summary = orders.map((o) => `${o.order_type} ${o.quantity} ${o.ticker}${o.status === "EXECUTED" ? "" : " (rejected)"}`).join(", ");
    showMsg(
      "suggest-msg",
      orders.length ? `Rebalanced: ${summary}.` : "Already on target — no trades needed.",
      executed.length === orders.length ? "success" : "error"
    );
    await Promise.all([loadAlerts(), refreshUserInfo()]);
  } catch (err) {
    showMsg("suggest-msg", err.message);
  } finally {
    button.disabled = false;
  }
});

// ---------------- New-alert pop-up ----------------
// The backend logs one alert per breach; each pops up here once, until the
// user dismisses it (which marks it seen server-side).
let alertModalIds = [];

async function checkNewAlerts() {
  if (!state.token) return;
  const modal = document.getElementById("alert-modal");
  if (!modal.hidden || !document.getElementById("confirm-modal").hidden) return; // one pop-up at a time

  const unseen = await api("/alerts/unseen");
  if (!unseen.length || !state.token) return;

  let suggestions = null;
  try {
    suggestions = await api("/portfolio/rebalance-suggestions");
  } catch (err) {
    // still show the alert without suggestions
  }
  if (!state.token) return;

  alertModalIds = unseen.map((a) => a.alert_id);
  const pct = (v) => `${Number(v).toFixed(1)}%`;
  document.getElementById("alert-modal-title").textContent =
    unseen.length === 1 ? "Rebalancing alert" : `${unseen.length} rebalancing alerts`;
  document.getElementById("alert-modal-body").innerHTML = `
    <p>Your portfolio has moved away from your target allocation:</p>
    <table>
      <thead><tr><th>Sector</th><th>Now</th><th>Target</th><th>Drift</th></tr></thead>
      <tbody>${unseen.map((a) => `
        <tr>
          <td><strong>${a.sector_name}</strong></td>
          <td>${pct(a.current_percent)}</td>
          <td>${pct(a.target_percent)}</td>
          <td><span class="pill warn">${Number(a.drift_percent) > 0 ? "+" : ""}${pct(a.drift_percent)}</span></td>
        </tr>`).join("")}
      </tbody>
    </table>
    ${renderSuggestions(suggestions)}
    <p class="muted">You won't be alerted again for these sectors until they return within tolerance or you change their targets.</p>`;
  // Offer one-click execution when there's something to rebalance; OK then
  // becomes the secondary action.
  const canExecute = !!(suggestions && suggestions.trades.length);
  const execute = document.getElementById("alert-modal-execute");
  execute.hidden = !canExecute;
  execute.disabled = false;
  document.getElementById("alert-modal-ok").classList.toggle("primary", !canExecute);
  modal.hidden = false;
  (canExecute ? execute : document.getElementById("alert-modal-ok")).focus();
}

// Suggested orders to get back to target, shown inside the alert pop-up.
function suggestionTable(trades) {
  return `
    <table class="suggest">
      <thead><tr><th>Action</th><th>Stock</th><th class="num">Shares</th><th class="num">≈ Value</th></tr></thead>
      <tbody>${trades.map((t) => `
        <tr>
          <td><span class="pill ${t.order_type === "BUY" ? "ok" : "warn"}">${t.order_type}</span></td>
          <td><strong>${t.ticker}</strong> <span class="muted">${t.sector_name}</span></td>
          <td class="num">${t.quantity}</td>
          <td class="num">$${fmt(t.approx_value)}</td>
        </tr>`).join("")}
      </tbody>
    </table>`;
}

function renderSuggestions(s) {
  if (!s || !s.trades.length) return "";
  return `
    <h3 class="modal-sub">Suggested trades to rebalance</h3>
    ${suggestionTable(s.trades)}
    <p class="muted">At current prices. Sells fund the buys, so your cash stays about the same. Click <strong>Execute suggested trades</strong> to place them now.</p>`;
}

async function dismissAlertModal(goToAlerts) {
  document.getElementById("alert-modal").hidden = true;
  const ids = alertModalIds;
  alertModalIds = [];
  try {
    await api("/alerts/seen", { method: "POST", body: { alert_ids: ids } });
  } catch (err) {
    // not marked seen; it'll pop up again on the next poll
  }
  if (goToAlerts) document.querySelector('nav button[data-tab="alerts"]').click();
  else if (document.querySelector("nav button.active").dataset.tab === "alerts") loadAlerts();
}

document.getElementById("alert-modal-ok").addEventListener("click", () => dismissAlertModal(false));
document.getElementById("alert-modal-view").addEventListener("click", () => dismissAlertModal(true));

// Execute the suggested trades straight from the pop-up (share counts are
// recalculated server-side at current prices), then show the result on the
// Alerts tab.
document.getElementById("alert-modal-execute").addEventListener("click", async (e) => {
  e.currentTarget.disabled = true;
  let message, type;
  try {
    const orders = await api("/portfolio/rebalance", { method: "POST" });
    const rejected = orders.filter((o) => o.status !== "EXECUTED").length;
    const summary = orders.map((o) => `${o.order_type} ${o.quantity} ${o.ticker}${o.status === "EXECUTED" ? "" : " (rejected)"}`).join(", ");
    message = orders.length ? `Rebalanced: ${summary}.` : "Already on target — no trades needed.";
    type = rejected ? "error" : "success";
  } catch (err) {
    message = `Couldn't execute the suggested trades: ${err.message}`;
    type = "error";
  }
  await dismissAlertModal(true);
  showMsg("suggest-msg", message, type);
  refreshUserInfo();
});

// ---------------- Shared ----------------
async function loadStocksAndSectors() {
  state.stocks = await api("/stocks");
  state.sectors = await api("/sectors");
}

function renderUserInfo() {
  document.getElementById("user-info").innerHTML =
    `${state.user.username || state.user.full_name || "User #" + state.user.user_id} &middot; $${fmt(state.user.cash_balance)} cash <button onclick="logout()">Log out</button>`;
}

// Cash changes with every trade, so re-fetch it rather than trusting the
// copy saved at login.
async function refreshUserInfo() {
  try {
    state.user = await api("/auth/me");
    localStorage.setItem("apexwealth_user", JSON.stringify(state.user));
    renderUserInfo();
  } catch (err) {
    // keep showing the last known balance
  }
}

function enterApp() {
  document.getElementById("auth-shell").style.display = "none";
  document.getElementById("app-shell").style.display = "block";
  renderUserInfo();
  refreshUserInfo();
  loadDashboard();
  checkNewAlerts().catch(() => {}); // anything that fired while logged out
}

// Prices move on their own (backend market simulator), so keep the read-only
// tabs live. Trade/Targets are skipped so forms aren't reset mid-edit.
const AUTO_REFRESH_MS = 5000;
setInterval(() => {
  if (!state.token || document.hidden) return;
  checkNewAlerts().catch(() => {});
  if (!document.getElementById("confirm-modal").hidden) return;
  const active = document.querySelector("nav button.active");
  const tab = active ? active.dataset.tab : "dashboard";
  if (tab === "dashboard") loadDashboard().catch(() => {});
  if (tab === "alerts") loadAlerts().catch(() => {});
  if (tab === "market") loadMarket().catch(() => {});
  if (tab === "pnl") loadPnl().catch(() => {});
}, AUTO_REFRESH_MS);

// The backend re-runs database/apexwealth_schema.sql whenever it changes,
// which rebuilds every table (users included). Watch /health for that and
// start over from the login screen so the page never shows stale data.
async function checkSchemaVersion() {
  let health;
  try {
    health = await (await fetch(API_BASE + "/health")).json();
  } catch (_) {
    return; // backend down or restarting
  }
  if (health.rules_version && health.rules_version !== state.rulesVersion) loadDbRules();
  if (!health.schema_version) return;
  const seen = localStorage.getItem("apexwealth_schema");
  localStorage.setItem("apexwealth_schema", health.schema_version);
  if (!seen || seen === health.schema_version) return;

  if (state.token) logout();
  showMsg("auth-msg", health.schema_error
    ? `apexwealth_schema.sql changed but couldn't be applied: ${health.schema_error}`
    : "The database was rebuilt from apexwealth_schema.sql, so all accounts were reset. Please register again.",
    health.schema_error ? "error" : "success");
}
setInterval(checkSchemaVersion, 3000);

// ---------------- Database-driven form rules ----------------
// Inputs tagged data-db="Table.column" take required / maxlength / min / max /
// step / default from the live column definition (GET /schema/rules), so a
// NOT NULL, VARCHAR(n), DECIMAL(p,s), DEFAULT or CHECK change in
// apexwealth_schema.sql shows up here without touching this file.
state.dbRules = null;
state.rulesVersion = null;

async function loadDbRules() {
  try {
    const data = await (await fetch(API_BASE + "/schema/rules")).json();
    state.dbRules = data.tables;
    state.rulesVersion = data.version;
    applyDbRules();
  } catch (_) {
    // backend down: keep the limits written in index.html
  }
}

function dbRule(input) {
  if (!state.dbRules || !input.dataset.db) return null;
  const [table, column] = input.dataset.db.toLowerCase().split(".");
  return (state.dbRules[table] || {})[column] || null;
}

function applyDbRules() {
  document.querySelectorAll("[data-db]").forEach((input) => {
    const rule = dbRule(input);
    if (!rule) return;
    if (rule.max_length != null) input.maxLength = rule.max_length;
    else input.removeAttribute("maxlength");
    if (input.type === "number") {
      const step = rule.step ?? "any";
      input.step = step;
      // HTML has no exclusive bounds: "> 0" in steps of 1 becomes min="1".
      const s = typeof step === "number" ? step : 0;
      if (rule.min != null) input.min = rule.min_inclusive ? rule.min : rule.min + s;
      else input.removeAttribute("min");
      if (rule.max != null) input.max = rule.max_inclusive ? rule.max : rule.max - s;
      else input.removeAttribute("max");
      if (rule.default != null) input.defaultValue = Number(rule.default);
    }
    if (input.id.startsWith("auth-")) return; // see applyAuthRequired
    input.required = rule.required;
    input.placeholder = rule.required ? "" : rule.default != null ? `default ${Number(rule.default)}` : "optional";
  });
  applyAuthRequired();
}

// Login always needs a username; registering follows the Users table.
function applyAuthRequired() {
  const isRegister = authMode === "register";
  const username = document.getElementById("auth-username");
  const fullname = document.getElementById("auth-fullname");
  const usernameRule = dbRule(username);
  const fullnameRule = dbRule(fullname);
  username.required = !isRegister || !usernameRule || usernameRule.required;
  fullname.required = isRegister && (!fullnameRule || fullnameRule.required);
  document.getElementById("auth-password-confirm").required = isRegister;
  for (const input of [username, fullname]) input.placeholder = input.required ? "" : "optional";
}

// ---------------- Boot ----------------
loadDbRules();
if (state.token && state.user) {
  enterApp();
}
