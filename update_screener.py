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

CORE_UNIVERSE = [
    "ORCL", "IREN", "ZENA", "VLN", "RUN", "EOSE", "DFLI", "BTU", "NVVE",
    "DELL", "INTC", "AAPL", "VRT", "CLS", "CRWD", "LLY", "NVDA", "MU",
    "COHR", "AMBA", "ENR.DE", "RHM.DE", "SU.PA", "005930.KS", "000660.KS"
]

EXTRA_UNIVERSE = [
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
    "HAG.DE", "NDA.DE", "AFX.DE", "EVD.DE", "KRN.DE", "LEG.DE", "P911.DE",
    "DHER.DE", "HFG.DE", "TMV.DE", "SGL.DE", "WAF.DE", "SZG.DE", "G1A.DE"
]

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
}


def fetch_wiki_tables(url: str):
    resp = requests.get(url, headers=HEADERS, timeout=25)
    resp.raise_for_status()
    return pd.read_html(StringIO(resp.text))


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
            for sym in raw_vals:
                sym = sym.split("[")[0].strip().upper()
                if not sym or sym in ("NAN", "NONE", "-"):
                    continue
                if suffix == ".DE":
                    sym = sym.split(":")[-1].strip().replace(".DE", "") + ".DE"
                elif suffix == ".PA":
                    sym = sym.split(":")[-1].strip().replace(".PA", "") + ".PA"
                else:
                    if "." in sym and not sym.endswith((".DE", ".PA", ".KS", ".L", ".SW")):
                        sym = sym.replace(".", "-")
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

    for sym in CORE_UNIVERSE + sp500 + nasdaq100 + russell1000 + dax + mdax + sdax + cac40 + EXTRA_UNIVERSE:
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
    time.sleep(random.uniform(0.08, 0.25))
    try:
        info = yf.Ticker(sym).info or {}
        return sym, info
    except Exception:
        return sym, {}


def score_stock(sym: str, hist: pd.DataFrame, info: dict, sp500_3m_ret: float, core_set: set[str]) -> dict | None:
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

    rev
