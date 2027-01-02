    const FRONTEND_MIN_AVG_VOLUME = 500000;
    const FRONTEND_MIN_TURNOVER_MIO_EUR = 2;
    const STORAGE_WATCHLIST = 'alphapulse_watchlist_v1';
    const STORAGE_NOTES = 'alphapulse_notes_v1';
    const STORAGE_BUDGET = 'alphapulse_budget_v1';
    const STORAGE_RISK_EUR = 'alphapulse_risk_eur_v1';

    let allStocks = [];
    let sectorRadarList = [];
    let themeRadarList = [];
    let temporaryThemeList = [];
    let regimeMarks = {};
    let coverageDiagnostics = null;
    let gexProxy = null;
    let decisionSchemaVersion = null;
    let currentFilteredStocks = [];
    let marketRegimeLabel = '—';
    let eurUsdRate = null;
    let eurHkdRate = null;
    let eurKrwRate = null;
    let eurSekRate = null;
    let fxRatesMeta = null;
    let selectedRatings = new Set();
    let selectedStrategies = new Set();
    let selectedStatuses = new Set();
    let selectedTags = new Set();
    let selectedSector = '';
    let selectedIndustry = '';
    let onlyWatchlist = false;
    let onlyShortCandidates = false;
    let onlyStocktwits = false;
    let onlyCatalyst = false;
    let onlyBuildup = false;
    let onlyWsb = false;
    let onlySec = false;
    let onlyDepot = false;
    let themes = [];
    let themeMap = new Map();
    const selectedThemes = new Set();
    const selectedActions = new Set();
    const selectedRegions = new Set();
    let safeCountCache = null;
    let onlySafeEntry = false;
    let onlyOutperformers = false;
    let onlyNearZone1 = false;
    let onlyCore = false;
    let onlyContrarian = false;
    let onlyTopConviction = false;
    let onlyEventCatalyst = false;
    let onlyNoRisk = false;
    let onlyActionableDecision = false;
    const selectedSetupStates = new Set();
    let activePreset = null;
    let sortKey = 'tech_score';
    let sortAsc = false;
    let currentModalStock = null;
    let modalDirection = 'long';

    const STORAGE_DEPOT = 'alphapulse_depot_v1';
    const STORAGE_COLS = 'alphapulse_cols_v1';
    const STORAGE_SIDE = 'alphapulse_side_v1';
    let watchlistSet = new Set(loadJsonStorage(STORAGE_WATCHLIST, []));
    let depotSet = new Set(loadJsonStorage(STORAGE_DEPOT, []));
    let hiddenCols = new Set(loadJsonStorage(STORAGE_COLS, []));
    let notesMap = loadJsonStorage(STORAGE_NOTES, {});
    let budgetAmount = Number(localStorage.getItem(STORAGE_BUDGET)) || 1500;
    let maxRiskEur = Number(localStorage.getItem(STORAGE_RISK_EUR)) || 100;

    const RATINGS = ['kaufen', 'halten', 'verkaufen'];
    const STRATEGIES = ['Wachstum', 'Turnaround', 'Cashflow', 'Dividende'];
    const ACTION_GREEN_MAX_ATR_ABOVE_ZONE = 0.25;
    const AKTIONEN = [
      { key: 'Handeln', cls: 'act-go', hint: 'Entscheidungsbox handelbar und Kurs in der Einstiegszone oder höchstens 0,25 ATR darüber' },
      { key: 'Warten', cls: 'act-wait', hint: 'Setup vorhanden, aber noch nicht handelbar' },
      { key: 'Kein Trade', cls: 'act-avoid', hint: 'Extended, Fehlausbruch oder kein Plan' },
      { key: 'Legacy, kein Plan', cls: 'act-avoid', hint: 'Keine decisionBox: alter Datenstand, kein Plan' }
    ];

    function escapeHtml(v) {
      return String(v ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('"', '&quot;');
    }

    function tradeAction(s) {
      const box = s.decisionBox && typeof s.decisionBox === 'object' ? s.decisionBox : null;
      if (!box) return { action: 'kein Trade', label: 'Legacy, kein Plan', green: false, legacy: true };
      const state = String(box.setupState || s.setupState || '');
      const decision = String(box.decision || '');
      const price = Number(s.price);
      const atr = Number(s.atr14) || 0;
      const lo = Number(box.entryZoneLow);
      const hi = Number(box.entryZoneHigh);
      const direction = String(box.direction || 'long');
      let near = false;
      if (Number.isFinite(price) && Number.isFinite(lo) && Number.isFinite(hi)) {
        if (direction === 'short') near = (lo - ACTION_GREEN_MAX_ATR_ABOVE_ZONE * atr) <= price && price <= hi;
        else near = lo <= price && price <= hi + ACTION_GREEN_MAX_ATR_ABOVE_ZONE * atr;
      }
      let action = 'warten';
      if (state === 'extended' || state === 'fehlausbruch' || decision.startsWith('Kein Trade')) action = 'kein Trade';
      else if (box.actionable && !(Array.isArray(box.blockers) && box.blockers.length)) action = 'handeln';
      const green = action === 'handeln' && Boolean(box.actionable) && near;
      const label = action === 'handeln' ? 'Handeln' : (action === 'kein Trade' ? 'Kein Trade' : 'Warten');
      return { action, label, green, legacy: false };
    }

    function computeAktion(s) {
      return tradeAction(s).label;
    }

    function aktionMeta(key) {
      return AKTIONEN.find(a => a.key === key) || { key, cls: '', hint: '' };
    }

    const REGIONS = ['Nordamerika', 'Europa', 'Asien-Pazifik', 'Südamerika', 'Afrika & Nahost'];
    const COUNTRY_REGION = {
      'united states': 'Nordamerika', 'usa': 'Nordamerika', 'canada': 'Nordamerika', 'bermuda': 'Nordamerika',
      'cayman islands': 'Nordamerika', 'mexico': 'Nordamerika',
      'brazil': 'Südamerika', 'uruguay': 'Südamerika', 'argentina': 'Südamerika', 'chile': 'Südamerika', 'colombia': 'Südamerika',
      'israel': 'Afrika & Nahost', 'south africa': 'Afrika & Nahost', 'united arab emirates': 'Afrika & Nahost',
      'china': 'Asien-Pazifik', 'hong kong': 'Asien-Pazifik', 'taiwan': 'Asien-Pazifik', 'south korea': 'Asien-Pazifik',
      'japan': 'Asien-Pazifik', 'singapore': 'Asien-Pazifik', 'australia': 'Asien-Pazifik', 'india': 'Asien-Pazifik',
      'new zealand': 'Asien-Pazifik', 'indonesia': 'Asien-Pazifik', 'malaysia': 'Asien-Pazifik', 'thailand': 'Asien-Pazifik'
    };

    function regionOf(country) {
      const c = String(country || '').trim().toLowerCase();
      if (!c || c === '—') return 'Sonstige';
      return COUNTRY_REGION[c] || 'Europa';
    }

    function computeTargets(s) {
      const p = Number(s.price);
      const empty = { t1: null, t2: null, t1Pct: null, t2Pct: null, t1Basis: '', t2Basis: '' };
      if (!(p > 0)) return empty;
      // Single source of truth: with a decisionBox, targets come only from
      // decisionBox.targets (no legacy sellZone/targetHigh fallback, and
      // analyst context is never a "Ziel 2"). Legacy fields apply only to
      // stocks without a decisionBox at all.
      const hasBox = !!(s.decisionBox && typeof s.decisionBox === 'object');
      const ladder = hasBox
        ? (Array.isArray(s.decisionBox.targets) ? s.decisionBox.targets : [])
        : (Array.isArray(s.targetLadder) ? s.targetLadder : []);
      if (ladder.length || hasBox) {
        const structure = ladder.filter(t => t && t.kind === 'structure' && Number(t.price) > p);
        if (!structure.length) return empty;
        const first = structure[0];
        const second = structure[1] || null;
        const pct = v => Math.round(((Number(v) / p) - 1) * 1000) / 10;
        return {
          t1: Number(first.price), t2: second ? Number(second.price) : null,
          t1Pct: pct(first.price), t2Pct: second ? pct(second.price) : null,
          t1Basis: first.label || 'Struktur', t2Basis: second ? (second.label || 'Struktur') : ''
        };
      }
      const atr = Number(s.atr14) > 0 ? Number(s.atr14) : p * 0.03;
      const hi52 = Number(s.high52w);
      const sz = Number(s.sellZoneMid);
      const th = Number(s.targetHigh);
      let t1, b1;
      if (sz > p * 1.01) { t1 = sz; b1 = 'Zielzone'; }
      else if (hi52 > p * 1.02) { t1 = hi52; b1 = '52W-Hoch'; }
      else { t1 = p + 2 * atr; b1 = 'Kurs + 2×ATR'; }
      const tm = Number(s.targetMean);
      if (tm > p * 1.02 && t1 > tm) { t1 = tm; b1 = 'Analysten-Ø (statt Zielzone)'; }
      let t2, b2;
      if (th > t1 * 1.03) { t2 = t1 + 0.5 * (th - t1); b2 = 'Halbweg zum Analysten-Hoch'; }
      else { t2 = t1 + 2 * atr; b2 = 'Ziel 1 + 2×ATR'; }
      const r2 = v => Math.round(v * 100) / 100;
      return {
        t1: r2(t1), t2: r2(t2),
        t1Pct: Math.round(((t1 / p) - 1) * 1000) / 10,
        t2Pct: Math.round(((t2 / p) - 1) * 1000) / 10,
        t1Basis: b1, t2Basis: b2
      };
    }

    function computeRarity() {
      const scores = allStocks.map(s => {
        const tot = Number(s.total_score);
        return Number.isFinite(tot) && tot > 0 ? tot : (getTechScore(s) * 0.6 + getFundaScore(s) * 0.4);
      });
      const sorted = [...scores].sort((a, b) => b - a);
      const n = sorted.length || 1;
      allStocks.forEach((s, i) => {
        let better = 0;
        let lo = 0, hi = sorted.length;
        while (lo < hi) { const mid = (lo + hi) >> 1; if (sorted[mid] > scores[i]) lo = mid + 1; else hi = mid; }
        better = lo;
        s.rarityTop = Math.max(1, Math.ceil((better / n) * 100));
        Object.assign(s, computeTargets(s));
      });
    }

    function fitTable() {
      const wrap = document.querySelector('.table-wrap');
      const tbl = wrap ? wrap.querySelector('table') : null;
      if (!tbl) return;
      tbl.classList.remove('compact');
      if (tbl.scrollWidth > wrap.clientWidth + 2) tbl.classList.add('compact');
    }
    window.addEventListener('resize', () => fitTable());

    function updateToggleCounts() {
      if (!allStocks.length) return;
      if (safeCountCache === null) {
        safeCountCache = allStocks.filter(s => isSafeEntryStock(s, computeFallbackZones(s))).length;
      }
      const counts = {
        watchlistToggle: allStocks.filter(s => watchlistSet.has(s.ticker)).length,
        depotToggle: allStocks.filter(s => depotSet.has(s.ticker)).length,
        shortToggle: allStocks.filter(s => s.isShortCandidate).length,
        stocktwitsToggle: allStocks.filter(s => s.stocktwitsTrending).length,
        catalystToggle: allStocks.filter(s => s.newsCatalyst || s.stocktwitsTrending || s.anomalyLevel || s.buildupLevel === 'Aufgeladen').length,
        eventChipToggle: allStocks.filter(s => hasCatalystEvent(s)).length,
        buildupToggle: allStocks.filter(s => s.buildupLevel === 'Aufgeladen').length,
        wsbToggle: allStocks.filter(s => s.wsbTrend).length,
        secToggle: allStocks.filter(s => s.sec8kRecent).length,
        safeEntryToggle: safeCountCache,
        noRiskToggle: allStocks.filter(s => hasNoEventOrBurnRisk(s)).length,
        outperformToggle: allStocks.filter(s => s.rs3m != null && s.rs3m > 0).length,
        nearZoneToggle: allStocks.filter(s => s.distBuyZone1Pct != null && s.distBuyZone1Pct <= 3.0).length,
        decisionToggle: allStocks.filter(s => s.decisionBox?.actionable).length
      };
      Object.entries(counts).forEach(([id, n]) => {
        const btn = document.getElementById(id);
        if (!btn) return;
        if (!btn.dataset.label) btn.dataset.label = btn.textContent.trim();
        btn.innerHTML = `${btn.dataset.label}<span class="cnt">${n}</span>`;
      });
    }

    const STATUSES = [
      'Starker Aufwärtstrend', 'Erster Ausbruch', 'Boden-Check',
      'Gesunder Rücksetzer', 'Trend-Abkühlung',
      'Korrektur / Abwärtstrend', 'Klarer Abwärtstrend', 'Seitwärts / Schwach'
    ];

    function loadJsonStorage(key, fallback) {
      try {
        const raw = localStorage.getItem(key);
        return raw ? JSON.parse(raw) : fallback;
      } catch {
        return fallback;
      }
    }

    function saveWatchlist() {
      try { localStorage.setItem(STORAGE_WATCHLIST, JSON.stringify([...watchlistSet])); } catch {}
    }

    function saveDepot() {
      try { localStorage.setItem(STORAGE_DEPOT, JSON.stringify([...depotSet])); } catch {}
    }

    function saveNotes() {
      try { localStorage.setItem(STORAGE_NOTES, JSON.stringify(notesMap)); } catch {}
    }

    function getTechScore(s) {
      const val = Number(s?.tech_score ?? s?.wlatar);
      return Number.isFinite(val) ? Math.max(0, Math.min(100, val)) : 0;
    }

    function getFundaScore(s) {
      const val = Number(s?.funda_score ?? s?.wlafar);
      return Number.isFinite(val) ? Math.max(0, Math.min(100, val)) : 0;
    }

    // Score origin: the table/modal show the calibrated score. The raw
    // pre-calibration value and any cap stay visible so a cap can never be
    // hidden by calibration (P0, e.g. short-history tech cap 49).
    function getTechScoreRaw(s) {
      const val = Number(s?.tech_score_raw);
      return Number.isFinite(val) ? val : null;
    }

    function getFundaScoreRaw(s) {
      const val = Number(s?.funda_score_raw);
      return Number.isFinite(val) ? val : null;
    }

    function scoreOriginText(s) {
      const bits = [];
      const techRaw = getTechScoreRaw(s);
      if (techRaw != null) {
        bits.push(`Tech roh ${techRaw} → kalibriert ${getTechScore(s)}${s?.techScoreCappedShortHistory ? ' · Cap 49 (kurze Historie)' : ''}`);
      } else {
        bits.push(`Tech kalibriert ${getTechScore(s)} (Rohwert nicht im Datenstand)`);
      }
      const fundaRaw = getFundaScoreRaw(s);
      if (s?.fundaScoreNeutralMissing) {
        bits.push('Funda: Fundamentaldaten fehlen → neutral 50 (nicht schlecht bewertet)');
      } else if (fundaRaw != null) {
        bits.push(`Funda roh ${fundaRaw} → kalibriert ${getFundaScore(s)}`);
      } else {
        bits.push(`Funda kalibriert ${getFundaScore(s)} (Rohwert nicht im Datenstand)`);
      }
      if (s?.rrCapped) bits.push('Legacy-CRV bei 1:4 gedeckelt');
      if (s?.crvTarget1Raw != null && s?.crvTarget1 != null && Number(s.crvTarget1Raw) > Number(s.crvTarget1)) {
        bits.push(`CRV Ziel 1 roh 1:${s.crvTarget1Raw} → Anzeige 1:${s.crvTarget1} (Deckel)`);
      }
      return bits.join(' · ');
    }

    function currencyToEurFactor(currency) {
      const c = String(currency || '').toUpperCase();
      if (c === 'EUR') return 1.0;
      if (c === 'USD') return eurUsdRate > 0 ? (1.0 / eurUsdRate) : null;
      if (c === 'HKD') return eurHkdRate > 0 ? (1.0 / eurHkdRate) : null;
      if (c === 'KRW') return eurKrwRate > 0 ? (1.0 / eurKrwRate) : null;
      if (c === 'SEK') return eurSekRate > 0 ? (1.0 / eurSekRate) : null;
      return null;
    }

    function evaluateChecklist(s, zones, dir = 'long') {
      if (dir === 'short') {
        const noSqueeze = !(s.stocktwitsTrending && s.stocktwitsRank != null && s.stocktwitsRank <= 10);
        return [
          { ok: (s.rs3m ?? 1) < 0, label: 'RS 3M < 0' },
          { ok: s.sma50Rising === false, label: 'SMA 50 fallend' },
          { ok: (s.upDownVolRatio ?? 1) <= 0.95, label: 'Abwärts-Volumen' },
          { ok: (zones.shortRrRatio ?? 0) >= 1.5, label: 'Short-CRV ≥ 1,5' },
          { ok: !(s.daysToEarnings != null && s.daysToEarnings <= 5) && noSqueeze, label: 'Kein Squeeze/Event' }
        ];
      }
      return [
        { ok: (s.rs3m ?? -1) > 0, label: 'RS 3M > 0' },
        { ok: s.sma50Rising !== false, label: 'SMA 50 steigend' },
        { ok: s.strongClose !== false, label: 'Kerze stark' },
        { ok: (zones.rrRatio ?? 0) >= 1.6, label: 'CRV ≥ 1,6' },
        { ok: !(s.daysToEarnings != null && s.daysToEarnings <= 5) && !s.cashBurn, label: 'Kein Event/Cash-Burn' },
        { ok: !s.stopInsideGap, label: s.gapRiskPct ? `Stopp weiter als Gap-Risiko (${s.gapRiskPct}%)` : 'Stopp vs. Gap-Risiko' }
      ];
    }

    function isSafeEntryStock(s, zones) {
      const chk = evaluateChecklist(s, zones, 'long');
      return chk.every(c => c.ok) && (s.rsi == null || s.rsi <= 65);
    }

    function getScoreVerdict(s, tech, funda, zones, dir = 'long') {
      const earnWarn = (s.daysToEarnings != null && s.daysToEarnings <= 7)
        ? ` Achtung: Earnings in ${s.daysToEarnings} Tag(en) – Gap- & IV-Risiko beachten!`
        : (s.daysToEarnings == null ? ' Hinweis: Earnings-Termin unbekannt – bitte manuell prüfen.' : '');

      if (dir === 'short') {
        const shortLabel = s.shortSetup || 'Short-Analyse';
        const squeezeWarn = (s.stocktwitsTrending && s.stocktwitsRank != null && s.stocktwitsRank <= 10)
          ? ` Warnung: Stocktwits Top-${s.stocktwitsRank} – erhöhtes Short-Squeeze-Risiko!`
          : '';
        if (s.isShortCandidate) {
          return {
            cls: 'danger',
            text: `[${shortLabel}] Short-Setup (${tech}/${funda}): Schwaches Chartbild (${s.status}, RS ${s.rs3m ?? '—'}%) mit Einstiegs-Widerstand bei ${zones.s1Text} ${s.currency} und Stopp über ${zones.shortStop} ${s.currency}.${squeezeWarn}${earnWarn}`
          };
        }
        return {
          cls: 'warn',
          text: `[${shortLabel}] Kein ideales Short-Setup (${tech}/${funda}): Trend oder CRV (1:${zones.shortRrRatio}) liefern aktuell keinen klaren Short-Vorteil.${squeezeWarn}${earnWarn}`
        };
      }

      const prefix = s.setup_label ? `[${s.setup_label}] ` : '';
      const stNote = s.stocktwitsRank != null ? ` · Stocktwits Trending #${s.stocktwitsRank}` : '';
      const catNote = s.catalystTopic ? ` · Thema: ${s.catalystTopic}.` : (stNote ? '.' : '');
      const burnWarn = s.cashBurn ? ' Hinweis: Negativer Free Cashflow / Cash-Burn prüfen!' : '';

      const isBuySignal = s.rating === 'kaufen';
      if (tech >= 70 && funda >= 70) {
        if (!isBuySignal) {
          return {
            cls: 'warn',
            text: `${prefix}Trend + Qualität (${tech}/${funda}): Starke Trend- & Qualitätswerte (${s.status}), aktuell aber noch ohne aktives Kaufsignal – Rücksetzer zur Kaufzone oder Tagesbestätigung abwarten.${stNote}${catNote}${earnWarn}${burnWarn}`
          };
        }
        return {
          cls: (s.daysToEarnings != null && s.daysToEarnings <= 7) || s.cashBurn ? 'warn' : '',
          text: `${prefix}Trend + Qualität (${tech}/${funda}): Starkes Unternehmen mit aktivem Kaufsignal und Rückenwind im Chart (${s.status}) – Kandidat für Swing-Fortsetzung.${stNote}${catNote}${earnWarn}${burnWarn}`
        };
      }
      if (tech < 50 && funda >= 75) {
        return {
          cls: 'warn',
          text: `${prefix}Qualität in der Korrektur (${tech}/${funda}): Geschäftlich stark, charttechnisch noch im Rückwärtsgang (${s.status}) – für einen Swing erst Rückeroberung des SMA 50 abwarten.${stNote}${catNote}${earnWarn}${burnWarn}`
        };
      }
      if (tech >= 70 && funda < 55) {
        return {
          cls: 'warn',
          text: `${prefix}Reines Momentum (${tech}/${funda}): Starker Chart-Schub ohne hohe Fundamental-Deckung (${s.status}) – nur taktisch und mit engem Stopp handeln.${stNote}${catNote}${earnWarn}${burnWarn}`
        };
      }
      if (tech >= 55 && funda >= 65) {
        return {
          cls: (!isBuySignal || (s.daysToEarnings != null && s.daysToEarnings <= 7) || s.cashBurn) ? 'warn' : '',
          text: `${prefix}Solides Zwischenbild (${tech}/${funda}): Ordentliche Substanz in Phase „${s.status}“ – ${isBuySignal ? 'Kaufzone 1 beobachten' : 'noch ohne Kaufsignal, Einstiegszone beobachten'}.${stNote}${catNote}${earnWarn}${burnWarn}`
        };
      }
      if (tech < 50 && funda < 55) {
        return {
          cls: 'danger',
          text: `${prefix}Kein Long-Setup (${tech}/${funda}): Weder Chart-Trend (${s.status}) noch Fundamentaldaten liefern aktuell einen Long-Vorteil (ggf. Short-Plan prüfen).${stNote}${catNote}${earnWarn}${burnWarn}`
        };
      }
      return {
        cls: 'warn',
        text: `${prefix}Beobachtungsliste (${tech}/${funda}): Gemischtes Bild in Phase „${s.status}“ – vor einem Einstieg klare Bestätigung im Chart abwarten.${stNote}${catNote}${earnWarn}${burnWarn}`
      };
    }

    function formatVol(v) {
      if (!v || v <= 0) return '—';
      if (v >= 1_000_000) return (v / 1_000_000).toFixed(1) + ' Mio.';
      if (v >= 1_000) return Math.round(v / 1_000) + ' Tsd.';
      return String(v);
    }

    function liquidityWarning(s) {
      const vol = Number(s && s.avgVolume);
      const price = Number(s && s.price);
      const fx = typeof currencyToEurFactor === 'function' ? currencyToEurFactor(s && s.currency) : null;
      const reasons = [];
      if (!Number.isFinite(vol) || vol < FRONTEND_MIN_AVG_VOLUME) {
        reasons.push(`Volumen ${Number.isFinite(vol) ? Math.round(vol) : 'fehlt'} unter ${FRONTEND_MIN_AVG_VOLUME}`);
      }
      if (fx != null && Number.isFinite(price) && Number.isFinite(vol)) {
        const turnoverMio = (vol * price * fx) / 1e6;
        if (turnoverMio < FRONTEND_MIN_TURNOVER_MIO_EUR) {
          reasons.push(`Umsatz ${turnoverMio.toFixed(2)} Mio. € unter ${FRONTEND_MIN_TURNOVER_MIO_EUR} Mio. €`);
        }
      } else if (fx == null) {
        reasons.push('Umsatz nicht prüfbar, Wechselkurs fehlt');
      }
      if (!reasons.length) return '';
      return 'Liquidität blockiert: ' + reasons.join(' · ');
    }

    function showError(msg) {
      const box = document.getElementById('errorBox');
      box.style.display = 'block';
      box.textContent = msg;
    }

    function computeFallbackZones(s) {
      const sma50Num = Number(s.sma50);
      const sma200Num = Number(s.sma200);
      const high52wNum = Number(s.high52w);
      const priceNum = Number(s.price);
      const histMin = Array.isArray(s.history) && s.history.length ? Math.min(...s.history) : null;

      let b1Low = Number(s.buyZone1Low);
      let b1High = Number(s.buyZone1High);
      if (!Number.isFinite(b1Low) || !Number.isFinite(b1High)) {
        const ref1 = Number.isFinite(sma50Num) ? sma50Num : (Number.isFinite(priceNum) ? priceNum * 0.96 : null);
        if (Number.isFinite(ref1)) {
          b1Low = +(ref1 * 0.97).toFixed(2);
          b1High = +(ref1 * 1.01).toFixed(2);
        }
      }

      let b2Low = null;
      let b2High = null;
      let b2Text = (s.buyZone2 && s.buyZone2 !== '—') ? s.buyZone2 : '—';
      if (b2Text === '—') {
        let ref2 = Number.isFinite(sma200Num) && histMin != null
          ? Math.min(sma200Num, histMin * 1.02)
          : (Number.isFinite(sma200Num) ? sma200Num : histMin);
        if (Number.isFinite(ref2) && Number.isFinite(b1Low) && ref2 >= b1Low) {
          ref2 = +(b1Low * 0.92).toFixed(2);
        }
        if (Number.isFinite(ref2)) {
          b2Low = +(ref2 * 0.96).toFixed(2);
          b2High = +(ref2 * 1.01).toFixed(2);
          b2Text = `${b2Low.toFixed(2)} – ${b2High.toFixed(2)}`;
        }
      } else {
        const parts = b2Text.split('–').map(x => Number(x.trim()));
        if (parts.length === 2 && Number.isFinite(parts[0]) && Number.isFinite(parts[1])) {
          b2Low = parts[0];
          b2High = parts[1];
        }
      }

      let sellLow = null;
      let sellHigh = null;
      let sellText = (s.sellZone && s.sellZone !== '—') ? s.sellZone : '—';
      if (sellText === '—') {
        const tMean = Number(s.targetMean);
        const refSell = (Number.isFinite(tMean) && Number.isFinite(priceNum) && tMean > priceNum * 1.03)
          ? Math.max(tMean, Number.isFinite(high52wNum) ? high52wNum : 0)
          : high52wNum;
        if (Number.isFinite(refSell)) {
          sellLow = +(refSell * 0.97).toFixed(2);
          sellHigh = +(refSell * 1.03).toFixed(2);
          sellText = `${sellLow.toFixed(2)} – ${sellHigh.toFixed(2)}`;
        }
      } else {
        const parts = sellText.split('–').map(x => Number(x.trim()));
        if (parts.length === 2 && Number.isFinite(parts[0]) && Number.isFinite(parts[1])) {
          sellLow = parts[0];
          sellHigh = parts[1];
        }
      }

      const b1Text = (s.buyZone1 && s.buyZone1 !== '—')
        ? s.buyZone1
        : (Number.isFinite(b1Low) && Number.isFinite(b1High) ? `${b1Low.toFixed(2)} – ${b1High.toFixed(2)}` : '—');

      const b1Mid = Number(s.buyZone1Mid) || ((Number.isFinite(b1Low) && Number.isFinite(b1High)) ? +((b1Low + b1High) / 2).toFixed(2) : priceNum);
      const b2Mid = Number(s.buyZone2Mid) || ((Number.isFinite(b2Low) && Number.isFinite(b2High)) ? +((b2Low + b2High) / 2).toFixed(2) : b1Mid);
      const sellMid = Number(s.sellZoneMid) || ((Number.isFinite(sellLow) && Number.isFinite(sellHigh)) ? +((sellLow + sellHigh) / 2).toFixed(2) : high52wNum);

      const atrVal = Number(s.atr14) || (Number.isFinite(priceNum) ? +(priceNum * 0.025).toFixed(2) : 1);
      const atrPct = s.atrPct != null ? Number(s.atrPct) : (Number.isFinite(priceNum) && priceNum > 0 ? +((atrVal / priceNum) * 100).toFixed(1) : 2.5);
      const stopLoss = Number(s.stopLoss) || (Number.isFinite(b1Low) ? +Math.max(0.01, b1Low - 1.5 * atrVal).toFixed(2) : null);

      let rrRatio = Number(s.rrRatio);
      if (!Number.isFinite(rrRatio) || rrRatio <= 0) {
        if (Number.isFinite(b1Mid) && Number.isFinite(stopLoss) && Number.isFinite(sellMid) && b1Mid > stopLoss && sellMid > b1Mid) {
          rrRatio = +((sellMid - b1Mid) / (b1Mid - stopLoss)).toFixed(2);
        } else {
          rrRatio = 0;
        }
      }

      let s1Low = Number(s.shortZone1Low);
      let s1High = Number(s.shortZone1High);
      if (!Number.isFinite(s1Low) || !Number.isFinite(s1High)) {
        const refS1 = Number.isFinite(sma50Num) && Number.isFinite(priceNum) ? Math.max(priceNum, sma50Num) : priceNum;
        if (Number.isFinite(refS1)) {
          s1Low = +(refS1 * 0.99).toFixed(2);
          s1High = +(refS1 * 1.03).toFixed(2);
        }
      }
      const s1Text = (s.shortZone1 && s.shortZone1 !== '—')
        ? s.shortZone1
        : (Number.isFinite(s1Low) && Number.isFinite(s1High) ? `${s1Low.toFixed(2)} – ${s1High.toFixed(2)}` : '—');
      const s1Mid = Number(s.shortZone1Mid) || ((Number.isFinite(s1Low) && Number.isFinite(s1High)) ? +((s1Low + s1High) / 2).toFixed(2) : priceNum);
      const shortStop = Number(s.shortStop) || (Number.isFinite(s1High) ? +(s1High + 1.5 * atrVal).toFixed(2) : null);
      const shortTargetMid = Number(s.shortTargetMid) || (Number.isFinite(histMin) ? histMin : (Number.isFinite(s1Low) ? +(s1Low * 0.90).toFixed(2) : priceNum));
      const shortTargetText = (s.shortTarget && s.shortTarget !== '—')
        ? s.shortTarget
        : `${(shortTargetMid * 0.97).toFixed(2)} – ${(shortTargetMid * 1.02).toFixed(2)}`;

      let shortRrRatio = Number(s.shortRrRatio);
      if (!Number.isFinite(shortRrRatio) || shortRrRatio <= 0) {
        if (Number.isFinite(s1Mid) && Number.isFinite(shortStop) && Number.isFinite(shortTargetMid) && shortStop > s1Mid && s1Mid > shortTargetMid) {
          shortRrRatio = +((s1Mid - shortTargetMid) / (shortStop - s1Mid)).toFixed(2);
        } else {
          shortRrRatio = 0;
        }
      }

      const maxLev = Number(s.maxSuggestedLeverage) || (atrPct <= 2.0 ? 8 : (atrPct <= 3.5 ? 5 : (atrPct <= 5.5 ? 3 : 2)));

      let distBz1Pct = s.distBuyZone1Pct;
      if (distBz1Pct == null && Number.isFinite(priceNum) && Number.isFinite(b1High) && b1High > 0) {
        distBz1Pct = +(((priceNum - b1High) / b1High) * 100.0).toFixed(1);
      }

      return {
        b1Text, b1Low, b1High, b1Mid,
        b2Text, b2Mid,
        sellText, sellMid,
        s1Text, s1Low, s1High, s1Mid,
        shortStop, shortTargetText, shortTargetMid, shortRrRatio,
        atrVal, atrPct, stopLoss, rrRatio, maxLev,
        distBz1Pct
      };
    }

    function effectiveBuildup(s) {
      const lvl = String(s.buildupLevel || '');
      if (lvl !== 'Aufgeladen') return lvl;
      const price = Number(s.price);
      const sma50 = Number(s.sma50);
      const aboveSma = Number.isFinite(sma50) ? price > sma50 : true;
      return (aboveSma && getTechScore(s) >= 70) ? lvl : 'Aufbau';
    }

    function normalizeStock(s) {
      if (!s || typeof s !== 'object') return null;
      const chance = Number(s.chance ?? 3);
      const risk = Number(s.risk ?? 3);
      const priceNum = Number(s.price);
      const momNum = Number(s.mom3m);
      const rsNum = Number(s.rs3m);
      const distNum = Number(s.distHighPct);
      const distBz1Num = Number(s.distBuyZone1Pct);
      const rsiNum = Number(s.rsi);
      const volNum = Number(s.avgVolume ?? 0);
      const daysEarnNum = s.daysToEarnings != null ? Number(s.daysToEarnings) : null;
      const deltaNum = s.scoreDelta != null ? Number(s.scoreDelta) : 0;
      const stRankNum = s.stocktwitsRank != null ? Number(s.stocktwitsRank) : null;
      const isCore = Boolean(s.is_core ?? s.tag === 'Fokus-Liste');

      const base = {
        name: String(s.name || s.ticker || 'Unbekannt'),
        ticker: String(s.ticker || ''),
        isin: String(s.isin || '—'),
        is_core: isCore,
        newInFocus: Boolean(s.newInFocus),
        scoreDelta: Number.isFinite(deltaNum) ? deltaNum : 0,
        stocktwitsTrending: Boolean(s.stocktwitsTrending),
        stocktwitsRank: stRankNum != null && Number.isFinite(stRankNum) ? stRankNum : null,
        newsCatalyst: Boolean(s.newsCatalyst),
        anomalyLevel: String(s.anomalyLevel || ''),
        anomalyReasons: Array.isArray(s.anomalyReasons) ? s.anomalyReasons : [],
        buildupLevel: effectiveBuildup(s),
        wsbTrend: Boolean(s.wsbTrend),
        sec8kRecent: Boolean(s.sec8kRecent),
        sec8kWarn: Boolean(s.sec8kWarn),
        buildupReasons: Array.isArray(s.buildupReasons) ? s.buildupReasons : [],
        buildupPivot: s.buildupPivot ?? null,
        buildupScore: Number(s.buildupScore || 0),
        aktion: computeAktion(s),
        region: regionOf(s.country),
        catalystTopic: s.catalystTopic ? String(s.catalystTopic) : null,
        isShortCandidate: Boolean(s.isShortCandidate),
        shortSetup: s.shortSetup ? String(s.shortSetup) : null,
        shortZone1: s.shortZone1 ?? '—',
        shortZone1Low: s.shortZone1Low ?? null,
        shortZone1High: s.shortZone1High ?? null,
        shortZone1Mid: s.shortZone1Mid ?? null,
        distShortZone1Pct: s.distShortZone1Pct != null ? Number(s.distShortZone1Pct) : null,
        shortStop: s.shortStop != null ? Number(s.shortStop) : null,
        shortTarget: s.shortTarget ?? '—',
        shortTargetMid: s.shortTargetMid ?? null,
        shortRrRatio: s.shortRrRatio != null ? Number(s.shortRrRatio) : null,
        strategy: String(s.strategy || 'Wachstum'),
        tag: String(s.setup_label || (s.tag && s.tag !== 'Fokus-Liste' ? s.tag : '') || ''),
        setup_label: String(s.setup_label || (s.tag && s.tag !== 'Fokus-Liste' ? s.tag : '') || ''),
        chance: Number.isFinite(chance) ? Math.max(1, Math.min(5, chance)) : 3,
        risk: Number.isFinite(risk) ? Math.max(1, Math.min(5, risk)) : 3,
        rating: String(s.rating || 'halten'),
        status: String(s.status || 'Seitwärts / Schwach'),
        country: String(s.country || '—'),
        sector: String(s.sector || 'Sonstige'),
        industry: String(s.industry || s.sector || 'Sonstige'),
        tech_score: getTechScore(s),
        funda_score: getFundaScore(s),
        tech_score_raw: s.tech_score_raw != null ? Number(s.tech_score_raw) : null,
        funda_score_raw: s.funda_score_raw != null ? Number(s.funda_score_raw) : null,
        techScoreCappedShortHistory: Boolean(s.techScoreCappedShortHistory),
        fundaScoreNeutralMissing: Boolean(s.fundaScoreNeutralMissing),
        rrCapped: Boolean(s.rrCapped),
        sma50Rising: s.sma50Rising !== false,
        strongClose: s.strongClose !== false,
        volRatio: s.volRatio != null ? Number(s.volRatio) : 1.0,
        upDownVolRatio: s.upDownVolRatio != null ? Number(s.upDownVolRatio) : 1.0,
        cashBurn: Boolean(s.cashBurn),
        price: s.price != null && Number.isFinite(priceNum) ? priceNum : null,
        currency: String(s.currency || ''),
        sma50: s.sma50 ?? '—',
        sma200: s.sma200 ?? '—',
        high52w: s.high52w ?? '—',
        distHighPct: s.distHighPct != null && Number.isFinite(distNum) ? distNum : null,
        distBuyZone1Pct: s.distBuyZone1Pct != null && Number.isFinite(distBz1Num) ? distBz1Num : null,
        atr14: s.atr14 != null ? Number(s.atr14) : null,
        atrPct: s.atrPct != null ? Number(s.atrPct) : null,
        stopLoss: s.stopLoss != null ? Number(s.stopLoss) : null,
        rrRatio: s.rrRatio != null ? Number(s.rrRatio) : null,
        maxSuggestedLeverage: s.maxSuggestedLeverage != null ? Number(s.maxSuggestedLeverage) : null,
        earningsDate: s.earningsDate || null,
        earningsKnown: s.earningsKnown !== false && s.daysToEarnings != null,
        gapRiskPct: s.gapRiskPct != null ? Number(s.gapRiskPct) : null,
        stopInsideGap: s.stopInsideGap === true,
        benchmark: s.benchmark || 'S&P 500',
        daysToEarnings: daysEarnNum != null && Number.isFinite(daysEarnNum) ? daysEarnNum : null,
        latestUpgrade: s.latestUpgrade ? String(s.latestUpgrade).replace(/\s*·\s*main\s*·\s*/gi, ' · ') : null,
        news: Array.isArray(s.news) ? s.news : [],
        rsi: s.rsi != null && Number.isFinite(rsiNum) ? rsiNum : null,
        mom3m: s.mom3m != null && Number.isFinite(momNum) ? momNum : null,
        rs3m: s.rs3m != null && Number.isFinite(rsNum) ? rsNum : null,
        avgVolume: Number.isFinite(volNum) ? volNum : 0,
        forwardPE: s.forwardPE ?? '—',
        revGrowth: s.revGrowth ?? null,
        profitMargin: s.profitMargin ?? null,
        roe: s.roe ?? null,
        targetMean: s.targetMean ?? null,
        targetHigh: s.targetHigh ?? null,
        targetLow: s.targetLow ?? null,
        upsidePct: s.upsidePct ?? null,
        analystRec: s.analystRec ?? '—',
        buyZone1: s.buyZone1 ?? '—',
        buyZone1Low: s.buyZone1Low ?? null,
        buyZone1High: s.buyZone1High ?? null,
        buyZone1Mid: s.buyZone1Mid ?? null,
        buyZone2: s.buyZone2 ?? '—',
        buyZone2Mid: s.buyZone2Mid ?? null,
        sellZone: s.sellZone ?? '—',
        sellZoneMid: s.sellZoneMid ?? null,
        history: Array.isArray(s.history) ? s.history.map(Number).filter(Number.isFinite) : [],
        sma50Series: Array.isArray(s.sma50Series) ? s.sma50Series : [],
        rsiSeries: Array.isArray(s.rsiSeries) ? s.rsiSeries : [],
        sma200Series: Array.isArray(s.sma200Series) ? s.sma200Series : [],
        volSeries: Array.isArray(s.volSeries) ? s.volSeries : [],
        volAvgSeries: Array.isArray(s.volAvgSeries) ? s.volAvgSeries : [],
        srZones: Array.isArray(s.srZones) ? s.srZones : [],
        score_breakdown: (s.score_breakdown && typeof s.score_breakdown === 'object') ? s.score_breakdown : null,
        score_reasons: Array.isArray(s.score_reasons) ? s.score_reasons : [],
        catalyst_event_labels: Array.isArray(s.catalyst_event_labels) ? s.catalyst_event_labels : [],
        conviction_score: s.conviction_score != null ? Number(s.conviction_score) : null,
        investment_thesis: Array.isArray(s.investment_thesis) ? s.investment_thesis : [],
        decisionBox: (s.decisionBox && typeof s.decisionBox === 'object') ? s.decisionBox : null,
        setupState: s.setupState ? String(s.setupState) : null,
        setupStateLabel: s.setupStateLabel ? String(s.setupStateLabel) : null,
        setupBlockers: Array.isArray(s.setupBlockers) ? s.setupBlockers : [],
        setupWarnings: Array.isArray(s.setupWarnings) ? s.setupWarnings : [],
        confirmationMissing: s.confirmationMissing || null,
        conversionCondition: s.conversionCondition || null,
        targetLadder: Array.isArray(s.targetLadder) ? s.targetLadder : [],
        crvTarget1: s.crvTarget1 != null ? Number(s.crvTarget1) : null,
        crvTarget1Raw: s.crvTarget1Raw != null ? Number(s.crvTarget1Raw) : null,
        crvTarget2: s.crvTarget2 != null ? Number(s.crvTarget2) : null,
        crvTarget2Raw: s.crvTarget2Raw != null ? Number(s.crvTarget2Raw) : null,
        nearBreakoutZone: s.nearBreakoutZone || null,
        nearSupportZone: s.nearSupportZone || null,
        emaLevels: s.emaLevels || null,
        emaClusters: Array.isArray(s.emaClusters) ? s.emaClusters : [],
        weeklyBottom: s.weeklyBottom || null,
        longTermMarks: s.longTermMarks || null,
        longTermRegime: s.longTermRegime || null,
        longTermNote: s.longTermNote || null,
        baseBreakout: s.baseBreakout || null,
        catalystAssessment: s.catalystAssessment || null,
        catalystStrength: s.decisionBox?.catalyst?.strength || s.catalystStrength || null,
        catalystDirection: s.decisionBox?.catalyst?.direction || s.catalystDirection || null,
        catalystCategory: s.decisionBox?.catalyst?.category || s.catalystCategory || null,
        themes: Array.isArray(s.themes) ? s.themes : [],
        themePrimary: s.themePrimary || null,
        temporaryTheme: s.temporaryTheme || null,
        groupMovePct: s.groupMovePct != null ? Number(s.groupMovePct) : null,
        themeBreadthPct: s.themeBreadthPct != null ? Number(s.themeBreadthPct) : null,
        dataQuality: s.dataQuality != null ? Number(s.dataQuality) : null,
        dataIssues: Array.isArray(s.dataIssues) ? s.dataIssues : [],
        historyBars: s.historyBars != null ? Number(s.historyBars) : null,
        shortHistory: Boolean(s.shortHistory),
        lastBarDate: s.lastBarDate || null,
        historyStartDate: s.historyStartDate || null,
        fundamentalAvailable: s.fundamentalAvailable,
        missingFundamentals: Array.isArray(s.missingFundamentals) ? s.missingFundamentals : [],
        coverageStatus: s.coverageStatus || null,
        calendarFallback: Boolean(s.calendarFallback || s.decisionBox?.calendarFallback || s.decisionBox?.marketStatus?.calendarFallback),
        alerted: Boolean(s.alerted),
        alertCategories: Array.isArray(s.alertCategories) ? s.alertCategories : [],
        alertEligible: Boolean(s.alertEligible),
        homeMarket: s.homeMarket || s.decisionBox?.homeMarket || null,
        marketOpen: (s.marketOpen != null ? Boolean(s.marketOpen) : (s.decisionBox ? Boolean(s.decisionBox.marketOpen) : null)),
        isMissedSetupCandidate: Boolean(!s.alerted && s.decisionBox?.actionable &&
          (s.decisionBox?.decision === 'Long-Setup' || s.decisionBox?.decision === 'Short-Setup')),
        alertBlockReason: s.alertBlockReason || null,
        extendedGeneral: Boolean(s.extendedGeneral),
        srZonesEnriched: Array.isArray(s.srZonesEnriched) ? s.srZonesEnriched : [],
        gapZones: Array.isArray(s.gapZones) ? s.gapZones : [],
        weeklyZones: Array.isArray(s.weeklyZones) ? s.weeklyZones : [],
        ret5d: s.ret5d != null ? Number(s.ret5d) : null,
        ret20d: s.ret20d != null ? Number(s.ret20d) : null,
        piotroski: s.piotroski || null,
        athDistPct: s.athDistPct != null ? Number(s.athDistPct) : null,
        maxDD10y: s.maxDD10y != null ? Number(s.maxDD10y) : null,
        cagr10y: s.cagr10y != null ? Number(s.cagr10y) : null
      };

      const z = computeFallbackZones(base);
      if (base.distBuyZone1Pct == null) base.distBuyZone1Pct = z.distBz1Pct;
      if (base.stopLoss == null) base.stopLoss = z.stopLoss;
      if (base.rrRatio == null) base.rrRatio = z.rrRatio;
      if (base.shortStop == null) base.shortStop = z.shortStop;
      if (base.shortRrRatio == null) base.shortRrRatio = z.shortRrRatio;
      if (base.atr14 == null) base.atr14 = z.atrVal;
      if (base.atrPct == null) base.atrPct = z.atrPct;
      if (base.maxSuggestedLeverage == null) base.maxSuggestedLeverage = z.maxLev;
      // Canonical theme: temporaryTheme overrides themePrimary; the full
      // membership list (themes) is never the filter key.
      base.themeEffective = base.temporaryTheme?.theme || base.themePrimary || base.decisionBox?.themePrimary || null;
      if (base.decisionBox) {
        base.legacyDistBuyZone1Pct = base.distBuyZone1Pct;
        const entryHigh = Number(base.decisionBox.entryZoneHigh);
        if (base.price > 0 && entryHigh > 0) {
          base.distBuyZone1Pct = Math.round(((base.price / entryHigh) - 1) * 1000) / 10;
        }
        if (base.crvTarget1 != null) base.rrRatio = base.crvTarget1;
        if (base.decisionBox.stop != null) base.stopLoss = Number(base.decisionBox.stop);
      }
      return base;
    }

    function updateRegimeCard() {
      const regEl = document.getElementById('kpiRegime');
      regEl.textContent = marketRegimeLabel || '—';
      if (marketRegimeLabel === 'Risk-On') {
        regEl.style.color = 'var(--buy)';
      } else if (marketRegimeLabel === 'Risk-Off') {
        regEl.style.color = 'var(--sell)';
      } else {
        regEl.style.color = 'var(--hold)';
      }
    }

    function renderSectorRadar() {
      const bar = document.getElementById('sectorRadarBar');
      if (!Array.isArray(sectorRadarList) || !sectorRadarList.length) {
        bar.classList.remove('visible');
        return;
      }
      bar.classList.add('visible');
      bar.innerHTML = `<span class="radar-title">Sektor-Radar (Ralley-Kandidaten):</span>` + sectorRadarList.map(r => {
        const isAct = selectedIndustry === r.name;
        const rsSign = r.avgRs3m > 0 ? '+' : '';
        return `<button class="radar-chip ${isAct ? 'active' : ''}" data-ind="${r.name}">${r.name} <span class="radar-meta">(${r.count} · RS ${rsSign}${r.avgRs3m}%)</span></button>`;
      }).join('');

      bar.querySelectorAll('.radar-chip').forEach(btn => {
        btn.addEventListener('click', () => {
          clearActivePreset();
          const ind = btn.dataset.ind;
          selectedIndustry = (selectedIndustry === ind) ? '' : ind;
          renderSectorRadar();
          render();
        });
      });
    }

    function renderMarketContext() {
      const bar = document.getElementById('marketContextBar');
      if (!bar) return;
      const chips = [];
      const regimeOrder = ['US', 'NASDAQ', 'DE'];
      regimeOrder.forEach(key => {
        const r = regimeMarks && regimeMarks[key];
        if (!r) return;
        const label = r.label || key;
        const detail = r.price != null
          ? `${r.price} · Hürde ${r.hurdle ?? '—'} · Support ${r.support ?? '—'} · Pivot ${r.pivot ?? '—'}`
          : (r.note || 'keine Daten');
        chips.push(`<span class="radar-chip" title="${escapeHtml(r.note || 'Anzeige/Backtest-Bedingung, kein hartes Gate')}">${escapeHtml(label)}: ${escapeHtml(r.state || 'unbekannt')} <span class="radar-meta">${escapeHtml(detail)}</span></span>`);
      });
      const activeThemes = (themeRadarList || []).filter(t => t.state === 'aktiv').slice(0, 4);
      activeThemes.forEach(t => {
        const leaders = (t.leaders || []).slice(0, 3).map(x => x.ticker).join(', ');
        chips.push(`<button class="radar-chip ${selectedThemes.has(t.name) ? 'active' : ''}" data-market-theme="${escapeHtml(t.name)}" title="${escapeHtml(t.decision || '')}">Thema aktiv: ${escapeHtml(t.name)} <span class="radar-meta">Breite ${t.breadthPct ?? '—'}% · Ø5T ${t.avgRet5Pct ?? '—'}%${leaders ? ' · ' + escapeHtml(leaders) : ''}</span></button>`);
      });
      (temporaryThemeList || []).slice(0, 2).forEach(t => {
        chips.push(`<span class="radar-chip" title="${escapeHtml(t.decision || '')}">Gruppenlauf: ${escapeHtml(t.theme || 'temporär')} <span class="radar-meta">${t.memberCount || 0} Werte · Breite ${t.breadthPct ?? '—'}% · Leader ${escapeHtml(t.leader || '—')}</span></span>`);
      });
      if (gexProxy && typeof gexProxy === 'object') {
        Object.values(gexProxy).forEach(g => {
          if (!g || typeof g !== 'object') return;
          const detail = g.available
            ? `Call-Wall ${g.callWall ?? '—'} · Put-Wall ${g.putWall ?? '—'} · Flip≈${g.gammaFlipApprox ?? '—'}`
            : (g.reason || 'nicht verfügbar');
          chips.push(`<span class="radar-chip" title="${escapeHtml(g.warning || g.method || 'Nur Beobachtung')}">GEX-Proxy ${escapeHtml(g.symbol || '')}: <span class="radar-meta">${escapeHtml(detail)}</span></span>`);
        });
      }
      if (coverageDiagnostics) {
        const extra = coverageDiagnostics.extraTickers || {};
        const missingExtra = Object.entries(extra).filter(([, v]) => String(v).startsWith('fehlend')).map(([k]) => k);
        const missingHist = coverageDiagnostics.missingHistory || [];
        const missingTheme = coverageDiagnostics.themeTickersMissing || [];
        const coverageBits = [];
        if (missingExtra.length) coverageBits.push('Extra fehlend: ' + missingExtra.join(', '));
        if (missingTheme.length) coverageBits.push('Themen-Ticker fehlend: ' + missingTheme.join(', '));
        if (missingHist.length) coverageBits.push('ohne Historie: ' + missingHist.slice(0, 12).join(', '));
        if (!coverageBits.length) coverageBits.push('keine fehlenden Extra- oder Themen-Ticker');
        chips.push(`<span class="radar-chip" title="${escapeHtml(missingHist.join(', '))}">Coverage: ${coverageDiagnostics.scored ?? allStocks.length}/${coverageDiagnostics.requested ?? '—'} <span class="radar-meta">${escapeHtml(coverageBits.join(' · '))}</span></span>`);
        const fallbackCount = allStocks.filter(s => s.calendarFallback || s.decisionBox?.calendarFallback || s.decisionBox?.marketStatus?.calendarFallback).length;
        if (fallbackCount) {
          chips.push(`<span class="radar-chip" title="Unbekannter Markt: kein stiller US-Kalender">Kalender-Fallback: ${fallbackCount} <span class="radar-meta">Markt gilt nicht als offen</span></span>`);
        }
      }
      if (!chips.length) { bar.classList.remove('visible'); bar.innerHTML = ''; return; }
      bar.classList.add('visible');
      bar.innerHTML = `<span class="radar-title">Markt &amp; Themen</span>` + chips.join('');
      bar.querySelectorAll('[data-market-theme]').forEach(btn => {
        btn.addEventListener('click', () => {
          clearActivePreset();
          const name = btn.dataset.marketTheme;
          if (selectedThemes.has(name)) selectedThemes.delete(name); else selectedThemes.add(name);
          syncThemeChips();
          renderMarketContext();
          render();
        });
      });
    }

    function populateSectors() {
      const sel = document.getElementById('sectorSelect');
      const sectors = [...new Set(allStocks.map(s => s.sector).filter(Boolean))].sort((a, b) => a.localeCompare(b));
      sel.innerHTML = '<option value="">Alle Sektoren</option>' + sectors.map(sec => `<option value="${escapeHtml(sec)}">${escapeHtml(sec)} (${allStocks.filter(x => x.sector === sec).length})</option>`).join('');
      sel.value = selectedSector;
    }

    function formatUpdatedAt(raw) {
      if (!raw) return 'Aktuell';
      const m = String(raw).match(/^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})/);
      if (!m) return raw;
      const d = new Date(Date.UTC(+m[1], +m[2] - 1, +m[3], +m[4], +m[5]));
      if (isNaN(d)) return raw;
      return d.toLocaleString('de-DE', {
        timeZone: 'Europe/Berlin',
        day: '2-digit', month: '2-digit', year: 'numeric',
        hour: '2-digit', minute: '2-digit'
      }) + ' Uhr';
    }

    async function loadData() {
      const statusEl = document.getElementById('lastUpdated');
      try {
        const res = await fetch('./data.json', { cache: 'no-cache' });
        if (!res.ok) {
          throw new Error('data.json nicht erreichbar (HTTP ' + res.status + ')');
        }
        const text = await res.text();
        const json = JSON.parse(text);
        const rawList = Array.isArray(json.stocks) ? json.stocks : (Array.isArray(json) ? json : []);
        allStocks = rawList.map(normalizeStock).filter(Boolean);
        safeCountCache = null;
        computeRarity();
        sectorRadarList = Array.isArray(json.sector_radar) ? json.sector_radar : [];
        themeRadarList = Array.isArray(json.themeRadar) ? json.themeRadar : [];
        temporaryThemeList = Array.isArray(json.themeRadarTemporary) ? json.themeRadarTemporary : [];
        regimeMarks = (json.regime_lights && typeof json.regime_lights === 'object') ? json.regime_lights : {};
        coverageDiagnostics = json.coverageDiagnostics || null;
        gexProxy = json.gexProxy || null;
        decisionSchemaVersion = json.decisionSchemaVersion ?? null;
        marketRegimeLabel = json.market_regime || '—';
        fxRatesMeta = json.fxRates && typeof json.fxRates === 'object' ? json.fxRates : null;
        eurUsdRate = Number(json.eur_usd) > 0.5 ? Number(json.eur_usd) : null;
        eurHkdRate = Number(json.eur_hkd) > 1 ? Number(json.eur_hkd) : null;
        eurKrwRate = Number(json.eur_krw) > 100 ? Number(json.eur_krw) : null;
        eurSekRate = Number(json.eur_sek) > 1 ? Number(json.eur_sek) : null;
        const fxWarn = [];
        if (eurUsdRate == null) fxWarn.push('EUR/USD fehlt');
        if (eurKrwRate == null) fxWarn.push('EUR/KRW fehlt');
        if (eurSekRate == null) fxWarn.push('EUR/SEK fehlt');
        const usdDate = fxRatesMeta && fxRatesMeta.USD ? fxRatesMeta.USD.date : null;
        if (eurUsdRate != null && !usdDate) fxWarn.push('EUR/USD ohne Kursdatum');
        if (fxWarn.length) showError('⚠ Währung: ' + fxWarn.join(' · ') + ' · Stückzahl nicht berechenbar, wo der Kurs fehlt');
        loadThemes();
        updateRegimeCard();
        renderSectorRadar();
        renderMarketContext();
        const benchText = json.benchmark_mom3m != null ? ` · S&P 3M: ${json.benchmark_mom3m > 0 ? '+' : ''}${json.benchmark_mom3m}%` : '';
        const regText = json.market_regime ? ` · Markt: ${json.market_regime}` : '';
        statusEl.textContent = 'Stand: ' + formatUpdatedAt(json.updated_at) + ` · ${allStocks.length} Werte` + regText + benchText;
        if (Array.isArray(json.warnings) && json.warnings.length) {
          showError('⚠ Datenqualität beim letzten Update: ' + json.warnings.slice(0, 4).join(' · '));
        }
        if (!allStocks.length) {
          showError('Die data.json wurde geladen, enthält aber aktuell keine Einträge.');
        }
      } catch (e) {
        statusEl.textContent = 'Ladefehler';
        showError('Konnte data.json nicht verarbeiten: ' + (e.message || e));
        allStocks = [];
      }

      populateSectors();
      buildFilterPills();
      render();
    }

    function clearActivePreset() {
      activePreset = null;
      document.querySelectorAll('.preset-btn').forEach(b => b.classList.remove('active'));
    }

    function healthCheck(s) {
      const checks = [
        typeof s.profitMargin === 'number' && s.profitMargin > 0,
        typeof s.roe === 'number' && s.roe > 0,
        typeof s.revGrowth === 'number' && s.revGrowth > 0,
        s.cashBurn !== true,
        getFundaScore(s) >= 60
      ];
      return checks.filter(Boolean).length;
    }

    function pioText(s) {
      const p = s.piotroski;
      if (!p || !p.max) return '—';
      const names = { roa: 'ROA > 0', cfo: 'Cashflow > 0', droa: 'ROA steigt', accrual: 'Cashflow > Gewinn', dlever: 'Schulden sinken', dliquid: 'Liquidität steigt', shares: 'keine neuen Aktien', dmargin: 'Bruttomarge steigt', dturn: 'Umschlag steigt' };
      const fails = Object.keys(names).filter(k => p.tests && p.tests[k] === 0).map(k => names[k]);
      return `${p.score}/${p.max}` + (fails.length ? ` · offen: ${fails.join(', ')}` : '');
    }

    function srText(s) {
      const z = Array.isArray(s.srZones) ? s.srZones : [];
      if (!z.length) return '—';
      const r = z.find(x => x.type === 'R');
      const u = z.find(x => x.type === 'S');
      const fmt = x => `${chartFmt(x.low)}–${chartFmt(x.high)} (${x.touches}x)`;
      return `${r ? 'W ' + fmt(r) : 'W —'} / ${u ? 'U ' + fmt(u) : 'U —'}`;
    }

    function isContrarianCandidate(s) {
      const dist = typeof s.distHighPct === 'number' ? s.distHighPct : 0;
      const sold = dist <= -20 && (s.rs3m == null || s.rs3m < 0);
      const p = s.piotroski;
      if (p && p.max && p.score / p.max < 0.55) return false;
      return sold && healthCheck(s) >= 4 && getTechScore(s) <= 35;
    }

    function applyPreset(name) {
      resetStateOnly();
      activePreset = name;
      document.querySelectorAll('.preset-btn').forEach(b => {
        b.classList.toggle('active', b.dataset.preset === name);
      });

      if (name === 'top_conviction') {
        onlyTopConviction = true;
        sortKey = 'conviction_score';
        sortAsc = false;
      } else if (name === 'trend_swing') {
        selectedRatings.add('kaufen');
        document.getElementById('techMin').value = 70;
        document.getElementById('fundaMin').value = 60;
        document.getElementById('volMin').value = 500000;
        onlyOutperformers = true;
      } else if (name === 'pullback') {
        selectedTags.add('Pullback-Chance');
        selectedStatuses.add('Gesunder Rücksetzer');
        document.getElementById('fundaMin').value = 60;
        document.getElementById('volMin').value = 500000;
      } else if (name === 'breakout') {
        selectedTags.add('Ausbruch-Setup');
        selectedTags.add('Boden-Rebound');
        document.getElementById('techMin').value = 55;
        document.getElementById('volMin').value = 500000;
      } else if (name === 'short_setups') {
        onlyShortCandidates = true;
        sortKey = 'shortRrRatio';
        sortAsc = false;
      } else if (name === 'social_hype') {
        onlyCatalyst = true;
      } else if (name === 'contrarian') {
        onlyContrarian = true;
        document.getElementById('techMax').value = 35;
        document.getElementById('fundaMin').value = 60;
        document.getElementById('volMin').value = 500000;
        sortKey = 'funda_score';
        sortAsc = false;
      } else if (name === 'core_only') {
        onlyCore = true;
      }

      syncPillClasses();
      syncToggleClasses();
      renderSectorRadar();
      render();
    }

    function syncPillClasses() {
      document.querySelectorAll('.r-pill').forEach(btn => btn.classList.toggle('active', selectedRatings.has(btn.dataset.val)));
      document.querySelectorAll('.stg-pill').forEach(btn => btn.classList.toggle('active', selectedStrategies.has(btn.dataset.val)));
      document.querySelectorAll('.act-pill').forEach(btn => btn.classList.toggle('active', selectedActions.has(btn.dataset.val)));
      document.querySelectorAll('.rg-pill').forEach(btn => btn.classList.toggle('active', selectedRegions.has(btn.dataset.val)));
      document.querySelectorAll('.st-pill').forEach(btn => btn.classList.toggle('active', selectedStatuses.has(btn.dataset.val)));
      document.querySelectorAll('.tg-pill').forEach(btn => btn.classList.toggle('active', selectedTags.has(btn.dataset.val)));
      document.querySelectorAll('.setup-state-pill').forEach(btn => btn.classList.toggle('active', selectedSetupStates.has(btn.dataset.val)));
    }

    function syncToggleClasses() {
      document.getElementById('watchlistToggle').classList.toggle('active', onlyWatchlist);
      document.getElementById('shortToggle').classList.toggle('active', onlyShortCandidates);
      document.getElementById('stocktwitsToggle').classList.toggle('active', onlyStocktwits);
      document.getElementById('catalystToggle').classList.toggle('active', onlyCatalyst);
      const evBtnEl = document.getElementById('eventChipToggle');
      if (evBtnEl) evBtnEl.classList.toggle('active', onlyEventCatalyst);
      const mqEvEl = document.getElementById('mQuickEvents');
      if (mqEvEl) mqEvEl.classList.toggle('active', onlyEventCatalyst);
      document.getElementById('buildupToggle').classList.toggle('active', onlyBuildup);
      document.getElementById('wsbToggle').classList.toggle('active', onlyWsb);
      document.getElementById('secToggle').classList.toggle('active', onlySec);
      document.getElementById('depotToggle').classList.toggle('active', onlyDepot);
      syncThemeChips();
      document.getElementById('safeEntryToggle').classList.toggle('active', onlySafeEntry);
      const nrBtnEl = document.getElementById('noRiskToggle');
      if (nrBtnEl) nrBtnEl.classList.toggle('active', onlyNoRisk);
      const mqNrEl = document.getElementById('mQuickNoRisk');
      if (mqNrEl) mqNrEl.classList.toggle('active', onlyNoRisk);
      document.getElementById('outperformToggle').classList.toggle('active', onlyOutperformers);
      document.getElementById('nearZoneToggle').classList.toggle('active', onlyNearZone1);
      const decisionBtn = document.getElementById('decisionToggle');
      if (decisionBtn) decisionBtn.classList.toggle('active', onlyActionableDecision);
    }

    function bindPillClicks(selector, targetSet) {
      document.querySelectorAll(selector).forEach(btn => {
        btn.addEventListener('click', () => {
          clearActivePreset();
          const val = btn.dataset.val;
          if (targetSet.has(val)) {
            targetSet.delete(val);
            btn.classList.remove('active');
          } else {
            targetSet.add(val);
            btn.classList.add('active');
          }
          render();
        });
      });
    }

    function buildFilterPills() {
      document.getElementById('ratingFilters').innerHTML = RATINGS.map(r => {
        const count = allStocks.filter(s => s.rating === r).length;
        return `<button class="pill r-pill" data-val="${r}">${r} <span class="count">${count}</span></button>`;
      }).join('');

      document.getElementById('strategyFilters').innerHTML = STRATEGIES.map(st => {
        const count = allStocks.filter(s => s.strategy === st).length;
        return `<button class="pill stg-pill" data-val="${st}">${st} <span class="count">${count}</span></button>`;
      }).join('');

      document.getElementById('actionFilters').innerHTML = AKTIONEN.map(a => {
        const count = allStocks.filter(s => s.aktion === a.key).length;
        return `<button class="pill act-pill" data-val="${a.key}" title="${a.hint}">${a.key} <span class="count">${count}</span></button>`;
      }).join('');

      document.getElementById('regionFilters').innerHTML = REGIONS.map(r => {
        const count = allStocks.filter(s => s.region === r).length;
        return `<button class="pill rg-pill" data-val="${r}">${r} <span class="count">${count}</span></button>`;
      }).join('');

      document.getElementById('statusFilters').innerHTML = STATUSES.map(st => {
        const count = allStocks.filter(s => s.status === st).length;
        return `<button class="pill st-pill" data-val="${st}">${st} <span class="count">${count}</span></button>`;
      }).join('');

      const tags = [...new Set(allStocks.map(s => s.tag).filter(Boolean))];
      document.getElementById('tagFilters').innerHTML = tags.map(t => {
        const count = allStocks.filter(s => s.tag === t).length;
        return `<button class="pill tg-pill" data-val="${t}">${t} <span class="count">${count}</span></button>`;
      }).join('');

      const setupStateBox = document.getElementById('setupStateFilters');
      if (setupStateBox) {
        const states = [...new Map(allStocks.filter(s => s.setupState).map(s => [s.setupState, s.setupStateLabel || s.setupState])).entries()];
        setupStateBox.innerHTML = states.map(([state, label]) => {
          const count = allStocks.filter(s => s.setupState === state).length;
          return `<button class="pill setup-state-pill" data-val="${escapeHtml(state)}">${escapeHtml(label)} <span class="count">${count}</span></button>`;
        }).join('');
      }

      bindPillClicks('.r-pill', selectedRatings);
      bindPillClicks('.stg-pill', selectedStrategies);
      bindPillClicks('.act-pill', selectedActions);
      bindPillClicks('.rg-pill', selectedRegions);
      bindPillClicks('.st-pill', selectedStatuses);
      bindPillClicks('.tg-pill', selectedTags);
      bindPillClicks('.setup-state-pill', selectedSetupStates);
    }



    function hasNoEventOrBurnRisk(s) {
      const nearEarn = s.daysToEarnings != null && s.daysToEarnings <= 7;
      return !nearEarn && !s.cashBurn;
    }

    function hasCatalystEvent(s) {
      return Array.isArray(s.catalyst_event_labels) && s.catalyst_event_labels.length > 0;
    }

    function hasNewsOrUpgrade(s) {
      return Boolean(s.latestUpgrade) || (Array.isArray(s.news) && s.news.length > 0);
    }

    function renderActiveFilterChips() {
      const chips = [];
      if (onlyTopConviction) chips.push({ label: 'Top-20 Conviction', clear: () => { onlyTopConviction = false; } });
      if (onlyCore) chips.push({ label: 'Fokus-Liste', clear: () => { onlyCore = false; } });
      if (onlyContrarian) chips.push({ label: 'Antizyklisch: Gesundheits-Check ≥ 4/5', clear: () => { onlyContrarian = false; } });
      if (onlyShortCandidates) chips.push({ label: 'Short-Chancen', clear: () => { onlyShortCandidates = false; } });
      if (onlyStocktwits) chips.push({ label: 'Stocktwits Trending', clear: () => { onlyStocktwits = false; } });
      if (onlyCatalyst) chips.push({ label: 'Katalysator / Hype', clear: () => { onlyCatalyst = false; } });
      if (onlyEventCatalyst) chips.push({ label: 'Catalyst-Events (5x)', clear: () => { onlyEventCatalyst = false; } });
      if (onlyBuildup) chips.push({ label: 'Aufgeladen', clear: () => { onlyBuildup = false; } });
      if (onlyWsb) chips.push({ label: 'WSB-Trend', clear: () => { onlyWsb = false; } });
      if (onlySec) chips.push({ label: '8-K aktuell', clear: () => { onlySec = false; } });
      if (onlyDepot) chips.push({ label: 'Mein Depot', clear: () => { onlyDepot = false; } });
      selectedThemes.forEach(n => chips.push({ label: 'Thema: ' + n, clear: () => { selectedThemes.delete(n); } }));
      selectedActions.forEach(v => chips.push({ label: `Handlung: ${v}`, clear: () => { selectedActions.delete(v); } }));
      selectedRegions.forEach(v => chips.push({ label: `Region: ${v}`, clear: () => { selectedRegions.delete(v); } }));
      if (onlyWatchlist) chips.push({ label: 'Watchlist ★', clear: () => { onlyWatchlist = false; } });
      if (onlySafeEntry) chips.push({ label: 'Sauberer Einkauf', clear: () => { onlySafeEntry = false; } });
      if (onlyNoRisk) chips.push({ label: 'Ohne Earnings ≤7T & Cash-Burn', clear: () => { onlyNoRisk = false; } });
      if (onlyOutperformers) chips.push({ label: 'RS 3M > 0', clear: () => { onlyOutperformers = false; } });
      if (onlyNearZone1) chips.push({ label: 'Nahe KZ1 (≤ +3%)', clear: () => { onlyNearZone1 = false; } });
      if (onlyActionableDecision) chips.push({ label: 'Entscheidung aktiv', clear: () => { onlyActionableDecision = false; } });
      selectedSetupStates.forEach(v => chips.push({ label: `Setup-Zustand: ${v}`, clear: () => { selectedSetupStates.delete(v); } }));
      if (selectedIndustry) chips.push({ label: `Branche: ${selectedIndustry}`, clear: () => { selectedIndustry = ''; renderSectorRadar(); } });
      if (selectedSector) chips.push({ label: `Sektor: ${selectedSector}`, clear: () => { selectedSector = ''; document.getElementById('sectorSelect').value = ''; } });
      selectedRatings.forEach(v => chips.push({ label: `Signal: ${v}`, clear: () => { selectedRatings.delete(v); } }));
      selectedStrategies.forEach(v => chips.push({ label: `Strategie: ${v}`, clear: () => { selectedStrategies.delete(v); } }));
      selectedStatuses.forEach(v => chips.push({ label: `Phase: ${v}`, clear: () => { selectedStatuses.delete(v); } }));
      selectedTags.forEach(v => chips.push({ label: `Setup: ${v}`, clear: () => { selectedTags.delete(v); } }));

      const mfc = document.getElementById('mobileFilterCount');
      if (mfc) mfc.textContent = chips.length ? String(chips.length) : '';
      const bar = document.getElementById('activeFiltersBar');
      bar.innerHTML = chips.map((c, i) => `<button class="active-chip" data-ci="${i}">${c.label} ✕</button>`).join('');
      bar.querySelectorAll('.active-chip').forEach(btn => {
        btn.addEventListener('click', () => {
          chips[+btn.dataset.ci].clear();
          clearActivePreset();
          syncPillClasses();
          syncToggleClasses();
          render();
        });
      });
    }

    let visibleRows = 100;
    let lastFilterSig = '';

    function renderClusterBox() {
      const box = document.getElementById('clusterBox');
      if (!box) return;
      const wl = allStocks.filter(s => watchlistSet.has(s.ticker));
      if (wl.length < 2) { box.classList.remove('visible'); box.innerHTML = ''; return; }
      const groups = {};
      wl.forEach(s => {
        const key = s.catalystTopic || s.industry || s.sector || 'Sonstige';
        (groups[key] = groups[key] || []).push(s.ticker);
      });
      const entries = Object.entries(groups).sort((a, b) => b[1].length - a[1].length);
      const chips = entries.slice(0, 8).map(([k, arr]) => {
        const share = Math.round(arr.length / wl.length * 100);
        const hot = wl.length >= 3 && arr.length >= 2 && share >= 40;
        return `<span class="radar-chip ${hot ? 'active' : ''}" title="${arr.join(', ')}">${k}: ${arr.length} (${share}%)${hot ? ' ⚠' : ''}</span>`;
      }).join('');
      box.innerHTML = `<span class="radar-title">Klumpenrisiko Watchlist</span>${chips}<span class="radar-meta">${wl.length} Werte · ⚠ ab 40 % im selben Thema/Branche</span>`;
      box.classList.add('visible');
    }

    function render() {
      updateToggleCounts();
      const q = document.getElementById('searchInput').value.toLowerCase().trim();
      const tMin = Math.min(+document.getElementById('techMin').value, +document.getElementById('techMax').value);
      const tMax = Math.max(+document.getElementById('techMin').value, +document.getElementById('techMax').value);
      const fMin = Math.min(+document.getElementById('fundaMin').value, +document.getElementById('fundaMax').value);
      const fMax = Math.max(+document.getElementById('fundaMin').value, +document.getElementById('fundaMax').value);
      const cMin = +document.getElementById('chanceMin').value;
      const rMax = +document.getElementById('riskMax').value;
      const vMin = +document.getElementById('volMin').value;
      const turnMin = +document.getElementById('turnMin').value;

      document.querySelectorAll('th[data-sort]').forEach(th => {
        th.classList.remove('sorted-asc', 'sorted-desc');
        if (th.dataset.sort === sortKey) {
          th.classList.add(sortAsc ? 'sorted-asc' : 'sorted-desc');
        }
      });
      const qTop20 = document.getElementById('mQuickTop20');
      const qNear = document.getElementById('mQuickNearKz1');
      const qShort = document.getElementById('mQuickShort');
      const qWatch = document.getElementById('mQuickWatch');
      const qSort = document.getElementById('mQuickSortConv');
      if (qTop20) qTop20.classList.toggle('active', onlyTopConviction);
      if (qNear) qNear.classList.toggle('active', onlyNearZone1);
      if (qShort) qShort.classList.toggle('active', onlyShortCandidates);
      if (qWatch) qWatch.classList.toggle('active', onlyWatchlist);
      if (qSort) {
        qSort.classList.toggle('active', sortKey === 'conviction_score');
        qSort.textContent = sortKey === 'conviction_score'
          ? (sortAsc ? 'Sort: Conv. ▲' : 'Sort: Conv. ▼')
          : 'Sort: Conv. ▼';
      }

      document.getElementById('techRangeLabel').textContent = `${tMin} – ${tMax}`;
      document.getElementById('fundaRangeLabel').textContent = `${fMin} – ${fMax}`;
      document.getElementById('chanceRiskLabel').textContent = `Chance ≥ ${cMin} · Risiko ≤ ${rMax}`;
      document.getElementById('volLabel').textContent = vMin > 0 ? `ab ${formatVol(vMin)}` : 'alle';
      document.getElementById('turnLabel').textContent = turnMin > 0 ? `ab ${turnMin} Mio. €` : 'alle';

      let filtered = allStocks.filter(s => {
        const tech = getTechScore(s);
        const funda = getFundaScore(s);
        const safe = isSafeEntryStock(s, computeFallbackZones(s));
        if (onlyWatchlist && !watchlistSet.has(s.ticker)) return false;
        if (onlyShortCandidates && !s.isShortCandidate) return false;
        if (onlyStocktwits && !s.stocktwitsTrending) return false;
        if (onlyCatalyst && !(s.catalystStrength === 'hard' || s.newsCatalyst || s.stocktwitsTrending || s.anomalyLevel || s.buildupLevel === 'Aufgeladen')) return false;
        if (onlyActionableDecision && !s.decisionBox?.actionable) return false;
        if (selectedSetupStates.size && !selectedSetupStates.has(s.setupState)) return false;
        if (onlyEventCatalyst && !hasCatalystEvent(s)) return false;
        if (onlyBuildup && s.buildupLevel !== 'Aufgeladen') return false;
        if (onlyWsb && !s.wsbTrend) return false;
        if (onlySec && !s.sec8kRecent) return false;
        if (onlyDepot && !depotSet.has(s.ticker)) return false;
        if (selectedThemes.size && !themeMatch(s)) return false;
        if (selectedActions.size && !selectedActions.has(s.aktion)) return false;
        if (selectedRegions.size && !selectedRegions.has(s.region)) return false;
        if (onlySafeEntry && !safe) return false;
        if (onlyNoRisk && !hasNoEventOrBurnRisk(s)) return false;
        if (onlyCore && !s.is_core) return false;
        if (onlyContrarian && !isContrarianCandidate(s)) return false;
        if (selectedSector && s.sector !== selectedSector) return false;
        if (selectedIndustry && s.industry !== selectedIndustry && s.sector !== selectedIndustry) return false;
        if (selectedRatings.size && !selectedRatings.has(s.rating)) return false;
        if (selectedStrategies.size && !selectedStrategies.has(s.strategy)) return false;
        if (selectedStatuses.size && !selectedStatuses.has(s.status)) return false;
        if (selectedTags.size && !selectedTags.has(s.tag)) return false;
        if (onlyOutperformers && (s.rs3m == null || s.rs3m <= 0)) return false;
        if (onlyNearZone1 && (s.distBuyZone1Pct == null || s.distBuyZone1Pct > 3.0)) return false;
        if (tech < tMin || tech > tMax) return false;
        if (funda < fMin || funda > fMax) return false;
        if (s.chance < cMin) return false;
        if (s.risk > rMax) return false;
        if (vMin > 0 && (s.avgVolume || 0) < vMin) return false;
        const fxTurn = currencyToEurFactor(s.currency);
        if (turnMin > 0 && fxTurn != null && ((s.avgVolume * (s.price || 0) * fxTurn) / 1e6) < turnMin) return false;
        if (q) {
          const noteText = notesMap[s.ticker] || '';
          const newsTitles = (s.news || []).map(n => n.title || '').join(' ');
          const hay = `${s.name} ${s.ticker} ${s.isin} ${s.country} ${s.sector} ${s.industry} ${s.strategy} ${s.tag} ${s.setup_label} ${s.setupState || ''} ${s.setupStateLabel || ''} ${s.decisionBox?.decision || ''} ${s.decisionBox?.confirmation || ''} ${(s.themes || []).join(' ')} ${s.themePrimary || ''} ${s.catalystStrength || ''} ${s.catalystCategory || ''} ${(s.setupBlockers || []).join(' ')} ${s.shortSetup || ''} ${s.catalystTopic || ''} ${s.latestUpgrade || ''} ${newsTitles} ${noteText} ${s.is_core ? 'fokus-liste' : ''} ${s.stocktwitsTrending ? 'stocktwits' : ''} ${s.isShortCandidate ? 'short' : ''} ${s.buildupLevel || ''} ${s.anomalyLevel || ''} ${s.aktion || ''} ${s.region || ''}`.toLowerCase();
          if (!hay.includes(q)) return false;
        }
        return true;
      });

      const getSortVal = (x) => sortKey === 'tech_score' ? getTechScore(x)
        : (sortKey === 'funda_score' ? getFundaScore(x)
        : (sortKey === 'conviction_score' ? getConvictionScore(x)
        : (x[sortKey] ?? -999999)));

      filtered.sort((a, b) => {
        if (q) {
          const exactA = a.ticker.toLowerCase() === q || a.ticker.split('.')[0].toLowerCase() === q;
          const exactB = b.ticker.toLowerCase() === q || b.ticker.split('.')[0].toLowerCase() === q;
          if (exactA !== exactB) return exactA ? -1 : 1;
        }
        const v1 = getSortVal(a);
        const v2 = getSortVal(b);
        if (typeof v1 === 'number' && typeof v2 === 'number') {
          return sortAsc ? v1 - v2 : v2 - v1;
        }
        return sortAsc ? String(v1).localeCompare(String(v2)) : String(v2).localeCompare(String(v1));
      });

      if (onlyTopConviction) {
        filtered = [...filtered]
          .sort((a, b) => getConvictionScore(b) - getConvictionScore(a))
          .slice(0, 20);
      }

      currentFilteredStocks = filtered;
      const sig = [q, tMin, tMax, fMin, fMax, cMin, rMax, vMin, turnMin, sortKey, sortAsc, filtered.length].join('|');
      if (sig !== lastFilterSig) { visibleRows = 100; lastFilterSig = sig; }
      renderActiveFilterChips();

      const buyCount = filtered.filter(s => s.rating === 'kaufen').length;
      const shortCount = filtered.filter(s => s.isShortCandidate).length;
      const safeCount = filtered.filter(s => isSafeEntryStock(s, computeFallbackZones(s))).length;
      document.getElementById('kpiTotal').textContent = filtered.length;
      document.getElementById('kpiBuyShort').innerHTML = `<span style="color:var(--buy);">${buyCount}</span> / <span style="color:var(--sell);">${shortCount}</span>`;
      const avgTech = filtered.length ? Math.round(filtered.reduce((acc, item) => acc + getTechScore(item), 0) / filtered.length) : 0;
      const avgFunda = filtered.length ? Math.round(filtered.reduce((acc, item) => acc + getFundaScore(item), 0) / filtered.length) : 0;
      document.getElementById('kpiTech').textContent = avgTech;
      document.getElementById('kpiFunda').textContent = avgFunda;
      document.getElementById('kpiSafeSub').textContent = `Saubere Longs: ${safeCount}`;

      const tbody = document.getElementById('tableBody');
      tbody.innerHTML = filtered.slice(0, visibleRows).map((s, idx) => {
        const tech = getTechScore(s);
        const funda = getFundaScore(s);
        const conv = getConvictionScore(s);
        const isStarred = watchlistSet.has(s.ticker);
        const hasNote = Boolean((notesMap[s.ticker] || '').trim());
        const badgeCls = s.rating === 'kaufen' ? 'badge-buy' : (s.rating === 'verkaufen' ? 'badge-sell' : 'badge-hold');
        const dots = [1, 2, 3, 4, 5].map(i => `<span class="dot ${i <= s.chance ? 'filled' : ''}"></span>`).join('');
        const rsCls = s.rs3m != null ? (s.rs3m >= 0 ? 'pos-val' : 'neg-val') : '';
        const rsText = s.rs3m != null ? `${s.rs3m > 0 ? '+' : ''}${s.rs3m}%` : '—';

        const showShortCols = onlyShortCandidates || (s.isShortCandidate && s.rating !== 'kaufen');
        const distVal = showShortCols ? s.distShortZone1Pct : s.distBuyZone1Pct;
        const distCls = distVal != null && distVal <= 3.0 ? 'zone-hit' : '';
        const distText = distVal != null ? `${distVal > 0 ? '+' : ''}${distVal}%` : '—';

        const activeRr = showShortCols ? s.shortRrRatio : s.rrRatio;
        const rrText = activeRr > 0 ? `1:${activeRr}` : '—';
        const rrCls = activeRr >= 1.8 ? 'pos-val' : '';

        const earnText = s.daysToEarnings != null
          ? (s.daysToEarnings <= 7 ? `<span class="earn-badge">${s.daysToEarnings}T</span>` : `${s.daysToEarnings}T`)
          : '<span title="Earnings-Termin unbekannt – manuell prüfen" style="color:var(--hold);">?</span>';
        const coreChip = s.is_core ? '<span class="core-badge">Fokus</span>' : '';
        const shortChip = s.isShortCandidate ? `<span class="short-badge">${s.shortSetup || 'Short'}</span>` : '';
        const stChip = s.stocktwitsTrending ? `<span class="st-badge">ST${s.stocktwitsRank ? ' #' + s.stocktwitsRank : ''}</span>` : '';
        const catChip = s.newsCatalyst ? `<span class="catalyst-badge">${s.catalystTopic || 'Catalyst'}</span>` : '';
        const anoChip = s.anomalyLevel ? `<span class="catalyst-badge" title="${s.anomalyReasons.join(', ')}">${s.anomalyLevel}</span>` : '';
        const buChip = s.buildupLevel ? `<span class="st-badge" title="${s.buildupReasons.join(', ')}${s.buildupPivot ? ' · Pivot ' + s.buildupPivot : ''}">${s.buildupLevel}</span>` : '';
        const newChip = s.newInFocus ? '<span class="new-badge">Neu</span>' : '';
        const newsBadge = hasNewsOrUpgrade(s) ? '<span class="news-chip">News</span>' : '';
        const decisionChip = s.decisionBox ? `<span class="decision-badge ${s.decisionBox.actionable ? 'decision-go' : (s.setupState === 'extended' ? 'decision-stop' : 'decision-watch')}" title="${escapeHtml((s.setupBlockers || []).join(' · ') || s.decisionBox.confirmation || '')}">${escapeHtml(s.decisionBox.decision || 'Beobachten')}</span>` : '';
        const setupChip = s.setupStateLabel ? `<span class="setup-badge">${escapeHtml(s.setupStateLabel)}</span>` : '';
        const themeChip = s.themeEffective ? `<span class="theme-badge" title="${escapeHtml((s.themes || []).join(', '))}">${escapeHtml(s.themeEffective)}</span>` : '';
        const liqWarn = liquidityWarning(s);
        const liqChip = liqWarn ? `<span class="catalyst-badge" title="${escapeHtml(liqWarn)}">${escapeHtml(liqWarn)}</span>` : '';
        const boxCatalyst = s.decisionBox?.catalyst || null;
        const catalystStrength = boxCatalyst?.strength || s.catalystStrength;
        const catalystCategory = boxCatalyst?.category || s.catalystCategory || '';
        const catalystChip = catalystStrength && catalystStrength !== 'none' ? `<span class="catalyst-badge" title="${escapeHtml(boxCatalyst?.reason || s.catalystAssessment?.reason || '')}">Kat. ${escapeHtml(catalystStrength)}/${escapeHtml(catalystCategory)}</span>` : '';
        const noteMark = hasNote ? ' · 📝' : '';
        const deltaMark = s.scoreDelta && Math.abs(s.scoreDelta) >= 2 ? ` · ${s.scoreDelta > 0 ? '+' : ''}${s.scoreDelta}` : '';
        const rsiCls = s.rsi != null && s.rsi > 68 ? 'hot-rsi' : '';
        return `
          <tr data-idx="${idx}">
            <td onclick="event.stopPropagation();"><button class="star-btn ${isStarred ? 'starred' : ''}" data-ticker="${s.ticker}" title="Watchlist">${isStarred ? '★' : '☆'}</button><button class="depot-btn ${depotSet.has(s.ticker) ? 'in-depot' : ''}" data-ticker="${s.ticker}" title="Mein Depot">💼</button></td>
            <td>
              <div class="stock-name">${escapeHtml(s.name)}${decisionChip}${setupChip}${themeChip}${liqChip}${catalystChip}${coreChip}${shortChip}${stChip}${catChip}${anoChip}${buChip}${newChip}${newsBadge}</div>
              <div class="stock-sub">${escapeHtml(s.ticker)}${s.tag ? ' · ' + escapeHtml(s.tag) : ''}${s.shortHistory ? ' · kurze Historie' : ''}${deltaMark}${noteMark}</div>
            </td>
            <td><strong>${s.price != null ? s.price : '—'}</strong> <span class="stock-sub">${s.currency}</span></td>
            <td><span class="${distCls}">${distText}</span></td>
            <td><span class="${rrCls}">${rrText}</span>${s.rrCapped || (s.crvTarget1Raw != null && s.crvTarget1 != null && Number(s.crvTarget1Raw) > Number(s.crvTarget1)) ? '<div class="stock-sub">Cap 1:4</div>' : ''}</td>
            <td title="${s.t1 != null ? 'Ziel 1: ' + s.t1 + ' ' + s.currency + ' (' + s.t1Basis + ')' + (s.t2 != null ? ' · Ziel 2: ' + s.t2 + ' ' + s.currency + ' (' + s.t2Basis + ')' : '') : (s.decisionBox ? 'Kein Struktur-Ziel 1 – Analystenziele sind nur Kontext' : '')}">${s.t1Pct != null ? `<span class="pos-val">+${s.t1Pct}%</span>${s.t2Pct != null ? ` <span class="stock-sub">/ +${s.t2Pct}%</span>` : ''}` : '—'}</td>
            <td>${earnText}</td>
            <td><span class="badge ${badgeCls}">${s.rating}</span></td>
            <td><span class="act-chip ${tradeAction(s).green ? 'act-go' : (s.aktion === 'Handeln' ? 'act-wait' : aktionMeta(s.aktion).cls)}" title="${aktionMeta(s.aktion).hint} · Phase: ${s.status}">${s.aktion}</span></td>
            <td><span class="status-chip">${s.status}</span></td>
            <td><div class="chance-dots">${dots}</div><span class="rarity ${s.rarityTop <= 10 ? 'hot' : ''}" title="Anteil der Aktien mit besserem Gesamtscore: Top ${s.rarityTop} %">Top ${s.rarityTop} %</span></td>
            <td title="${escapeHtml(scoreOriginText(s))}">
              <div class="score-bar-wrap">
                <div class="score-bar"><div class="score-fill" style="width:${tech}%"></div></div>
                <strong>${tech}</strong>
              </div>
              <div class="stock-sub">${getTechScoreRaw(s) != null ? `roh ${getTechScoreRaw(s)}${s.techScoreCappedShortHistory ? ' · Cap 49' : ''}` : 'kalibriert'}</div>
            </td>
            <td title="${escapeHtml(scoreOriginText(s))}">
              <div class="score-bar-wrap">
                <div class="score-bar"><div class="score-fill" style="width:${funda}%"></div></div>
                <strong>${funda}</strong>
              </div>
              <div class="stock-sub">${s.fundaScoreNeutralMissing ? 'fehlt → neutral' : (getFundaScoreRaw(s) != null ? `roh ${getFundaScoreRaw(s)}` : 'kalibriert')}</div>
            </td>
            <td><span class="${rsCls}">${rsText}</span></td>
            <td><span class="${rsiCls}">${s.rsi != null ? s.rsi : '—'}</span></td>
            <td><strong>${conv}</strong></td>
          </tr>
        `;
      }).join('');

      const moreWrap = document.getElementById('moreWrap');
      if (moreWrap) {
        moreWrap.innerHTML = filtered.length > visibleRows
          ? `<button class="btn-action" id="moreRowsBtn">Mehr laden (${visibleRows} von ${filtered.length})</button>`
          : (filtered.length ? `<span class="radar-meta">${filtered.length} Treffer angezeigt</span>` : '');
        const mb = document.getElementById('moreRowsBtn');
        if (mb) mb.addEventListener('click', () => { visibleRows += 100; render(); });
      }
      renderClusterBox();

      fitTable();

      tbody.querySelectorAll('.depot-btn').forEach(btn => {
        btn.addEventListener('click', () => {
          const t = btn.dataset.ticker;
          if (depotSet.has(t)) depotSet.delete(t); else depotSet.add(t);
          saveDepot();
          render();
        });
      });

      tbody.querySelectorAll('.star-btn').forEach(btn => {
        btn.addEventListener('click', () => {
          const t = btn.dataset.ticker;
          if (watchlistSet.has(t)) watchlistSet.delete(t);
          else watchlistSet.add(t);
          saveWatchlist();
          render();
        });
      });

      tbody.querySelectorAll('tr').forEach(tr => {
        tr.addEventListener('click', () => openModal(filtered[+tr.dataset.idx]));
      });
      markActiveRow(false);
    }

    function triggerDownload(filename, content, mimeType) {
      const blob = new Blob([content], { type: mimeType });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      URL.revokeObjectURL(url);
    }

    function exportWatchlistJson() {
      const payload = {
        exported_at: new Date().toISOString(),
        budget_eur: budgetAmount,
        max_risk_eur: maxRiskEur,
        watchlist: [...watchlistSet],
        depot: [...depotSet],
        notes: notesMap
      };
      triggerDownload('alphapulse-watchlist-backup.json', JSON.stringify(payload, null, 2), 'application/json');
    }

    function importWatchlistJson(file) {
      if (!file) return;
      const reader = new FileReader();
      reader.onload = (ev) => {
        try {
          const data = JSON.parse(String(ev.target?.result || '{}'));
          if (Array.isArray(data.depot)) {
            data.depot.forEach(t => { if (t) depotSet.add(String(t)); });
            saveDepot();
          }
          if (Array.isArray(data.watchlist)) {
            data.watchlist.forEach(t => { if (t) watchlistSet.add(String(t)); });
            saveWatchlist();
          }
          if (data.notes && typeof data.notes === 'object') {
            Object.entries(data.notes).forEach(([k, v]) => {
              if (String(v || '').trim()) notesMap[k] = String(v);
            });
            saveNotes();
          }
          if (Number(data.budget_eur) > 0) {
            budgetAmount = Number(data.budget_eur);
            try { localStorage.setItem(STORAGE_BUDGET, String(budgetAmount)); } catch {}
          }
          if (Number(data.max_risk_eur) > 0) {
            maxRiskEur = Number(data.max_risk_eur);
            try { localStorage.setItem(STORAGE_RISK_EUR, String(maxRiskEur)); } catch {}
          }
          render();
        } catch (err) {
          showError('JSON-Import fehlgeschlagen: ' + (err.message || err));
        }
      };
      reader.readAsText(file);
    }

    function csvCell(val) {
      const s = val == null ? '' : String(val);
      return '"' + s.replaceAll('"', '""') + '"';
    }

    function exportFilteredCsv() {
      const headers = [
        'Watchlist', 'Ticker', 'Name', 'Short_Setup', 'Short_Zone_1', 'Short_Ziel', 'Short_Stopp', 'Short_CRV',
        'Stocktwits_Rank', 'Katalysator_Thema', 'Sektor', 'Branche', 'Kurs', 'Waehrung',
        'Abstand_KZ1_Pct', 'Kaufzone_1', 'Kaufzone_2', 'Zielzone',
        'Stopp_Loss', 'CRV', 'Max_Hebel', 'UpDown_Vol_Ratio',
        'Cash_Burn', 'Tage_bis_Earnings', 'Letztes_Upgrade',
        'Signal', 'Handlung', 'Chart_Phase', 'Setup', 'Tech_Score', 'Tech_Score_Roh', 'Tech_Cap_Kurze_Historie', 'Qualitaet_Score', 'Qualitaet_Score_Roh', 'Funda_Fehlt_Neutral', 'Conviction_Score',
        'Mom_3M_Pct', 'RS_3M_Pct', 'Benchmark', '52W_Abstand_Pct', 'RSI', 'Gap_Risiko_Pct', 'ISIN',
        'Setup_Zustand', 'Entscheidung', 'Bestaetigung', 'Trigger', 'Invalidierung', 'Entscheidungs_Stopp',
        'Ziel1_Struktur', 'CRV_Ziel1', 'Ziel2', 'CRV_Ziel2', 'Blocker', 'Themen', 'Katalysator',
        'Datenqualitaet', 'Datenstand', 'Kurze_Historie', 'Alert_Kategorien', 'Notiz'
      ];
      const rows = currentFilteredStocks.map(s => [
        watchlistSet.has(s.ticker) ? 'JA' : 'NEIN',
        s.ticker,
        s.name,
        s.shortSetup || '',
        s.shortZone1 || '',
        s.shortTarget || '',
        s.shortStop ?? '',
        s.shortRrRatio || '',
        s.stocktwitsRank ?? '',
        s.catalystTopic || '',
        s.sector,
        s.industry,
        s.price ?? '',
        s.currency,
        s.distBuyZone1Pct ?? '',
        s.buyZone1,
        s.buyZone2,
        s.sellZone,
        s.stopLoss ?? '',
        s.rrRatio || '',
        s.maxSuggestedLeverage || '',
        s.upDownVolRatio ?? '',
        s.cashBurn ? 'JA' : 'NEIN',
        s.daysToEarnings ?? '',
        s.latestUpgrade || '',
        s.rating,
        s.aktion,
        s.status,
        s.setup_label,
        s.tech_score,
        s.tech_score_raw ?? '',
        s.techScoreCappedShortHistory ? 'JA' : 'NEIN',
        s.funda_score,
        s.funda_score_raw ?? '',
        s.fundaScoreNeutralMissing ? 'JA' : 'NEIN',
        getConvictionScore(s),
        s.mom3m ?? '',
        s.rs3m ?? '',
        s.benchmark || '',
        s.distHighPct ?? '',
        s.rsi ?? '',
        s.gapRiskPct ?? '',
        s.isin || '',
        s.setupStateLabel || s.setupState || '',
        s.decisionBox?.decision || '',
        s.decisionBox?.confirmation || '',
        s.decisionBox?.trigger || '',
        s.decisionBox?.invalidation ?? '',
        s.decisionBox?.stop ?? '',
        s.t1 ?? '',
        s.crvTarget1 ?? '',
        s.t2 ?? '',
        s.crvTarget2 ?? '',
        (s.setupBlockers || []).join(' | '),
        (s.themes || []).join(' | '),
        s.catalystStrength ? `${s.catalystStrength}/${s.catalystCategory || ''}` : '',
        s.dataQuality ?? '',
        s.decisionBox?.dataAsOf || s.lastBarDate || '',
        s.shortHistory ? 'JA' : 'NEIN',
        (s.alertCategories || []).join(' | '),
        notesMap[s.ticker] || ''
      ].map(csvCell).join(';'));

      const csvContent = '\ufeff' + [headers.map(csvCell).join(';'), ...rows].join('\n');
      triggerDownload('alphapulse-scanner.csv', csvContent, 'text/csv;charset=utf-8;');
    }

function resetStateOnly() {
      selectedRatings.clear();
      selectedStrategies.clear();
      selectedStatuses.clear();
      selectedTags.clear();
      selectedSetupStates.clear();
      onlyActionableDecision = false;
      selectedSector = '';
      selectedIndustry = '';
      onlyWatchlist = false;
      onlyShortCandidates = false;
      onlyStocktwits = false;
      onlyCatalyst = false;
      onlyEventCatalyst = false;
      onlyBuildup = false;
      onlyWsb = false;
      onlySec = false;
      onlyDepot = false;
      selectedThemes.clear();
      selectedActions.clear();
      selectedRegions.clear();
      onlySafeEntry = false;
      onlyNoRisk = false;
      onlyOutperformers = false;
      onlyNearZone1 = false;
      onlyCore = false;
      onlyContrarian = false;
      onlyTopConviction = false;
      activePreset = null;
      sortKey = 'tech_score';
      sortAsc = false;
      document.querySelectorAll('.preset-btn').forEach(b => b.classList.remove('active'));
      document.getElementById('searchInput').value = '';
      document.getElementById('sectorSelect').value = '';
      document.getElementById('techMin').value = 0;
      document.getElementById('techMax').value = 100;
      document.getElementById('fundaMin').value = 0;
      document.getElementById('fundaMax').value = 100;
      document.getElementById('chanceMin').value = 1;
      document.getElementById('riskMax').value = 5;
      document.getElementById('volMin').value = FRONTEND_MIN_AVG_VOLUME;
      document.getElementById('turnMin').value = FRONTEND_MIN_TURNOVER_MIO_EUR;
      syncPillClasses();
      syncToggleClasses();
      renderSectorRadar();
    }

    document.querySelectorAll('.preset-btn').forEach(btn => {
      btn.addEventListener('click', () => {
        const p = btn.dataset.preset;
        if (activePreset === p) {
          resetStateOnly();
          render();
        } else {
          applyPreset(p);
        }
      });
    });

    document.getElementById('modalClose').onclick = () => document.getElementById('modalBackdrop').classList.remove('open');
    document.getElementById('modalBackdrop').onclick = (e) => {
      if (e.target.id === 'modalBackdrop') document.getElementById('modalBackdrop').classList.remove('open');
    };

    document.getElementById('openGuideBtn').onclick = () => document.getElementById('guideBackdrop').classList.add('open');
    document.getElementById('guideClose').onclick = () => document.getElementById('guideBackdrop').classList.remove('open');
    document.getElementById('guideBackdrop').onclick = (e) => {
      if (e.target.id === 'guideBackdrop') document.getElementById('guideBackdrop').classList.remove('open');
    };

    document.getElementById('sectorSelect').addEventListener('change', (e) => {
      clearActivePreset();
      selectedSector = e.target.value;
      render();
    });

    const watchBtn = document.getElementById('watchlistToggle');
    watchBtn.addEventListener('click', () => {
      onlyWatchlist = !onlyWatchlist;
      watchBtn.classList.toggle('active', onlyWatchlist);
      render();
    });

    const shortBtn = document.getElementById('shortToggle');
    shortBtn.addEventListener('click', () => {
      clearActivePreset();
      onlyShortCandidates = !onlyShortCandidates;
      shortBtn.classList.toggle('active', onlyShortCandidates);
      render();
    });

    const stBtn = document.getElementById('stocktwitsToggle');
    stBtn.addEventListener('click', () => {
      clearActivePreset();
      onlyStocktwits = !onlyStocktwits;
      stBtn.classList.toggle('active', onlyStocktwits);
      render();
    });


    const evChipBtn = document.getElementById('eventChipToggle');
    if (evChipBtn) {
      evChipBtn.addEventListener('click', () => {
        clearActivePreset();
        onlyEventCatalyst = !onlyEventCatalyst;
        syncToggleClasses();
        render();
      });
    }
    const mqEvBtn = document.getElementById('mQuickEvents');
    if (mqEvBtn) {
      mqEvBtn.addEventListener('click', () => {
        clearActivePreset();
        onlyEventCatalyst = !onlyEventCatalyst;
        syncToggleClasses();
        render();
      });
    }

    const catBtn = document.getElementById('catalystToggle');
    catBtn.addEventListener('click', () => {
      clearActivePreset();
      onlyCatalyst = !onlyCatalyst;
      catBtn.classList.toggle('active', onlyCatalyst);
      render();
    });

    const buildupBtn = document.getElementById('buildupToggle');
    buildupBtn.addEventListener('click', () => {
      clearActivePreset();
      onlyBuildup = !onlyBuildup;
      buildupBtn.classList.toggle('active', onlyBuildup);
      render();
    });

    const wsbBtn = document.getElementById('wsbToggle');
    wsbBtn.addEventListener('click', () => {
      clearActivePreset();
      onlyWsb = !onlyWsb;
      wsbBtn.classList.toggle('active', onlyWsb);
      render();
    });

    const secBtn = document.getElementById('secToggle');
    secBtn.addEventListener('click', () => {
      clearActivePreset();
      onlySec = !onlySec;
      secBtn.classList.toggle('active', onlySec);
      render();
    });

    const depotBtn = document.getElementById('depotToggle');
    depotBtn.addEventListener('click', () => {
      clearActivePreset();
      onlyDepot = !onlyDepot;
      depotBtn.classList.toggle('active', onlyDepot);
      render();
    });

    const mobileFilterBtn = document.getElementById('mobileFilterBtn');
    mobileFilterBtn.addEventListener('click', () => {
      const open = mobileFilterBtn.classList.toggle('open');
      document.querySelectorAll('.preset-bar, .filter-panel').forEach(el => el.classList.toggle('mcollapsed', !open));
    });

    const COL_DEFS = [
      [3, 'Kurs'], [4, 'Abst. Zone'], [5, 'CRV'], [6, 'Ziele'], [7, 'Earnings'], [8, 'Signal'], [9, 'Handlung'],
      [10, 'Chart-Phase'], [11, 'Chance'], [12, 'Tech'], [13, 'Qualität'], [14, 'RS 3M'], [15, 'RSI'], [16, 'Conv.']
    ];

    function applyCols() {
      const tbl = document.querySelector('.table-wrap table');
      if (!tbl) return;
      COL_DEFS.forEach(([n]) => tbl.classList.toggle('hide-c' + n, hiddenCols.has(n)));
      fitTable();
    }

    function buildColMenu() {
      const menu = document.getElementById('colMenu');
      if (!menu) return;
      menu.innerHTML = COL_DEFS.map(([n, label]) =>
        `<label><input type="checkbox" data-col="${n}" ${hiddenCols.has(n) ? '' : 'checked'} /> ${label}</label>`
      ).join('') + '<button class="btn-action" id="colReset" type="button">Alle anzeigen</button>';
      menu.querySelectorAll('input[type=checkbox]').forEach(cb => {
        cb.addEventListener('change', () => {
          const n = Number(cb.dataset.col);
          if (cb.checked) hiddenCols.delete(n); else hiddenCols.add(n);
          try { localStorage.setItem(STORAGE_COLS, JSON.stringify([...hiddenCols])); } catch {}
          applyCols();
        });
      });
      document.getElementById('colReset').addEventListener('click', () => {
        hiddenCols.clear();
        try { localStorage.setItem(STORAGE_COLS, '[]'); } catch {}
        buildColMenu();
        applyCols();
      });
    }

    document.getElementById('colBtn').addEventListener('click', (e) => {
      e.stopPropagation();
      const menu = document.getElementById('colMenu');
      menu.style.display = menu.style.display === 'block' ? 'none' : 'block';
    });
    document.addEventListener('click', (e) => {
      const menu = document.getElementById('colMenu');
      if (menu && menu.style.display === 'block' && !e.target.closest('.col-wrap')) menu.style.display = 'none';
    });
    buildColMenu();
    applyCols();

    const STORAGE_FOLD = 'alphapulse_fold_v1';
    let foldState = loadJsonStorage(STORAGE_FOLD, {});
    if (!foldState || typeof foldState !== 'object' || Array.isArray(foldState)) foldState = {};

    function applyFold() {
      document.body.classList.toggle('hide-kpi', !!foldState.kpi);
      document.body.classList.toggle('hide-radar', !!foldState.radar);
      document.getElementById('foldKpi').textContent = (foldState.kpi ? '▸ ' : '▾ ') + 'Kennzahlen';
      document.getElementById('foldRadar').textContent = (foldState.radar ? '▸ ' : '▾ ') + 'Sektor-Radar';
    }

    [['foldKpi', 'kpi'], ['foldRadar', 'radar']].forEach(([id, key]) => {
      document.getElementById(id).addEventListener('click', () => {
        foldState[key] = !foldState[key];
        try { localStorage.setItem(STORAGE_FOLD, JSON.stringify(foldState)); } catch {}
        applyFold();
        fitTable();
      });
    });
    applyFold();

    const layoutEl = document.getElementById('layout');
    const sideBtn = document.getElementById('sidebarToggle');
    try { if (localStorage.getItem(STORAGE_SIDE) === 'off') layoutEl.classList.add('no-side'); } catch {}
    sideBtn.addEventListener('click', () => {
      const off = layoutEl.classList.toggle('no-side');
      try { localStorage.setItem(STORAGE_SIDE, off ? 'off' : 'on'); } catch {}
      fitTable();
    });

    // Exclusive theme filter: only the canonical effective theme counts
    // (temporaryTheme override, else themePrimary) — never basket membership.
    function themeMatch(stock) {
      if (!stock) return false;
      const effective = stock.themeEffective || stock.temporaryTheme?.theme || stock.themePrimary || null;
      return !!effective && selectedThemes.has(effective);
    }

    function syncThemeChips() {
      document.querySelectorAll('#themeChips .theme-chip').forEach(btn => {
        btn.classList.toggle('active', selectedThemes.has(btn.dataset.theme));
      });
    }

    function renderThemeChips() {
      const box = document.getElementById('themeChips');
      const bar = document.getElementById('themeBar');
      if (!box || !bar) return;
      const have = new Set(allStocks.map(s => s.ticker));
      box.innerHTML = '';
      themes.forEach(t => {
        const n = allStocks.filter(s => (s.themeEffective || s.themePrimary) === t.name).length;
        const radar = (themeRadarList || []).find(x => x.name === t.name);
        const btn = document.createElement('button');
        btn.className = 'toggle-chip theme-chip';
        btn.dataset.theme = t.name;
        btn.title = [t.description || '', radar ? `Breite ${radar.breadthPct ?? '—'}% · Ø5T ${radar.avgRet5Pct ?? '—'}% · ${radar.decision || ''}` : ''].filter(Boolean).join(' · ');
        btn.innerHTML = `${escapeHtml(t.name)}${radar?.state === 'aktiv' ? ' ●' : ''}<span class="cnt">${n}</span>`;
        btn.addEventListener('click', () => {
          clearActivePreset();
          if (selectedThemes.has(t.name)) selectedThemes.delete(t.name); else selectedThemes.add(t.name);
          syncThemeChips();
          renderMarketContext();
          render();
        });
        box.appendChild(btn);
      });
      bar.style.display = themes.length ? '' : 'none';
      syncThemeChips();
    }

    async function loadThemes() {
      try {
        const res = await fetch('./themes.json', { cache: 'no-cache' });
        if (!res.ok) return;
        const json = await res.json();
        themes = Array.isArray(json.themes) ? json.themes : [];
        themeMap = new Map(themes.map(t => [t.name, new Set((t.tickers || []).map(x => String(x).toUpperCase()))]));
        renderThemeChips();
      } catch (e) {
        console.warn('themes.json nicht ladbar', e);
      }
    }


    const nrChipBtn = document.getElementById('noRiskToggle');
    if (nrChipBtn) {
      nrChipBtn.addEventListener('click', () => {
        clearActivePreset();
        onlyNoRisk = !onlyNoRisk;
        syncToggleClasses();
        render();
      });
    }
    const mqNrBtn = document.getElementById('mQuickNoRisk');
    if (mqNrBtn) {
      mqNrBtn.addEventListener('click', () => {
        clearActivePreset();
        onlyNoRisk = !onlyNoRisk;
        syncToggleClasses();
        render();
      });
    }

    const safeBtn = document.getElementById('safeEntryToggle');
    safeBtn.addEventListener('click', () => {
      clearActivePreset();
      onlySafeEntry = !onlySafeEntry;
      safeBtn.classList.toggle('active', onlySafeEntry);
      render();
    });

    const outBtn = document.getElementById('outperformToggle');
    outBtn.addEventListener('click', () => {
      clearActivePreset();
      onlyOutperformers = !onlyOutperformers;
      outBtn.classList.toggle('active', onlyOutperformers);
      render();
    });

    const decisionBtn = document.getElementById('decisionToggle');
    if (decisionBtn) decisionBtn.addEventListener('click', () => {
      clearActivePreset();
      onlyActionableDecision = !onlyActionableDecision;
      syncToggleClasses();
      render();
    });

    const nearBtn = document.getElementById('nearZoneToggle');
    nearBtn.addEventListener('click', () => {
      clearActivePreset();
      onlyNearZone1 = !onlyNearZone1;
      nearBtn.classList.toggle('active', onlyNearZone1);
      render();
    });

    ['searchInput', 'techMin', 'techMax', 'fundaMin', 'fundaMax', 'chanceMin', 'riskMax', 'volMin', 'turnMin'].forEach(id => {
      document.getElementById(id).addEventListener('input', () => {
        clearActivePreset();
        render();
      });
    });

    document.querySelectorAll('th[data-sort]').forEach(th => {
      th.addEventListener('click', () => {
        const key = th.dataset.sort;
        if (sortKey === key) sortAsc = !sortAsc;
        else { sortKey = key; sortAsc = false; }
        render();
      });
    });

    document.getElementById('resetBtn').addEventListener('click', () => {
      resetStateOnly();
      render();
    });

    // PWA Service Worker & Install-Prompt
    let deferredInstallPrompt = null;
    const installBtn = document.getElementById('installAppBtn');

    window.addEventListener('beforeinstallprompt', (e) => {
      e.preventDefault();
      deferredInstallPrompt = e;
      if (installBtn) installBtn.style.display = 'inline-block';
    });

    if (installBtn) {
      installBtn.addEventListener('click', async () => {
        if (!deferredInstallPrompt) return;
        deferredInstallPrompt.prompt();
        await deferredInstallPrompt.userChoice;
        deferredInstallPrompt = null;
        installBtn.style.display = 'none';
      });
    }

    if ('serviceWorker' in navigator) {
      window.addEventListener('load', () => {
        navigator.serviceWorker.register('./sw.js').catch(() => {});
      });
    }


    (function setupMobileQuickbar() {
      const qTop20 = document.getElementById('mQuickTop20');
      const qNear = document.getElementById('mQuickNearKz1');
      const qShort = document.getElementById('mQuickShort');
      const qWatch = document.getElementById('mQuickWatch');
      const qSort = document.getElementById('mQuickSortConv');

      if (qTop20) qTop20.addEventListener('click', () => {
        if (onlyTopConviction) { resetStateOnly(); } else { applyPreset('top_conviction'); return; }
        render();
      });
      if (qNear) qNear.addEventListener('click', () => {
        clearActivePreset();
        onlyNearZone1 = !onlyNearZone1;
        syncToggleClasses();
        render();
      });
      if (qShort) qShort.addEventListener('click', () => {
        clearActivePreset();
        onlyShortCandidates = !onlyShortCandidates;
        syncToggleClasses();
        render();
      });
      if (qWatch) qWatch.addEventListener('click', () => {
        onlyWatchlist = !onlyWatchlist;
        syncToggleClasses();
        render();
      });
      if (qSort) qSort.addEventListener('click', () => {
        if (sortKey === 'conviction_score') sortAsc = !sortAsc;
        else { sortKey = 'conviction_score'; sortAsc = false; }
        render();
      });
    })();

    loadData();
