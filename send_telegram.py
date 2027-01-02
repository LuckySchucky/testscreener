import html
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone

import requests
from urllib.parse import quote

from decision_engine import trade_action

DATA_FILE = "data.json"
ALERTS_FILE = "alerts.json"
SENT_FILE = "telegram_sent.json"
MAX_PER_RUN = int(os.environ.get("TELEGRAM_MAX_PER_RUN", "4") or 4)
MIN_QUALITY = float(os.environ.get("TELEGRAM_MIN_QUALITY", "65") or 65) / 100.0
RISK_EXAMPLE = float(os.environ.get("TELEGRAM_RISK_EXAMPLE", "100") or 100)
KEEP_DAYS = 21
TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
DRY_RUN = os.environ.get("TELEGRAM_DRY_RUN", "") == "1"

MIN_AVG_VOL = 500_000
MIN_TURNOVER = 2_000_000.0
DECISION_MIN_AVG_VOL = 25_000
DECISION_MIN_TURNOVER = 2_000_000.0
DECISION_WATCH_MIN_CONVICTION = 65
DECISION_EXTENDED_MIN_CONVICTION = 70
DECISION_UNCONFIRMED_MIN_VOL_RATIO = 1.2
DECISION_WATCH_MAX_ENTRY_DIST_PCT = 5.0
DECISION_ALERT_STATES = {
    "vor_huerde", "basis_aufbau", "box_ausbruch_watch",
    "ausbruch_unbestaetigt", "ausbruch_bestaetigt", "retest_watch",
    "pullback_aktiv", "rueckeroberung", "extended", "fehlausbruch",
    "short_kandidat", "failed_reclaim_short",
}
ALERT_KIND_CAPS = {
    "decision": 2, "surge": 1, "swing": 1, "charged": 1, "short": 1,
    "generic": 2,
}
FOOTER = "Kein Anlagerat. Eigene Prüfung im Chart nötig."
# Push-Typen (getrennt): Sofort-Alarm einzeln, Abend-Liste gebündelt,
# Ideen-Block getrennt. Meinungs-News und Penny-Stocks werden nie gepusht.
INSTANT_ALERT_MAX = 3
EVENING_LIST_MAX = 5
IDEAS_BLOCK_MAX = 5
PENNY_STOCK_MAX_PRICE = 5.0
OPINION_CATALYST_STRENGTH = "opinion"
# A-Setup (Trigger-Ready) gatekeeper thresholds.
A_SETUP_STATES = {"ausbruch_bestaetigt", "rueckeroberung"}
A_SETUP_MIN_CRV = 2.0
A_SETUP_MIN_DATA_QUALITY = 80
A_SETUP_MAX_DATA_AGE_DAYS = 5
SURGE_PLAN_MIN_DATA_QUALITY = 80
SURGE_PLAN_MAX_DATA_AGE_DAYS = A_SETUP_MAX_DATA_AGE_DAYS
A_SETUP_MIN_EARNINGS_DAYS = 5
# B-Digest (Aufgeladen) gatekeeper thresholds.
B_DIGEST_MAX_DIST_PIVOT_PCT = 3.0
# C-Ideen-Radar gatekeeper thresholds.
C_IDEAS_MIN_VOL_RATIO = 2.0
STAND = ""
REGIME = ""
BACKTEST = {}


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) and v == v else None


def de(v, nd=2):
    try:
        return f"{float(v):,.{nd}f}".replace(",", "X").replace(".", ",").replace("X", ".")
    except Exception:
        return "-"


def px(v, cur=""):
    n = 2 if (num(v) or 0) >= 1 else 3
    return f"{de(v, n)} {cur}".strip()


def day_return(s):
    for r in s.get("anomalyReasons") or []:
        m = re.search(r"Tag \+?(-?\d+)", str(r))
        if m:
            return float(m.group(1))
    return None


def liquid(s):
    av, p = num(s.get("avgVolume")), num(s.get("price"))
    return bool(av and p and av >= MIN_AVG_VOL and av * p >= MIN_TURNOVER)


def first_news(s):
    for n in s.get("news") or []:
        t = str((n or {}).get("title") or "").strip()
        if t:
            pre = "📨 " if str((n or {}).get("publisher") or "").startswith("Telegram") else ""
            return pre + t[:110]
    return ""


def earn_delta(s):
    """Tage bis zum Earnings-Datum (negativ = bereits gemeldet). Nutzt das echte Datum statt daysToEarnings,
    weil dieses Feld gestern gemeldete Zahlen als 0 ausweist."""
    ed = str(s.get("earningsDate") or "")[:10]
    try:
        d = datetime.strptime(ed, "%Y-%m-%d").date()
        return (d - datetime.now(timezone.utc).date()).days
    except Exception:
        d = s.get("daysToEarnings")
        return d if isinstance(d, int) else None


def e(x):
    return html.escape(str(x), quote=False)


def bar(pts, mx):
    return "▰" * int(pts) + "▱" * max(0, int(mx) - int(pts))


def head(icon, kind, s, p, cur):
    link = f'<a href="https://finance.yahoo.com/quote/{quote(str(s["ticker"]))}">Chart</a>'  # https Yahoo quote
    return f"{icon} <b>{e(kind)}</b>\n<b>{e(s.get('name') or s['ticker'])}</b> · <code>{e(s['ticker'])}</code>\n💰 <b>{e(px(p, cur))}</b> · {link}"


def vtext(v, grade=""):
    v = (v or "").strip()
    if not grade and v[:1] in ("🟢", "🟡", "🔴"):
        grade, v = v[0], v[1:].strip()
    hd, _, tail = v.partition(": ")
    if not tail:
        hd, tail = v, ""
    out = f"{grade} <b>{e(hd)}</b>"
    if tail:
        out += f"\n<i>{e(tail[:1].upper() + tail[1:])}</i>"
    return out


def qline(q):
    return f"Qualität <code>{bar(q.pts, q.max)}</code> <b>{q.pts}/{q.max}</b>\n✔ " + " · ".join(e(w) for w in q.why[:6])


def pre(rows):
    w = max(len(k) for k, _ in rows) + 2
    return "<pre>" + "\n".join(e(k.ljust(w) + v) for k, v in rows) + "</pre>"


def plan_rows(lo, hi, stop, target, cur):
    mid = (lo + hi) / 2.0
    risk = mid - stop
    if risk <= 0:
        return []
    crv = (target - mid) / risk
    entry = px(lo) if abs(hi - lo) < 1e-9 else px(lo) + " – " + px(hi)
    return [("Einstieg", entry), ("Stopp", px(stop)), ("Ziel", f"{px(target)}  (CRV 1:{de(crv, 1)})"),
            ("Risiko", f"{de(risk, 2)} {cur} je Aktie"),
            ("Menge", f"≈ {int(RISK_EXAMPLE // risk)} Stück bei {de(RISK_EXAMPLE, 0)} {cur} Risiko")]


def details(items):
    items = [x for x in items if x]
    return "<blockquote expandable>" + "\n".join(e(x) for x in items) + "</blockquote>" if items else ""


def foot(extra=""):
    return (f"⚠️ {e(extra)}\n" if extra else "") + f"<i>Stand {e(STAND)} · {e(FOOTER)}</i>"


def join(parts):
    return "\n\n".join(p for p in parts if p)


def action_line(s):
    """First line of every signal: Handeln / Warten / Kein Trade."""
    action = trade_action(s)
    mark = "🟢" if action.get("green") else ("🔴" if action.get("action") == "kein Trade" else "🟡")
    return f"{mark} <b>{e(action.get('label') or 'Warten')}</b>"


def with_action(s, parts):
    return [action_line(s)] + list(parts)



class Q:
    """Zählt bestätigende Merkmale. Das ist keine statistische Wahrscheinlichkeit, sondern eine Übereinstimmungszahl."""

    def __init__(self, maxpts):
        self.pts = 0
        self.max = maxpts
        self.why = []

    def add(self, pts, label):
        if pts > 0:
            self.pts += pts
            self.why.append(label)

    def ok(self):
        return self.max > 0 and self.pts / self.max >= MIN_QUALITY

    def line(self):
        return f"Qualität {self.pts}/{self.max}: " + ", ".join(self.why[:6])


def tg_point(s):
    """1 Punkt fuer eine frische Kanal-Meldung ohne negativen Tenor (Stichwort-Erkennung, Inhalt bleibt zu pruefen)."""
    try:
        if not s.get("tgNews") or s.get("tgNegative"):
            return 0
        ts = datetime.fromisoformat(str(s.get("tgNewsTs")))
        return 1 if (datetime.now(timezone.utc) - ts).total_seconds() <= 48 * 3600 else 0
    except Exception:
        return 0


def hist_line(sig, hz="h10"):
    try:
        row = (BACKTEST.get("signals") or {}).get(sig) or {}
        c = row.get(hz) or {}
        if (c.get("n") or 0) >= 20 and c.get("hit") is not None:
            lab = hz[1:] + " Tage"
            return f"Eigene Historie ({sig}, {lab}): Trefferquote {de(c['hit'], 0)} % bei {c['n']} Fällen, Ø {de(c.get('mean'), 1)} %"
    except Exception:
        pass
    return ""


def lt_line(s):
    a, d, c = num(s.get("athDistPct")), num(s.get("maxDD10y")), num(s.get("cagr10y"))
    parts = []
    if a is not None:
        parts.append(f"Abstand Allzeithoch {de(a, 0)} %")
    if d is not None:
        parts.append(f"Max-Drawdown 10 J. {de(d, 0)} %")
    if c is not None:
        parts.append(f"Rendite 10 J. {de(c, 1)} % p. a.")
    return "Langfrist: " + " · ".join(parts) if parts else ""


def eps_line(s):
    p = num(s.get("epsSurprisePct"))
    if p is None:
        return ""
    if abs(p) > 100:
        t = "Letzte Zahlen: deutlich " + ("über" if p > 0 else "unter") + " Schätzung (Abweichung über 100 %, kleine Basis)"
    else:
        t = f"Letzte Zahlen: {'+' if p >= 0 else ''}{de(p, 1)} % gegen Schätzung"
    b = s.get("epsBeats")
    if isinstance(b, int):
        t += f" · {b} von 4 Quartalen über Schätzung"
    return t


def beat_recent(s):
    p = num(s.get("epsSurprisePct"))
    per = str(s.get("epsSurprisePeriod") or "")[:10]
    try:
        age = (datetime.now(timezone.utc).date() - datetime.strptime(per, "%Y-%m-%d").date()).days
    except Exception:
        return False
    return p is not None and p >= 5.0 and age <= 130


def trend_text(s):
    p, a50, a200 = num(s.get("price")), num(s.get("sma50")), num(s.get("sma200"))
    if not p or not a50 or not a200:
        return None, ""
    if p > a50 and p > a200:
        return True, "Trend intakt (über SMA 50 und 200)"
    if p > a50:
        return False, "Trend gemischt (über SMA 50, unter SMA 200)"
    return False, "Gegen den Trend (unter SMA 50)"


def plan_line(label, lo, hi, stop, target, cur):
    entry_mid = (lo + hi) / 2.0
    risk = entry_mid - stop
    if risk <= 0:
        return [], None
    crv = (target - entry_mid) / risk
    entry = px(lo) if abs(hi - lo) < 1e-9 else px(lo) + "–" + px(hi)
    lines = [
        f"{label}: Einstieg {entry} · Stopp {px(stop)} · Ziel {px(target)} (CRV 1:{de(crv, 1)})",
        f"Risiko je Aktie {de(risk, 2)} {cur} → bei {de(RISK_EXAMPLE, 0)} {cur} Verlustrisiko ≈ {int(RISK_EXAMPLE // risk)} Stück",
    ]
    return lines, crv


def surge_alert(s, today):
    if s.get("anomalyLevel") not in ("Alarm", "Anomalie") or not liquid(s):
        return None
    vr = num(s.get("volRatio")) or 0.0
    dr = day_return(s)
    r5 = num(s.get("ret5d"))
    if vr < 2.5 or not ((dr is not None and dr >= 4) or (r5 is not None and r5 >= 8)):
        return None
    cur = s.get("currency") or ""
    p = num(s.get("price"))
    atr = num(s.get("atr14")) or ((num(s.get("atrPct")) or 0) / 100.0 * (p or 0))
    atrp = num(s.get("atrPct")) or 0.0
    av = num(s.get("avgVolume")) or 0.0
    d = earn_delta(s)
    earn_ahead = d is not None and d == 1
    earn_today = d is not None and d == 0
    earn_done = d is not None and -3 <= d < 0
    hot = (dr is not None and dr >= 20) or (r5 is not None and r5 >= 35)
    trend_ok, trend_txt = trend_text(s)
    daytrade = atrp >= 3.0 and av >= 1_000_000 and vr >= 3.0

    rs3m = num(s.get("rs3m"))
    sma50 = num(s.get("sma50"))
    mixed_ok = bool(p and sma50 and p > sma50 and rs3m is not None and rs3m > 0)
    if earn_ahead:
        grade, verdict = "🔴", ""
    elif hot:
        grade, verdict = "🔴", ""
    elif earn_today:
        grade, verdict = "🟡", "Nur beobachten: Earnings heute, erst prüfen, ob schon gemeldet"
    elif (trend_ok or mixed_ok) and vr >= 2.5 and (dr or 0) <= 18:
        grade, verdict = "🟢", "Kandidat: erst auf Rücksetzer oder Bestätigung warten, nicht beim Hoch kaufen"
    else:
        grade, verdict = "🟡", "Nur beobachten: noch kein sauberer Einstieg"
    if grade == "🔴":
        return None
    q = Q(11)
    q.add(2 if trend_ok else (1 if mixed_ok else 0), "Trend intakt" if trend_ok else "Kurs über SMA 50")
    q.add(2 if vr >= 5 else (1 if vr >= 3 else 0), f"Volumen {de(vr, 1)}x")
    q.add(1 if earn_done else 0, "Earnings-Katalysator")
    q.add(1 if (rs3m is not None and rs3m >= 10) else 0, "starke relative Stärke")
    q.add(1 if first_news(s) else 0, "News vorhanden")
    q.add(1 if (r5 is not None and 8 <= r5 <= 25) else 0, "nicht überdehnt")
    q.add(1 if av >= 1_000_000 else 0, "hohe Liquidität")
    q.add(1 if beat_recent(s) else 0, "Zahlen über Schätzung")
    q.add(tg_point(s), "frische Kanal-Meldung")
    if not q.ok():
        return None

    bits = []
    if dr is not None:
        bits.append(f"Tag +{de(dr, 0)} %")
    if r5 is not None:
        bits.append(f"5 Tage {de(r5, 1)} %")
    bits.append(f"Volumen {de(vr, 1)}x")

    theme_eff = (
        (s.get("temporaryTheme") or {}).get("theme")
        if isinstance(s.get("temporaryTheme"), dict)
        else None
    ) or s.get("themePrimary")

    parts = [head("🚀", "ANSTIEG", s, p, cur), vtext(verdict, grade), "📈 " + " · ".join(bits), qline(q)]

    setup_state = str(s.get("setupState") or "").strip().lower()
    rsi = s.get("rsi") or (s.get("indicators") or {}).get("rsi")
    earnings_days = d
    neg_hard = bool((s.get("catalystAssessment") or {}).get("negativeHard"))
    # dataQuality is a number in data.json, not an object with score/isFresh.
    dq_score = num(s.get("dataQuality"))
    is_fresh = _data_fresh(s)
    action = trade_action(s)

    can_plan = (
        bool(p)
        and bool(atr)
        and action.get("action") == "handeln"
        and action.get("green")
        and not neg_hard
        and is_fresh
        and dq_score is not None
        and dq_score >= SURGE_PLAN_MIN_DATA_QUALITY
        and (earnings_days is None or earnings_days > 5)
        and (rsi is None or rsi < 72)
        and not s.get("lastBarIncomplete")
    )

    box = s.get("decisionBox") if isinstance(s.get("decisionBox"), dict) else None
    if can_plan and box:
        lo, hi = num(box.get("entryZoneLow")), num(box.get("entryZoneHigh"))
        stop = num(box.get("stop"))
        targets = [t for t in (box.get("targets") or []) if isinstance(t, dict) and num(t.get("price")) is not None]
        target = num(targets[0].get("price")) if targets else None
        rows = plan_rows(lo, hi, stop, target, cur) if None not in (lo, hi, stop, target) else []
        if rows:
            parts.append("<b>Plan aus Entscheidungsbox</b>\n" + pre(rows))
            parts.append(f"⛔ Ungültig unter {e(px(stop))} (Schlusskurs)")
        else:
            parts.append("ℹ️ Kein direkter Einstiegsplan (Entscheidungsbox ohne vollständigen Plan)")
    elif not box:
        parts.append("ℹ️ Legacy, kein Plan")
    else:
        parts.append("ℹ️ Kein direkter Einstiegsplan (nur Beobachtung)")

    det = []
    if theme_eff:
        det.append(f"🏷 Thema: {theme_eff}")
    if eps_line(s):
        det.append("🧾 " + eps_line(s))
    if earn_done:
        det.append("🗓 Quartalszahlen bereits gemeldet: Der Anstieg ist vermutlich die Reaktion, das Gap-Risiko ist vorbei.")
    if trend_txt:
        det.append("📐 " + trend_txt)
    det.append(("⚡ Daytrade möglich (hohe Schwankung, viel Volumen)" if daytrade else "⏱ Eher Swing, für Daytrade zu wenig Schwankung oder Volumen") + f" · Ø-Vol. {de(av / 1e6, 2)} Mio.")
    if s.get("stocktwitsTrending") or s.get("wsbTrend"):
        det.append("🔥 Social-Trend aktiv (Stocktwits/WSB), Hype-Risiko")
    if d is not None and 2 <= d <= 7:
        det.append(f"🗓 Earnings in {d} Tagen")
    n = first_news(s)
    if n:
        det.append("📰 " + n)
    h = hist_line("Anomalie-Alarm", "h5")
    if h:
        det.append("📜 " + h)

    parts += [details(det), foot()]
    prio = 30 + q.pts * 2 + (3 if action.get("green") else 0) - (15 if not can_plan else 0)
    return {
        "key": f"surge|{s['ticker']}|{today}",
        "prio": prio,
        "text": join(with_action(s, parts)),
        "stock": s,
        "kind": "surge",
        "actionable": can_plan,
    }

def swing_alert(s, week):
    if s.get("rating") != "kaufen" or not liquid(s) or s.get("cashBurn"):
        return None
    box = s.get("decisionBox") if isinstance(s.get("decisionBox"), dict) else None
    rr = num((box or {}).get("crvTarget1")) if box else None
    tech, dist, rsi = num(s.get("techscore")), num(s.get("distBuyZone1Pct")), num(s.get("rsi"))
    p = num(s.get("price"))
    if box:
        zlo, zhi, stop = num(box.get("entryZoneLow")), num(box.get("entryZoneHigh")), num(box.get("stop"))
    else:
        zlo = zhi = stop = None
    if None in (tech, dist, rsi, p):
        return None
    if not box:
        # Legacy rows may still be ranked for observation, but never as a plan.
        rr = None
    elif rr is None or zlo is None or zhi is None or stop is None:
        return None
    d = earn_delta(s)
    if (box and rr < 2.0) or tech < 65 or not (-8.0 <= dist <= 2.0) or rsi > 65:
        return None
    if d is not None and 0 <= d <= 7:
        return None
    cur = s.get("currency") or ""
    if not box:
        grade, verdict = "🟡", "Legacy, kein Plan"
    elif zlo <= p <= zhi * 1.005:
        grade, verdict = "🟢", "Einstieg jetzt möglich: Kurs liegt in der Kaufzone (gestaffelt kaufen)"
    elif p > zhi:
        grade, verdict = "🟡", f"Fast so weit: Limit-Order bei {px(zhi)} setzen, nicht höher kaufen"
    else:
        grade, verdict = "🟡", "Unter der Kaufzone: erst Rückeroberung der Zone abwarten, nicht nachkaufen"
    q = Q(10)
    q.add(2 if grade == "🟢" else 0, "Kurs in der Kaufzone")
    q.add(1 if tech >= 80 else 0, f"Tech {de(tech, 0)}")
    q.add(1 if (num(s.get("fundascore")) or 0) >= 60 else 0, "solide Qualität")
    q.add(1 if (rr or 0) >= 3 else 0, f"CRV 1:{de(rr, 1)}" if rr is not None else "CRV aus Entscheidungsbox fehlt")
    q.add(1 if 40 <= rsi <= 60 else 0, "RSI neutral")
    q.add(1 if s.get("sma50Rising") else 0, "SMA 50 steigt")
    q.add(1 if (num(s.get("totalscore")) or 0) >= 75 else 0, "hoher Gesamtscore")
    q.add(1 if beat_recent(s) else 0, "Zahlen über Schätzung")
    q.add(tg_point(s), "frische Kanal-Meldung")
    if not q.ok():
        return None
    ladder = s.get("targetLadder") or []
    target = num(ladder[0].get("price")) if ladder else None
    if target is None:
        sz = s.get("sellZoneMid")
        target = num(sz) if num(sz) else None
    analyst_high = num(s.get("targetHigh"))
    if target and analyst_high and target > analyst_high:
        target = analyst_high
    action = trade_action(s)
    if action.get("green"):
        grade, verdict = "🟢", "Handeln nur laut Entscheidungsbox"
    elif not box:
        grade, verdict = "🟡", "Legacy, kein Plan"
    else:
        grade, verdict = "🟡", action.get("label") or "Warten"
    parts = [head("🎯", "SWING-SETUP", s, p, cur), vtext(verdict, grade),
             f"📊 {e(s.get('setuplabel') or 'Setup')} · Tech <b>{de(tech, 0)}</b> · Funda <b>{de(s.get('fundascore'), 0)}</b> · RSI <b>{de(rsi, 0)}</b>",
             qline(q)]
    if box and action.get("action") == "handeln":
        blo, bhi, bstop = num(box.get("entryZoneLow")), num(box.get("entryZoneHigh")), num(box.get("stop"))
        targets = [t for t in (box.get("targets") or []) if isinstance(t, dict) and num(t.get("price")) is not None]
        btarget = num(targets[0].get("price")) if targets else None
        rows = plan_rows(blo, bhi, bstop, btarget, cur) if None not in (blo, bhi, bstop, btarget) else []
        if rows:
            parts.append("<b>Plan aus Entscheidungsbox</b>\n" + pre(rows))
            parts.append(f"⛔ Ungültig unter {e(px(bstop))} (Schlusskurs)\n⏱ Haltedauer: {e(s.get('swingDays') or 'einige Tage bis Wochen')}")
        else:
            parts.append("ℹ️ Entscheidungsbox ohne vollständigen Plan")
    elif not box:
        parts.append("ℹ️ Legacy, kein Plan")
    else:
        parts.append("ℹ️ Kein Plan: Aktion ist nicht Handeln")
    det = []
    if eps_line(s):
        det.append("🧾 " + eps_line(s))
    if lt_line(s):
        det.append("🏔 " + lt_line(s))
    n = first_news(s)
    if n:
        det.append("📰 " + n)
    if d is not None and 8 <= d <= 30:
        det.append(f"🗓 Nächste Earnings in {d} Tagen")
    h = hist_line("Kaufsignal", "h10")
    if h:
        det.append("📜 " + h)
    parts += [details(det), foot()]
    prio = 20 + q.pts * 2 + (3 if grade == "🟢" else 0)
    return {"key": f"swing|{s['ticker']}|{week}", "prio": prio, "text": join(with_action(s, parts)), "stock": s, "kind": "swing"}


def charged_alert(s, week):
    if s.get("buildupLevel") != "Aufgeladen" or not liquid(s):
        return None
    dp, pivot, p = num(s.get("buildupDistPivotPct")), num(s.get("buildupPivot")), num(s.get("price"))
    if dp is None or dp > 3.0 or not pivot or not p:
        return None
    cur = s.get("currency") or ""
    atr = num(s.get("atr14")) or 0.0
    q = Q(8)
    q.add(2 if (num(s.get("buildupScore")) or 0) >= 6 else 0, "starke Verdichtung")
    q.add(1 if dp <= 1.5 else 0, "sehr nah an der Marke")
    q.add(1 if (num(s.get("buildupDays")) or 0) >= 10 else 0, "lange Enge")
    q.add(1 if (p > (num(s.get("sma50")) or 1e18) and p > (num(s.get("sma200")) or 1e18)) else 0, "Trend intakt")
    q.add(1 if (num(s.get("avgVolume")) or 0) >= 1_000_000 else 0, "hohe Liquidität")
    q.add(1 if (num(s.get("rs3m")) or 0) > 0 else 0, "relative Stärke")
    q.add(tg_point(s), "frische Kanal-Meldung")
    if not q.ok():
        return None
    reasons = ", ".join((s.get("buildupReasons") or [])[:3])
    parts = [head("⚡", "AUSBRUCH-KANDIDAT", s, p, cur),
             vtext("🟡 Heute nichts kaufen: Kursalarm setzen und auf den Ausbruch warten"),
             f"📊 Seit {e(s.get('buildupDays') or '?')} Tagen enge Spanne · Marke <b>{e(px(pivot))}</b> nur {de(dp, 1)} % entfernt",
             qline(q)]
    box = s.get("decisionBox") if isinstance(s.get("decisionBox"), dict) else None
    action = trade_action(s)
    if not box:
        parts.append("ℹ️ Legacy, kein Plan")
    elif action.get("action") == "handeln":
        lo, hi, stop = num(box.get("entryZoneLow")), num(box.get("entryZoneHigh")), num(box.get("stop"))
        targets = [t for t in (box.get("targets") or []) if isinstance(t, dict) and num(t.get("price")) is not None]
        target = num(targets[0].get("price")) if targets else None
        rows = plan_rows(lo, hi, stop, target, cur) if None not in (lo, hi, stop, target) else []
        if rows:
            parts.append("<b>Plan aus Entscheidungsbox</b>\n" + pre(rows))
        else:
            parts.append("ℹ️ Entscheidungsbox ohne vollständigen Plan")
    else:
        parts.append("ℹ️ Kein Plan: Aktion ist nicht Handeln")
    parts.append("🔔 Bedingung: Schlusskurs über der Marke und Volumen mindestens 1,5x des Schnitts. Ohne Volumen oft Fehlausbruch.")
    d = earn_delta(s)
    if d is not None and 0 <= d <= 7:
        parts.append(f"⚠️ Earnings in {d} Tagen")
    det = []
    if reasons:
        det.append("🔎 " + reasons)
    h = hist_line("Aufgeladen", "h10")
    if h:
        det.append("📜 " + h)
    parts += [details(det), foot()]
    return {"key": f"charged|{s['ticker']}|{week}", "prio": 10 + q.pts * 2, "text": join(with_action(s, parts)), "stock": s, "kind": "charged"}


def short_alert(s, week):
    if not s.get("isShortCandidate") or not liquid(s):
        return None
    box = s.get("decisionBox") if isinstance(s.get("decisionBox"), dict) else None
    p = num(s.get("price"))
    if box and str(box.get("direction") or "") == "short":
        zlo, zhi, stop = num(box.get("entryZoneLow")), num(box.get("entryZoneHigh")), num(box.get("stop"))
        targets = [t for t in (box.get("targets") or []) if isinstance(t, dict) and num(t.get("price")) is not None]
        tgt = num(targets[0].get("price")) if targets else None
        rr = num(box.get("crvTarget1"))
        if None in (zlo, zhi, stop, tgt, rr) or rr < 2.0:
            return None
    else:
        zlo = zhi = stop = tgt = rr = None
    if p is None:
        return None
    sf = num(s.get("shortFloatPct"))
    d = earn_delta(s)
    if (sf is not None and sf >= 15.0) or (d is not None and 0 <= d <= 7):
        return None
    if s.get("stocktwitsTrending") or s.get("wsbTrend") or s.get("newsCatalyst"):
        return None
    cur = s.get("currency") or ""
    tech = num(s.get("techscore")) or 50
    rs3m = num(s.get("rs3m"))
    q = Q(9)
    q.add(2 if tech <= 25 else (1 if tech <= 35 else 0), "sehr schwacher Trend")
    q.add(1 if (rs3m is not None and rs3m <= -10) else 0, "klar schwächer als der Markt")
    q.add(1 if (rr or 0) >= 3 else 0, f"CRV 1:{de(rr, 1)}" if rr is not None else "CRV aus Entscheidungsbox fehlt")
    q.add(1 if s.get("shortSetup") == "Breakdown-Short" else 0, "Breakdown bestätigt")
    q.add(1 if (sf is not None and sf < 10) else 0, "geringe Short-Quote")
    q.add(1 if (num(s.get("fundascore")) or 100) <= 50 else 0, "schwache Fundamentaldaten")
    q.add(1 if (num(s.get("avgVolume")) or 0) >= 1_000_000 else 0, "hohe Liquidität")
    q.add(1 if REGIME == "Risk-Off" else 0, "Markt im Risk-Off")
    if not q.ok():
        return None
    action = trade_action(s)
    if not box:
        verdict = "🟡 Legacy, kein Plan"
    elif zlo is not None and p >= zlo:
        verdict = f"🟡 Short-Idee, noch nicht am Einstieg: erst bei {px(zlo)}–{px(zhi)} prüfen, nie in einen Anstieg hinein verkaufen"
    else:
        verdict = "🟡 Kurs liegt unter der Short-Zone: nicht nachverkaufen, auf einen Rücklauf in die Zone warten"
    parts = [head("🔻", "SHORT-SETUP", s, p, cur), vtext(verdict),
             f"📊 {e(s.get('shortSetup') or 'Short-Setup')} · Tech <b>{de(s.get('techscore'), 0)}</b> (schwacher Trend) · Funda <b>{de(s.get('fundascore'), 0)}</b>",
             qline(q)]
    if box and action.get("action") == "handeln" and None not in (zlo, zhi, stop, tgt):
        entry = (zlo + zhi) / 2.0
        risk = stop - entry
        if risk <= 0:
            return None
        rows = [("Einstieg", f"{px(zlo)} – {px(zhi)}"), ("Stopp", px(stop)), ("Ziel", f"{px(tgt)}  (CRV 1:{de(rr, 1)})"),
                ("Risiko", f"{de(risk, 2)} {cur} je Aktie"),
                ("Menge", f"≈ {int(RISK_EXAMPLE // risk)} Stück bei {de(RISK_EXAMPLE, 0)} {cur} Risiko")]
        parts.append("<b>Plan aus Entscheidungsbox</b>\n" + pre(rows))
        parts.append(f"⛔ Ungültig über {e(px(stop))} (Schlusskurs) · Short-Quote {e(de(sf, 1) + ' %' if sf is not None else 'unbekannt')}")
    elif not box:
        parts.append("ℹ️ Legacy, kein Plan")
    else:
        parts.append("ℹ️ Kein Plan: Aktion ist nicht Handeln")
    if s.get("stopInsideGap"):
        parts.append("⚠️ Der Stopp liegt innerhalb üblicher Kurslücken, der Verlust kann größer ausfallen.")
    det = []
    if lt_line(s):
        det.append("🏔 " + lt_line(s))
    n = first_news(s)
    if n:
        det.append("📰 " + n)
    h = hist_line("Short-Kandidat", "h10")
    if h:
        det.append("📜 " + h)
    parts += [details(det), foot("Short-Verluste sind theoretisch unbegrenzt.")]
    prio = 15 + q.pts * 2
    return {"key": f"short|{s['ticker']}|{week}", "prio": prio, "text": join(with_action(s, parts)), "stock": s, "kind": "short"}


def decision_liquid(s):
    av, p = num(s.get("avgVolume")), num(s.get("price"))
    return bool(av and p and av >= DECISION_MIN_AVG_VOL and av * p >= DECISION_MIN_TURNOVER)


def decision_alert(s, week):
    """Authoritative decision-box alert; watch/extended is never a buy signal."""
    box = s.get("decisionBox") if isinstance(s.get("decisionBox"), dict) else {}
    state = str(box.get("setupState") or s.get("setupState") or "")
    if not box or (not box.get("actionable") and state not in DECISION_ALERT_STATES):
        return None
    if not decision_liquid(s):
        return None
    if not box.get("actionable"):
        conviction = num(s.get("conviction_score")) or 0
        if state in ("extended", "fehlausbruch"):
            if not s.get("is_core") and conviction < DECISION_EXTENDED_MIN_CONVICTION:
                return None
        elif state == "ausbruch_unbestaetigt":
            if conviction < DECISION_WATCH_MIN_CONVICTION or (num(s.get("volRatio")) or 0) < DECISION_UNCONFIRMED_MIN_VOL_RATIO:
                return None
        else:
            entry_high = num(box.get("entryZoneHigh"))
            price = num(s.get("price"))
            entry_dist = abs(price / entry_high - 1.0) * 100.0 if price and entry_high else 999
            hard_catalyst = (box.get("catalyst") or {}).get("strength") == "hard"
            if conviction < DECISION_WATCH_MIN_CONVICTION and not hard_catalyst:
                return None
            if entry_dist > DECISION_WATCH_MAX_ENTRY_DIST_PCT and not s.get("is_core"):
                return None
    cur = s.get("currency") or ""
    p = num(s.get("price"))
    actionable = bool(box.get("actionable"))
    icon = "🟢" if actionable else ("🔴" if state in ("extended", "fehlausbruch") else "🟡")
    entry_low, entry_high = num(box.get("entryZoneLow")), num(box.get("entryZoneHigh"))
    if entry_low is not None and entry_high is not None and abs(entry_high - entry_low) > 1e-9:
        entry_text = f"{px(entry_low)} – {px(entry_high)} {cur}".strip()
    elif entry_low is not None:
        entry_text = f"{px(entry_low)} {cur}".strip()
    else:
        entry_text = "—"
    targets = [t for t in (box.get("targets") or []) if isinstance(t, dict) and num(t.get("price")) is not None]
    rows = [
        ("Entscheidung", str(box.get("decision") or "Beobachten")),
        ("Setup", str(box.get("setupLabel") or s.get("setupStateLabel") or state)),
        ("Bestätigung", str(box.get("confirmation") or "—")),
        ("Einstieg/Trigger", entry_text),
        ("Trigger-Bedingung", str(box.get("trigger") or box.get("conversionCondition") or "—")),
        ("Invalidierung", f"{px(box.get('invalidation'))} {cur}".strip()),
        ("Stopp", f"{px(box.get('stop'))} {cur} · {de(box.get('stopDistAtr'), 2)} ATR · {de(box.get('stopDistPct'), 1)} %"),
    ]
    if targets:
        rows.append(("Ziel 1", f"{targets[0].get('label') or 'Struktur'} {px(targets[0].get('price'))} {cur} · CRV 1:{de(box.get('crvTarget1'), 2)}"))
    if len(targets) > 1:
        rows.append(("Ziel 2", f"{targets[1].get('label') or 'Struktur'} {px(targets[1].get('price'))} {cur} · CRV 1:{de(box.get('crvTarget2'), 2)}"))
    if box.get("sharesPer100Risk") is not None:
        rows.append(("Risiko", f"max. {de(box.get('riskPctDepot'), 1)} % Depot · ≈ {box.get('sharesPer100Risk')} Stück je 100 {cur} Risiko"))
    action = trade_action(s)
    icon = "🟢" if action.get("green") else ("🔴" if action.get("action") == "kein Trade" else "🟡")
    parts = [action_line(s), head(icon, "ENTSCHEIDUNG", s, p, cur), "<b>Entscheidungsbox</b>\n" + pre(rows)]
    blockers = [str(x) for x in (box.get("blockers") or []) if x]
    warnings = [str(x) for x in (box.get("warnings") or []) if x]
    if blockers:
        parts.append("⛔ <b>Blocker:</b> " + e(" · ".join(blockers[:5])))
    if warnings:
        parts.append("⚠️ " + e(" · ".join(warnings[:4])))
    catalyst = box.get("catalyst") if isinstance(box.get("catalyst"), dict) else {}
    context = []
    if catalyst.get("strength") and catalyst.get("strength") != "none":
        context.append(f"Katalysator {catalyst.get('strength')}/{catalyst.get('category')} ({catalyst.get('direction')})")
    theme = s.get("themeEffective") or (s.get("temporaryTheme") or {}).get("theme") or s.get("themePrimary")
    if theme:
        context.append("Thema: " + str(theme))
    if box.get("regime"):
        context.append("Regime: " + str(box.get("regime")))
    if s.get("dataQuality") is not None:
        context.append(f"Datenqualität {s.get('dataQuality')} %")
    if box.get("shortHistory"):
        context.append(f"kurze Historie ({box.get('historyBars') or '?'} Kerzen)")
    if context:
        parts.append("🧭 " + e(" · ".join(context)))
    parts.append(foot(str(box.get("note") or "Paper-/Beobachtungslogik, kein bewiesener Edge.")))
    conv = num(s.get("conviction_score")) or 0
    if actionable:
        prio = 80 + conv / 10.0
    elif state in ("ausbruch_bestaetigt", "pullback_aktiv", "rueckeroberung"):
        prio = 65 + conv / 10.0
    elif state in ("vor_huerde", "basis_aufbau", "box_ausbruch_watch", "retest_watch"):
        prio = 50 + conv / 10.0
    elif state == "extended":
        prio = 42 + conv / 10.0
    else:
        prio = 38 + conv / 10.0
    return {"key": f"decision|{s['ticker']}|{state}|{week}", "prio": prio,
            "text": join(parts), "stock": s, "kind": "decision"}
    # parts already start with the action line


def cap_signals(signals, limit):
    """Apply per-kind caps after sent-filtering so one category cannot flood a run."""
    selected, counts = [], {}
    for alert in sorted(signals, key=lambda a: -a.get("prio", 0)):
        kind = str(alert.get("kind") or "generic")
        cap_kind = "generic" if kind.startswith("generic") else kind
        cap = ALERT_KIND_CAPS.get(cap_kind, 1)
        if counts.get(cap_kind, 0) >= cap:
            continue
        counts[cap_kind] = counts.get(cap_kind, 0) + 1
        selected.append(alert)
        if len(selected) >= limit:
            break
    return selected


def effective_theme_of(s):
    return (s.get("themeEffective") or (s.get("temporaryTheme") or {}).get("theme")
            or s.get("themePrimary") or "")


def is_penny_stock(s):
    price = num((s or {}).get("price"))
    return bool(price is not None and price < PENNY_STOCK_MAX_PRICE)


def has_opinion_catalyst(s):
    """Opinion/aggregator news is context only and never triggers a push."""
    box = (s or {}).get("decisionBox") or {}
    strengths = {
        str((s or {}).get("catalystStrength") or ""),
        str(((s or {}).get("catalystAssessment") or {}).get("strength") or ""),
        str((box.get("catalyst") or {}).get("strength") or ""),
    }
    return OPINION_CATALYST_STRENGTH in strengths


def market_line(data):
    """One-line market-regime/SPY-gamma header that tops every push."""
    data = data if isinstance(data, dict) else {}
    breadth = data.get("breadth") or {}
    parts = [str(data.get("market_regime") or data.get("marketRegime") or "Regime unbekannt")]
    if breadth.get("above50") is not None:
        parts.append(f"{breadth.get('above50')} % über SMA50")
    if breadth.get("above200") is not None:
        parts.append(f"{breadth.get('above200')} % über SMA200")
    spy = (data.get("gexProxy") or {}).get("SPY") or {}
    if spy.get("gammaFlipValid") and spy.get("gammaFlipApprox") is not None:
        parts.append(f"SPY-Gamma-Flip ≈ {spy.get('gammaFlipApprox')}")
    elif spy:
        parts.append("SPY-Gamma-Flip ungültig")
    if data.get("updated_at"):
        parts.append(f"Stand {data.get('updated_at')}")
    return "📍 Marktlage: " + " · ".join(parts)


def _data_fresh(s, now=None):
    last = str((s or {}).get("lastBarDate") or "")[:10]
    if not last:
        return False
    try:
        age = ((now or datetime.now(timezone.utc)).date()
               - datetime.strptime(last, "%Y-%m-%d").date()).days
    except Exception:
        return False
    return 0 <= age <= A_SETUP_MAX_DATA_AGE_DAYS


def a_setup_gate(s, now=None):
    """A-Setup (Trigger-Ready): confirmed breakout/reclaim, all gates green."""
    s = s or {}
    box = s.get("decisionBox") or {}
    state = str(box.get("setupState") or s.get("setupState") or "")
    crv = num(box.get("crvTarget1")) or num(box.get("crvTarget1Raw")) or num(s.get("crvTarget1")) or 0
    catalyst = box.get("catalyst") or {}
    negative_hard = bool(
        (s.get("catalystAssessment") or {}).get("negativeHard")
        or (catalyst.get("strength") == "hard" and catalyst.get("direction") == "negative")
        or s.get("negativeHard"))
    earnings_days = earn_delta(s)
    reasons = []
    # P0: Sofort-Push nur fuer wirklich handelbare Boxen ohne Blocker.
    if not box.get("actionable"):
        reasons.append("nicht handelbar")
    if box.get("blockers"):
        reasons.append("Blocker: " + "; ".join(str(b) for b in box.get("blockers") or []))
    if state not in A_SETUP_STATES:
        reasons.append("Setup-Zustand")
    if state == "extended" or s.get("extended") or s.get("extendedGeneral"):
        reasons.append("Extended")
    if crv < A_SETUP_MIN_CRV:
        reasons.append("CRV")
    if (num(s.get("dataQuality")) or 0) < A_SETUP_MIN_DATA_QUALITY:
        reasons.append("Datenqualität")
    if not _data_fresh(s, now=now):
        reasons.append("Daten nicht frisch")
    if earnings_days is not None and earnings_days <= A_SETUP_MIN_EARNINGS_DAYS:
        reasons.append("Earnings")
    if negative_hard:
        reasons.append("negativer harter Katalysator")
    return (not reasons, reasons)


def b_digest_gate(s):
    """B-Digest (Aufgeladen): tight buildup near pivot with OBV/CMF inflow."""
    s = s or {}
    if s.get("buildupLevel") != "Aufgeladen":
        return False, ["kein Aufgeladen"]
    dist = num(s.get("buildupDistPivotPct"))
    reasons = []
    if dist is None or dist > B_DIGEST_MAX_DIST_PIVOT_PCT:
        reasons.append("Pivot-Abstand")
    flow = " ".join(str(x) for x in (s.get("buildupReasons") or []))
    if not ("OBV steigt" in flow or "CMF" in flow or "Geldzufluss" in flow):
        reasons.append("kein OBV/CMF-Zufluss")
    if not liquid(s):
        reasons.append("Liquidität")
    return (not reasons, reasons)


def c_ideas_gate(s):
    """C-Ideen-Radar: hard catalyst or volume anomaly at a 52W high."""
    s = s or {}
    box = s.get("decisionBox") or {}
    catalyst = box.get("catalyst") or {}
    hard = (
        (str(s.get("catalystStrength") or "") == "hard"
         or str(catalyst.get("strength") or "") == "hard")
        and str(catalyst.get("direction") or s.get("catalystDirection") or "") != "negative"
        and not (s.get("catalystAssessment") or {}).get("negativeHard"))
    price, high52 = num(s.get("price")), num(s.get("high52w"))
    near_high = bool(price and high52 and price >= high52 * 0.99)
    anomaly_high = any("52W-Hoch" in str(x) for x in (s.get("anomalyReasons") or []))
    volume_anomaly = bool((num(s.get("volRatio")) or 0) >= C_IDEAS_MIN_VOL_RATIO
                          and (near_high or anomaly_high))
    reasons = []
    if not (hard or volume_anomaly):
        reasons.append("kein harter Katalysator/Volumen-Anomalie")
    if not liquid(s):
        reasons.append("Liquidität")
    if is_penny_stock(s):
        reasons.append("Penny-Stock")
    return (not reasons, reasons)


def push_type_of(alert):
    """sofort = A-Setup, abend = B-Digest, ideen = C-Ideen-Radar (else None)."""
    stock = alert.get("stock") or {}
    kind = str(alert.get("kind") or "")
    if not stock:
        return "ideen" if kind.startswith("generic") else None
    if a_setup_gate(stock)[0]:
        return "sofort"
    if b_digest_gate(stock)[0]:
        return "abend"
    if c_ideas_gate(stock)[0]:
        return "ideen"
    return None


def build_push_plan(signals, sent=None, market=""):
    """Group signals into push messages, honouring caps, blocks and dedupe.

    Returns message dicts {type, keys, alerts, text}; a message may only be
    marked sent via its underlying alert keys in telegram_sent.json.
    """
    sent = sent if isinstance(sent, dict) else {}
    groups = {"sofort": [], "abend": [], "ideen": []}
    for alert in sorted(signals or [], key=lambda a: -a.get("prio", 0)):
        if not alert.get("key") or alert["key"] in sent:
            continue  # Doppel-Alarm-Schutz über telegram_sent.json
        stock = alert.get("stock") or {}
        if stock and (is_penny_stock(stock) or has_opinion_catalyst(stock)):
            continue
        push_type = push_type_of(alert)
        if push_type:
            groups[push_type].append(alert)
    # A-Setups: highest CRV first, data quality as tie-break.
    def a_rank(alert):
        stock = alert.get("stock") or {}
        crv = num((stock.get("decisionBox") or {}).get("crvTarget1")) or 0
        return (-crv, -(num(stock.get("dataQuality")) or 0))
    groups["sofort"].sort(key=a_rank)
    plan = []
    for alert in groups["sofort"][:INSTANT_ALERT_MAX]:
        plan.append({"type": "sofort", "keys": [alert["key"]], "alerts": [alert],
                     "text": join([market, alert["text"]])})
    for push_type, cap, title in (("abend", EVENING_LIST_MAX, "🌙 <b>B-DIGEST (Aufgeladen)</b>"),
                                  ("ideen", IDEAS_BLOCK_MAX, "💡 <b>C-IDEEN-RADAR</b>")):
        chosen = groups[push_type][:cap]
        if not chosen:
            continue
        if len(chosen) == 1:
            plan.append({"type": push_type, "keys": [chosen[0]["key"]], "alerts": chosen,
                         "text": join([market, chosen[0]["text"]])})
        else:
            body = "\n\n— — —\n\n".join(a["text"] for a in chosen)
            plan.append({"type": push_type, "keys": [a["key"] for a in chosen],
                         "alerts": chosen, "text": join([market, title, body])})
    return plan


def build_signals():
    global STAND, REGIME, BACKTEST
    data = load_json(DATA_FILE, {})
    REGIME = str(data.get("market_regime") or data.get("marketRegime") or "") if isinstance(data, dict) else ""
    BACKTEST = load_json("backtest.json", {})
    stocks = data.get("stocks") if isinstance(data, dict) else []
    STAND = str(data.get("updated_at") or "") if isinstance(data, dict) else ""
    now = datetime.now(timezone.utc)
    today = now.strftime("%Y-%m-%d")
    week = now.strftime("%G-W%V")
    out = []
    decision_tickers = set()
    for s in stocks or []:
        if not isinstance(s, dict) or not s.get("ticker"):
            continue
        for a, b in (("tech_score", "techscore"), ("funda_score", "fundascore"), ("total_score", "totalscore"), ("setup_label", "setuplabel")):
            if a in s and b not in s:
                s[b] = s[a]
        try:
            decision = decision_alert(s, week)
        except Exception as exc:
            print(f"Entscheidung {s.get('ticker')} übersprungen: {type(exc).__name__}")
            decision = None
        if decision:
            out.append(decision)
            decision_tickers.add(str(s["ticker"]).upper())
            continue
        for fn, stamp in ((surge_alert, today), (swing_alert, week), (charged_alert, week), (short_alert, week)):
            try:
                a = fn(s, stamp)
            except Exception as exc:
                print(f"Signal {s.get('ticker')} übersprungen: {type(exc).__name__}")
                a = None
            if a:
                out.append(a)
    alerts = load_json(ALERTS_FILE, {})
    for a in (alerts.get("alerts") if isinstance(alerts, dict) else []) or []:
        if not isinstance(a, dict) or not a.get("key") or not a.get("text"):
            continue
        key_parts = str(a["key"]).split("|")
        category = key_parts[0] if key_parts else ""
        ticker = key_parts[1].upper() if len(key_parts) > 1 else ""
        if category in ("anomaly", "decision"):
            continue
        if ticker in decision_tickers and category in {
            "focus", "zone", "short", "breakout", "charged", "runner",
            "newhigh", "rsleader", "pullback", "hurdle",
        }:
            continue
        if int(a.get("prio", 0)) >= 4:
            stock = next((s for s in (stocks or []) if str(s.get("ticker") or "").upper() == ticker), None)
            prefix = action_line(stock) if stock else "🟡 <b>Warten</b>"
            body_line = e(str(a["text"]))
            out.append({"key": a["key"], "prio": 40 + int(a["prio"]),
                        "kind": f"generic:{category}",
                        "stock": stock,
                        "text": prefix + "\n" + ("🔔 " if int(a["prio"]) >= 5 else "📌 ") + body_line})
    return out


def redact_secrets(text):
    """Keep tokens out of logs. Telegram URLs embed the bot token."""
    raw = str(text or "")
    if TOKEN:
        raw = raw.replace(TOKEN, "[redacted]")
    return re.sub(r"bot[0-9]+:[A-Za-z0-9_-]+", "bot[redacted]", raw)


def post(text):
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    return requests.post(url, json={"chat_id": CHAT_ID, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True}, timeout=20)


def plain(text):
    return html.unescape(re.sub(r"<[^>]+>", "", text))


def send(text):
    if DRY_RUN:
        print("[DRY]\n" + plain(text) + "\n")
        return True
    try:
        resp = post(text)
        if resp.status_code == 429:
            time.sleep(5)
            resp = post(text)
        if resp.status_code == 400:
            print(f"Telegram HTML abgelehnt, sende Klartext: {redact_secrets(resp.text[:120])}")
            resp = requests.post(f"https://api.telegram.org/bot{TOKEN}/sendMessage",
                                 json={"chat_id": CHAT_ID, "text": plain(text)[:3900], "disable_web_page_preview": True}, timeout=20)
        if resp.status_code != 200:
            print(f"Telegram HTTP {resp.status_code}: {redact_secrets(resp.text[:150])}")
            return False
        return True
    except Exception as e:
        print(f"Telegram Fehler: {type(e).__name__}")
        return False


CHARTS = os.environ.get("TELEGRAM_CHARTS", "1") != "0"
ANALYSIS = os.environ.get("TELEGRAM_ANALYSIS", "1") != "0"


def make_chart(a):
    """PNG-Bytes der Chart-Karte oder None (ohne matplotlib/Daten laeuft alles als reiner Text weiter)."""
    if not CHARTS or not a.get("stock"):
        return None
    try:
        import chart_card
        ohlc = None if DRY_RUN else chart_card.fetch_ohlc(a["stock"]["ticker"])
        return chart_card.render(a["stock"], a["kind"], ohlc=ohlc)
    except Exception as ex:
        print(f"Chart übersprungen: {type(ex).__name__}: {str(ex)[:100]}")
        return None


def send_photo(png, caption):
    if DRY_RUN:
        print(f"[FOTO] {len(png)} Bytes · {caption}\n")
        return True
    try:
        resp = requests.post(f"https://api.telegram.org/bot{TOKEN}/sendPhoto",
                             data={"chat_id": CHAT_ID, "caption": caption[:1000]},
                             files={"photo": ("chart.png", png, "image/png")}, timeout=40)
        if resp.status_code != 200:
            print(f"Telegram Foto HTTP {resp.status_code}: {redact_secrets(resp.text[:120])}")
        return resp.status_code == 200
    except Exception as ex:
        print(f"Telegram Foto Fehler: {type(ex).__name__}")
        return False


def age_days(iso, now):
    try:
        return (now - datetime.fromisoformat(iso)).days
    except Exception:
        return 999


def save(sent):
    try:
        with open(SENT_FILE, "w", encoding="utf-8") as f:
            json.dump(sent, f, ensure_ascii=False, indent=1, sort_keys=True)
    except Exception as e:
        print(f"{SENT_FILE} nicht speicherbar: {e}")


def main():
    if not DRY_RUN and (not TOKEN or not CHAT_ID):
        print("Telegram: TELEGRAM_BOT_TOKEN oder TELEGRAM_CHAT_ID fehlt, übersprungen")
        return
    sent = load_json(SENT_FILE, {})
    if not isinstance(sent, dict):
        sent = {}
    now = datetime.now(timezone.utc)
    sent = {k: v for k, v in sent.items() if age_days(v, now) <= KEEP_DAYS}
    signals = build_signals()
    data = load_json(DATA_FILE, {})
    plan = build_push_plan(signals, sent, market=market_line(data))
    counts = {t: sum(1 for m in plan if m["type"] == t) for t in ("sofort", "abend", "ideen")}
    print(f"Telegram: {len(signals)} Signale · Push-Plan Sofort {counts['sofort']}/{INSTANT_ALERT_MAX}, "
          f"Abend {counts['abend']}, Ideen {counts['ideen']} (Dedupe über {SENT_FILE})")
    ok = 0
    for msg in plan:
        alerts = msg["alerts"]
        first = alerts[0]
        if msg["type"] == "sofort":
            png = make_chart(first)
            if png:
                lines = plain(first["text"]).split("\n")
                send_photo(png, lines[0] + " · " + (lines[1] if len(lines) > 1 else ""))
                time.sleep(0.6)
        text = msg["text"]
        if send(text if len(text) <= 3900 else text[:3900].rsplit("\n\n", 1)[0]):
            for a in alerts:
                if (ANALYSIS and msg["type"] == "sofort" and a.get("stock")
                        and a.get("kind") and a.get("kind") != "decision"):
                    try:
                        import analyse_vorlage
                        time.sleep(0.6)
                        send(analyse_vorlage.build(a["stock"], a["kind"], REGIME, STAND))
                    except Exception as ex:
                        print(f"Analyse übersprungen: {type(ex).__name__}: {str(ex)[:100]}")
                sent[a["key"]] = now.isoformat()
            ok += 1
        time.sleep(1.1)
    save(sent)
    print(f"Telegram: {ok} Meldungen gesendet")


def load_watch():
    for fname in ("watchlist.json", "alphapulse-watchlist-backup.json"):
        try:
            data = load_json(fname, None)
            lst = data.get("watchlist") if isinstance(data, dict) else data
            if isinstance(lst, list):
                return {str(x).upper() for x in lst if x}
        except Exception:
            pass
    return set()


NEWS_ALERT_MAX = int(os.environ.get("NEWS_ALERT_MAX", "3") or 3)
NEWS_ALERT_HOURS = float(os.environ.get("NEWS_ALERT_HOURS", "6") or 6)


def news_alerts():
    """Eilmeldungen aus dem Kanal zu Aktien auf Watchlist, Fokus-Liste oder Top-Picks."""
    data = load_json(DATA_FILE, {})
    inbox = (load_json("news_inbox.json", {}) or {}).get("items") or []
    stocks = {str(x.get("ticker")).upper(): x for x in (data.get("stocks") or []) if isinstance(x, dict)}
    stand = str(data.get("updated_at") or "")
    watch = load_watch()
    now = datetime.now(timezone.utc)
    out = []
    for it in sorted(inbox, key=lambda x: x.get("ts", ""), reverse=True):
        if not it.get("breaking") or not it.get("tickers"):
            continue
        try:
            if (now - datetime.fromisoformat(it["ts"])).total_seconds() > NEWS_ALERT_HOURS * 3600:
                continue
        except Exception:
            continue
        t = str(it["tickers"][0]).upper()
        st = stocks.get(t)
        if not st:
            continue
        if is_penny_stock(st) or has_opinion_catalyst(st):
            continue
        why = "Watchlist" if t in watch else ("Fokus-Liste" if st.get("is_core") else ("Top-Pick" if st.get("topPick") else ""))
        if not why:
            continue
        cur = st.get("currency") or ""
        url = str(it.get("url") or "")
        ttl = e(str(it.get("title") or "")[:200])
        if url.startswith("http"):
            ttl = f'<a href="{html.escape(url, quote=True)}">{ttl}</a>'
        lage = []
        box = st.get("decisionBox") if isinstance(st.get("decisionBox"), dict) else {}
        if box.get("decision"):
            lage.append(f"Entscheidung: {e(box.get('decision'))}")
            if box.get("confirmation"):
                lage.append(f"Bestätigung: {e(box.get('confirmation'))}")
            if box.get("trigger"):
                lage.append(f"Trigger: {e(box.get('trigger'))}")
        elif st.get("rating") or st.get("setup_label"):
            lage.append(f"{e(st.get('setup_label') or st.get('rating'))}")
        d = earn_delta(st)
        if d is not None and 0 <= d <= 7:
            lage.append(f"Earnings in {d} Tagen")
        dz = num(st.get("distBuyZone1Pct"))
        if dz is not None and st.get("rating") == "kaufen":
            lage.append("in der Kaufzone" if -1 <= dz <= 1 else f"{de(abs(dz), 1)} % {'über' if dz > 0 else 'unter'} der Kaufzone")
        rsi = num(st.get("rsi"))
        if rsi is not None:
            lage.append(f"RSI {de(rsi, 0)}")
        parts = [f"🚨 <b>EILMELDUNG</b> · {e(why)}",
                 head("📨", str(it.get("src") or "Kanal"), st, num(st.get("price")), cur).split("\n", 1)[1],
                 f"<b>{ttl}</b>" if not url.startswith("http") else ttl,
                 f"<i>{e(it.get('src') or '')}{(' · ' + e(it['domain'])) if it.get('domain') else ''} · {e(str(it.get('ts') or '')[:16].replace('T', ' '))} UTC</i>"]
        if lage:
            parts.append("🧭 " + " · ".join(lage))
        if is_neg(it):
            parts.append("⚠️ Der Titel enthält Stichwörter mit negativem Tenor (automatische Erkennung). Inhalt selbst prüfen.")
        parts.append(f"<i>Meldung aus dem Kanal, nicht geprüft · {e(FOOTER)}</i>")
        out.append({"key": f"tgnews|{it['id']}|{t}", "prio": 90, "text": join(parts), "stock": st, "kind": "tgnews"})
    return out


def is_neg(it):
    try:
        import channel_news
        return channel_news.is_negative(it)
    except Exception:
        return False


def main_news():
    if not DRY_RUN and (not TOKEN or not CHAT_ID):
        print("Eilmeldungen: Token oder Chat-ID fehlt, übersprungen")
        return
    sent = load_json(SENT_FILE, {})
    sent = sent if isinstance(sent, dict) else {}
    now = datetime.now(timezone.utc)
    sent = {k: v for k, v in sent.items() if age_days(v, now) <= KEEP_DAYS}
    todo = [a for a in news_alerts() if a["key"] not in sent]
    print(f"Eilmeldungen: {len(todo)} neue, sende höchstens {NEWS_ALERT_MAX}")
    market = market_line(load_json(DATA_FILE, {}))
    ok = 0
    for a in todo[:NEWS_ALERT_MAX]:
        text = join([market, a["text"]])
        if send(text if len(text) <= 3900 else text[:3900].rsplit("\n\n", 1)[0]):
            sent[a["key"]] = now.isoformat()
            ok += 1
        time.sleep(1.1)
    save(sent)
    print(f"Eilmeldungen: {ok} gesendet")


if __name__ == "__main__":
    try:
        main_news() if "--news" in sys.argv else main()
    except Exception as e:
        print(f"Telegram übersprungen: {e!r}")
    sys.exit(0)
