(() => {
  "use strict";

  const state = {
    data: null,
    settings: null,
    isLiveServer: false,
    activeTab: "overview",
    marketPos: "ALL",
    marketRec: "ALL",
    marketQuery: "",
    alertSev: "ALL",
  };

  const POS_LABEL = { GK: "TW", DEF: "ABW", MID: "MF", FWD: "ST" };
  const STATUS_LABEL = {
    FIT: "Fit",
    QUESTIONABLE: "Fraglich",
    INJURED: "Verletzt",
    SUSPENDED: "Gesperrt",
  };

  function eur(value) {
    if (value === null || value === undefined || Number.isNaN(Number(value))) return "—";
    return new Intl.NumberFormat("de-DE", {
      style: "currency",
      currency: "EUR",
      maximumFractionDigits: 0,
    }).format(Number(value));
  }

  function eurCompact(value) {
    const n = Number(value || 0);
    const abs = Math.abs(n);
    const sign = n < 0 ? "-" : "";
    if (abs >= 1_000_000) return `${sign}${(abs / 1_000_000).toFixed(2).replace(".", ",")} Mio €`;
    if (abs >= 1_000) return `${sign}${Math.round(abs / 1_000)} T€`;
    return `${sign}${Math.round(abs)} €`;
  }

  function signedCompact(value) {
    const n = Number(value || 0);
    return `${n > 0 ? "+" : ""}${eurCompact(n)}`;
  }

  function esc(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function fmtTime(iso) {
    if (!iso) return "—";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return iso;
    return d.toLocaleString("de-DE", {
      day: "2-digit",
      month: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
    });
  }

  function toast(message, isError = false) {
    const box = document.getElementById("toast-container");
    const el = document.createElement("div");
    el.className = `toast${isError ? " toast-error" : ""}`;
    el.textContent = message;
    box.appendChild(el);
    setTimeout(() => {
      el.remove();
    }, 4500);
  }

  async function apiFetch(url, options = {}) {
    const resp = await fetch(url, {
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      ...options,
    });
    const text = await resp.text();
    let json = {};
    try {
      json = text ? JSON.parse(text) : {};
    } catch {
      throw new Error(`Ungültige Serverantwort (${resp.status})`);
    }
    if (!resp.ok) {
      throw new Error(json.error || `HTTP ${resp.status}`);
    }
    return json;
  }

  async function loadInitialState() {
    try {
      const liveData = await apiFetch("/api/state");
      state.data = liveData;
      state.isLiveServer = true;
      try {
        state.settings = await apiFetch("/api/settings");
      } catch {
        state.settings = null;
      }
    } catch {
      // Static preview mode (e.g. opened via preview site without Python backend)
      state.isLiveServer = false;
      const resp = await fetch("./web/demo-data.json");
      if (!resp.ok) throw new Error("Konnte Demo-Daten nicht laden.");
      const demo = await resp.json();
      const now = new Date();
      demo.meta.last_run_at = now.toISOString();
      demo.meta.next_run_at = new Date(now.getTime() + 15 * 60_000).toISOString();
      state.data = demo;
      state.settings = {
        mode: "demo",
        poll_interval_minutes: 15,
        kickbase_email: "",
        has_kickbase_password: false,
        kickbase_league_id: demo.league.league_id,
        kickbase_league_name: demo.league.league_name,
        starting_budget: demo.league.starting_budget,
        points_reward_per_point: demo.league.points_reward_per_point,
        max_debt_ratio: demo.league.max_debt_ratio,
        telegram_enabled: false,
        has_telegram_bot_token: false,
        telegram_chat_id: "",
        telegram_dry_run: false,
      };
    }
    renderAll();
    populateSettingsForm();
  }

  function setTab(tabId) {
    state.activeTab = tabId;
    document.querySelectorAll(".nav-item").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.tab === tabId);
    });
    document.querySelectorAll(".tab-panel").forEach((panel) => {
      panel.classList.toggle("active", panel.id === `tab-${tabId}`);
    });
  }

  function renderAll() {
    const d = state.data;
    if (!d) return;

    // Header & sidebar
    document.getElementById("league-name").textContent = d.league.league_name;
    document.getElementById("meta-last-run").textContent = `Letzter Lauf: ${fmtTime(d.meta.last_run_at)}`;
    document.getElementById("meta-next-run").textContent = `Nächster Check: ${fmtTime(d.meta.next_run_at)}`;

    const modeMap = {
      demo: state.isLiveServer ? "DEMO" : "VORSCHAU",
      kickbase_v4: "KICKBASE v4",
      json_snapshot: "JSON",
      http_snapshot: "HTTP",
    };
    document.getElementById("sidebar-mode").textContent = modeMap[d.meta.mode] || d.meta.mode;
    document.getElementById("sidebar-interval").textContent = `${d.meta.poll_interval_minutes} Min`;

    const tgEl = document.getElementById("sidebar-telegram");
    if (d.meta.telegram_enabled) {
      tgEl.textContent = d.meta.telegram_dry_run ? "Dry-Run" : "Aktiv";
      tgEl.className = `pill ${d.meta.telegram_dry_run ? "pill-amber" : "pill-emerald"}`;
    } else {
      tgEl.textContent = "Aus";
      tgEl.className = "pill";
    }

    document.getElementById("nav-market-count").textContent = String(d.kpis.buy_targets_count);
    document.getElementById("nav-alerts-count").textContent = String(d.kpis.alerts_count);

    document.getElementById("preview-banner").hidden = state.isLiveServer;
    const errBanner = document.getElementById("error-banner");
    if (d.meta.last_error) {
      errBanner.textContent = `Fehler beim letzten Abruf: ${d.meta.last_error}`;
      errBanner.hidden = false;
    } else {
      errBanner.hidden = true;
    }

    renderKPIs(d);
    renderOverview(d);
    renderMarket(d);
    renderSquad(d);
    renderRivals(d);
    renderAlerts(d);
    updateCountdown();
  }

  function renderKPIs(d) {
    const k = d.kpis;
    const cashCls = k.self_cash_mid < 0 ? "text-rose" : "text-emerald";
    const gainSign = k.points_gain >= 0 ? "+" : "";
    document.getElementById("kpi-grid").innerHTML = `
      <div class="kpi-card">
        <div class="kpi-label">Eigenes Budget</div>
        <div class="kpi-value ${cashCls}">${eurCompact(k.self_cash_mid)}</div>
        <div class="kpi-sub mono">Max. Gebot (inkl. Dispo): ${eurCompact(k.self_max_bid_budget)}</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">Startelf-Projektion (${esc(k.formation)})</div>
        <div class="kpi-value">${k.projected_points.toFixed(1)} <span class="text-emerald" style="font-size:0.95rem">(${gainSign}${k.points_gain.toFixed(1)})</span></div>
        <div class="kpi-sub">Basis aktuell: ${k.baseline_points.toFixed(1)} xPts</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">Kaufziele am Markt</div>
        <div class="kpi-value">${k.buy_targets_count} <span class="muted" style="font-size:0.95rem">/ ${k.market_listings_count}</span></div>
        <div class="kpi-sub">Mit positivem Gebots-Signal</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">Aktive Alerts</div>
        <div class="kpi-value">${k.alerts_count}</div>
        <div class="kpi-sub">${k.urgent_alerts_count > 0 ? `<span class="text-rose">${k.urgent_alerts_count} Urgent-Deadline(s)</span>` : "Keine kritischen Warnungen"}</div>
      </div>
    `;
  }

  function alertCardHTML(a) {
    const sevClass =
      a.severity === "URGENT"
        ? "pill-rose"
        : a.severity === "OPPORTUNITY"
        ? "pill-emerald"
        : "pill-sky";
    return `
      <article class="alert-item sev-${esc(a.severity)}">
        <div class="alert-head">
          <div class="alert-title">${esc(a.title)}</div>
          <span class="pill ${sevClass}">${esc(a.severity)}</span>
        </div>
        <div class="alert-body">${esc(a.body)}</div>
        <div class="alert-foot">
          <span>${esc(a.kind)} · ${fmtTime(a.created_at)}</span>
          ${a.recommended_bid ? `<strong class="mono text-emerald">Empfohlen: ${eur(a.recommended_bid)}</strong>` : ""}
        </div>
      </article>
    `;
  }

  function renderOverview(d) {
    const alertsBox = document.getElementById("overview-alerts");
    const topAlerts = (d.alerts || []).slice(0, 4);
    alertsBox.innerHTML = topAlerts.length
      ? topAlerts.map(alertCardHTML).join("")
      : `<div class="empty-state">Aktuell keine offenen Alerts.</div>`;

    const marketBox = document.getElementById("overview-market");
    const topMarket = (d.market || []).slice(0, 4);
    marketBox.innerHTML = topMarket.length
      ? topMarket
          .map(
            (m) => `
          <div class="tx-row ${m.should_bid ? "tx-buy" : ""}">
            <div>
              <div>
                <span class="pos-badge pos-${esc(m.position)}">${POS_LABEL[m.position] || m.position}</span>
                <strong>${esc(m.full_name)}</strong>
                <span class="muted">(${esc(m.team_name)})</span>
              </div>
              <div class="muted" style="margin-top:3px">
                MV ${eurCompact(m.market_value)} · Score ${m.total_score} · ${
                  m.hours_until_expiry !== null ? `${m.hours_until_expiry}h Restzeit` : ""
                }
              </div>
            </div>
            <div style="text-align:right">
              <div class="mono ${m.should_bid ? "text-emerald" : "muted"}" style="font-weight:700">
                ${m.should_bid ? eurCompact(m.recommended_bid_safe) : "SKIP"}
              </div>
              <div class="muted">${m.should_bid ? `Win ${Math.round(m.win_probability_at_safe)}%` : esc(m.recommendation)}</div>
            </div>
          </div>
        `
          )
          .join("")
      : `<div class="empty-state">Keine aktiven Markt-Listings.</div>`;

    document.getElementById("overview-plan").innerHTML = renderTransferPlanHTML(d.transfer_plan);
  }

  function renderTransferPlanHTML(plan) {
    if (!plan) {
      return `<div class="empty-state">Noch kein eigener Kader für die Transfer-Optimierung vorhanden.</div>`;
    }
    const buysHtml = plan.buys.length
      ? plan.buys
          .map(
            (b) => `
        <div class="tx-row tx-buy">
          <div>
            <span class="pos-badge pos-${esc(b.position)}">${POS_LABEL[b.position] || b.position}</span>
            <strong>${esc(b.player_name)}</strong>
            <div class="muted">${b.expected_points.toFixed(1)} xPts</div>
          </div>
          <div class="mono text-emerald" style="font-weight:700">-${eurCompact(b.expected_price)}</div>
        </div>`
          )
          .join("")
      : `<div class="empty-state">Keine Zukäufe nötig.</div>`;

    const sellsHtml = plan.sells.length
      ? plan.sells
          .map(
            (s) => `
        <div class="tx-row tx-sell">
          <div>
            <span class="pos-badge pos-${esc(s.position)}">${POS_LABEL[s.position] || s.position}</span>
            <strong>${esc(s.player_name)}</strong>
            <div class="muted">${s.expected_points.toFixed(1)} xPts</div>
          </div>
          <div class="mono text-rose" style="font-weight:700">+${eurCompact(s.expected_price)}</div>
        </div>`
          )
          .join("")
      : `<div class="empty-state">Keine Verkäufe erforderlich.</div>`;

    return `
      <div class="plan-summary-bar">
        <div class="plan-stat">
          <div class="metric-label">Formation</div>
          <div class="metric-val">${esc(plan.formation)}</div>
        </div>
        <div class="plan-stat">
          <div class="metric-label">Punkte-Gewinn</div>
          <div class="metric-val text-emerald">${plan.points_gain >= 0 ? "+" : ""}${plan.points_gain.toFixed(1)} xPts</div>
        </div>
        <div class="plan-stat">
          <div class="metric-label">Cash nach Transfers</div>
          <div class="metric-val ${plan.projected_cash_after < 0 ? "text-rose" : "text-emerald"}">${eurCompact(plan.projected_cash_after)}</div>
        </div>
      </div>
      <div class="plan-actions-grid">
        <div>
          <div class="bench-title text-emerald">+ Empfohlene Käufe (${plan.buys.length})</div>
          <div class="stack-list">${buysHtml}</div>
        </div>
        <div>
          <div class="bench-title text-rose">- Empfohlene Verkäufe (${plan.sells.length})</div>
          <div class="stack-list">${sellsHtml}</div>
        </div>
      </div>
    `;
  }

  function renderMarket(d) {
    const list = document.getElementById("market-list");
    const q = state.marketQuery.trim().toLowerCase();
    const filtered = (d.market || []).filter((m) => {
      if (state.marketPos !== "ALL" && m.position !== state.marketPos) return false;
      if (state.marketRec === "BID" && !m.should_bid) return false;
      if (
        state.marketRec !== "ALL" &&
        state.marketRec !== "BID" &&
        m.recommendation !== state.marketRec
      ) {
        return false;
      }
      if (q && !`${m.full_name} ${m.team_name}`.toLowerCase().includes(q)) return false;
      return true;
    });

    if (!filtered.length) {
      list.innerHTML = `<div class="card empty-state">Keine Marktspieler für den aktuellen Filter gefunden.</div>`;
      return;
    }

    list.innerHTML = filtered
      .map((m) => {
        const recPill =
          m.recommendation === "STRONG_BUY"
            ? "pill-emerald"
            : m.recommendation === "BUY"
            ? "pill-sky"
            : m.recommendation === "AVOID"
            ? "pill-rose"
            : "pill-amber";
        const statusPill =
          m.status === "FIT"
            ? "pill-emerald"
            : m.status === "QUESTIONABLE"
            ? "pill-amber"
            : "pill-rose";
        const trendCls = m.market_value_trend >= 0 ? "text-emerald" : "text-rose";
        const minSim = Math.max(m.asking_price, m.market_value);
        const maxSim = Math.max(
          Math.round(m.recommended_bid_aggressive * 1.15),
          minSim + 5_000_000
        );
        const defaultSim = m.recommended_bid_safe;

        const rivalsRows = (m.rivals || [])
          .map(
            (r) => `
          <tr>
            <td>${esc(r.manager_name)}</td>
            <td class="num">${eurCompact(r.max_bid_capacity_high)}</td>
            <td class="num">${r.position_need_multiplier.toFixed(2)}x</td>
            <td class="num">${eurCompact(r.estimated_bid_mid)}</td>
            <td class="num">${eurCompact(r.estimated_bid_high)}</td>
          </tr>`
          )
          .join("");

        return `
        <article class="market-card ${m.should_bid ? "is-bid" : ""}" data-pid="${esc(m.player_id)}">
          <div class="player-head">
            <div>
              <div class="player-name">${esc(m.full_name)}</div>
              <div class="player-meta">
                <span class="pos-badge pos-${esc(m.position)}">${POS_LABEL[m.position] || m.position}</span>
                <span class="pill">${esc(m.team_name)}</span>
                <span class="pill ${statusPill}">${STATUS_LABEL[m.status] || m.status}</span>
                ${
                  m.hours_until_expiry !== null
                    ? `<span class="pill ${m.hours_until_expiry <= 6 ? "pill-rose" : ""}">⏱ ${m.hours_until_expiry}h</span>`
                    : ""
                }
              </div>
            </div>
            <span class="pill ${recPill}">${esc(m.recommendation)}</span>
          </div>

          <div class="metrics-strip">
            <div class="metric-cell">
              <span class="metric-label">Marktwert</span>
              <span class="metric-val">${eurCompact(m.market_value)}</span>
              <span class="mono ${trendCls}" style="font-size:0.72rem">${signedCompact(m.market_value_trend)}</span>
            </div>
            <div class="metric-cell">
              <span class="metric-label">Fair Value</span>
              <span class="metric-val">${eurCompact(m.fair_value_eur)}</span>
            </div>
            <div class="metric-cell">
              <span class="metric-label">xPts / Ø</span>
              <span class="metric-val">${m.expected_points.toFixed(1)} <span class="muted">/ ${m.avg_points.toFixed(0)}</span></span>
            </div>
            <div class="metric-cell">
              <span class="metric-label">Score</span>
              <span class="metric-val ${m.total_score >= 0 ? "text-emerald" : "text-rose"}">${m.total_score.toFixed(1)}</span>
            </div>
          </div>

          <div class="bid-box">
            <div class="bid-pill">
              <div class="metric-label">Safe Bid (${m.should_bid ? "Empfohlen" : "Referenz"})</div>
              <div class="metric-val text-emerald">${eur(m.recommended_bid_safe)}</div>
            </div>
            <div class="bid-pill aggr">
              <div class="metric-label">Aggressive Bid</div>
              <div class="metric-val text-amber">${eur(m.recommended_bid_aggressive)}</div>
            </div>
          </div>

          <div class="prob-bar-wrap">
            <span class="muted">Win-Chance bei Safe Bid</span>
            <div class="prob-bar"><div class="prob-fill" style="width:${Math.min(100, Math.max(0, m.win_probability_at_safe))}%"></div></div>
            <strong class="mono">${Math.round(m.win_probability_at_safe)}%</strong>
          </div>

          <div class="muted">${esc(m.reasoning)}</div>

          <div class="sim-box">
            <div class="sim-head">
              <span>Interaktiver Gebots-Check</span>
              <strong class="mono text-emerald sim-current-bid">${eur(defaultSim)}</strong>
            </div>
            <input
              type="range"
              class="sim-range"
              min="${minSim}"
              max="${maxSim}"
              step="50000"
              value="${defaultSim}"
              data-pid="${esc(m.player_id)}"
            />
            <div class="sim-feedback">${computeSimFeedback(m, defaultSim, d.kpis.self_max_bid_budget)}</div>
          </div>

          <details class="rival-details">
            <summary>Konkurrenz-Simulation (${(m.rivals || []).length} Gegner anzeigen)</summary>
            <div class="table-wrap" style="margin-top:8px">
              <table class="data-table">
                <thead>
                  <tr>
                    <th>Manager</th>
                    <th class="num">Max. Budget</th>
                    <th class="num">Bedarf</th>
                    <th class="num">Gebot Mid</th>
                    <th class="num">Gebot High</th>
                  </tr>
                </thead>
                <tbody>
                  ${rivalsRows || '<tr><td colspan="5" class="muted">Keine konkurrierenden Manager</td></tr>'}
                </tbody>
              </table>
            </div>
          </details>
        </article>`;
      })
      .join("");

    // Bind live bid sliders
    list.querySelectorAll(".sim-range").forEach((slider) => {
      slider.addEventListener("input", (e) => {
        const pid = e.target.dataset.pid;
        const val = Number(e.target.value);
        const card = e.target.closest(".market-card");
        const item = (state.data.market || []).find((x) => x.player_id === pid);
        if (!item || !card) return;
        card.querySelector(".sim-current-bid").textContent = eur(val);
        card.querySelector(".sim-feedback").innerHTML = computeSimFeedback(
          item,
          val,
          state.data.kpis.self_max_bid_budget
        );
      });
    });
  }

  function computeSimFeedback(item, bid, selfMaxBudget) {
    const rivals = item.rivals || [];
    const active = rivals.filter((r) => r.can_afford);
    const beatenMid = active.filter((r) => bid > r.estimated_bid_mid).length;
    const beatenHigh = active.filter((r) => bid > r.estimated_bid_high).length;
    const overpayPct = item.market_value > 0 ? ((bid - item.market_value) / item.market_value) * 100 : 0;
    const affordable = bid <= selfMaxBudget;
    return `
      Overpay: <strong>${overpayPct >= 0 ? "+" : ""}${overpayPct.toFixed(1)}%</strong> ·
      Schlägt <strong>${beatenMid}/${active.length}</strong> Gegner (Mid) bzw.
      <strong>${beatenHigh}/${active.length}</strong> (High) ·
      ${affordable ? '<span class="text-emerald">Im Dispo-Limit</span>' : '<span class="text-rose">Über eigenem Limit!</span>'}
    `;
  }

  function renderSquad(d) {
    const plan = d.transfer_plan;
    const pitch = document.getElementById("pitch-board");
    const bench = document.getElementById("bench-list");
    const compPill = document.getElementById("plan-compliance-pill");

    if (plan) {
      document.getElementById("pitch-formation").textContent = plan.formation;
      document.getElementById("pitch-xpts").textContent = `${plan.projected_points.toFixed(1)} xPts`;
      document.getElementById("pitch-subtitle").textContent = `Verbesserung: ${
        plan.points_gain >= 0 ? "+" : ""
      }${plan.points_gain.toFixed(1)} xPts gegenüber aktuellem Kader`;

      compPill.textContent = plan.is_kickoff_compliant ? "Anpfiff-konform (Im Plus)" : "Achtung: Im Minus";
      compPill.className = `pill ${plan.is_kickoff_compliant ? "pill-emerald" : "pill-rose"}`;

      const rowsOrder = ["FWD", "MID", "DEF", "GK"];
      pitch.innerHTML = rowsOrder
        .map((pos) => {
          const players = (plan.starting_xi || []).filter((p) => p.position === pos);
          return `
            <div class="pitch-row">
              ${players
                .map(
                  (p) => `
                <div class="pitch-player ${p.is_new_signing ? "is-new" : ""}">
                  <div class="pitch-player-name">${esc(p.last_name || p.full_name)}</div>
                  <div class="pitch-player-sub">${esc(p.team_name)} · ${eurCompact(p.market_value)}</div>
                  <div class="pitch-player-xpts">
                    ${p.expected_points.toFixed(1)} xPts ${p.is_new_signing ? '<span class="pill pill-emerald" style="padding:1px 5px;font-size:0.62rem">NEU</span>' : ""}
                  </div>
                </div>`
                )
                .join("")}
            </div>`;
        })
        .join("");

      bench.innerHTML = (plan.bench || []).length
        ? plan.bench
            .map(
              (p) => `
          <div class="bench-chip">
            <span class="pos-badge pos-${esc(p.position)}">${POS_LABEL[p.position] || p.position}</span>
            <span>${esc(p.full_name)}</span>
            <span class="muted mono">${p.expected_points.toFixed(1)} xPts</span>
          </div>`
            )
            .join("")
        : `<span class="muted">Keine Reservespieler nach Transfers.</span>`;
    } else {
      document.getElementById("pitch-formation").textContent = "—";
      pitch.innerHTML = `<div class="empty-state">Kein Kader geladen.</div>`;
      bench.innerHTML = "";
    }

    document.getElementById("squad-transfer-plan").innerHTML = renderTransferPlanHTML(plan);

    const squadTable = document.getElementById("own-squad-table");
    const squad = [...(d.own_squad || [])].sort((a, b) => b.expected_points - a.expected_points);
    squadTable.innerHTML = `
      <thead>
        <tr>
          <th>Spieler</th>
          <th>Pos</th>
          <th class="num">Marktwert</th>
          <th class="num">Trend</th>
          <th class="num">xPts</th>
          <th>Status</th>
        </tr>
      </thead>
      <tbody>
        ${
          squad.length
            ? squad
                .map(
                  (p) => `
          <tr>
            <td><strong>${esc(p.full_name)}</strong> <span class="muted">${esc(p.team_name)}</span></td>
            <td><span class="pos-badge pos-${esc(p.position)}">${POS_LABEL[p.position] || p.position}</span></td>
            <td class="num">${eurCompact(p.market_value)}</td>
            <td class="num ${p.market_value_trend >= 0 ? "text-emerald" : "text-rose"}">${signedCompact(p.market_value_trend)}</td>
            <td class="num"><strong>${p.expected_points.toFixed(1)}</strong></td>
            <td><span class="pill ${p.status === "FIT" ? "pill-emerald" : "pill-amber"}">${STATUS_LABEL[p.status] || p.status}</span></td>
          </tr>`
                )
                .join("")
            : `<tr><td colspan="6" class="empty-state">Kein eigener Kader hinterlegt.</td></tr>`
        }
      </tbody>
    `;
  }

  function renderRivals(d) {
    const managers = d.managers || [];
    const list = document.getElementById("rivals-ledger-list");
    const allVals = managers.flatMap((m) => [m.cash_low, m.cash_high, 0]);
    const minCash = Math.min(...allVals, -10_000_000);
    const maxCash = Math.max(...allVals, 30_000_000);
    const span = Math.max(1, maxCash - minCash);

    list.innerHTML = managers
      .map((m) => {
        const leftPct = ((m.cash_low - minCash) / span) * 100;
        const widthPct = Math.max(2, ((m.cash_high - m.cash_low) / span) * 100);
        const midPct = ((m.cash_mid - minCash) / span) * 100;
        return `
        <article class="rival-card ${m.is_self ? "is-self" : ""}">
          <div class="alert-head">
            <div>
              <strong>${esc(m.name)}</strong>
              ${m.is_self ? '<span class="pill pill-sky" style="margin-left:6px">DU</span>' : ""}
            </div>
            <span class="mono ${m.cash_mid < 0 ? "text-rose" : "text-emerald"}" style="font-weight:800">
              ${eurCompact(m.cash_mid)}
            </span>
          </div>

          <div>
            <div class="interval-track">
              <div class="interval-band" style="left:${leftPct}%;width:${widthPct}%"></div>
              <div class="interval-dot" style="left:${midPct}%"></div>
            </div>
            <div class="alert-foot mono">
              <span>Low: ${eurCompact(m.cash_low)}</span>
              <span>Spread: ±${eurCompact(m.uncertainty_spread / 2)}</span>
              <span>High: ${eurCompact(m.cash_high)}</span>
            </div>
          </div>

          <div class="metrics-strip" style="grid-template-columns:repeat(3,minmax(0,1fr))">
            <div class="metric-cell">
              <span class="metric-label">Kaderwert</span>
              <span class="metric-val">${eurCompact(m.squad_value)}</span>
            </div>
            <div class="metric-cell">
              <span class="metric-label">Max. Gebot</span>
              <span class="metric-val text-sky">${eurCompact(m.max_bid_budget)}</span>
            </div>
            <div class="metric-cell">
              <span class="metric-label">Transfers</span>
              <span class="metric-val">${m.transfer_count}</span>
            </div>
          </div>
        </article>`;
      })
      .join("");

    const table = document.getElementById("rivals-profile-table");
    table.innerHTML = `
      <thead>
        <tr>
          <th>Manager</th>
          <th class="num">Stichproben</th>
          <th class="num">Ø Overpay</th>
          <th class="num">Std-Abw.</th>
          <th class="num">Max-Bid-Ratio</th>
          <th class="num">Deadline-Panik</th>
          <th>Positions-Bias</th>
        </tr>
      </thead>
      <tbody>
        ${managers
          .map((m) => {
            const p = m.profile;
            const bias = Object.entries(p.pos_bias || {})
              .map(([k, v]) => `${POS_LABEL[k] || k}: ${v >= 0 ? "+" : ""}${v}%`)
              .join(", ");
            return `
            <tr>
              <td><strong>${esc(m.name)}</strong></td>
              <td class="num">${p.sample_size}</td>
              <td class="num ${p.avg_overpay_pct >= 10 ? "text-amber" : ""}">${p.avg_overpay_pct >= 0 ? "+" : ""}${p.avg_overpay_pct.toFixed(1)}%</td>
              <td class="num">${p.std_overpay_pct.toFixed(1)}%</td>
              <td class="num">${p.max_bid_ratio.toFixed(2)}x</td>
              <td class="num">${p.deadline_panic_factor >= 0 ? "+" : ""}${p.deadline_panic_factor.toFixed(1)}%</td>
              <td class="muted">${esc(bias || "—")}</td>
            </tr>`;
          })
          .join("")}
      </tbody>
    `;
  }

  function renderAlerts(d) {
    const box = document.getElementById("alerts-full-list");
    const items = (d.alerts || []).filter(
      (a) => state.alertSev === "ALL" || a.severity === state.alertSev
    );
    box.innerHTML = items.length
      ? items.map(alertCardHTML).join("")
      : `<div class="card empty-state">Keine Alerts für diesen Filter.</div>`;
  }

  function populateSettingsForm() {
    const s = state.settings;
    if (!s) return;
    document.getElementById("set-mode").value = s.mode || "demo";
    document.getElementById("set-interval").value = s.poll_interval_minutes || 15;
    document.getElementById("set-kb-email").value = s.kickbase_email || "";
    document.getElementById("set-kb-password").value = "";
    document.getElementById("kb-pw-hint").textContent = s.has_kickbase_password
      ? `Gespeichert (${s.kickbase_password_masked || "••••••"})`
      : "Noch kein Passwort gespeichert";
    document.getElementById("set-kb-league-id").value = s.kickbase_league_id || "";
    document.getElementById("set-kb-league-name").value = s.kickbase_league_name || "";
    document.getElementById("set-tg-enabled").checked = Boolean(s.telegram_enabled);
    document.getElementById("set-tg-token").value = "";
    document.getElementById("tg-token-hint").textContent = s.has_telegram_bot_token
      ? `Gespeichert (${s.telegram_bot_token_masked || "••••••"})`
      : "Bot-Token über @BotFather erstellen";
    document.getElementById("set-tg-chat").value = s.telegram_chat_id || "";
    document.getElementById("set-tg-dryrun").checked = Boolean(s.telegram_dry_run);
    document.getElementById("set-start-budget").value = s.starting_budget ?? 50_000_000;
    document.getElementById("set-pts-reward").value = s.points_reward_per_point ?? 1_000;
    document.getElementById("set-debt-ratio").value = s.max_debt_ratio ?? 0.33;
  }

  function updateCountdown() {
    const el = document.getElementById("sidebar-countdown");
    const nextIso = state.data?.meta?.next_run_at;
    if (!nextIso) {
      el.textContent = "--:--";
      return;
    }
    const diffSec = Math.max(0, Math.floor((new Date(nextIso).getTime() - Date.now()) / 1000));
    const m = String(Math.floor(diffSec / 60)).padStart(2, "0");
    const s = String(diffSec % 60).padStart(2, "0");
    el.textContent = `${m}:${s}`;
  }

  async function triggerRunNow() {
    const btn = document.getElementById("btn-run-now");
    const spinner = document.getElementById("run-spinner");
    btn.disabled = true;
    spinner.hidden = false;
    try {
      if (!state.isLiveServer) {
        const now = new Date();
        state.data.meta.last_run_at = now.toISOString();
        state.data.meta.next_run_at = new Date(now.getTime() + 15 * 60_000).toISOString();
        renderAll();
        toast("Demo-Daten lokal aktualisiert (auf dem Server wird live von Kickbase abgerufen).");
        return;
      }
      const next = await apiFetch("/api/run", {
        method: "POST",
        body: JSON.stringify({ send_alerts: true }),
      });
      state.data = next;
      renderAll();
      toast("Analyse abgeschlossen und Daten aktualisiert.");
    } catch (err) {
      toast(`Fehler beim Aktualisieren: ${err.message}`, true);
    } finally {
      btn.disabled = false;
      spinner.hidden = true;
    }
  }

  async function testTelegram() {
    if (!state.isLiveServer) {
      toast("Telegram-Test funktioniert live auf deinem Ubuntu-Server.", true);
      return;
    }
    try {
      const res = await apiFetch("/api/telegram/test", { method: "POST", body: "{}" });
      toast(res.message || "Telegram-Test erfolgreich!");
    } catch (err) {
      toast(`Telegram-Fehler: ${err.message}`, true);
    }
  }

  async function testKickbaseLogin() {
    if (!state.isLiveServer) {
      toast("Kickbase-Login-Test funktioniert live auf deinem Ubuntu-Server.", true);
      return;
    }
    const btn = document.getElementById("btn-test-kb");
    btn.disabled = true;
    try {
      const payload = {
        kickbase_email: document.getElementById("set-kb-email").value,
        kickbase_password: document.getElementById("set-kb-password").value,
      };
      const res = await apiFetch("/api/kickbase/test", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      toast(`Login erfolgreich als ${res.user_name} (${res.leagues.length} Liga/Ligen gefunden)`);
      const picker = document.getElementById("kb-leagues-picker");
      if (res.leagues && res.leagues.length) {
        picker.hidden = false;
        picker.innerHTML =
          `<div class="muted">Liga auswählen:</div>` +
          res.leagues
            .map(
              (lg) => `
          <button type="button" class="league-option" data-lid="${esc(lg.league_id)}" data-lname="${esc(lg.name)}">
            <span><strong>${esc(lg.name)}</strong> <span class="muted">(ID: ${esc(lg.league_id)})</span></span>
            <span class="mono text-emerald">${eurCompact(lg.budget)}</span>
          </button>`
            )
            .join("");
        picker.querySelectorAll(".league-option").forEach((b) => {
          b.addEventListener("click", () => {
            document.getElementById("set-kb-league-id").value = b.dataset.lid;
            document.getElementById("set-kb-league-name").value = b.dataset.lname;
            document.getElementById("set-mode").value = "kickbase_v4";
            toast(`Liga "${b.dataset.lname}" ausgewählt — jetzt speichern!`);
          });
        });
      }
    } catch (err) {
      toast(`Kickbase-Login fehlgeschlagen: ${err.message}`, true);
    } finally {
      btn.disabled = false;
    }
  }

  async function saveSettings(e) {
    e.preventDefault();
    if (!state.isLiveServer) {
      toast("Einstellungen werden live auf deinem Ubuntu-Server gespeichert.", true);
      return;
    }
    const payload = {
      mode: document.getElementById("set-mode").value,
      poll_interval_minutes: Number(document.getElementById("set-interval").value || 15),
      kickbase_email: document.getElementById("set-kb-email").value,
      kickbase_password: document.getElementById("set-kb-password").value,
      kickbase_league_id: document.getElementById("set-kb-league-id").value,
      kickbase_league_name: document.getElementById("set-kb-league-name").value,
      telegram_enabled: document.getElementById("set-tg-enabled").checked,
      telegram_bot_token: document.getElementById("set-tg-token").value,
      telegram_chat_id: document.getElementById("set-tg-chat").value,
      telegram_dry_run: document.getElementById("set-tg-dryrun").checked,
      starting_budget: Number(document.getElementById("set-start-budget").value || 50_000_000),
      points_reward_per_point: Number(document.getElementById("set-pts-reward").value || 1_000),
      max_debt_ratio: Number(document.getElementById("set-debt-ratio").value || 0.33),
      run_immediately: true,
    };
    const btn = document.getElementById("btn-save-settings");
    btn.disabled = true;
    try {
      const res = await apiFetch("/api/settings", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      state.settings = res.settings;
      if (res.state) {
        state.data = res.state;
      }
      populateSettingsForm();
      renderAll();
      toast("Einstellungen gespeichert und Analyse aktualisiert.");
    } catch (err) {
      toast(`Speichern fehlgeschlagen: ${err.message}`, true);
    } finally {
      btn.disabled = false;
    }
  }

  function bindEvents() {
    document.querySelectorAll(".nav-item").forEach((btn) => {
      btn.addEventListener("click", () => setTab(btn.dataset.tab));
    });
    document.querySelectorAll("[data-jump]").forEach((btn) => {
      btn.addEventListener("click", () => setTab(btn.dataset.jump));
    });

    document.getElementById("market-pos-filters").addEventListener("click", (e) => {
      const chip = e.target.closest(".chip");
      if (!chip) return;
      state.marketPos = chip.dataset.pos;
      document.querySelectorAll("#market-pos-filters .chip").forEach((c) => {
        c.classList.toggle("active", c === chip);
      });
      renderMarket(state.data);
    });

    document.getElementById("market-rec-filter").addEventListener("change", (e) => {
      state.marketRec = e.target.value;
      renderMarket(state.data);
    });

    document.getElementById("market-search").addEventListener("input", (e) => {
      state.marketQuery = e.target.value;
      renderMarket(state.data);
    });

    document.getElementById("alert-severity-filters").addEventListener("click", (e) => {
      const chip = e.target.closest(".chip");
      if (!chip) return;
      state.alertSev = chip.dataset.sev;
      document.querySelectorAll("#alert-severity-filters .chip").forEach((c) => {
        c.classList.toggle("active", c === chip);
      });
      renderAlerts(state.data);
    });

    document.getElementById("btn-run-now").addEventListener("click", triggerRunNow);
    document.getElementById("btn-test-telegram-top").addEventListener("click", testTelegram);
    document.getElementById("btn-test-telegram-alerts").addEventListener("click", testTelegram);
    document.getElementById("btn-test-tg-settings").addEventListener("click", testTelegram);
    document.getElementById("btn-test-kb").addEventListener("click", testKickbaseLogin);
    document.getElementById("settings-form").addEventListener("submit", saveSettings);

    setInterval(updateCountdown, 1000);
    // Auto-refresh live server state every 60s
    setInterval(async () => {
      if (!state.isLiveServer) return;
      try {
        state.data = await apiFetch("/api/state");
        renderAll();
      } catch {
        // ignore transient refresh failure
      }
    }, 60_000);
  }

  document.addEventListener("DOMContentLoaded", () => {
    bindEvents();
    loadInitialState().catch((err) => {
      toast(err.message, true);
    });
  });
})();
