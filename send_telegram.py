import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone

import requests

DATA_FILE = "data.json"
ALERTS_FILE = "alerts.json"
SENT_FILE = "telegram_sent.json"
MAX_PER_RUN = int(os.environ.get("TELEGRAM_MAX_PER_RUN", "8") or 8)
RISK_EXAMPLE = float(os.environ.get("TELEGRAM_RISK_EXAMPLE", "100") or 100)
KEEP_DAYS = 21
TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
DRY_RUN = os.environ.get("TELEGRAM_DRY_RUN", "") == "1"

MIN_AVG_VOL = 500_000
MIN_TURNOVER = 2_000_000.0
FOOTER = "Kein Anlagerat. Eigene Prüfung im Chart nötig."
STAND = ""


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
            return t[:110]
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

    lines = [f"🚀 ANSTIEG · {s.get('name') or s['ticker']} ({s['ticker']}) {px(p, cur)}", f"{grade} {verdict}"]
    why = []
    if dr is not None:
        why.append(f"Tag +{de(dr, 0)} %")
    if r5 is not None:
        why.append(f"5 Tage {de(r5, 1)} %")
    why.append(f"Volumen {de(vr, 1)}x")
    lines.append("Warum: " + " · ".join(why))
    if earn_done:
        lines.append("Anlass: Quartalszahlen bereits gemeldet, der Anstieg ist vermutlich die Reaktion. Das Gap-Risiko ist vorbei, danach folgen oft Rücksetzer oder Fortsetzung")
    if trend_txt:
        lines.append(trend_txt)
    if p and atr and grade != "🔴":
        lo, hi = p - 1.0 * atr, p - 0.5 * atr
        stop = lo - 0.5 * atr
        target = (lo + hi) / 2.0 + 2.0 * ((lo + hi) / 2.0 - stop)
        pl, _ = plan_line("Plan bei Rücksetzer", lo, hi, stop, target, cur)
        lines += pl
        lines.append(f"Ungültig, wenn der Kurs unter {px(stop)} schließt oder der Anstieg ohne Volumen ausläuft")
    lines.append(("Art: Daytrade möglich (hohe Schwankung, viel Volumen)" if daytrade else "Art: eher Swing, für Daytrade zu wenig Schwankung oder Volumen")
                 + f" · Ø-Vol. {de(av / 1e6, 2)} Mio.")
    if s.get("stocktwitsTrending") or s.get("wsbTrend"):
        lines.append("Social-Trend aktiv (Stocktwits/WSB), Hype-Risiko")
    if d is not None and 2 <= d <= 7:
        lines.append(f"Earnings in {d} Tagen")
    n = first_news(s)
    if n:
        lines.append(f"News: {n}")
    if STAND:
        lines.append(f"Datenstand: {STAND}")
    lines.append(FOOTER)
    prio = 30 + int(s.get("anomalyScore") or 0) + (3 if grade == "🟢" else 0) - (6 if grade == "🔴" else 0)
    return {"key": f"surge|{s['ticker']}|{today}", "prio": prio, "text": "\n".join(lines)}


def swing_alert(s, week):
    if s.get("rating") != "kaufen" or not liquid(s) or s.get("cashBurn"):
        return None
    rr, tech, dist, rsi = num(s.get("rrRatio")), num(s.get("techscore")), num(s.get("distBuyZone1Pct")), num(s.get("rsi"))
    p, zlo, zhi, stop = num(s.get("price")), num(s.get("buyZone1Low")), num(s.get("buyZone1High")), num(s.get("stopLoss"))
    if None in (rr, tech, dist, rsi, p, zlo, zhi, stop):
        return None
    d = earn_delta(s)
    if rr < 2.0 or tech < 65 or not (-8.0 <= dist <= 2.0) or rsi > 65:
        return None
    if d is not None and 0 <= d <= 7:
        return None
    cur = s.get("currency") or ""
    if zlo <= p <= zhi * 1.005:
        grade, verdict = "🟢", "Einstieg jetzt möglich: Kurs liegt in der Kaufzone (gestaffelt kaufen)"
    elif p > zhi:
        grade, verdict = "🟡", f"Fast so weit: Limit-Order bei {px(zhi)} setzen, nicht höher kaufen"
    else:
        grade, verdict = "🟡", "Unter der Kaufzone: erst Rückeroberung der Zone abwarten, nicht nachkaufen"
    sz = s.get("sellZoneMid")
    target = num(sz) if num(sz) else None
    lines = [f"🎯 SWING-SETUP · {s.get('name') or s['ticker']} ({s['ticker']}) {px(p, cur)}", f"{grade} {verdict}"]
    lines.append(f"Warum: {s.get('setuplabel') or 'Setup'} · Tech {de(tech, 0)} / Funda {de(s.get('fundascore'), 0)} · RSI {de(rsi, 0)}")
    if target:
        pl, _ = plan_line("Plan", zlo, zhi, stop, target, cur)
        lines += pl
    else:
        lines.append(f"Plan: Einstieg {px(zlo)}–{px(zhi)} · Stopp {px(stop)} · Ziel {s.get('sellZone')}")
    lines.append(f"Ungültig, wenn der Kurs unter {px(stop)} schließt. Haltedauer: {s.get('swingDays') or 'einige Tage bis Wochen'}")
    n = first_news(s)
    if n:
        lines.append(f"News: {n}")
    if d is not None and 8 <= d <= 30:
        lines.append(f"Nächste Earnings in {d} Tagen")
    if STAND:
        lines.append(f"Datenstand: {STAND}")
    lines.append(FOOTER)
    prio = 20 + int((num(s.get("totalscore")) or 0) / 10) + (3 if grade == "🟢" else 0)
    return {"key": f"swing|{s['ticker']}|{week}", "prio": prio, "text": "\n".join(lines)}


def charged_alert(s, week):
    if s.get("buildupLevel") != "Aufgeladen" or not liquid(s):
        return None
    dp, pivot, p = num(s.get("buildupDistPivotPct")), num(s.get("buildupPivot")), num(s.get("price"))
    if dp is None or dp > 3.0 or not pivot or not p:
        return None
    cur = s.get("currency") or ""
    atr = num(s.get("atr14")) or 0.0
    lines = [f"⚡ AUSBRUCH-KANDIDAT · {s.get('name') or s['ticker']} ({s['ticker']}) {px(p, cur)}",
             "🟡 Heute nichts kaufen: Kursalarm setzen und auf den Ausbruch warten"]
    lines.append(f"Warum: seit {s.get('buildupDays') or '?'} Tagen enge Spanne, Marke {px(pivot)} nur {de(dp, 1)} % entfernt")
    reasons = ", ".join((s.get("buildupReasons") or [])[:3])
    if reasons:
        lines.append(reasons)
    if atr:
        entry = pivot * 1.003
        stop = pivot - 1.0 * atr
        target = entry + 2.0 * (entry - stop)
        pl, _ = plan_line("Plan bei Ausbruch", entry, entry, stop, target, cur)
        lines += pl
    lines.append("Bedingung: Schlusskurs über der Marke und Volumen mindestens 1,5x des Schnitts. Ohne Volumen oft Fehlausbruch")
    d = earn_delta(s)
    if d is not None and 0 <= d <= 7:
        lines.append(f"Achtung: Earnings in {d} Tagen")
    if STAND:
        lines.append(f"Datenstand: {STAND}")
    lines.append(FOOTER)
    return {"key": f"charged|{s['ticker']}|{week}", "prio": 10 + int(s.get("buildupScore") or 0), "text": "\n".join(lines)}


def build_signals():
    global STAND
    data = load_json(DATA_FILE, {})
    stocks = data.get("stocks") if isinstance(data, dict) else []
    STAND = str(data.get("updated_at") or "") if isinstance(data, dict) else ""
    now = datetime.now(timezone.utc)
    today = now.strftime("%Y-%m-%d")
    week = now.strftime("%G-W%V")
    out = []
    for s in stocks or []:
        if not isinstance(s, dict) or not s.get("ticker"):
            continue
        for fn, stamp in ((surge_alert, today), (swing_alert, week), (charged_alert, week)):
            try:
                a = fn(s, stamp)
            except Exception as e:
                print(f"Signal {s.get('ticker')} übersprungen: {type(e).__name__}")
                a = None
            if a:
                out.append(a)
    alerts = load_json(ALERTS_FILE, {})
    for a in (alerts.get("alerts") if isinstance(alerts, dict) else []) or []:
        if not isinstance(a, dict) or not a.get("key") or not a.get("text"):
            continue
        if str(a["key"]).startswith("anomaly|"):
            continue
        if int(a.get("prio", 0)) >= 4:
            out.append({"key": a["key"], "prio": 40 + int(a["prio"]), "text": ("🔔 " if int(a["prio"]) >= 5 else "📌 ") + a["text"]})
    return out


def post(text):
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    return requests.post(url, json={"chat_id": CHAT_ID, "text": text, "disable_web_page_preview": True}, timeout=20)


def send(text):
    if DRY_RUN:
        print("[DRY]\n" + text + "\n")
        return True
    try:
        resp = post(text)
        if resp.status_code == 429:
            time.sleep(5)
            resp = post(text)
        if resp.status_code != 200:
            print(f"Telegram HTTP {resp.status_code}: {resp.text[:150]}")
            return False
        return True
    except Exception as e:
        print(f"Telegram Fehler: {type(e).__name__}")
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
    todo = [a for a in build_signals() if a["key"] not in sent]
    todo.sort(key=lambda a: -a["prio"])
    print(f"Telegram: {len(todo)} neue Signale, sende höchstens {MAX_PER_RUN}")
    ok = 0
    for a in todo[:MAX_PER_RUN]:
        if send(a["text"][:3900]):
            sent[a["key"]] = now.isoformat()
            ok += 1
        time.sleep(1.1)
    save(sent)
    print(f"Telegram: {ok} Meldungen gesendet")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f"Telegram übersprungen: {e!r}")
    sys.exit(0)
