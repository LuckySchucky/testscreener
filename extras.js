/* AlphaPulse Extras: Skeleton, URL-Filter, Backtest-Box.
   Greift nicht in app.js ein, nutzt nur vorhandene Elemente/Events. */
(function () {
  'use strict';

  /* ---------- Skeleton-Zeilen, bis Daten da sind ---------- */
  var tbody = document.getElementById('tableBody');
  if (tbody && !tbody.children.length) {
    var skel = '';
    for (var i = 0; i < 8; i++) {
      skel += '<tr class="skel-row"><td colspan="16"><div class="skel-bar"></div></td></tr>';
    }
    tbody.innerHTML = skel;
  }

  /* ---------- Filter-Zustand in der URL ---------- */
  var TOGGLES = ['watchlistToggle','depotToggle','shortToggle','stocktwitsToggle',
    'catalystToggle','eventChipToggle','buildupToggle','wsbToggle','secToggle',
    'safeEntryToggle','noRiskToggle','outperformToggle','nearZoneToggle'];
  var params = new URLSearchParams(location.search);
  var restoring = true;

  function syncUrl() {
    if (restoring) return;
    var p = new URLSearchParams();
    var q = document.getElementById('searchInput');
    var sector = document.getElementById('sectorSelect');
    if (q && q.value.trim()) p.set('q', q.value.trim());
    if (sector && sector.value) p.set('sektor', sector.value);
    var on = TOGGLES.filter(function (id) {
      var el = document.getElementById(id);
      return el && el.classList.contains('active');
    });
    if (on.length) p.set('filter', on.join(','));
    var preset = document.querySelector('.preset-btn.active');
    if (preset) p.set('preset', preset.dataset.preset);
    var qs = p.toString();
    history.replaceState(null, '', location.pathname + (qs ? '?' + qs : ''));
  }

  function restore() {
    var preset = params.get('preset');
    if (preset) {
      var pb = document.querySelector('.preset-btn[data-preset="' + preset + '"]');
      if (pb) pb.click();
    }
    (params.get('filter') || '').split(',').filter(Boolean).forEach(function (id) {
      var el = document.getElementById(id);
      if (el && !el.classList.contains('active')) el.click();
    });
    var q = document.getElementById('searchInput');
    if (q && params.get('q')) {
      q.value = params.get('q');
      q.dispatchEvent(new Event('input', { bubbles: true }));
    }
    var sector = document.getElementById('sectorSelect');
    if (sector && params.get('sektor')) {
      sector.value = params.get('sektor');
      sector.dispatchEvent(new Event('change', { bubbles: true }));
    }
    restoring = false;
  }

  // Warten, bis app.js die Daten geladen und Filter gerendert hat
  var tries = 0;
  var wait = setInterval(function () {
    tries++;
    var ready = tbody && tbody.querySelector('tr:not(.skel-row)');
    if (ready || tries > 60) {
      clearInterval(wait);
      if (params.toString()) restore(); else restoring = false;
      document.addEventListener('click', function () { setTimeout(syncUrl, 60); });
      var q = document.getElementById('searchInput');
      if (q) q.addEventListener('input', function () { setTimeout(syncUrl, 300); });
      var sector = document.getElementById('sectorSelect');
      if (sector) sector.addEventListener('change', syncUrl);
    }
  }, 250);

  /* ---------- Backtest-Box ---------- */
  var box = document.getElementById('backtestBox');
  if (!box) return;
  fetch('./backtest.json', { cache: 'no-cache' })
    .then(function (r) { return r.ok ? r.json() : null; })
    .then(function (bt) {
      if (!bt || !bt.signals) return;
      var rows = Object.keys(bt.signals).map(function (name) {
        var s = bt.signals[name], h = s.h5 || {};
        return { name: name, n: h.n || 0, meanEx: h.meanEx, hitEx: h.hitEx, dir: s.dir, tStat: h.tStat };
      }).filter(function (r) { return r.n >= 15 && typeof r.meanEx === 'number'; })
        .sort(function (a, b) { return b.meanEx - a.meanEx; });
      if (!rows.length) return;
      var fmt = function (v) {
        return (v > 0 ? '+' : '') + v.toFixed(2).replace('.', ',') + ' %';
      };
      var html = '<div class="bt-head"><span class="bt-title">BACKTEST · SIGNALE NACH 5 HANDELSTAGEN</span>' +
        '<span class="bt-sub">seit ' + (bt.since || '') + ' · ' + (bt.entries || 0) +
        ' Signale · Überschussrendite vs. Markt (Excess)</span></div><div class="bt-grid">';
      rows.forEach(function (r) {
        var cls = r.meanEx >= 0 ? 'bt-pos' : 'bt-neg';
        html += '<div class="bt-item"><div class="bt-name">' + r.name + '</div>' +
          '<div class="bt-val ' + cls + '">' + fmt(r.meanEx) + '</div>' +
          '<div class="bt-meta">Trefferquote ' + String(r.hitEx).replace('.', ',') +
          ' % · n=' + r.n + (typeof r.tStat === 'number' ?
            ' · t=' + String(r.tStat).replace('.', ',') : '') + '</div></div>';
      });
      html += '</div>';
      if (bt.factors) {
        var fac = Object.keys(bt.factors).filter(function (k) {
          return typeof bt.factors[k].spread === 'number';
        }).sort(function (a, b) { return bt.factors[b].spread - bt.factors[a].spread; });
        if (fac.length) {
          html += '<div class="bt-note"><b>Faktor-Check</b> (Spread hoch vs. niedrig, ' +
            'Überschussrendite): ' + fac.map(function (k) {
              return k + ' ' + fmt(bt.factors[k].spread);
            }).join(' · ') + '</div>';
        }
      }
      html += '<div class="bt-note">' + (bt.methodik ? bt.methodik + '. ' : '') +
        'Kurze Historie, schwacher Gesamtmarkt im Zeitraum – ' +
        'absolute Renditen waren überwiegend negativ, gezeigt wird die Leistung relativ zum Markt. ' +
        'Kein Anlagerat.</div>';
      box.innerHTML = html;
      box.style.display = '';
    })
    .catch(function () { /* Box bleibt versteckt */ });
})();

/* ---------- Trade-Checkliste, Positionsgröße & Journal ---------- */
(function () {
  'use strict';
  var panel = document.getElementById('tradePanel');
  if (!panel) return;
  var KEY = 'alphapulse_journal_v1';
  var SET_KEY = 'alphapulse_trade_settings_v1';
  var settings = {};
  try { settings = JSON.parse(localStorage.getItem(SET_KEY) || '{}'); } catch (e) {}

  panel.innerHTML =
    '<div class="tp-head"><span class="bt-title">TRADE-PLAN &amp; JOURNAL</span>' +
    '<span class="bt-sub">Regel: max. 1 % Depot-Risiko pro Trade · Stop wird nie verschoben · kein Nachkaufen im Verlust</span></div>' +
    '<div class="tp-grid">' +
    '<label>Ticker<input id="tpTicker" type="text" placeholder="z. B. NVDA"></label>' +
    '<label>Richtung<select id="tpDir"><option value="1">Long</option><option value="-1">Short</option></select></label>' +
    '<label>Einstieg<input id="tpEntry" type="number" step="any" min="0"></label>' +
    '<label>Stop-Loss<input id="tpStop" type="number" step="any" min="0"></label>' +
    '<label>Ziel<input id="tpTarget" type="number" step="any" min="0"></label>' +
    '<label>Depot (€)<input id="tpDepot" type="number" step="any" min="0" value="' + (settings.depot || '') + '"></label>' +
    '<label>Risiko %<input id="tpRisk" type="number" step="0.1" min="0.1" max="2" value="' + (settings.risk || 1) + '"></label>' +
    '</div>' +
    '<div class="tp-checks">' +
    ['Regime passt zur Richtung (kein Long im Risk-Off / halbe Größe)',
     'Keine Earnings in den nächsten 5 Tagen',
     'Kurs in der Einstiegszone (nicht >3 % darüber/darunter)',
     'Stop und Ziel vor dem Einstieg festgelegt, Ziel ≥ 2R',
     'Liquidität ok (Volumen/Umsatz), kein illiquider Smallcap',
     'Max. 8 Positionen offen, keine Klumpen im selben Sektor']
     .map(function (t, i) {
       return '<label class="tp-check"><input type="checkbox" class="tp-box" id="tpBox' + i + '"> ' + t + '</label>';
     }).join('') +
    '</div>' +
    '<div class="tp-result" id="tpResult">Werte eintragen – Positionsgröße und Checkliste erscheinen hier.</div>' +
    '<div class="tp-actions"><button class="btn-action" id="tpSave" type="button">Trade ins Journal übernehmen</button>' +
    '<button class="btn-action" id="tpExport" type="button">Journal CSV Export</button></div>' +
    '<div id="tpJournal"></div>';

  var $ = function (id) { return document.getElementById(id); };
  var num = function (id) { var v = parseFloat($(id).value); return isFinite(v) ? v : null; };
  var fmt = function (v, d) { return v.toLocaleString('de-DE', { minimumFractionDigits: d || 2, maximumFractionDigits: d || 2 }); };

  function calc() {
    var entry = num('tpEntry'), stop = num('tpStop'), target = num('tpTarget');
    var depot = num('tpDepot'), risk = num('tpRisk'), dir = parseInt($('tpDir').value, 10);
    var boxes = panel.querySelectorAll('.tp-box');
    var checked = Array.prototype.filter.call(boxes, function (b) { return b.checked; }).length;
    var out = $('tpResult');
    if (!entry || !stop || !depot || !risk) {
      out.textContent = 'Werte eintragen – Positionsgröße und Checkliste erscheinen hier. Checkliste: ' + checked + '/6';
      return null;
    }
    var perShareRisk = Math.abs(entry - stop);
    if (perShareRisk <= 0 || (dir > 0 && stop >= entry) || (dir < 0 && stop <= entry)) {
      out.innerHTML = '<b class="bt-neg">Stop liegt auf der falschen Seite des Einstiegs.</b>';
      return null;
    }
    var riskEur = depot * risk / 100;
    var shares = Math.floor(riskEur / perShareRisk);
    var posValue = shares * entry;
    var rTarget = target ? Math.abs(target - entry) / perShareRisk : null;
    var regimeEl = document.getElementById('kpiRegime');
    var regime = regimeEl ? regimeEl.textContent.trim() : '';
    var warn = (dir > 0 && /risk-off/i.test(regime)) ?
      ' <b class="bt-neg">Achtung: Markt Risk-Off – Long nur mit halber Größe oder gar nicht.</b>' : '';
    out.innerHTML =
      'Positionsgröße: <b>' + shares + ' Stück</b> (' + fmt(posValue, 0) + ' €) · ' +
      'Risiko: <b>' + fmt(riskEur, 0) + ' €</b> (' + fmt(risk, 1) + ' % vom Depot) · ' +
      'Stop-Abstand: ' + fmt(perShareRisk / entry * 100, 1) + ' %' +
      (rTarget !== null ? ' · Ziel: <b>' + fmt(rTarget, 1) + 'R</b>' +
        (rTarget < 2 ? ' <b class="bt-neg">unter 2R – Setup überdenken</b>' : '') : '') +
      ' · Checkliste: <b>' + checked + '/6</b>' +
      (checked < 6 ? ' – erst alle Punkte abhaken, dann handeln.' : ' – alle Punkte erfüllt.') + warn;
    try { localStorage.setItem(SET_KEY, JSON.stringify({ depot: depot, risk: risk })); } catch (e) {}
    return { shares: shares, riskEur: riskEur, rTarget: rTarget, checked: checked };
  }

  function loadJournal() {
    try { return JSON.parse(localStorage.getItem(KEY) || '[]'); } catch (e) { return []; }
  }
  function saveJournal(j) { try { localStorage.setItem(KEY, JSON.stringify(j)); } catch (e) {} }

  function renderJournal() {
    var j = loadJournal(), box = $('tpJournal');
    if (!j.length) { box.innerHTML = '<div class="bt-note">Journal ist leer – erster geplanter Trade landet hier.</div>'; return; }
    var closed = j.filter(function (t) { return typeof t.r === 'number'; });
    var stats = '';
    if (closed.length) {
      var sumR = closed.reduce(function (a, t) { return a + t.r; }, 0);
      var wins = closed.filter(function (t) { return t.r > 0; }).length;
      stats = '<div class="bt-note"><b>Auswertung:</b> ' + closed.length + ' geschlossene Trades · ' +
        'Trefferquote ' + fmt(wins / closed.length * 100, 0) + ' % · Summe ' +
        (sumR >= 0 ? '+' : '') + fmt(sumR, 1) + 'R · Ø ' + fmt(sumR / closed.length, 2) + 'R pro Trade</div>';
    }
    box.innerHTML = stats + '<div class="tp-journal">' + j.slice().reverse().map(function (t, ri) {
      var idx = j.length - 1 - ri;
      var status = typeof t.r === 'number'
        ? '<b class="' + (t.r >= 0 ? 'bt-pos' : 'bt-neg') + '">' + (t.r >= 0 ? '+' : '') + fmt(t.r, 2) + 'R</b> (Exit ' + t.exit + ')'
        : '<input type="number" step="any" class="tp-exit" data-idx="' + idx + '" placeholder="Exit-Kurs"> ' +
          '<button class="btn-action tp-close" data-idx="' + idx + '" type="button">Schließen</button>';
      return '<div class="tp-row"><span>' + t.date + ' · <b>' + t.ticker + '</b> ' +
        (t.dir > 0 ? 'Long' : 'Short') + ' · Einstieg ' + t.entry + ' · Stop ' + t.stop +
        ' · Ziel ' + (t.target || '–') + ' · ' + t.shares + ' Stk. · Risiko ' + fmt(t.riskEur, 0) + ' €</span>' +
        '<span>' + status + '</span></div>';
    }).join('') + '</div>';
    box.querySelectorAll('.tp-close').forEach(function (btn) {
      btn.addEventListener('click', function () {
        var idx = parseInt(btn.dataset.idx, 10);
        var input = box.querySelector('.tp-exit[data-idx="' + idx + '"]');
        var exit = parseFloat(input.value);
        if (!isFinite(exit)) return;
        var j2 = loadJournal(), t = j2[idx];
        var perShareRisk = Math.abs(t.entry - t.stop);
        t.exit = exit;
        t.r = Math.round(((exit - t.entry) * t.dir / perShareRisk) * 100) / 100;
        saveJournal(j2); renderJournal();
      });
    });
  }

  panel.addEventListener('input', calc);
  panel.addEventListener('change', calc);
  $('tpSave').addEventListener('click', function () {
    var c = calc();
    var ticker = $('tpTicker').value.trim().toUpperCase();
    if (!c || !ticker) { $('tpResult').innerHTML += ' <b class="bt-neg">Ticker und Werte fehlen.</b>'; return; }
    if (c.checked < 6 && !confirm('Checkliste nicht vollständig (' + c.checked + '/6). Trotzdem ins Journal?')) return;
    var j = loadJournal();
    j.push({
      date: new Date().toISOString().slice(0, 10), ticker: ticker,
      dir: parseInt($('tpDir').value, 10), entry: num('tpEntry'), stop: num('tpStop'),
      target: num('tpTarget'), shares: c.shares, riskEur: Math.round(c.riskEur),
      checks: c.checked
    });
    saveJournal(j); renderJournal();
  });
  $('tpExport').addEventListener('click', function () {
    var j = loadJournal();
    var csv = 'Datum;Ticker;Richtung;Einstieg;Stop;Ziel;Stueck;RisikoEUR;Exit;R\n' + j.map(function (t) {
      return [t.date, t.ticker, t.dir > 0 ? 'Long' : 'Short', t.entry, t.stop, t.target || '',
        t.shares, t.riskEur, t.exit || '', typeof t.r === 'number' ? t.r : ''].join(';');
    }).join('\n');
    var a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([csv], { type: 'text/csv' }));
    a.download = 'trade-journal.csv'; a.click();
    URL.revokeObjectURL(a.href);
  });

  calc(); renderJournal();
})();

/* ---------- Datenqualitäts-Badge + Filter ---------- */
(function () {
  'use strict';
  var quality = {};
  var qualityWatch = {};
  var onlyGood = false;
  var onlyWatch = false;
  var bar = document.createElement('div');
  bar.className = 'dq-bar';
  bar.innerHTML = '<button class="btn-action" id="dqToggle" type="button">Nur Datenqualität ≥ 80 %</button>' +
    '<button class="btn-action" id="qwToggle" type="button">Qualitäts-Watchlist (antizyklisch)</button>' +
    '<span class="bt-sub" id="dqInfo"></span>';
  var panel = document.getElementById('tradePanel');
  if (panel && panel.parentNode) panel.parentNode.insertBefore(bar, panel.nextSibling);

  function apply() {
    var hidden = 0, shown = 0;
    document.querySelectorAll('tbody tr').forEach(function (tr) {
      var btn = tr.querySelector('[data-ticker]');
      if (!btn) return;
      var q = quality[btn.dataset.ticker];
      if (typeof q === 'number' && !tr.querySelector('.dq-badge')) {
        var badge = document.createElement('span');
        badge.className = 'dq-badge ' + (q >= 80 ? 'dq-good' : q >= 60 ? 'dq-mid' : 'dq-bad');
        badge.textContent = 'Daten ' + q + ' %';
        badge.title = 'Datenqualität (Vollständigkeit der Felder)';
        var cell = tr.children[1] || tr.children[0];
        if (cell) cell.appendChild(badge);
      }
      if ((onlyGood && typeof q === 'number' && q < 80) ||
          (onlyWatch && !qualityWatch[btn.dataset.ticker])) {
        tr.style.display = 'none'; hidden++;
      } else if (tr.style.display === 'none' && !onlyGood && !onlyWatch) {
        tr.style.display = ''; shown++;
      }
    });
    var info = document.getElementById('dqInfo');
    if (info) info.textContent = onlyWatch ? 'Qualität ≥ 90, ≥20 % unter 52W-Hoch, Tech ≤ 60, Wachstum ≥ 10 % – Beobachtung, kein Kaufsignal' : (onlyGood ? hidden + ' Werte mit Datenlücken ausgeblendet' : '');
  }

  fetch('data.json', { cache: 'no-cache' }).then(function (r) { return r.json(); }).then(function (d) {
    var list = (d && (d.stocks || d.results || d.data)) || [];
    list.forEach(function (s) {
      if (!s || !s.ticker) return;
      if (typeof s.dataQuality === 'number') quality[s.ticker] = s.dataQuality;
      if ((s.funda_score || 0) >= 90 && (s.distHighPct || 0) <= -20 &&
          (s.tech_score || 100) <= 60 && (s.revGrowth || 0) >= 10 &&
          !s.cashBurn && (s.dataQuality || 0) >= 80) qualityWatch[s.ticker] = true;
    });
    apply();
    var tbody = document.querySelector('tbody');
    if (tbody) new MutationObserver(function () { apply(); }).observe(tbody, { childList: true });
  }).catch(function () {});

  var qw = document.getElementById('qwToggle');
  if (qw) qw.addEventListener('click', function () {
    onlyWatch = !onlyWatch;
    qw.classList.toggle('active', onlyWatch);
    document.querySelectorAll('tbody tr').forEach(function (tr) { tr.style.display = ''; });
    apply();
  });
  var toggle = document.getElementById('dqToggle');
  if (toggle) toggle.addEventListener('click', function () {
    onlyGood = !onlyGood;
    toggle.classList.toggle('active', onlyGood);
    document.querySelectorAll('tbody tr').forEach(function (tr) { tr.style.display = ''; });
    apply();
  });
})();
