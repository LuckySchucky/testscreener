import json
import os
import re
import sys
import time
from datetime import datetime, timezone

import requests

DATA_FILE = "data.json"
ALERTS_FILE = "alerts.json"
SENT_FILE = "telegram_sent.json"
MAX_PER_RUN = int(os.environ.get("TELEGRAM_MAX_PER_RUN", "8") or 8)
KEEP_DAYS = 21
TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
DRY_RUN = os.environ.get("TELEGRAM_DRY_RUN", "") == "1"

MIN_AVG_VOL = 500_000
MIN_TURNOVER = 2_000_000.0


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def de(v, nd=2):
    try:
        return f"{float(v):,.{nd}f}".replace(",", "X").replace(".", ",").replace("X", ".")
    except Exception:
        return "-"


def day_return(s):
    for r in s.get("anomalyReasons") or []:
        m = re.search(r"Tag \+?(-?\d+)", str(r))
        if m:
            return float(m.group(1))
    return None


def liquid(s):
    av, px = num(s.get("avgVolume")), num(s.get("price"))
    return bool(av and px and av >= MIN_AVG_VOL and av * px >= MIN_TURNOVER)


def first_news(s):
    for n in s.get("news") or []:
        t = str((n or {}).get("title") or "").strip()
        if t:
            return t[:110]
    return ""


def earnings_note(s):
    d = s.get("daysToEarnings")
    if isinstance(d, int) and 0 <= d <= 7:
        return f"Earnings in {d} Tag(en) – Gap-Risiko"
    return ""


def head(s):
    return f"{s.get('name') or s['ticker']} ({s['ticker']}) {de(s.get('price'))} {s.get('currency') or ''}".strip()


def surge_alert(s, today):
    lvl = s.get("anomalyLevel")
    if lvl not in ("Alarm", "Anomalie") or not liquid(s):
        return None
    vr = num(s.get("volRatio")) or 0.0
    dr = day_return(s)
    r5 = num(s.get("ret5d"))
    if vr < 2.5 or not ((dr is not None and dr >= 4) or (r5 is not None and r5 >= 8)):
        return None
    atr = num(s.get("atrPct")) or 0.0
    av = num(s.get("avgVolume")) or 0.0
    daytrade = atr >= 3.0 and av >= 1_000_000 and vr >= 3.0
    hot = (dr is not None and dr >= 20) or (r5 is not None and r5 >= 35)
    lines = [f"🚀 ANSTIEG · {head(s)}"]
    parts = []
    if dr is not None:
        parts.append(f"Tag +{de(dr, 0)} %")
    if r5 is not None:
        parts.append(f"5 Tage {de(r5, 1)} %")
    parts.append(f"Volumen {de(vr, 1)}x")
    lines.append(" · ".join(parts))
    lines.append(f"Ø-Volumen {de(av / 1e6, 2)} Mio. · ATR {de(atr, 1)} %" + (" · daytrade-tauglich" if daytrade else " · eher Swing-Beobachtung"))
    if hot:
        lines.append("⚠ Schon stark gelaufen: eher Rücksetzer abwarten als hinterherkaufen")
    if s.get("stocktwitsTrending") or s.get("wsbTrend"):
        lines.append("Social-Trend aktiv (Stocktwits/WSB)")
    n = first_news(s)
    if n:
        lines.append(f"News: {n}")
    e = earnings_note(s)
    if e:
        lines.append(e)
    prio = 30 + int(s.get("anomalyScore") or 0) - (5 if hot else 0)
    return {"key": f"surge|{s['ticker']}|{today}", "prio": prio, "text": "\n".join(lines)}


def swing_alert(s, week):
    if s.get("rating") != "kaufen" or not liquid(s) or s.get("cashBurn"):
        return None
    rr, tech, dist, rsi = num(s.get("rrRatio")), num(s.get("techscore")), num(s.get("distBuyZone1Pct")), num(s.get("rsi"))
    if rr is None or tech is None or dist is None or rsi is None:
        return None
    d = s.get("daysToEarnings")
    if rr < 2.0 or tech < 65 or not (-8.0 <= dist <= 2.0) or rsi > 65:
        return None
    if isinstance(d, int) and 0 <= d <= 7:
        return None
    lines = [f"🎯 SWING-SETUP · {head(s)}", f"{s.get('setuplabel') or 'Setup'} · Tech {de(tech, 0)} / Funda {de(s.get('fundascore'), 0)}"]
    lines.append(f"Kaufzone {s.get('buyZone1')} (Abstand {de(dist, 1)} %) · Stopp {de(s.get('stopLoss'))}")
    lines.append(f"Ziel {s.get('sellZone')} · CRV 1:{de(rr, 1)} · RSI {de(rsi, 0)}")
    if s.get("swingSetup"):
        lines.append(f"Chart-Muster: {s.get('swingSetup')} ({s.get('swingDays') or 'wenige Tage'})")
    n = first_news(s)
    if n:
        lines.append(f"News: {n}")
    prio = 20 + int((num(s.get("totalscore")) or 0) / 10)
    return {"key": f"swing|{s['ticker']}|{week}", "prio": prio, "text": "\n".join(lines)}


def charged_alert(s, week):
    if s.get("buildupLevel") != "Aufgeladen" or not liquid(s):
        return None
    dp = num(s.get("buildupDistPivotPct"))
    if dp is None or dp > 3.0:
        return None
    lines = [f"⚡ AUFGELADEN · {head(s)}",
             f"Enge Spanne seit {s.get('buildupDays') or '?'} Tagen, Ausbruchsmarke {de(s.get('buildupPivot'))} ({de(dp, 1)} % entfernt)"]
    reasons = ", ".join((s.get("buildupReasons") or [])[:3])
    if reasons:
        lines.append(reasons)
    lines.append("Erst bei Ausbruch über die Marke mit hohem Volumen interessant")
    e = earnings_note(s)
    if e:
        lines.append(e)
    return {"key": f"charged|{s['ticker']}|{week}", "prio": 10 + int(s.get("buildupScore") or 0), "text": "\n".join(lines)}


def build_signals():
    data = load_json(DATA_FILE, {})
    stocks = data.get("stocks") if isinstance(data, dict) else []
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
            except Exception:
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
