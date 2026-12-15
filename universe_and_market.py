import json
import math
import os
import re
import time
from collections import defaultdict
from datetime import datetime, timezone
from io import StringIO

import numpy as np
import pandas as pd
import requests
import yfinance as yf

from news_and_events import HEADERS, _ascii_lower, _clean_company_name, warn

NAME_OVERRIDES = {
    "005930.KS": "Samsung Electronics",
    "ENR.DE": "Siemens Energy AG",
}
MAX_TICKERS = 1200
MOMENTUM_RET20D = 15.0
MOMENTUM_RET5D = 8.0
RECOVERY_MIN_RET10D = 3.0
BATCH_SIZE = 125
MAX_DISCOVERED_TICKERS = 95
ANOMALY_MIN_TURNOVER = 150_000.0

GENERIC_CATALYST_QUERIES = [
    "stock rally contract deal",
    "earnings beat raises guidance stock",
    "analyst upgrade price target raised",
    "breakout surge volume stock",
    "FDA approval clinical trial breakthrough",
]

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
    "IONQ", "RGTI", "QBTS", "QUBT", "ARQQ", "LAES", "AAOI", "ALAB", "CRDO",
    "SIE.DE", "SAP.DE", "ALV.DE", "MUV2.DE", "DTE.DE", "IFX.DE", "MBG.DE",
    "BMW.DE", "VOW3.DE", "BAS.DE", "BAYN.DE", "AIR.PA", "MC.PA", "OR.PA",
    "SAN.PA", "RMS.PA", "KER.PA", "AI.PA", "DG.PA", "BNP.PA", "CS.PA",
    "HAG.DE", "NDA.DE", "AFX.DE", "KRN.DE", "LEG.DE", "P911.DE",
    "DHER.DE", "HFG.DE", "TMV.DE", "SGL.DE", "WAF.DE", "SZG.DE", "G1A.DE",
]

NON_EQUITY_SYMBOLS = {
    "BTC", "ETH", "SOL", "XRP", "DOGE", "ADA", "AVAX", "LINK", "DOT", "SHIB",
    "GLD", "SLV", "USO", "UNG", "UUP", "TLT", "HYG", "LQD", "SPY", "QQQ",
    "IWM", "DIA", "VOO", "VTI", "XBI", "XLF", "XLE", "XLK", "XLV", "XLI",
    "XLP", "XLY", "XLB", "XLU", "XLRE", "ARKK", "SQQQ", "TQQQ", "UVXY", "VXX",
    "MACRO",
}

KNOWN_SUFFIXES = (".DE", ".PA", ".AS", ".KS", ".L", ".SW", ".TO", ".HK", ".MI", ".MC")
BENCHMARKS = {
    ".DE": ("^GDAXI", "DAX"),
    ".PA": ("^FCHI", "CAC 40"),
    ".KS": ("^KS11", "KOSPI"),
    ".HK": ("^HSI", "Hang Seng"),
}
DEFAULT_BENCH = ("^GSPC", "S&P 500")
SNAPSHOT_FILE = "score_history.json"
SNAPSHOT_KEEP_DAYS = 400
WATCHLIST_FILES = ("watchlist.json", "alphapulse-watchlist-backup.json")
WARNINGS: list[str] = []

SDAX_URL = "https://de.wikipedia.org/wiki/SDAX"
RESOLVE_CACHE_FILE = "ticker_resolve_cache.json"
IWM_CSV_URLS = [
    "https://www.ishares.com/us/products/239710/ishares-russell-2000-etf/1467271812596.ajax?fileType=csv&fileName=IWM_holdings&dataType=fund",
    "https://www.ishares.com/us/products/239710/ishares-russell-2000-etf/1521942788811.ajax?fileType=csv&fileName=IWM_holdings&dataType=fund",
]
IWM_FALLBACK_URL = "https://stockanalysis.com/list/russell-2000-stocks/"
SMALLCAP_CACHE_FILE = "smallcap_cache.json"
SMALLCAP_LIST_REFRESH_DAYS = 7
SMALLCAP_SCAN_REFRESH_HOURS = 6
MAX_SMALLCAP_KEEP = 350
MIN_SMALLCAP_LIST = 1000
NAME_TO_TICKER = {"ROBINHOOD": "HOOD", "BLOOM": "BE", "CIPHER": "CIFR", "BROADCOM": "AVGO"}
VALID_TICKER_RE = re.compile(r"^[A-Z]{1,5}(-[A-Z])?$")
BLOCKED_TICKERS = {"ECV.DE", "MACRO"}


def _load_json_file(path: str) -> dict:
    try:
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    return data
    except Exception:
        pass
    return {}


def _save_json_file(path: str, data: dict) -> None:
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1, sort_keys=True)
    except Exception:
        pass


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


def sanitize_symbol(sym: str) -> str:
    sym = NAME_TO_TICKER.get(sym, sym)
    if sym in BLOCKED_TICKERS:
        return ""
    if any(sym.endswith(s) for s in KNOWN_SUFFIXES):
        return sym
    return sym if VALID_TICKER_RE.match(sym) else ""


def extract_symbols_from_tables(url: str, suffix: str = "") -> list[str]:
    try:
        tables = fetch_wiki_tables(url)
    except Exception as e:
        warn(f"Index-Liste nicht ladbar: {url} ({e})")
        return []
    best_symbols = []
    candidate_cols = ["Symbol", "Ticker", "Ticker symbol", "WKN / Symbol", "Epic", "Code"]
    for df in tables:
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = [" ".join([str(c) for c in col]).strip() for col in df.columns]
        matched_col = None
        for col in df.columns:
            if any(c.lower() in str(col).strip().lower() for c in candidate_cols):
                matched_col = col
                break
        if matched_col is not None and len(df) >= 15:
            cleaned = [normalize_ticker(raw, suffix) for raw in df[matched_col].dropna().astype(str).tolist()]
            cleaned = [s for s in cleaned if s]
            if len(cleaned) > len(best_symbols):
                best_symbols = cleaned
    return best_symbols


def _extract_ticker_from_quote(entry: dict) -> str:
    if not isinstance(entry, dict):
        return ""
    quote_type = str(entry.get("quoteType") or entry.get("typeDisp") or "").upper()
    if quote_type and quote_type not in ("EQUITY", "STOCK", "ETF"):
        return ""
    raw_sym = str(entry.get("symbol") or "").strip().upper()
    if not raw_sym or raw_sym.startswith("^") or "=" in raw_sym or raw_sym in NON_EQUITY_SYMBOLS:
        return ""
    return normalize_ticker(raw_sym)


def fetch_stocktwits_trending() -> dict[str, dict]:
    trending: dict[str, dict] = {}
    try:
        resp = requests.get("https://api.stocktwits.com/api/2/trending/symbols.json", headers=HEADERS, timeout=15)
        if resp.status_code == 200:
            data = resp.json()
            for rank, item in enumerate((data.get("symbols") if isinstance(data, dict) else []) or [], 1):
                if not isinstance(item, dict):
                    continue
                raw_sym = str(item.get("symbol") or "").strip().upper()
                if not raw_sym or "." in raw_sym or "-" in raw_sym:
                    continue
                sym = normalize_ticker(raw_sym)
                if sym and sym not in NON_EQUITY_SYMBOLS:
                    trending[sym] = {"rank": rank, "watchlistCount": int(item.get("watchlist_count") or 0)}
    except Exception as e:
        warn(f"Stocktwits-Trending nicht ladbar: {e}")
    return trending


def fetch_yahoo_movers() -> set[str]:
    movers: set[str] = set()
    screen_fn = getattr(yf, "screen", None)
    if screen_fn is None:
        return movers
    for scr_name in ("day_gainers", "most_actives"):
        try:
            res = screen_fn(scr_name, count=25)
            for q in (res.get("quotes") if isinstance(res, dict) else []) or []:
                sym = _extract_ticker_from_quote(q)
                if sym:
                    movers.add(sym)
        except Exception:
            pass
        time.sleep(0.3)
    return movers


def discover_dynamic_signals(existing_tickers: list[str], max_new: int = MAX_DISCOVERED_TICKERS) -> tuple[dict[str, dict], set[str]]:
    existing_set = set(existing_tickers)
    st_trending = {sanitize_symbol(k): v for k, v in fetch_stocktwits_trending().items() if sanitize_symbol(k)}
    yh_movers = {s for s in map(sanitize_symbol, fetch_yahoo_movers()) if s}
    news_hits: set[str] = set()
    search_cls = getattr(yf, "Search", None)
    if search_cls is not None:
        for query in GENERIC_CATALYST_QUERIES:
            try:
                res = search_cls(query, max_results=12, news_count=8)
                for q in getattr(res, "quotes", None) or []:
                    sym = sanitize_symbol(_extract_ticker_from_quote(q))
                    if sym:
                        news_hits.add(sym)
            except Exception:
                pass
            time.sleep(0.35)
    new_symbols: set[str] = set()
    for sym in list(st_trending.keys()) + list(yh_movers) + list(news_hits):
        if sym not in existing_set and sym not in new_symbols:
            if len(new_symbols) >= max_new:
                break
            new_symbols.add(sym)
    signal_meta: dict[str, dict] = {}
    for sym in set(st_trending.keys()) | yh_movers | news_hits:
        signal_meta[sym] = {
            "stocktwits": sym in st_trending,
            "stRank": st_trending[sym]["rank"] if sym in st_trending else None,
            "yahooMover": sym in yh_movers,
            "newsHit": sym in news_hits,
        }
    return signal_meta, new_symbols


def _resolve_name_to_ticker(name: str, suffix: str = ".DE") -> str:
    search_cls = getattr(yf, "Search", None)
    if search_cls is None:
        return ""
    cleaned = _clean_company_name(name)
    words = cleaned.split(" ")
    queries = list(dict.fromkeys([cleaned, _ascii_lower(cleaned), " ".join(words[:2]), cleaned + " AG", str(name)]))
    first_word = re.sub(r"[^a-z0-9&]", "", _ascii_lower(words[0])) if words and words[0] else ""
    for query in queries:
        if not query.strip():
            continue
        try:
            quotes = getattr(search_cls(query, max_results=15, news_count=0), "quotes", None) or []
        except Exception:
            continue
        for q in quotes:
            if not isinstance(q, dict):
                continue
            qt = str(q.get("quoteType") or "").upper()
            sym = str(q.get("symbol") or "").upper()
            if qt != "EQUITY" or not sym.endswith(suffix):
                continue
            label = re.sub(r"[^a-z0-9& ]", "", _ascii_lower(str(q.get("shortname") or "") + " " + str(q.get("longname") or "")))
            if first_word and first_word not in label:
                continue
            return sym
        time.sleep(0.2)
    return ""


def resolve_index_by_names(url: str, label: str, suffix: str = ".DE") -> list[str]:
    try:
        tables = fetch_wiki_tables(url)
    except Exception as e:
        warn(f"{label}-Liste nicht ladbar: {e}")
        return []
    names: list[str] = []
    for df in tables:
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = [" ".join(str(c) for c in col).strip() for col in df.columns]
        cols = {str(c).strip().lower(): c for c in df.columns}
        if "name" in cols and ("branche" in cols or "sitz" in cols) and len(df) >= 3:
            for v in df[cols["name"]].dropna().astype(str).tolist():
                v = v.strip()
                if v and v.lower() not in ("nan", "name"):
                    names.append(v)
    names = list(dict.fromkeys(names))
    if len(names) < 30:
        return []
    cache = _load_json_file(RESOLVE_CACHE_FILE)
    symbols: list[str] = []
    new_hits = 0
    for name in names:
        key = f"{label}|{name}"
        sym = cache.get(key)
        if not sym:
            sym = _resolve_name_to_ticker(name, suffix)
            time.sleep(0.35)
            if sym:
                cache[key] = sym
                new_hits += 1
        if sym:
            symbols.append(sym)
    if new_hits:
        _save_json_file(RESOLVE_CACHE_FILE, cache)
    return symbols


def _parse_ishares_csv(text: str) -> list[str]:
    lines = text.splitlines()
    start = next((i for i, ln in enumerate(lines) if ln.lstrip("\ufeff").replace('"', "").strip().lower().startswith("ticker,")), None)
    if start is None:
        raise ValueError("Kopfzeile 'Ticker' nicht gefunden")
    df = pd.read_csv(StringIO("\n".join(lines[start:])), on_bad_lines="skip")
    df.columns = [str(c).strip() for c in df.columns]
    if "Asset Class" in df.columns:
        df = df[df["Asset Class"].astype(str).str.lower() == "equity"]
    out = []
    for raw in df["Ticker"].dropna().astype(str).tolist():
        sym = normalize_ticker(raw)
        if sym and sym != "-" and sym not in NON_EQUITY_SYMBOLS:
            out.append(sym)
    return out


def _yahoo_smallcap_screen(max_pages: int = 12) -> list[str]:
    screen_fn = getattr(yf, "screen", None)
    eq_cls = getattr(yf, "EquityQuery", None)
    if screen_fn is None or eq_cls is None:
        return []
    out: list[str] = []
    try:
        query = eq_cls("and", [
            eq_cls("eq", ["region", "us"]),
            eq_cls("is-in", ["exchange", "NMS", "NYQ", "NGM", "NCM", "ASE"]),
            eq_cls("btwn", ["intradaymarketcap", 200_000_000, 40_000_000_000]),
            eq_cls("gt", ["intradayprice", 1.5]),
            eq_cls("gt", ["avgdailyvol3m", 300_000]),
        ])
        for page in range(max_pages):
            quotes = (screen_fn(query, offset=page * 250, size=250, sortField="avgdailyvol3m", sortAsc=False) or {}).get("quotes") or []
            if not quotes:
                break
            for q in quotes:
                sym = _extract_ticker_from_quote(q)
                if sym:
                    out.append(sym)
            time.sleep(0.5)
    except Exception:
        pass
    return list(dict.fromkeys(out))


def _yahoo_german_screen(max_pages: int = 3, keep: int = 250) -> list[str]:
    screen_fn = getattr(yf, "screen", None)
    eq_cls = getattr(yf, "EquityQuery", None)
    if screen_fn is None or eq_cls is None:
        return []
    out: list[str] = []
    try:
        query = eq_cls("and", [
            eq_cls("eq", ["region", "de"]),
            eq_cls("btwn", ["intradaymarketcap", 20_000_000, 3_000_000_000]),
            eq_cls("gt", ["intradayprice", 0.3]),
            eq_cls("gt", ["avgdailyvol3m", 20_000]),
        ])
        for page in range(max_pages):
            quotes = (screen_fn(query, offset=page * 250, size=250, sortField="avgdailyvol3m", sortAsc=False) or {}).get("quotes") or []
            if not quotes:
                break
            for q in quotes:
                sym = _extract_ticker_from_quote(q)
                if sym and sym.endswith(".DE"):
                    out.append(sym)
            time.sleep(0.5)
    except Exception:
        pass
    return list(dict.fromkeys(out))[:keep]


def fetch_russell2000_list() -> list[str]:
    cache = _load_json_file(SMALLCAP_CACHE_FILE)
    try:
        age_days = (datetime.now(timezone.utc) - datetime.fromisoformat(cache.get("list_updated", ""))).total_seconds() / 86400.0
    except Exception:
        age_days = 999.0
    if cache.get("list") and age_days < SMALLCAP_LIST_REFRESH_DAYS and len(cache["list"]) >= MIN_SMALLCAP_LIST:
        return list(cache["list"])
    symbols: list[str] = []
    for url in IWM_CSV_URLS:
        try:
            resp = requests.get(url, headers={**HEADERS, "Accept": "text/csv,*/*", "Referer": "https://www.ishares.com/"}, timeout=40)
            resp.raise_for_status()
            symbols = _parse_ishares_csv(resp.text)
            if len(symbols) >= MIN_SMALLCAP_LIST:
                break
        except Exception:
            pass
    if len(symbols) < MIN_SMALLCAP_LIST:
        symbols = list(dict.fromkeys(symbols + extract_symbols_from_tables(IWM_FALLBACK_URL) + _yahoo_smallcap_screen()))
    if len(symbols) >= MIN_SMALLCAP_LIST:
        cache["list"] = symbols
        cache["list_updated"] = datetime.now(timezone.utc).isoformat()
        _save_json_file(SMALLCAP_CACHE_FILE, cache)
    return symbols


def smallcap_cache_is_fresh() -> list[str] | None:
    cache = _load_json_file(SMALLCAP_CACHE_FILE)
    try:
        age_h = (datetime.now(timezone.utc) - datetime.fromisoformat(cache.get("scan_updated", ""))).total_seconds() / 3600.0
    except Exception:
        return None
    if len(cache.get("list") or []) < MIN_SMALLCAP_LIST:
        return None
    if cache.get("chosen") and 0 <= age_h < SMALLCAP_SCAN_REFRESH_HOURS:
        return list(cache["chosen"])
    return None


def select_active_smallcaps(candidates: list[str], history_map: dict, signal_meta: dict) -> list[str]:
    scored = []
    for sym in candidates:
        h = history_map.get(sym)
        if h is None or len(h) < 65:
            continue
        close = h["Close"].dropna()
        vol = h["Volume"].reindex(close.index).fillna(0.0)
        if len(close) < 65:
            continue
        price = float(close.iloc[-1])
        avg_vol = float(vol.tail(20).mean())
        if price < 1.5 or avg_vol < 300_000 or price * avg_vol < 2_000_000:
            continue
        vol_ratio = float(vol.tail(3).mean() / avg_vol) if avg_vol > 0 else 1.0
        ret5 = price / float(close.iloc[-6]) - 1.0
        ret20 = price / float(close.iloc[-21]) - 1.0
        meta = signal_meta.get(sym) or {}
        news = bool(meta.get("stocktwits") or meta.get("yahooMover") or meta.get("newsHit"))
        if not (news or vol_ratio >= 1.8 or abs(ret5) >= 0.08 or abs(ret20) >= 0.25):
            continue
        scored.append(((3.0 if news else 0.0) + min(vol_ratio, 4.0) + abs(ret5) * 10.0 + abs(ret20) * 3.0, sym))
    scored.sort(reverse=True)
    return [s for _, s in scored[:MAX_SMALLCAP_KEEP]]


def load_extra_tickers(path: str = "extra_tickers.txt") -> list[str]:
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = f.read().replace(",", "\n").splitlines()
    except FileNotFoundError:
        return []
    return list(dict.fromkeys([line.split("#")[0].strip().upper() for line in raw if line.split("#")[0].strip()]))


def load_theme_tickers(path: str = "themes.json") -> list[str]:
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return []
    out = []
    for th in data.get("themes", []):
        for sym in th.get("tickers", []):
            if str(sym).strip():
                out.append(str(sym).strip().upper())
    return list(dict.fromkeys(out))


def build_ticker_universe() -> tuple[list[str], dict[str, dict]]:
    sp500 = extract_symbols_from_tables("https://en.wikipedia.org/wiki/List_of_S%26P_500_companies")
    nasdaq100 = extract_symbols_from_tables("https://en.wikipedia.org/wiki/List_of_NASDAQ-100_companies")
    dax = extract_symbols_from_tables("https://en.wikipedia.org/wiki/DAX", suffix=".DE")
    mdax = extract_symbols_from_tables("https://en.wikipedia.org/wiki/MDAX", suffix=".DE")
    sdax = resolve_index_by_names(SDAX_URL, "SDAX")
    cac40 = extract_symbols_from_tables("https://en.wikipedia.org/wiki/CAC_40", suffix=".PA")
    de_small = _yahoo_german_screen()

    base_combined = []
    seen = set()
    for sym in SEED_UNIVERSE + load_extra_tickers() + load_theme_tickers() + sp500 + nasdaq100 + dax + mdax + sdax + cac40 + de_small:
        if sym and sym not in seen and sym not in BLOCKED_TICKERS:
            seen.add(sym)
            base_combined.append(sym)

    base_pool = base_combined[: max(100, MAX_TICKERS - MAX_DISCOVERED_TICKERS)]
    signal_meta, new_symbols = discover_dynamic_signals(base_pool, max_new=MAX_DISCOVERED_TICKERS)
    final_pool = list(base_pool)
    final_seen = set(final_pool)
    for sym in new_symbols:
        if sym not in final_seen and len(final_pool) < MAX_TICKERS:
            final_seen.add(sym)
            final_pool.append(sym)
    return final_pool, signal_meta


def _pick_field_series(block: pd.DataFrame, field: str, fallback_series: pd.Series | None = None) -> pd.Series:
    if field in block:
        s = block[field]
        return s.iloc[:, 0] if isinstance(s, pd.DataFrame) else s
    return fallback_series if fallback_series is not None else pd.Series(np.nan, index=block.index)


def _extract_single_history(df: pd.DataFrame, sym: str) -> pd.DataFrame | None:
    if df is None or df.empty:
        return None
    if not isinstance(df.columns, pd.MultiIndex):
        if "Close" not in df.columns:
            return None
        close_s = df["Close"]
        sub = pd.DataFrame({
            "Close": close_s,
            "High": df["High"] if "High" in df.columns else close_s,
            "Low": df["Low"] if "Low" in df.columns else close_s,
            "Volume": df["Volume"] if "Volume" in df.columns else pd.Series(0.0, index=df.index),
        }).dropna(subset=["Close"])
        return sub if len(sub) >= 60 else None

    lvl0 = set(df.columns.get_level_values(0))
    lvl1 = set(df.columns.get_level_values(1))
    if sym in lvl0:
        block = df[sym]
        close_s = _pick_field_series(block, "Close")
        sub = pd.DataFrame({
            "Close": close_s,
            "High": _pick_field_series(block, "High", close_s),
            "Low": _pick_field_series(block, "Low", close_s),
            "Volume": _pick_field_series(block, "Volume", pd.Series(0.0, index=block.index)),
        }).dropna(subset=["Close"])
    elif "Close" in lvl0:
        close_s = df["Close"][sym] if sym in df["Close"].columns else pd.Series(dtype=float)
        sub = pd.DataFrame({
            "Close": close_s,
            "High": df["High"][sym] if ("High" in lvl0 and sym in df["High"].columns) else close_s,
            "Low": df["Low"][sym] if ("Low" in lvl0 and sym in df["Low"].columns) else close_s,
            "Volume": df["Volume"][sym] if ("Volume" in lvl0 and sym in df["Volume"].columns) else pd.Series(0.0, index=close_s.index),
        }).dropna(subset=["Close"])
    elif "Close" in lvl1:
        extracted = {}
        for field in ("Close", "High", "Low", "Volume"):
            matches = [c for c in df.columns if c[1] == field and (c[0] == sym or len(lvl0) == 1)]
            if matches:
                s = df[matches[0]]
                extracted[field] = s.iloc[:, 0] if isinstance(s, pd.DataFrame) else s
        if "Close" not in extracted:
            return None
        close_s = extracted["Close"]
        sub = pd.DataFrame({
            "Close": close_s,
            "High": extracted.get("High", close_s),
            "Low": extracted.get("Low", close_s),
            "Volume": extracted.get("Volume", pd.Series(0.0, index=close_s.index)),
        }).dropna(subset=["Close"])
    else:
        return None
    return sub if len(sub) >= 60 else None


def download_history_batches(tickers: list[str]) -> dict[str, pd.DataFrame]:
    all_tickers = list(dict.fromkeys(["^GSPC", "EURUSD=X", "EURHKD=X"] + [b[0] for b in BENCHMARKS.values()] + tickers))
    history_map: dict[str, pd.DataFrame] = {}
    for i in range(0, len(all_tickers), BATCH_SIZE):
        chunk = all_tickers[i : i + BATCH_SIZE]
        try:
            df = yf.download(chunk, period="1y", interval="1d", group_by="ticker", auto_adjust=True, threads=True, progress=False)
            for sym in chunk:
                sub = _extract_single_history(df, sym)
                if sub is not None:
                    history_map[sym] = sub
        except Exception as e:
            warn(f"Kurs-Batch-Fehler bei Block {i}: {e}")
        time.sleep(0.9)
    return history_map


def bench_for(sym: str) -> tuple[str, str]:
    for suf, b in BENCHMARKS.items():
        if sym.endswith(suf):
            return b
    return DEFAULT_BENCH


def hist_ret_3m(hist: pd.DataFrame | None) -> float | None:
    if hist is None or "Close" not in hist:
        return None
    c = hist["Close"].dropna()
    if len(c) < 63 or float(c.iloc[-63]) <= 0:
        return None
    return round((float(c.iloc[-1]) / float(c.iloc[-63]) - 1.0) * 100.0, 1)


def compute_atr14(close: pd.Series, high: pd.Series, low: pd.Series, period: int = 14) -> float:
    prev_close = close.shift(1)
    tr = pd.concat([(high - low).abs(), (high - prev_close).abs(), (low - prev_close).abs()], axis=1).max(axis=1)
    atr_s = tr.rolling(window=period).mean()
    val = atr_s.iloc[-1] if len(atr_s) > 0 and pd.notna(atr_s.iloc[-1]) else (high.tail(period) - low.tail(period)).mean()
    return float(val) if pd.notna(val) and val > 0 else float(close.iloc[-1] * 0.025)


def compute_rsi_series(series: pd.Series, period: int = 14) -> pd.Series:
    delta = series.diff()
    gain = delta.clip(lower=0).ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()
    rs = gain / loss.replace(0, np.nan)
    return 100 - (100 / (1 + rs))


def evaluate_market_regime(sp500_hist: pd.DataFrame | None) -> dict:
    if sp500_hist is None or len(sp500_hist["Close"]) < 50:
        return {"regime": "Neutral", "mom3m": 0.0, "aboveSma50": True, "aboveSma200": True}
    c = sp500_hist["Close"].dropna()
    price = float(c.iloc[-1])
    sma20 = float(c.rolling(20).mean().iloc[-1])
    sma50 = float(c.rolling(50).mean().iloc[-1])
    sma200 = float(c.rolling(200).mean().iloc[-1]) if len(c) >= 200 else sma50
    mom3m = ((price - float(c.iloc[-63])) / float(c.iloc[-63])) * 100.0 if len(c) >= 63 else 0.0
    ret10d = ((price - float(c.iloc[-11])) / float(c.iloc[-11])) * 100.0 if len(c) >= 11 else 0.0
    above20 = price > sma20
    above50 = price > sma50
    above200 = price > sma200
    if above50 and above200 and mom3m >= 0:
        regime = "Risk-On"
    elif (not above50) and (not above200):
        regime = "Erholung" if (above20 and ret10d >= RECOVERY_MIN_RET10D) else "Risk-Off"
    else:
        regime = "Selektiv"
    return {"regime": regime, "mom3m": round(mom3m, 1), "ret10d": round(ret10d, 1), "aboveSma20": above20, "aboveSma50": above50, "aboveSma200": above200}


def compute_sr_zones(high, low, close, price: float, atr: float, lookback: int = 250, k: int = 5) -> list[dict]:
    try:
        h_ = [float(x) for x in high.tail(lookback).tolist()]
        l_ = [float(x) for x in low.tail(lookback).tolist()]
    except Exception:
        return []
    n = len(h_)
    if n < 2 * k + 10 or price <= 0:
        return []
    tol = max(0.5 * (atr or 0.0), price * 0.012)
    pivots = []
    for i in range(k, n - k):
        if h_[i] >= max(h_[i - k : i + k + 1]):
            pivots.append((h_[i], i))
        if l_[i] <= min(l_[i - k : i + k + 1]):
            pivots.append((l_[i], i))
    if len(pivots) < 2:
        return []
    pivots.sort()
    clusters, cur = [], [pivots[0]]
    for p in pivots[1:]:
        if p[0] - cur[-1][0] <= tol:
            cur.append(p)
        else:
            clusters.append(cur)
            cur = [p]
    clusters.append(cur)
    zones = []
    for c in clusters:
        prices = [p[0] for p in c]
        lo, hi = min(prices), max(prices)
        pad = max(0.0, (0.5 * (atr or 0.0)) - (hi - lo) / 2.0) if (hi - lo) < 0.5 * (atr or 0.0) else 0.0
        zones.append({"low": lo - pad, "high": hi + pad, "touches": len(c), "age": n - 1 - max(p[1] for p in c)})
    res = sorted([z for z in zones if z["low"] > price * 1.003 and z["touches"] >= 2], key=lambda z: z["low"])
    sup = sorted([z for z in zones if z["high"] < price * 0.997 and z["touches"] >= 2], key=lambda z: z["high"], reverse=True)
    inside = [z for z in zones if z["low"] * 0.997 <= price <= z["high"] * 1.003 and z["touches"] >= 2]
    out = []
    for kind, lst in (("R", res[:2]), ("S", sup[:2])):
        for z in lst:
            out.append({"type": kind, "low": round(z["low"], 2), "high": round(z["high"], 2), "touches": z["touches"], "age": z["age"]})
    for z in inside[:1]:
        out.append({"type": "I", "low": round(z["low"], 2), "high": round(z["high"], 2), "touches": z["touches"], "age": z["age"]})
    return out


def detect_anomaly(price, close, high, low, volume, avg_vol_20, vol_ratio, atr14, sma50, sma200):
    out = {"level": "", "score": 0, "reasons": []}
    try:
        n = len(close)
        if n < 30 or price <= 0 or avg_vol_20 <= 0 or price * avg_vol_20 < ANOMALY_MIN_TURNOVER:
            return out
        prev_close = float(close.iloc[-2])
        day_ret = ((price / prev_close) - 1.0) * 100.0 if prev_close > 0 else 0.0
        ret3d = ((price / float(close.iloc[-4])) - 1.0) * 100.0 if n > 4 else 0.0
        vol3_ratio = float(volume.tail(3).mean()) / avg_vol_20
        prior_high = float(high.iloc[-253:-1].max()) if n > 30 else 0.0
        day_range = float(high.iloc[-1]) - float(low.iloc[-1])
        score = 0
        reasons = []
        if vol_ratio >= 5:
            score += 3; reasons.append(f"Volumen {vol_ratio:.1f}x")
        elif vol_ratio >= 3:
            score += 2; reasons.append(f"Volumen {vol_ratio:.1f}x")
        elif vol_ratio >= 2:
            score += 1; reasons.append(f"Volumen {vol_ratio:.1f}x")
        if day_ret >= 15:
            score += 3; reasons.append(f"Tag +{day_ret:.0f} %")
        elif day_ret >= 8:
            score += 2; reasons.append(f"Tag +{day_ret:.0f} %")
        elif day_ret >= 4:
            score += 1; reasons.append(f"Tag +{day_ret:.0f} %")
        if prior_high > 0 and price >= prior_high:
            score += 2; reasons.append("neues 52W-Hoch")
        elif prior_high > 0 and price >= prior_high * 0.95:
            score += 1; reasons.append("nahe 52W-Hoch")
        if atr14 > 0 and day_range >= 2.5 * atr14 and day_ret > 0:
            score += 1; reasons.append("Range > 2,5x ATR")
        quiet_build = bool(vol3_ratio >= 2.0 and abs(ret3d) <= 6.0 and price > sma50 and price > sma200 * 0.9)
        if quiet_build:
            reasons.append(f"stiller Aufbau (3T-Vol {vol3_ratio:.1f}x)")
        out["score"] = score
        out["reasons"] = reasons
        if score >= 6:
            out["level"] = "Alarm"
        elif score >= 4:
            out["level"] = "Anomalie"
        elif quiet_build:
            out["level"] = "Früh"
    except Exception:
        return {"level": "", "score": 0, "reasons": []}
    return out


def detect_buildup(price, close, high, low, volume, up_down_vol_ratio, sma50):
    out = {"level": "", "score": 0, "reasons": [], "pivot": None, "distPivotPct": None, "days": 0}
    try:
        n = len(close)
        if n < 80 or price <= 0:
            return out
        avg_vol_50 = float(volume.tail(50).mean())
        if avg_vol_50 <= 0 or price * avg_vol_50 < ANOMALY_MIN_TURNOVER:
            return out
        sma20 = close.rolling(20).mean()
        bw = (4.0 * close.rolling(20).std() / sma20).dropna()
        if len(bw) < 60:
            return out
        window = bw.tail(120)
        cur_bw = float(bw.iloc[-1])
        pct_rank = float((window <= cur_bw).mean())
        thr = float(window.quantile(0.25))
        days = 0
        for v in reversed(bw.tolist()):
            if v <= thr:
                days += 1
            else:
                break
        tr = high - low
        r50 = float(tr.tail(50).mean())
        range_ratio = float(tr.tail(5).mean()) / r50 if r50 > 0 else 1.0
        avg_range_pct = (r50 / price) * 100.0
        vol10_ratio = float(volume.tail(10).mean()) / avg_vol_50
        ret10 = ((price / float(close.iloc[-11])) - 1.0) * 100.0
        if ret10 > 25.0:
            return out
        obv_chg = float(((np.sign(close.diff().fillna(0.0)) * volume).cumsum()).iloc[-1] - ((np.sign(close.diff().fillna(0.0)) * volume).cumsum()).iloc[-21])
        vol20_sum = float(volume.tail(20).sum())
        rng = (high - low).replace(0, np.nan)
        cmf = float(((((close - low) - (high - close)) / rng).fillna(0.0) * volume).tail(20).sum() / vol20_sum) if vol20_sum > 0 else 0.0
        high60 = float(high.tail(60).max())
        dist60 = ((price / high60) - 1.0) * 100.0 if high60 > 0 else -100.0
        higher_lows = float(low.tail(10).min()) >= float(low.iloc[-20:-10].min())
        pivot = float(high.tail(20).max())
        compressed = pct_rank <= 0.35
        score = 0
        reasons = []
        if pct_rank <= 0.20:
            score += 2; reasons.append(f"Bollinger-Kompression (unteres {pct_rank * 100:.0f} %)")
        elif compressed:
            score += 1; reasons.append(f"leichte Kompression ({pct_rank * 100:.0f} %)")
        if days >= 3:
            score += 1; reasons.append(f"seit {days} Tagen eng")
        if range_ratio <= 0.6:
            score += 1; reasons.append("Tagesspanne schrumpft")
        if obv_chg > 0 and abs(ret10) <= 8.0:
            score += 1; reasons.append("OBV steigt bei flachem Kurs")
        if cmf >= 0.10:
            score += 1; reasons.append(f"Geldzufluss (CMF {cmf:.2f})")
        if up_down_vol_ratio >= 1.3:
            score += 1; reasons.append(f"Up/Down-Volumen {up_down_vol_ratio:.1f}")
        if vol10_ratio <= 0.7:
            score += 1; reasons.append("Volumen trocknet aus")
        if dist60 >= -15.0:
            score += 1; reasons.append("nahe 60T-Hoch")
        if higher_lows:
            score += 1; reasons.append("höhere Tiefs")
        out.update({"score": score, "reasons": reasons, "pivot": round(pivot, 2), "distPivotPct": round(((pivot / price) - 1.0) * 100.0, 1), "days": days})
        uptrend_ok = price > sma50 and dist60 >= -15.0
        if uptrend_ok and avg_range_pct >= 2.5 and pct_rank <= 0.20 and days >= 3 and range_ratio <= 0.9 and score >= 6:
            out["level"] = "Aufgeladen"
        elif uptrend_ok and compressed and range_ratio <= 0.85 and score >= 6:
            out["level"] = "Aufbau"
    except Exception:
        return {"level": "", "score": 0, "reasons": [], "pivot": None, "distPivotPct": None, "days": 0}
    return out


def score_stock(
    sym: str,
    hist: pd.DataFrame,
    info: dict,
    sp500_3m_ret: float,
    market_regime: str,
    sig_meta: dict | None = None,
    bench_ret: float | None = None,
    bench_name: str = "S&P 500",
) -> dict | None:
    close = hist["Close"].dropna()
    high = hist["High"].reindex(close.index).fillna(close) if "High" in hist else close
    low = hist["Low"].reindex(close.index).fillna(close) if "Low" in hist else close
    volume = hist["Volume"].reindex(close.index).fillna(0.0) if "Volume" in hist else pd.Series(0.0, index=close.index)
    if len(close) < 65:
        return None

    price = float(close.iloc[-1])
    prev_price = float(close.iloc[-2]) if len(close) >= 2 else price
    high_52w = float(high.max())
    low_60d = float(close.tail(60).min())
    low_52w = float(low.min())
    dist_52w = ((price - high_52w) / high_52w) * 100.0 if high_52w > 0 else 0.0

    price_3m_ago = float(close.iloc[-63]) if len(close) >= 63 else float(close.iloc[0])
    ret_3m = ((price - price_3m_ago) / price_3m_ago) * 100.0 if price_3m_ago > 0 else 0.0
    rs_3m = ret_3m - (sp500_3m_ret if bench_ret is None else bench_ret)

    sma20_s = close.rolling(20).mean()
    sma50_s = close.rolling(50).mean()
    sma200_s = close.rolling(200).mean()
    sma20 = float(sma20_s.iloc[-1]) if pd.notna(sma20_s.iloc[-1]) else price
    sma50 = float(sma50_s.iloc[-1]) if pd.notna(sma50_s.iloc[-1]) else price
    sma200 = float(sma200_s.iloc[-1]) if (len(close) >= 200 and pd.notna(sma200_s.iloc[-1])) else sma50
    sma50_10d_ago = float(sma50_s.iloc[-11]) if (len(sma50_s) >= 11 and pd.notna(sma50_s.iloc[-11])) else sma50
    sma50_rising = sma50 >= sma50_10d_ago

    last_h = float(high.iloc[-1])
    last_l = float(low.iloc[-1])
    candle_rng = last_h - last_l
    strong_close = (price >= prev_price) or (candle_rng > 0 and ((price - last_l) / candle_rng) >= 0.6)
    weak_close = (price <= prev_price) and (candle_rng == 0 or ((price - last_l) / candle_rng) <= 0.45)

    tail20_c = close.tail(20)
    tail20_v = volume.tail(20)
    rets20 = tail20_c.pct_change().fillna(0.0)
    up_vol = float(tail20_v[rets20 >= 0].mean()) if (rets20 >= 0).any() else 0.0
    dn_vol = float(tail20_v[rets20 < 0].mean()) if (rets20 < 0).any() else 0.0
    up_down_vol_ratio = round(up_vol / dn_vol, 2) if dn_vol > 0 else (1.5 if up_vol > 0 else 1.0)

    rsi_s = compute_rsi_series(close, 14)
    rsi = round(float(rsi_s.iloc[-1]), 1) if pd.notna(rsi_s.iloc[-1]) else 50.0
    atr14 = compute_atr14(close, high, low, period=14)
    atr_pct = round((atr14 / price) * 100.0, 1) if price > 0 else 0.0
    avg_vol_20 = float(volume.tail(20).mean()) if len(volume) >= 20 else 0.0
    last_vol = float(volume.iloc[-1]) if len(volume) >= 1 else 0.0
    vol_ratio = round(last_vol / avg_vol_20, 2) if avg_vol_20 > 0 else 1.0
    vol_spike = vol_ratio > 1.35

    tech_score = 0
    if price > sma50: tech_score += 22
    if price > sma200: tech_score += 22
    if sma50 > sma200: tech_score += 8
    if sma50_rising: tech_score += 6
    if rs_3m > 0: tech_score += min(20, int(rs_3m * 1.2))
    if 45 <= rsi <= 68: tech_score += 10
    elif 30 <= rsi < 45: tech_score += 5
    if dist_52w >= -15: tech_score += 6
    if up_down_vol_ratio >= 1.1: tech_score += 6
    tech_score = max(0, min(100, tech_score))

    rev_growth = info.get("revenueGrowth") if info else None
    short_float = info.get("shortPercentOfFloat") if info else None
    roe = info.get("returnOnEquity") if info else None
    profit_margin = info.get("profitMargins") if info else None
    fwd_pe = info.get("forwardPE") if info else None
    debt_eq = info.get("debtToEquity") if info else None
    div_yield = info.get("dividendYield") if info else None
    fcf = info.get("freeCashflow") if info else None
    total_cash = info.get("totalCash") if info else None
    target_mean = info.get("targetMeanPrice") if info else None
    target_high = info.get("targetHighPrice") if info else None
    target_low = info.get("targetLowPrice") if info else None
    rec_key = (info.get("recommendationKey") or info.get("recommendationMean")) if info else None
    earnings_date = info.get("_earningsDate") if info else None
    days_to_earnings = info.get("_daysToEarnings") if info else None

    cash_burn = bool(info.get("_cachedCashBurn")) if info else False
    if isinstance(fcf, (int, float)) and fcf < 0:
        if isinstance(total_cash, (int, float)) and total_cash > 0 and abs(fcf) > total_cash * 0.5:
            cash_burn = True
        elif total_cash is None:
            cash_burn = True

    if not info:
        funda_score = 50
    else:
        funda_score = 45
        if isinstance(rev_growth, (int, float)):
            funda_score += 18 if rev_growth > 0.20 else (11 if rev_growth > 0.08 else (5 if rev_growth > 0 else -10))
        if isinstance(roe, (int, float)):
            funda_score += 14 if roe > 0.18 else (8 if roe > 0.08 else (-10 if roe < 0 else 0))
        if isinstance(profit_margin, (int, float)):
            funda_score += 14 if profit_margin > 0.15 else (8 if profit_margin > 0.05 else (-8 if profit_margin < 0 else 0))
        if isinstance(fwd_pe, (int, float)) and 0 < fwd_pe < 25:
            funda_score += 9
        if isinstance(fcf, (int, float)) and fcf > 0:
            funda_score += 5
        if cash_burn:
            funda_score -= 12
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

    ret20d = ((price / float(close.iloc[-21])) - 1.0) * 100.0 if len(close) > 21 else 0.0
    ret5d = ((price / float(close.iloc[-6])) - 1.0) * 100.0 if len(close) > 6 else 0.0
    momentum = bool(price > sma20 and (ret20d >= MOMENTUM_RET20D or ret5d >= MOMENTUM_RET5D) and (vol_ratio >= 1.2 or up_down_vol_ratio >= 1.2))

    prior_high20 = float(high.iloc[-21:-1].max()) if len(high) > 21 else high_52w
    dist_sma20_pct = ((price - sma20) / sma20 * 100.0) if sma20 > 0 else 0.0
    swing_setup = swing_days = ""
    swing_mult_stop, swing_mult_rr = 1.5, 2.0
    if price > prior_high20 > 0 and price > sma50 and vol_ratio >= 1.5 and atr_pct >= 2.0 and rsi < 80 and ((price - prior_high20) / prior_high20) * 100.0 <= 5.0:
        swing_setup, swing_days, swing_mult_stop = "Ausbruch", "5–15 Tage", 2.0
    elif price > sma50 and sma50_rising and abs(dist_sma20_pct) <= 3.0 and 40.0 <= rsi <= 55.0 and vol_ratio <= 1.1:
        swing_setup, swing_days = "Pullback", "3–10 Tage"
    elif momentum and price < sma50 and ret5d >= MOMENTUM_RET5D:
        swing_setup, swing_days, swing_mult_stop, swing_mult_rr = "Rebound", "2–5 Tage", 1.2, 1.5
    swing_stop = round(max(0.01, price - swing_mult_stop * atr14), 2) if (swing_setup and atr14 > 0) else None
    swing_target = round(price + swing_mult_rr * (price - swing_stop), 2) if swing_stop is not None else None
    swing_rr = round(swing_mult_rr, 1) if swing_setup else None

    is_risk_off = (market_regime == "Risk-Off")
    is_risk_on = (market_regime == "Risk-On")
    is_trend_buy = total_score >= (64 if is_risk_off else 56) and price > sma50 and sma50_rising and strong_close and status == "Starker Aufwärtstrend" and (not is_risk_off or rs_3m > 4)
    is_breakout_buy = total_score >= (63 if is_risk_off else 55) and price > sma50 and strong_close and status == "Erster Ausbruch" and (rs_3m > (2 if is_risk_off else -3) or vol_spike)
    is_pullback_buy = status == "Gesunder Rücksetzer" and price > sma200 and strong_close and funda_score >= (66 if is_risk_off else 60) and rsi >= 32
    is_bottom_buy = status == "Boden-Check" and total_score >= (60 if is_risk_off else 52) and strong_close and (rs_3m > (1 if is_risk_off else -5) or vol_spike)
    is_spike_buy = momentum and price > sma20 and strong_close and (ret5d >= 20.0 or ret20d >= 40.0) and vol_ratio >= 2.5 and avg_vol_20 >= 500_000 and rsi < 90

    if is_trend_buy or is_breakout_buy or is_pullback_buy or is_bottom_buy or is_spike_buy:
        rating = "kaufen"
        setup_label = "Pullback-Chance" if is_pullback_buy else ("Ausbruch-Setup" if is_breakout_buy else ("Boden-Rebound" if is_bottom_buy else ("Momentum-Spike (spekulativ)" if is_spike_buy and not is_trend_buy else "Trend-Fortsetzung")))
    elif (total_score < 38 or status == "Klarer Abwärtstrend") and not momentum:
        rating, setup_label = "verkaufen", "Schwacher Trend"
    else:
        rating, setup_label = "halten", "Beobachten"

    ref_buy1 = min(price, sma20, sma50) if price > sma50 else min(sma20, sma50)
    buy_zone_1_low = round(ref_buy1 * 0.97, 2)
    buy_zone_1_high = round(ref_buy1 * 1.01, 2)
    buy_zone_1_mid = round((buy_zone_1_low + buy_zone_1_high) / 2.0, 2)
    dist_bz1_pct = round(((price - buy_zone_1_high) / buy_zone_1_high) * 100.0, 1) if buy_zone_1_high > 0 else 0.0

    ref_buy2 = min(sma200, low_60d * 1.03) if sma200 > 0 else low_60d
    if ref_buy2 >= buy_zone_1_low:
        ref_buy2 = round(buy_zone_1_low * 0.92, 2)
    buy_zone_2_low = round(ref_buy2 * 0.96, 2)
    buy_zone_2_high = round(ref_buy2 * 1.01, 2)
    buy_zone_2_mid = round((buy_zone_2_low + buy_zone_2_high) / 2.0, 2)

    sell_ref = max(high_52w, float(target_mean)) if (isinstance(target_mean, (int, float)) and target_mean > price * 1.03) else high_52w
    sell_zone_low = round(sell_ref * 0.97, 2)
    sell_zone_high = round(sell_ref * 1.03, 2)
    sell_zone_mid = round((sell_zone_low + sell_zone_high) / 2.0, 2)

    stop_loss = round(max(0.01, buy_zone_1_low - (1.5 * atr14)), 2)
    risk_per_share = max(0.01, buy_zone_1_mid - stop_loss)
    reward_per_share = max(0.0, sell_zone_mid - buy_zone_1_mid)
    rr_ratio = round(reward_per_share / risk_per_share, 2) if reward_per_share > 0 else 0.0

    worst_day = close.pct_change().tail(120).min()
    gap_risk_pct = round(abs(float(worst_day)) * 100.0, 1) if pd.notna(worst_day) else 0.0
    stop_dist_pct = (risk_per_share / buy_zone_1_mid * 100.0) if buy_zone_1_mid > 0 else 0.0
    stop_inside_gap = bool(gap_risk_pct > 0 and stop_dist_pct < gap_risk_pct)

    sig_meta = sig_meta or {}
    is_st_trending = bool(sig_meta.get("stocktwits") and avg_vol_20 >= 250_000)
    st_rank = sig_meta.get("stRank") if is_st_trending else None

    ref_short1 = max(price, sma20, sma50) if price < sma50 else max(sma20, sma50)
    short_zone_1_low = round(ref_short1 * 0.99, 2)
    short_zone_1_high = round(ref_short1 * 1.03, 2)
    short_zone_1_mid = round((short_zone_1_low + short_zone_1_high) / 2.0, 2)
    dist_sz1_pct = round(((short_zone_1_low - price) / price) * 100.0, 1) if price > 0 else 0.0

    short_stop = round(short_zone_1_high + (1.5 * atr14), 2)
    short_target_ref = min(low_60d, low_52w * 1.04) if low_52w > 0 else low_60d
    if short_target_ref >= short_zone_1_low:
        short_target_ref = round(short_zone_1_low * 0.88, 2)
    short_target_low = round(short_target_ref * 0.97, 2)
    short_target_high = round(short_target_ref * 1.02, 2)
    short_target_mid = round((short_target_low + short_target_high) / 2.0, 2)

    short_risk_ps = max(0.01, short_stop - short_zone_1_mid)
    short_reward_ps = max(0.0, short_zone_1_mid - short_target_mid)
    short_rr_ratio = round(short_reward_ps / short_risk_ps, 2) if short_reward_ps > 0 else 0.0

    squeeze_block = (is_st_trending and st_rank is not None and st_rank <= 10)
    earnings_block = (days_to_earnings is not None and days_to_earnings <= 5)
    is_rebound_short = price < sma50 and price < sma200 and (not sma50_rising) and rs_3m < (-10.0 if is_risk_on else -6.0) and 42 <= rsi <= 64 and dist_sz1_pct <= 4.0 and short_rr_ratio >= (2.0 if is_risk_on else 1.5) and avg_vol_20 >= 500_000 and not squeeze_block and not earnings_block
    is_breakdown_short = price < sma50 and price < sma200 and (not sma50_rising) and rs_3m < (-12.0 if is_risk_on else -8.0) and weak_close and up_down_vol_ratio <= 0.95 and 32 <= rsi < 52 and short_rr_ratio >= (2.0 if is_risk_on else 1.5) and avg_vol_20 >= 500_000 and not squeeze_block and not earnings_block
    is_short_candidate = bool(is_rebound_short or is_breakdown_short)
    short_setup = "Rebound-Short" if is_rebound_short else ("Breakdown-Short" if is_breakdown_short else None)

    max_lev = 8 if atr_pct <= 2.0 else (5 if atr_pct <= 3.5 else (3 if atr_pct <= 5.5 else 2))
    upside_pct = round(((float(target_mean) - price) / price) * 100.0, 1) if (isinstance(target_mean, (int, float)) and target_mean > 0 and price > 0) else None
    chance = max(1, min(5, math.ceil(total_score / 20)))
    daily_vol = float(close.pct_change().dropna().std() * np.sqrt(252) * 100)
    risk = 2 if daily_vol < 25 else (3 if daily_vol < 40 else (4 if daily_vol < 60 else 5))

    name = NAME_OVERRIDES.get(sym) or info.get("shortName") or info.get("longName") or sym
    currency = info.get("currency") or ("EUR" if sym.endswith((".DE", ".PA", ".AS", ".MI", ".MC")) else ("HKD" if sym.endswith(".HK") else "USD"))
    country = info.get("country") or ("Germany" if sym.endswith(".DE") else ("France" if sym.endswith(".PA") else ("Hong Kong" if sym.endswith(".HK") else "USA")))
    sector = info.get("sector") or "Sonstige"
    industry = info.get("industry") or sector
    isin = info.get("isin") or "—"

    tail_close = close.tail(60)
    history_pts = [round(float(x), 2) for x in tail_close.tolist()]
    sma50_pts = [round(float(x), 2) if pd.notna(x) else None for x in sma50_s.tail(60).tolist()]
    rsi_pts = [round(float(x), 1) if pd.notna(x) else 50.0 for x in rsi_s.tail(60).tolist()]
    vol_pts = [int(round(float(x) / 1000.0)) if pd.notna(x) else 0 for x in volume.tail(60).tolist()]
    vol_avg_pts = [int(round(float(x) / 1000.0)) if pd.notna(x) else None for x in volume.rolling(20).mean().tail(60).tolist()]
    sma200_pts = [round(float(x), 2) if pd.notna(x) else None for x in close.rolling(200).mean().tail(60).tolist()]
    try:
        sr_zones = compute_sr_zones(high, low, close, price, atr14)
    except Exception:
        sr_zones = []

    anomaly = detect_anomaly(price, close, high, low, volume, avg_vol_20, vol_ratio, atr14, sma50, sma200)
    buildup = detect_buildup(price, close, high, low, volume, up_down_vol_ratio, sma50)
    if buildup["level"] == "Aufgeladen" and tech_score < 70:
        buildup["level"] = "Aufbau"
        buildup["reasons"] = list(buildup["reasons"]) + ["Tech-Score unter 70"]
    is_catalyst = bool((sig_meta.get("stocktwits") or sig_meta.get("yahooMover") or sig_meta.get("newsHit")) and avg_vol_20 >= 300_000 and (price * avg_vol_20) >= 1_500_000)

    return {
        "ticker": sym, "name": name, "isin": isin, "is_core": False, "newInFocus": False, "scoreDelta": 0.0,
        "stocktwitsTrending": is_st_trending, "stocktwitsRank": st_rank, "newsCatalyst": is_catalyst, "catalystTopic": None,
        "isShortCandidate": is_short_candidate, "shortSetup": short_setup,
        "shortZone1": f"{short_zone_1_low} – {short_zone_1_high}", "shortZone1Low": short_zone_1_low, "shortZone1High": short_zone_1_high,
        "shortZone1Mid": short_zone_1_mid, "distShortZone1Pct": dist_sz1_pct, "shortStop": short_stop,
        "shortTarget": f"{short_target_low} – {short_target_high}", "shortTargetMid": short_target_mid, "shortRrRatio": short_rr_ratio,
        "tag": setup_label, "setup_label": setup_label, "strategy": strategy, "rating": rating, "status": status,
        "country": country, "sector": sector, "industry": industry, "currency": currency,
        "price": round(price, 2), "sma50": round(sma50, 2), "sma200": round(sma200, 2),
        "sma50Rising": sma50_rising, "strongClose": strong_close, "volRatio": vol_ratio, "momentum": momentum,
        "anomalyLevel": anomaly["level"], "anomalyScore": anomaly["score"], "anomalyReasons": anomaly["reasons"],
        "buildupLevel": buildup["level"], "buildupScore": buildup["score"], "buildupReasons": buildup["reasons"],
        "buildupPivot": buildup["pivot"], "buildupDistPivotPct": buildup["distPivotPct"], "buildupDays": buildup["days"],
        "ret20d": round(ret20d, 1), "ret5d": round(ret5d, 1), "swingSetup": swing_setup, "swingDays": swing_days,
        "swingStop": swing_stop, "swingTarget": swing_target, "swingRR": swing_rr, "upDownVolRatio": up_down_vol_ratio,
        "cashBurn": cash_burn, "high52w": round(high_52w, 2), "distHighPct": round(dist_52w, 1), "distBuyZone1Pct": dist_bz1_pct,
        "atr14": round(atr14, 2), "atrPct": atr_pct, "stopLoss": stop_loss, "rrRatio": rr_ratio, "maxSuggestedLeverage": max_lev,
        "earningsDate": earnings_date, "daysToEarnings": days_to_earnings, "earningsKnown": days_to_earnings is not None,
        "shortFloatPct": round(float(short_float) * 100.0, 1) if isinstance(short_float, (int, float)) and 0 < short_float < 1.5 else None,
        "gapRiskPct": gap_risk_pct, "stopInsideGap": stop_inside_gap, "benchmark": bench_name,
        "chance": chance, "risk": risk, "tech_score": tech_score, "funda_score": funda_score, "total_score": total_score,
        "mom3m": round(ret_3m, 1), "rs3m": round(rs_3m, 1), "rsi": rsi, "avgVolume": int(avg_vol_20),
        "forwardPE": round(float(fwd_pe), 1) if isinstance(fwd_pe, (int, float)) and fwd_pe > 0 else "—",
        "revGrowth": round(float(rev_growth) * 100, 1) if isinstance(rev_growth, (int, float)) else None,
        "profitMargin": round(float(profit_margin) * 100, 1) if isinstance(profit_margin, (int, float)) else None,
        "roe": round(float(roe) * 100, 1) if isinstance(roe, (int, float)) else None,
        "targetMean": round(float(target_mean), 2) if isinstance(target_mean, (int, float)) and target_mean > 0 else None,
        "targetHigh": round(float(target_high), 2) if isinstance(target_high, (int, float)) and target_high > 0 else None,
        "targetLow": round(float(target_low), 2) if isinstance(target_low, (int, float)) and target_low > 0 else None,
        "upsidePct": upside_pct, "analystRec": str(rec_key).upper() if rec_key is not None else "—",
        "latestUpgrade": None, "news": [],
        "buyZone1": f"{buy_zone_1_low} – {buy_zone_1_high}", "buyZone1Low": buy_zone_1_low, "buyZone1High": buy_zone_1_high, "buyZone1Mid": buy_zone_1_mid,
        "buyZone2": f"{buy_zone_2_low} – {buy_zone_2_high}", "buyZone2Mid": buy_zone_2_mid,
        "sellZone": f"{sell_zone_low} – {sell_zone_high}", "sellZoneMid": sell_zone_mid,
        "history": history_pts, "sma50Series": sma50_pts, "rsiSeries": rsi_pts,
        "sma200Series": sma200_pts if len(sma200_pts) == len(history_pts) else [],
        "volSeries": vol_pts if len(vol_pts) == len(history_pts) else [],
        "volAvgSeries": vol_avg_pts if len(vol_avg_pts) == len(history_pts) else [],
        "srZones": sr_zones,
    }


def build_sector_radar(results: list[dict], top_n: int = 8) -> list[dict]:
    buckets: dict[str, list[dict]] = defaultdict(list)
    for item in results:
        ind = str(item.get("industry") or "").strip()
        sec = str(item.get("sector") or "Sonstige").strip()
        key = ind if (ind and ind != "Sonstige") else sec
        if key and key != "Sonstige":
            buckets[key].append(item)
    radar = []
    for name, items in buckets.items():
        if len(items) < 2:
            continue
        avg_rs = round(sum(x.get("rs3m", 0.0) for x in items) / len(items), 1)
        avg_vol_spike = round(sum(x.get("volRatio", 1.0) for x in items) / len(items), 2)
        hype_hits = sum(1 for x in items if x.get("stocktwitsTrending") or x.get("newsCatalyst"))
        buy_hits = sum(1 for x in items if x.get("rating") == "kaufen")
        radar.append({
            "name": name, "sector": items[0].get("sector") or name, "count": len(items),
            "avgRs3m": avg_rs, "avgVolRatio": avg_vol_spike, "hypeHits": hype_hits, "buyHits": buy_hits,
            "heatScore": round(avg_rs * 1.4 + (avg_vol_spike - 1.0) * 18.0 + hype_hits * 5.0 + buy_hits * 2.5, 1),
        })
    radar.sort(key=lambda r: r["heatScore"], reverse=True)
    return radar[:top_n]


def mark_dynamic_focus_list(results: list[dict], market_regime: str, max_focus: int = 20, max_trend_continuation: int = 8) -> None:
    is_risk_off = (market_regime == "Risk-Off")
    min_score = 72 if is_risk_off else 68
    min_rs = 3.0 if is_risk_off else 0.0
    candidates = []
    for item in results:
        if item["rating"] != "kaufen" or item["total_score"] < min_score or item["rs3m"] <= min_rs or item["avgVolume"] < 750_000 or item["rsi"] > 65:
            continue
        if item.get("cashBurn") and is_risk_off:
            continue
        if item.get("daysToEarnings") is not None and item["daysToEarnings"] <= 5:
            continue
        near_entry = (item["distBuyZone1Pct"] <= 3.5 and item["rsi"] >= 35 and item.get("strongClose", True))
        strong_leader = (item["tech_score"] >= 80 and item["funda_score"] >= 65 and item.get("sma50Rising", True))
        if near_entry or strong_leader:
            candidates.append(item)
    candidates.sort(
        key=lambda x: (x["setup_label"] in ("Pullback-Chance", "Ausbruch-Setup"), x.get("stocktwitsTrending", False) or x.get("newsCatalyst", False), x["total_score"], x["rs3m"]),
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
    picks = set(load_extra_tickers())
    for item in results:
        item["topPick"] = item["ticker"] in picks


def apply_previous_scan_diff(results: list[dict], prev_stocks: list[dict]) -> None:
    if not prev_stocks:
        return
    prev_map = {s.get("ticker"): s for s in prev_stocks if isinstance(s, dict) and s.get("ticker")}
    for item in results:
        old = prev_map.get(item["ticker"])
        if not old:
            continue
        if isinstance(old.get("total_score"), (int, float)):
            item["scoreDelta"] = round(float(item["total_score"]) - float(old["total_score"]), 1)
        was_core = bool(old.get("is_core") or old.get("tag") == "Fokus-Liste")
        item["newInFocus"] = bool(item.get("is_core") and not was_core)
