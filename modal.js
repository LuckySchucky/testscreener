function renderChecklist(s, zones, dir = 'long') {
      const items = evaluateChecklist(s, zones, dir);
      const passed = items.filter(i => i.ok).length;
      document.getElementById('mChecklistTitle').textContent = `Pre-Trade-Checkliste ${dir === 'short' ? '(Short)' : '(Long)'} (${passed}/${items.length} erfüllt)`;
      document.getElementById('mChecklistGrid').innerHTML = items.map(it =>
        `<span class="chk-pill ${it.ok ? 'chk-ok' : 'chk-warn'}">${it.ok ? '✓' : '!'} ${it.label}</span>`
      ).join('');
    }

    function escapeHtml(v) {
      return String(v ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('"', '&quot;').replaceAll("'", '&#39;');
    }

    function safeNewsUrl(raw) {
      try {
        const parsed = new URL(String(raw || ''));
        if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') return '';
        return parsed.href;
      } catch (e) {
        return '';
      }
    }

    function renderNewsSection(s) {
      const upgEl = document.getElementById('mUpgradeTag');
      upgEl.textContent = s.latestUpgrade ? `Analysten-Update: ${s.latestUpgrade}` : 'Kein aktuelles Upgrade/Downgrade';

      const listEl = document.getElementById('mNewsList');
      const items = Array.isArray(s.news) ? s.news : [];
      if (!items.length) {
        listEl.innerHTML = '<div class="news-item"><span style="color:var(--text-muted);">Keine aktuellen Schlagzeilen hinterlegt (wird primär für Fokus-, Social-, Short- und Kaufen-Werte geladen).</span></div>';
        return;
      }

      listEl.innerHTML = items.map(n => {
        const safeTitle = escapeHtml(n.title || '');
        const publisher = escapeHtml(n.publisher || '');
        const date = escapeHtml(n.date || '');
        const meta = [publisher, date].filter(Boolean).join(' · ');
        const safeUrl = safeNewsUrl(n.url);
        const href = escapeHtml(safeUrl);
        const linkPart = href
          ? `<a href="${href}" target="_blank" rel="noopener noreferrer">${safeTitle}</a>`
          : `<strong>${safeTitle}</strong>`;
        return `<div class="news-item">${linkPart}${meta ? `<div class="news-meta">${meta}</div>` : ''}</div>`;
      }).join('');
    }

    function renderTranchePlan(s, zones, dir = 'long') {
      const inp = document.getElementById('budgetInput');
      const riskInp = document.getElementById('riskEurInput');
      inp.value = budgetAmount;
      riskInp.value = maxRiskEur;

      const fxFactor = currencyToEurFactor(s.currency);
      const perTrancheEur = budgetAmount / 3;
      const perTrancheNative = fxFactor > 0 ? (perTrancheEur / fxFactor) : null;
      const fxInfo = fxFactor == null ? ' · Stückzahl nicht berechenbar' : (String(s.currency || '').toUpperCase() === 'USD' ? ` · EUR/USD ${eurUsdRate}` : '');
      const box = s.decisionBox && typeof s.decisionBox === 'object' ? s.decisionBox : null;
      const action = typeof tradeAction === 'function' ? tradeAction(s) : null;

      if (dir === 'short') {
        document.getElementById('mPlannerTitle').textContent = 'Short-Tranchen- & Risiko-Planer';
        const p1 = zones.s1Mid;
        const p2 = (zones.s1Mid && zones.shortStop) ? +((zones.s1Mid + zones.shortStop) / 2).toFixed(2) : p1;
        const p3 = zones.s1High || p1;

        const shortShare = (price) => (fxFactor == null || !(price > 0) || perTrancheNative == null) ? 'Stückzahl nicht berechenbar' : ('~' + (perTrancheNative / price).toFixed(2) + ' Stk.');
        const t1Shares = shortShare(p1);
        const t2Shares = shortShare(p2);
        const t3Shares = shortShare(p3);

        document.getElementById('mTranches').innerHTML = `
          <div class="tranche-card">
            <span>Short-Tranche 1 (1/3 · ${perTrancheEur.toFixed(0)} €)</span>
            <strong>Kurs ~${p1 ?? '—'} ${s.currency}</strong>
            <small>Widerstand Mitte · ${t1Shares}</small>
          </div>
          <div class="tranche-card">
            <span>Short-Tranche 2 (1/3 · ${perTrancheEur.toFixed(0)} €)</span>
            <strong>Kurs ~${p3 ?? '—'} ${s.currency}</strong>
            <small>Widerstand Oberkante · ${t3Shares}</small>
          </div>
          <div class="tranche-card">
            <span>Short-Tranche 3 (1/3 · ${perTrancheEur.toFixed(0)} €)</span>
            <strong>Kurs ~${p2 ?? '—'} ${s.currency}</strong>
            <small>Puffer vor Stopp · ${t2Shares}</small>
          </div>
        `;

        const avgShort = (p1 && p2 && p3) ? ((p1 + p2 + p3) / 3) : p1;
        const riskPsNative = (avgShort && zones.shortStop && zones.shortStop > avgShort) ? (zones.shortStop - avgShort) : null;
        const riskPsEur = (riskPsNative && fxFactor > 0) ? (riskPsNative * fxFactor) : null;
        const stopDistPct = riskPsNative ? ((riskPsNative / avgShort) * 100).toFixed(1) : null;
        const riskShares = riskPsEur > 0 ? (maxRiskEur / riskPsEur).toFixed(2) : 'Stückzahl nicht berechenbar';
        const riskCapEur = (riskPsEur > 0 && avgShort) ? (Number(riskShares) * avgShort * fxFactor).toFixed(0) : null;

        document.getElementById('mPlannerSummary').textContent =
          `Ø Short-Kurs: ${avgShort ? avgShort.toFixed(2) + ' ' + s.currency : '—'} · Stopp: ${zones.shortStop ?? '—'} ${s.currency}${stopDistPct ? ` (+${stopDistPct}%)` : ''} · Risiko-Limit (${maxRiskEur} €): max. ~${riskShares} Stk.${riskCapEur ? ` (~${riskCapEur} € Gegenwert)` : ''} · Hebel: max. ${zones.maxLev}x${fxInfo}`;
        return;
      }

      document.getElementById('mPlannerTitle').textContent = 'Long-Tranchen- & Risiko-Planer';
      if (!box) {
        document.getElementById('mTranches').innerHTML = '<div class="tranche-card"><span>Legacy, kein Plan</span><strong>Keine Entscheidungsbox</strong><small>Tranchen aus alten Kaufzonen werden nicht mehr gerechnet.</small></div>';
        document.getElementById('mPlannerSummary').textContent = 'Legacy, kein Plan';
        return;
      }
      const zoneLow = Number(box.entryZoneLow);
      const zoneHigh = Number(box.entryZoneHigh);
      const p1 = Number.isFinite(zoneLow) ? zoneLow : null;
      const p3 = Number.isFinite(zoneHigh) ? zoneHigh : p1;
      const p2 = (p1 != null && p3 != null) ? +(((p1 + p3) / 2).toFixed(2)) : p1;
      const boxStop = Number(box.stop);

      const shareText = (price) => (fxFactor == null || !(price > 0) || perTrancheNative == null) ? 'Stückzahl nicht berechenbar' : ('~' + (perTrancheNative / price).toFixed(2) + ' Stk.');
      const t1Shares = shareText(p1);
      const t2Shares = shareText(p2);
      const t3Shares = shareText(p3);

      document.getElementById('mTranches').innerHTML = `
        <div class="tranche-card">
          <span>Tranche 1 (1/3 · ${perTrancheEur.toFixed(0)} €)</span>
          <strong>Kurs ~${p1 ?? '—'} ${s.currency}</strong>
            <small>Einstieg Unterkante · ${t1Shares}</small>
        </div>
        <div class="tranche-card">
          <span>Tranche 2 (1/3 · ${perTrancheEur.toFixed(0)} €)</span>
          <strong>Kurs ~${p2 ?? '—'} ${s.currency}</strong>
            <small>Einstieg Mitte · ${t2Shares}</small>
        </div>
        <div class="tranche-card">
          <span>Tranche 3 (1/3 · ${perTrancheEur.toFixed(0)} €)</span>
          <strong>Kurs ~${p3 ?? '—'} ${s.currency}</strong>
            <small>Einstieg Oberkante · ${t3Shares}</small>
        </div>
      `;

      const avgEntry = (p1 && p2 && p3) ? ((p1 + p2 + p3) / 3) : p1;
      const riskPerShareNative = (avgEntry && boxStop && avgEntry > boxStop) ? (avgEntry - boxStop) : null;
      const riskPerShareEur = (riskPerShareNative && fxFactor > 0) ? (riskPerShareNative * fxFactor) : null;
      const stopDistPct = (avgEntry && boxStop && avgEntry > boxStop) ? (((avgEntry - boxStop) / avgEntry) * 100).toFixed(1) : null;
      const riskShares = riskPerShareEur > 0 ? (maxRiskEur / riskPerShareEur).toFixed(2) : 'Stückzahl nicht berechenbar';
      const riskCapCapitalEur = (riskPerShareEur > 0 && avgEntry && fxFactor > 0) ? (Number(riskShares) * avgEntry * fxFactor).toFixed(0) : null;

      document.getElementById('mPlannerSummary').textContent =
        `${action ? action.label + ' · ' : ''}Ø Einstieg: ${avgEntry ? avgEntry.toFixed(2) + ' ' + s.currency : '—'} · Stopp: ${Number.isFinite(boxStop) ? boxStop : '—'} ${s.currency}${stopDistPct ? ` (-${stopDistPct}%)` : ''} · Risiko-Limit (${maxRiskEur} €): max. ${riskShares}${riskCapCapitalEur ? ` (~${riskCapCapitalEur} € Einsatz)` : ''} · Hebel: max. ${zones.maxLev}x${fxInfo}`;
    }

    // --- Investment-These, Conviction-Score & Score-Aufschlüsselung ---
    function escapeThesisText(v) {
      return String(v ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;');
    }

    function buildFallbackThesis(s) {
      const out = [];
      const tech = getTechScore(s);
      const funda = getFundaScore(s);
      if (s.isShortCandidate) {
        out.push(`${s.shortSetup || 'Short-Setup'}: Abwärtstrend / Widerstand im Blick`);
        if (funda < 55) out.push(`Schwächere Fundamentaldaten (Funda ${funda})`);
      } else {
        if (tech >= 75) out.push(`Starker technischer Trend (Tech ${tech})`);
        else if (s.status === 'Gesunder Rücksetzer') out.push('Gesunder Rücksetzer im Aufwärtstrend');
        if (funda >= 75) out.push(`Überdurchschnittliche Fundamentaldaten (Funda ${funda})`);
        else if (funda >= 60) out.push(`Solide Fundamentalqualität (Funda ${funda})`);
      }
      if (s.catalystTopic) out.push(`Thema / Narrativ: ${s.catalystTopic}`);
      if (s.latestUpgrade) out.push(`Analysten-Update: ${s.latestUpgrade}`);
      if (s.stocktwitsTrending) out.push(`Steigende Aufmerksamkeit auf Stocktwits${s.stocktwitsRank ? ' (#' + s.stocktwitsRank + ')' : ''}`);
      else if (s.wsbTrend) out.push('Erhöhte Aktivität im Reddit / WSB-Umfeld');
      if (typeof s.daysToEarnings === 'number' && s.daysToEarnings <= 7) {
        out.push(`Hinweis: Earnings in ${s.daysToEarnings} Tag(en) prüfen`);
      } else if (s.cashBurn) {
        out.push('Hinweis: Cash-Burn / negativen Free Cashflow prüfen');
      }
      return out.slice(0, 5);
    }

    function renderInvestmentThesis(s) {
      const box = document.getElementById('mThesisBox');
      if (!box) return;
      const lines = (Array.isArray(s.investment_thesis) && s.investment_thesis.length)
        ? s.investment_thesis
        : buildFallbackThesis(s);

      if (!lines.length) {
        box.innerHTML = `<div class="thesis-title">Investment-These</div><div style="font-size:12.5px;color:var(--text-muted);">Keine ausgeprägten Sonderfaktoren – Setup regulär über Scores, Chart und Zonen prüfen.</div>`;
        return;
      }

      box.innerHTML = `
        <div class="thesis-title">Investment-These</div>
        <ul class="thesis-list">
          ${lines.map(line => `<li>${escapeThesisText(line)}</li>`).join('')}
        </ul>
      `;
    }

    function getConvictionScore(s) {
      if (s && s.conviction_score != null && Number.isFinite(Number(s.conviction_score))) {
        return Math.max(0, Math.min(100, Math.round(Number(s.conviction_score))));
      }
      const bd = getScoreBreakdown(s);
      const raw = 0.35 * getTechScore(s) + 0.30 * getFundaScore(s) + 0.20 * bd.catalyst + 0.15 * bd.sentiment;
      return Math.max(0, Math.min(100, Math.round(raw)));
    }

    function getScoreBreakdown(s) {
      if (s && s.score_breakdown && typeof s.score_breakdown === 'object') {
        return {
          trend: Number(s.score_breakdown.trend ?? 0),
          quality: Number(s.score_breakdown.quality ?? 0),
          momentum: Number(s.score_breakdown.momentum ?? 0),
          catalyst: Number(s.score_breakdown.catalyst ?? 0),
          sentiment: Number(s.score_breakdown.sentiment ?? 0),
        };
      }
      // Fallback für ältere data.json ohne score_breakdown
      const price = Number(s?.price || 0);
      const sma50 = Number(s?.sma50 || price);
      const sma200 = Number(s?.sma200 || sma50);
      let trend = 15;
      if (price > sma50) trend += 28;
      if (price > sma200) trend += 28;
      if (sma50 > sma200) trend += 12;
      if (s?.sma50Rising !== false) trend += 9;
      if ((s?.distHighPct ?? -20) >= -10) trend += 8;

      const quality = getFundaScore(s);

      let momentum = 25;
      const rs = Number(s?.rs3m ?? 0);
      if (rs > 0) momentum += Math.min(30, Math.round(rs * 1.5));
      else if (rs < -10) momentum -= 12;
      const rsi = Number(s?.rsi ?? 50);
      if (rsi >= 48 && rsi <= 68) momentum += 14;
      const ud = Number(s?.upDownVolRatio ?? 1);
      if (ud >= 1.3) momentum += 12;
      else if (ud >= 1.1) momentum += 6;

      let catalyst = 20;
      if (s?.anomalyLevel === 'Alarm') catalyst += 35;
      else if (s?.anomalyLevel === 'Anomalie') catalyst += 24;
      else if (s?.anomalyLevel === 'Früh') catalyst += 15;
      if (s?.buildupLevel === 'Aufgeladen') catalyst += 22;
      else if (s?.buildupLevel === 'Aufbau') catalyst += 12;
      if (s?.newsCatalyst) catalyst += 18;
      if (s?.latestUpgrade) catalyst += 10;

      let sentiment = 40;
      if (s?.stocktwitsTrending) sentiment += (s.stocktwitsRank && s.stocktwitsRank <= 5) ? 32 : 20;
      if (s?.wsbTrend) sentiment += 16;
      const rec = String(s?.analystRec || '').toUpperCase();
      if (rec === 'STRONG_BUY' || rec === 'BUY') sentiment += 14;

      const clamp = v => Math.max(0, Math.min(100, Math.round(v)));
      return {
        trend: clamp(trend),
        quality: clamp(quality),
        momentum: clamp(momentum),
        catalyst: clamp(catalyst),
        sentiment: clamp(sentiment),
      };
    }

    function bdColor(val) {
      if (val >= 75) return '#10b981';
      if (val >= 50) return '#06b6d4';
      if (val >= 35) return '#f59e0b';
      return '#ef4444';
    }

    function renderScoreBreakdown(s) {
      const box = document.getElementById('mBreakdownBox');
      if (!box) return;
      const bd = getScoreBreakdown(s);
      const convVal = getConvictionScore(s);
      const items = [
        ['Trend', bd.trend],
        ['Qualität', bd.quality],
        ['Momentum', bd.momentum],
        ['Catalyst', bd.catalyst],
        ['Sentiment', bd.sentiment],
      ];
      const evLabels = Array.isArray(s.catalyst_event_labels) ? s.catalyst_event_labels : [];
      const baseReasons = Array.isArray(s.score_reasons) ? s.score_reasons : [];
      const reasons = [...baseReasons];
      evLabels.forEach(lbl => {
        const tag = `Event: ${lbl}`;
        if (!reasons.includes(tag)) reasons.push(tag);
      });
      const totalVal = Number.isFinite(Number(s.total_score))
        ? Number(s.total_score).toFixed(1).replace('.', ',')
        : (getTechScore(s) * 0.6 + getFundaScore(s) * 0.4).toFixed(1).replace('.', ',');

      const shortConvNote = (modalDirection === 'short' || s.isShortCandidate)
        ? `<div style="font-size:11px;color:var(--text-muted);margin-bottom:8px;">Hinweis: Conviction (${convVal}/100) misst primär Long-Stärke (Trend, Qualität, Momentum, Catalyst, Sentiment) – bei Short-Setups sind niedrige Trend-/Qualitätswerte erwünscht.</div>`
        : '';

      box.innerHTML = `
        <div class="breakdown-head">
          <span class="breakdown-title">Score-Aufschlüsselung · Warum dieser Rang?</span>
          <span style="font-size:12px;color:var(--text-secondary);">
            <span class="upgrade-tag" style="margin-right:8px;font-weight:700;">Conviction ${convVal}/100</span>
            Gesamt-Score: <strong style="color:var(--text-primary);">${totalVal}</strong>
          </span>
        </div>
        ${shortConvNote}
        <div class="breakdown-grid">
          ${items.map(([label, val]) => `
            <div class="bd-item">
              <div class="bd-top"><span>${label}</span><strong>${val}</strong></div>
              <div class="bd-bar"><div class="bd-fill" style="width:${val}%;background:${bdColor(val)};"></div></div>
            </div>
          `).join('')}
        </div>
        ${reasons.length ? `<div class="breakdown-reasons">${reasons.map(r => `<span class="bd-reason-chip">${String(r).replaceAll('<', '&lt;').replaceAll('>', '&gt;')}</span>`).join('')}</div>` : ''}
      `;
    }

    function decisionFmt(v, suffix = '') {
      if (v == null || v === '') return '—';
      const n = Number(v);
      return Number.isFinite(n) ? `${n.toLocaleString('de-DE', { maximumFractionDigits: 2 })}${suffix}` : escapeHtml(v);
    }

    function zoneText(z, currency) {
      if (!z || typeof z !== 'object') return '—';
      const bits = [`${decisionFmt(z.low)}–${decisionFmt(z.high)} ${currency || ''}`.trim()];
      if (z.source) bits.push(escapeHtml(z.source));
      if (z.touches != null) bits.push(`${z.touches} Berührung(en)`);
      if (z.distPct != null) bits.push(`${decisionFmt(z.distPct, ' %')} Abstand`);
      if (z.widthAtr != null) bits.push(`${decisionFmt(z.widthAtr, ' ATR')} breit`);
      if (z.sourceRank != null) bits.push(`Priorität ${z.sourceRank}`);
      if (z.widthOk === false) bits.push('zu breit – nur Kontext');
      return bits.join(' · ');
    }

    function renderDecisionBox(s) {
      const boxEl = document.getElementById('mDecisionBox');
      if (!boxEl) return;
      const box = s.decisionBox && typeof s.decisionBox === 'object' ? s.decisionBox : null;
      if (!box) {
        boxEl.innerHTML = '<div class="decision-head"><span>Kein Trade</span><strong>Legacy, kein Plan</strong></div><div class="decision-note">Ohne decisionBox gibt es keinen Plan. Scores und alte Zonen sind nur Beobachtung.</div>';
        return;
      }
      const cur = s.currency || '';
      const entry = box.entryZoneLow != null && box.entryZoneHigh != null && Number(box.entryZoneLow) !== Number(box.entryZoneHigh)
        ? `${decisionFmt(box.entryZoneLow)}–${decisionFmt(box.entryZoneHigh)} ${cur}`
        : `${decisionFmt(box.entryZoneLow)} ${cur}`;
      const targets = Array.isArray(box.targets) ? box.targets : [];
      const targetText = targets.length
        ? targets.map((t, i) => `Ziel ${i + 1}: ${escapeHtml(t.label || 'Struktur')} ${decisionFmt(t.price)} ${cur}${t.kind && t.kind !== 'structure' ? ' (nur Kontext)' : ''}${t.aboveAnalystHigh ? ' (Struktur über Analysten-Hoch)' : ''}`).join('<br>')
        : 'Kein Struktur-Ziel – Analystenziele sind nur Kontext';
      const catalyst = box.catalyst && typeof box.catalyst === 'object' ? box.catalyst : {};
      const catalystText = catalyst.strength && catalyst.strength !== 'none'
        ? `${catalyst.strength} · ${catalyst.category || ''} · ${catalyst.direction || ''}${catalyst.source ? ' · ' + catalyst.source : ''}${catalyst.date ? ' · ' + catalyst.date : ''}${catalyst.expired ? ' · abgelaufen' : ''}`
        : 'Kein harter Katalysator erkannt';
      const ema = s.emaLevels && typeof s.emaLevels === 'object' ? s.emaLevels : {};
      const emaText = ['ema20', 'ema50', 'ema100', 'ema200'].map(k => {
        const item = ema[k] && typeof ema[k] === 'object' ? ema[k] : { value: ema[k] };
        return `${k.toUpperCase()} ${decisionFmt(item.value)}${item.proxy ? ' (' + item.proxy + '-Proxy)' : ''}`;
      }).join(' · ');
      const clusters = (s.emaClusters || []).map(c => `${c.label || c.type || 'Cluster'} ${decisionFmt(c.low)}–${decisionFmt(c.high)}`).join(' · ');
      const weekly = s.weeklyBottom && typeof s.weeklyBottom === 'object' ? s.weeklyBottom : {};
      const longTermMarks = Array.isArray(s.longTermMarks) ? s.longTermMarks : [];
      const longTermText = longTermMarks.map(m => `${m.source || m.type || 'Marke'} ${decisionFmt(m.price)}${m.distPct != null ? ' (' + decisionFmt(m.distPct, ' %') + ')' : ''}`).join(' · ');
      const base = s.baseBreakout && typeof s.baseBreakout === 'object' ? s.baseBreakout : {};
      const dataDate = box.dataAsOf || s.lastBarDate || '';
      let dataAge = '';
      const parsedDate = dataDate ? new Date(dataDate) : null;
      if (parsedDate && !Number.isNaN(parsedDate.getTime())) {
        const days = Math.max(0, Math.floor((Date.now() - parsedDate.getTime()) / 86400000));
        dataAge = ` · Alter ${days} Tag(e)`;
      }
      const actionNow = typeof tradeAction === 'function' ? tradeAction(s) : { label: box.tradeActionLabel || 'Warten', green: false };
      const rows = [
        ['Aktion', actionNow.label],
        ['Entscheidung', box.decision || 'Beobachten'],
        ['Setup-Zustand', box.setupLabel || s.setupStateLabel || box.setupState || '—'],
        ['Bestätigung', box.confirmation || '—'],
        ['Einstieg / Trigger-Zone', entry],
        ['Trigger-Bedingung', box.trigger || box.conversionCondition || '—'],
        ['Umwandlung Watch → Setup', box.conversionCondition || '—'],
        ['Invalidierung', `${decisionFmt(box.invalidation)} ${cur}`],
        ['Stopp', `${decisionFmt(box.stop)} ${cur} · ${decisionFmt(box.stopDistAtr, ' ATR')} · ${decisionFmt(box.stopDistPct, ' %')}`],
        ['Ziel-Leiter', targetText],
        ['CRV Ziel 1 / 2', `1:${decisionFmt(box.crvTarget1)} / 1:${decisionFmt(box.crvTarget2)}${box.crvTarget1Raw != null && box.crvTarget1Raw !== box.crvTarget1 ? ` (roh Ziel 1: 1:${decisionFmt(box.crvTarget1Raw)}, Anzeige gedeckelt)` : ''}`],
        ['Risiko / Horizont', `max. ${decisionFmt(box.riskPctDepot, ' %')} Depot · ≈ ${box.sharesPer100Risk ?? (box.sharesBlockReason || '—')} Stück je 100 ${cur} Risiko · ${box.horizon || 'Swing'}`],
        ['Nahe Hürde', zoneText(s.nearBreakoutZone, cur)],
        ['Nahe Unterstützung', zoneText(s.nearSupportZone, cur)],
        ['EMA / Cluster', `${emaText}${clusters ? ' · ' + clusters : ''}`],
        ['Wochenboden', weekly.higherLows != null ? `${weekly.confirmed ? 'bestätigt' : (weekly.higherLows ? 'höhere Tiefs, Trigger offen' : 'keine höheren Tiefs')}${weekly.intermediateHigh ? ' · Zwischenhoch ' + decisionFmt(weekly.intermediateHigh) : ''}${weekly.trigger ? ' · ' + weekly.trigger : ''}` : '—'],
        ['Langfrist-Marken', `${s.longTermRegime || '—'}${longTermText ? ' · ' + longTermText : ''}${s.longTermNote ? ' · ' + s.longTermNote : ''}`],
        ['Basis / Ausbruch', base.state ? `${base.state}${base.baseLow ? ' · Basis ' + decisionFmt(base.baseLow) + '–' + decisionFmt(base.baseHigh) : ''}${base.rangePct != null ? ' · Spanne ' + decisionFmt(base.rangePct, ' %') : ''}${base.volumeBuildRatio != null ? ' · Volumenaufbau ' + decisionFmt(base.volumeBuildRatio, 'x') : ''}` : '—'],
        ['Katalysator', catalystText],
        ['Themen', (s.themeEffective || s.themePrimary || '—') + (((box.themes || s.themes || []).length > 1) ? ' (alle: ' + (box.themes || s.themes || []).join(', ') + ')' : '')],
        ['Temporäres Thema', s.temporaryTheme ? `${s.temporaryTheme.theme || 'Gruppenlauf'} · Breite ${decisionFmt(s.temporaryTheme.breadthPct, ' %')} · Leader ${s.temporaryTheme.leader || '—'} · eigene Bewegung ${decisionFmt(s.groupMovePct, ' %')}` : '—'],
        ['Regime', box.regime || '—'],
        ['Datenstand / Qualität', `${dataDate || '—'}${dataAge} · Vollständigkeit ${s.dataQuality ?? '—'} % · letzte Kerze ${s.lastBarDate || '—'} · Historie ${box.historyBars ?? s.historyBars ?? '—'} Kerzen${box.shortHistory || s.shortHistory ? ' · kurze Historie' : ''}${box.calendarFallback || s.calendarFallback ? ' · Kalender-Fallback, Markt gilt nicht als offen' : ''}`],
        ['Fehlende Fundamentaldaten', (s.missingFundamentals || []).join(', ') || 'keine gemeldet'],
        ['Alert-Status', s.alerted ? `alertiert (${(s.alertCategories || []).join(', ')})` : (s.alertBlockReason || 'nicht alertiert')],
      ];
      const blockers = box.blockers || s.setupBlockers || [];
      const warnings = box.warnings || s.setupWarnings || [];
      boxEl.innerHTML = `
        <div class="decision-head"><span>Entscheidungsbox</span><strong class="${actionNow.green ? 'bt-pos' : (box.setupState === 'extended' || box.setupState === 'fehlausbruch' ? 'bt-neg' : '')}">${escapeHtml(actionNow.label)}</strong></div>
        <div class="decision-grid">${rows.map(([k, v]) => `<div class="decision-item"><span>${escapeHtml(k)}</span><strong>${k === 'Ziel-Leiter' ? v : escapeHtml(v)}</strong></div>`).join('')}</div>
        ${blockers.length ? `<div class="decision-blockers"><strong>Blocker:</strong> ${blockers.map(escapeHtml).join(' · ')}</div>` : ''}
        ${warnings.length ? `<div class="decision-warnings"><strong>Warnungen:</strong> ${warnings.map(escapeHtml).join(' · ')}</div>` : ''}
        ${catalyst.reason ? `<div class="decision-note">Katalysator-Einordnung: ${escapeHtml(catalyst.reason)}</div>` : ''}
        <div class="decision-note">${escapeHtml(box.note || 'Paper-/Beobachtungslogik, kein bewiesener Edge und kein Anlagerat.')}</div>`;
    }

    function renderModalContent() {
      const s = currentModalStock;
      if (!s) return;
      const tech = getTechScore(s);
      const funda = getFundaScore(s);
      const zones = computeFallbackZones(s);
      const box = s.decisionBox && typeof s.decisionBox === 'object' ? s.decisionBox : null;

      document.getElementById('modeLongBtn').className = 'mode-btn' + (modalDirection === 'long' ? ' active-long' : '');
      document.getElementById('modeShortBtn').className = 'mode-btn' + (modalDirection === 'short' ? ' active-short' : '');

      const verdict = getScoreVerdict(s, tech, funda, zones, modalDirection);
      const verdictEl = document.getElementById('mVerdict');
      const modalAction = typeof tradeAction === 'function' ? tradeAction(s) : null;
      if (modalAction) {
        verdictEl.className = 'verdict-banner' + (modalAction.green ? '' : (modalAction.action === 'kein Trade' ? ' danger' : ' warn'));
        verdictEl.textContent = `${modalAction.label} · ${s.decisionBox?.decision || modalAction.label} · ${s.decisionBox?.setupLabel || s.setupStateLabel || ''} · Bestätigung: ${s.decisionBox?.confirmation || '—'}`;
      } else {
        verdictEl.className = 'verdict-banner danger';
        verdictEl.textContent = 'Kein Trade · Legacy, kein Plan';
      }
      renderDecisionBox(s);
      renderInvestmentThesis(s);
      renderScoreBreakdown(s);

      if (modalDirection === 'short') {
        document.getElementById('mZones').innerHTML = `
          <div class="zone-card stop1">
            <span>Short-Zone 1 · Einstieg</span>
            <strong>${zones.s1Text} ${s.currency}</strong>
            <small>Widerstand SMA 20 / SMA 50</small>
          </div>
          <div class="zone-card sell1">
            <span>Cover-Zielzone · Support</span>
            <strong>${zones.shortTargetText} ${s.currency}</strong>
            <small>Bereich 60T / 52W Tief</small>
          </div>
          <div class="zone-card buy2">
            <span>Short-Stopp · Invalidierung</span>
            <strong>${zones.shortStop ?? '—'} ${s.currency}</strong>
            <small>1,5× ATR über Widerstand</small>
          </div>
          <div class="zone-card buy1">
            <span>Short-CRV · Hebel</span>
            <strong>${zones.shortRrRatio > 0 ? '1:' + zones.shortRrRatio : '—'}</strong>
            <small>Max. ${zones.maxLev}x · Up/Dn-Vol ${s.upDownVolRatio}x</small>
          </div>
        `;
        document.getElementById('mChartLegend').innerHTML = `
          <span><i class="legend-dot" style="background:#10b981;"></i>Kurs (60T)</span>
          <span><i class="legend-dot" style="background:#38bdf8;"></i>SMA 50</span>
          <span><i class="legend-dot" style="background:#f59e0b;"></i>SMA 200</span>
          <span><i class="legend-dot" style="background:#ef4444;"></i>Short-Zone &amp; Stopp</span>
          <span><i class="legend-dot" style="background:#ef4444;opacity:.6;"></i>Widerstandszone</span>
          <span><i class="legend-dot" style="background:#38bdf8;opacity:.6;"></i>Unterstützungszone</span>
          <span><i class="legend-dot" style="background:#94a3b8;"></i>Volumen &amp; 20T-Schnitt (heller = ≥ 1,5x)</span>
          <span><i class="legend-dot" style="background:#a78bfa;"></i>RSI (14) unten</span>
        `;
      } else {
        const upsideStr = s.upsidePct != null ? ` (${s.upsidePct > 0 ? '+' : ''}${s.upsidePct}% Potenzial)` : '';
        const targetStr = s.targetMean != null ? `Analystenziel Ø ${s.targetMean} ${s.currency}${upsideStr}` : 'Orientiert an 52W-Hoch';

        document.getElementById('mZones').innerHTML = `
          <div class="zone-card buy1">
            <span>Kaufzone 1 · Pullback</span>
            <strong>${zones.b1Text} ${s.currency}</strong>
            <small>Bereich SMA 20 / SMA 50</small>
          </div>
          <div class="zone-card buy2">
            <span>Kaufzone 2 · Support</span>
            <strong>${zones.b2Text} ${s.currency}</strong>
            <small>Tiefe Unterstützung / SMA 200</small>
          </div>
          <div class="zone-card sell1">
            <span>Ziel- / Gewinnzone</span>
            <strong>${zones.sellText} ${s.currency}</strong>
            <small>${targetStr}</small>
          </div>
          <div class="zone-card stop1">
            <span>${box && box.direction !== 'short' ? 'Stopp · Entscheidungsbox' : 'Legacy, kein Plan'}</span>
            <strong>${box && box.direction !== 'short' && box.stop != null ? box.stop : '—'} ${s.currency}</strong>
            <small>${box && box.direction !== 'short' ? `Invalidierung ${box.invalidation ?? '—'} · CRV Ziel 1 ${box.crvTarget1 != null ? '1:' + box.crvTarget1 : '—'}` : 'Alter ATR-Stopp wird nicht mehr als Plan gezeigt.'}</small>
          </div>
        `;
        document.getElementById('mChartLegend').innerHTML = `
          <span><i class="legend-dot" style="background:#10b981;"></i>Kurs (60T)</span>
          <span><i class="legend-dot" style="background:#38bdf8;"></i>SMA 50</span>
          <span><i class="legend-dot" style="background:#f59e0b;"></i>SMA 200</span>
          <span><i class="legend-dot" style="background:#ef4444;"></i>Long-Stopp</span>
          <span><i class="legend-dot" style="background:#34d399;"></i>Ziel 1 / 2</span>
          <span><i class="legend-dot" style="background:#ef4444;opacity:.6;"></i>Widerstandszone</span>
          <span><i class="legend-dot" style="background:#38bdf8;opacity:.6;"></i>Unterstützungszone</span>
          <span><i class="legend-dot" style="background:#94a3b8;"></i>Volumen &amp; 20T-Schnitt (heller = ≥ 1,5x)</span>
          <span><i class="legend-dot" style="background:#a78bfa;"></i>RSI (14) unten</span>
        `;
      }

      const earnInfo = s.daysToEarnings != null
        ? ` · Earnings: ${s.earningsDate || ''} (${s.daysToEarnings}T)`
        : '';
      document.getElementById('mTitle').textContent = `${s.name} (${s.ticker})`;
      document.getElementById('mSub').textContent = `${s.strategy} · ${s.industry} · ${s.country} · Analysten-Votum: ${s.analystRec}${earnInfo}`;

      document.getElementById('mMetrics').innerHTML = `
        <div class="metric-item"><span>Aktueller Kurs</span><strong>${s.price ?? '—'} ${s.currency}</strong></div>
        <div class="metric-item"><span>Tech (Timing) / Funda (Qualität)</span><strong>${tech} / ${funda}</strong></div>
        <div class="metric-item"><span>Score-Herkunft (Anzeige = kalibriert)</span><strong>${escapeHtml(typeof scoreOriginText === 'function' ? scoreOriginText(s) : 'Rohwert nicht im Datenstand')}</strong></div>
        <div class="metric-item"><span>Struktur-Ziel 1 / 2</span><strong>${s.t1 != null ? s.t1 + ' (+' + s.t1Pct + '%)' + (s.t2 != null ? ' / ' + s.t2 + ' (+' + s.t2Pct + '%)' : '') : 'kein Struktur-Ziel 1'}</strong></div>
        <div class="metric-item"><span>Basis der Ziele</span><strong>${escapeHtml(s.t1Basis || '—')}${s.t2Basis ? ' / ' + escapeHtml(s.t2Basis) : ''}</strong></div>
        <div class="metric-item"><span>Setup / Entscheidung</span><strong>${escapeHtml(s.setupStateLabel || '—')} · ${escapeHtml(s.decisionBox?.decision || '—')}</strong></div>
        <div class="metric-item"><span>Datenqualität / Historie</span><strong>Vollständigkeit ${s.dataQuality ?? '—'} % · letzte Kerze ${s.lastBarDate || '—'} · ${s.historyBars ?? '—'} Kerzen${s.shortHistory ? ' · kurz' : ''}</strong></div>
        <div class="metric-item"><span>Seltenheit (Gesamtscore)</span><strong>Top ${s.rarityTop ?? '—'} %</strong></div>
        <div class="metric-item"><span>Analystenziel Ø (Spanne)</span><strong>${s.targetMean != null ? s.targetMean + ' (' + (s.targetLow ?? '—') + '–' + (s.targetHigh ?? '—') + ')' : '—'}</strong></div>
        <div class="metric-item"><span>ATR (14) / Volatilität %</span><strong>${zones.atrVal ?? '—'} / ${zones.atrPct ?? '—'}%</strong></div>
        <div class="metric-item"><span>52W Hoch / Abstand</span><strong>${s.high52w} (${s.distHighPct != null ? s.distHighPct + '%' : '—'})</strong></div>
        <div class="metric-item"><span>SMA 50 / SMA 200</span><strong>${s.sma50} / ${s.sma200}</strong></div>
        <div class="metric-item"><span>RSI (14) / Ø Volumen</span><strong>${s.rsi ?? '—'} / ${formatVol(s.avgVolume)}</strong></div>
        <div class="metric-item"><span>Liquidität</span><strong>${escapeHtml(typeof liquidityWarning === 'function' ? (liquidityWarning(s) || 'Mindestvolumen und Mindestumsatz erfüllt') : 'Liquiditätsprüfung fehlt')}</strong></div>
        <div class="metric-item"><span>Forward KGV / Umsatz %</span><strong>${s.forwardPE} / ${s.revGrowth != null ? s.revGrowth + '%' : '—'}</strong></div>
        <div class="metric-item"><span>Gewinnmarge / ROE</span><strong>${s.profitMargin != null ? s.profitMargin + '%' : '—'} / ${s.roe != null ? s.roe + '%' : '—'}</strong></div>
        <div class="metric-item"><span>Widerstand (W) / Unterstützung (U)</span><strong>${srText(s)}</strong></div>
        <div class="metric-item"><span>Piotroski F-Score (SEC, US)</span><strong>${pioText(s)}</strong></div>
        <div class="metric-item"><span>Abstand Allzeithoch / Max-Drawdown 10 J.</span><strong>${s.athDistPct != null ? s.athDistPct + '%' : '—'} / ${s.maxDD10y != null ? s.maxDD10y + '%' : '—'}</strong></div>
        <div class="metric-item"><span>Rendite p. a. (10 J.)</span><strong>${s.cagr10y != null ? s.cagr10y + '%' : '—'}</strong></div>
      `;

      renderChecklist(s, zones, modalDirection);
      renderNewsSection(s);
      renderTranchePlan(s, zones, modalDirection);
      drawEnhancedChart(s, zones, modalDirection);
    }

    function openModal(s) {
      if (!s) return;
      currentModalStock = s;
      modalDirection = (onlyShortCandidates || (s.isShortCandidate && s.rating !== 'kaufen')) ? 'short' : 'long';
      document.getElementById('tickerNoteInput').value = notesMap[s.ticker] || '';
      document.getElementById('modalBackdrop').classList.add('open');
      renderModalContent();
      markActiveRow(true);
    }

function markActiveRow(scroll) {
      const tb = document.getElementById('tableBody');
      if (!tb) return;
      tb.querySelectorAll('tr.row-active').forEach(r => r.classList.remove('row-active'));
      const open = document.getElementById('modalBackdrop').classList.contains('open');
      if (!open || !currentModalStock) return;
      const idx = currentFilteredStocks.findIndex(x => x.ticker === currentModalStock.ticker);
      if (idx < 0) return;
      const tr = tb.querySelector(`tr[data-idx="${idx}"]`);
      if (tr) {
        tr.classList.add('row-active');
        if (scroll) tr.scrollIntoView({ block: 'nearest' });
      }
    }

    function stepModal(delta) {
      if (!currentModalStock) return;
      const idx = currentFilteredStocks.findIndex(x => x.ticker === currentModalStock.ticker);
      const next = currentFilteredStocks[idx + delta];
      if (idx >= 0 && next) openModal(next);
    }

    document.getElementById('modalPrev').addEventListener('click', () => stepModal(-1));
    document.getElementById('modalNext').addEventListener('click', () => stepModal(1));
    document.addEventListener('keydown', (e) => {
      const mb = document.getElementById('modalBackdrop');
      if (!mb.classList.contains('open') || e.ctrlKey || e.metaKey || e.altKey) return;
      const tag = (e.target && e.target.tagName) || '';
      if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return;
      if (e.key === 'ArrowRight' || e.key === 'j') { stepModal(1); e.preventDefault(); }
      else if (e.key === 'ArrowLeft' || e.key === 'k') { stepModal(-1); e.preventDefault(); }
    });

    (function watchDetailPanel() {
      const mb = document.getElementById('modalBackdrop');
      new MutationObserver(() => {
        const open = mb.classList.contains('open');
        document.body.classList.toggle('detail-open', open);
        markActiveRow(false);
        fitTable();
        if (open && chartState) drawEnhancedChart(chartState.s, chartState.zones, chartState.dir, null);
      }).observe(mb, { attributes: true, attributeFilter: ['class'] });
    })();

    document.getElementById('modeLongBtn').addEventListener('click', () => {
      modalDirection = 'long';
      renderModalContent();
    });

    document.getElementById('modeShortBtn').addEventListener('click', () => {
      modalDirection = 'short';
      renderModalContent();
    });

    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') {
        document.getElementById('modalBackdrop').classList.remove('open');
        document.getElementById('guideBackdrop').classList.remove('open');
      }
    });

    document.getElementById('budgetInput').addEventListener('input', (e) => {
      const val = Number(e.target.value);
      if (Number.isFinite(val) && val > 0) {
        budgetAmount = val;
        try { localStorage.setItem(STORAGE_BUDGET, String(budgetAmount)); } catch {}
        if (currentModalStock) {
          renderTranchePlan(currentModalStock, computeFallbackZones(currentModalStock), modalDirection);
        }
      }
    });

    document.getElementById('riskEurInput').addEventListener('input', (e) => {
      const val = Number(e.target.value);
      if (Number.isFinite(val) && val > 0) {
        maxRiskEur = val;
        try { localStorage.setItem(STORAGE_RISK_EUR, String(maxRiskEur)); } catch {}
        if (currentModalStock) {
          renderTranchePlan(currentModalStock, computeFallbackZones(currentModalStock), modalDirection);
        }
      }
    });

    document.getElementById('tickerNoteInput').addEventListener('input', (e) => {
      if (!currentModalStock) return;
      notesMap[currentModalStock.ticker] = e.target.value;
      saveNotes();
    });

    document.getElementById('exportWatchlistJsonBtn').addEventListener('click', exportWatchlistJson);
    document.getElementById('importWatchlistJsonBtn').addEventListener('click', () => {
      document.getElementById('importWatchlistFile').click();
    });
    document.getElementById('importWatchlistFile').addEventListener('change', (e) => {
      const file = e.target.files?.[0];
      if (file) importWatchlistJson(file);
      e.target.value = '';
    });
    document.getElementById('exportCsvBtn').addEventListener('click', exportFilteredCsv);
