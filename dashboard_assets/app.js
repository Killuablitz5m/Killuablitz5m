(function () {
  "use strict";

  const nf2 = new Intl.NumberFormat("id-ID", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const nf0 = new Intl.NumberFormat("id-ID", { maximumFractionDigits: 0 });
  const nf1 = new Intl.NumberFormat("id-ID", { minimumFractionDigits: 1, maximumFractionDigits: 1 });

  let selectedRange = 30;
  let autoRefresh = true;
  let inFlight = false;
  let fetchQueued = false;
  let lastData = null;
  let timerId = null;
  let lastFetchMs = 0;

  const $ = (id) => document.getElementById(id);

  function fmtUsc(val, signed) {
    if (val === null || val === undefined || Number.isNaN(val)) return "—";
    const num = Number(val);
    const sign = signed ? (num > 0 ? "+" : num < 0 ? "-" : "") : (num < 0 ? "-" : "");
    return `${sign}${nf2.format(Math.abs(num))} USC`;
  }

  function fmtUsdApprox(val, divisor, signed) {
    if (val === null || val === undefined || Number.isNaN(val)) return "—";
    const usd = Number(val) / (divisor || 100);
    const sign = signed ? (usd > 0 ? "+" : usd < 0 ? "-" : "") : (usd < 0 ? "-" : "");
    return `≈ ${sign}$${nf2.format(Math.abs(usd))}`;
  }

  function fmtPrice(val) {
    if (val === null || val === undefined || Number.isNaN(val)) return "—";
    return `$${nf2.format(Number(val))}`;
  }

  function fmtSignedPrice(val) {
    if (val === null || val === undefined || Number.isNaN(val)) return "—";
    const num = Number(val);
    const sign = num > 0 ? "+" : num < 0 ? "-" : "";
    return `${sign}$${nf2.format(Math.abs(num))}`;
  }

  function signClass(val) {
    if (val === null || val === undefined || Number.isNaN(val)) return "";
    const n = Number(val);
    if (n > 0) return "pos";
    if (n < 0) return "neg";
    return "";
  }

  function esc(str) {
    if (str === null || str === undefined) return "—";
    return String(str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function sideLabel(s) {
    if (!s || s === "0" || s === 0) return "—";
    if (s === 1 || String(s).toLowerCase() === "buy") return "BUY";
    if (s === -1 || String(s).toLowerCase() === "sell") return "SELL";
    return String(s).toUpperCase();
  }

  function setLockedOverlay(message) {
    const alertEl = $("alert-banner");
    alertEl.className = "alert-banner is-error";
    alertEl.textContent = message || "Sesi dashboard berakhir. Kirim /dashboard ke bot Telegram untuk link login baru.";
    autoRefresh = false;
    updateAutoBtn();
  }

  function updateAutoBtn() {
    const btn = $("btn-auto");
    const lbl = $("auto-label");
    btn.setAttribute("aria-pressed", String(autoRefresh));
    btn.classList.toggle("is-active", autoRefresh);
    lbl.textContent = autoRefresh ? "Auto 10d: ON" : "Auto 10d: OFF";
  }

  async function fetchDashboard() {
    if (inFlight) {
      // e.g. user tapped another range while a refresh was running:
      // run exactly one follow-up fetch with the newest selection.
      fetchQueued = true;
      return;
    }
    inFlight = true;
    const btn = $("btn-refresh");
    const rLabel = $("refresh-label");
    btn.disabled = true;
    rLabel.textContent = "Memuat…";

    try {
      const resp = await fetch(`/api/dashboard?range=${encodeURIComponent(selectedRange)}`, {
        method: "GET",
        credentials: "same-origin",
        cache: "no-store",
      });
      if (resp.status === 401) {
        setLockedOverlay("Sesi tidak valid atau kedaluwarsa. Kirim /dashboard ke bot Telegram untuk login kembali.");
        return;
      }
      const data = await resp.json();
      if (!resp.ok) {
        throw new Error(data.message || data.error || `HTTP ${resp.status}`);
      }
      lastData = data;
      lastFetchMs = Date.now();
      renderAll(data);
    } catch (err) {
      const alertEl = $("alert-banner");
      alertEl.className = "alert-banner is-error";
      alertEl.textContent = `Gagal mengambil data dashboard: ${err.message || err}`;
    } finally {
      inFlight = false;
      btn.disabled = false;
      rLabel.textContent = "Muat Ulang";
      if (fetchQueued) {
        fetchQueued = false;
        fetchDashboard();
      }
    }
  }

  function renderAll(d) {
    // Preview banner
    const prevEl = $("preview-banner");
    prevEl.classList.toggle("hidden", !d.is_preview);

    // Errors / Stale banner
    const alertEl = $("alert-banner");
    const msgs = [];
    if (d.errors && d.errors.length) {
      d.errors.forEach((e) => msgs.push(`[${e.source}] ${e.message}`));
    }
    const src = d.source || {};
    const staleTags = [];
    if (src.account_stale) staleTags.push("akun");
    if (src.snapshot_stale) staleTags.push("snapshot");
    if (src.deals_stale) staleTags.push("riwayat deal");
    if (staleTags.length) {
      msgs.push(`Menggunakan data cache (stale) untuk: ${staleTags.join(", ")}.`);
    }
    if (msgs.length) {
      alertEl.className = d.errors && d.errors.length ? "alert-banner is-error" : "alert-banner";
      alertEl.textContent = msgs.join(" • ");
    } else {
      alertEl.className = "alert-banner hidden";
      alertEl.textContent = "";
    }

    // Header
    const bot = d.bot || {};
    const mkt = d.market || {};
    const acct = d.account || {};
    const modeChip = $("chip-mode");
    modeChip.className = `chip ${bot.dry_run ? "chip-dry" : "chip-live"}`;
    modeChip.innerHTML = `<span class="dot dot-pulse"></span><span>${esc(bot.mode_label || "LIVE")}</span>`;

    const freshMap = {
      live: { cls: "chip-ok", txt: "Market: Tick Live" },
      delayed: { cls: "chip-warn", txt: "Market: Tertunda" },
      stale: { cls: "chip-warn", txt: "Market: Stale" },
      waiting: { cls: "chip-warn", txt: "Market: Menunggu Tick" },
      closed: { cls: "chip", txt: "Market: Tutup (Weekend)" },
    };
    const fm = freshMap[mkt.freshness] || freshMap.waiting;
    const mktChip = $("chip-market");
    mktChip.className = `chip ${fm.cls}`;
    mktChip.textContent = fm.txt;

    $("chip-account").textContent = `Exness • ${acct.account_type || "Standard Cent"}`;
    $("last-updated").textContent = `Diperbarui: ${d.generated_at_wib || "—"}`;

    // Hero KPI Cards
    const div = acct.usd_divisor || 100;
    $("hero-balance").textContent = fmtUsc(acct.balance, false);
    $("hero-balance-usd").textContent = fmtUsdApprox(acct.balance, div, false);
    $("hero-equity").textContent = fmtUsc(acct.equity, false);
    $("hero-equity-usd").textContent = fmtUsdApprox(acct.equity, div, false);

    const flEl = $("hero-floating");
    flEl.textContent = fmtUsc(acct.floating_pnl, true);
    flEl.className = `kpi-val num ${signClass(acct.floating_pnl)}`;
    $("hero-floating-usd").textContent = fmtUsdApprox(acct.floating_pnl, div, true);
    const flTag = $("tag-floating");
    if (acct.floating_pnl !== null && acct.floating_pnl !== undefined) {
      flTag.textContent = acct.floating_pnl_derived ? "Turunan" : "Broker";
      flTag.classList.remove("hidden");
    } else {
      flTag.classList.add("hidden");
    }

    $("hero-free-margin").textContent = fmtUsc(acct.free_margin, false);
    $("hero-free-margin-usd").textContent = fmtUsdApprox(acct.free_margin, div, false);

    $("hero-margin-level").textContent = acct.margin_level !== null && acct.margin_level !== undefined
      ? `${nf2.format(acct.margin_level)}%` : "—";
    $("hero-used-margin").textContent = `Terpakai: ${fmtUsc(acct.used_margin, false)}`;
    const mlTag = $("tag-ml");
    if (acct.margin_level !== null && acct.margin_level !== undefined && acct.margin_level_derived) {
      mlTag.textContent = "Turunan";
      mlTag.classList.remove("hidden");
    } else {
      mlTag.classList.add("hidden");
    }

    // Market & Account Details
    $("mkt-title").textContent = `${mkt.symbol || "XAUUSD"} ${mkt.timeframe || "M5"} — Harga & Spread`;
    $("mkt-sub").textContent = mkt.freshness === "closed"
      ? `Market tutup — bar terakhir ${mkt.last_bar_wib || "—"}`
      : (mkt.last_tick_wib ? `Tick terakhir ${mkt.last_tick_wib}` : "Menunggu tick harga…");
    $("mkt-bid").textContent = fmtPrice(mkt.bid);
    $("mkt-ask").textContent = fmtPrice(mkt.ask);
    $("mkt-spread").textContent = mkt.spread !== null && mkt.spread !== undefined
      ? `${fmtPrice(mkt.spread)} / ${fmtPrice(mkt.spread_cap)}` : `— / ${fmtPrice(mkt.spread_cap)}`;

    const spChip = $("chip-spread");
    if (mkt.spread_ok === true) {
      spChip.className = "chip chip-ok";
      spChip.textContent = "Spread Aman";
    } else if (mkt.spread_ok === false) {
      spChip.className = "chip chip-live";
      spChip.textContent = "Spread Melebihi Batas";
    } else {
      spChip.className = "chip";
      spChip.textContent = mkt.freshness === "closed" ? "Spread Terakhir" : "Menunggu Spread";
    }

    $("mkt-tick-time").textContent = mkt.last_tick_wib || "—";
    $("mkt-bar-time").textContent = mkt.last_bar_wib || "—";
    $("bot-lot").textContent = bot.lot !== null && bot.lot !== undefined ? nf2.format(bot.lot) : "—";

    $("acct-type-sub").textContent = `${acct.account_type || "Standard Cent"} (${acct.currency || "USC"})`;
    $("acct-status-chip").textContent = acct.status ? `Status: ${acct.status}` : "Status: —";
    $("acct-id").textContent = "Exness";
    $("acct-currency").textContent = acct.currency || "—";
    $("acct-leverage").textContent = acct.leverage || "—";
    $("acct-used-margin").textContent = acct.used_margin !== null && acct.used_margin !== undefined
      ? `${fmtUsc(acct.used_margin, false)}${acct.used_margin_derived ? " (turunan)" : ""}` : "—";
    $("acct-credit").textContent = acct.credit !== null && acct.credit !== undefined
      ? fmtUsc(acct.credit, false) : "—";
    $("bot-uptime-trades").textContent = `${bot.uptime_label || "—"} / ${bot.trades_today ?? "—"} trade`;

    // Open Positions
    renderPositions(d.positions || [], div);

    // Performance & Range
    $("perf-period-label").textContent = `Periode: ${(d.range && d.range.label) || "—"}`;
    renderPerformance(d.performance || {}, div);

    // Calendar & Breakdowns
    renderCalendar(d.calendar || {}, div);
    renderBreakdowns(d.breakdowns || {});

    // Recent Trades
    renderTrades(d.recent_trades || {});

    // Diagnostics
    renderDiagnostics(bot);

    // Charts
    drawCandlesChart(d.candles || {});
    drawEquityChart(d.equity_curve || {});
    drawDailyChart(d.daily_pnl || []);
  }

  function renderPositions(positions, div) {
    const chip = $("pos-count-chip");
    const box = $("positions-container");
    chip.textContent = `${positions.length} Terbuka`;
    if (!positions.length) {
      box.innerHTML = `<div class="flat-box"><strong>Flat — Tidak ada posisi terbuka</strong><div class="panel-sub">Bot sedang menunggu sinyal scout valid.</div></div>`;
      return;
    }

    box.innerHTML = positions.map((p) => {
      const isBuy = String(p.side).toLowerCase() === "buy";
      const flCls = signClass(p.floating_pnl);
      const flBadge = (p.floating_pnl === null || p.floating_pnl === undefined)
        ? "—"
        : (p.floating_pnl_estimated ? "Estimasi" : "Broker");
      const rrText = p.remaining_rr !== null && p.remaining_rr !== undefined ? `1 : ${nf2.format(p.remaining_rr)}` : "—";
      const tsText = p.time_stop_bars ? `${p.bars_open ?? 0} / ${p.time_stop_bars} bar` : (p.bars_open !== null && p.bars_open !== undefined ? `${p.bars_open} bar (tanpa TS)` : "—");
      return `
        <div class="pos-box">
          <div class="panel-head pos-head">
            <div class="brand-row">
              <span class="side-pill ${isBuy ? "side-buy" : "side-sell"}">${esc(sideLabel(p.side))}</span>
              <strong>${esc(p.symbol)}</strong>
              <span class="num muted">Lot ${p.lot !== null && p.lot !== undefined ? nf2.format(p.lot) : "—"}</span>
              ${p.virtual ? '<span class="tag-mini">DRY RUN</span>' : ""}
            </div>
            <div class="pos-float">
              <div class="num pos-float-val ${flCls}">${fmtUsc(p.floating_pnl, true)}</div>
              <div class="num muted pos-float-sub">${fmtUsdApprox(p.floating_pnl, div, true)} • ${flBadge}</div>
            </div>
          </div>
          <div class="kv-grid kv-grid-3">
            <div class="kv-item"><span class="kv-k">Entry</span><span class="kv-v num">${fmtPrice(p.entry_price)}</span></div>
            <div class="kv-item"><span class="kv-k">Harga Exit Sekarang</span><span class="kv-v num">${fmtPrice(p.current_price)}</span></div>
            <div class="kv-item"><span class="kv-k">Durasi</span><span class="kv-v num">${esc(p.duration_label || "—")}</span></div>
            <div class="kv-item"><span class="kv-k">TP</span><span class="kv-v num pos">${fmtPrice(p.tp)}</span></div>
            <div class="kv-item"><span class="kv-k">SL</span><span class="kv-v num neg">${fmtPrice(p.sl)}</span></div>
            <div class="kv-item"><span class="kv-k">Sisa R:R</span><span class="kv-v num">${rrText}</span></div>
            <div class="kv-item"><span class="kv-k">Jarak ke TP</span><span class="kv-v num">${fmtSignedPrice(p.dist_to_tp_price)} (${fmtUsc(p.dist_to_tp_usc, true)})</span></div>
            <div class="kv-item"><span class="kv-k">Jarak ke SL</span><span class="kv-v num">${fmtSignedPrice(p.dist_to_sl_price)} (${fmtUsc(p.dist_to_sl_usc, true)})</span></div>
            <div class="kv-item"><span class="kv-k">Scout / Time Stop</span><span class="kv-v">${esc(p.scout || "unknown")}${p.reason ? ` (${esc(p.reason)})` : ""} • ${tsText}</span></div>
          </div>
        </div>
      `;
    }).join("");
  }

  function renderPerformance(m, div) {
    const pfText = m.profit_factor_infinite ? "∞" : (m.profit_factor !== null && m.profit_factor !== undefined ? nf2.format(m.profit_factor) : "—");
    const wrText = m.win_rate !== null && m.win_rate !== undefined ? `${nf1.format(m.win_rate)}%` : "—";
    const wlb = (m.wins !== null && m.wins !== undefined) ? `${m.wins}W / ${m.losses}L / ${m.breakeven}BE` : "—";
    const streak = m.current_streak || { type: "none", label: "—" };
    const streakCls = streak.type === "win" ? "pos" : streak.type === "loss" ? "neg" : "";

    const items = [
      { k: "Net PnL", v: fmtUsc(m.net_pnl, true), sub: fmtUsdApprox(m.net_pnl, div, true), cls: signClass(m.net_pnl) },
      { k: "Gross Profit", v: fmtUsc(m.gross_profit, true), sub: fmtUsdApprox(m.gross_profit, div, true), cls: m.gross_profit > 0 ? "pos" : "" },
      { k: "Gross Loss", v: m.gross_loss !== null && m.gross_loss !== undefined ? fmtUsc(-Math.abs(m.gross_loss), m.gross_loss > 0) : "—", sub: m.gross_loss !== null && m.gross_loss !== undefined ? fmtUsdApprox(-Math.abs(m.gross_loss), div, m.gross_loss > 0) : "—", cls: m.gross_loss > 0 ? "neg" : "" },
      { k: "Profit Factor", v: pfText, sub: `Win Rate ${wrText}`, cls: "" },
      { k: "Total Trade", v: m.trades !== null && m.trades !== undefined ? nf0.format(m.trades) : "—", sub: wlb, cls: "" },
      { k: "Rata-rata Menang", v: fmtUsc(m.avg_win, true), sub: "per trade profit", cls: signClass(m.avg_win) },
      { k: "Rata-rata Kalah", v: fmtUsc(m.avg_loss, true), sub: "per trade loss", cls: signClass(m.avg_loss) },
      { k: "Expectancy", v: fmtUsc(m.expectancy, true), sub: "rata-rata / trade", cls: signClass(m.expectancy) },
      { k: "Trade Terbaik", v: fmtUsc(m.best_trade, true), sub: "single close", cls: signClass(m.best_trade) },
      { k: "Trade Terburuk", v: fmtUsc(m.worst_trade, true), sub: "single close", cls: signClass(m.worst_trade) },
      { k: "Max Drawdown (Closed)", v: m.max_drawdown !== null && m.max_drawdown !== undefined ? fmtUsc(-Math.abs(m.max_drawdown), m.max_drawdown > 0) : "—", sub: `Streak: ${streak.label}`, cls: m.max_drawdown > 0 ? "neg" : streakCls },
      { k: "Hari Ini / Minggu / Bulan", v: `${fmtUsc(m.today_pnl, true)}`, sub: `Minggu: ${fmtUsc(m.week_pnl, true)} | Bulan: ${fmtUsc(m.month_pnl, true)}`, cls: signClass(m.today_pnl) },
    ];

    $("perf-kpi-grid").innerHTML = items.map((it) => `
      <div class="mini-stat">
        <div class="kv-k">${esc(it.k)}</div>
        <div class="kv-v num ${it.cls}">${esc(it.v)}</div>
        <div class="kv-k num">${esc(it.sub)}</div>
      </div>
    `).join("");
  }

  function renderCalendar(cal, div) {
    $("cal-title").textContent = `Kalender Profit — ${cal.month_name || ""} ${cal.year || ""}`;
    if (cal.unavailable) {
      $("cal-sub").textContent = "Data kalender tidak tersedia saat ini";
      $("cal-total-chip").textContent = "—";
      $("cal-grid").innerHTML = "";
      return;
    }
    $("cal-sub").textContent = `${cal.win_days ?? 0} hari plus / ${cal.loss_days ?? 0} hari minus • ${cal.total_trades ?? 0} trade`;
    const totChip = $("cal-total-chip");
    totChip.textContent = `${fmtUsc(cal.total_pnl, true)} (${fmtUsdApprox(cal.total_pnl, div, true)})`;
    totChip.className = `chip ${cal.total_pnl > 0 ? "chip-ok" : cal.total_pnl < 0 ? "chip-live" : ""}`;

    const cells = [];
    const offset = Number(cal.first_weekday || 0);
    for (let i = 0; i < offset; i++) {
      cells.push('<div class="cal-cell is-empty" aria-hidden="true"></div>');
    }
    (cal.days || []).forEach((d) => {
      const hasTrades = d.trades > 0 && d.pnl !== null;
      const cls = [
        "cal-cell",
        d.day === cal.today_day ? "is-today" : "",
        hasTrades && d.pnl > 0 ? "is-pos" : "",
        hasTrades && d.pnl < 0 ? "is-neg" : "",
      ].filter(Boolean).join(" ");
      const pnlStr = hasTrades ? `${d.pnl > 0 ? "+" : d.pnl < 0 ? "-" : ""}${nf1.format(Math.abs(d.pnl))}` : "—";
      const pnlCls = hasTrades ? signClass(d.pnl) : "muted";
      cells.push(`
        <div class="${cls}">
          <div class="cal-day num">${d.day}</div>
          <div class="cal-pnl num ${pnlCls}">${pnlStr}</div>
          <div class="cal-cnt num">${d.trades > 0 ? `${d.trades}x` : ""}</div>
        </div>
      `);
    });
    $("cal-grid").innerHTML = cells.join("");
  }

  function renderBreakdowns(bd) {
    const sections = [
      { title: "BUY vs SELL", rows: bd.by_side || [], fmtKey: (k) => k === "unknown" ? "unknown" : k.toUpperCase() },
      { title: "Per Simbol", rows: bd.by_symbol || [], fmtKey: (k) => k },
      { title: "Per Scout (Teridentifikasi)", rows: bd.by_scout || [], fmtKey: (k) => k },
    ];
    $("breakdowns-container").innerHTML = sections.map((sec) => {
      if (!sec.rows.length) {
        return `<div class="bd-block"><h4>${esc(sec.title)}</h4><div class="muted">Belum ada data trade pada periode ini.</div></div>`;
      }
      const rowsHtml = sec.rows.map((r) => {
        const wr = r.win_rate !== null && r.win_rate !== undefined ? `${nf0.format(r.win_rate)}%` : "—";
        return `
          <div class="bd-row">
            <div><strong>${esc(sec.fmtKey(r.key))}</strong> <span class="muted num">(${r.trades} trade • WR ${wr})</span></div>
            <div class="num strong-num ${signClass(r.net_pnl)}">${fmtUsc(r.net_pnl, true)}</div>
          </div>
        `;
      }).join("");
      return `<div class="bd-block"><h4>${esc(sec.title)}</h4><div class="bd-list">${rowsHtml}</div></div>`;
    }).join("");
  }

  function renderTrades(recent) {
    const items = recent.items || [];
    $("trades-count-chip").textContent = `${recent.total_in_range ?? items.length} Trade`;
    if (!items.length) {
      $("trades-tbody").innerHTML = `<tr><td colspan="10" class="muted">Belum ada riwayat close trade pada periode ini.</td></tr>`;
      $("trades-cards").innerHTML = `<div class="flat-box">Belum ada riwayat close trade pada periode ini.</div>`;
      return;
    }

    $("trades-tbody").innerHTML = items.map((t) => {
      const scoutStr = t.scout && t.scout !== "unknown"
        ? `${t.scout}${t.reason ? ` (${t.reason})` : ""}`
        : (t.reason || "unknown");
      return `
        <tr>
          <td class="num">${esc(t.close_time_wib || "—")}</td>
          <td class="num">${esc(t.open_time_wib || "—")}</td>
          <td>${esc(t.symbol || "—")}</td>
          <td><span class="side-pill ${t.side === "buy" ? "side-buy" : t.side === "sell" ? "side-sell" : ""}">${esc(sideLabel(t.side))}</span></td>
          <td class="num">${t.lot !== null && t.lot !== undefined ? nf2.format(t.lot) : "—"}</td>
          <td class="num">${fmtPrice(t.entry_price)}</td>
          <td class="num">${fmtPrice(t.exit_price)}</td>
          <td class="num strong-num ${signClass(t.pnl)}">${fmtUsc(t.pnl, true)}</td>
          <td class="num">${esc(t.duration_label || "—")}</td>
          <td>${esc(scoutStr)}</td>
        </tr>
      `;
    }).join("");

    $("trades-cards").innerHTML = items.map((t) => {
      const scoutStr = t.scout && t.scout !== "unknown"
        ? `${t.scout}${t.reason ? ` (${t.reason})` : ""}`
        : (t.reason || "unknown");
      return `
        <div class="trade-card">
          <div class="trade-card-top">
            <div>
              <span class="side-pill ${t.side === "buy" ? "side-buy" : t.side === "sell" ? "side-sell" : ""}">${esc(sideLabel(t.side))}</span>
              <strong>${esc(t.symbol || "—")}</strong>
              <span class="muted num">Lot ${t.lot !== null && t.lot !== undefined ? nf2.format(t.lot) : "—"}</span>
            </div>
            <div class="num strong-num ${signClass(t.pnl)}">${fmtUsc(t.pnl, true)}</div>
          </div>
          <div class="trade-card-meta">
            <div><span class="kv-k">Close:</span> <span class="num">${esc(t.close_time_wib || "—")}</span></div>
            <div><span class="kv-k">Open:</span> <span class="num">${esc(t.open_time_wib || "—")}</span></div>
            <div><span class="kv-k">Entry / Exit:</span> <span class="num">${fmtPrice(t.entry_price)} → ${fmtPrice(t.exit_price)}</span></div>
            <div><span class="kv-k">Durasi / Scout:</span> <span class="num">${esc(t.duration_label || "—")}</span> • ${esc(scoutStr)}</div>
          </div>
        </div>
      `;
    }).join("");
  }

  function renderDiagnostics(bot) {
    const d = bot.diagnostics || {};
    $("diag-summary").textContent = bot.strategy_summary || bot.strategy_name || "—";
    $("diag-history-chip").textContent = `History: ${d.history_bars ?? bot.history_bars ?? 0} / ${d.min_history_bars ?? "—"} bar`;

    const regLabel = d.fractal_regime === 1 ? "BULL" : d.fractal_regime === -1 ? "BEAR" : "—";
    const emaLabel = `EMA${d.ema_fast_period || 10} / EMA${d.ema_slow_period || 20}`;
    const titleEl = document.querySelector(".panel-title-chart");
    if (titleEl) titleEl.textContent = `Chart XAUUSD M5 (${emaLabel.replace(" / ", " / ")})`;
    const legFast = document.querySelector(".legend-ema-fast");
    if (legFast) legFast.textContent = `EMA${d.ema_fast_period || 10}`;
    const legSlow = document.querySelector(".legend-ema-slow");
    if (legSlow) legSlow.textContent = `EMA${d.ema_slow_period || 20}`;
    const items = [
      { k: "Strategi", v: bot.strategy_name || "—" },
      ...(d.regime ? [{ k: "Regime / Gate", v: `${d.regime} — boleh ${(d.gate_allowed || []).join("+") || "TIDAK ADA"}${(d.gate_blocked || []).length ? `, blokir ${d.gate_blocked.join("+")}` : ""}` }] : []),
      { k: emaLabel, v: d.ema10 && d.ema20 ? `${fmtPrice(d.ema10)} / ${fmtPrice(d.ema20)}` : "—" },
      ...(d.ema200 ? [{ k: "EMA200 (filter)", v: fmtPrice(d.ema200) }] : []),
      ...(d.adx14 !== null && d.adx14 !== undefined ? [{ k: "ADX14 / ATR ratio / Width ratio", v: `${nf2.format(d.adx14)} / ${nf2.format(d.atr_ratio || 0)} / ${nf2.format(d.width_ratio || 0)}` }] : []),
      { k: "ATR(12)", v: d.atr12 ? fmtPrice(d.atr12) : "—" },
      { k: "Sinyal EMA Cross", v: sideLabel(d.ema_side) },
      { k: "Sinyal SMC CHoCH", v: sideLabel(d.smc_side) },
      { k: "Sinyal Fractal / Regime", v: `${sideLabel(d.fractal_side)} / ${regLabel}` },
      { k: "Fractal Pressure / Thr", v: (d.fractal_pressure !== null && d.fractal_pressure !== undefined) ? `${nf2.format(d.fractal_pressure)} / ±${nf2.format(d.fractal_thr)}` : "—" },
      { k: "Fractal Dim / Trendline", v: (d.fractal_dim !== null && d.fractal_dim !== undefined) ? `${nf2.format(d.fractal_dim)} / ${fmtPrice(d.fractal_trendline)}` : "—" },
      ...(d.premiumdiscount_side !== undefined ? [
        { k: "Scout PremiumDiscount", v: sideLabel(d.premiumdiscount_side) },
        { k: "Scout Stochastic", v: sideLabel(d.stochastic_side) },
        { k: "Scout SNRBreakout", v: sideLabel(d.snrbreakout_side) },
        { k: "Scout Retest", v: sideLabel(d.retest_side) },
        { k: "Scout iFVG", v: sideLabel(d.ifvg_side) },
        { k: "Scout KeltnerBO", v: sideLabel(d.keltnerbo_side) },
        ...(d.atr14 ? [{ k: "ATR(14)", v: fmtPrice(d.atr14) }] : []),
      ] : []),
      { k: "Status Diagnostik", v: d.error ? d.error : (d.available ? "Aktif" : "Menunggu bar") },
    ];

    $("diag-grid").innerHTML = items.map((it) => `
      <div class="kv-item">
        <span class="kv-k">${esc(it.k)}</span>
        <span class="kv-v num">${esc(it.v)}</span>
      </div>
    `).join("");
  }

  // -------------------------------------------------------------------------
  // Canvas Charts
  // -------------------------------------------------------------------------
  function prepCanvas(canvas) {
    const rect = canvas.parentElement.getBoundingClientRect();
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const w = Math.max(240, Math.floor(rect.width));
    const h = Math.max(160, Math.floor(rect.height));
    if (canvas.width !== w * dpr || canvas.height !== h * dpr) {
      canvas.width = w * dpr;
      canvas.height = h * dpr;
    }
    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);
    return { ctx, w, h };
  }

  function drawEmptyCanvas(ctx, w, h, msg) {
    ctx.fillStyle = "#6b76a3";
    ctx.font = "12px -apple-system, BlinkMacSystemFont, sans-serif";
    ctx.textAlign = "center";
    ctx.fillText(msg, w / 2, h / 2);
  }

  function drawCandlesChart(cData, hoverIdx) {
    const canvas = $("canvas-candles");
    const { ctx, w, h } = prepCanvas(canvas);
    const bars = cData.items || [];
    if (!bars.length) {
      drawEmptyCanvas(ctx, w, h, "Data candle belum tersedia dari Exness");
      return;
    }

    const pad = { l: 10, r: 64, t: 16, b: 24 };
    const pw = w - pad.l - pad.r;
    const ph = h - pad.t - pad.b;

    const prices = [];
    bars.forEach((b) => {
      prices.push(b.high, b.low);
      if (b.ema10) prices.push(b.ema10);
      if (b.ema20) prices.push(b.ema20);
    });
    if (cData.bid) prices.push(cData.bid);
    const mk = cData.markers;
    if (mk) {
      if (mk.entry) prices.push(mk.entry);
      if (mk.tp) prices.push(mk.tp);
      if (mk.sl) prices.push(mk.sl);
    }

    let minP = Math.min(...prices);
    let maxP = Math.max(...prices);
    const span = Math.max(maxP - minP, 0.5);
    minP -= span * 0.08;
    maxP += span * 0.08;
    const toY = (p) => pad.t + ((maxP - p) / (maxP - minP)) * ph;

    // Gridlines
    ctx.strokeStyle = "rgba(50, 62, 110, 0.08)";
    ctx.lineWidth = 1;
    ctx.font = "10px -apple-system, BlinkMacSystemFont, sans-serif";
    ctx.fillStyle = "#6b76a3";
    ctx.textAlign = "left";
    for (let g = 0; g <= 4; g++) {
      const p = minP + ((maxP - minP) * g) / 4;
      const y = toY(p);
      ctx.beginPath();
      ctx.moveTo(pad.l, y);
      ctx.lineTo(w - pad.r, y);
      ctx.stroke();
      ctx.fillText(p.toFixed(2), w - pad.r + 5, y + 3);
    }

    // Horizontal markers: Bid, Entry, TP, SL
    function drawPriceLine(val, color, label, dashed) {
      if (!val) return;
      const y = toY(val);
      ctx.save();
      ctx.strokeStyle = color;
      ctx.lineWidth = 1.2;
      if (dashed) ctx.setLineDash([4, 4]);
      ctx.beginPath();
      ctx.moveTo(pad.l, y);
      ctx.lineTo(w - pad.r, y);
      ctx.stroke();
      ctx.fillStyle = color;
      ctx.fillRect(w - pad.r + 1, y - 8, pad.r - 3, 16);
      ctx.fillStyle = "#ffffff";
      ctx.font = "bold 9px -apple-system, BlinkMacSystemFont, sans-serif";
      ctx.fillText(`${label} ${val.toFixed(1)}`, w - pad.r + 3, y + 3);
      ctx.restore();
    }

    if (mk) {
      drawPriceLine(mk.tp, "#16805c", "TP", true);
      drawPriceLine(mk.sl, "#c2414b", "SL", true);
      drawPriceLine(mk.entry, "#8b7bd8", "IN", true);
    }
    if (cData.bid) {
      drawPriceLine(cData.bid, "#2f4f9f", "BID", false);
    }

    // Candles
    const step = pw / bars.length;
    const bodyW = Math.max(2, Math.min(8, step * 0.65));
    bars.forEach((b, i) => {
      const x = pad.l + (i + 0.5) * step;
      const up = b.close >= b.open;
      const col = up ? "#2f5fc4" : "#8b7bd8";
      ctx.strokeStyle = col;
      ctx.fillStyle = col;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(x, toY(b.high));
      ctx.lineTo(x, toY(b.low));
      ctx.stroke();
      const yO = toY(b.open);
      const yC = toY(b.close);
      const top = Math.min(yO, yC);
      const bh = Math.max(1.5, Math.abs(yC - yO));
      ctx.fillRect(x - bodyW / 2, top, bodyW, bh);
    });

    // EMA lines
    function drawLine(key, color) {
      ctx.strokeStyle = color;
      ctx.lineWidth = 1.5;
      ctx.beginPath();
      let started = false;
      bars.forEach((b, i) => {
        if (b[key] === null || b[key] === undefined) return;
        const x = pad.l + (i + 0.5) * step;
        const y = toY(b[key]);
        if (!started) { ctx.moveTo(x, y); started = true; }
        else ctx.lineTo(x, y);
      });
      ctx.stroke();
    }
    drawLine("ema10", "#2f4f9f");
    drawLine("ema20", "#9aa6d8");

    // Time axis
    ctx.fillStyle = "#6b76a3";
    ctx.font = "10px -apple-system, BlinkMacSystemFont, sans-serif";
    ctx.textAlign = "center";
    const tickCount = Math.min(5, bars.length);
    for (let t = 0; t < tickCount; t++) {
      const idx = Math.floor((t * (bars.length - 1)) / Math.max(1, tickCount - 1));
      const x = pad.l + (idx + 0.5) * step;
      ctx.fillText(bars[idx].time_wib || "", x, h - 6);
    }

    // Hover crosshair
    if (hoverIdx !== undefined && hoverIdx >= 0 && hoverIdx < bars.length) {
      const x = pad.l + (hoverIdx + 0.5) * step;
      ctx.strokeStyle = "rgba(47, 79, 159, 0.35)";
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(x, pad.t);
      ctx.lineTo(x, h - pad.b);
      ctx.stroke();
    }
  }

  function drawEquityChart(eqData) {
    const canvas = $("canvas-equity");
    const { ctx, w, h } = prepCanvas(canvas);
    const pts = eqData.points || [];
    if (!pts.length) {
      drawEmptyCanvas(ctx, w, h, "Belum ada close trade untuk kurva PnL.");
      return;
    }

    const pad = { l: 54, r: 12, t: 14, b: 22 };
    const pw = w - pad.l - pad.r;
    const ph = h - pad.t - pad.b;

    const vals = [0, ...pts.map((p) => p.cumulative_pnl)];
    let minV = Math.min(...vals);
    let maxV = Math.max(...vals);
    const span = Math.max(maxV - minV, 10);
    minV -= span * 0.12;
    maxV += span * 0.12;
    const toY = (v) => pad.t + ((maxV - v) / (maxV - minV)) * ph;

    // Zero baseline
    const y0 = toY(0);
    ctx.strokeStyle = "rgba(50, 62, 110, 0.18)";
    ctx.setLineDash([4, 4]);
    ctx.beginPath();
    ctx.moveTo(pad.l, y0);
    ctx.lineTo(w - pad.r, y0);
    ctx.stroke();
    ctx.setLineDash([]);

    // Y labels
    ctx.fillStyle = "#6b76a3";
    ctx.font = "10px -apple-system, BlinkMacSystemFont, sans-serif";
    ctx.textAlign = "right";
    [minV, 0, maxV].forEach((v) => {
      ctx.fillText(nf0.format(v), pad.l - 6, toY(v) + 3);
    });

    const coords = pts.map((p, i) => ({
      x: pad.l + (pts.length === 1 ? pw / 2 : (i / (pts.length - 1)) * pw),
      y: toY(p.cumulative_pnl),
      val: p.cumulative_pnl,
    }));

    // Gradient fill
    const lastVal = pts[pts.length - 1].cumulative_pnl;
    const lineCol = lastVal >= 0 ? "#2f4f9f" : "#c2414b";
    const grad = ctx.createLinearGradient(0, pad.t, 0, h - pad.b);
    grad.addColorStop(0, lastVal >= 0 ? "rgba(47, 79, 159, 0.16)" : "rgba(194, 65, 75, 0.14)");
    grad.addColorStop(1, "rgba(255, 255, 255, 0.0)");

    ctx.fillStyle = grad;
    ctx.beginPath();
    ctx.moveTo(coords[0].x, y0);
    coords.forEach((c) => ctx.lineTo(c.x, c.y));
    ctx.lineTo(coords[coords.length - 1].x, y0);
    ctx.closePath();
    ctx.fill();

    // Line
    ctx.strokeStyle = lineCol;
    ctx.lineWidth = 2;
    ctx.beginPath();
    coords.forEach((c, i) => (i === 0 ? ctx.moveTo(c.x, c.y) : ctx.lineTo(c.x, c.y)));
    ctx.stroke();

    // Dots
    coords.forEach((c) => {
      ctx.fillStyle = c.val >= 0 ? "#16805c" : "#c2414b";
      ctx.beginPath();
      ctx.arc(c.x, c.y, 2.5, 0, Math.PI * 2);
      ctx.fill();
    });
  }

  function drawDailyChart(days) {
    const canvas = $("canvas-daily");
    const { ctx, w, h } = prepCanvas(canvas);
    if (!days.length) {
      drawEmptyCanvas(ctx, w, h, "Belum ada data PnL harian pada periode ini.");
      return;
    }

    const pad = { l: 50, r: 10, t: 14, b: 24 };
    const pw = w - pad.l - pad.r;
    const ph = h - pad.t - pad.b;

    const vals = [0, ...days.map((d) => d.pnl)];
    let minV = Math.min(...vals);
    let maxV = Math.max(...vals);
    const span = Math.max(maxV - minV, 10);
    minV -= span * 0.1;
    maxV += span * 0.1;
    const toY = (v) => pad.t + ((maxV - v) / (maxV - minV)) * ph;
    const y0 = toY(0);

    ctx.strokeStyle = "rgba(50, 62, 110, 0.14)";
    ctx.beginPath();
    ctx.moveTo(pad.l, y0);
    ctx.lineTo(w - pad.r, y0);
    ctx.stroke();

    ctx.fillStyle = "#6b76a3";
    ctx.font = "10px -apple-system, BlinkMacSystemFont, sans-serif";
    ctx.textAlign = "right";
    [minV, 0, maxV].forEach((v) => ctx.fillText(nf0.format(v), pad.l - 6, toY(v) + 3));

    const step = pw / days.length;
    const bw = Math.max(4, Math.min(28, step * 0.62));
    days.forEach((d, i) => {
      const x = pad.l + (i + 0.5) * step - bw / 2;
      const yVal = toY(d.pnl);
      const top = Math.min(yVal, y0);
      const bh = Math.max(2, Math.abs(yVal - y0));
      ctx.fillStyle = d.pnl >= 0 ? "rgba(22, 128, 92, 0.78)" : "rgba(251, 113, 133, 0.85)";
      ctx.fillRect(x, top, bw, bh);

      if (days.length <= 14 || i % Math.ceil(days.length / 7) === 0) {
        ctx.fillStyle = "#6b76a3";
        ctx.textAlign = "center";
        ctx.fillText(d.label, x + bw / 2, h - 6);
      }
    });
  }

  // Interactive tooltips on hover / tap
  function wireChartHover() {
    const cCanvas = $("canvas-candles");
    const cTip = $("candle-tooltip");
    const onMoveCandle = (clientX) => {
      if (!lastData || !lastData.candles || !lastData.candles.items.length) return;
      const rect = cCanvas.getBoundingClientRect();
      const padL = 10, padR = 64;
      const pw = rect.width - padL - padR;
      const rel = clientX - rect.left - padL;
      const bars = lastData.candles.items;
      const idx = Math.max(0, Math.min(bars.length - 1, Math.floor((rel / pw) * bars.length)));
      const b = bars[idx];
      drawCandlesChart(lastData.candles, idx);
      cTip.classList.remove("hidden");
      cTip.innerHTML = `<div class="num"><strong>${esc(b.date_wib)}</strong></div>`
        + `<div class="num">O ${nf2.format(b.open)} H ${nf2.format(b.high)} L ${nf2.format(b.low)} C ${nf2.format(b.close)}</div>`
        + `<div class="num muted">EMA10 ${b.ema10 ? nf2.format(b.ema10) : "—"} • EMA20 ${b.ema20 ? nf2.format(b.ema20) : "—"}</div>`;
    };
    cCanvas.addEventListener("mousemove", (e) => onMoveCandle(e.clientX));
    cCanvas.addEventListener("touchstart", (e) => {
      if (e.touches && e.touches[0]) onMoveCandle(e.touches[0].clientX);
    }, { passive: true });
    cCanvas.addEventListener("touchmove", (e) => {
      if (e.touches && e.touches[0]) onMoveCandle(e.touches[0].clientX);
    }, { passive: true });
    cCanvas.addEventListener("mouseleave", () => {
      cTip.classList.add("hidden");
      if (lastData) drawCandlesChart(lastData.candles || {});
    });

    const eCanvas = $("canvas-equity");
    const eTip = $("equity-tooltip");
    const onMoveEquity = (clientX) => {
      const pts = lastData && lastData.equity_curve && lastData.equity_curve.points;
      if (!pts || !pts.length) return;
      const rect = eCanvas.getBoundingClientRect();
      const padL = 54, padR = 12;
      const pw = rect.width - padL - padR;
      const rel = Math.max(0, Math.min(pw, clientX - rect.left - padL));
      const idx = pts.length === 1 ? 0 : Math.round((rel / pw) * (pts.length - 1));
      const p = pts[idx];
      eTip.classList.remove("hidden");
      eTip.innerHTML = `<div class="num"><strong>${esc(p.time_wib)}</strong></div>`
        + `<div class="num ${signClass(p.cumulative_pnl)}">Kumulatif: ${fmtUsc(p.cumulative_pnl, true)}</div>`
        + `<div class="num ${signClass(p.trade_pnl)}">Trade: ${fmtUsc(p.trade_pnl, true)} (${esc(p.symbol || "")} ${esc(sideLabel(p.side))})</div>`;
    };
    eCanvas.addEventListener("mousemove", (e) => onMoveEquity(e.clientX));
    eCanvas.addEventListener("touchstart", (e) => {
      if (e.touches && e.touches[0]) onMoveEquity(e.touches[0].clientX);
    }, { passive: true });
    eCanvas.addEventListener("touchmove", (e) => {
      if (e.touches && e.touches[0]) onMoveEquity(e.touches[0].clientX);
    }, { passive: true });
    eCanvas.addEventListener("mouseleave", () => eTip.classList.add("hidden"));

    const dCanvas = $("canvas-daily");
    const dTip = $("daily-tooltip");
    const onMoveDaily = (clientX) => {
      const days = lastData && lastData.daily_pnl;
      if (!days || !days.length) return;
      const rect = dCanvas.getBoundingClientRect();
      const padL = 50, padR = 10;
      const pw = rect.width - padL - padR;
      const rel = Math.max(0, Math.min(pw - 1, clientX - rect.left - padL));
      const idx = Math.max(0, Math.min(days.length - 1, Math.floor((rel / pw) * days.length)));
      const d = days[idx];
      dTip.classList.remove("hidden");
      dTip.innerHTML = `<div class="num"><strong>${esc(d.label)}</strong> (${d.trades} trade)</div>`
        + `<div class="num ${signClass(d.pnl)}">${fmtUsc(d.pnl, true)}</div>`;
    };
    dCanvas.addEventListener("mousemove", (e) => onMoveDaily(e.clientX));
    dCanvas.addEventListener("touchstart", (e) => {
      if (e.touches && e.touches[0]) onMoveDaily(e.touches[0].clientX);
    }, { passive: true });
    dCanvas.addEventListener("touchmove", (e) => {
      if (e.touches && e.touches[0]) onMoveDaily(e.touches[0].clientX);
    }, { passive: true });
    dCanvas.addEventListener("mouseleave", () => dTip.classList.add("hidden"));
  }

  function startAutoTimer() {
    if (timerId) clearInterval(timerId);
    timerId = setInterval(() => {
      if (!autoRefresh || document.hidden) return;
      fetchDashboard();
    }, 10000);
  }

  function init() {
    document.querySelectorAll(".range-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const val = Number(btn.getAttribute("data-range"));
        if (![1, 7, 30, 90].includes(val) || val === selectedRange) return;
        selectedRange = val;
        document.querySelectorAll(".range-btn").forEach((b) => {
          const active = Number(b.getAttribute("data-range")) === selectedRange;
          b.classList.toggle("is-active", active);
          b.setAttribute("aria-pressed", String(active));
        });
        fetchDashboard();
      });
    });

    $("btn-refresh").addEventListener("click", () => fetchDashboard());
    $("btn-auto").addEventListener("click", () => {
      autoRefresh = !autoRefresh;
      updateAutoBtn();
    });

    document.addEventListener("visibilitychange", () => {
      if (!document.hidden && autoRefresh && Date.now() - lastFetchMs > 9500) {
        fetchDashboard();
      }
    });

    window.addEventListener("resize", () => {
      if (!lastData) return;
      drawCandlesChart(lastData.candles || {});
      drawEquityChart(lastData.equity_curve || {});
      drawDailyChart(lastData.daily_pnl || []);
    });

    wireChartHover();
    updateAutoBtn();
    fetchDashboard();
    startAutoTimer();
  }

  document.addEventListener("DOMContentLoaded", init);
})();
