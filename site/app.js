(function () {
  "use strict";

  const DATA_URL = "./data/scoreboard.json";
  const SLOT_ORDER = ["gemini", "gpt", "grok", "claude"];

  let currentData = null;
  let currentSort = "wins";

  function $(id) {
    return document.getElementById(id);
  }

  function escapeHtml(value) {
    return String(value ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function fmtPct(ratio, digits = 1) {
    if (ratio === null || ratio === undefined || Number.isNaN(Number(ratio))) {
      return "—";
    }
    return `${(Number(ratio) * 100).toFixed(digits)}%`;
  }

  function fmtSignedPct(pct, digits = 2) {
    if (pct === null || pct === undefined || Number.isNaN(Number(pct))) {
      return "—";
    }
    const n = Number(pct);
    const sign = n > 0 ? "+" : "";
    return `${sign}${n.toFixed(digits)}%`;
  }

  function fmtNum(val, digits = 3) {
    if (val === null || val === undefined || Number.isNaN(Number(val))) {
      return "—";
    }
    return Number(val).toFixed(digits);
  }

  function fmtBss(val) {
    if (val === null || val === undefined || Number.isNaN(Number(val))) {
      return "—";
    }
    const n = Number(val);
    const sign = n > 0 ? "+" : "";
    return `${sign}${n.toFixed(3)}`;
  }

  function sortModels(models, sortBy) {
    const copy = [...models];
    copy.sort((a, b) => {
      if (sortBy === "brier") {
        const av = a.brier_score ?? 999;
        const bv = b.brier_score ?? 999;
        if (av !== bv) return av - bv;
        return (b.wins ?? 0) - (a.wins ?? 0);
      }
      if (sortBy === "hit_rate") {
        const av = a.hit_rate ?? -1;
        const bv = b.hit_rate ?? -1;
        if (av !== bv) return bv - av;
        return (a.brier_score ?? 999) - (b.brier_score ?? 999);
      }
      // Default: wins desc, brier asc
      const aw = a.wins ?? -1;
      const bw = b.wins ?? -1;
      if (aw !== bw) return bw - aw;
      return (a.brier_score ?? 999) - (b.brier_score ?? 999);
    });
    return copy;
  }

  function renderHeader(data) {
    $("disclaimer-text").textContent = data.disclaimer || "";
    $("season-badge").textContent = data.season_name || `Season ${data.season || 1}`;

    const modeBadge = $("mode-badge");
    const mode = (data.mode || "mock").toLowerCase();
    modeBadge.textContent = mode === "live" ? "LIVE" : mode === "mixed" ? "MIXED" : "MOCK DRY RUN";
    modeBadge.className = `mode-badge ${mode === "live" ? "live" : "mock"}`;

    const dayNum = data.latest?.day_number ?? data.summary?.total_days ?? 0;
    $("day-badge").textContent = dayNum > 0 ? `Day ${dayNum}` : "Pre-Season";
    $("meta-ticker").textContent = `${data.benchmark_ticker || "SPY"} (Adj. Close)`;
    $("meta-cutoff").textContent = `${data.decision_cutoff_et || "16:00"} ET`;
    $("meta-updated").textContent = (data.generated_at_utc || "—").replace("T", " ").replace("Z", " UTC");
  }

  function renderKpis(data) {
    const summary = data.summary || {};
    $("kpi-settled").textContent = String(summary.settled_days ?? 0);
    $("kpi-settled-sub").textContent = `${summary.pending_days ?? 0} pending · ${summary.void_days ?? 0} VOID`;

    const leader = (data.models || [])[0];
    if (leader) {
      $("kpi-leader").textContent = leader.display_name;
      $("kpi-leader-sub").textContent = `${leader.wins}-${leader.losses} · ${fmtPct(leader.hit_rate)} · Brier ${fmtNum(leader.brier_score)}`;
    } else {
      $("kpi-leader").textContent = "—";
      $("kpi-leader-sub").textContent = "No models yet";
    }

    const alwaysUp = (data.baselines || []).find((b) => b.id === "always_up");
    if (alwaysUp) {
      $("kpi-always-up").textContent = `${alwaysUp.wins ?? 0}-${alwaysUp.losses ?? 0}`;
      $("kpi-always-up-sub").textContent = `Hit ${fmtPct(alwaysUp.hit_rate)} · Brier ${fmtNum(alwaysUp.brier_score)}`;
    }

    $("kpi-base-rate").textContent = fmtPct(summary.base_rate_up);
    $("kpi-base-rate-sub").textContent =
      summary.climatology_brier !== null && summary.climatology_brier !== undefined
        ? `Climatology Brier ${fmtNum(summary.climatology_brier)}`
        : "Awaiting settled days";
  }

  function renderLeaderboard(data) {
    const tbody = $("leaderboard-body");
    const models = sortModels(data.models || [], currentSort);
    const baselines = data.baselines || [];

    if (!models.length && !baselines.length) {
      tbody.innerHTML = '<tr><td colspan="8" class="empty-cell">No scoreboard entries yet.</td></tr>';
      return;
    }

    const renderRow = (entry, idx, isBaseline, isFirstBaseline) => {
      const rankCell = isBaseline ? "—" : String(idx + 1);
      const recordCell =
        entry.wins === null || entry.wins === undefined
          ? `${entry.settled ?? 0}d ref`
          : `${entry.wins}-${entry.losses}`;
      const streakClass =
        entry.streak > 0 ? "streak-win" : entry.streak < 0 ? "streak-loss" : "";
      const bssClass =
        entry.brier_skill_score > 0
          ? "positive"
          : entry.brier_skill_score < 0
            ? "negative"
            : "";
      const rowClasses = [
        isBaseline ? "baseline-row" : "",
        isFirstBaseline ? "baseline-divider" : "",
      ]
        .filter(Boolean)
        .join(" ");

      const subtitle = isBaseline
        ? escapeHtml(entry.note || entry.model_id || "")
        : escapeHtml(entry.model_id || "");

      return `
        <tr class="${rowClasses}">
          <td class="mono">${rankCell}</td>
          <td>
            <div class="contender-cell">
              <span class="color-dot" style="background:${escapeHtml(entry.color || "#64748b")}"></span>
              <div>
                <span class="contender-name">${escapeHtml(entry.display_name)}</span>
                <span class="kind-pill ${isBaseline ? "baseline" : "model"}">${isBaseline ? "Baseline" : "Model"}</span>
                <span class="contender-id">${subtitle}</span>
              </div>
            </div>
          </td>
          <td class="num">${escapeHtml(recordCell)}</td>
          <td class="num">${fmtPct(entry.hit_rate)}</td>
          <td class="num">${fmtNum(entry.brier_score)}</td>
          <td class="num ${bssClass}">${fmtBss(entry.brier_skill_score)}</td>
          <td class="num ${streakClass}">${escapeHtml(entry.streak_label || "—")}</td>
          <td class="num">${entry.avg_confidence != null ? `${Number(entry.avg_confidence).toFixed(1)}%` : "—"}</td>
        </tr>
      `;
    };

    const html = [
      ...models.map((m, i) => renderRow(m, i, false, false)),
      ...baselines.map((b, i) => renderRow(b, i, true, i === 0)),
    ].join("");

    tbody.innerHTML = html;
  }

  function renderChart(data) {
    const container = $("chart-container");
    const legendEl = $("chart-legend");
    const series = data.cumulative_series || [];

    if (!series.length) {
      legendEl.innerHTML = "";
      container.innerHTML = '<div class="empty-cell">Cumulative chart appears once at least 1 trading day settles.</div>';
      return;
    }

    const modelById = {};
    for (const m of data.models || []) {
      modelById[m.id] = m;
    }

    const lines = SLOT_ORDER.filter((id) => modelById[id]).map((id) => ({
      id,
      name: modelById[id].display_name,
      color: modelById[id].color || "#38bdf8",
      dashed: false,
    }));
    lines.push({
      id: "always_up",
      name: "Always Up",
      color: "#94a3b8",
      dashed: true,
    });

    legendEl.innerHTML = lines
      .map(
        (l) => `
        <span class="legend-item">
          <span class="legend-swatch ${l.dashed ? "dashed" : ""}" style="background:${escapeHtml(l.color)}"></span>
          <span>${escapeHtml(l.name)}</span>
        </span>`
      )
      .join("");

    const W = 920;
    const H = 240;
    const padL = 44;
    const padR = 24;
    const padT = 18;
    const padB = 34;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;

    const allVals = [0];
    for (const pt of series) {
      for (const l of lines) {
        const v = pt.wins?.[l.id];
        if (typeof v === "number") allVals.push(v);
      }
    }
    const maxY = Math.max(2, ...allVals);
    const points = [{ label: "Start", wins: Object.fromEntries(lines.map((l) => [l.id, 0])) }].concat(
      series.map((pt) => ({
        label: `D${pt.day_number ?? ""}`,
        wins: pt.wins || {},
      }))
    );

    const xFor = (idx) =>
      points.length === 1 ? padL : padL + (idx / (points.length - 1)) * plotW;
    const yFor = (val) => padT + plotH - (val / maxY) * plotH;

    // Horizontal grid lines
    const yTicks = Math.min(maxY, 5);
    let gridSvg = "";
    for (let i = 0; i <= yTicks; i++) {
      const val = Math.round((maxY * i) / yTicks);
      const y = yFor(val);
      gridSvg += `
        <line x1="${padL}" y1="${y}" x2="${W - padR}" y2="${y}" stroke="#1f2d45" stroke-width="1" />
        <text x="${padL - 10}" y="${y + 4}" text-anchor="end" fill="#64748b" font-size="11" font-family="ui-monospace, monospace">${val}</text>
      `;
    }

    // X-axis labels
    const labelStep = Math.max(1, Math.ceil(points.length / 10));
    let xLabelsSvg = "";
    points.forEach((pt, idx) => {
      if (idx % labelStep === 0 || idx === points.length - 1) {
        const x = xFor(idx);
        xLabelsSvg += `<text x="${x}" y="${H - 10}" text-anchor="middle" fill="#64748b" font-size="11" font-family="ui-monospace, monospace">${escapeHtml(pt.label)}</text>`;
      }
    });

    // Series polylines + end markers
    let pathsSvg = "";
    lines.forEach((line, lIdx) => {
      // Tiny deterministic y-offset when lines overlap so every contender stays visible
      const jitter = (lIdx - 2) * 1.1;
      const coords = points.map((pt, idx) => {
        const v = Number(pt.wins[line.id] ?? 0);
        return [xFor(idx), yFor(v) + (idx === 0 ? 0 : jitter)];
      });
      const d = coords
        .map(([x, y], idx) => `${idx === 0 ? "M" : "L"}${x.toFixed(1)},${y.toFixed(1)}`)
        .join(" ");
      const dashAttr = line.dashed ? 'stroke-dasharray="6 4"' : "";
      pathsSvg += `<path d="${d}" fill="none" stroke="${escapeHtml(line.color)}" stroke-width="${line.dashed ? 1.8 : 2.5}" ${dashAttr} stroke-linecap="round" stroke-linejoin="round" />`;
      const [lx, ly] = coords[coords.length - 1];
      pathsSvg += `<circle cx="${lx.toFixed(1)}" cy="${ly.toFixed(1)}" r="3.5" fill="${escapeHtml(line.color)}" />`;
    });

    container.innerHTML = `
      <svg class="chart-svg" viewBox="0 0 ${W} ${H}" role="img" aria-label="Cumulative correct predictions chart">
        ${gridSvg}
        ${xLabelsSvg}
        ${pathsSvg}
      </svg>
    `;
  }

  function renderLatest(data) {
    const latest = data.latest;
    const grid = $("latest-predictions-grid");
    const copyBtn = $("copy-sha-btn");

    if (!latest) {
      $("latest-subtitle").textContent = "No predictions recorded yet.";
      $("latest-sha").textContent = "—";
      copyBtn.disabled = true;
      grid.innerHTML = '<div class="empty-cell">Run the pipeline to generate predictions.</div>';
      return;
    }

    const spyMove = fmtSignedPct(latest.as_of_spy_pct_change, 2);
    const spyClose = latest.as_of_spy_close != null ? `$${Number(latest.as_of_spy_close).toFixed(2)}` : "—";
    $("latest-subtitle").textContent =
      `Day ${latest.day_number} · Packet as of ${latest.as_of_date} (SPY ${spyClose}, ${spyMove}) → Predicting ${latest.target_date} close (${latest.status})`;

    const fullSha = latest.packet_sha256 || "";
    $("latest-sha").textContent = fullSha ? `${fullSha.slice(0, 14)}…` : "—";
    $("latest-sha").title = fullSha;
    copyBtn.disabled = !fullSha;
    copyBtn.onclick = async () => {
      if (!fullSha) return;
      try {
        await navigator.clipboard.writeText(fullSha);
        copyBtn.textContent = "Copied";
        setTimeout(() => {
          copyBtn.textContent = "Copy";
        }, 1500);
      } catch (_) {
        copyBtn.textContent = "SHA in tooltip";
      }
    };

    const preds = latest.predictions || [];
    grid.innerHTML = preds
      .map((p) => {
        const isUp = p.direction === "UP";
        const dirClass = isUp ? "up" : "down";
        const arrow = isUp ? "▲ UP" : "▼ DOWN";
        return `
          <article class="pred-card" style="border-top-color:${escapeHtml(p.color || "#38bdf8")}">
            <div class="pred-card-head">
              <div>
                <div class="pred-model-name">${escapeHtml(p.display_name)}</div>
                <span class="pred-model-id">${escapeHtml(p.model_id)}</span>
              </div>
              <span class="dir-badge ${dirClass}">${arrow}</span>
            </div>
            <div>
              <div class="conf-row">
                <span>Confidence <strong class="mono">${escapeHtml(p.confidence)}%</strong></span>
                <span class="mono">p(UP) = ${fmtNum(p.p_up, 2)}</span>
              </div>
              <div class="conf-bar-track">
                <div class="conf-bar-fill ${dirClass}" style="width:${Math.min(100, Math.max(0, Number(p.confidence) || 0))}%"></div>
              </div>
            </div>
            <p class="pred-reason">${escapeHtml(p.reason)}</p>
          </article>
        `;
      })
      .join("");
  }

  function renderHistory(data) {
    const tbody = $("history-body");
    const rows = data.history || [];
    if (!rows.length) {
      tbody.innerHTML = '<tr><td colspan="8" class="empty-cell">No trading days recorded yet.</td></tr>';
      return;
    }

    tbody.innerHTML = rows
      .map((row) => {
        let actualHtml = '<span class="dir-badge pending">PENDING</span>';
        if (row.status === "VOID") {
          actualHtml = '<span class="dir-badge void">VOID 0.00%</span>';
        } else if (row.status === "SETTLED") {
          const cls = row.actual_direction === "UP" ? "up" : "down";
          const arrow = row.actual_direction === "UP" ? "▲" : "▼";
          actualHtml = `<span class="dir-badge ${cls}">${arrow} ${fmtSignedPct(row.actual_pct_change, 2)}</span>`;
        }

        const slotCells = SLOT_ORDER.map((sid) => {
          const p = row.predictions?.[sid];
          if (!p) return '<td class="mono">—</td>';
          const arrow = p.direction === "UP" ? "▲" : "▼";
          const outcomeCls =
            p.outcome === "WIN"
              ? "win"
              : p.outcome === "LOSS"
                ? "loss"
                : p.outcome === "VOID"
                  ? "void"
                  : "pending";
          const mark =
            p.outcome === "WIN" ? "✓" : p.outcome === "LOSS" ? "✗" : p.outcome === "VOID" ? "•" : "";
          return `
            <td title="${escapeHtml(p.reason || "")}">
              <span class="call-chip ${outcomeCls}">${arrow} ${escapeHtml(p.confidence)}% ${mark}</span>
            </td>
          `;
        }).join("");

        const shortSha = row.packet_sha256 ? `${row.packet_sha256.slice(0, 10)}…` : "—";
        return `
          <tr>
            <td class="mono"><strong>#${escapeHtml(row.day_number ?? "—")}</strong></td>
            <td class="mono">${escapeHtml(row.as_of_date)} → ${escapeHtml(row.target_date)}</td>
            <td>${actualHtml}</td>
            ${slotCells}
            <td class="mono" title="${escapeHtml(row.packet_sha256 || "")}">${escapeHtml(shortSha)}</td>
          </tr>
        `;
      })
      .join("");
  }

  function renderMethodology(data) {
    const m = data.methodology;
    if (!m) return;
    if (m.blind_packet) $("method-blind").textContent = m.blind_packet;
    if (m.settlement) $("method-settlement").textContent = m.settlement;
    if (m.brier) $("method-brier").textContent = m.brier;
  }

  function bindSortButtons() {
    document.querySelectorAll(".sort-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        currentSort = btn.dataset.sort || "wins";
        document.querySelectorAll(".sort-btn").forEach((b) => b.classList.toggle("active", b === btn));
        if (currentData) {
          renderLeaderboard(currentData);
        }
      });
    });
  }

  async function init() {
    bindSortButtons();
    try {
      const resp = await fetch(DATA_URL, { cache: "no-store" });
      if (!resp.ok) {
        throw new Error(`HTTP ${resp.status} loading ${DATA_URL}`);
      }
      currentData = await resp.json();
      renderHeader(currentData);
      renderKpis(currentData);
      renderLeaderboard(currentData);
      renderChart(currentData);
      renderLatest(currentData);
      renderHistory(currentData);
      renderMethodology(currentData);
    } catch (err) {
      const banner = $("load-error");
      banner.classList.remove("hidden");
      banner.textContent =
        `Unable to load scoreboard data (${err.message}). ` +
        "If opening locally, serve the site directory over HTTP (e.g., `python3 -m http.server --directory site 8000`).";
    }
  }

  document.addEventListener("DOMContentLoaded", init);
})();
