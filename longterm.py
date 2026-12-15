"""Langfrist-Kennzahlen: Abstand zum Allzeithoch, maximaler Drawdown (10 J.), Rendite p. a. (10 J.).
Laeuft nach update_screener.py, ergaenzt data.json.
Caches:
- longterm_cache.json  fertige Kennzahlen je Ticker (wird committet, 7 Tage gueltig)
- history_cache.json   Wochenkurse der letzten 10 Jahre + Allzeithoch (wird per actions/cache gehalten, nicht committet).
  Mit Verlaufs-Cache genuegt ein kurzer Download der letzten 3 Monate; alle 90 Tage oder bei Abweichungen wird komplett neu geladen.
Bei jedem Fehler bleibt data.json unveraendert."""
import json
import os
import sys
import time
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import yfinance as yf

DATA_FILE = "data.json"
CACHE_FILE = "longterm_cache.json"
HIST_FILE = "history_cache.json"
CACHE_DAYS = 7
FULL_REFRESH_DAYS = 90
KEEP_UNSEEN_DAYS = 60
KEEP_WEEKS = 520
MAX_NEW = int(os.environ.get("LONGTERM_MAX_NEW", "200") or 200)
MAX_FULL = int(os.environ.get("LONGTERM_MAX_FULL", "60") or 60)
BATCH = 30
EPOCH = pd.Timestamp("1970-01-01")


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


def metrics(close, ath=None, total_weeks=None):
    """close: woechentliche bereinigte Schlusskurse (letzte bis zu 10 Jahre). ath: Allzeithoch ueber die gesamte Historie."""
    c = close.dropna()
    c = c[c > 0]
    if len(c) < 52:
        return None
    last = float(c.iloc[-1])
    top = max(float(c.max()), float(ath)) if ath else float(c.max())
    out = {
        "athDistPct": round((last / top - 1.0) * 100.0, 1),
        "histYears": round((total_weeks or len(c)) / 52.0, 1),
    }
    w = c.tail(KEEP_WEEKS)
    out["maxDD10y"] = round(float((w / w.cummax() - 1.0).min()) * 100.0, 1)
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
        s = s.dropna()
        if getattr(s.index, "tz", None) is not None:
            s.index = s.index.tz_localize(None)
        s.index = s.index.normalize()
        return s[~s.index.duplicated(keep="last")]
    except Exception:
        return None


def download(syms, period):
    """Gibt {symbol: Series} zurueck, blockweise."""
    out = {}
    for i in range(0, len(syms), BATCH):
        chunk = syms[i:i + BATCH]
        try:
            df = yf.download(chunk, period=period, interval="1wk", group_by="ticker",
                             auto_adjust=True, threads=False, progress=False)
        except Exception as ex:
            print(f"Langfrist Batch-Fehler ({period}): {type(ex).__name__}")
            continue
        for sym in chunk:
            s = get_close(df, sym, len(chunk) == 1)
            if s is not None and len(s):
                out[sym] = s
        time.sleep(1.0)
    return out


def hist_to_series(h):
    try:
        idx = pd.to_datetime(np.array(h["d"], dtype="int64"), unit="D")
        return pd.Series(h["c"], index=idx, dtype=float)
    except Exception:
        return None


def series_to_hist(s, ath, total_weeks, now, full_iso):
    s = s.tail(KEEP_WEEKS)
    return {
        "seen": now.isoformat(),
        "full": full_iso,
        "ath": round(float(ath), 4),
        "weeks": int(total_weeks),
        "d": [int((t - EPOCH).days) for t in s.index],
        "c": [round(float(v), 4) for v in s.values],
    }


def main():
    data = load_json(DATA_FILE, None)
    if not isinstance(data, dict) or not isinstance(data.get("stocks"), list):
        print("Langfrist: data.json nicht lesbar, uebersprungen")
        return
    stocks = data["stocks"]
    now = datetime.now(timezone.utc)
    cache = load_json(CACHE_FILE, {})
    cache = cache if isinstance(cache, dict) else {}
    hist = load_json(HIST_FILE, {})
    hist = hist if isinstance(hist, dict) else {}

    cands = []
    for s in stocks:
        if not isinstance(s, dict) or not s.get("ticker"):
            continue
        if (s.get("isCore") or s.get("iscore") or s.get("is_core") or s.get("isShortCandidate") or s.get("rating") == "kaufen"
                or s.get("anomalyLevel") in ("Alarm", "Anomalie") or s.get("buildupLevel") == "Aufgeladen"):
            cands.append(s)
    cands.sort(key=lambda s: -(s.get("total_score") or s.get("totalscore") or 0))

    todo = []
    for s in cands:
        e = cache.get(s["ticker"])
        if not e or age_days(e.get("checked", ""), now) >= CACHE_DAYS:
            todo.append(s["ticker"])
    todo = todo[:MAX_NEW]

    inc, full = [], []
    for sym in todo:
        h = hist.get(sym)
        if h and age_days(h.get("full", ""), now) < FULL_REFRESH_DAYS and len(h.get("c") or []) >= 52:
            inc.append(sym)
        else:
            full.append(sym)

    results = {}
    redo = []
    if inc:
        new = download(inc, "3mo")
        for sym in inc:
            h, s_new = hist[sym], new.get(sym)
            old = hist_to_series(h)
            if s_new is None or old is None:
                redo.append(sym)
                continue
            common = old.index.intersection(s_new.index)
            if len(common) and abs(float(s_new[common[-1]]) / float(old[common[-1]]) - 1.0) > 0.015:
                redo.append(sym)
                continue
            merged = pd.concat([old, s_new])
            merged = merged[~merged.index.duplicated(keep="last")].sort_index()
            added = max(0, len(merged) - len(old))
            ath = max(float(h.get("ath") or 0), float(merged.max()))
            weeks = int(h.get("weeks") or len(old)) + added
            results[sym] = (merged, ath, weeks, h.get("full"))

    full_all = (full + redo)[:MAX_FULL]
    if full_all:
        fresh = download(full_all, "max")
        for sym, s in fresh.items():
            results[sym] = (s, float(s.max()), len(s), now.isoformat())

    fetched = 0
    for sym in inc + full_all:
        r = results.get(sym)
        m = None
        if r:
            ser, ath, weeks, full_iso = r
            m = metrics(ser.tail(KEEP_WEEKS), ath, weeks)
            hist[sym] = series_to_hist(ser, ath, weeks, now, full_iso)
        cache[sym] = {"checked": now.isoformat(), "data": m}
        fetched += 1

    for sym in list(hist):
        if age_days(hist[sym].get("seen", ""), now) > KEEP_UNSEEN_DAYS:
            del hist[sym]
    for s in cands:
        if s["ticker"] in hist and s["ticker"] not in results:
            hist[s["ticker"]]["seen"] = now.isoformat()

    try:
        if fetched:
            save_json(CACHE_FILE, cache)
        if results or hist:
            save_json(HIST_FILE, hist, compact=True)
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
        save_json(DATA_FILE, data, compact=True)
    except Exception as ex:
        print(f"Langfrist: data.json nicht geschrieben: {ex!r}")
        return
    print(f"Langfrist: {len(inc) - len([x for x in redo if x in inc])} inkrementell, {len(full_all)} komplett, "
          f"{applied} Werte in data.json, {max(0, len(cands) - applied)} Kandidaten ohne Wert, Verlauf-Cache {len(hist)} Ticker")


if __name__ == "__main__":
    try:
        main()
    except Exception as ex:
        print(f"Langfrist uebersprungen: {ex!r}")
    sys.exit(0)
