import json
import math
import random
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from io import StringIO

import numpy as np
import pandas as pd
import requests
import yfinance as yf

MAX_TICKERS = 1000
BATCH_SIZE = 125
INFO_WORKERS = 6

SEED_UNIVERSE = [
    "ORCL", "IREN", "ZENA", "VLN", "RUN", "EOSE", "DFLI", "BTU", "NVVE",
    "DELL", "INTC", "AAPL", "VRT", "CLS", "CRWD", "LLY", "NVDA", "MU",
    "COHR", "AMBA", "ENR.DE", "RHM.DE", "SU.PA", "005930.KS", "000660.KS",
    "NBIS", "HIMS", "RKLB", "RDW", "BTDR", "CLSK", "MARA", "RIOT", "SMCI",
    "ARM", "MRVL", "AVGO", "TSM", "ASML", "SMH", "SOXL", "PLTR", "APP",
    "SNOW", "DDOG", "NET", "MDB", "COIN", "HOOD", "DKNG", "SOFI", "UPST",
    "AFRM", "CELH", "ONON", "DECK", "CAVA", "DUOL", "UBER", "ABNB", "DASH",
    "SHOP", "MELI", "NU", "SE", "GRAB", "BABA", "PDD", "JD", "BIDU",
    "BE", "HPE", "ZM", "BBY", "MLTX", "BBIO", "VRTX", "CHTR", "VKTX",
    "NVO", "SNDK", "TE", "CISS", "FTK", "METC", "KSS", "TMDX", "OKLO",
    "SMR", "CCJ", "UEC", "UUUU", "LEU", "VST", "CEG", "NRG", "TLN",
    "EQNR", "SHEL", "TTE", "BP", "XOM", "CVX", "OXY", "SLB", "HAL",
    "SIE.DE", "SAP.DE", "ALV.DE", "MUV2.DE", "DTE.DE", "IFX.DE", "MBG.DE",
    "BMW.DE", "VOW3.DE", "BAS.DE", "BAYN.DE", "AIR.PA", "MC.PA", "OR.PA",
    "SAN.PA", "RMS.PA", "KER.PA", "AI.PA", "DG.PA", "BNP.PA", "CS.PA",
    "HAG.DE", "NDA.DE", "AFX.DE", "KRN.DE", "LEG.DE", "P911.DE",
    "DHER.DE", "HFG.DE", "TMV.DE", "SGL.DE", "WAF.DE", "SZG.DE", "G1A.DE"
]

KNOWN_SUFFIXES = (".DE", ".PA", ".AS", ".KS", ".L", ".SW", ".TO", ".HK", ".MI", ".MC")

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
}


def fetch_wiki_tables(url: str):
    resp = requests.get(url, headers=HEADERS, timeout=25)
    resp.raise_for_status()
    return pd.read_html(StringIO(resp.text))


def normalize_ticker(raw_sym: str, default_suffix: str = "") -> str:
    sym = raw_sym.split("[")[0].strip().upper()
    if not sym or sym in ("NAN", "NONE", "-"):
        return ""

    if ":" in sym:
        sym = sym.split(":")[-1].strip()

    if any(sym.endswith(s) for s in KNOWN_SUFFIXES):
        return sym

    if default_suffix:
        return sym + default_suffix

    if "." in sym:
        sym = sym.replace(".", "-")

    return sym


def extract_symbols_from_tables(url: str, suffix: str = "") -> list[str]:
    try:
        tables = fetch_wiki_tables(url)
    except Exception as e:
        print(f"Fehler beim Laden von {url}: {e}")
        return []

    best_symbols = []
    candidate_cols = ["Symbol", "Ticker", "Ticker symbol", "WKN / Symbol", "Epic"]

    for df in tables:
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = [" ".join([str(c) for c in col]).strip() for col in df.columns]

        matched_col = None
        for col in df.columns:
            col_str = str(col).strip()
            if any(c.lower() == col_str.lower() or c.lower() in col_str.lower() for c in candidate_cols):
                matched_col = col
                break

        if matched_col is not None and len(df) >= 15:
            raw_vals = df[matched_col].dropna().astype(str).tolist()
            cleaned = []
            for raw in raw_vals:
                sym = normalize_ticker(raw, suffix)
                if sym:
                    cleaned.append(sym)

            if len(cleaned) > len(best_symbols):
                best_symbols = cleaned

    print(f"{url} -> {len(best_symbols)} Ticker extrahiert")
    return best_symbols


def build_ticker_universe() -> list[str]:
    sp500 = extract_symbols_from_tables("https://en.wikipedia.org/wiki/List_of_S%26P_500_companies")
    nasdaq100 = extract_symbols_from_tables("https://en.wikipedia.org/wiki/Nasdaq-100")
    russell1000 = extract_symbols_from_tables("https://en.wikipedia.org/wiki/Russell_1000_Index")
    dax = extract_symbols_from_tables("https://en.wikipedia.org/wiki/DAX", suffix=".DE")
    mdax = extract_symbols_from_tables("https://en.wikipedia.org/wiki/MDAX", suffix=".DE")
    sdax = extract_symbols_from_tables("https://en.wikipedia.org/wiki/SDAX", suffix=".DE")
    cac40 = extract_symbols_from_tables("https://en.wikipedia.org/wiki/CAC_40", suffix=".PA")

    combined = []
    seen = set()

    for sym in sp500 + nasdaq100 + russell1000 + dax + mdax + sdax + cac40 + SEED_UNIVERSE:
        if sym and sym not in seen:
            seen.add(sym)
            combined.append(sym)

    print(f"Gesamtpool vor Limit: {len(combined)} eindeutige Ticker")
    return combined[:MAX_TICKERS]


def compute_rsi_series(series: pd.Series, period: int = 14) -> pd.Series:
    delta = series.diff()
    gain = delta.clip(lower=0).rolling(window=period).mean()
    loss = (-delta.clip(upper=0)).rolling(window=period).mean()
    rs = gain / loss.replace(0, np.nan)
    return 100 - (100 / (1 + rs))


def _extract_single_history(df: pd.DataFrame, sym: str) -> pd.DataFrame | None:
    if df is None or df.empty:
        return None

    if not isinstance(df.columns, pd.MultiIndex):
        if "Close" not in df.columns:
            return None
        sub = pd.DataFrame({
            "Close": df["Close"],
            "Volume": df["Volume"] if "Volume" in df.columns else 0.0,
        }).dropna(subset=["Close"])
        return sub if len(sub) >= 60 else None

    lvl0 = set(df.columns.get_level_values(0))
    lvl1 = set(df.columns.get_level_values(1))

    if sym in lvl0:
        block = df[sym]
    elif "Close" in lvl0:
        block = pd.DataFrame({
            "Close": df["Close"][sym] if sym in df["Close"].columns else np.nan,
            "Volume": df["Volume"][sym] if ("Volume" in lvl0 and sym in df["Volume"].columns) else 0.0,
        })
    elif "Close" in lvl1:
        cols = {}
        for field in ("Close", "Volume"):
            matches = [c for c in df.columns if c[1] == field and (c[0] == sym or len(lvl0) == 1)]
            if matches:
                cols[field] = df[matches[0]]
        if "Close" not in cols:
            return None
        block = pd.DataFrame(cols)
    else:
        return None

    if "Close" not in block:
        return None

    close_s = block["Close"]
    if isinstance(close_s, pd.DataFrame):
        close_s = close_s.iloc[:, 0]

    if "Volume" in block:
        vol_s = block["Volume"]
        if isinstance(vol_s, pd.DataFrame):
            vol_s = vol_s.iloc[:, 0]
    else:
        vol_s = pd.Series(0.0, index=close_s.index)

    sub = pd.DataFrame({"Close": close_s, "Volume": vol_s}).dropna(subset=["Close"])
    return sub if len(sub) >= 60 else None


def download_history_batches(tickers: list[str]) -> dict[str, pd.DataFrame]:
    all_tickers = list(dict.fromkeys(["^GSPC"] + tickers))
    history_map: dict[str, pd.DataFrame] = {}

    for i in range(0, len(all_tickers), BATCH_SIZE):
        chunk = all_tickers[i:i + BATCH_SIZE]
        print(f"Lade Kurs-Batch {i // BATCH_SIZE + 1}/{(len(all_tickers) - 1) // BATCH_SIZE + 1} ({len(chunk)} Ticker)...")
        try:
            df = yf.download(
                chunk,
                period="1y",
                interval="1d",
                group_by="ticker",
                auto_adjust=True,
                threads=True,
                progress=False,
            )
            for sym in chunk:
                sub = _extract_single_history(df, sym)
                if sub is not None:
                    history_map[sym] = sub
        except Exception as e:
            print(f"Batch-Fehler bei Block {i}: {e}")
        time.sleep(0.9)

    return history_map


def fetch_info_single(sym: str) -> tuple[str, dict]:
    time.sleep(random.uniform(0.10, 0.30))
    try:
        t = yf.Ticker(sym)
        info = dict(t.info or {})

        if not info.get("targetMeanPrice"):
            try:
                pt = getattr(t, "analyst_price_targets", None)
                if isinstance(pt, dict):
                    if pt.get("mean") is not None:
                        info["targetMeanPrice"] = pt.get("mean")
                    if pt.get("high") is not None:
                        info["targetHighPrice"] = pt.get("high")
                    if pt.get("low") is not None:
                        info["targetLowPrice"] = pt.get("low")
                elif pt is not None and not getattr(pt, "empty", True):
                    row = pt.iloc[-1] if hasattr(pt, "iloc") else pt
                    for src_k, dst_k in (
                        ("mean", "targetMeanPrice"),
                        ("high", "targetHighPrice"),
                        ("low", "targetLowPrice"),
                    ):
                        if src_k in row and row[src_k] is not None:
                            info[dst_k] = float(row[src_k])
            except Exception:
                pass

        return sym, info
    except Exception:
        return sym, {}


def score_stock(sym: str, hist: pd.DataFrame, info: dict, sp500_3m_ret: float) -> dict | None:
    close = hist["Close"].dropna()
    volume = hist["Volume"].dropna() if "Volume" in hist else pd.Series(dtype=float)

    if len(close) < 65:
        return None

    price = float(close.iloc[-1])
    high_52w = float(close.max())
    low_60d = float(close.tail(60).min())
    dist_52w = ((price - high_52w) / high_52w) * 100.0 if high_52w > 0 else 0.0

    price_3m_ago = float(close.iloc[-63]) if len(close) >= 63 else float(close.iloc[0])
    ret_3m = ((price - price_3m_ago) / price_3m_ago) * 100.0 if price_3m_ago > 0 else 0.0
    rs_3m = ret_3m - sp500_3m_ret

    sma20_s = close.rolling(20).mean()
    sma50_s = close.rolling(50).mean()
    sma200_s = close.rolling(200).mean()

    sma20 = float(sma20_s.iloc[-1]) if pd.notna(sma20_s.iloc[-1]) else price
    sma50 = float(sma50_s.iloc[-1]) if pd.notna(sma50_s.iloc[-1]) else price
    sma200 = float(sma200_s.iloc[-1]) if (len(close) >= 200 and pd.notna(sma200_s.iloc[-1])) else sma50

    rsi_s = compute_rsi_series(close, 14)
    rsi = round(float(rsi_s.iloc[-1]), 1) if pd.notna(rsi_s.iloc[-1]) else 50.0

    avg_vol_20 = float(volume.tail(20).mean()) if len(volume) >= 20 else 0.0
    last_vol = float(volume.iloc[-1]) if len(volume) >= 1 else 0.0
    vol_spike = (last_vol > avg_vol_20 * 1.35) if avg_vol_20 > 0 else False

    tech_score = 0
    if price > sma50:
        tech_score += 25
    if price > sma200:
        tech_score += 25
    if sma50 > sma200:
        tech_score += 10
    if rs_3m > 0:
        tech_score += min(20, int(rs_3m * 1.2))
    if 45 <= rsi <= 68:
        tech_score += 10
    elif 30 <= rsi < 45:
        tech_score += 5
    if dist_52w >= -15:
        tech_score += 10
    tech_score = max(0, min(100, tech_score))

    rev_growth = info.get("revenueGrowth") if info else None
    roe = info.get("returnOnEquity") if info else None
    profit_margin = info.get("profitMargins") if info else None
    fwd_pe = info.get("forwardPE") if info else None
    debt_eq = info.get("debtToEquity") if info else None
    div_yield = info.get("dividendYield") if info else None
    target_mean = info.get("targetMeanPrice") if info else None
    target_high = info.get("targetHighPrice") if info else None
    target_low = info.get("targetLowPrice") if info else None
    rec_key = (info.get("recommendationKey") or info.get("recommendationMean")) if info else None

    if not info:
        funda_score = 50
    else:
        funda_score = 45
        if isinstance(rev_growth, (int, float)):
            if rev_growth > 0.20:
                funda_score += 20
            elif rev_growth > 0.08:
                funda_score += 12
            elif rev_growth > 0:
                funda_score += 5
            else:
                funda_score -= 10

        if isinstance(roe, (int, float)):
            if roe > 0.18:
                funda_score += 15
            elif roe > 0.08:
                funda_score += 8
            elif roe < 0:
                funda_score -= 10

        if isinstance(profit_margin, (int, float)):
            if profit_margin > 0.15:
                funda_score += 15
            elif profit_margin > 0.05:
                funda_score += 8
            elif profit_margin < 0:
                funda_score -= 8

        if isinstance(fwd_pe, (int, float)) and 0 < fwd_pe < 25:
            funda_score += 10

        if isinstance(debt_eq, (int, float)) and debt_eq > 200:
            funda_score -= 10

        funda_score = max(0, min(100, funda_score))

    total_score = round(tech_score * 0.6 + funda_score * 0.4, 1)

    if price > sma50 and price > sma200 and rs_3m > 5 and rsi <= 72:
        status = "Starker Aufwärtstrend"
    elif price > sma50 and price <= sma200:
        status = "Erster Ausbruch"
    elif price <= sma50 and price > sma200 and rsi < 45:
        status = "Gesunder Rücksetzer"
    elif price <= sma50 and price > sma200:
        status = "Trend-Abkühlung"
    elif price < sma200 and dist_52w < -25 and rsi >= 42 and price > sma20:
        status = "Boden-Check"
    elif price < sma50 and price < sma200 and dist_52w < -20:
        status = "Korrektur / Abwärtstrend"
    elif price < sma200 and rs_3m < -10:
        status = "Klarer Abwärtstrend"
    else:
        status = "Seitwärts / Schwach"

    if isinstance(div_yield, (int, float)) and div_yield >= 0.032:
        strategy = "Dividende"
    elif dist_52w <= -25 and funda_score >= 55:
        strategy = "Turnaround"
    elif isinstance(profit_margin, (int, float)) and profit_margin >= 0.18 and (not isinstance(rev_growth, (int, float)) or rev_growth < 0.12):
        strategy = "Cashflow"
    else:
        strategy = "Wachstum"

    is_trend_buy = (total_score >= 56 and price > sma50 and status == "Starker Aufwärtstrend")
    is_breakout_buy = (total_score >= 55 and price > sma50 and status == "Erster Ausbruch" and (rs_3m > -3 or vol_spike))
    is_pullback_buy = (status == "Gesunder Rücksetzer" and price > sma200 and funda_score >= 60 and rsi >= 32)
    is_bottom_buy = (status == "Boden-Check" and total_score >= 52 and (rs_3m > -5 or vol_spike))

    if is_trend_buy or is_breakout_buy or is_pullback_buy or is_bottom_buy:
        rating = "kaufen"
    elif total_score < 38 or status == "Klarer Abwärtstrend":
        rating = "verkaufen"
    else:
        rating = "halten"

    if rating == "kaufen":
        if is_pullback_buy:
            setup_label = "Pullback-Chance"
        elif is_breakout_buy:
            setup_label = "Ausbruch-Setup"
        elif is_bottom_buy:
            setup_label = "Boden-Rebound"
        else:
            setup_label = "Trend-Fortsetzung"
    elif rating == "verkaufen":
        setup_label = "Schwacher Trend"
    else:
        setup_label = "Beobachten"

    ref_buy1 = min(price, sma20, sma50) if price > sma50 else min(sma20, sma50)
    buy_zone_1_low = round(ref_buy1 * 0.97, 2)
    buy_zone_1_high = round(ref_buy1 * 1.01, 2)
    dist_bz1_pct = round(((price - buy_zone_1_high) / buy_zone_1_high) * 100.0, 1) if buy_zone_1_high > 0 else 0.0

    ref_buy2 = min(sma200, low_60d * 1.03) if sma200 > 0 else low_60d
    if ref_buy2 >= buy_zone_1_low:
        ref_buy2 = round(buy_zone_1_low * 0.92, 2)
    buy_zone_2_low = round(ref_buy2 * 0.96, 2)
    buy_zone_2_high = round(ref_buy2 * 1.01, 2)

    sell_ref = high_52w
    if isinstance(target_mean, (int, float)) and target_mean > price * 1.03:
        sell_ref = max(high_52w, float(target_mean))
    sell_zone_low = round(sell_ref * 0.97, 2)
    sell_zone_high = round(sell_ref * 1.03, 2)

    upside_pct = None
    if isinstance(target_mean, (int, float)) and target_mean > 0 and price > 0:
        upside_pct = round(((float(target_mean) - price) / price) * 100.0, 1)

    chance = max(1, min(5, math.ceil(total_score / 20)))

    daily_vol = float(close.pct_change().dropna().std() * np.sqrt(252) * 100)
    if daily_vol < 25:
        risk = 2
    elif daily_vol < 40:
        risk = 3
    elif daily_vol < 60:
        risk = 4
    else:
        risk = 5

    name = info.get("shortName") or info.get("longName") or sym
    currency = info.get("currency") or ("EUR" if sym.endswith((".DE", ".PA", ".AS", ".MI", ".MC")) else "USD")
    sector = info.get("sector") or "Sonstige"
    country = info.get("country") or ("Germany" if sym.endswith(".DE") else ("France" if sym.endswith(".PA") else "USA"))
    isin = info.get("isin") or "—"

    tail_close = close.tail(60)
    tail_sma50 = sma50_s.tail(60)
    tail_rsi = rsi_s.tail(60)

    history_pts = [round(float(x), 2) for x in tail_close.tolist()]
    sma50_pts = [round(float(x), 2) if pd.notna(x) else None for x in tail_sma50.tolist()]
    rsi_pts = [round(float(x), 1) if pd.notna(x) else 50.0 for x in tail_rsi.tolist()]

    return {
        "ticker": sym,
        "name": name,
        "isin": isin,
        "is_core": False,
        "tag": setup_label,
        "setup_label": setup_label,
        "strategy": strategy,
        "rating": rating,
        "status": status,
        "country": country,
        "sector": sector,
        "currency": currency,
        "price": round(price, 2),
        "sma50": round(sma50, 2),
        "sma200": round(sma200, 2),
        "high52w": round(high_52w, 2),
        "distHighPct": round(dist_52w, 1),
        "distBuyZone1Pct": dist_bz1_pct,
        "chance": chance,
        "risk": risk,
        "tech_score": tech_score,
        "funda_score": funda_score,
        "total_score": total_score,
        "mom3m": round(ret_3m, 1),
        "rs3m": round(rs_3m, 1),
        "rsi": rsi,
        "avgVolume": int(avg_vol_20),
        "forwardPE": round(float(fwd_pe), 1) if isinstance(fwd_pe, (int, float)) and fwd_pe > 0 else "—",
        "revGrowth": round(float(rev_growth) * 100, 1) if isinstance(rev_growth, (int, float)) else None,
        "profitMargin": round(float(profit_margin) * 100, 1) if isinstance(profit_margin, (int, float)) else None,
        "roe": round(float(roe) * 100, 1) if isinstance(roe, (int, float)) else None,
        "targetMean": round(float(target_mean), 2) if isinstance(target_mean, (int, float)) and target_mean > 0 else None,
        "targetHigh": round(float(target_high), 2) if isinstance(target_high, (int, float)) and target_high > 0 else None,
        "targetLow": round(float(target_low), 2) if isinstance(target_low, (int, float)) and target_low > 0 else None,
        "upsidePct": upside_pct,
        "analystRec": str(rec_key).upper() if rec_key is not None else "—",
        "buyZone1": f"{buy_zone_1_low} – {buy_zone_1_high}",
        "buyZone1Low": buy_zone_1_low,
        "buyZone1High": buy_zone_1_high,
        "buyZone2": f"{buy_zone_2_low} – {buy_zone_2_high}",
        "sellZone": f"{sell_zone_low} – {sell_zone_high}",
        "history": history_pts,
        "sma50Series": sma50_pts,
        "rsiSeries": rsi_pts,
    }


def mark_dynamic_focus_list(
    results: list[dict],
    max_focus: int = 20,
    max_trend_continuation: int = 8,
) -> None:
    candidates = []
    for item in results:
        if item["rating"] != "kaufen":
            continue
        if item["total_score"] < 68 or item["rs3m"] <= 0:
            continue
        if item["avgVolume"] < 750_000:
            continue
        if item["rsi"] > 65:
            continue

        near_entry = (item["distBuyZone1Pct"] <= 3.5 and item["rsi"] >= 35)
        strong_leader = (item["tech_score"] >= 80 and item["funda_score"] >= 65)

        if near_entry or strong_leader:
            candidates.append(item)

    candidates.sort(
        key=lambda x: (
            x["setup_label"] in ("Pullback-Chance", "Ausbruch-Setup"),
            x["total_score"],
            x["rs3m"],
        ),
        reverse=True,
    )

    selected = []
    trend_count = 0

    for item in candidates:
        if len(selected) >= max_focus:
            break
        if item["setup_label"] == "Trend-Fortsetzung":
            if trend_count >= max_trend_continuation:
                continue
            trend_count += 1
        selected.append(item)

    focus_tickers = {c["ticker"] for c in selected}
    for item in results:
        item["is_core"] = item["ticker"] in focus_tickers
    print(f"Dynamische Fokus-Liste abgeleitet: {len(focus_tickers)} Setups (davon Trend-Fortsetzung: {trend_count})")


def main():
    tickers = build_ticker_universe()

    history_map = download_history_batches(tickers)
    print(f"Gültige Kursreihen geladen: {len(history_map)} / {len(tickers)}")

    sp500_hist = history_map.get("^GSPC")
    if sp500_hist is not None and len(sp500_hist["Close"]) >= 63:
        sp_c = sp500_hist["Close"].dropna()
        sp500_3m_ret = ((float(sp_c.iloc[-1]) - float(sp_c.iloc[-63])) / float(sp_c.iloc[-63])) * 100.0
    else:
        sp500_3m_ret = 0.0

    valid_symbols = [s for s in tickers if s in history_map]

    info_map = {}
    with ThreadPoolExecutor(max_workers=INFO_WORKERS) as executor:
        futures = {executor.submit(fetch_info_single, sym): sym for sym in valid_symbols}
        for idx, future in enumerate(as_completed(futures), 1):
            sym, info = future.result()
            info_map[sym] = info
            if idx % 100 == 0:
                print(f"Fundamentaldaten geladen: {idx}/{len(valid_symbols)}")

    results = []
    for sym in valid_symbols:
        item = score_stock(sym, history_map[sym], info_map.get(sym, {}), sp500_3m_ret)
        if item is not None:
            results.append(item)

    mark_dynamic_focus_list(results, max_focus=20, max_trend_continuation=8)
    results.sort(key=lambda x: (x["is_core"], x["total_score"]), reverse=True)

    payload = {
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "benchmark_mom3m": round(sp500_3m_ret, 1),
        "count": len(results),
        "stocks": results,
    }

    with open("data.json", "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)

    print(f"Fertig! {len(results)} Aktien in data.json gespeichert.")


if __name__ == "__main__":
    main()
