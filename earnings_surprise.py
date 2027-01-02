"""Earnings-Ueberraschung (EPS gegen Schaetzung) aus Finnhub /stock/earnings fuer Kandidaten.
Laeuft nach update_screener.py (und nach longterm.py), ergaenzt data.json um:
  epsSurprisePct     Abweichung des letzten Quartals in Prozent (positiv = ueber Schaetzung)
  epsSurprisePeriod  Quartalsende des Wertes (YYYY-MM-DD)
  epsBeats           Anzahl Quartale mit Ueberraschung > 0 unter den letzten 4
Cache: earnings_cache.json (3 Tage). Hoechstens MAX_CALLS Abrufe je Lauf. Bei Fehlern bleibt data.json unveraendert.
Hinweis: Finnhub liefert die EPS-Zahlen bereinigt (non-GAAP) und im Gratis-Zugang nur US-Werte sicher."""
import json
import os
import re
import sys
import time
from datetime import datetime, timezone

import requests

DATA_FILE = "data.json"
CACHE_FILE = "earnings_cache.json"
CACHE_DAYS = 3
MAX_CALLS = int(os.environ.get("EARNINGS_MAX_CALLS", "40") or 40)
TIME_BUDGET = 120
KEY = os.environ.get("FINNHUB_API_KEY", "").strip()
US_RE = re.compile(r"^[A-Z]{1,5}$")


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def save_json(path, obj, compact=False):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        if compact:
            json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
        else:
            json.dump(obj, f, ensure_ascii=False)
    os.replace(tmp, path)


def age_days(iso, now):
    try:
        return (now - datetime.fromisoformat(iso)).days
    except Exception:
        return 9999


def parse(rows):
    """rows: Liste von Quartalen, neueste zuerst. Gibt dict oder None."""
    if not isinstance(rows, list) or not rows:
        return None
    rows = [r for r in rows if isinstance(r, dict) and r.get("period")]
    rows.sort(key=lambda r: str(r.get("period")), reverse=True)
    if not rows:
        return None
    last = rows[0]
    pct = last.get("surprisePercent")
    if not isinstance(pct, (int, float)):
        a, e = last.get("actual"), last.get("estimate")
        if isinstance(a, (int, float)) and isinstance(e, (int, float)) and abs(e) > 1e-9:
            pct = (a - e) / abs(e) * 100.0
        else:
            return None
    beats = 0
    for r in rows[:4]:
        sp = r.get("surprise")
        if isinstance(sp, (int, float)) and sp > 0:
            beats += 1
    return {"epsSurprisePct": round(float(pct), 1), "epsSurprisePeriod": str(last.get("period"))[:10], "epsBeats": beats}


def main():
    data = load_json(DATA_FILE, None)
    if not isinstance(data, dict) or not isinstance(data.get("stocks"), list):
        print("Earnings-Surprise: data.json nicht lesbar, uebersprungen")
        return
    if not KEY:
        print("Earnings-Surprise: FINNHUB_API_KEY fehlt, uebersprungen")
        return
    stocks = data["stocks"]
    now = datetime.now(timezone.utc)
    cache = load_json(CACHE_FILE, {})
    cache = cache if isinstance(cache, dict) else {}

    cands = []
    for s in stocks:
        if not isinstance(s, dict) or not US_RE.match(str(s.get("ticker") or "")):
            continue
        if (s.get("rating") == "kaufen" or s.get("anomalyLevel") in ("Alarm", "Anomalie")
                or s.get("buildupLevel") == "Aufgeladen" or s.get("isShortCandidate")):
            cands.append(s)
    cands.sort(key=lambda s: -(s.get("total_score") or s.get("totalscore") or 0))

    todo = [s["ticker"] for s in cands
            if s["ticker"] not in cache or age_days(cache[s["ticker"]].get("checked", ""), now) >= CACHE_DAYS]
    todo = todo[:MAX_CALLS]

    t0 = time.time()
    calls = 0
    stopped = False
    for sym in todo:
        if time.time() - t0 > TIME_BUDGET:
            break
        try:
            resp = requests.get("https://finnhub.io/api/v1/stock/earnings",
                                params={"symbol": sym, "limit": 4, "token": KEY}, timeout=15)  # https, token not logged
            calls += 1
            if resp.status_code == 429:
                print("Earnings-Surprise: HTTP 429, Abruf gestoppt")
                stopped = True
                break
            if resp.status_code in (401, 403):
                print(f"Earnings-Surprise: Zugriff verweigert HTTP {resp.status_code}")
                stopped = True
                break
            resp.raise_for_status()
            cache[sym] = {"checked": now.isoformat(), "data": parse(resp.json())}
        except Exception as ex:
            print(f"Earnings-Surprise {sym}: {type(ex).__name__}")
        time.sleep(1.1)

    try:
        if calls:
            save_json(CACHE_FILE, cache)
    except Exception as ex:
        print(f"Earnings-Surprise Cache nicht speicherbar: {ex!r}")

    applied = 0
    for s in stocks:
        if not isinstance(s, dict):
            continue
        e = cache.get(s.get("ticker"))
        m = e.get("data") if isinstance(e, dict) else None
        if m:
            s.update(m)
            applied += 1
    try:
        save_json(DATA_FILE, data, compact=True)
    except Exception as ex:
        print(f"Earnings-Surprise: data.json nicht geschrieben: {ex!r}")
        return
    print(f"Earnings-Surprise: {calls} Abrufe, {applied} Werte in data.json, {len(cands)} US-Kandidaten")


if __name__ == "__main__":
    try:
        main()
    except Exception as ex:
        print(f"Earnings-Surprise uebersprungen: {type(ex).__name__}")
    sys.exit(0)
