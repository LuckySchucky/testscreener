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
        return { name: name, n: h.n || 0, meanEx: h.meanEx, hitEx: h.hitEx, dir: s.dir };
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
          ' % · n=' + r.n + '</div></div>';
      });
      html += '</div><div class="bt-note">Kurze Historie, schwacher Gesamtmarkt im Zeitraum – ' +
        'absolute Renditen waren überwiegend negativ, gezeigt wird die Leistung relativ zum Markt. ' +
        'Kein Anlagerat.</div>';
      box.innerHTML = html;
      box.style.display = '';
    })
    .catch(function () { /* Box bleibt versteckt */ });
})();
