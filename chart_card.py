"""Erzeugt Chart-Karten (PNG) fuer Telegram-Meldungen aus den Screener-Daten."""
import io
from datetime import datetime
from zoneinfo import ZoneInfo

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch

BG, PANEL, GRID, TXT, MUTED = "#0a1220", "#0f1b2e", "#1d2b44", "#e8eef8", "#8fa3c2"
CYAN, RED, GREEN, BLUE, YELLOW, ORANGE = "#35d6ff", "#ff5d5d", "#2ee59d", "#4aa3ff", "#ffd24a", "#ff9f43"
WEEKDAYS = ["Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag"]
MONTHS = ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September", "Oktober", "November", "Dezember"]
KINDS = {"swing": "SWING-SETUP", "surge": "ANSTIEG", "charged": "AUSBRUCH-KANDIDAT", "short": "SHORT-SETUP"}


def _n(v):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v == v else None


def _fmt(v, cur=""):
    v = _n(v)
    if v is None:
        return "-"
    s = f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"{s} {cur}".strip()


def fetch_ohlc(sym, days=250):
    """Tageskerzen der letzten ~12 Monate (nur im Workflow mit Internet)."""
    try:
        import yfinance as yf
        df = yf.Ticker(sym).history(period="1y", interval="1d", auto_adjust=True)
        df = df[["Open", "High", "Low", "Close"]].dropna()
        return df.tail(days) if len(df) >= 60 else None
    except Exception:
        return None


def _marks(s, kind, cur):
    """Liefert (Zonen, Linien, Kacheln, Hinweis) je Signalart."""
    p = _n(s.get("price"))
    zones, lines, tiles, hint = [], [], [], ""
    box = s.get("decisionBox") if isinstance(s.get("decisionBox"), dict) else None
    if kind == "swing":
        if not box or str(box.get("direction") or "long") == "short":
            tiles = [("KURS", _fmt(p, cur)), ("PLAN", "Legacy, kein Plan")]
            hint = "Ohne Long-Entscheidungsbox gibt es keinen Plan. Alte Kaufzonen sind nur Beobachtung."
            return zones, lines, tiles, hint
        lo, hi, stop = _n(box.get("entryZoneLow")), _n(box.get("entryZoneHigh")), _n(box.get("stop"))
        targets = [t for t in (box.get("targets") or []) if isinstance(t, dict) and _n(t.get("price")) is not None]
        tgt = _n(targets[0].get("price")) if targets else None
        if lo and hi:
            zones.append((lo, hi, GREEN, "Kaufzone"))
        if stop:
            lines.append((stop, RED, "Stopp"))
        if tgt:
            lines.append((tgt, BLUE, "Ziel"))
        tiles = [("KURS", _fmt(p, cur)), ("EINSTIEG", f"{_fmt(lo)}–{_fmt(hi)}"), ("STOPP", _fmt(stop, cur)), ("ZIEL", _fmt(tgt, cur))]
        hint = "Plan nur aus der Entscheidungsbox. Stopp unter der Zone beachten."
    elif kind == "charged":
        piv, stop = _n(s.get("buildupPivot")), None
        atr = _n(s.get("atr14")) or 0.0
        if piv:
            lines.append((piv, BLUE, "Ausbruch über"))
            stop = piv - atr if atr else None
        if stop:
            lines.append((stop, RED, "Stopp"))
        tiles = [("KURS", _fmt(p, cur)), ("AUSBRUCH ÜBER", _fmt(piv, cur)), ("STOPP", _fmt(stop, cur)), ("TAGE ENG", str(s.get("buildupDays") or "-"))]
        hint = "Enge Spanne. Erst der Schlusskurs über der Marke mit Volumen zählt."
    elif kind == "short":
        if not box or str(box.get("direction") or "") != "short":
            tiles = [("KURS", _fmt(p, cur)), ("PLAN", "Legacy, kein Plan")]
            hint = "Ohne Short-Entscheidungsbox gibt es keinen Plan. Alte Short-Zonen sind nur Beobachtung."
            return zones, lines, tiles, hint
        lo, hi, stop = _n(box.get("entryZoneLow")), _n(box.get("entryZoneHigh")), _n(box.get("stop"))
        targets = [t for t in (box.get("targets") or []) if isinstance(t, dict) and _n(t.get("price")) is not None]
        tgt = _n(targets[0].get("price")) if targets else None
        if lo and hi:
            zones.append((lo, hi, RED, "Short-Zone"))
        if stop:
            lines.append((stop, ORANGE, "Stopp"))
        if tgt:
            lines.append((tgt, BLUE, "Ziel"))
        tiles = [("KURS", _fmt(p, cur)), ("EINSTIEG", f"{_fmt(lo)}–{_fmt(hi)}"), ("STOPP", _fmt(stop, cur)), ("ZIEL", _fmt(tgt, cur))]
        hint = "Plan nur aus der Entscheidungsbox. Nur in die Zone hinein, nie in einen Anstieg hinein."
    else:
        atr = _n(s.get("atr14")) or 0.0
        sup = p - atr if (p and atr) else None
        if sup:
            lines.append((sup, GREEN, "Rücksetzer"))
        tiles = [("KURS", _fmt(p, cur)), ("5 TAGE", f"{_fmt(s.get('ret5d'))} %"), ("VOLUMEN", f"{_fmt(s.get('volRatio'))}x"), ("RSI", _fmt(s.get("rsi")))]
        hint = "Starker Anstieg mit Volumen. Nicht beim Hoch kaufen."
    return zones, lines, tiles, hint


def render(s, kind, ohlc=None, title_suffix=None, debug=False):
    """Gibt PNG-Bytes zurueck. ohlc = DataFrame mit Open/High/Low/Close (optional), sonst Linienchart aus den Screener-Daten."""
    cur = s.get("currency") or ""
    zones, lines, tiles, hint = _marks(s, kind, cur)
    fig = plt.figure(figsize=(12.8, 10.0), dpi=100, facecolor=BG)
    fig.patches.append(FancyBboxPatch((0.008, 0.008), 0.984, 0.984, boxstyle="round,pad=0,rounding_size=0.02",
                                      transform=fig.transFigure, fill=False, ec=CYAN, lw=1.6, alpha=0.55))
    now = datetime.now(ZoneInfo("Europe/Berlin"))
    name = str(s.get("name") or s["ticker"]).upper()
    fig.text(0.5, 0.945, f"{name}  ${s['ticker']}", ha="center", color=TXT, fontsize=26, fontweight="bold")
    fig.text(0.5, 0.905, f"{KINDS.get(kind, kind.upper())}{(' · ' + title_suffix) if title_suffix else ''}", ha="center", color=CYAN, fontsize=17, fontweight="bold")
    fig.text(0.5, 0.875, f"{WEEKDAYS[now.weekday()]}, {now.day}. {MONTHS[now.month - 1]} {now.year} · Tageschart in {cur or 'Kurswährung'}", ha="center", color=MUTED, fontsize=12)

    ax = fig.add_axes([0.06, 0.30, 0.90, 0.55], facecolor=PANEL)
    for sp in ax.spines.values():
        sp.set_color(GRID)
    ax.grid(color=GRID, lw=0.6, alpha=0.8)
    ax.tick_params(colors=MUTED, labelsize=10)
    ax.yaxis.tick_right()

    if ohlc is not None and len(ohlc) >= 60:
        o, h, l, c = (ohlc[k].to_numpy(float) for k in ("Open", "High", "Low", "Close"))
        x = list(range(len(c)))
        for i in x:
            col = GREEN if c[i] >= o[i] else RED
            ax.vlines(i, l[i], h[i], color=col, lw=0.9)
            ax.vlines(i, min(o[i], c[i]), max(o[i], c[i]), color=col, lw=3.2)
        import pandas as pd
        cs = pd.Series(c)
        s50, s200 = cs.rolling(50).mean().tolist(), cs.rolling(200).mean().tolist()
        series_lo, series_hi = float(l.min()), float(h.max())
    else:
        c = [v for v in (s.get("history") or []) if _n(v) is not None]
        x = list(range(len(c)))
        ax.plot(x, c, color=TXT, lw=2.0)
        ax.fill_between(x, c, min(c), color=CYAN, alpha=0.08)
        s50 = s.get("sma50Series") or []
        s200 = s.get("sma200Series") or []
        series_lo, series_hi = min(c), max(c)
    if s50 and len(s50) == len(x):
        ax.plot(x, s50, color=CYAN, lw=1.6, label="SMA 50")
    if s200 and len(s200) == len(x):
        ax.plot(x, s200, color=RED, lw=1.6, label="SMA 200")

    vals = [series_lo, series_hi] + [z[0] for z in zones] + [z[1] for z in zones] + [l_[0] for l_ in lines]
    lo_y, hi_y = min(vals), max(vals)
    pad = (hi_y - lo_y) * 0.08 or 1.0
    ax.set_ylim(lo_y - pad, hi_y + pad)
    ax.set_xlim(-1, len(x) * 1.34)
    ax.set_xticks([])

    tag_x = len(x) + len(x) * 0.02
    tags = []
    for lo, hi, col, lab in zones:
        ax.axhspan(lo, hi, color=col, alpha=0.16)
        ax.axhline(lo, color=col, lw=0.8, alpha=0.6)
        ax.axhline(hi, color=col, lw=0.8, alpha=0.6)
        tags.append([(lo + hi) / 2, col, f"{lab} {_fmt(lo)}–{_fmt(hi)}"])
    for val, col, lab in lines:
        ax.axhline(val, color=col, lw=1.6, ls=(0, (6, 3)))
        tags.append([val, col, f"{lab} {_fmt(val)}"])
    tags.sort(key=lambda t: t[0])
    gap = (ax.get_ylim()[1] - ax.get_ylim()[0]) * 0.065
    ypos = []
    for t in tags:
        y = t[0] if not ypos else max(t[0], ypos[-1] + gap)
        ypos.append(y)
    top = ax.get_ylim()[1] - gap * 0.6
    if ypos and ypos[-1] > top:
        shift = ypos[-1] - top
        ypos = [y - shift for y in ypos]
    for (val, col, text), y in zip(tags, ypos):
        ax.text(tag_x, y, text, va="center", ha="left", fontsize=10.5, color="#06101e", fontweight="bold",
                bbox=dict(boxstyle="round,pad=0.3", fc=col, ec="none"))
    last = c[-1] if len(c) else None
    if last:
        ax.axhline(last, color=TXT, lw=0.8, alpha=0.5)
        ax.text(len(x) - 0.5, last, f" {_fmt(last)} ", va="center", ha="right", fontsize=10.5, color="#06101e", fontweight="bold",
                bbox=dict(boxstyle="round,pad=0.25", fc=TXT, ec="none"))
    if ax.get_legend_handles_labels()[0]:
        ax.legend(loc="upper left", frameon=False, labelcolor=TXT, fontsize=10)

    tw = 0.215
    for i, (lab, val) in enumerate(tiles[:4]):
        x0 = 0.06 + i * (tw + 0.0133)
        fig.patches.append(FancyBboxPatch((x0, 0.165), tw, 0.095, boxstyle="round,pad=0,rounding_size=0.012",
                                          transform=fig.transFigure, fc=PANEL, ec=CYAN, lw=1.2, alpha=0.95))
        fig.text(x0 + tw / 2, 0.238, lab, ha="center", color=MUTED, fontsize=11, fontweight="bold")
        fig.text(x0 + tw / 2, 0.190, val, ha="center", color=TXT, fontsize=17 if len(val) < 14 else 14, fontweight="bold")

    fig.patches.append(FancyBboxPatch((0.06, 0.045), 0.90, 0.09, boxstyle="round,pad=0,rounding_size=0.015",
                                      transform=fig.transFigure, fc=PANEL, ec=CYAN, lw=1.2))
    fig.text(0.085, 0.100, hint, color=TXT, fontsize=14, fontweight="bold", va="center")
    fig.text(0.085, 0.068, "Rechenregel aus Screener-Daten, keine Anlageberatung.", color=MUTED, fontsize=10.5, va="center")

    if debug:
        r = fig.canvas.get_renderer()
        fb = fig.bbox
        return [t.get_text() for t in fig.findobj(matplotlib.text.Text) if t.get_text() and t.get_visible()
                and not (fb.x0 - 1 <= t.get_window_extent(r).x0 and t.get_window_extent(r).x1 <= fb.x1 + 1
                         and fb.y0 - 1 <= t.get_window_extent(r).y0 and t.get_window_extent(r).y1 <= fb.y1 + 1)]
    buf = io.BytesIO()
    fig.savefig(buf, format="png", facecolor=BG)
    plt.close(fig)
    return buf.getvalue()
