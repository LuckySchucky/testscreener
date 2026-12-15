const CHART_PAD_L = 10;
    const CHART_PAD_R = 58;
    let chartState = null;
    let chartHooked = false;

    function chartFmt(v) {
      if (!Number.isFinite(v)) return '—';
      const dec = Math.abs(v) >= 1000 ? 0 : (Math.abs(v) >= 100 ? 1 : 2);
      return v.toLocaleString('de-DE', { minimumFractionDigits: dec, maximumFractionDigits: dec });
    }

    function chartRoundRect(ctx, x, y, w, h, r) {
      ctx.beginPath();
      ctx.moveTo(x + r, y);
      ctx.arcTo(x + w, y, x + w, y + h, r);
      ctx.arcTo(x + w, y + h, x, y + h, r);
      ctx.arcTo(x, y + h, x, y, r);
      ctx.arcTo(x, y, x + w, y, r);
      ctx.closePath();
    }

    function chartTag(ctx, text, xRight, y, bg, fg) {
      ctx.font = '600 10.5px Inter, system-ui, sans-serif';
      const tw = ctx.measureText(text).width + 10;
      chartRoundRect(ctx, xRight, y - 8, tw, 16, 4);
      ctx.fillStyle = bg;
      ctx.fill();
      ctx.fillStyle = fg;
      ctx.textBaseline = 'middle';
      ctx.textAlign = 'left';
      ctx.fillText(text, xRight + 5, y + 0.5);
    }

    function chartHook() {
      if (chartHooked) return;
      const canvas = document.getElementById('priceChart');
      if (!canvas) return;
      chartHooked = true;
      const handler = (clientX) => {
        if (!chartState) return;
        const n = (chartState.s.history || []).length;
        if (n < 2) return;
        const rect = canvas.getBoundingClientRect();
        const w = rect.width - CHART_PAD_L - CHART_PAD_R;
        const idx = Math.round(((clientX - rect.left - CHART_PAD_L) / w) * (n - 1));
        drawEnhancedChart(chartState.s, chartState.zones, chartState.dir, Math.max(0, Math.min(n - 1, idx)));
      };
      const leave = () => { if (chartState) drawEnhancedChart(chartState.s, chartState.zones, chartState.dir, null); };
      canvas.addEventListener('mousemove', (e) => handler(e.clientX));
      canvas.addEventListener('mouseleave', leave);
      canvas.addEventListener('touchstart', (e) => { if (e.touches[0]) handler(e.touches[0].clientX); }, { passive: true });
      canvas.addEventListener('touchmove', (e) => { if (e.touches[0]) handler(e.touches[0].clientX); }, { passive: true });
      canvas.addEventListener('touchend', leave);
      window.addEventListener('resize', () => {
        if (chartState && document.getElementById('modalBackdrop').classList.contains('open')) {
          drawEnhancedChart(chartState.s, chartState.zones, chartState.dir, null);
        }
      });
    }

    function drawEnhancedChart(s, zones, dir = 'long', hoverIdx = null) {
      const canvas = document.getElementById('priceChart');
      chartState = { s, zones, dir };
      chartHook();

      const dpr = Math.max(1, window.devicePixelRatio || 1);
      const cssW = canvas.clientWidth || 760;
      const cssH = 340;
      if (canvas.width !== Math.round(cssW * dpr) || canvas.height !== Math.round(cssH * dpr)) {
        canvas.width = Math.round(cssW * dpr);
        canvas.height = Math.round(cssH * dpr);
      }
      const ctx = canvas.getContext('2d');
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, cssW, cssH);

      const pts = (s.history || []).map(Number).filter(Number.isFinite);
      if (pts.length < 2) return;
      const n = pts.length;

      const sma50Pts = s.sma50Series || [];
      const rsiPts = s.rsiSeries || [];
      const sma200Pts = s.sma200Series || [];
      const hasSma200Line = sma200Pts.length === n && sma200Pts.some(v => v != null && Number.isFinite(Number(v)));
      const volPts = (s.volSeries || []).map(Number);
      const volAvgPts = s.volAvgSeries || [];
      const srAll = Array.isArray(s.srZones) ? s.srZones : [];
      const sma200Val = Number(s.sma200);
      const stopVal = dir === 'short' ? Number(zones?.shortStop) : Number(zones?.stopLoss);
      const isLong = dir !== 'short';

      const padL = CHART_PAD_L;
      const padR = CHART_PAD_R;
      const topY = 16;
      const priceH = 160;
      const priceBottom = topY + priceH;
      const volTop = 212;
      const volH = 46;
      const rsiTop = 276;
      const rsiH = 52;
      const w = cssW - padL - padR;
      const xAt = i => padL + (i / (n - 1)) * w;

      const ptMax = Math.max(...pts);
      const ptMin = Math.min(...pts);
      const allVals = [...pts, ...sma50Pts.filter(v => v != null && Number.isFinite(Number(v))).map(Number)];
      if (hasSma200Line) sma200Pts.filter(v => v != null && Number.isFinite(Number(v))).forEach(v => allVals.push(Number(v)));
      else if (Number.isFinite(sma200Val)) allVals.push(sma200Val);
      const lastPx = pts[pts.length - 1];
      const srShown = [srAll.find(z => z.type === 'R'), srAll.find(z => z.type === 'S')].filter(z => z && z.low > lastPx * 0.6 && z.high < lastPx * 1.6);
      srShown.forEach(z => { allVals.push(z.low); allVals.push(z.high); });
      if (Number.isFinite(stopVal)) allVals.push(stopVal);
      if (!isLong) {
        if (Number.isFinite(zones?.s1Low)) allVals.push(zones.s1Low);
        if (Number.isFinite(zones?.s1High)) allVals.push(zones.s1High);
      } else {
        if (Number.isFinite(zones?.b1Low)) allVals.push(zones.b1Low);
        if (Number.isFinite(zones?.b1High)) allVals.push(zones.b1High);
      }
      const t1 = isLong && Number.isFinite(Number(s.t1)) ? Number(s.t1) : null;
      const t2 = isLong && Number.isFinite(Number(s.t2)) ? Number(s.t2) : null;
      const t1In = t1 != null && t1 <= ptMax * 1.12;
      const t2In = t2 != null && t2 <= ptMax * 1.12;
      if (t1In) allVals.push(t1);
      if (t2In) allVals.push(t2);

      let min = Math.min(...allVals);
      let max = Math.max(...allVals);
      const pad = Math.max(0.0005, (max - min) * 0.06);
      min -= pad;
      max += pad;
      const span = Math.max(0.001, max - min);
      const yForPrice = v => topY + priceH - ((v - min) / span) * priceH;
      const inRange = v => Number.isFinite(v) && v >= min && v <= max;

      ctx.font = '10.5px Inter, system-ui, sans-serif';
      ctx.textBaseline = 'middle';

      for (let k = 0; k <= 4; k++) {
        const v = min + (span * k) / 4;
        const y = yForPrice(v);
        ctx.strokeStyle = 'rgba(148, 163, 184, 0.10)';
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(padL, y);
        ctx.lineTo(padL + w, y);
        ctx.stroke();
        ctx.fillStyle = '#64748b';
        ctx.textAlign = 'left';
        ctx.fillText(chartFmt(v), padL + w + 6, y);
      }

      ctx.fillStyle = '#64748b';
      ctx.textBaseline = 'alphabetic';
      ctx.textAlign = 'left';
      ctx.fillText(`vor ${n - 1} Tagen`, padL, priceBottom + 15);
      ctx.textAlign = 'center';
      ctx.fillText(`vor ${Math.round((n - 1) / 2)} Tagen`, padL + w / 2, priceBottom + 15);
      ctx.textAlign = 'right';
      ctx.fillText('heute', padL + w, priceBottom + 15);
      ctx.textBaseline = 'middle';

      const bandLow = isLong ? zones?.b1Low : zones?.s1Low;
      const bandHigh = isLong ? zones?.b1High : zones?.s1High;
      if (Number.isFinite(bandLow) && Number.isFinite(bandHigh)) {
        const y1 = yForPrice(bandHigh);
        const y2 = yForPrice(bandLow);
        const bh = Math.max(4, Math.abs(y2 - y1));
        ctx.fillStyle = isLong ? 'rgba(16, 185, 129, 0.13)' : 'rgba(239, 68, 68, 0.14)';
        ctx.fillRect(padL, Math.min(y1, y2), w, bh);
        ctx.fillStyle = isLong ? 'rgba(52, 211, 153, 0.85)' : 'rgba(248, 113, 113, 0.85)';
        ctx.textAlign = 'left';
        ctx.fillText(isLong ? 'Kaufzone 1' : 'Short-Zone', padL + 6, Math.min(y1, y2) + Math.min(bh / 2, 8));
      }

      srShown.forEach(z => {
      const yTop = yForPrice(z.high);
      const yBot = yForPrice(z.low);
      const y0 = Math.min(yTop, yBot);
      const bh = Math.max(3, Math.abs(yBot - yTop));
      const isR = z.type === 'R';
      const col = isR ? '248,113,113' : '56,189,248';
      ctx.save();
      ctx.fillStyle = `rgba(${col},0.08)`;
      ctx.fillRect(padL, y0, w, bh);
      ctx.strokeStyle = `rgba(${col},0.55)`;
      ctx.lineWidth = 1;
      ctx.setLineDash([4, 3]);
      ctx.beginPath();
      ctx.moveTo(padL, y0); ctx.lineTo(padL + w, y0);
      ctx.moveTo(padL, y0 + bh); ctx.lineTo(padL + w, y0 + bh);
      ctx.stroke();
      ctx.setLineDash([]);
      const txt = `${isR ? 'W' : 'U'} ${chartFmt(z.low)}–${chartFmt(z.high)}`;
      ctx.font = 'bold 10px sans-serif';
      const tw = ctx.measureText(txt).width + 8;
      ctx.fillStyle = 'rgba(11,17,32,0.85)';
      ctx.fillRect(padL + 2, y0 + bh / 2 - 7, tw, 14);
      ctx.fillStyle = `rgb(${col})`;
      ctx.textAlign = 'left';
      ctx.fillText(txt, padL + 6, y0 + bh / 2 + 3);
      ctx.restore();
      });

      let stackTop = 0;
      let stackBottom = 0;
      const labelYs = [];
      const hLine = (val, color, dash, label, lw = 1.3) => {
        if (!Number.isFinite(val)) return;
        const off = !inRange(val);
        const y = off ? (val > max ? topY + 2 : priceBottom - 2) : yForPrice(val);
        ctx.save();
        ctx.setLineDash(dash);
        ctx.strokeStyle = color;
        ctx.lineWidth = lw;
        ctx.beginPath();
        ctx.moveTo(padL, y);
        ctx.lineTo(padL + w, y);
        ctx.stroke();
        ctx.restore();
        if (label) {
          ctx.fillStyle = color;
          ctx.textAlign = 'right';
          const ly = y - 7 + (off ? (val > max ? 12 * stackTop++ : -12 * stackBottom++) : 0);
          labelYs.push(ly);
          ctx.fillText(`${label} ${chartFmt(val)}${off ? (val > max ? ' ↑' : ' ↓') : ''}`, padL + w - 4, ly);
        }
      };

      if (Number.isFinite(stopVal)) hLine(stopVal, '#ef4444', [3, 3], 'Stopp');
      if (!hasSma200Line && Number.isFinite(sma200Val)) hLine(sma200Val, '#f59e0b', [5, 5], 'SMA 200', 1.3);
      if (t2 != null) hLine(t2, '#6ee7b7', [2, 4], 'Ziel 2');
      if (t1 != null) hLine(t1, '#34d399', [2, 4], 'Ziel 1');

      const grad = ctx.createLinearGradient(0, topY, 0, priceBottom);
      grad.addColorStop(0, 'rgba(16, 185, 129, 0.26)');
      grad.addColorStop(1, 'rgba(16, 185, 129, 0.0)');
      ctx.beginPath();
      pts.forEach((v, i) => {
        const x = xAt(i);
        const y = yForPrice(v);
        if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
      });
      ctx.lineTo(xAt(n - 1), priceBottom);
      ctx.lineTo(xAt(0), priceBottom);
      ctx.closePath();
      ctx.fillStyle = grad;
      ctx.fill();

      if (sma50Pts.length === n) {
        ctx.strokeStyle = '#38bdf8';
        ctx.lineWidth = 1.5;
        ctx.lineJoin = 'round';
        ctx.beginPath();
        let started = false;
        sma50Pts.forEach((v, i) => {
          if (v == null) return;
          const x = xAt(i);
          const y = yForPrice(Number(v));
          if (!started) { ctx.moveTo(x, y); started = true; } else ctx.lineTo(x, y);
        });
        ctx.stroke();
      }

      if (hasSma200Line) {
        ctx.strokeStyle = '#f59e0b';
        ctx.lineWidth = 1.6;
        ctx.lineJoin = 'round';
        ctx.beginPath();
        let st200 = false;
        sma200Pts.forEach((v, i) => {
          if (v == null || !Number.isFinite(Number(v))) return;
          const x = xAt(i);
          const y = yForPrice(Number(v));
          if (!st200) { ctx.moveTo(x, y); st200 = true; } else ctx.lineTo(x, y);
        });
        ctx.stroke();
        const last200 = [...sma200Pts].reverse().find(v => v != null && Number.isFinite(Number(v)));
        if (last200 != null) {
          chartTag(ctx, `SMA200 ${chartFmt(Number(last200))}`, padL + w + 4, Math.max(topY + 6, Math.min(priceBottom - 6, yForPrice(Number(last200)))), '#f59e0b', '#0b1120');
        }
      }

      ctx.strokeStyle = '#10b981';
      ctx.lineWidth = 2.3;
      ctx.lineJoin = 'round';
      ctx.lineCap = 'round';
      ctx.beginPath();
      pts.forEach((v, i) => {
        const x = xAt(i);
        const y = yForPrice(v);
        if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
      });
      ctx.stroke();

      const iMax = pts.indexOf(ptMax);
      const iMin = pts.indexOf(ptMin);
      [[iMax, ptMax, -11], [iMin, ptMin, 12]].forEach(([i, v, dy]) => {
        const x = xAt(i);
        const y = yForPrice(v);
        ctx.fillStyle = '#0b1120';
        ctx.strokeStyle = '#94a3b8';
        ctx.lineWidth = 1.2;
        ctx.beginPath();
        ctx.arc(x, y, 2.8, 0, Math.PI * 2);
        ctx.fill();
        ctx.stroke();
        ctx.fillStyle = '#94a3b8';
        ctx.textAlign = x > padL + w - 50 ? 'right' : (x < padL + 50 ? 'left' : 'center');
        const clash = x > padL + w - 150 && labelYs.some(ly => Math.abs(ly - (y + dy)) < 11);
        if (!clash) ctx.fillText(chartFmt(v), x, y + dy);
      });

      const lastY = yForPrice(pts[n - 1]);
      ctx.fillStyle = '#10b981';
      ctx.beginPath();
      ctx.arc(xAt(n - 1), lastY, 3.6, 0, Math.PI * 2);
      ctx.fill();
      chartTag(ctx, chartFmt(pts[n - 1]), padL + w + 4, lastY, '#10b981', '#06251b');

      if (volPts.length === n && volPts.some(v => v > 0)) {
        const vMax = Math.max(...volPts, ...volAvgPts.filter(v => v != null).map(Number), 1);
        const yVol = v => volTop + volH - (Math.max(0, v) / vMax) * volH;
        const barW = Math.max(1.5, (w / n) * 0.7);
        ctx.fillStyle = '#64748b';
        ctx.textAlign = 'left';
        ctx.fillText('Volumen', padL + 3, volTop + 6);
        volPts.forEach((v, i) => {
          const up = i === 0 ? true : pts[i] >= pts[i - 1];
          const avg = volAvgPts[i] != null ? Number(volAvgPts[i]) : null;
          const spike = avg != null && avg > 0 && v >= avg * 1.5;
          const base = up ? '16, 185, 129' : '239, 68, 68';
          ctx.fillStyle = `rgba(${base}, ${spike ? 0.95 : 0.45})`;
          const y = yVol(v);
          ctx.fillRect(xAt(i) - barW / 2, y, barW, volTop + volH - y);
        });
        if (volAvgPts.length === n) {
          ctx.strokeStyle = '#94a3b8';
          ctx.lineWidth = 1.2;
          ctx.beginPath();
          let st = false;
          volAvgPts.forEach((v, i) => {
            if (v == null) return;
            const x = xAt(i), y = yVol(Number(v));
            if (!st) { ctx.moveTo(x, y); st = true; } else ctx.lineTo(x, y);
          });
          ctx.stroke();
        }
        const lastV = volPts[n - 1];
        const lastA = volAvgPts.length === n && volAvgPts[n - 1] != null ? Number(volAvgPts[n - 1]) : null;
        if (lastA && lastA > 0) {
          const ratio = lastV / lastA;
          chartTag(ctx, `Vol ${ratio.toFixed(1).replace('.', ',')}x`, padL + w + 4, Math.max(volTop + 8, Math.min(volTop + volH - 8, yVol(lastV))), ratio >= 1.5 ? '#f59e0b' : '#475569', '#0b1120');
        }
      }

      const yForRsi = r => rsiTop + rsiH - (Math.max(0, Math.min(100, r)) / 100) * rsiH;
      ctx.fillStyle = 'rgba(167, 139, 250, 0.07)';
      ctx.fillRect(padL, yForRsi(70), w, yForRsi(30) - yForRsi(70));
      ctx.save();
      ctx.setLineDash([3, 3]);
      ctx.strokeStyle = 'rgba(148, 163, 184, 0.35)';
      ctx.lineWidth = 1;
      [30, 70].forEach(lvl => {
        const yr = yForRsi(lvl);
        ctx.beginPath();
        ctx.moveTo(padL, yr);
        ctx.lineTo(padL + w, yr);
        ctx.stroke();
      });
      ctx.restore();
      ctx.fillStyle = '#64748b';
      ctx.textAlign = 'left';
      ctx.fillText('70', padL + 3, yForRsi(70) - 6);
      ctx.fillText('30', padL + 3, yForRsi(30) + 7);

      if (rsiPts.length >= 2) {
        ctx.strokeStyle = '#a78bfa';
        ctx.lineWidth = 1.6;
        ctx.lineJoin = 'round';
        ctx.beginPath();
        rsiPts.forEach((r, i) => {
          const x = padL + (i / (rsiPts.length - 1)) * w;
          const y = yForRsi(Number(r));
          if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
        });
        ctx.stroke();
        const lastRsi = Number(rsiPts[rsiPts.length - 1]);
        if (Number.isFinite(lastRsi)) {
          const hot = lastRsi >= 70;
          const cold = lastRsi <= 30;
          chartTag(ctx, `RSI ${Math.round(lastRsi)}`, padL + w + 4, Math.max(rsiTop + 8, Math.min(rsiTop + rsiH - 8, yForRsi(lastRsi))), hot ? '#ef4444' : (cold ? '#10b981' : '#a78bfa'), '#0b1120');
        }
      }

      if (hoverIdx != null && hoverIdx >= 0 && hoverIdx < n) {
        const x = xAt(hoverIdx);
        const y = yForPrice(pts[hoverIdx]);
        ctx.save();
        ctx.setLineDash([3, 3]);
        ctx.strokeStyle = 'rgba(241, 245, 249, 0.35)';
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(x, topY);
        ctx.lineTo(x, rsiTop + rsiH);
        ctx.stroke();
        ctx.restore();
        ctx.fillStyle = '#f1f5f9';
        ctx.beginPath();
        ctx.arc(x, y, 4, 0, Math.PI * 2);
        ctx.fill();

        const daysAgo = n - 1 - hoverIdx;
        const chg = ((pts[hoverIdx] / pts[n - 1]) - 1) * 100;
        const lines = [
          daysAgo === 0 ? 'heute' : `vor ${daysAgo} Tag${daysAgo === 1 ? '' : 'en'}`,
          `Kurs ${chartFmt(pts[hoverIdx])} ${s.currency || ''}`,
        ];
        if (daysAgo > 0) lines.push(`${chg >= 0 ? '+' : ''}${chg.toFixed(1).replace('.', ',')} % ggü. heute`);
        if (sma50Pts.length === n && sma50Pts[hoverIdx] != null) lines.push(`SMA 50 ${chartFmt(Number(sma50Pts[hoverIdx]))}`);
        if (hasSma200Line && sma200Pts[hoverIdx] != null) lines.push(`SMA 200 ${chartFmt(Number(sma200Pts[hoverIdx]))}`);
        if (volPts.length === n && volPts[hoverIdx] > 0) {
          const a = volAvgPts[hoverIdx] != null ? Number(volAvgPts[hoverIdx]) : null;
          lines.push(`Vol ${volPts[hoverIdx].toLocaleString('de-DE')} Tsd.` + (a ? ` (${(volPts[hoverIdx] / a).toFixed(1).replace('.', ',')}x Ø)` : ''));
        }
        if (rsiPts.length === n && rsiPts[hoverIdx] != null) lines.push(`RSI ${Math.round(Number(rsiPts[hoverIdx]))}`);
        ctx.font = '11px Inter, system-ui, sans-serif';
        const bw = Math.max(...lines.map(t => ctx.measureText(t).width)) + 16;
        const bh = lines.length * 15 + 10;
        let bx = x + 12;
        if (bx + bw > padL + w) bx = x - bw - 12;
        const by = topY + 4;
        chartRoundRect(ctx, bx, by, bw, bh, 6);
        ctx.fillStyle = 'rgba(15, 23, 42, 0.94)';
        ctx.fill();
        ctx.strokeStyle = '#26334d';
        ctx.lineWidth = 1;
        ctx.stroke();
        ctx.textAlign = 'left';
        lines.forEach((t, k) => {
          ctx.fillStyle = k === 0 ? '#94a3b8' : '#f1f5f9';
          ctx.fillText(t, bx + 8, by + 13 + k * 15);
        });
      }
    }
