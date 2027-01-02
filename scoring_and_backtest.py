import json
import math
import os
import re
import statistics
import time
from collections import defaultdict
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import requests
import yfinance as yf

from decision_engine import assess_stock_catalyst
from universe_and_market import (
    SEC_HEADERS,
    SEC_PUBLISHER,
    SNAPSHOT_FILE,
    SNAPSHOT_KEEP_DAYS,
    _load_sec_cik_map,
    bench_for,
    warn,
)

def save_score_snapshot(results: list[dict], regime: str, path: str = SNAPSHOT_FILE) -> None:
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    hist = {}
    try:
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                hist = json.load(f)
    except Exception as e:
        warn(f"score_history.json nicht lesbar, starte neu: {e}")
        hist = {}

    snap = {}
    for r in results:
        if r.get("rating") == "kaufen" or r.get("is_core") or r.get("isShortCandidate") or r.get("total_score", 0) >= 65:
            snap[r["ticker"]] = [
                r["price"], r["total_score"], r["rating"], r.get("setup_label"),
                1 if r.get("isShortCandidate") else 0, 1 if r.get("is_core") else 0,
            ]
    hist[today] = {"regime": regime, "stocks": snap}
    for k in sorted(hist.keys())[:-SNAPSHOT_KEEP_DAYS]:
        del hist[k]
    with open(path, "w", encoding="utf-8") as f:
        json.dump(hist, f, ensure_ascii=False, separators=(",", ":"))
    print(f"Score-Snapshot {today}: {len(snap)} Werte (Historie: {len(hist)} Tage)")


SIGNAL_LOG_FILE = "signals_log.json"
BACKTEST_FILE = "backtest.json"
BACKTEST_HORIZONS = (5, 10, 20)
SIGNAL_COOLDOWN_DAYS = 14
SIGNAL_KEEP_DAYS = 400
# Ehrlicher Backtest v2: Einstieg erst zum Open des Folgetages (Signal entsteht
# nach Börsenschluss aus Schlusskursen), Roundtrip-Kosten (Spread+Gebühren)
# werden abgezogen. Shorts zahlen zusätzlich Leihgebühr-Schätzung.
BACKTEST_COST_PCT = 0.20
BACKTEST_SHORT_COST_PCT = 0.10
BACKTEST_SCHEMA_VERSION = 5
# Roundtrip cost by price class and liquidity. Named, not fitted.
BACKTEST_PRICE_CLASS_LOW = 5.0
BACKTEST_PRICE_CLASS_HIGH = 50.0
BACKTEST_COST_LOW_PRICE_PCT = 0.40
BACKTEST_COST_MID_PRICE_PCT = 0.20
BACKTEST_COST_HIGH_PRICE_PCT = 0.12
BACKTEST_ILLIQUID_EXTRA_PCT = 0.25
BACKTEST_LIQUID_MIN_AVG_VOL = 500_000
BACKTEST_MIN_CELL_N = 30
BACKTEST_TRIM_FRACTION = 0.10
BACKTEST_WALK_FORWARD_TEST_FRACTION = 0.30
SHORT_HISTORY_TECH_DISPLAY_CAP = 49
# P1 (2027): move already run before the next-day entry counts as "too late".
BACKTEST_LATE_MOVE_PCT = 1.0
# P2: current-method returns need gross and cost. Legacy r{h} stays in meanLegacy only.
BACKTEST_REQUIRE_GROSS_COST = True


def _signal_types(r: dict) -> list[str]:
    out = []
    lvl = r.get("buildupLevel")
    if lvl == "Aufgeladen":
        out.append("Aufgeladen")
    elif lvl == "Aufbau":
        out.append("Aufbau")
    ano = r.get("anomalyLevel")
    if ano == "Alarm":
        out.append("Anomalie-Alarm")
    elif ano:
        out.append("Anomalie")
    if r.get("rating") == "kaufen":
        out.append("Kaufsignal")
        dist = r.get("distBuyZone1Pct")
        if dist is not None and dist <= 3:
            out.append("Kaufzone aktiv")
    if r.get("isShortCandidate"):
        out.append("Short-Kandidat")
    setup_state = r.get("setupState")
    if setup_state in ("vor_huerde", "basis_aufbau", "ausbruch_bestaetigt",
                       "ausbruch_unbestaetigt", "pullback_aktiv", "retest_watch",
                       "rueckeroberung", "extended", "fehlausbruch", "bodenbildung",
                       "box_ausbruch_watch", "failed_reclaim_short"):
        out.append(f"Setup:{setup_state}")
    if r.get("sec8kWarn"):
        out.append("8-K-Warnung")
    elif r.get("sec8kRecent"):
        out.append("8-K-Ereignis")
    if r.get("wsbTrend"):
        out.append("WSB-Trend")
    # Antizyklisches Gegensystem: Qualität im Rücksetzer (Wells-Fargo-Logik),
    # getrennt vom Trend-System geloggt und im Backtest ausgewertet
    if ((r.get("funda_score") or 0) >= 90
            and (r.get("distHighPct") or 0) <= -20
            and (r.get("tech_score") or 100) <= 60
            and (r.get("revGrowth") or 0) >= 10
            and not r.get("cashBurn")
            and (r.get("dataQuality") or 0) >= 80):
        out.append("Qualität-Rücksetzer")
    return out


def _clean_series(df, col="Close") -> pd.Series:
    try:
        c = df[col].dropna()
    except Exception:
        return pd.Series(dtype=float)
    if c.empty:
        return c
    idx = pd.DatetimeIndex(c.index)
    if idx.tz is not None:
        idx = idx.tz_localize(None)
    c = c.copy()
    c.index = idx.normalize()
    return c[~c.index.duplicated(keep="last")].sort_index()


def _clean_close(df) -> pd.Series:
    return _clean_series(df, "Close")


def backtest_cost_pct(price, avg_volume, is_short=False) -> float:
    px = float(price) if isinstance(price, (int, float)) and price > 0 else BACKTEST_PRICE_CLASS_LOW
    if px < BACKTEST_PRICE_CLASS_LOW:
        cost = BACKTEST_COST_LOW_PRICE_PCT
    elif px < BACKTEST_PRICE_CLASS_HIGH:
        cost = BACKTEST_COST_MID_PRICE_PCT
    else:
        cost = BACKTEST_COST_HIGH_PRICE_PCT
    if not isinstance(avg_volume, (int, float)) or avg_volume < BACKTEST_LIQUID_MIN_AVG_VOL:
        cost += BACKTEST_ILLIQUID_EXTRA_PCT
    if is_short:
        cost += BACKTEST_SHORT_COST_PCT
    return cost


def _completed_slice(series, today):
    if series is None or getattr(series, "empty", True):
        return series
    return series[series.index < today]


def evaluate_plan_trade(entry: dict, history_map: dict, today) -> None:
    """Fill only after the trigger trades. Stop hit is -1R before costs.
    Uses completed daily bars only; today's partial candle is ignored."""
    plan = entry.get("plan") or {}
    stop = plan.get("stop")
    target = plan.get("target1")
    trigger = plan.get("trigger")
    if not isinstance(trigger, (int, float)):
        trigger = plan.get("entryZoneHigh") if entry.get("dir", 1) > 0 else plan.get("entryZoneLow")
    entry["entryFilled"] = False
    entry["rMultiple"] = None
    entry["planGrossR"] = None
    entry["planCostR"] = None
    entry["planNetR"] = None
    if not isinstance(stop, (int, float)) or not isinstance(trigger, (int, float)):
        entry["planOutcome"] = "kein_plan"
        return
    df = history_map.get(entry.get("ticker"))
    close = _completed_slice(_clean_series(df, "Close") if df is not None else None, today)
    high = _completed_slice(_clean_series(df, "High") if df is not None else None, today)
    low = _completed_slice(_clean_series(df, "Low") if df is not None else None, today)
    volume = _completed_slice(_clean_series(df, "Volume") if df is not None else None, today)
    if close is None or close.empty or high is None or low is None:
        entry["planOutcome"] = "keine_historie"
        return
    d0 = pd.Timestamp(entry["date"])
    pos = int(close.index.get_indexer([d0])[0])
    if pos < 0:
        entry["planOutcome"] = "signaltag_fehlt"
        return
    direction = entry.get("dir", 1)
    fill_idx = None
    for i in range(pos + 1, len(close)):
        day_high = float(high.iloc[i]) if i < len(high) else float(close.iloc[i])
        day_low = float(low.iloc[i]) if i < len(low) else float(close.iloc[i])
        touched = day_high >= float(trigger) if direction > 0 else day_low <= float(trigger)
        if touched:
            fill_idx = i
            break
    if fill_idx is None:
        entry["entryFilled"] = False
        entry["planOutcome"] = "nicht_ausgefuellt"
        return
    fill_price = float(trigger)
    risk = abs(fill_price - float(stop))
    entry["entryFilled"] = True
    entry["entryFillPrice"] = round(fill_price, 4)
    if risk <= 0:
        entry["planOutcome"] = "risiko_ungueltig"
        return
    outcome = "offen"
    exit_price = None
    for i in range(fill_idx, len(close)):
        day_high = float(high.iloc[i]) if i < len(high) else float(close.iloc[i])
        day_low = float(low.iloc[i]) if i < len(low) else float(close.iloc[i])
        hit_stop = day_low <= float(stop) if direction > 0 else day_high >= float(stop)
        hit_target = isinstance(target, (int, float)) and (
            day_high >= float(target) if direction > 0 else day_low <= float(target)
        )
        if hit_stop and hit_target:
            outcome = "unklar_gleicher_tag"
            exit_price = float(stop)
            break
        if hit_stop:
            outcome = "stopp_vor_ziel1"
            exit_price = float(stop)
            break
        if hit_target:
            outcome = "ziel1_vor_stopp"
            exit_price = float(target)
            break
    if exit_price is None:
        exit_price = float(close.iloc[-1])
        outcome = "offen"
    avg_vol = entry.get("avgVolume")
    if avg_vol is None and volume is not None and len(volume) >= 20:
        avg_vol = float(volume.iloc[max(0, pos - 19):pos + 1].mean())
    cost_pct = backtest_cost_pct(fill_price, avg_vol, is_short=direction < 0)
    gross_r = ((exit_price - fill_price) / risk) * direction
    cost_r = (cost_pct / 100.0) * fill_price / risk
    entry["planOutcome"] = outcome
    entry["planGrossR"] = round(gross_r, 4)
    entry["planCostR"] = round(cost_r, 4)
    entry["planCostPct"] = round(cost_pct, 4)
    entry["rMultiple"] = round(gross_r - cost_r, 4)
    entry["planNetR"] = entry["rMultiple"]
    entry["planGrossPct"] = round(((exit_price / fill_price) - 1.0) * 100.0 * direction, 4)
    entry["planCostAbsPct"] = round(cost_pct, 4)
    entry["planNetPct"] = round(entry["planGrossPct"] - cost_pct, 4)


def evaluate_signal_log(entries: list[dict], history_map: dict) -> None:
    """v2: Einstieg zum Open des Handelstages NACH dem Signal, Ausstieg zum
    Schlusskurs h Handelstage nach dem Signaltag. Kosten werden abgezogen.
    Ergebnisse in r{h}/x{h} (v2 überschreibt alte Close-zu-Close-Werte einmalig
    über das Flag e["v2"])."""
    today = pd.Timestamp(datetime.now(timezone.utc).strftime("%Y-%m-%d"))
    cache: dict = {}

    def series(sym, col="Close"):
        k = (sym, col)
        if k not in cache:
            df = history_map.get(sym)
            cache[k] = _clean_series(df, col) if df is not None else None
        return cache[k]

    for e in entries:
        if e.get("v3") == BACKTEST_SCHEMA_VERSION and all(f"r{h}Gross" in e for h in BACKTEST_HORIZONS) and "entryFilled" in e:
            continue
        c = series(e.get("ticker"))
        o = series(e.get("ticker"), "Open")
        if c is None or c.empty or o is None or o.empty:
            continue
        d0 = pd.Timestamp(e["date"])
        pos = int(c.index.get_indexer([d0])[0])
        if pos < 0 or pos + 1 >= len(c):
            continue
        entry_date = c.index[pos + 1]
        entry = o.asof(entry_date)
        if pd.isna(entry) or float(entry) <= 0:
            continue
        entry = float(entry)
        # latePct: directed move from signal close to next-day entry open.
        signal_close = float(c.iloc[pos])
        if signal_close > 0:
            e["latePct"] = round((entry / signal_close - 1.0) * 100.0 * e.get("dir", 1), 2)
            e["isLate"] = bool(e["latePct"] > BACKTEST_LATE_MOVE_PCT)
        cost = backtest_cost_pct(entry, e.get("avgVolume"), is_short=e.get("dir", 1) < 0)
        bc = series(e.get("bench"))
        b_entry = None
        if bc is not None and not bc.empty:
            v = bc.asof(entry_date)
            b_entry = float(v) if pd.notna(v) and float(v) > 0 else None
        for h in BACKTEST_HORIZONS:
            if pos + h >= len(c):
                continue
            d1 = c.index[pos + h]
            if d1 >= today:
                continue
            gross = (float(c.iloc[pos + h]) / entry - 1.0) * 100.0
            ret = gross - cost  # Kosten immer abziehen (Long wie Short)
            highs = series(e.get("ticker"), "High")
            lows = series(e.get("ticker"), "Low")
            if highs is not None and lows is not None and pos + h < len(highs):
                window_high = highs.iloc[pos + 1:pos + h + 1]
                window_low = lows.iloc[pos + 1:pos + h + 1]
                direction = e.get("dir", 1)
                favourable = ((float(window_high.max()) / entry - 1.0) * 100.0 if direction > 0
                              else (1.0 - float(window_low.min()) / entry) * 100.0)
                adverse = ((1.0 - float(window_low.min()) / entry) * 100.0 if direction > 0
                           else (float(window_high.max()) / entry - 1.0) * 100.0)
                e[f"mfe{h}"] = round(favourable, 2)
                e[f"mae{h}"] = round(adverse, 2)
                plan = e.get("plan") or {}
                stop, target = plan.get("stop"), plan.get("target1")
                if isinstance(stop, (int, float)) and isinstance(target, (int, float)):
                    outcome = "offen"
                    for day_high, day_low in zip(window_high.tolist(), window_low.tolist()):
                        hit_target = day_high >= target if direction > 0 else day_low <= target
                        hit_stop = day_low <= stop if direction > 0 else day_high >= stop
                        if hit_target and hit_stop:
                            outcome = "unklar_gleicher_tag"
                            break
                        if hit_target:
                            outcome = "ziel1_vor_stopp"
                            break
                        if hit_stop:
                            outcome = "stopp_vor_ziel1"
                            break
                    e[f"planOutcome{h}"] = outcome
            e[f"r{h}"] = round(ret, 2)
            e[f"r{h}Gross"] = round(gross, 2)
            e[f"r{h}Cost"] = round(cost, 2)
            if b_entry is not None:
                v1 = bc.asof(d1)
                if pd.notna(v1) and float(v1) > 0:
                    bench_ret = (float(v1) / b_entry - 1.0) * 100.0
                    e[f"x{h}"] = round(ret - bench_ret, 2)
                    e[f"x{h}Gross"] = round(gross - bench_ret, 2)
        evaluate_plan_trade(e, history_map, today)
        e["v2"] = 1
        e["v3"] = BACKTEST_SCHEMA_VERSION


def _nonoverlap_directed(entries, horizon):
    chosen = []
    last = {}
    for entry in sorted(entries, key=lambda item: str(item.get("date") or "")):
        value = _directed_net(entry, horizon)
        if value is None:
            continue
        ticker = entry.get("ticker")
        date = str(entry.get("date") or "")
        prev = last.get(ticker)
        if prev and date:
            try:
                gap = (pd.Timestamp(date) - pd.Timestamp(prev)).days
            except Exception:
                gap = horizon
            if gap < horizon:
                continue
        last[ticker] = date
        chosen.append(value)
    return chosen


def _directed_net(e: dict, h: int) -> float | None:
    """Gerichtete Netto-Rendite: Richtung * Brutto - Kosten (Short-Kosten bleiben Kosten).
    Fallback für Altbestand ohne Brutto-Trennung (dort steckt der alte Vorzeichenfehler)."""
    d = e.get("dir", 1)
    if f"r{h}Gross" in e and f"r{h}Cost" in e:
        try:
            return float(e[f"r{h}Gross"]) * d - float(e[f"r{h}Cost"])
        except Exception:
            return None
    if BACKTEST_REQUIRE_GROSS_COST:
        return None
    if f"r{h}" in e:
        try:
            return float(e[f"r{h}"]) * d
        except Exception:
            return None
    return None


def _directed_excess(e: dict, h: int) -> float | None:
    d = e.get("dir", 1)
    if f"x{h}Gross" in e and f"r{h}Cost" in e:
        try:
            return float(e[f"x{h}Gross"]) * d - float(e[f"r{h}Cost"])
        except Exception:
            return None
    if BACKTEST_REQUIRE_GROSS_COST:
        return None
    if f"x{h}" in e:
        try:
            return float(e[f"x{h}"]) * d
        except Exception:
            return None
    return None


def _trimmed_mean(values):
    if not values:
        return None
    ordered = sorted(values)
    cut = int(len(ordered) * BACKTEST_TRIM_FRACTION)
    core = ordered[cut:len(ordered) - cut] if len(ordered) - 2 * cut > 0 else ordered
    return round(sum(core) / len(core), 2)


def _breakdown(entries, key_fn):
    groups = defaultdict(list)
    for entry in entries:
        key = key_fn(entry)
        if key:
            groups[str(key)].append(entry)
    output = {}
    for key, group in sorted(groups.items()):
        row = {"n": len(group)}
        for horizon in BACKTEST_HORIZONS:
            values = [v for v in (_directed_excess(e, horizon) for e in group) if v is not None]
            cell = {"n": len(values), "minCellN": BACKTEST_MIN_CELL_N,
                    "note": None if len(values) >= BACKTEST_MIN_CELL_N else "zu wenig Daten"}
            if values:
                cell.update({
                    "meanEx": round(sum(values) / len(values), 2),
                    "medianEx": round(statistics.median(values), 2),
                    "trimmedMeanEx": _trimmed_mean(values),
                    "hitEx": round(100.0 * sum(1 for v in values if v > 0) / len(values), 1),
                })
            late_values = [float(e["latePct"]) for e in group
                           if isinstance(e.get("latePct"), (int, float))]
            if late_values:
                cell["latePctMean"] = round(sum(late_values) / len(late_values), 2)
                cell["lateSharePct"] = round(
                    100.0 * sum(1 for v in late_values if v > BACKTEST_LATE_MOVE_PCT) / len(late_values), 1)
            outcomes = [e.get(f"planOutcome{horizon}") for e in group if e.get(f"planOutcome{horizon}")]
            if outcomes:
                cell["targetBeforeStopPct"] = round(100.0 * outcomes.count("ziel1_vor_stopp") / len(outcomes), 1)
                cell["planOutcomes"] = {name: outcomes.count(name) for name in sorted(set(outcomes))}
            row[f"h{horizon}"] = cell
        output[key] = row
    return output


def build_backtest(entries: list[dict]) -> dict:
    import statistics
    groups: dict[str, list[dict]] = defaultdict(list)
    for e in entries:
        groups[e["signal"]].append(e)
    signals = {}
    for sig, es in groups.items():
        row = {"n": len(es), "first": min(e["date"] for e in es), "last": max(e["date"] for e in es), "dir": es[0].get("dir", 1)}
        row["firstSeenAt"] = min((e.get("firstSeenAt") or e["date"]) for e in es)
        late_all = [float(e["latePct"]) for e in es if isinstance(e.get("latePct"), (int, float))]
        row["latePctMean"] = round(sum(late_all) / len(late_all), 2) if late_all else None
        row["lateSharePct"] = (round(100.0 * sum(1 for v in late_all if v > BACKTEST_LATE_MOVE_PCT) / len(late_all), 1)
                               if late_all else None)
        for h in BACKTEST_HORIZONS:
            rets = [v for v in (_directed_net(e, h) for e in es) if v is not None]
            exs = [v for v in (_directed_excess(e, h) for e in es) if v is not None]
            legacy = [e[f"r{h}"] * e.get("dir", 1) for e in es if f"r{h}" in e]
            n_gross = sum(1 for e in es if f"r{h}Gross" in e)
            cell = {"n": len(rets), "nGross": n_gross, "nLegacy": len(legacy)}
            cell["minCellN"] = BACKTEST_MIN_CELL_N
            if len(rets) == 0 and legacy:
                cell["note"] = "nur Legacy-Rechnung, aktuelle Methode ohne Fälle"
            else:
                cell["note"] = None if len(rets) >= BACKTEST_MIN_CELL_N else "zu wenig Daten"
            if rets:
                cell["mean"] = round(sum(rets) / len(rets), 2)
                cell["median"] = round(statistics.median(rets), 2)
                cell["trimmedMean"] = _trimmed_mean(rets)
                cell["hit"] = round(100.0 * sum(1 for x in rets if x > 0) / len(rets), 1)
            if exs:
                cell["nEx"] = len(exs)
                cell["meanEx"] = round(sum(exs) / len(exs), 2)
                cell["hitEx"] = round(100.0 * sum(1 for x in exs if x > 0) / len(exs), 1)
            if legacy:
                cell["meanLegacy"] = round(sum(legacy) / len(legacy), 2)
                cell["hitLegacy"] = round(100.0 * sum(1 for x in legacy if x > 0) / len(legacy), 1)
            independent = _nonoverlap_directed(es, h)
            cell["tStatN"] = len(independent)
            cell["tStatOverlap"] = "ein Fall je Ticker und Horizont, überlappende Signale zählen nicht doppelt"
            if len(independent) >= 10:
                sd = statistics.pstdev(independent)
                cell["std"] = round(sd, 2)
                # t-Statistik nur auf nicht überlappenden Fällen
                cell["tStat"] = round((sum(independent) / len(independent)) / (sd / math.sqrt(len(independent))), 2) if sd > 0 else None
                cell["worst10"] = round(sorted(independent)[max(0, int(len(independent) * 0.1) - 1)], 2)
            filled = [e for e in es if e.get("entryFilled") is True and isinstance(e.get("rMultiple"), (int, float))]
            cell["nFilled"] = len(filled)
            cell["nUnfilled"] = sum(1 for e in es if e.get("entryFilled") is False)
            if filled:
                cell["meanR"] = round(sum(e["rMultiple"] for e in filled) / len(filled), 4)
            row[f"h{h}"] = cell
        signals[sig] = row
    return {
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "since": min((e["date"] for e in entries), default=None),
        "horizons": list(BACKTEST_HORIZONS),
        "entries": len(entries),
        "signals": signals,
        "factors": factor_analysis(entries),
        "breakdowns": {
            "setupState": _breakdown(entries, lambda e: e.get("setupState")),
            "regime": _breakdown(entries, lambda e: e.get("regime")),
            "theme": _breakdown(entries, lambda e: e.get("themePrimary")),
            "catalystStrength": _breakdown(entries, lambda e: e.get("catalystStrength")),
            "alerted": _breakdown(entries, lambda e: "alerted" if e.get("alerted") else "not_alerted"),
        },
        "walkForward": _breakdown(
            entries,
            lambda e: "test" if e.get("date", "") >= sorted(x.get("date", "") for x in entries)[int(len(entries) * (1 - BACKTEST_WALK_FORWARD_TEST_FRACTION))] else "train"
        ) if len(entries) >= 10 else {},
        "limitations": [
            "Survivorship: die Auswertung nutzt die heutige Liste. Delistete Namen fehlen und können das Ergebnis schönen.",
            "Alert-Caps erzeugen Auswahlbias; alerted/not_alerted getrennt ausweisen.",
            "Kosten folgen Preisklasse und Liquidität, sind aber keine gemessenen Spreads.",
            "t-Statistik nur auf nicht überlappenden Fällen je Ticker und Horizont.",
            "Zellen unter 30 Fällen sind nur Beobachtung.",
            "Keine neuen Score-Gewichte ohne eigene Evidenz.",
        ],
        "methodik": "Horizontrechnung: Einstieg Open Folgetag, Ausstieg Schluss h Tage nach Signal, "
                    "Kosten nach Preisklasse und Liquidität. Planrechnung: entryFilled nur nach Trigger-Berührung, "
                    "Stopp-Treffer = -1R vor Kosten, Brutto/Kosten/Netto getrennt, nur abgeschlossene Tageskerzen. "
                    "Cooldown 14 Tage je Ticker+Signal. meanLegacy zeigt die alte Rechnung zum Vergleich.",
    }


FACTOR_KEYS = ("tech", "funda", "conviction", "trend", "quality", "momentum", "catalyst", "sentiment")


def factor_analysis(entries: list[dict], horizon: int = 5) -> dict:
    """Welcher Score trägt? Terzile je Faktor gegen Überschussrendite x{h}.
    Braucht Score-Felder in den Einträgen (werden ab v2 mitgeloggt)."""
    out = {}
    for key in FACTOR_KEYS:
        pts = [((e["scores"][key], _directed_excess(e, horizon)))
               for e in entries
               if isinstance(e.get("scores"), dict) and isinstance(e["scores"].get(key), (int, float))
               and (_directed_excess(e, horizon) is not None)]
        pts = [(a, b) for a, b in pts if b is not None]
        if len(pts) < 60:
            out[key] = {"n": len(pts), "note": "zu wenig Daten"}
            continue
        pts.sort()
        third = len(pts) // 3
        groups = {"niedrig": pts[:third], "mittel": pts[third:2 * third], "hoch": pts[2 * third:]}
        row = {"n": len(pts)}
        for gname, g in groups.items():
            vals = [v for _, v in g]
            row[gname] = {
                "scoreVon": round(g[0][0]), "scoreBis": round(g[-1][0]),
                "meanEx": round(sum(vals) / len(vals), 2),
                "hitEx": round(100.0 * sum(1 for v in vals if v > 0) / len(vals), 1),
            }
        row["spread"] = round(row["hoch"]["meanEx"] - row["niedrig"]["meanEx"], 2)
        out[key] = row
    return out


def update_signal_log(results: list[dict], history_map: dict, path: str = SIGNAL_LOG_FILE) -> None:
    log = {"entries": []}
    try:
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                log = json.load(f)
    except Exception as e:
        warn(f"{path} nicht lesbar, starte neu: {e}")
        log = {"entries": []}
    entries = log.get("entries")
    if not isinstance(entries, list):
        entries = []

    for e in entries:
        if e.get("date"):
            e.setdefault("firstSeenAt", e["date"])
    latest: dict = {}
    first_seen: dict = {}
    for e in entries:
        k = (e.get("ticker"), e.get("signal"))
        if k not in latest or e["date"] > latest[k]:
            latest[k] = e["date"]
        seen = e.get("firstSeenAt") or e.get("date")
        if seen and (k not in first_seen or seen < first_seen[k]):
            first_seen[k] = seen

    new_cnt = 0
    for r in results:
        sym = r["ticker"]
        df = history_map.get(sym)
        if df is None:
            continue
        c = _clean_close(df)
        if len(c) < 30:
            continue
        d = c.index[-1]
        bsym, _ = bench_for(sym)
        for sig in _signal_types(r):
            last = latest.get((sym, sig))
            if last is not None and (d - pd.Timestamp(last)).days < SIGNAL_COOLDOWN_DAYS:
                continue
            ds = d.strftime("%Y-%m-%d")
            bd = r.get("score_breakdown") or {}
            box = r.get("decisionBox") or {}
            targets = box.get("targets") or []
            entries.append({
                "date": ds, "firstSeenAt": first_seen.get((sym, sig), ds),
                "ticker": sym, "signal": sig, "bench": bsym,
                "dir": -1 if sig in ("Short-Kandidat", "Setup:failed_reclaim_short") else 1,
                "setupState": r.get("setupState"),
                "regime": box.get("regime") or r.get("marketRegime"),
                "themePrimary": r.get("themePrimary"),
                "themes": r.get("themes") or [],
                "catalystStrength": r.get("catalystStrength"),
                "catalystCategory": r.get("catalystCategory"),
                "alerted": bool(r.get("alerted")),
                "alertCategories": r.get("alertCategories") or [],
                "dataAsOf": box.get("dataAsOf") or r.get("lastBarDate"),
                "avgVolume": r.get("avgVolume"),
                "plan": {
                    "entryReference": box.get("entryReference"),
                    "entryZoneLow": box.get("entryZoneLow"),
                    "entryZoneHigh": box.get("entryZoneHigh"),
                    "trigger": box.get("entryZoneHigh") if box.get("direction") != "short" else box.get("entryZoneLow"),
                    "stop": box.get("stop"),
                    "invalidation": box.get("invalidation"),
                    "target1": targets[0]["price"] if targets else None,
                    "target2": targets[1]["price"] if len(targets) > 1 else None,
                    "crvTarget1": box.get("crvTarget1"),
                    "decision": box.get("decision"),
                },
                "scores": {
                    "tech": r.get("tech_score"), "funda": r.get("funda_score"),
                    "conviction": r.get("conviction_score"),
                    "trend": bd.get("trend"), "quality": bd.get("quality"),
                    "momentum": bd.get("momentum"), "catalyst": bd.get("catalyst"),
                    "sentiment": bd.get("sentiment"),
                },
            })
            latest[(sym, sig)] = ds
            new_cnt += 1

    cutoff = (pd.Timestamp(datetime.now(timezone.utc).strftime("%Y-%m-%d")) - pd.Timedelta(days=SIGNAL_KEEP_DAYS)).strftime("%Y-%m-%d")
    entries = [e for e in entries if e["date"] >= cutoff]
    evaluate_signal_log(entries, history_map)

    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"entries": entries}, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, path)

    bt = build_backtest(entries)
    tmp = BACKTEST_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(bt, f, ensure_ascii=False, indent=1)
    os.replace(tmp, BACKTEST_FILE)
    done5 = sum(1 for e in entries if "r5" in e)
    print(f"Rückblick-Log: {len(entries)} Signale ({new_cnt} neu), davon {done5} mit 5-Tage-Ergebnis")


# ---------------------------------------------------------------------------
# Piotroski F-Score (SEC EDGAR, nur US-Aktien mit 10-K). Testsignal ohne Einfluss auf Scores.
# ---------------------------------------------------------------------------
PIO_CACHE_FILE = "piotroski_cache.json"
PIO_CACHE_DAYS = 7
PIO_MAX_NEW = 40
PIO_FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"
PIO_REVENUE_TAGS = [
    "Revenues",
    "RevenueFromContractWithCustomerExcludingAssessedTax",
    "RevenueFromContractWithCustomerIncludingAssessedTax",
    "SalesRevenueNet",
    "SalesRevenueGoodsNet",
]
PIO_COST_TAGS = ["CostOfRevenue", "CostOfGoodsAndServicesSold", "CostOfGoodsSold"]
PIO_DEBT_TAGS = ["LongTermDebtNoncurrent", "LongTermDebt"]
PIO_SHARE_TAGS = ["CommonStockSharesOutstanding", "WeightedAverageNumberOfSharesOutstandingBasic"]
PIO_TEST_KEYS = ["roa", "cfo", "droa", "accrual", "dlever", "dliquid", "shares", "dmargin", "dturn"]


def _pio_days(a: str, b: str) -> int:
    return (datetime.strptime(a, "%Y-%m-%d") - datetime.strptime(b, "%Y-%m-%d")).days


def _pio_annual(facts: dict, tag: str, duration: bool) -> dict:
    node = (facts.get("us-gaap") or {}).get(tag)
    if not node:
        return {}
    out: dict = {}
    filed: dict = {}
    for unit, rows in (node.get("units") or {}).items():
        if unit not in ("USD", "shares"):
            continue
        for r in rows:
            if r.get("form") not in ("10-K", "10-K/A") or r.get("fp") != "FY":
                continue
            end, val = r.get("end"), r.get("val")
            if end is None or val is None:
                continue
            if duration:
                start = r.get("start")
                if not start or not (340 <= _pio_days(end, start) <= 390):
                    continue
            f = r.get("filed", "")
            if end not in out or f >= filed[end]:
                out[end], filed[end] = float(val), f
    return out


def _pio_first(facts: dict, tags: list, duration: bool) -> dict:
    best: dict = {}
    for t in tags:
        d = _pio_annual(facts, t, duration)
        if d and (not best or max(d) > max(best)):
            best = d
    return best


def _pio_prev(series: dict, end: str):
    for e, v in series.items():
        if 330 <= _pio_days(end, e) <= 400:
            return v
    return None


def compute_piotroski(facts: dict) -> dict | None:
    ni = _pio_annual(facts, "NetIncomeLoss", True)
    cfo = _pio_annual(facts, "NetCashProvidedByUsedInOperatingActivities", True)
    assets = _pio_annual(facts, "Assets", False)
    common = [e for e in ni if e in assets]
    if not common:
        return None
    end = max(common)
    if _pio_days(datetime.now(timezone.utc).strftime("%Y-%m-%d"), end) > 600:
        return None
    rev = _pio_first(facts, PIO_REVENUE_TAGS, True)
    gp = _pio_annual(facts, "GrossProfit", True)
    cost = _pio_first(facts, PIO_COST_TAGS, True)
    ca = _pio_annual(facts, "AssetsCurrent", False)
    cl = _pio_annual(facts, "LiabilitiesCurrent", False)
    debt = _pio_first(facts, PIO_DEBT_TAGS, False)
    shares = _pio_first(facts, PIO_SHARE_TAGS[:1], False) or _pio_first(facts, PIO_SHARE_TAGS[1:], True)

    a1, a0 = assets.get(end), _pio_prev(assets, end)
    n1, n0 = ni.get(end), _pio_prev(ni, end)
    c1 = cfo.get(end)
    r1, r0 = rev.get(end), _pio_prev(rev, end)
    t: dict = {k: None for k in PIO_TEST_KEYS}

    roa1 = n1 / a1 if n1 is not None and a1 else None
    roa0 = n0 / a0 if n0 is not None and a0 else None
    if roa1 is not None:
        t["roa"] = int(roa1 > 0)
    if c1 is not None:
        t["cfo"] = int(c1 > 0)
    if roa1 is not None and roa0 is not None:
        t["droa"] = int(roa1 > roa0)
    if c1 is not None and n1 is not None:
        t["accrual"] = int(c1 > n1)

    nonfin = bool(ca) and bool(cl)
    if nonfin and a1 and a0:
        d1 = debt.get(end) if debt else 0.0
        d0 = _pio_prev(debt, end) if debt else 0.0
        if d1 is not None and d0 is not None:
            t["dlever"] = int(d1 / a1 < d0 / a0)
    if nonfin:
        ca1, cl1, ca0, cl0 = ca.get(end), cl.get(end), _pio_prev(ca, end), _pio_prev(cl, end)
        if all(v for v in (ca1, cl1, ca0, cl0)):
            t["dliquid"] = int(ca1 / cl1 > ca0 / cl0)

    if shares:
        s1, s0 = shares.get(end), _pio_prev(shares, end)
        if s1 and s0:
            t["shares"] = int(s1 <= s0 * 1.01)

    def margin(e, r):
        if not r or not e:
            return None
        if e in gp:
            return gp[e] / r
        if e in cost:
            return (r - cost[e]) / r
        return None

    prev_end = next((e for e in rev if 330 <= _pio_days(end, e) <= 400), None)
    m1 = margin(end, r1)
    m0 = margin(prev_end, r0)
    if m1 is not None and m0 is not None:
        t["dmargin"] = int(m1 > m0)
    if r1 and r0 and a1 and a0:
        t["dturn"] = int(r1 / a1 > r0 / a0)

    valid = [v for v in t.values() if v is not None]
    if len(valid) < 5:
        return None
    sec = {"score": sum(valid), "max": len(valid), "tests": t, "fy": end}
    # SEC-Primärdaten: Umsatzwachstum + Nettomarge aus dem 10-K
    if r1 and r0 and r0 > 0:
        sec["revGrowth"] = round((r1 / r0 - 1.0) * 100.0, 1)
    if n1 is not None and r1:
        sec["netMargin"] = round(n1 / r1 * 100.0, 1)
    return sec


def _pio_load_cache() -> dict:
    try:
        with open(PIO_CACHE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def apply_piotroski(results: list[dict]) -> None:
    """Berechnet den F-Score nur fuer Kandidaten (abverkauft, solide Qualitaet) und Fokuswerte."""
    cands = [
        r for r in results
        if "." not in str(r.get("ticker", ""))
        and (
            r.get("is_core")
            or (r.get("tech_score", 100) <= 35 and r.get("funda_score", 0) >= 55 and (r.get("distHighPct") or 0) <= -15)
        )
    ]
    cands.sort(key=lambda r: r.get("funda_score", 0), reverse=True)
    cands = cands[:150]
    if not cands:
        print("Piotroski: keine Kandidaten")
        return
    cache = _pio_load_cache()
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    todo = []
    for item in cands:
        sym = str(item["ticker"]).upper()
        entry = cache.get(sym)
        if entry:
            item["piotroski"] = entry.get("data")
        if not entry or _pio_days(today, entry.get("checked", "2000-01-01")) >= PIO_CACHE_DAYS:
            todo.append((sym, item))
    done = fail = 0
    if todo:
        ciks = _load_sec_cik_map()
        for sym, item in todo[:PIO_MAX_NEW]:
            cik = ciks.get(sym) or ciks.get(sym.replace("-", "."))
            if cik is None:
                cache[sym] = {"checked": today, "data": None}
                continue
            try:
                resp = requests.get(PIO_FACTS_URL.format(cik=cik), headers=SEC_HEADERS, timeout=40)
                if resp.status_code == 429:
                    print("Piotroski: SEC HTTP 429, weitere Abrufe in diesem Lauf gestoppt")
                    break
                if resp.status_code != 200:
                    cache[sym] = {"checked": today, "data": None}
                    continue
                data = compute_piotroski(resp.json().get("facts") or {})
                cache[sym] = {"checked": today, "data": data}
                item["piotroski"] = data
                done += 1
            except Exception:
                fail += 1
            time.sleep(0.25)
        try:
            with open(PIO_CACHE_FILE, "w", encoding="utf-8") as f:
                json.dump(cache, f, ensure_ascii=False)
        except Exception as e:
            print(f"Piotroski: Cache nicht gespeichert ({e!r})")
    # SEC-Primärdaten aufs Item kopieren; Yahoo-Lücken damit füllen
    for item in cands:
        pio = item.get("piotroski")
        if not isinstance(pio, dict):
            continue
        if isinstance(pio.get("revGrowth"), (int, float)):
            item["secRevGrowth"] = pio["revGrowth"]
            if item.get("revGrowth") is None:
                item["revGrowth"] = pio["revGrowth"]
                item["fundaSource"] = "SEC"
        if isinstance(pio.get("netMargin"), (int, float)):
            item["secNetMargin"] = pio["netMargin"]
            if item.get("profitMargin") is None:
                item["profitMargin"] = pio["netMargin"]
                item["fundaSource"] = "SEC"
        item["secFy"] = pio.get("fy")
    have = sum(1 for r in cands if r.get("piotroski"))
    print(f"Piotroski: {have} von {len(cands)} Kandidaten mit F-Score ({done} neu, {fail} Fehler, {max(0, len(todo) - PIO_MAX_NEW)} offen)")


# ---------------------------------------------------------------------------
# Catalyst-Events, Score-Aufschlüsselung, Conviction-Score & Investment-These
# ---------------------------------------------------------------------------
CATALYST_EVENT_PATTERNS = {
    "share_buyback": (
        "Aktienrückkauf (Buyback)",
        re.compile(r"\b(share buyback|stock buyback|buyback program|share repurchase|repurchase program|aktienrückkauf)\b", re.I),
    ),
    "spin_off": (
        "Spin-off / Abspaltung",
        re.compile(r"\b(spin-?off|spinoff|carve-?out|split-?off|abspaltung)\b", re.I),
    ),
    "new_ceo": (
        "CEO- / Führungswechsel",
        re.compile(r"\b(names .{0,40} new ceo|appoints .{0,40} ceo|new chief executive|ceo transition|ceo step(?:s|ping) down|ceo to retire|vorstandswechsel|neuer ceo)\b", re.I),
    ),
}


def _check_structured_insider_buying(sym: str) -> bool:
    """Prüft strukturierte Insider-Käufe über yfinance (ohne harten Fehler bei fehlenden Daten)."""
    if not sym or "." in sym:
        return False
    try:
        t = yf.Ticker(sym)
        ip = getattr(t, "insider_purchases", None)
        if ip is not None and not getattr(ip, "empty", True):
            for _, row in ip.iterrows():
                label = " ".join(str(v) for v in row.values if v is not None).lower()
                if "purchase" in label or "buy" in label:
                    nums = [float(v) for v in row.values if isinstance(v, (int, float)) and not math.isnan(float(v))]
                    if any(n > 0 for n in nums):
                        return True
        it = getattr(t, "insider_transactions", None)
        if it is not None and not getattr(it, "empty", True):
            cols = {str(c).lower(): c for c in it.columns}
            txt_col = cols.get("transaction") or cols.get("text") or cols.get("type")
            if txt_col:
                for val in it[txt_col].head(12).dropna().astype(str):
                    vl = val.lower()
                    if "purchase" in vl or "buy" in vl:
                        return True
    except Exception:
        return False
    return False


def detect_catalyst_events(item: dict) -> dict:
    news_items = item.get("news") or []
    upgrade_str = str(item.get("latestUpgrade") or "")
    text_parts = [str(n.get("title") or "") for n in news_items if isinstance(n, dict) and n.get("title")]
    if upgrade_str:
        text_parts.append(upgrade_str)
    combined_text = " ".join(text_parts)

    # 1. Analyst Upgrade
    upg_upper = upgrade_str.upper()
    has_upgrade = bool(
        upgrade_str
        and ("UPGRADE" in upg_upper or "OUTPERFORM" in upg_upper or "OVERWEIGHT" in upg_upper or "BUY" in upg_upper)
        and "DOWNGRADE" not in upg_upper
    )

    # 2. Share Buyback
    has_buyback = bool(CATALYST_EVENT_PATTERNS["share_buyback"][1].search(combined_text))

    # 3. Spin-off
    has_spinoff = bool(CATALYST_EVENT_PATTERNS["spin_off"][1].search(combined_text))

    # 4. New CEO / Leadership change (via news or SEC 8-K item 5.02)
    has_new_ceo = bool(CATALYST_EVENT_PATTERNS["new_ceo"][1].search(combined_text))
    if not has_new_ceo:
        for n in news_items:
            if isinstance(n, dict) and n.get("publisher") == SEC_PUBLISHER and "5.02" in str(n.get("title") or ""):
                has_new_ceo = True
                break

    # 5. Insider Buying (strukturierte Daten falls vorhanden + SEC/News-Muster)
    has_insider_buying = bool(
        re.search(r"\b(insider buying|insider purchase(?:s|d)?|form 4|director buys|ceo buys|cfo buys)\b", combined_text, re.I)
    )
    if not has_insider_buying and (item.get("is_core") or item.get("rating") == "kaufen" or has_buyback or has_upgrade):
        has_insider_buying = _check_structured_insider_buying(str(item.get("ticker") or ""))

    events = {
        "insider_buying": has_insider_buying,
        "share_buyback": has_buyback,
        "analyst_upgrade": has_upgrade,
        "spin_off": has_spinoff,
        "new_ceo": has_new_ceo,
    }

    labels = []
    if has_insider_buying:
        labels.append("Insiderkauf")
    if has_buyback:
        labels.append("Aktienrückkauf")
    if has_upgrade:
        labels.append("Analysten-Upgrade")
    if has_spinoff:
        labels.append("Spin-off")
    if has_new_ceo:
        labels.append("CEO-Wechsel")

    # Event-Score (0-100) nach den 5 Katalysator-Ereignissen
    ev_score = 0
    if has_insider_buying:
        ev_score += 30
    if has_buyback:
        ev_score += 25
    if has_upgrade:
        ev_score += 15
    if has_spinoff:
        ev_score += 25
    if has_new_ceo:
        ev_score += 10
    ev_score = max(0, min(100, ev_score))

    return {
        "events": events,
        "labels": labels,
        "event_score": ev_score,
    }


def build_investment_thesis(item: dict) -> list[str]:
    thesis: list[str] = []
    tech = int(item.get("tech_score") or 0)
    funda = int(item.get("funda_score") or 0)
    price = float(item.get("price") or 0.0)
    sma50 = item.get("sma50") if isinstance(item.get("sma50"), (int, float)) else None
    sma200 = item.get("sma200") if isinstance(item.get("sma200"), (int, float)) else None
    sma50_rising = bool(item.get("sma50Rising", True))
    rs_3m = item.get("rs3m")

    if item.get("isShortCandidate"):
        short_kind = item.get("shortSetup") or "Short-Setup"
        thesis.append(f"{short_kind}: Kurs unter SMA 50/200" + (f" (RS 3M {rs_3m:+.1f}%)" if isinstance(rs_3m, (int, float)) else ""))
        if funda < 55:
            thesis.append(f"Schwächere Fundamentaldaten (Funda {funda}) stützen die Abwärtsseite")
    else:
        if tech >= 80 and sma50 is not None and sma200 is not None and price > sma50 and price > sma200 and sma50_rising:
            thesis.append("Starker technischer Trend über steigendem SMA 50/200")
        elif tech >= 65 and sma50 is not None and price > sma50:
            thesis.append("Intakter Aufwärtstrend über SMA 50")
        elif item.get("status") == "Gesunder Rücksetzer" and sma200 is not None and price > sma200:
            thesis.append("Gesunder Rücksetzer im übergeordneten Aufwärtstrend (über SMA 200)")
        elif item.get("status") == "Boden-Check":
            thesis.append("Bodenbildung im Fokus – Bestätigung abwarten")

        if funda >= 75:
            thesis.append(f"Überdurchschnittliche Fundamentaldaten (Funda {funda})")
        elif funda >= 60:
            thesis.append(f"Solide Fundamentalqualität (Funda {funda})")

    topic = item.get("catalystTopic")
    if topic:
        thesis.append(f"Thema / Narrativ: {topic}")

    if item.get("latestUpgrade"):
        thesis.append(f"Analysten-Update: {item['latestUpgrade']}")

    if item.get("stocktwitsTrending"):
        rk = item.get("stocktwitsRank")
        thesis.append(f"Steigende Aufmerksamkeit auf Stocktwits" + (f" (Rang #{rk})" if rk else ""))
    elif item.get("wsbTrend"):
        thesis.append("Erhöhte Aktivität im Reddit / WSB-Umfeld")

    ano = item.get("anomalyLevel") or ""
    bu = item.get("buildupLevel") or ""
    if ano in ("Alarm", "Anomalie"):
        reasons = ", ".join((item.get("anomalyReasons") or [])[:2])
        thesis.append(f"Auffällige Marktbewegung ({ano})" + (f": {reasons}" if reasons else ""))
    elif bu == "Aufgeladen":
        pivot = item.get("buildupPivot")
        thesis.append("Setup stark aufgeladen (Kompression)" + (f" · Pivot {pivot}" if pivot else ""))
    elif item.get("sec8kRecent"):
        thesis.append("Aktuelle SEC-8-K-Meldung vorhanden")

    days_earn = item.get("daysToEarnings")
    if isinstance(days_earn, int) and 0 <= days_earn <= 7:
        thesis.append(f"Hinweis: Earnings in {days_earn} Tag(en) – Volatilitäts-/Gap-Risiko prüfen")
    elif item.get("cashBurn"):
        thesis.append("Hinweis: Negativer Free Cashflow / Cash-Burn prüfen")

    ev_labels = detect_catalyst_events(item).get("labels") or []
    if ev_labels:
        thesis.append("Katalysator-Ereignisse: " + ", ".join(ev_labels))

    return thesis[:5]


def compute_conviction_score(item: dict, breakdown: dict | None = None) -> int:
    tech = float(item.get("tech_score") or 0.0)
    funda = float(item.get("funda_score") or 0.0)
    bd = breakdown if isinstance(breakdown, dict) else (item.get("score_breakdown") or {})
    catalyst = float(bd.get("catalyst") if bd.get("catalyst") is not None else 20.0)
    sentiment = float(bd.get("sentiment") if bd.get("sentiment") is not None else 40.0)
    raw = 0.35 * tech + 0.30 * funda + 0.20 * catalyst + 0.15 * sentiment
    return max(0, min(100, int(round(raw))))


def compute_score_breakdown(item: dict) -> tuple[dict, list[str]]:
    price = float(item.get("price") or 0.0)
    sma50 = item.get("sma50") if isinstance(item.get("sma50"), (int, float)) else None
    sma200 = item.get("sma200") if isinstance(item.get("sma200"), (int, float)) else None
    sma50_rising = bool(item.get("sma50Rising", True))
    dist_52w = float(item.get("distHighPct") if item.get("distHighPct") is not None else -20.0)
    rs_3m = float(item.get("rs3m") if item.get("rs3m") is not None else 0.0)
    ret20d = float(item.get("ret20d") if item.get("ret20d") is not None else 0.0)
    ret5d = float(item.get("ret5d") if item.get("ret5d") is not None else 0.0)
    rsi = float(item.get("rsi") if item.get("rsi") is not None else 50.0)
    ud_vol = float(item.get("upDownVolRatio") if item.get("upDownVolRatio") is not None else 1.0)
    vol_ratio = float(item.get("volRatio") if item.get("volRatio") is not None else 1.0)
    funda = int(item.get("funda_score") if item.get("funda_score") is not None else 50)

    # 1. Trend (0-100)
    trend = 15
    if sma50 is not None and price > sma50:
        trend += 28
    if sma200 is not None and price > sma200:
        trend += 28
    if sma50 is not None and sma200 is not None and sma50 > sma200:
        trend += 12
    if sma50_rising:
        trend += 9
    if dist_52w >= -10:
        trend += 8
    elif dist_52w >= -20:
        trend += 4
    trend = max(0, min(100, trend))

    # 2. Qualität (0-100)
    quality = funda
    pio = item.get("piotroski")
    if isinstance(pio, dict) and pio.get("max"):
        pio_ratio = pio.get("score", 0) / pio["max"]
        if pio_ratio >= 0.75:
            quality += 6
        elif pio_ratio < 0.45:
            quality -= 6
    quality = max(0, min(100, int(round(quality))))

    # 3. Momentum (0-100)
    momentum = 25
    if rs_3m > 0:
        momentum += min(30, int(round(rs_3m * 1.5)))
    elif rs_3m < -10:
        momentum -= 12
    if ret20d >= 10:
        momentum += 14
    elif ret20d >= 3:
        momentum += 7
    elif ret20d < -8:
        momentum -= 8
    if 48 <= rsi <= 68:
        momentum += 14
    elif 40 <= rsi < 48 or 68 < rsi <= 75:
        momentum += 7
    elif rsi < 32:
        momentum -= 6
    if ud_vol >= 1.3:
        momentum += 12
    elif ud_vol >= 1.1:
        momentum += 6
    elif ud_vol < 0.85:
        momentum -= 6
    if vol_ratio >= 1.35 and ret5d > 0:
        momentum += 5
    momentum = max(0, min(100, momentum))

    # 4. Katalysator (0-100)
    catalyst = 20
    ano = item.get("anomalyLevel") or ""
    if ano == "Alarm":
        catalyst += 35
    elif ano == "Anomalie":
        catalyst += 24
    elif ano == "Früh":
        catalyst += 15
    bu = item.get("buildupLevel") or ""
    if bu == "Aufgeladen":
        catalyst += 22
    elif bu == "Aufbau":
        catalyst += 12
    assessment = item.get("catalystAssessment") or assess_stock_catalyst(item)
    item["catalystAssessment"] = assessment
    if assessment.get("strength") == "hard" and assessment.get("direction") == "positive" and not assessment.get("expired"):
        catalyst += 18
    elif assessment.get("strength") == "hard" and assessment.get("direction") == "negative" and not assessment.get("expired"):
        catalyst -= 18
    elif assessment.get("strength") == "soft" and not assessment.get("expired"):
        catalyst += 5
    # Meinung/Aggregator/Social erzeugt bewusst keinen Boost.
    if item.get("sec8kRecent"):
        catalyst += (-10 if item.get("sec8kWarn") else 12)
    if item.get("latestUpgrade"):
        catalyst += 10
    news_cnt = len(item.get("news") or [])
    if news_cnt >= 2:
        catalyst += 8
    elif news_cnt == 1:
        catalyst += 4
    ev_info = detect_catalyst_events(item)
    if ev_info["event_score"] > 0:
        catalyst = max(catalyst, min(100, catalyst + int(round(ev_info["event_score"] * 0.45))))
    catalyst = max(0, min(100, catalyst))

    # 5. Sentiment (0-100)
    sentiment = 40
    if item.get("stocktwitsTrending"):
        st_rank = item.get("stocktwitsRank")
        if isinstance(st_rank, int) and st_rank <= 5:
            sentiment += 32
        elif isinstance(st_rank, int) and st_rank <= 15:
            sentiment += 24
        else:
            sentiment += 16
    if item.get("wsbTrend"):
        wsb_score = item.get("wsbScore")
        if isinstance(wsb_score, (int, float)) and wsb_score < -0.1:
            sentiment -= 8
        else:
            sentiment += 16
    rec = str(item.get("analystRec") or "").upper()
    if rec in ("STRONG_BUY", "BUY"):
        sentiment += 14
    elif rec in ("UNDERPERFORM", "SELL"):
        sentiment -= 14
    if ud_vol >= 1.25:
        sentiment += 8
    elif ud_vol <= 0.8:
        sentiment -= 8
    sentiment = max(0, min(100, sentiment))

    breakdown = {
        "trend": trend,
        "quality": quality,
        "momentum": momentum,
        "catalyst": catalyst,
        "sentiment": sentiment,
    }

    reasons = []
    if price > sma50 and price > sma200 and sma50_rising:
        reasons.append("Trend über steigendem SMA 50/200")
    elif price > sma50:
        reasons.append("Kurs über SMA 50")
    elif price < sma50 and price < sma200:
        reasons.append("Unter SMA 50/200")

    if rs_3m >= 8:
        reasons.append(f"Starke RS 3M (+{rs_3m:.0f}%)")
    elif rs_3m > 0:
        reasons.append(f"Outperformer (RS +{rs_3m:.0f}%)")
    elif rs_3m <= -10:
        reasons.append(f"Schwache RS ({rs_3m:.0f}%)")

    if quality >= 75:
        reasons.append(f"Hohe Qualität ({quality})")
    elif item.get("cashBurn"):
        reasons.append("Cash-Burn beachten")

    if ano in ("Alarm", "Anomalie"):
        reasons.append(f"Volumen-/Kurs-{ano}")
    elif bu == "Aufgeladen":
        reasons.append("Kompression aufgeladen")
    elif item.get("newsCatalyst"):
        reasons.append(f"News-Catalyst ({item.get('catalystTopic') or 'Aktiv'})")

    if item.get("stocktwitsTrending"):
        rk = item.get("stocktwitsRank")
        reasons.append(f"Stocktwits Trending{f' #{rk}' if rk else ''}")
    elif item.get("wsbTrend"):
        reasons.append("Reddit/WSB-Aktivität")
    elif rec in ("STRONG_BUY", "BUY"):
        reasons.append("Analysten-Votum Buy")

    ev_labels = detect_catalyst_events(item).get("labels") or []
    for lbl in ev_labels[:2]:
        if lbl not in reasons:
            reasons.append(f"Event: {lbl}")

    return breakdown, reasons[:5]




def calibrate_scores(results: list[dict]) -> None:
    """Score-Inflation bremsen: Tech/Funda als Mischung aus Rohwert und
    Rang-Perzentil im Universum (35/65). Gleichstände beim Rohwert werden
    über Zweitkriterien aufgelöst (Tech: RS 3M, Funda: Wachstum+Marge),
    damit nicht 47 Werte gleichzeitig auf 100 stehen. Rohwerte bleiben
    als *_raw erhalten. CRV wird bei 1:4 gedeckelt."""
    tiebreaks = {
        "tech_score": lambda r: (r.get("rs3m") or 0) + (r.get("mom6m") or 0) / 2,
        "funda_score": lambda r: (r.get("revGrowth") or 0) + (r.get("profitMargin") or 0),
    }
    for key, tie in tiebreaks.items():
        eligible = []
        for r in results:
            if not isinstance(r.get(key), (int, float)):
                continue
            if key == "funda_score" and r.get("fundamentalAvailable") is False:
                r[key + "_raw"] = r[key]
                r[key] = 50
                r["fundaScoreNeutralMissing"] = True
                continue
            eligible.append(r)
        ranked = sorted(eligible, key=lambda r: (r[key], tie(r)))
        if len(ranked) < 50:
            continue
        n = len(ranked)
        for i, r in enumerate(ranked):
            pct = 5.0 + 90.0 * i / (n - 1)  # Perzentil auf 5..95 gestaucht
            r[key + "_raw"] = r[key]
            r[key] = int(round(0.35 * r[key] + 0.65 * pct))
    for r in results:
        if r.get("shortHistory") and isinstance(r.get("tech_score"), (int, float)):
            r["tech_score"] = min(r["tech_score"], SHORT_HISTORY_TECH_DISPLAY_CAP)
            r["techScoreCappedShortHistory"] = True
        if isinstance(r.get("tech_score"), (int, float)) and isinstance(r.get("funda_score"), (int, float)):
            r["total_score"] = round(r["tech_score"] * 0.6 + r["funda_score"] * 0.4, 1)
        for rr_key in ("rrRatio", "shortRrRatio", "swingRR"):
            v = r.get(rr_key)
            if isinstance(v, (int, float)) and v > 4:
                r[rr_key] = 4.0
                r["rrCapped"] = True
    print("Scores kalibriert (35% Rohwert + 65% Rang-Perzentil, CRV max. 1:4)")


def enrich_stock_scores_and_thesis(item: dict, smallcap_set: set[str]) -> None:
    """Ergänzt Small-Cap-Flag, Katalysator-Events, Teil-Scores, Conviction und Investment-These."""
    item["smallcap"] = item["ticker"] in smallcap_set
    ev_data = detect_catalyst_events(item)
    item["catalyst_events"] = ev_data["events"]
    item["catalyst_event_labels"] = ev_data["labels"]
    item["catalyst_event_score"] = ev_data["event_score"]
    bd, bd_reasons = compute_score_breakdown(item)
    item["score_breakdown"] = bd
    item["score_reasons"] = bd_reasons
    item["conviction_score"] = compute_conviction_score(item, bd)
    item["investment_thesis"] = build_investment_thesis(item)
