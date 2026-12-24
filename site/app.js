(function () {
  "use strict";

  const DATA_URL = "./data/scoreboard.json";
  const SLOT_ORDER = ["gemini", "gpt", "grok", "claude"];
  const TARGET_COV = 0.682689;

  let currentData = null;
  let currentSort = "crps";
  let selectedTradeDate = null;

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

  function fmtSignedPct(val, digits = 2) {
    if (val === null || val === undefined || Number.isNaN(Number(val))) {
      return "—";
    }
    const n = Number(val);
    const sign = n > 0 ? "+" : "";
    return `${sign}${n.toFixed(digits)}%`;
  }

  function fmtNum(val, digits = 3) {
    if (val === null || val === undefined || Number.isNaN(Number(val))) {
      return "—";
    }
    return Number(val).toFixed(digits);
  }

  function fmtSignedNum(val, digits = 3) {
    if (val === null || val === undefined || Number.isNaN(Number(val))) {
      return "—";
    }
    const n = Number(val);
    const sign = n > 0 ? "+" : "";
    return `${sign}${n.toFixed(digits)}`;
  }

  function sortModels(models, sortBy) {
    const copy = [...models];
    copy.sort((a, b) => {
      if (sortBy === "mae") {
        const av = a.mae_pct ?? 999;
        const bv = b.mae_pct ?? 999;
        if (av !== bv) return av - bv;
        return (a.mean_crps ?? 999) - (b.mean_crps ?? 999);
      }
      if (sortBy === "coverage") {
        const av = a.coverage_1sigma != null ? Math.abs(a.coverage_1sigma - TARGET_COV) : 999;
        const bv = b.coverage_1sigma != null ? Math.abs(b.coverage_1sigma - TARGET_COV) : 999;
        if (av !== bv) return av - bv;
        return (a.mean_crps ?? 999) - (b.mean_crps ?? 999);
      }
      if (sortBy === "hit_rate") {
        const av = a.directional_hit_rate ?? -1;
        const bv = b.directional_hit_rate ?? -1;
        if (av !== bv) return bv - av;
        return (a.mean_crps ?? 999) - (b.mean_crps ?? 999);
      }
      // Default: lowest CRPS first
      const ac = a.mean_crps ?? 999;
      const bc = b.mean_crps ?? 999;
      if (ac !== bc) return ac - bc;
      return (a.mae_pct ?? 999) - (b.mae_pct ?? 999);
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
    $("meta-ticker").textContent = `${data.benchmark_ticker || "SPY"} Close-to-Close %`;
    $("meta-loop").textContent = `${data.morning_cutoff_et || "09:10"} → ${data.evening_settle_et || "16:15"} ET`;
    $("meta-updated").textContent = (data.generated_at_utc || "—").replace("T", " ").replace("Z", " UTC");
  }

  function renderKpis(data) {
    const summary = data.summary || {};
    $("kpi-settled").textContent = String(summary.settled_days ?? 0);
    $("kpi-settled-sub").textContent =
      `${summary.pending_days ?? 0} pending · avg |SPY| ${summary.mean_abs_spy_move_pct != null ? `${Number(summary.mean_abs_spy_move_pct).toFixed(2)}%` : "—"}`;

    const leader = (data.models || [])[0];
    if (leader && leader.mean_crps != null) {
      $("kpi-leader").textContent = leader.display_name;
      $("kpi-leader-sub").textContent = `CRPS ${fmtNum(leader.mean_crps)} · CRPSS ${fmtSignedNum(leader.crpss)}`;
    } else if (leader) {
      $("kpi-leader").textContent = leader.display_name;
      $("kpi-leader-sub").textContent = "Awaiting first close";
    } else {
      $("kpi-leader").textContent = "—";
      $("kpi-leader-sub").textContent = "No models yet";
    }

    const pmFlat = (data.baselines || []).find((b) => b.id === "premarket_flat");
    if (pmFlat && pmFlat.mean_crps != null) {
      $("kpi-baseline").textContent = `CRPS ${fmtNum(pmFlat.mean_crps)}`;
      $("kpi-baseline-sub").textContent = `MAE ${fmtNum(pmFlat.mae_pct, 2)}% · Cov ${fmtPct(pmFlat.coverage_1sigma)}`;
    } else {
      $("kpi-baseline").textContent = "—";
      $("kpi-baseline-sub").textContent = "Awaiting settled sessions";
    }

    $("kpi-coverage").textContent = fmtPct(summary.avg_model_coverage_1sigma);
    $("kpi-coverage-sub").textContent = "Gaussian ±1σ target: 68.3%";
  }

  function initErrorBarSelector(data) {
    const select = $("errorbar-day-select");
    const history = data.history || [];
    if (!history.length) {
      select.innerHTML = '<option value="">No sessions</option>';
      select.disabled = true;
      selectedTradeDate = null;
      return;
    }

    select.disabled = false;
    // Prefer newest settled session by default so actual SPY marker is visible right away
    const firstSettled = history.find((h) => h.status === "SETTLED");
    selectedTradeDate = (firstSettled || history[0]).trade_date;

    select.innerHTML = history
      .map((h) => {
        const tag =
          h.status === "SETTLED"
            ? `SPY ${fmtSignedPct(h.actual_pct_change, 2)}`
            : "PENDING";
        return `<option value="${escapeHtml(h.trade_date)}">Day ${escapeHtml(h.day_number)} · ${escapeHtml(h.trade_date)} (${tag})</option>`;
      })
      .join("");
    select.value = selectedTradeDate;
    select.onchange = () => {
      selectedTradeDate = select.value;
      renderErrorBarChart(currentData);
    };
  }

  function renderErrorBarChart(data) {
    const container = $("errorbar-container");
    const subtitle = $("errorbar-subtitle");
    const history = data.history || [];
    const row = history.find((h) => h.trade_date === selectedTradeDate) || history[0];

    if (!row) {
      container.innerHTML = '<div class="empty-cell">Run the pipeline to render daily error bars.</div>';
      return;
    }

    const isSettled = row.status === "SETTLED" && row.actual_pct_change != null;
    const pmPct = Number(row.premarket_pct ?? 0);
    const actualPct = isSettled ? Number(row.actual_pct_change) : null;
    const vix1d = row.vix_1d_implied_pct != null ? `VIX/√252 ±${Number(row.vix_1d_implied_pct).toFixed(2)}%` : null;
    const vol20 = row.trailing_20d_vol_pct != null ? `20d Vol ${Number(row.trailing_20d_vol_pct).toFixed(2)}%` : (row.realized_vol_20d_pct != null ? `20d Vol ${Number(row.realized_vol_20d_pct).toFixed(2)}%` : "—");
    const volBanner = vix1d ? `${vix1d} · ${vol20}` : vol20;
    const sessionTag = row.market_session === "half_day_1300_et" ? " · Half-Day (13:00 ET)" : "";

    subtitle.textContent = isSettled
      ? `Day ${row.day_number} (${row.trade_date}${sessionTag}) · Pre-market ${fmtSignedPct(pmPct)} · Realized SPY Close-to-Close ${fmtSignedPct(actualPct)} · ${volBanner}`
      : `Day ${row.day_number} (${row.trade_date}${sessionTag}) · Pre-market ${fmtSignedPct(pmPct)} (cutoff ${row.cutoff_et || "09:10 ET"}) · ${volBanner} · Awaiting close`;

    const entries = [];
    for (const sid of SLOT_ORDER) {
      const p = row.predictions?.[sid];
      if (!p) continue;
      entries.push({
        label: p.display_name || sid,
        sublabel: p.model_id || "",
        color: p.color || "#38bdf8",
        mu: Number(p.mu_pct),
        sigma: Number(p.sigma_pct),
        crps: p.crps,
        in1s: p.in_1sigma,
        isBaseline: false,
      });
    }

    if (row.premarket_flat_baseline) {
      const b = row.premarket_flat_baseline;
      const bSub = b.sigma_source === "vix_1d_implied"
        ? `baseline (VIX/√252 ±${Number(b.sigma_pct).toFixed(2)}%)`
        : `baseline (20d vol ±${Number(b.sigma_pct).toFixed(2)}%)`;
      entries.push({
        label: "Pre-market flat",
        sublabel: bSub,
        color: "#94a3b8",
        mu: Number(b.mu_pct),
        sigma: Number(b.sigma_pct),
        crps: b.crps,
        in1s: b.in_1sigma,
        isBaseline: true,
      });
    }

    if (!entries.length) {
      container.innerHTML = '<div class="empty-cell">No forecast entries for this session.</div>';
      return;
    }

    const extrema = [0, pmPct];
    entries.forEach((e) => {
      extrema.push(e.mu - e.sigma, e.mu + e.sigma);
    });
    if (actualPct !== null) extrema.push(actualPct);

    const rawMin = Math.min(...extrema);
    const rawMax = Math.max(...extrema);
    const span = Math.max(1.2, rawMax - rawMin);
    const pad = span * 0.14;
    let xMin = Math.floor((rawMin - pad) * 4) / 4;
    let xMax = Math.ceil((rawMax + pad) * 4) / 4;
    if (xMax - xMin < 1.5) {
      const mid = (xMin + xMax) / 2;
      xMin = mid - 0.75;
      xMax = mid + 0.75;
    }

    const W = 960;
    const rowH = 56;
    const topPad = 30;
    const botPad = 32;
    const H = topPad + entries.length * rowH + botPad;
    const plotL = 200;
    const plotR = 735;
    const plotW = plotR - plotL;
    const plotTop = topPad;
    const plotBot = topPad + entries.length * rowH;

    const xFor = (v) => plotL + ((v - xMin) / (xMax - xMin)) * plotW;

    const steps = [0.25, 0.5, 1.0, 2.0, 5.0];
    const step = steps.find((s) => (xMax - xMin) / s <= 9) || 5.0;
    const firstTick = Math.ceil(xMin / step) * step;
    let gridSvg = "";
    for (let t = firstTick; t <= xMax + 1e-9; t += step) {
      const tick = Math.round(t * 1000) / 1000;
      const tx = xFor(tick);
      const isZero = Math.abs(tick) < 1e-6;
      gridSvg += `
        <line x1="${tx.toFixed(1)}" y1="${plotTop}" x2="${tx.toFixed(1)}" y2="${plotBot}"
              stroke="${isZero ? "#334155" : "#1b263b"}" stroke-width="${isZero ? 1.4 : 1}"
              ${isZero ? 'stroke-dasharray="4 4"' : ""} />
        <text x="${tx.toFixed(1)}" y="${plotBot + 18}" text-anchor="middle" fill="#64748b"
              font-size="11" font-family="ui-monospace, monospace">${isZero ? "0%" : fmtSignedPct(tick, tick % 1 === 0 ? 0 : 2)}</text>
      `;
    }

    // Pre-market dashed reference
    const pmX = xFor(pmPct);
    const pmSvg = `
      <line x1="${pmX.toFixed(1)}" y1="${plotTop}" x2="${pmX.toFixed(1)}" y2="${plotBot}"
            stroke="#64748b" stroke-width="1.4" stroke-dasharray="3 4" />
      <text x="${pmX.toFixed(1)}" y="${plotTop - 8}" text-anchor="middle" fill="#94a3b8"
            font-size="10.5" font-family="ui-monospace, monospace">Pre-mkt ${fmtSignedPct(pmPct)}</text>
    `;

    let rowsSvg = "";
    entries.forEach((e, idx) => {
      const cy = plotTop + idx * rowH + rowH / 2;
      const loX = xFor(e.mu - e.sigma);
      const hiX = xFor(e.mu + e.sigma);
      const muX = xFor(e.mu);

      if (e.isBaseline) {
        rowsSvg += `<line x1="10" y1="${(plotTop + idx * rowH).toFixed(1)}" x2="${W - 10}" y2="${(plotTop + idx * rowH).toFixed(1)}" stroke="#24314a" stroke-width="1" stroke-dasharray="3 3" />`;
      }

      const rightPrimary = `${fmtSignedPct(e.mu)} ± ${e.sigma.toFixed(2)}%`;
      let rightSub = "Awaiting close";
      let rightSubColor = "#64748b";
      if (isSettled && e.crps != null) {
        rightSub = `${e.in1s ? "IN 1σ" : "OUT"} · CRPS ${Number(e.crps).toFixed(3)}`;
        rightSubColor = e.in1s ? "#22c55e" : "#f87171";
      }

      rowsSvg += `
        <text x="12" y="${(cy - 3).toFixed(1)}" fill="${e.isBaseline ? "#cbd5e1" : "#e6edf7"}" font-size="13.5" font-weight="700">${escapeHtml(e.label)}</text>
        <text x="12" y="${(cy + 13).toFixed(1)}" fill="#64748b" font-size="10.5" font-family="ui-monospace, monospace">${escapeHtml(e.sublabel)}</text>
        <rect x="${loX.toFixed(1)}" y="${(cy - 8).toFixed(1)}" width="${Math.max(2, hiX - loX).toFixed(1)}" height="16" rx="4"
              fill="${escapeHtml(e.color)}" fill-opacity="${e.isBaseline ? 0.22 : 0.3}" stroke="${escapeHtml(e.color)}" stroke-width="1.6" />
        <line x1="${loX.toFixed(1)}" y1="${(cy - 10).toFixed(1)}" x2="${loX.toFixed(1)}" y2="${(cy + 10).toFixed(1)}" stroke="${escapeHtml(e.color)}" stroke-width="2" />
        <line x1="${hiX.toFixed(1)}" y1="${(cy - 10).toFixed(1)}" x2="${hiX.toFixed(1)}" y2="${(cy + 10).toFixed(1)}" stroke="${escapeHtml(e.color)}" stroke-width="2" />
        <circle cx="${muX.toFixed(1)}" cy="${cy.toFixed(1)}" r="5" fill="${escapeHtml(e.color)}" stroke="#0b101b" stroke-width="1.5" />
        <text x="${plotR + 16}" y="${(cy - 2).toFixed(1)}" fill="#e6edf7" font-size="12.5" font-weight="600" font-family="ui-monospace, monospace">${escapeHtml(rightPrimary)}</text>
        <text x="${plotR + 16}" y="${(cy + 14).toFixed(1)}" fill="${rightSubColor}" font-size="11" font-family="ui-monospace, monospace">${escapeHtml(rightSub)}</text>
      `;
    });

    let actualSvg = "";
    if (actualPct !== null) {
      const actX = xFor(actualPct);
      const pillX = Math.max(plotL + 46, Math.min(plotR - 46, actX));
      actualSvg = `
        <line x1="${actX.toFixed(1)}" y1="${plotTop - 4}" x2="${actX.toFixed(1)}" y2="${plotBot + 2}" stroke="#facc15" stroke-width="2.4" />
        <rect x="${(pillX - 48).toFixed(1)}" y="${plotTop - 22}" width="96" height="18" rx="9" fill="#facc15" />
        <text x="${pillX.toFixed(1)}" y="${plotTop - 9.5}" text-anchor="middle" fill="#0b101b" font-size="10.5" font-weight="700" font-family="ui-monospace, monospace">SPY ${fmtSignedPct(actualPct)}</text>
      `;
    }

    container.innerHTML = `
      <svg class="chart-svg" viewBox="0 0 ${W} ${H}" role="img" aria-label="Daily mu plus minus 1 sigma error-bar chart">
        ${gridSvg}
        ${pmSvg}
        ${rowsSvg}
        ${actualSvg}
      </svg>
    `;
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
      const crpssClass =
        entry.crpss > 0 ? "positive" : entry.crpss < 0 ? "negative" : "";
      const rowClasses = [
        isBaseline ? "baseline-row" : "",
        isFirstBaseline ? "baseline-divider" : "",
      ]
        .filter(Boolean)
        .join(" ");

      const subtitle = isBaseline
        ? escapeHtml(entry.note || entry.model_id || "")
        : escapeHtml(entry.model_id || "");

      const dirCell =
        entry.directional_hit_rate != null
          ? `${fmtPct(entry.directional_hit_rate)} (${entry.dir_wins}-${entry.dir_losses})`
          : "—";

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
          <td class="num"><strong>${fmtNum(entry.mean_crps, 3)}</strong></td>
          <td class="num ${crpssClass}">${fmtSignedNum(entry.crpss, 3)}</td>
          <td class="num">${entry.mae_pct != null ? `${Number(entry.mae_pct).toFixed(2)}%` : "—"}</td>
          <td class="num">${fmtPct(entry.coverage_1sigma)}</td>
          <td class="num">${entry.mean_sigma_pct != null ? `±${Number(entry.mean_sigma_pct).toFixed(2)}%` : "—"}</td>
          <td class="num">${escapeHtml(dirCell)}</td>
        </tr>
      `;
    };

    tbody.innerHTML = [
      ...models.map((m, i) => renderRow(m, i, false, false)),
      ...baselines.map((b, i) => renderRow(b, i, true, i === 0)),
    ].join("");
  }

  function renderTrajectoryChart(data) {
    const container = $("trajectory-container");
    const legendEl = $("trajectory-legend");
    const series = data.cumulative_crps_series || [];

    if (!series.length) {
      legendEl.innerHTML = "";
      container.innerHTML = '<div class="empty-cell">Cumulative CRPS trajectory appears once at least 1 session settles.</div>';
      return;
    }

    const modelById = {};
    for (const m of data.models || []) modelById[m.id] = m;

    const lines = SLOT_ORDER.filter((id) => modelById[id]).map((id) => ({
      id,
      name: modelById[id].display_name,
      color: modelById[id].color || "#38bdf8",
      dashed: false,
    }));
    lines.push({
      id: "premarket_flat",
      name: "Pre-market flat",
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
    const H = 220;
    const padL = 52;
    const padR = 24;
    const padT = 18;
    const padB = 34;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;

    const allVals = [];
    for (const pt of series) {
      for (const l of lines) {
        const v = pt.mean_crps?.[l.id];
        if (typeof v === "number") allVals.push(v);
      }
    }
    const maxY = Math.max(0.5, Math.ceil((Math.max(...allVals) * 1.15) * 10) / 10);
    const minY = 0;

    const xFor = (idx) =>
      series.length === 1 ? padL + plotW / 2 : padL + (idx / (series.length - 1)) * plotW;
    const yFor = (val) => padT + plotH - ((val - minY) / (maxY - minY)) * plotH;

    let gridSvg = "";
    const yTicks = 4;
    for (let i = 0; i <= yTicks; i++) {
      const val = (maxY * i) / yTicks;
      const y = yFor(val);
      gridSvg += `
        <line x1="${padL}" y1="${y.toFixed(1)}" x2="${W - padR}" y2="${y.toFixed(1)}" stroke="#1f2d45" stroke-width="1" />
        <text x="${padL - 8}" y="${(y + 4).toFixed(1)}" text-anchor="end" fill="#64748b" font-size="11" font-family="ui-monospace, monospace">${val.toFixed(2)}</text>
      `;
    }

    const labelStep = Math.max(1, Math.ceil(series.length / 10));
    let xLabelsSvg = "";
    series.forEach((pt, idx) => {
      if (idx % labelStep === 0 || idx === series.length - 1) {
        xLabelsSvg += `<text x="${xFor(idx).toFixed(1)}" y="${H - 10}" text-anchor="middle" fill="#64748b" font-size="11" font-family="ui-monospace, monospace">D${escapeHtml(pt.day_number ?? idx + 1)}</text>`;
      }
    });

    let pathsSvg = "";
    lines.forEach((line) => {
      const coords = [];
      series.forEach((pt, idx) => {
        const v = pt.mean_crps?.[line.id];
        if (typeof v === "number") coords.push([xFor(idx), yFor(v)]);
      });
      if (!coords.length) return;
      if (coords.length > 1) {
        const d = coords
          .map(([x, y], idx) => `${idx === 0 ? "M" : "L"}${x.toFixed(1)},${y.toFixed(1)}`)
          .join(" ");
        const dashAttr = line.dashed ? 'stroke-dasharray="6 4"' : "";
        pathsSvg += `<path d="${d}" fill="none" stroke="${escapeHtml(line.color)}" stroke-width="${line.dashed ? 1.8 : 2.4}" ${dashAttr} stroke-linecap="round" stroke-linejoin="round" />`;
      }
      const [lx, ly] = coords[coords.length - 1];
      pathsSvg += `<circle cx="${lx.toFixed(1)}" cy="${ly.toFixed(1)}" r="3.5" fill="${escapeHtml(line.color)}" />`;
    });

    container.innerHTML = `
      <svg class="chart-svg" viewBox="0 0 ${W} ${H}" role="img" aria-label="Cumulative mean CRPS chart">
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
      grid.innerHTML = '<div class="empty-cell">Run the pipeline to generate pre-market forecasts.</div>';
      return;
    }

    const pmMove = fmtSignedPct(latest.premarket_pct, 2);
    const vix1d = latest.vix_1d_implied_pct != null ? `VIX/√252 ±${Number(latest.vix_1d_implied_pct).toFixed(2)}%` : null;
    const vol20 = latest.realized_vol_20d_pct != null ? `20d Vol ${Number(latest.realized_vol_20d_pct).toFixed(2)}%` : "—";
    const volText = vix1d ? `${vix1d} · ${vol20}` : vol20;
    const halfTag = latest.market_session === "half_day_1300_et" ? " · Half-Day (13:00 ET)" : "";
    $("latest-subtitle").textContent =
      `Day ${latest.day_number} · ${latest.trade_date}${halfTag} (cutoff ${latest.cutoff_et || "09:10 ET"}) · Pre-market SPY ${pmMove} · ${volText} · ${latest.status}`;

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
        const dir = (p.implied_direction || "FLAT").toLowerCase();
        const badgeLabel =
          dir === "up" ? "▲ UP" : dir === "down" ? "▼ DOWN" : "• FLAT";
        const pUpPct = Math.round(Number(p.implied_p_up ?? 0.5) * 100);
        const barFill = dir === "down" ? "down" : "up";
        const band = `${fmtSignedPct(p.mu_pct, 2)} ± ${Number(p.sigma_pct).toFixed(2)}%`;

        return `
          <article class="pred-card" style="border-top-color:${escapeHtml(p.color || "#38bdf8")}">
            <div class="pred-card-head">
              <div>
                <div class="pred-model-name">${escapeHtml(p.display_name)}</div>
                <span class="pred-model-id">${escapeHtml(p.model_id)}</span>
              </div>
              <span class="dir-badge ${dir}">${badgeLabel}</span>
            </div>
            <div class="band-headline">${escapeHtml(band)}</div>
            <div>
              <div class="conf-row">
                <span>Implied p(UP) <strong class="mono">${pUpPct}%</strong></span>
                <span class="mono">${p.crps != null ? `CRPS ${Number(p.crps).toFixed(3)}` : "±1σ (~68.3%)"}</span>
              </div>
              <div class="conf-bar-track">
                <div class="conf-bar-fill ${barFill}" style="width:${Math.min(100, Math.max(0, pUpPct))}%"></div>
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
      tbody.innerHTML = '<tr><td colspan="9" class="empty-cell">No trading sessions recorded yet.</td></tr>';
      return;
    }

    tbody.innerHTML = rows
      .map((row) => {
        let actualHtml = '<span class="dir-badge pending">PENDING</span>';
        if (row.status === "SETTLED" && row.actual_pct_change != null) {
          const val = Number(row.actual_pct_change);
          const cls = val > 0 ? "up" : val < 0 ? "down" : "flat";
          const arrow = val > 0 ? "▲" : val < 0 ? "▼" : "•";
          actualHtml = `<span class="dir-badge ${cls}">${arrow} ${fmtSignedPct(val, 2)}</span>`;
        }

        const slotCells = SLOT_ORDER.map((sid) => {
          const p = row.predictions?.[sid];
          if (!p) return '<td class="mono">—</td>';
          const chipCls =
            row.status !== "SETTLED"
              ? "pending"
              : p.in_1sigma
                ? "in-band"
                : "out-band";
          const mark = row.status !== "SETTLED" ? "" : p.in_1sigma ? " ✓" : " ✗";
          const tip = [
            p.reason || "",
            p.crps != null ? `CRPS: ${Number(p.crps).toFixed(3)}` : "",
          ]
            .filter(Boolean)
            .join(" | ");
          return `
            <td title="${escapeHtml(tip)}">
              <span class="call-chip ${chipCls}">${fmtSignedPct(p.mu_pct, 2)} ± ${Number(p.sigma_pct).toFixed(2)}${mark}</span>
            </td>
          `;
        }).join("");

        const shortSha = row.packet_sha256 ? `${row.packet_sha256.slice(0, 10)}…` : "—";
        return `
          <tr>
            <td class="mono"><strong>#${escapeHtml(row.day_number ?? "—")}</strong></td>
            <td class="mono">${escapeHtml(row.trade_date)}</td>
            <td class="num">${fmtSignedPct(row.premarket_pct, 2)}</td>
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
    if (m.premarket_loop) $("method-loop").textContent = m.premarket_loop;
    if (m.continuous_output) $("method-output").textContent = m.continuous_output;
    if (m.crps_scoring) $("method-crps").textContent = m.crps_scoring;
  }

  function bindSortButtons() {
    document.querySelectorAll(".sort-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        currentSort = btn.dataset.sort || "crps";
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
      initErrorBarSelector(currentData);
      renderErrorBarChart(currentData);
      renderLeaderboard(currentData);
      renderTrajectoryChart(currentData);
      renderLatest(currentData);
      renderHistory(currentData);
      renderMethodology(currentData);
    } catch (err) {
      const banner = $("load-error");
      banner.classList.remove("hidden");
      banner.textContent =
        `Unable to load scoreboard data (${err.message}). ` +
        "Serve the site directory over HTTP (e.g., `python3 -m http.server --directory site 8765`).";
    }
  }

  document.addEventListener("DOMContentLoaded", init);
})();
