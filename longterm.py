"""Langfrist-Kennzahlen: Abstand zum Allzeithoch, maximaler Drawdown (10 J.), Rendite p. a. (10 J.).
Laeuft nach update_screener.py, ergaenzt data.json und nutzt einen Cache (longterm_cache.json).
Pro Lauf hoechstens MAX_NEW neue Abfragen (ein Sammel-Download). Bei jedem Fehler bleibt data.json unveraendert."""
import json
import os
import sys
import time
from datetime import datetime, timezone

import pandas as pd
import yfinance as yf

DATA_FILE = "data.json"
CACHE_FILE = "longterm_cache.json"
CACHE_DAYS = 7
MAX_NEW = int(os.environ.get("LONGTERM_MAX_NEW", "60") or 60)
BATCH = 30


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def age_days(iso, now):
    try:
        return (now - datetime.fromisoformat(iso)).days
    except Exception:
        return 999


def metrics(close):
    """close: woechentliche Schlusskurse (bereinigt). Gibt dict oder None."""
    c = close.dropna()
    c = c[c > 0]
    if len(c) < 52:
        return None
    last = float(c.iloc[-1])
    ath = float(c.max())
    out = {
        "athDistPct": round((last / ath - 1.0) * 100.0, 1),
        "histYears": round(len(c) / 52.0, 1),
    }
    w = c.tail(520)
    dd = (w / w.cummax() - 1.0).min()
    out["maxDD10y"] = round(float(dd) * 100.0, 1)
    years = len(w) / 52.0
    if years >= 5.0 and float(w.iloc[0]) > 0:
        out["cagr10y"] = round(((last / float(w.iloc[0])) ** (1.0 / years) - 1.0) * 100.0, 1)
    return out


def get_close(df, sym, single):
    try:
        if single:
            s = df["Close"]
        else:
            s = df[sym]["Close"] if sym in df.columns.get_level_values(0) else df["Close"][sym]
        if isinstance(s, pd.DataFrame):
            s = s.iloc[:, 0]
        return s
    except Exception:
        return None


def main():
    data = load_json(DATA_FILE, None)
    if not isinstance(data, dict) or not isinstance(data.get("stocks"), list):
        print("Langfrist: data.json nicht lesbar, uebersprungen")
        return
    stocks = data["stocks"]
    now = datetime.now(timezone.utc)
    cache = load_json(CACHE_FILE, {})
    if not isinstance(cache, dict):
        cache = {}

    cands = []
    for s in stocks:
        if not isinstance(s, dict) or not s.get("ticker"):
            continue
        if s.get("isCore") or s.get("iscore") or s.get("is_core") or s.get("isShortCandidate") or s.get("rating") == "kaufen" or s.get("anomalyLevel") in ("Alarm", "Anomalie") or s.get("buildupLevel") == "Aufgeladen":
            cands.append(s)
    cands.sort(key=lambda s: -(s.get("totalscore") or 0))

    todo = []
    for s in cands:
        e = cache.get(s["ticker"])
        if not e or age_days(e.get("checked", "2000-01-01T00:00:00+00:00"), now) >= CACHE_DAYS:
            todo.append(s["ticker"])
    todo = todo[:MAX_NEW]

    fetched = 0
    for i in range(0, len(todo), BATCH):
        chunk = todo[i:i + BATCH]
        try:
            df = yf.download(chunk, period="max", interval="1wk", group_by="ticker",
                             auto_adjust=True, threads=False, progress=False)
        except Exception as ex:
            print(f"Langfrist Batch-Fehler: {type(ex).__name__}")
            continue
        for sym in chunk:
            close = get_close(df, sym, len(chunk) == 1)
            m = metrics(close) if close is not None else None
            cache[sym] = {"checked": now.isoformat(), "data": m}
            fetched += 1
        time.sleep(1.0)

    if todo:
        try:
            with open(CACHE_FILE, "w", encoding="utf-8") as f:
                json.dump(cache, f, ensure_ascii=False)
        except Exception as ex:
            print(f"Langfrist Cache nicht speicherbar: {ex!r}")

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
        tmp = DATA_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
        os.replace(tmp, DATA_FILE)
    except Exception as ex:
        print(f"Langfrist: data.json nicht geschrieben: {ex!r}")
        return
    print(f"Langfrist: {fetched} neu abgefragt, {applied} Werte in data.json, {max(0, len(cands) - applied)} Kandidaten ohne Wert")


if __name__ == "__main__":
    try:
        main()
    except Exception as ex:
        print(f"Langfrist uebersprungen: {ex!r}")
    sys.exit(0)
