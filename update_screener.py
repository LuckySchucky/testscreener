import json
import math
import os
import random
import re
import unicodedata
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from urllib.parse import quote_plus
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from io import StringIO

import numpy as np
import pandas as pd
import requests
import yfinance as yf

NAME_OVERRIDES = {
    "005930.KS": "Samsung Electronics",
    "ENR.DE": "Siemens Energy AG",
}
MAX_TICKERS = 1200
MOMENTUM_RET20D = 15.0
MOMENTUM_RET5D = 8.0
RECOVERY_MIN_RET10D = 3.0
BATCH_SIZE = 125
INFO_WORKERS = 4
ENRICH_WORKERS = 5
MAX_ENRICH_STOCKS = 110
FUNDAMENTAL_REFRESH_HOURS = 24
MAX_DISCOVERED_TICKERS = 95

GENERIC_CATALYST_QUERIES = [
    "stock rally contract deal",
    "earnings beat raises guidance stock",
    "analyst upgrade price target raised",
    "breakout surge volume stock",
    "FDA approval clinical trial breakthrough",
]

NARRATIVE_KEYWORDS = [
    ("Quanten", ("quantum", "qubit", "ionq", "rigetti", "d-wave")),
    ("AI / Cloud", ("artificial intelligence", "ai ", "data center", "datacenter", "hyperscaler", "llm", "inference")),
    ("Halbleiter / Chips", ("semiconductor", "chip", "wafer", "foundry", "gpu", "memory", "dram", "hbm", "nand")),
    ("Energie / Nuklear", ("nuclear", "uranium", "smr", "reactor", "grid", "solar", "battery", "energy")),
    ("Biotech / FDA", ("fda", "phase 1", "phase 2", "phase 3", "clinical", "trial", "biotech", "oncology", "drug")),
    ("Defense / Space", ("defense", "military", "drone", "missile", "satellite", "space", "aerospace", "pentagon")),
    ("Squeeze / Momentum", ("short squeeze", "short interest", "retail traders", "meme", "surge", "soars")),
    ("Upgrade / Deal", ("upgrade", "price target", "contract", "partnership", "acquisition", "guidance")),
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
    "DHER.DE", "HFG.DE", "TMV.DE", "SGL.DE", "WAF.DE", "SZG.DE", "G1A.DE"
]

NON_EQUITY_SYMBOLS = {
    "BTC", "ETH", "SOL", "XRP", "DOGE", "ADA", "AVAX", "LINK", "DOT", "SHIB",
    "GLD", "SLV", "USO", "UNG", "UUP", "TLT", "HYG", "LQD", "SPY", "QQQ",
    "IWM", "DIA", "VOO", "VTI", "XBI", "XLF", "XLE", "XLK", "XLV", "XLI",
    "XLP", "XLY", "XLB", "XLU", "XLRE", "ARKK", "SQQQ", "TQQQ", "UVXY", "VXX",
    "MACRO"
}

KNOWN_SUFFIXES = (".DE", ".PA", ".AS", ".KS", ".L", ".SW", ".TO", ".HK", ".MI", ".MC")

WARNINGS: list[str] = []


def warn(msg: str) -> None:
    print(f"WARNUNG: {msg}")
    WARNINGS.append(msg)


BENCHMARKS = {".DE": ("^GDAXI", "DAX"), ".PA": ("^FCHI", "CAC 40"),
              ".KS": ("^KS11", "KOSPI"), ".HK": ("^HSI", "Hang Seng")}
DEFAULT_BENCH = ("^GSPC", "S&P 500")
MAX_ISIN_LOOKUPS = 80
SNAPSHOT_FILE = "score_history.json"
SNAPSHOT_KEEP_DAYS = 400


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
        warn(f"Index-Liste nicht ladbar: {url} ({e})")
        return []

    best_symbols = []
    candidate_cols = ["Symbol", "Ticker", "Ticker symbol", "WKN / Symbol", "Epic", "Code"]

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

    if len(best_symbols) < 15:
        warn(f"Index-Liste liefert kaum Ticker: {url} ({len(best_symbols)})")
    print(f"{url} -> {len(best_symbols)} Ticker extrahiert")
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
    url = "https://api.stocktwits.com/api/2/trending/symbols.json"
    try:
        resp = requests.get(url, headers=HEADERS, timeout=15)
        if resp.status_code == 200:
            data = resp.json()
            symbols = data.get("symbols") if isinstance(data, dict) else []
            for rank, item in enumerate(symbols or [], 1):
                if not isinstance(item, dict):
                    continue
                raw_sym = str(item.get("symbol") or "").strip().upper()
                if not raw_sym or "." in raw_sym or "-" in raw_sym:
                    continue
                sym = normalize_ticker(raw_sym)
                if sym and sym not in NON_EQUITY_SYMBOLS:
                    trending[sym] = {
                        "rank": rank,
                        "watchlistCount": int(item.get("watchlist_count") or 0),
                    }
    except Exception as e:
        warn(f"Stocktwits-Trending nicht ladbar: {e}")

    if not trending:
        warn("Stocktwits-Trending leer")
    print(f"Stocktwits Trending geladen: {len(trending)} Symbole")
    return trending


def fetch_yahoo_movers() -> set[str]:
    movers: set[str] = set()
    screen_fn = getattr(yf, "screen", None)
    if screen_fn is None:
        return movers

    for scr_name in ("day_gainers", "most_actives"):
        try:
            res = screen_fn(scr_name, count=25)
            quotes = res.get("quotes") if isinstance(res, dict) else []
            for q in quotes or []:
                sym = _extract_ticker_from_quote(q)
                if sym:
                    movers.add(sym)
        except Exception as e:
            print(f"Yahoo-Screener '{scr_name}' übersprungen: {e}")
        time.sleep(0.3)

    print(f"Yahoo Market Movers geladen: {len(movers)} Symbole")
    return movers


NAME_TO_TICKER = {"ROBINHOOD": "HOOD", "BLOOM": "BE", "CIPHER": "CIFR", "BROADCOM": "AVGO"}
VALID_TICKER_RE = re.compile(r"^[A-Z]{1,5}(-[A-Z])?$")
BLOCKED_TICKERS = {"ECV.DE", "MACRO"}


def sanitize_symbol(sym: str) -> str:
    sym = NAME_TO_TICKER.get(sym, sym)
    if sym in BLOCKED_TICKERS:
        return ""
    if any(sym.endswith(s) for s in KNOWN_SUFFIXES):
        return sym
    return sym if VALID_TICKER_RE.match(sym) else ""


def discover_dynamic_signals(existing_tickers: list[str], max_new: int = MAX_DISCOVERED_TICKERS) -> tuple[dict[str, dict], set[str]]:
    existing_set = set(existing_tickers)
    st_trending = fetch_stocktwits_trending()
    yh_movers = fetch_yahoo_movers()

    news_hits: set[str] = set()
    search_cls = getattr(yf, "Search", None)
    if search_cls is not None:
        for query in GENERIC_CATALYST_QUERIES:
            try:
                res = search_cls(query, max_results=12, news_count=8)
                quotes = getattr(res, "quotes", None) or []
                for q in quotes:
                    sym = _extract_ticker_from_quote(q)
                    if sym:
                        news_hits.add(sym)
            except Exception as e:
                print(f"News-Suche '{query}' übersprungen: {e}")
            time.sleep(0.35)

    st_trending = {sanitize_symbol(k): v for k, v in st_trending.items() if sanitize_symbol(k)}
    yh_movers = {s for s in map(sanitize_symbol, yh_movers) if s}
    news_hits = {s for s in map(sanitize_symbol, news_hits) if s}

    combined_priority = list(st_trending.keys()) + list(yh_movers) + list(news_hits)
    new_symbols: set[str] = set()
    for sym in combined_priority:
        if sym not in existing_set and sym not in new_symbols:
            if len(new_symbols) >= max_new:
                break
            new_symbols.add(sym)

    signal_meta: dict[str, dict] = {}
    all_signal_syms = set(st_trending.keys()) | yh_movers | news_hits
    for sym in all_signal_syms:
        signal_meta[sym] = {
            "stocktwits": sym in st_trending,
            "stRank": st_trending[sym]["rank"] if sym in st_trending else None,
            "yahooMover": sym in yh_movers,
            "newsHit": sym in news_hits,
        }

    print(f"Dynamische Signal-Erkennung: {len(signal_meta)} aktive Momentum-/Hype-Werte ({len(new_symbols)} neu)")
    return signal_meta, new_symbols


SDAX_URL = "https://de.wikipedia.org/wiki/SDAX"
RESOLVE_CACHE_FILE = "ticker_resolve_cache.json"
LEGAL_SUFFIX_RE = re.compile(
    r"\b(AG & Co\. KGaA|SE & Co\. KGaA|AG & Co\.|& Co\. KGaA|KGaA|AG|SE|S\.A\.|N\.V\.|NV|Group|Holding|Stiftung)\b\.?",
    re.IGNORECASE,
)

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
ALERTS_FILE = "alerts.json"
WATCHLIST_FILES = ("watchlist.json", "alphapulse-watchlist-backup.json")


def _ascii_lower(s: str) -> str:
    s = str(s)
    for a, b in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("Ä", "Ae"), ("Ö", "Oe"), ("Ü", "Ue"), ("ß", "ss")):
        s = s.replace(a, b)
    s = unicodedata.normalize("NFKD", s)
    return "".join(ch for ch in s if not unicodedata.combining(ch)).lower()


def _clean_company_name(name: str) -> str:
    name = re.sub(r"\[.*?\]|\^.*?\^", "", str(name)).strip()
    core = LEGAL_SUFFIX_RE.sub(" ", name)
    core = re.sub(r"\s+", " ", core).strip(" &.,-")
    core = re.sub(r"\s*&\s*Co\.?$", "", core).strip(" &.,-")
    return core or name


def _load_json_file(path: str) -> dict:
    try:
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    return data
    except Exception as e:
        print(f"{path} nicht lesbar: {e}")
    return {}


def _save_json_file(path: str, data: dict) -> None:
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1, sort_keys=True)
    except Exception as e:
        print(f"{path} nicht speicherbar: {e}")


def _resolve_name_to_ticker(name: str, suffix: str = ".DE") -> str:
    search_cls = getattr(yf, "Search", None)
    if search_cls is None:
        return ""
    cleaned = _clean_company_name(name)
    words = cleaned.split(" ")
    queries = list(dict.fromkeys([
        cleaned,
        _ascii_lower(cleaned),
        " ".join(words[:2]),
        cleaned + " AG",
        str(name),
    ]))
    first_word = re.sub(r"[^a-z0-9&]", "", _ascii_lower(words[0])) if words and words[0] else ""

    for query in queries:
        if not query.strip():
            continue
        try:
            res = search_cls(query, max_results=15, news_count=0)
            quotes = getattr(res, "quotes", None) or []
        except Exception as e:
            print(f"Ticker-Suche '{query}' fehlgeschlagen: {e}")
            continue
        for q in quotes:
            if not isinstance(q, dict):
                continue
            qt = str(q.get("quoteType") or "").upper()
            sym = str(q.get("symbol") or "").upper()
            if qt != "EQUITY" or not sym.endswith(suffix):
                continue
            label = _ascii_lower(str(q.get("shortname") or "") + " " + str(q.get("longname") or ""))
            label = re.sub(r"[^a-z0-9& ]", "", label)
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
        warn(f"{label}: nur {len(names)} Namen gefunden")
        return []

    cache = _load_json_file(RESOLVE_CACHE_FILE)
    symbols: list[str] = []
    new_hits = 0
    misses = []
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
        else:
            misses.append(name)

    if new_hits:
        _save_json_file(RESOLVE_CACHE_FILE, cache)
    print(f"{label}: {len(symbols)}/{len(names)} Namen zu Tickern aufgelöst (neu: {new_hits})")
    if misses:
        print(f"{label}: nicht aufgelöst: {'; '.join(misses[:15])}{' ...' if len(misses) > 15 else ''}")
    if len(symbols) < 0.6 * len(names):
        warn(f"{label}: nur {len(symbols)} von {len(names)} Werten als Ticker gefunden")
    return symbols


def _parse_ishares_csv(text: str) -> list[str]:
    lines = text.splitlines()
    start = None
    for i, ln in enumerate(lines):
        norm = ln.lstrip("\ufeff").replace('"', "").strip().lower()
        if norm.startswith("ticker,"):
            start = i
            break
    if start is None:
        raise ValueError("Kopfzeile 'Ticker' nicht gefunden (vermutlich HTML statt CSV): " + text[:120].replace("\n", " "))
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
        print("Yahoo-Screener (EquityQuery) nicht verfügbar – yfinance zu alt?")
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
            res = screen_fn(query, offset=page * 250, size=250, sortField="avgdailyvol3m", sortAsc=False)
            quotes = res.get("quotes") if isinstance(res, dict) else []
            if not quotes:
                break
            for q in quotes:
                sym = _extract_ticker_from_quote(q)
                if sym:
                    out.append(sym)
            time.sleep(0.5)
    except Exception as e:
        print(f"Yahoo-Small-Cap-Screener fehlgeschlagen: {e!r}")
    out = list(dict.fromkeys(out))
    print(f"Yahoo-Small-Cap-Screener: {len(out)} Ticker")
    return out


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
            res = screen_fn(query, offset=page * 250, size=250, sortField="avgdailyvol3m", sortAsc=False)
            quotes = res.get("quotes") if isinstance(res, dict) else []
            if not quotes:
                break
            for q in quotes:
                sym = _extract_ticker_from_quote(q)
                if sym and sym.endswith(".DE"):
                    out.append(sym)
            time.sleep(0.5)
    except Exception as e:
        print(f"Yahoo-Deutschland-Screener fehlgeschlagen: {e!r}")
    out = list(dict.fromkeys(out))[:keep]
    print(f"Yahoo-Deutschland-Screener: {len(out)} Ticker")
    return out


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
            print(f"IWM-Holdings: HTTP {resp.status_code}, {len(resp.text)} Zeichen")
            resp.raise_for_status()
            symbols = _parse_ishares_csv(resp.text)
            if len(symbols) >= MIN_SMALLCAP_LIST:
                break
        except Exception as e:
            print(f"IWM-Holdings (iShares) nicht ladbar: {e!r}")

    if len(symbols) < MIN_SMALLCAP_LIST:
        merged = list(symbols)
        merged += extract_symbols_from_tables(IWM_FALLBACK_URL)
        merged += _yahoo_smallcap_screen()
        symbols = list(dict.fromkeys(merged))

    symbols = list(dict.fromkeys(symbols))
    if len(symbols) < MIN_SMALLCAP_LIST:
        warn(f"Russell-2000-Liste unvollständig ({len(symbols)} Ticker)")
        if len(symbols) < len(cache.get("list") or []):
            return list(cache["list"])
        return symbols

    cache["list"] = symbols
    cache["list_updated"] = datetime.now(timezone.utc).isoformat()
    _save_json_file(SMALLCAP_CACHE_FILE, cache)
    print(f"Russell 2000 / Small-Cap-Universum: {len(symbols)} Ticker geladen")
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
        trigger = news or vol_ratio >= 1.8 or abs(ret5) >= 0.08 or abs(ret20) >= 0.25
        if not trigger:
            continue
        activity = (3.0 if news else 0.0) + min(vol_ratio, 4.0) + abs(ret5) * 10.0 + abs(ret20) * 3.0
        scored.append((activity, sym))

    scored.sort(reverse=True)
    return [s for _, s in scored[:MAX_SMALLCAP_KEEP]]


def compute_breadth(results: list[dict]) -> dict:
    n = len(results)
    if not n:
        return {"n": 0, "above50": None, "above200": None}
    a50 = sum(1 for r in results if r.get("price") and r.get("sma50") and r["price"] > r["sma50"])
    a200 = sum(1 for r in results if r.get("price") and r.get("sma200") and r["price"] > r["sma200"])
    return {"n": n, "above50": round(100.0 * a50 / n, 1), "above200": round(100.0 * a200 / n, 1)}


def _load_watchlist() -> set[str]:
    for fname in WATCHLIST_FILES:
        try:
            if os.path.exists(fname):
                with open(fname, "r", encoding="utf-8") as f:
                    data = json.load(f)
                lst = data.get("watchlist") if isinstance(data, dict) else data
                if isinstance(lst, list):
                    return {str(x) for x in lst if x}
        except Exception as e:
            print(f"Watchlist-Datei {fname} nicht lesbar: {e}")
    return set()


def build_alerts(results: list[dict], prev_data: dict | None, regime: str, breadth: dict) -> list[dict]:
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    alerts: list[dict] = []

    prev_regime = prev_data.get("market_regime") if isinstance(prev_data, dict) else None
    if prev_regime and prev_regime != regime:
        extra = ""
        if breadth.get("above50") is not None:
            extra = f" (Breite: {breadth['above50']} % über SMA50, {breadth['above200']} % über SMA200)"
        alerts.append({"key": f"regime|{regime}|{today}", "prio": 5, "text": f"Marktregime: {prev_regime} -> {regime}{extra}"})

    for r in results:
        if r.get("newInFocus"):
            alerts.append({
                "key": f"focus|{r['ticker']}|{today}", "prio": 3,
                "text": f"Neu in Fokus: {r['name']} ({r['ticker']}) {r['price']} {r['currency']} · Score {r['total_score']} · Zone {r['buyZone1']} · CRV {r['rrRatio']}",
            })

    watch = _load_watchlist()
    if watch:
        for r in results:
            if r["ticker"] not in watch:
                continue
            dist = r.get("distBuyZone1Pct")
            if r.get("rating") == "kaufen" and isinstance(dist, (int, float)) and -8.0 <= dist <= 1.0:
                alerts.append({
                    "key": f"zone|{r['ticker']}|{today}", "prio": 4,
                    "text": f"Watchlist in Kaufzone: {r['name']} ({r['ticker']}) {r['price']} {r['currency']} · Zone {r['buyZone1']} · Stopp {r['stopLoss']}",
                })
            d = r.get("daysToEarnings")
            if isinstance(d, int) and 0 <= d <= 3:
                alerts.append({
                    "key": f"earn|{r['ticker']}|{r.get('earningsDate')}", "prio": 4,
                    "text": f"Earnings in {d} Tag(en): {r['name']} ({r['ticker']})",
                })
            if r.get("isShortCandidate"):
                alerts.append({
                    "key": f"short|{r['ticker']}|{today}", "prio": 2,
                    "text": f"Short-Kandidat (Watchlist): {r['name']} ({r['ticker']}) {r.get('shortSetup') or ''} · Zone {r['shortZone1']} · Stopp {r['shortStop']}",
                })

    anomalies = [r for r in results if r.get("anomalyLevel") in ("Alarm", "Früh")]
    anomalies.sort(key=lambda r: (r["anomalyLevel"] != "Alarm", -r.get("anomalyScore", 0)))
    for r in anomalies[:8]:
        alerts.append({
            "key": f"anomaly|{r['ticker']}|{today}",
            "prio": 4 if r["anomalyLevel"] == "Alarm" else 3,
            "text": f"{r['anomalyLevel']}: {r['name']} ({r['ticker']}) {r['price']} {r['currency']} · " + ", ".join(r.get("anomalyReasons", [])),
        })

    prev_levels = {}
    if isinstance(prev_data, dict) and isinstance(prev_data.get("stocks"), list):
        prev_levels = {s.get("ticker"): s.get("buildupLevel") for s in prev_data["stocks"] if isinstance(s, dict)}
    for r in results:
        if prev_levels.get(r["ticker"]) and r.get("anomalyLevel") in ("Alarm", "Anomalie"):
            alerts.append({
                "key": f"breakout|{r['ticker']}|{today}", "prio": 5,
                "text": f"Ausbruch nach Aufbau: {r['name']} ({r['ticker']}) {r['price']} {r['currency']} · " + ", ".join(r.get("anomalyReasons", [])),
            })

    charged = [
        r for r in results
        if r.get("buildupLevel") == "Aufgeladen"
        and isinstance(r.get("buildupDistPivotPct"), (int, float))
        and r["buildupDistPivotPct"] <= 3.0
    ]
    charged.sort(key=lambda r: -r.get("buildupScore", 0))
    for r in charged[:8]:
        alerts.append({
            "key": f"charged|{r['ticker']}|{today}", "prio": 3,
            "text": f"Aufgeladen nahe Pivot {r.get('buildupPivot')}: {r['name']} ({r['ticker']}) {r['price']} {r['currency']} · seit {r.get('buildupDays')} Tagen eng",
        })

    alerts.sort(key=lambda a: -a["prio"])
    return alerts[:30]


def load_extra_tickers(path: str = "extra_tickers.txt") -> list[str]:
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = f.read().replace(",", "\n").splitlines()
    except FileNotFoundError:
        return []
    out = []
    for line in raw:
        sym = line.split("#")[0].strip().upper()
        if sym:
            out.append(sym)
    return list(dict.fromkeys(out))


def load_theme_tickers(path: str = "themes.json") -> list[str]:
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return []
    out = []
    for th in data.get("themes", []):
        for sym in th.get("tickers", []):
            sym = str(sym).strip().upper()
            if sym:
                out.append(sym)
    return list(dict.fromkeys(out))


def build_ticker_universe() -> tuple[list[str], dict[str, dict]]:
    sp500 = extract_symbols_from_tables("https://en.wikipedia.org/wiki/List_of_S%26P_500_companies")
    nasdaq100 = extract_symbols_from_tables("https://en.wikipedia.org/wiki/List_of_NASDAQ-100_companies")
    dax = extract_symbols_from_tables("https://en.wikipedia.org/wiki/DAX", suffix=".DE")
    mdax = extract_symbols_from_tables("https://en.wikipedia.org/wiki/MDAX", suffix=".DE")
    sdax = resolve_index_by_names(SDAX_URL, "SDAX")
    cac40 = extract_symbols_from_tables("https://en.wikipedia.org/wiki/CAC_40", suffix=".PA")

    base_combined = []
    seen = set()

    de_small = _yahoo_german_screen()
    for sym in SEED_UNIVERSE + load_extra_tickers() + load_theme_tickers() + sp500 + nasdaq100 + dax + mdax + sdax + cac40 + de_small:
        if sym and sym not in seen and sym not in BLOCKED_TICKERS:
            seen.add(sym)
            base_combined.append(sym)

    base_limit = max(100, MAX_TICKERS - MAX_DISCOVERED_TICKERS)
    base_pool = base_combined[:base_limit]
    signal_meta, new_symbols = discover_dynamic_signals(base_pool, max_new=MAX_DISCOVERED_TICKERS)

    final_pool = list(base_pool)
    final_seen = set(final_pool)
    for sym in new_symbols:
        if sym not in final_seen and len(final_pool) < MAX_TICKERS:
            final_seen.add(sym)
            final_pool.append(sym)

    print(f"Gesamtpool aktiv: {len(final_pool)} eindeutige Ticker")
    return final_pool, signal_meta


def compute_rsi_series(series: pd.Series, period: int = 14) -> pd.Series:
    delta = series.diff()
    gain = delta.clip(lower=0).ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()
    rs = gain / loss.replace(0, np.nan)
    return 100 - (100 / (1 + rs))


ANOMALY_MIN_TURNOVER = 150_000.0


def detect_anomaly(price, close, high, low, volume, avg_vol_20, vol_ratio, atr14, sma50, sma200):
    out = {"level": "", "score": 0, "reasons": []}
    try:
        n = len(close)
        if n < 30 or price <= 0 or avg_vol_20 <= 0:
            return out
        if price * avg_vol_20 < ANOMALY_MIN_TURNOVER:
            return out

        prev_close = float(close.iloc[-2])
        day_ret = ((price / prev_close) - 1.0) * 100.0 if prev_close > 0 else 0.0
        ret3d = ((price / float(close.iloc[-4])) - 1.0) * 100.0 if n > 4 else 0.0
        vol3 = float(volume.tail(3).mean())
        vol3_ratio = vol3 / avg_vol_20
        prior_high = float(high.iloc[-253:-1].max()) if n > 30 else 0.0
        day_range = float(high.iloc[-1]) - float(low.iloc[-1])

        score = 0
        reasons = []

        if vol_ratio >= 5:
            score += 3
            reasons.append(f"Volumen {vol_ratio:.1f}x")
        elif vol_ratio >= 3:
            score += 2
            reasons.append(f"Volumen {vol_ratio:.1f}x")
        elif vol_ratio >= 2:
            score += 1
            reasons.append(f"Volumen {vol_ratio:.1f}x")

        if day_ret >= 15:
            score += 3
            reasons.append(f"Tag +{day_ret:.0f} %")
        elif day_ret >= 8:
            score += 2
            reasons.append(f"Tag +{day_ret:.0f} %")
        elif day_ret >= 4:
            score += 1
            reasons.append(f"Tag +{day_ret:.0f} %")

        if prior_high > 0 and price >= prior_high:
            score += 2
            reasons.append("neues 52W-Hoch")
        elif prior_high > 0 and price >= prior_high * 0.95:
            score += 1
            reasons.append("nahe 52W-Hoch")

        if atr14 > 0 and day_range >= 2.5 * atr14 and day_ret > 0:
            score += 1
            reasons.append("Range > 2,5x ATR")

        quiet_build = bool(
            vol3_ratio >= 2.0
            and abs(ret3d) <= 6.0
            and price > sma50
            and price > sma200 * 0.9
        )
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


def build_anomaly_list(results, top_n=15):
    items = [r for r in results if r.get("anomalyLevel")]
    order = {"Alarm": 0, "Anomalie": 1, "Früh": 2}
    items.sort(key=lambda r: (order.get(r["anomalyLevel"], 9), -r.get("anomalyScore", 0)))
    return [
        {
            "ticker": r["ticker"], "name": r["name"], "price": r["price"], "currency": r["currency"],
            "level": r["anomalyLevel"], "score": r["anomalyScore"],
            "reasons": r.get("anomalyReasons", []),
        }
        for r in items[:top_n]
    ]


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
        std20 = close.rolling(20).std()
        bw = (4.0 * std20 / sma20).dropna()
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

        obv = (np.sign(close.diff().fillna(0.0)) * volume).cumsum()
        obv_chg = float(obv.iloc[-1] - obv.iloc[-21])
        vol20_sum = float(volume.tail(20).sum())
        rng = (high - low).replace(0, np.nan)
        mfm = (((close - low) - (high - close)) / rng).fillna(0.0)
        cmf = float((mfm * volume).tail(20).sum() / vol20_sum) if vol20_sum > 0 else 0.0
        high60 = float(high.tail(60).max())
        dist60 = ((price / high60) - 1.0) * 100.0 if high60 > 0 else -100.0
        higher_lows = float(low.tail(10).min()) >= float(low.iloc[-20:-10].min())
        pivot = float(high.tail(20).max())

        compressed = pct_rank <= 0.35
        score = 0
        reasons = []
        if pct_rank <= 0.20:
            score += 2
            reasons.append(f"Bollinger-Kompression (unteres {pct_rank * 100:.0f} %)")
        elif compressed:
            score += 1
            reasons.append(f"leichte Kompression ({pct_rank * 100:.0f} %)")
        if days >= 3:
            score += 1
            reasons.append(f"seit {days} Tagen eng")
        if range_ratio <= 0.6:
            score += 1
            reasons.append("Tagesspanne schrumpft")
        if obv_chg > 0 and abs(ret10) <= 8.0:
            score += 1
            reasons.append("OBV steigt bei flachem Kurs")
        if cmf >= 0.10:
            score += 1
            reasons.append(f"Geldzufluss (CMF {cmf:.2f})")
        if up_down_vol_ratio >= 1.3:
            score += 1
            reasons.append(f"Up/Down-Volumen {up_down_vol_ratio:.1f}")
        if vol10_ratio <= 0.7:
            score += 1
            reasons.append("Volumen trocknet aus")
        if dist60 >= -15.0:
            score += 1
            reasons.append("nahe 60T-Hoch")
        if higher_lows:
            score += 1
            reasons.append("höhere Tiefs")

        out["score"] = score
        out["reasons"] = reasons
        out["pivot"] = round(pivot, 2)
        out["distPivotPct"] = round(((pivot / price) - 1.0) * 100.0, 1)
        out["days"] = days

        uptrend_ok = price > sma50 and dist60 >= -15.0
        explosive_ok = avg_range_pct >= 2.5
        if uptrend_ok and explosive_ok and pct_rank <= 0.20 and days >= 3 and range_ratio <= 0.9 and score >= 6:
            out["level"] = "Aufgeladen"
        elif uptrend_ok and compressed and range_ratio <= 0.85 and score >= 6:
            out["level"] = "Aufbau"
    except Exception:
        return {"level": "", "score": 0, "reasons": [], "pivot": None, "distPivotPct": None, "days": 0}
    return out


def build_buildup_list(results, top_n=15):
    items = [r for r in results if r.get("buildupLevel")]
    order = {"Aufgeladen": 0, "Aufbau": 1}
    items.sort(key=lambda r: (order.get(r["buildupLevel"], 9), -r.get("buildupScore", 0)))
    return [
        {
            "ticker": r["ticker"], "name": r["name"], "price": r["price"], "currency": r["currency"],
            "level": r["buildupLevel"], "score": r["buildupScore"], "pivot": r.get("buildupPivot"),
            "distPivotPct": r.get("buildupDistPivotPct"), "days": r.get("buildupDays"),
            "reasons": r.get("buildupReasons", []),
        }
        for r in items[:top_n]
    ]


def _pick_field_series(block: pd.DataFrame, field: str, fallback_series: pd.Series | None = None) -> pd.Series:
    if field in block:
        s = block[field]
        if isinstance(s, pd.DataFrame):
            s = s.iloc[:, 0]
        return s
    if fallback_series is not None:
        return fallback_series
    return pd.Series(np.nan, index=block.index)


def _extract_single_history(df: pd.DataFrame, sym: str) -> pd.DataFrame | None:
    if df is None or df.empty:
        return None

    if not isinstance(df.columns, pd.MultiIndex):
        if "Close" not in df.columns:
            return None
        close_s = df["Close"]
        high_s = df["High"] if "High" in df.columns else close_s
        low_s = df["Low"] if "Low" in df.columns else close_s
        vol_s = df["Volume"] if "Volume" in df.columns else pd.Series(0.0, index=df.index)
        sub = pd.DataFrame({"Close": close_s, "High": high_s, "Low": low_s, "Volume": vol_s}).dropna(subset=["Close"])
        return sub if len(sub) >= 60 else None

    lvl0 = set(df.columns.get_level_values(0))
    lvl1 = set(df.columns.get_level_values(1))

    if sym in lvl0:
        block = df[sym]
        close_s = _pick_field_series(block, "Close")
        high_s = _pick_field_series(block, "High", close_s)
        low_s = _pick_field_series(block, "Low", close_s)
        vol_s = _pick_field_series(block, "Volume", pd.Series(0.0, index=block.index))
    elif "Close" in lvl0:
        close_s = df["Close"][sym] if sym in df["Close"].columns else pd.Series(dtype=float)
        high_s = df["High"][sym] if ("High" in lvl0 and sym in df["High"].columns) else close_s
        low_s = df["Low"][sym] if ("Low" in lvl0 and sym in df["Low"].columns) else close_s
        vol_s = df["Volume"][sym] if ("Volume" in lvl0 and sym in df["Volume"].columns) else pd.Series(0.0, index=close_s.index)
    elif "Close" in lvl1:
        extracted = {}
        for field in ("Close", "High", "Low", "Volume"):
            matches = [c for c in df.columns if c[1] == field and (c[0] == sym or len(lvl0) == 1)]
            if matches:
                s = df[matches[0]]
                if isinstance(s, pd.DataFrame):
                    s = s.iloc[:, 0]
                extracted[field] = s
        if "Close" not in extracted:
            return None
        close_s = extracted["Close"]
        high_s = extracted.get("High", close_s)
        low_s = extracted.get("Low", close_s)
        vol_s = extracted.get("Volume", pd.Series(0.0, index=close_s.index))
    else:
        return None

    sub = pd.DataFrame({"Close": close_s, "High": high_s, "Low": low_s, "Volume": vol_s}).dropna(subset=["Close"])
    return sub if len(sub) >= 60 else None


def download_history_batches(tickers: list[str]) -> dict[str, pd.DataFrame]:
    all_tickers = list(dict.fromkeys(["^GSPC", "EURUSD=X", "EURHKD=X"] + [b[0] for b in BENCHMARKS.values()] + tickers))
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
            warn(f"Kurs-Batch-Fehler bei Block {i}: {e}")
        time.sleep(0.9)

    return history_map


def load_previous_data(path: str = "data.json") -> dict | None:
    if not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def is_previous_data_fresh(prev_data: dict | None, max_age_hours: float = FUNDAMENTAL_REFRESH_HOURS) -> bool:
    if not prev_data or not isinstance(prev_data.get("stocks"), list) or not prev_data["stocks"]:
        return False
    updated_str = str(prev_data.get("updated_at") or "").replace(" UTC", "").strip()
    if not updated_str:
        return False
    try:
        dt = datetime.strptime(updated_str, "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)
        age_hours = (datetime.now(timezone.utc) - dt).total_seconds() / 3600.0
        return 0 <= age_hours < max_age_hours
    except Exception:
        return False


def _parse_earnings_date(raw_val) -> datetime | None:
    if raw_val is None:
        return None
    if isinstance(raw_val, (list, tuple, pd.Series, np.ndarray)):
        for elem in raw_val:
            dt = _parse_earnings_date(elem)
            if dt is not None:
                return dt
        return None
    if isinstance(raw_val, (int, float)) and not isinstance(raw_val, bool):
        if math.isnan(raw_val) or raw_val <= 0:
            return None
        ts = raw_val / 1000.0 if raw_val > 1e11 else raw_val
        try:
            return datetime.fromtimestamp(ts, tz=timezone.utc)
        except Exception:
            return None
    if isinstance(raw_val, datetime):
        return raw_val if raw_val.tzinfo else raw_val.replace(tzinfo=timezone.utc)
    if isinstance(raw_val, pd.Timestamp):
        if pd.isna(raw_val):
            return None
        dt = raw_val.to_pydatetime()
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    if isinstance(raw_val, str):
        s = raw_val.strip()
        if not s:
            return None
        try:
            dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except Exception:
            return None
    return None


def _extract_next_earnings(t: yf.Ticker, info: dict) -> tuple[str | None, int | None]:
    now = datetime.now(timezone.utc)
    candidates = []

    for key in ("earningsTimestamp", "earningsTimestampStart", "earningsTimestampEnd"):
        dt = _parse_earnings_date(info.get(key))
        if dt is not None:
            candidates.append(dt)

    try:
        cal = getattr(t, "calendar", None)
        if isinstance(cal, dict):
            for k in ("Earnings Date", "earningsDate"):
                dt = _parse_earnings_date(cal.get(k))
                if dt is not None:
                    candidates.append(dt)
        elif cal is not None and not getattr(cal, "empty", True):
            for idx_label in ("Earnings Date", "earningsDate"):
                if hasattr(cal, "index") and idx_label in cal.index:
                    row = cal.loc[idx_label]
                    vals = row.tolist() if hasattr(row, "tolist") else [row]
                    for v in vals:
                        dt = _parse_earnings_date(v)
                        if dt is not None:
                            candidates.append(dt)
    except Exception:
        pass

    future_dates = [d for d in candidates if (d - now).days >= -1]
    if not future_dates:
        return None, None

    nearest = min(future_dates, key=lambda d: abs((d - now).total_seconds()))
    days_left = max(0, int(round((nearest - now).total_seconds() / 86400.0)))
    return nearest.strftime("%Y-%m-%d"), days_left


def fetch_info_single(sym: str) -> tuple[str, dict]:
    time.sleep(random.uniform(0.10, 0.30))
    try:
        t = yf.Ticker(sym)
        fi = getattr(t, "fast_info", None)
        q_type = str(getattr(fi, "quote_type", "") or "").upper() if fi is not None else ""
        if q_type and q_type not in ("EQUITY", "STOCK"):
            return sym, {"quoteType": q_type}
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
            except Exception as e:
                print(f"Analystenziele {sym}: {e}")

        e_date, e_days = _extract_next_earnings(t, info)
        info["_earningsDate"] = e_date
        info["_daysToEarnings"] = e_days

        return sym, info
    except Exception as e:
        print(f"Info-Abruf fehlgeschlagen {sym}: {e}")
        return sym, {}


def _cached_stock_to_info_like(old: dict) -> dict:
    info = {}
    if old.get("name"):
        info["shortName"] = old["name"]
    if old.get("currency"):
        info["currency"] = old["currency"]
    if old.get("sector"):
        info["sector"] = old["sector"]
    if old.get("industry"):
        info["industry"] = old["industry"]
    if old.get("country"):
        info["country"] = old["country"]
    if old.get("isin") and old.get("isin") != "—":
        info["isin"] = old["isin"]
    if isinstance(old.get("revGrowth"), (int, float)):
        info["revenueGrowth"] = old["revGrowth"] / 100.0
    if isinstance(old.get("roe"), (int, float)):
        info["returnOnEquity"] = old["roe"] / 100.0
    if isinstance(old.get("profitMargin"), (int, float)):
        info["profitMargins"] = old["profitMargin"] / 100.0
    if isinstance(old.get("forwardPE"), (int, float)):
        info["forwardPE"] = old["forwardPE"]
    if isinstance(old.get("targetMean"), (int, float)):
        info["targetMeanPrice"] = old["targetMean"]
    if isinstance(old.get("targetHigh"), (int, float)):
        info["targetHighPrice"] = old["targetHigh"]
    if isinstance(old.get("targetLow"), (int, float)):
        info["targetLowPrice"] = old["targetLow"]
    if old.get("analystRec") and old.get("analystRec") != "—":
        info["recommendationKey"] = old["analystRec"]
    if isinstance(old.get("shortFloatPct"), (int, float)):
        info["shortPercentOfFloat"] = old["shortFloatPct"] / 100.0
    info["_earningsDate"] = old.get("earningsDate")
    info["_daysToEarnings"] = old.get("daysToEarnings")
    info["_cachedCashBurn"] = bool(old.get("cashBurn"))
    return info


SECTOR_NARRATIVE_BLOCKLIST = {
    "Consumer Cyclical": {"Halbleiter / Chips", "Biotech / FDA", "Quanten"},
    "Consumer Defensive": {"Halbleiter / Chips", "Biotech / FDA", "Quanten", "Defense / Space"},
    "Real Estate": {"Halbleiter / Chips", "Biotech / FDA", "Quanten", "Defense / Space"},
    "Financial Services": {"Halbleiter / Chips", "Biotech / FDA", "Quanten", "Defense / Space"},
    "Utilities": {"Halbleiter / Chips", "Biotech / FDA", "Quanten"},
    "Basic Materials": {"Halbleiter / Chips", "Biotech / FDA", "Quanten"},
}


def _kw_in_text(kw: str, text: str) -> bool:
    pat = r"\b" + re.escape(kw.strip().lower()) + r"\b"
    return bool(re.search(pat, text))


def infer_narrative_from_news(news_items: list[dict], latest_upgrade: str | None, item: dict | None = None) -> str | None:
    titles = [str(n.get("title") or "").strip() for n in (news_items or []) if str(n.get("title") or "").strip()]
    if latest_upgrade:
        titles.append(str(latest_upgrade).strip())
    if not titles:
        return None

    ticker_base = str((item or {}).get("ticker") or "").split(".")[0].strip().lower()
    name_tok = _name_token(str((item or {}).get("name") or ""))
    sector = str((item or {}).get("sector") or "").strip()
    blocked_labels = SECTOR_NARRATIVE_BLOCKLIST.get(sector, set())

    relevant_titles = []
    for t in titles:
        tl = t.lower()
        has_ticker = bool(ticker_base and len(ticker_base) >= 2 and re.search(r"\b" + re.escape(ticker_base) + r"\b", tl))
        has_name = bool(name_tok and len(name_tok) >= 3 and name_tok in re.sub(r"[^a-z0-9]", "", _ascii_lower(tl)))
        if has_ticker or has_name:
            relevant_titles.append(tl)

    # Nur firmenspezifische Schlagzeilen auswerten; falls keine vorhanden, mindestens 2 Treffer verlangen
    use_titles = relevant_titles if relevant_titles else [t.lower() for t in titles]
    min_hits = 1 if relevant_titles else 2
    blob = " ".join(use_titles)

    best_label = None
    best_hits = 0
    for label, keywords in NARRATIVE_KEYWORDS:
        if label in blocked_labels:
            continue
        hits = sum(1 for kw in keywords if _kw_in_text(kw, blob))
        if hits >= min_hits and hits > best_hits:
            best_hits = hits
            best_label = label
    return best_label


def _extract_recent_news_and_upgrade(sym: str) -> tuple[str, list[dict], str | None]:
    time.sleep(random.uniform(0.12, 0.32))
    news_items = []
    latest_upgrade = None
    try:
        t = yf.Ticker(sym)
        raw_news = getattr(t, "news", None) or []
        for entry in raw_news[:4]:
            content = entry.get("content") if isinstance(entry, dict) and isinstance(entry.get("content"), dict) else entry
            if not isinstance(content, dict):
                continue
            title = content.get("title") or entry.get("title")
            provider = (
                (content.get("provider") or {}).get("displayName")
                if isinstance(content.get("provider"), dict)
                else (content.get("publisher") or entry.get("publisher") or "")
            )
            pub_date = content.get("pubDate") or content.get("displayTime") or ""
            click_url = (
                (content.get("canonicalUrl") or {}).get("url")
                or (content.get("clickThroughUrl") or {}).get("url")
                or entry.get("link")
                or ""
            )
            if title:
                news_items.append({
                    "title": str(title).strip(),
                    "publisher": str(provider).strip(),
                    "date": str(pub_date)[:10],
                    "url": str(click_url).strip(),
                })
    except Exception:
        pass

    try:
        upg = getattr(t, "upgrades_downgrades", None)
        if upg is not None and not getattr(upg, "empty", True):
            df_upg = upg.sort_index(ascending=False) if hasattr(upg, "sort_index") else upg
            row = df_upg.iloc[0] if hasattr(df_upg, "iloc") else None
            if row is not None:
                firm = str(row.get("Firm") or row.get("firm") or "").strip()
                to_grade = str(row.get("ToGrade") or row.get("toGrade") or row.get("Current") or "").strip()
                raw_action = str(row.get("Action") or row.get("action") or "").strip()
                action_map = {"up": "Upgrade", "down": "Downgrade", "init": "Initiated", "reit": "Reiterated", "main": ""}
                action = action_map.get(raw_action.lower(), raw_action)
                dt_str = str(df_upg.index[0])[:10] if hasattr(df_upg, "index") and len(df_upg.index) > 0 else ""
                parts = [p for p in (firm, action, to_grade) if p]
                if parts:
                    latest_upgrade = f"{' · '.join(str(p) for p in parts)}" + (f" ({dt_str})" if dt_str else "")
    except Exception:
        pass

    return sym, news_items, latest_upgrade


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
    tr1 = (high - low).abs()
    tr2 = (high - prev_close).abs()
    tr3 = (low - prev_close).abs()
    tr = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)
    atr_s = tr.rolling(window=period).mean()
    val = atr_s.iloc[-1] if len(atr_s) > 0 and pd.notna(atr_s.iloc[-1]) else (high.tail(period) - low.tail(period)).mean()
    return float(val) if pd.notna(val) and val > 0 else float(close.iloc[-1] * 0.025)


def evaluate_market_regime(sp500_hist: pd.DataFrame | None) -> dict:
    if sp500_hist is None or len(sp500_hist["Close"]) < 50:
        return {"regime": "Neutral", "mom3m": 0.0, "aboveSma50": True, "aboveSma200": True}

    c = sp500_hist["Close"].dropna()
    price = float(c.iloc[-1])
    sma20_s = c.rolling(20).mean()
    sma50_s = c.rolling(50).mean()
    sma20 = float(sma20_s.iloc[-1]) if pd.notna(sma20_s.iloc[-1]) else price
    sma50 = float(sma50_s.iloc[-1]) if pd.notna(sma50_s.iloc[-1]) else price
    sma200 = float(c.rolling(200).mean().iloc[-1]) if len(c) >= 200 and pd.notna(c.rolling(200).mean().iloc[-1]) else sma50
    mom3m = ((price - float(c.iloc[-63])) / float(c.iloc[-63])) * 100.0 if len(c) >= 63 else 0.0
    ret10d = ((price - float(c.iloc[-11])) / float(c.iloc[-11])) * 100.0 if len(c) >= 11 else 0.0

    above20 = price > sma20
    above50 = price > sma50
    above200 = price > sma200

    if above50 and above200 and mom3m >= 0:
        regime = "Risk-On"
    elif (not above50) and (not above200):
        regime = "Risk-Off"
        if above20 and ret10d >= RECOVERY_MIN_RET10D:
            regime = "Erholung"
    else:
        regime = "Selektiv"

    return {
        "regime": regime,
        "mom3m": round(mom3m, 1),
        "ret10d": round(ret10d, 1),
        "aboveSma20": above20,
        "aboveSma50": above50,
        "aboveSma200": above200,
    }


def compute_sr_zones(high, low, close, price: float, atr: float, lookback: int = 250, k: int = 5) -> list[dict]:
    """Unterstuetzungs-/Widerstandszonen aus Umkehrpunkten (Hoch-/Tiefpunkte), gebuendelt nach Naehe.
    Reine Rechenregel, keine Prognose. Liefert bis zu 2 Zonen je Seite (Typ 'R' oben, 'S' unten)."""
    try:
        h_ = [float(x) for x in high.tail(lookback).tolist()]
        l_ = [float(x) for x in low.tail(lookback).tolist()]
    except Exception:
        return []
    atr = float(atr) if atr is not None and atr == atr else 0.0
    n = len(h_)
    if n < 2 * k + 10 or price <= 0:
        return []
    tol = max(0.5 * (atr or 0.0), price * 0.012)
    pivots = []
    for i in range(k, n - k):
        if h_[i] >= max(h_[i - k:i + k + 1]):
            pivots.append((h_[i], i))
        if l_[i] <= min(l_[i - k:i + k + 1]):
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
        lo -= pad
        hi += pad
        touches = len(c)
        last_i = max(p[1] for p in c)
        zones.append({"low": lo, "high": hi, "touches": touches, "age": n - 1 - last_i})
    res = [z for z in zones if z["low"] > price * 1.003 and z["touches"] >= 2]
    sup = [z for z in zones if z["high"] < price * 0.997 and z["touches"] >= 2]
    res.sort(key=lambda z: z["low"])
    sup.sort(key=lambda z: z["high"], reverse=True)
    inside = [z for z in zones if z["low"] * 0.997 <= price <= z["high"] * 1.003 and z["touches"] >= 2]
    out = []
    for kind, lst in (("R", res[:2]), ("S", sup[:2])):
        for z in lst:
            out.append({"type": kind, "low": round(z["low"], 2), "high": round(z["high"], 2), "touches": z["touches"], "age": z["age"]})
    for z in inside[:1]:
        out.append({"type": "I", "low": round(z["low"], 2), "high": round(z["high"], 2), "touches": z["touches"], "age": z["age"]})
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
    ref_ret = sp500_3m_ret if bench_ret is None else bench_ret
    rs_3m = ret_3m - ref_ret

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
    if price > sma50:
        tech_score += 22
    if price > sma200:
        tech_score += 22
    if sma50 > sma200:
        tech_score += 8
    if sma50_rising:
        tech_score += 6
    if rs_3m > 0:
        tech_score += min(20, int(rs_3m * 1.2))
    if 45 <= rsi <= 68:
        tech_score += 10
    elif 30 <= rsi < 45:
        tech_score += 5
    if dist_52w >= -15:
        tech_score += 6
    if up_down_vol_ratio >= 1.1:
        tech_score += 6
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
            if rev_growth > 0.20:
                funda_score += 18
            elif rev_growth > 0.08:
                funda_score += 11
            elif rev_growth > 0:
                funda_score += 5
            else:
                funda_score -= 10

        if isinstance(roe, (int, float)):
            if roe > 0.18:
                funda_score += 14
            elif roe > 0.08:
                funda_score += 8
            elif roe < 0:
                funda_score -= 10

        if isinstance(profit_margin, (int, float)):
            if profit_margin > 0.15:
                funda_score += 14
            elif profit_margin > 0.05:
                funda_score += 8
            elif profit_margin < 0:
                funda_score -= 8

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
    momentum = bool(
        price > sma20
        and (ret20d >= MOMENTUM_RET20D or ret5d >= MOMENTUM_RET5D)
        and (vol_ratio >= 1.2 or up_down_vol_ratio >= 1.2)
    )

    prior_high20 = float(high.iloc[-21:-1].max()) if len(high) > 21 else high_52w
    dist_sma20_pct = ((price - sma20) / sma20 * 100.0) if sma20 > 0 else 0.0
    swing_setup = ""
    swing_days = ""
    swing_mult_stop = 1.5
    swing_mult_rr = 2.0
    if (
        price > prior_high20 > 0
        and price > sma50
        and vol_ratio >= 1.5
        and atr_pct >= 2.0
        and rsi < 80
        and ((price - prior_high20) / prior_high20) * 100.0 <= 5.0
    ):
        swing_setup = "Ausbruch"
        swing_days = "5–15 Tage"
        swing_mult_stop = 2.0
    elif (
        price > sma50
        and sma50_rising
        and abs(dist_sma20_pct) <= 3.0
        and 40.0 <= rsi <= 55.0
        and vol_ratio <= 1.1
    ):
        swing_setup = "Pullback"
        swing_days = "3–10 Tage"
        swing_mult_stop = 1.5
    elif momentum and price < sma50 and ret5d >= MOMENTUM_RET5D:
        swing_setup = "Rebound"
        swing_days = "2–5 Tage"
        swing_mult_stop = 1.2
        swing_mult_rr = 1.5
    swing_stop = swing_target = swing_rr = None
    if swing_setup and atr14 > 0:
        swing_stop = round(max(0.01, price - swing_mult_stop * atr14), 2)
        swing_target = round(price + swing_mult_rr * (price - swing_stop), 2)
        swing_rr = round(swing_mult_rr, 1)

    is_risk_off = (market_regime == "Risk-Off")
    is_risk_on = (market_regime == "Risk-On")
    min_score_trend = 64 if is_risk_off else 56
    min_score_breakout = 63 if is_risk_off else 55
    min_funda_pullback = 66 if is_risk_off else 60
    min_score_bottom = 60 if is_risk_off else 52

    is_trend_buy = (
        total_score >= min_score_trend
        and price > sma50
        and sma50_rising
        and strong_close
        and status == "Starker Aufwärtstrend"
        and (not is_risk_off or rs_3m > 4)
    )
    is_breakout_buy = (
        total_score >= min_score_breakout
        and price > sma50
        and strong_close
        and status == "Erster Ausbruch"
        and (rs_3m > (2 if is_risk_off else -3) or vol_spike)
    )
    is_pullback_buy = (
        status == "Gesunder Rücksetzer"
        and price > sma200
        and strong_close
        and funda_score >= min_funda_pullback
        and rsi >= 32
    )
    is_bottom_buy = (
        status == "Boden-Check"
        and total_score >= min_score_bottom
        and strong_close
        and (rs_3m > (1 if is_risk_off else -5) or vol_spike)
    )

    is_spike_buy = (
        momentum
        and price > sma20
        and strong_close
        and (ret5d >= 20.0 or ret20d >= 40.0)
        and vol_ratio >= 2.5
        and avg_vol_20 >= 500_000
        and rsi < 90
    )

    if is_trend_buy or is_breakout_buy or is_pullback_buy or is_bottom_buy or is_spike_buy:
        rating = "kaufen"
    elif (total_score < 38 or status == "Klarer Abwärtstrend") and not momentum:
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
        elif is_spike_buy and not is_trend_buy:
            setup_label = "Momentum-Spike (spekulativ)"
        else:
            setup_label = "Trend-Fortsetzung"
    elif rating == "verkaufen":
        setup_label = "Schwacher Trend"
    else:
        setup_label = "Beobachten"

    # Long-Zonen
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

    sell_ref = high_52w
    if isinstance(target_mean, (int, float)) and target_mean > price * 1.03:
        sell_ref = max(high_52w, float(target_mean))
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

    # Short-Zonen & Short-Setup-Prüfung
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

    is_rebound_short = (
        price < sma50
        and price < sma200
        and (not sma50_rising)
        and rs_3m < (-10.0 if is_risk_on else -6.0)
        and 42 <= rsi <= 64
        and dist_sz1_pct <= 4.0
        and short_rr_ratio >= (2.0 if is_risk_on else 1.5)
        and avg_vol_20 >= 500_000
        and not squeeze_block
        and not earnings_block
    )
    is_breakdown_short = (
        price < sma50
        and price < sma200
        and (not sma50_rising)
        and rs_3m < (-12.0 if is_risk_on else -8.0)
        and weak_close
        and up_down_vol_ratio <= 0.95
        and 32 <= rsi < 52
        and short_rr_ratio >= (2.0 if is_risk_on else 1.5)
        and avg_vol_20 >= 500_000
        and not squeeze_block
        and not earnings_block
    )
    is_short_candidate = bool(is_rebound_short or is_breakdown_short)
    short_setup = "Rebound-Short" if is_rebound_short else ("Breakdown-Short" if is_breakdown_short else None)

    if atr_pct <= 2.0:
        max_lev = 8
    elif atr_pct <= 3.5:
        max_lev = 5
    elif atr_pct <= 5.5:
        max_lev = 3
    else:
        max_lev = 2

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

    name = NAME_OVERRIDES.get(sym) or info.get("shortName") or info.get("longName") or sym
    currency = info.get("currency") or ("EUR" if sym.endswith((".DE", ".PA", ".AS", ".MI", ".MC")) else ("HKD" if sym.endswith(".HK") else "USD"))
    country = info.get("country") or ("Germany" if sym.endswith(".DE") else ("France" if sym.endswith(".PA") else ("Hong Kong" if sym.endswith(".HK") else "USA")))
    sector = info.get("sector") or "Sonstige"
    industry = info.get("industry") or sector
    isin = info.get("isin") or "—"

    tail_close = close.tail(60)
    tail_sma50 = sma50_s.tail(60)
    tail_rsi = rsi_s.tail(60)

    history_pts = [round(float(x), 2) for x in tail_close.tolist()]
    sma50_pts = [round(float(x), 2) if pd.notna(x) else None for x in tail_sma50.tolist()]
    rsi_pts = [round(float(x), 1) if pd.notna(x) else 50.0 for x in tail_rsi.tolist()]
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
    is_catalyst = bool((sig_meta.get("stocktwits") or sig_meta.get("yahooMover") or sig_meta.get("newsHit")) and avg_vol_20 >= 300_000)

    return {
        "ticker": sym,
        "name": name,
        "isin": isin,
        "is_core": False,
        "newInFocus": False,
        "scoreDelta": 0.0,
        "stocktwitsTrending": is_st_trending,
        "stocktwitsRank": st_rank,
        "newsCatalyst": is_catalyst,
        "catalystTopic": None,
        "isShortCandidate": is_short_candidate,
        "shortSetup": short_setup,
        "shortZone1": f"{short_zone_1_low} – {short_zone_1_high}",
        "shortZone1Low": short_zone_1_low,
        "shortZone1High": short_zone_1_high,
        "shortZone1Mid": short_zone_1_mid,
        "distShortZone1Pct": dist_sz1_pct,
        "shortStop": short_stop,
        "shortTarget": f"{short_target_low} – {short_target_high}",
        "shortTargetMid": short_target_mid,
        "shortRrRatio": short_rr_ratio,
        "tag": setup_label,
        "setup_label": setup_label,
        "strategy": strategy,
        "rating": rating,
        "status": status,
        "country": country,
        "sector": sector,
        "industry": industry,
        "currency": currency,
        "price": round(price, 2),
        "sma50": round(sma50, 2),
        "sma200": round(sma200, 2),
        "sma50Rising": sma50_rising,
        "strongClose": strong_close,
        "volRatio": vol_ratio,
        "momentum": momentum,
        "anomalyLevel": anomaly["level"],
        "anomalyScore": anomaly["score"],
        "anomalyReasons": anomaly["reasons"],
        "buildupLevel": buildup["level"],
        "buildupScore": buildup["score"],
        "buildupReasons": buildup["reasons"],
        "buildupPivot": buildup["pivot"],
        "buildupDistPivotPct": buildup["distPivotPct"],
        "buildupDays": buildup["days"],
        "ret20d": round(ret20d, 1),
        "ret5d": round(ret5d, 1),
        "swingSetup": swing_setup,
        "swingDays": swing_days,
        "swingStop": swing_stop,
        "swingTarget": swing_target,
        "swingRR": swing_rr,
        "upDownVolRatio": up_down_vol_ratio,
        "cashBurn": cash_burn,
        "high52w": round(high_52w, 2),
        "distHighPct": round(dist_52w, 1),
        "distBuyZone1Pct": dist_bz1_pct,
        "atr14": round(atr14, 2),
        "atrPct": atr_pct,
        "stopLoss": stop_loss,
        "rrRatio": rr_ratio,
        "maxSuggestedLeverage": max_lev,
        "earningsDate": earnings_date,
        "daysToEarnings": days_to_earnings,
        "earningsKnown": days_to_earnings is not None,
        "shortFloatPct": round(float(short_float) * 100.0, 1) if isinstance(short_float, (int, float)) and 0 < short_float < 1.5 else None,
        "gapRiskPct": gap_risk_pct,
        "stopInsideGap": stop_inside_gap,
        "benchmark": bench_name,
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
        "latestUpgrade": None,
        "news": [],
        "buyZone1": f"{buy_zone_1_low} – {buy_zone_1_high}",
        "buyZone1Low": buy_zone_1_low,
        "buyZone1High": buy_zone_1_high,
        "buyZone1Mid": buy_zone_1_mid,
        "buyZone2": f"{buy_zone_2_low} – {buy_zone_2_high}",
        "buyZone2Mid": buy_zone_2_mid,
        "sellZone": f"{sell_zone_low} – {sell_zone_high}",
        "sellZoneMid": sell_zone_mid,
        "history": history_pts,
        "sma50Series": sma50_pts,
        "rsiSeries": rsi_pts,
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
        heat_score = round(avg_rs * 1.4 + (avg_vol_spike - 1.0) * 18.0 + hype_hits * 5.0 + buy_hits * 2.5, 1)
        radar.append({
            "name": name,
            "sector": items[0].get("sector") or name,
            "count": len(items),
            "avgRs3m": avg_rs,
            "avgVolRatio": avg_vol_spike,
            "hypeHits": hype_hits,
            "buyHits": buy_hits,
            "heatScore": heat_score,
        })

    radar.sort(key=lambda r: r["heatScore"], reverse=True)
    return radar[:top_n]


def mark_dynamic_focus_list(
    results: list[dict],
    market_regime: str,
    max_focus: int = 20,
    max_trend_continuation: int = 8,
) -> None:
    is_risk_off = (market_regime == "Risk-Off")
    min_score = 72 if is_risk_off else 68
    min_rs = 3.0 if is_risk_off else 0.0

    candidates = []
    for item in results:
        if item["rating"] != "kaufen":
            continue
        if item["total_score"] < min_score or item["rs3m"] <= min_rs:
            continue
        if item["avgVolume"] < 750_000:
            continue
        if item["rsi"] > 65:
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
        key=lambda x: (
            x["setup_label"] in ("Pullback-Chance", "Ausbruch-Setup"),
            x.get("stocktwitsTrending", False) or x.get("newsCatalyst", False),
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
    picks = set(load_extra_tickers())
    for item in results:
        item["topPick"] = item["ticker"] in picks
    found = {i["ticker"] for i in results if i["topPick"]}
    missing = sorted(picks - found)
    print(f"Top Picks: {len(found)} von {len(picks)} gefunden. Fehlend: {', '.join(missing) or '-'}")
    print(f"Dynamische Fokus-Liste abgeleitet ({market_regime}): {len(focus_tickers)} Setups (davon Trend-Fortsetzung: {trend_count})")


def apply_previous_scan_diff(results: list[dict], prev_stocks: list[dict]) -> None:
    if not prev_stocks:
        return
    prev_map = {s.get("ticker"): s for s in prev_stocks if isinstance(s, dict) and s.get("ticker")}
    for item in results:
        old = prev_map.get(item["ticker"])
        if not old:
            continue
        old_total = old.get("total_score")
        if isinstance(old_total, (int, float)):
            item["scoreDelta"] = round(float(item["total_score"]) - float(old_total), 1)
        was_core = bool(old.get("is_core") or old.get("tag") == "Fokus-Liste")
        item["newInFocus"] = bool(item.get("is_core") and not was_core)


# ---------------------------------------------------------------------------
# Zusatz-News: Finnhub (US), SEC EDGAR (US, 8-K), Google News RSS und GDELT (Europa)
# ---------------------------------------------------------------------------
FINNHUB_KEY = os.environ.get("FINNHUB_API_KEY", "").strip()
SEC_CONTACT = os.environ.get("SEC_CONTACT", "").strip() or "alphapulse-screener@users.noreply.github.com"
SEC_HEADERS = {"User-Agent": f"AlphaPulse Screener {SEC_CONTACT}", "Accept-Encoding": "gzip, deflate"}
FINNHUB_DAYS = 7
FINNHUB_MAX_CALLS = 100
FINNHUB_PER_STOCK = 4
FINNHUB_TIME_BUDGET_S = 200
EDGAR_DAYS = 14
EDGAR_TIME_BUDGET_S = 150
GNEWS_MAX_CALLS = 30
GNEWS_PER_STOCK = 3
GNEWS_PAUSE_S = 1.5
GNEWS_TIME_BUDGET_S = 90
GNEWS_EDITIONS = {
    ".DE": {"hl": "de", "gl": "DE", "ceid": "DE:de", "word": "Aktie"},
    ".PA": {"hl": "fr", "gl": "FR", "ceid": "FR:fr", "word": "action"},
}
GDELT_URL = "https://api.gdeltproject.org/api/v2/doc/doc"
GDELT_MAX_CALLS = 0
GDELT_PER_STOCK = 3
GDELT_PAUSE_S = 5.5
GDELT_TIME_BUDGET_S = 140
GDELT_COUNTRIES = {
    ".DE": "germany", ".PA": "france", ".AS": "netherlands", ".MI": "italy",
    ".MC": "spain", ".L": "unitedkingdom", ".SW": "switzerland",
}
EXTRA_NEWS_REFRESH_HOURS = 6
MAX_NEWS_PER_STOCK = 6
SEC_PUBLISHER = "SEC EDGAR"
REDDIT_PUBLISHER = "Reddit (ApeWisdom/Tradestie)"
APEWISDOM_URL = "https://apewisdom.io/api/v1.0/filter/all-stocks"
APEWISDOM_PAGES = 2
WSB_TOP_RANK = 50
TRADESTIE_URL = "https://tradestie.com/api/v1/apps/reddit"
US_TICKER_RE = re.compile(r"^[A-Z]{1,5}(-[A-Z])?$")

SEC_ITEM_LABELS = {
    "1.01": "Wesentlicher Vertrag", "1.02": "Vertrag beendet", "1.03": "Insolvenz / Gläubigerschutz",
    "1.05": "Cyber-Vorfall", "2.01": "Übernahme / Verkauf abgeschlossen", "2.02": "Quartalszahlen",
    "2.03": "Neue Schulden", "2.04": "Kreditklausel ausgelöst", "2.05": "Restrukturierung",
    "2.06": "Wertminderung", "3.01": "Delisting-Hinweis", "3.02": "Aktienausgabe (Verwässerung)",
    "3.03": "Änderung Aktionärsrechte", "4.01": "Wechsel Wirtschaftsprüfer", "4.02": "Bilanz nicht verlässlich",
    "5.01": "Kontrollwechsel", "5.02": "Wechsel Management / Vorstand", "5.03": "Satzungsänderung",
    "5.07": "Abstimmung Hauptversammlung", "7.01": "Mitteilung (Reg FD)", "8.01": "Sonstige Ereignisse",
}
SEC_WARN_ITEMS = {"1.03", "1.05", "2.04", "2.06", "3.01", "3.02", "4.02"}


def _is_us_ticker(sym: str) -> bool:
    return bool(US_TICKER_RE.match(sym or ""))


def _gnews_edition(sym: str) -> dict | None:
    for suf, ed in GNEWS_EDITIONS.items():
        if sym.endswith(suf):
            return ed
    return None


def _gdelt_country(sym: str) -> str | None:
    for suf, country in GDELT_COUNTRIES.items():
        if sym.endswith(suf):
            return country
    return None


def _parse_iso_ts(val) -> datetime | None:
    try:
        dt = datetime.fromisoformat(str(val).replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except Exception:
        return None


def _name_token(name: str) -> str:
    words = str(name).split()
    return re.sub(r"[^a-z0-9]", "", _ascii_lower(words[0])) if words else ""


def _title_matches(token: str, title: str) -> bool:
    if len(token) < 3:
        return True
    return token in re.sub(r"[^a-z0-9]", "", _ascii_lower(title))


def fetch_finnhub_news(symbols: list[str]) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    if not FINNHUB_KEY:
        warn("FINNHUB_API_KEY fehlt, Finnhub-News übersprungen")
        return out
    today = datetime.now(timezone.utc).date()
    start = (today - timedelta(days=FINNHUB_DAYS)).isoformat()
    t0 = time.time()
    calls = 0
    for sym in symbols[:FINNHUB_MAX_CALLS]:
        if time.time() - t0 > FINNHUB_TIME_BUDGET_S:
            print("Finnhub: Zeitbudget erreicht, Rest im nächsten Lauf")
            break
        params = {"symbol": sym.replace("-", "."), "from": start, "to": today.isoformat(), "token": FINNHUB_KEY}
        data = None
        for attempt in range(2):
            try:
                resp = requests.get("https://finnhub.io/api/v1/company-news", params=params, timeout=15)
                calls += 1
                if resp.status_code == 429:
                    time.sleep(12)
                    continue
                if resp.status_code in (401, 403):
                    warn(f"Finnhub: Zugriff verweigert (HTTP {resp.status_code}), Schlüssel prüfen")
                    return out
                resp.raise_for_status()
                data = resp.json()
                break
            except Exception as e:
                print(f"Finnhub {sym}: {e}")
                break
        time.sleep(1.1)
        if not isinstance(data, list):
            continue
        items = []
        for n in sorted((x for x in data if isinstance(x, dict)), key=lambda x: x.get("datetime") or 0, reverse=True):
            title = str(n.get("headline") or "").strip()
            ts = n.get("datetime")
            if not title or not isinstance(ts, (int, float)) or ts <= 0:
                continue
            items.append({
                "title": title,
                "publisher": str(n.get("source") or "Finnhub").strip(),
                "date": datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d"),
                "url": str(n.get("url") or "").strip(),
            })
            if len(items) >= FINNHUB_PER_STOCK:
                break
        out[sym] = items
    print(f"Finnhub-News: {sum(1 for v in out.values() if v)} von {len(out)} Werten mit Meldungen ({calls} Abrufe)")
    return out


def _load_sec_cik_map() -> dict[str, int]:
    try:
        resp = requests.get("https://www.sec.gov/files/company_tickers.json", headers=SEC_HEADERS, timeout=30)
        resp.raise_for_status()
        raw = resp.json()
        return {str(v.get("ticker", "")).upper(): int(v["cik_str"]) for v in raw.values() if isinstance(v, dict) and v.get("cik_str")}
    except Exception as e:
        warn(f"SEC-Tickerliste nicht ladbar: {e}")
        return {}


def _sec_event_from_filing(cik: int, form: str, date_str: str, items_str: str, acc: str, doc: str) -> dict | None:
    codes = [c.strip() for c in str(items_str or "").split(",") if c.strip()]
    shown = [c for c in codes if c != "9.01"]
    if not shown and codes:
        return None
    labels = [SEC_ITEM_LABELS.get(c, f"Punkt {c}") for c in shown[:3]]
    warn_flag = any(c in SEC_WARN_ITEMS for c in shown)
    title = ("8-K ⚠ " if warn_flag else "8-K: ") + (", ".join(labels) if labels else "Mitteilung")
    if form == "8-K/A":
        title += " (Änderung)"
    url = f"https://www.sec.gov/Archives/edgar/data/{cik}/{str(acc).replace('-', '')}/{doc}" if acc and doc else ""
    return {"title": title, "publisher": SEC_PUBLISHER, "date": date_str, "url": url, "warn": warn_flag}


def fetch_edgar_events(symbols: list[str]) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    cik_map = _load_sec_cik_map()
    if not cik_map:
        return out
    cutoff = (datetime.now(timezone.utc) - timedelta(days=EDGAR_DAYS)).strftime("%Y-%m-%d")
    t0 = time.time()
    for sym in symbols:
        if time.time() - t0 > EDGAR_TIME_BUDGET_S:
            print("EDGAR: Zeitbudget erreicht, Rest im nächsten Lauf")
            break
        cik = cik_map.get(sym.upper())
        if not cik:
            continue
        time.sleep(0.2)
        try:
            resp = requests.get(f"https://data.sec.gov/submissions/CIK{cik:010d}.json", headers=SEC_HEADERS, timeout=20)
            if resp.status_code in (403, 429):
                warn(f"EDGAR: HTTP {resp.status_code}, Abruf gestoppt (SEC_CONTACT gesetzt?)")
                break
            resp.raise_for_status()
            rec = (resp.json().get("filings") or {}).get("recent") or {}
        except Exception as e:
            print(f"EDGAR {sym}: {e}")
            continue
        forms = rec.get("form") or []
        dates = rec.get("filingDate") or []
        items = rec.get("items") or []
        accs = rec.get("accessionNumber") or []
        docs = rec.get("primaryDocument") or []
        events = []
        for i, form in enumerate(forms):
            d = dates[i] if i < len(dates) else ""
            if not d or d < cutoff:
                break
            if form not in ("8-K", "8-K/A"):
                continue
            ev = _sec_event_from_filing(
                cik, form, d,
                items[i] if i < len(items) else "",
                accs[i] if i < len(accs) else "",
                docs[i] if i < len(docs) else "",
            )
            if ev:
                events.append(ev)
            if len(events) >= 2:
                break
        out[sym] = events
    print(f"EDGAR 8-K: {sum(len(v) for v in out.values())} Meldungen bei {sum(1 for v in out.values() if v)} Werten ({len(out)} geprüft)")
    return out


def _gnews_query_url(name: str, ed: dict) -> str:
    q = f'"{name}" {ed["word"]} when:7d'
    return f"https://news.google.com/rss/search?q={quote_plus(q)}&hl={ed['hl']}&gl={ed['gl']}&ceid={ed['ceid']}"


def _parse_gnews_rss(xml_text: str, name: str) -> list[dict]:
    root = ET.fromstring(xml_text)
    token = _name_token(name)
    out = []
    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip()
        link = (it.findtext("link") or "").strip()
        src_el = it.find("source")
        publisher = (src_el.text or "").strip() if src_el is not None and src_el.text else ""
        if publisher and title.endswith(" - " + publisher):
            title = title[: -len(publisher) - 3].strip()
        if not title or not _title_matches(token, title):
            continue
        try:
            dt = parsedate_to_datetime(it.findtext("pubDate") or "")
            date_str = dt.astimezone(timezone.utc).strftime("%Y-%m-%d")
        except Exception:
            date_str = ""
        out.append({"title": title, "publisher": publisher or "Google News", "date": date_str, "url": link})
    out.sort(key=lambda n: n["date"], reverse=True)
    return out[:GNEWS_PER_STOCK]


def fetch_google_news(items: list[tuple[str, str]]) -> dict[str, list[dict]]:
    """Inoffizieller Feed. Drosselung ist normal und wird nur im Log vermerkt, nicht als Datenwarnung."""
    out: dict[str, list[dict]] = {}
    t0 = time.time()
    for sym, name in items[:GNEWS_MAX_CALLS]:
        if time.time() - t0 > GNEWS_TIME_BUDGET_S:
            print("Google News: Zeitbudget erreicht, Rest im nächsten Lauf")
            break
        ed = _gnews_edition(sym)
        core = _clean_company_name(name or "")
        if not ed or not core:
            continue
        try:
            resp = requests.get(_gnews_query_url(core, ed), headers={"User-Agent": HEADERS["User-Agent"]}, timeout=15)
            if resp.status_code in (403, 429, 503):
                print(f"Google News: HTTP {resp.status_code}, weitere Abrufe in diesem Lauf gestoppt")
                break
            resp.raise_for_status()
            out[sym] = _parse_gnews_rss(resp.text, core)
        except Exception as e:
            print(f"Google News {sym}: {e}")
        time.sleep(GNEWS_PAUSE_S)
    print(f"Google News: {sum(1 for v in out.values() if v)} von {len(out)} Werten mit Meldungen")
    return out


def _parse_gdelt_articles(data: dict, name: str) -> list[dict]:
    token = _name_token(name)
    out, seen = [], set()
    for a in data.get("articles") or []:
        if not isinstance(a, dict):
            continue
        title = re.sub(r"\s+", " ", str(a.get("title") or "")).strip()
        url = str(a.get("url") or "").strip()
        if not title or not url or not _title_matches(token, title):
            continue
        key = _norm_title(title)
        if key in seen:
            continue
        seen.add(key)
        raw = str(a.get("seendate") or "")
        date_str = f"{raw[0:4]}-{raw[4:6]}-{raw[6:8]}" if re.match(r"^\d{8}", raw) else ""
        out.append({"title": title, "publisher": str(a.get("domain") or "GDELT").strip(), "date": date_str, "url": url})
        if len(out) >= GDELT_PER_STOCK:
            break
    return out


def fetch_gdelt_news(items: list[tuple[str, str]]) -> dict[str, list[dict]]:
    """GDELT DOC 2.0: kostenlos, ohne Schlüssel. Drosselung wird nur im Log vermerkt."""
    out: dict[str, list[dict]] = {}
    t0 = time.time()
    for sym, name in items[:GDELT_MAX_CALLS]:
        if time.time() - t0 > GDELT_TIME_BUDGET_S:
            print("GDELT: Zeitbudget erreicht, Rest im nächsten Lauf")
            break
        country = _gdelt_country(sym)
        core = _clean_company_name(name or "")
        if not country or not core:
            continue
        params = {
            "query": f'"{core}" sourcecountry:{country}',
            "mode": "artlist", "format": "json", "maxrecords": 15,
            "timespan": "7d", "sort": "datedesc",
        }
        try:
            resp = requests.get(GDELT_URL, params=params, headers={"User-Agent": HEADERS["User-Agent"]}, timeout=25)
            if resp.status_code in (403, 429, 503):
                print(f"GDELT: HTTP {resp.status_code}, weitere Abrufe in diesem Lauf gestoppt")
                break
            resp.raise_for_status()
            body = (resp.text or "").strip()
            if not body:
                out[sym] = []
            elif body.startswith("{"):
                out[sym] = _parse_gdelt_articles(json.loads(body), core)
            else:
                print(f"GDELT: unerwartete Antwort ({body[:60]!r}), vermutlich gedrosselt, Abrufe gestoppt")
                break
        except Exception as e:
            print(f"GDELT {sym}: {e}")
        time.sleep(GDELT_PAUSE_S)
    print(f"GDELT: {sum(1 for v in out.values() if v)} von {len(out)} Werten mit Meldungen")
    return out


def _norm_title(t: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(t).lower())[:60]


def merge_news(base: list[dict], extra: list[dict], edgar: list[dict]) -> list[dict]:
    """8-K zuerst, danach alle übrigen Meldungen nach Datum, ohne Doppelte."""
    cutoff = (datetime.now(timezone.utc) - timedelta(days=EDGAR_DAYS)).strftime("%Y-%m-%d")
    fresh_edgar = list(edgar or [])
    old_edgar = [n for n in (base or []) if n.get("publisher") == SEC_PUBLISHER and str(n.get("date", "")) >= cutoff]
    others = [n for n in (base or []) if n.get("publisher") != SEC_PUBLISHER] + list(extra or [])
    others.sort(key=lambda n: str(n.get("date", "")), reverse=True)
    seen, merged = set(), []
    for n in fresh_edgar + old_edgar + others:
        key = _norm_title(n.get("title", ""))
        if not key or key in seen:
            continue
        seen.add(key)
        merged.append(n)
        if len(merged) >= MAX_NEWS_PER_STOCK:
            break
    return merged


def apply_news_flags(item: dict) -> None:
    today = datetime.now(timezone.utc).date()
    recent = warn_flag = False
    for n in item.get("news") or []:
        if n.get("publisher") != SEC_PUBLISHER:
            continue
        try:
            age = (today - datetime.strptime(str(n.get("date")), "%Y-%m-%d").date()).days
        except Exception:
            continue
        if age <= 3:
            recent = True
            warn_flag = warn_flag or bool(n.get("warn"))
    item["sec8kRecent"] = recent
    item["sec8kWarn"] = recent and warn_flag


# ---------------------------------------------------------------------------
# Reddit / WallStreetBets: ApeWisdom (Erwähnungen) und Tradestie (Stimmung), nur Testsignal
# ---------------------------------------------------------------------------
def _reddit_norm(sym) -> str:
    return str(sym or "").strip().upper().replace(".", "-")


def _to_int(v):
    try:
        return int(float(v))
    except Exception:
        return None


def fetch_apewisdom() -> dict[str, dict]:
    out: dict[str, dict] = {}
    for page in range(1, APEWISDOM_PAGES + 1):
        try:
            url = APEWISDOM_URL if page == 1 else f"{APEWISDOM_URL}/page/{page}"
            resp = requests.get(url, headers={"User-Agent": HEADERS["User-Agent"]}, timeout=20)
            resp.raise_for_status()
            rows = resp.json().get("results") or []
        except Exception as e:
            print(f"ApeWisdom nicht ladbar (Seite {page}): {e}")
            break
        for r in rows:
            if not isinstance(r, dict):
                continue
            sym = _reddit_norm(r.get("ticker"))
            if not sym or sym in out:
                continue
            out[sym] = {
                "rank": _to_int(r.get("rank")),
                "mentions": _to_int(r.get("mentions")),
                "upvotes": _to_int(r.get("upvotes")),
                "rank24h": _to_int(r.get("rank_24h_ago")),
                "mentions24h": _to_int(r.get("mentions_24h_ago")),
            }
        time.sleep(0.5)
    print(f"ApeWisdom: {len(out)} Aktien mit Reddit-Erwähnungen")
    return out


def fetch_tradestie() -> dict[str, dict]:
    out: dict[str, dict] = {}
    try:
        resp = requests.get(TRADESTIE_URL, headers={"User-Agent": HEADERS["User-Agent"]}, timeout=20)
        resp.raise_for_status()
        rows = resp.json()
    except Exception as e:
        print(f"Tradestie nicht ladbar: {e}")
        return out
    if not isinstance(rows, list):
        return out
    for r in rows:
        if not isinstance(r, dict):
            continue
        sym = _reddit_norm(r.get("ticker"))
        if not sym:
            continue
        score = r.get("sentiment_score")
        out[sym] = {
            "comments": r.get("no_of_comments") if isinstance(r.get("no_of_comments"), int) else None,
            "sentiment": str(r.get("sentiment") or ""),
            "score": float(score) if isinstance(score, (int, float)) else None,
        }
    print(f"Tradestie: {len(out)} WSB-Aktien mit Stimmung")
    return out


def apply_reddit_signals(results: list[dict]) -> None:
    """Testsignal ohne Einfluss auf Scores. Setzt wsbTrend und fügt eine Zeile in die News ein."""
    try:
        ape = fetch_apewisdom()
        tra = fetch_tradestie()
    except Exception as e:
        print(f"Reddit-Signale übersprungen: {e}")
        return
    flagged = 0
    for item in results:
        news = [n for n in (item.get("news") or []) if n.get("publisher") != REDDIT_PUBLISHER]
        item["wsbTrend"] = False
        for k in ("wsbRank", "wsbMentions", "wsbSentiment", "wsbScore"):
            item.pop(k, None)
        sym = _reddit_norm(item.get("ticker"))
        a, t = ape.get(sym), tra.get(sym)
        top = bool(a and a.get("rank") is not None and a["rank"] <= WSB_TOP_RANK)
        if not (top or t):
            item["news"] = news
            continue
        parts = []
        if a and a.get("rank") is not None:
            item["wsbRank"] = a["rank"]
            item["wsbMentions"] = a.get("mentions")
            txt = f"Reddit-Rang {a['rank']}"
            if a.get("mentions") is not None:
                txt += f" mit {a['mentions']} Erwähnungen"
                if a.get("mentions24h") is not None:
                    txt += f" (24 h zuvor: {a['mentions24h']})"
            parts.append(txt)
        if t and t.get("sentiment"):
            item["wsbSentiment"] = t["sentiment"]
            item["wsbScore"] = t.get("score")
            txt = f"WSB-Stimmung {t['sentiment'].lower()}"
            if t.get("score") is not None:
                txt += f" ({t['score']:+.2f})"
            if t.get("comments") is not None:
                txt += f", {t['comments']} Kommentare"
            parts.append(txt)
        item["wsbTrend"] = True
        if parts:
            news.insert(0, {
                "title": "WSB-Trend: " + " · ".join(parts),
                "publisher": REDDIT_PUBLISHER,
                "date": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
                "url": "",
            })
        item["news"] = news[:MAX_NEWS_PER_STOCK]
        flagged += 1
    print(f"Reddit-Signal: {flagged} Aktien im Scanner als WSB-Trend markiert")


def enrich_top_candidates(results: list[dict], prev_data: dict | None, prev_fresh: bool) -> None:
    prev_map = {}
    if prev_data and isinstance(prev_data.get("stocks"), list):
        prev_map = {s.get("ticker"): s for s in prev_data["stocks"] if isinstance(s, dict) and s.get("ticker")}

    prioritized = []
    seen = set()
    for r in results:
        if (
            r.get("is_core")
            or r.get("isShortCandidate")
            or r.get("stocktwitsTrending")
            or r.get("newsCatalyst")
            or r.get("anomalyLevel")
            or r.get("buildupLevel") == "Aufgeladen"
            or r.get("rating") == "kaufen"
        ):
            if r["ticker"] not in seen:
                seen.add(r["ticker"])
                prioritized.append(r)
        if len(prioritized) >= MAX_ENRICH_STOCKS:
            break

    if not prioritized:
        return

    to_fetch = []
    for item in prioritized:
        sym = item["ticker"]
        old = prev_map.get(sym)
        is_hot = item.get("stocktwitsTrending") or item.get("newsCatalyst")
        if prev_fresh and (not is_hot) and old and (old.get("news") or old.get("latestUpgrade")):
            continue
        to_fetch.append(sym)

    enriched_map = {}
    if to_fetch:
        print(f"Lade frische News & Analysten-Updates für {len(to_fetch)} Fokus-/Social-/Short-/Kaufen-Werte...")
        with ThreadPoolExecutor(max_workers=ENRICH_WORKERS) as executor:
            futures = {executor.submit(_extract_recent_news_and_upgrade, sym): sym for sym in to_fetch}
            for fut in as_completed(futures):
                sym, news_items, latest_upgrade = fut.result()
                enriched_map[sym] = (news_items, latest_upgrade)

    now_utc = datetime.now(timezone.utc)

    def _stale(old: dict | None, field: str) -> bool:
        ts = _parse_iso_ts((old or {}).get(field))
        return ts is None or (now_utc - ts).total_seconds() > EXTRA_NEWS_REFRESH_HOURS * 3600.0

    def _base_of(sym: str):
        if sym in enriched_map:
            return enriched_map[sym]
        old = prev_map.get(sym) or {}
        return old.get("news") or [], old.get("latestUpgrade")

    us_syms, g_items, d_items = [], [], []
    for item in prioritized:
        sym = item["ticker"]
        hot = item.get("stocktwitsTrending") or item.get("newsCatalyst")
        old = prev_map.get(sym)
        if _is_us_ticker(sym):
            if hot or _stale(old, "extraNewsAt"):
                us_syms.append(sym)
            continue
        name = item.get("name") or ""
        if _gnews_edition(sym) and (hot or _stale(old, "gnewsAt")):
            g_items.append((sym, name))
        if _gdelt_country(sym) and (hot or _stale(old, "gdeltAt")):
            d_items.append((sym, name))

    done = {"extraNewsAt": set(), "gnewsAt": set(), "gdeltAt": set()}
    if us_syms:
        print(f"Zusatz-News (Finnhub, SEC EDGAR) für {len(us_syms)} US-Werte...")
        fh_map = fetch_finnhub_news(us_syms)
        ed_map = fetch_edgar_events(us_syms)
        for sym in us_syms:
            if sym not in fh_map and sym not in ed_map:
                continue
            base_news, upg = _base_of(sym)
            enriched_map[sym] = (merge_news(base_news, fh_map.get(sym) or [], ed_map.get(sym) or []), upg)
            done["extraNewsAt"].add(sym)
    if g_items:
        print(f"Zusatz-News (Google News) für {min(len(g_items), GNEWS_MAX_CALLS)} Werte...")
        g_map = fetch_google_news(g_items)
        for sym, _name in g_items:
            if sym in g_map:
                base_news, upg = _base_of(sym)
                enriched_map[sym] = (merge_news(base_news, g_map[sym], []), upg)
                done["gnewsAt"].add(sym)
    if d_items and GDELT_MAX_CALLS > 0:
        print(f"Zusatz-News (GDELT) für {min(len(d_items), GDELT_MAX_CALLS)} Werte...")
        d_map = fetch_gdelt_news(d_items)
        for sym, _name in d_items:
            if sym in d_map:
                base_news, upg = _base_of(sym)
                enriched_map[sym] = (merge_news(base_news, d_map[sym], []), upg)
                done["gdeltAt"].add(sym)

    for item in results:
        sym = item["ticker"]
        if sym in enriched_map:
            n_list, upg_str = enriched_map[sym]
            item["news"] = n_list
            item["latestUpgrade"] = upg_str
        elif sym in prev_map:
            item["news"] = prev_map[sym].get("news") or []
            item["latestUpgrade"] = prev_map[sym].get("latestUpgrade")
        for field, syms_done in done.items():
            if sym in syms_done:
                item[field] = now_utc.isoformat()
            elif sym in prev_map and prev_map[sym].get(field):
                item[field] = prev_map[sym][field]
        apply_news_flags(item)

        topic = infer_narrative_from_news(item.get("news") or [], item.get("latestUpgrade"), item)
        if not topic and item.get("industry") and item["industry"] != "Sonstige":
            topic = item["industry"]
        item["catalystTopic"] = topic


def fill_isins(results: list[dict], prev_map: dict) -> None:
    lookups = 0
    for item in results:
        old = prev_map.get(item["ticker"]) or {}
        if item.get("isin") in (None, "", "—") and old.get("isin") not in (None, "", "—"):
            item["isin"] = old["isin"]

    for item in results:
        if lookups >= MAX_ISIN_LOOKUPS:
            break
        if item.get("isin") not in (None, "", "—"):
            continue
        if not (item.get("is_core") or item.get("rating") == "kaufen" or item.get("isShortCandidate")):
            continue
        lookups += 1
        try:
            val = yf.Ticker(item["ticker"]).isin
            if isinstance(val, str) and len(val) == 12 and val.isalnum():
                item["isin"] = val.upper()
        except Exception as e:
            print(f"ISIN {item['ticker']}: {e}")
        time.sleep(0.4)
    have = sum(1 for r in results if r.get("isin") not in (None, "", "—"))
    print(f"ISIN vorhanden: {have}/{len(results)} (neue Abfragen: {lookups})")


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
    if r.get("sec8kWarn"):
        out.append("8-K-Warnung")
    elif r.get("sec8kRecent"):
        out.append("8-K-Ereignis")
    if r.get("wsbTrend"):
        out.append("WSB-Trend")
    return out


def _clean_close(df) -> pd.Series:
    try:
        c = df["Close"].dropna()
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


def evaluate_signal_log(entries: list[dict], history_map: dict) -> None:
    today = pd.Timestamp(datetime.now(timezone.utc).strftime("%Y-%m-%d"))
    cache: dict = {}

    def closes(sym):
        if sym not in cache:
            df = history_map.get(sym)
            cache[sym] = _clean_close(df) if df is not None else None
        return cache[sym]

    for e in entries:
        if all(f"r{h}" in e for h in BACKTEST_HORIZONS):
            continue
        c = closes(e.get("ticker"))
        if c is None or c.empty:
            continue
        d0 = pd.Timestamp(e["date"])
        pos = int(c.index.get_indexer([d0])[0])
        if pos < 0:
            continue
        base = float(c.iloc[pos])
        if base <= 0:
            continue
        bc = closes(e.get("bench"))
        b0 = None
        if bc is not None and not bc.empty:
            v = bc.asof(d0)
            b0 = float(v) if pd.notna(v) and float(v) > 0 else None
        for h in BACKTEST_HORIZONS:
            if f"r{h}" in e or pos + h >= len(c):
                continue
            d1 = c.index[pos + h]
            if d1 >= today:
                continue
            ret = (float(c.iloc[pos + h]) / base - 1.0) * 100.0
            e[f"r{h}"] = round(ret, 2)
            if b0 is not None:
                v1 = bc.asof(d1)
                if pd.notna(v1) and float(v1) > 0:
                    e[f"x{h}"] = round(ret - (float(v1) / b0 - 1.0) * 100.0, 2)


def build_backtest(entries: list[dict]) -> dict:
    import statistics
    groups: dict[str, list[dict]] = defaultdict(list)
    for e in entries:
        groups[e["signal"]].append(e)
    signals = {}
    for sig, es in groups.items():
        row = {"n": len(es), "first": min(e["date"] for e in es), "last": max(e["date"] for e in es), "dir": es[0].get("dir", 1)}
        for h in BACKTEST_HORIZONS:
            rets = [e[f"r{h}"] * e.get("dir", 1) for e in es if f"r{h}" in e]
            exs = [e[f"x{h}"] * e.get("dir", 1) for e in es if f"x{h}" in e]
            cell = {"n": len(rets)}
            if rets:
                cell["mean"] = round(sum(rets) / len(rets), 2)
                cell["median"] = round(statistics.median(rets), 2)
                cell["hit"] = round(100.0 * sum(1 for x in rets if x > 0) / len(rets), 1)
            if exs:
                cell["nEx"] = len(exs)
                cell["meanEx"] = round(sum(exs) / len(exs), 2)
                cell["hitEx"] = round(100.0 * sum(1 for x in exs if x > 0) / len(exs), 1)
            row[f"h{h}"] = cell
        signals[sig] = row
    return {
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "since": min((e["date"] for e in entries), default=None),
        "horizons": list(BACKTEST_HORIZONS),
        "entries": len(entries),
        "signals": signals,
    }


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

    latest: dict = {}
    for e in entries:
        k = (e.get("ticker"), e.get("signal"))
        if k not in latest or e["date"] > latest[k]:
            latest[k] = e["date"]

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
            entries.append({"date": ds, "ticker": sym, "signal": sig, "bench": bsym, "dir": -1 if sig == "Short-Kandidat" else 1})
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
    return {"score": sum(valid), "max": len(valid), "tests": t, "fy": end}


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
    have = sum(1 for r in cands if r.get("piotroski"))
    print(f"Piotroski: {have} von {len(cands)} Kandidaten mit F-Score ({done} neu, {fail} Fehler, {max(0, len(todo) - PIO_MAX_NEW)} offen)")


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

    # 5. Insider Buying (via SEC Form 4 / insider purchase headlines if present)
    has_insider_buying = bool(
        re.search(r"\b(insider buying|insider purchase(?:s|d)?|form 4|director buys|ceo buys|cfo buys)\b", combined_text, re.I)
    )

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
    sma50 = float(item.get("sma50") or price)
    sma200 = float(item.get("sma200") or sma50)
    sma50_rising = bool(item.get("sma50Rising", True))
    rs_3m = item.get("rs3m")

    if item.get("isShortCandidate"):
        short_kind = item.get("shortSetup") or "Short-Setup"
        thesis.append(f"{short_kind}: Kurs unter SMA 50/200" + (f" (RS 3M {rs_3m:+.1f}%)" if isinstance(rs_3m, (int, float)) else ""))
        if funda < 55:
            thesis.append(f"Schwächere Fundamentaldaten (Funda {funda}) stützen die Abwärtsseite")
    else:
        if tech >= 80 and price > sma50 and price > sma200 and sma50_rising:
            thesis.append("Starker technischer Trend über steigendem SMA 50/200")
        elif tech >= 65 and price > sma50:
            thesis.append("Intakter Aufwärtstrend über SMA 50")
        elif item.get("status") == "Gesunder Rücksetzer" and price > sma200:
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
    sma50 = float(item.get("sma50") or price)
    sma200 = float(item.get("sma200") or sma50)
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
    if price > sma50:
        trend += 28
    if price > sma200:
        trend += 28
    if sma50 > sma200:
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
    if item.get("newsCatalyst"):
        catalyst += 18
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


def main():
    tickers, signal_meta = build_ticker_universe()
    prev_data = load_previous_data("data.json")
    prev_fresh = is_previous_data_fresh(prev_data, max_age_hours=FUNDAMENTAL_REFRESH_HOURS)
    prev_stocks = prev_data.get("stocks", []) if isinstance(prev_data, dict) else []
    prev_map = {s.get("ticker"): s for s in prev_stocks if isinstance(s, dict) and s.get("ticker")}

    tickers_set = set(tickers)
    sc_cached = smallcap_cache_is_fresh()
    if sc_cached is None:
        sc_candidates = [s for s in fetch_russell2000_list() if s not in tickers_set]
    else:
        sc_candidates = [s for s in sc_cached if s not in tickers_set]
    history_map = download_history_batches(tickers + sc_candidates)

    if sc_cached is None:
        sc_chosen = select_active_smallcaps(sc_candidates, history_map, signal_meta)
        cache = _load_json_file(SMALLCAP_CACHE_FILE)
        cache["chosen"] = sc_chosen
        cache["scan_updated"] = datetime.now(timezone.utc).isoformat()
        _save_json_file(SMALLCAP_CACHE_FILE, cache)
        print(f"Russell 2000: {len(sc_chosen)} aktive Small-Caps aus {len(sc_candidates)} Kandidaten gewählt")
    else:
        sc_chosen = [s for s in sc_candidates if s in history_map]
        print(f"Russell 2000: {len(sc_chosen)} Small-Caps aus Cache (Scan < {SMALLCAP_SCAN_REFRESH_HOURS}h alt)")
    for s in sc_candidates:
        if s not in sc_chosen:
            history_map.pop(s, None)
    smallcap_set = set(sc_chosen)
    tickers = tickers + sc_chosen
    print(f"Gültige Kursreihen geladen: {len(history_map)} / {len(tickers)}")
    if len(history_map) < 100:
        raise SystemExit("Zu wenige Kursreihen geladen – data.json wird NICHT überschrieben.")
    if len(history_map) < 0.6 * len(tickers):
        warn(f"Nur {len(history_map)} von {len(tickers)} Kursreihen geladen")
    if len(tickers) < 400:
        warn(f"Ticker-Universum ungewöhnlich klein: {len(tickers)}")

    eurusd_rate = float(prev_data.get("eur_usd") or 1.08) if isinstance(prev_data, dict) else 1.08
    fx_hist = history_map.get("EURUSD=X")
    if fx_hist is not None and len(fx_hist["Close"]) > 0:
        fx_val = float(fx_hist["Close"].dropna().iloc[-1])
        if fx_val > 0.5:
            eurusd_rate = round(fx_val, 4)
    print(f"EUR/USD Referenzkurs: {eurusd_rate}")
    eurhkd_rate = float(prev_data.get("eur_hkd") or 9.0) if isinstance(prev_data, dict) else 9.0
    hk_hist = history_map.get("EURHKD=X")
    if hk_hist is not None and len(hk_hist["Close"].dropna()) > 0:
        hk_val = float(hk_hist["Close"].dropna().iloc[-1])
        if hk_val > 1:
            eurhkd_rate = round(hk_val, 4)
    print(f"EUR/HKD Referenzkurs: {eurhkd_rate}")

    sp500_hist = history_map.get("^GSPC")
    if sp500_hist is None:
        warn("S&P-500-Referenz fehlt – Marktregime 'Neutral' angenommen")
    bench_rets = {}
    for _suf, (bsym, bname) in BENCHMARKS.items():
        r3 = hist_ret_3m(history_map.get(bsym))
        if r3 is not None:
            bench_rets[bsym] = r3
    mkt = evaluate_market_regime(sp500_hist)
    sp500_3m_ret = mkt["mom3m"]
    print(f"Markt-Ampel (^GSPC): {mkt['regime']} · 3M: {sp500_3m_ret}% · 10T: {mkt.get('ret10d')}% · über SMA20: {mkt.get('aboveSma20')}")

    valid_symbols = [s for s in tickers if s in history_map]

    info_map = {}
    need_live_info = []
    import random
    stale = [s for s in valid_symbols if (prev_map.get(s) or {}).get("sector") == "Sonstige"]
    random.shuffle(stale)
    retry_set = set(stale[:120])
    for sym in valid_symbols:
        old = prev_map.get(sym)
        if prev_fresh and old and old.get("sector") and sym not in retry_set:
            info_map[sym] = _cached_stock_to_info_like(old)
        else:
            need_live_info.append(sym)

    if need_live_info:
        print(f"Lade Fundamentaldaten für {len(need_live_info)} Ticker (Cache aktiv für {len(info_map)})...")
        failed_syms = []
        with ThreadPoolExecutor(max_workers=INFO_WORKERS) as executor:
            futures = {executor.submit(fetch_info_single, sym): sym for sym in need_live_info}
            for idx, future in enumerate(as_completed(futures), 1):
                sym, info = future.result()
                if not info:
                    failed_syms.append(sym)
                    old_stock = prev_map.get(sym)
                    if old_stock:
                        info = _cached_stock_to_info_like(old_stock)
                info_map[sym] = info
                if idx % 100 == 0:
                    print(f"Fundamentaldaten geladen: {idx}/{len(need_live_info)}")

        if failed_syms:
            print(f"Wiederhole {len(failed_syms)} fehlgeschlagene Info-Abrufe langsam...")
            time.sleep(20)
            recovered = 0
            for sym in failed_syms[:150]:
                _, inf = fetch_info_single(sym)
                if inf:
                    info_map[sym] = inf
                    recovered += 1
                time.sleep(1.0)
            print(f"Nachgeladen: {recovered} von {min(len(failed_syms), 150)}")
    else:
        print(f"Alle {len(info_map)} Fundamentaldaten aus Cache (< {FUNDAMENTAL_REFRESH_HOURS}h) übernommen.")

    results = []
    for sym in valid_symbols:
        bsym, bname = bench_for(sym)
        b_ret = bench_rets.get(bsym) if bsym != "^GSPC" else None
        if bsym != "^GSPC" and b_ret is None:
            bname = "S&P 500"
        item = score_stock(
            sym,
            history_map[sym],
            info_map.get(sym, {}),
            sp500_3m_ret,
            mkt["regime"],
            signal_meta.get(sym),
            bench_ret=b_ret,
            bench_name=bname,
        )
        if item is not None:
            results.append(item)

    mark_dynamic_focus_list(results, mkt["regime"], max_focus=20, max_trend_continuation=8)
    apply_previous_scan_diff(results, prev_stocks)
    enrich_top_candidates(results, prev_data, prev_fresh)
    apply_reddit_signals(results)
    try:
        apply_piotroski(results)
    except Exception as e:
        print(f"Piotroski übersprungen: {e!r}")
    fill_isins(results, prev_map)
    for r in results:
        r["smallcap"] = r["ticker"] in smallcap_set
        ev_data = detect_catalyst_events(r)
        r["catalyst_events"] = ev_data["events"]
        r["catalyst_event_labels"] = ev_data["labels"]
        r["catalyst_event_score"] = ev_data["event_score"]
        bd, bd_reasons = compute_score_breakdown(r)
        r["score_breakdown"] = bd
        r["score_reasons"] = bd_reasons
        r["conviction_score"] = compute_conviction_score(r, bd)
        r["investment_thesis"] = build_investment_thesis(r)
    breadth = compute_breadth(results)
    print(f"Marktbreite: {breadth['above50']} % über SMA50, {breadth['above200']} % über SMA200")
    sector_radar = build_sector_radar(results, top_n=8)
    results.sort(
        key=lambda x: (x["is_core"], x.get("conviction_score", 0), x["total_score"]),
        reverse=True,
    )

    payload = {
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "benchmark_mom3m": sp500_3m_ret,
        "market_regime": mkt["regime"],
        "eur_usd": eurusd_rate,
        "eur_hkd": eurhkd_rate,
        "sector_radar": sector_radar,
        "anomalies": build_anomaly_list(results),
        "buildups": build_buildup_list(results),
        "count": len(results),
        "benchmarks": {"^GSPC": sp500_3m_ret, **bench_rets},
        "breadth": breadth,
        "warnings": list(WARNINGS),
        "stocks": results,
    }

    tmp_path = "data.json.tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp_path, "data.json")
    save_score_snapshot(results, mkt["regime"])
    try:
        update_signal_log(results, history_map)
    except Exception as e:
        print(f"Rückblick-Log nicht aktualisiert: {e!r}")
    try:
        alerts = build_alerts(results, prev_data, mkt["regime"], breadth)
        with open(ALERTS_FILE, "w", encoding="utf-8") as f:
            json.dump({"generated": datetime.now(timezone.utc).isoformat(), "alerts": alerts}, f, ensure_ascii=False, indent=1)
        print(f"Alerts erzeugt: {len(alerts)}")
    except Exception as e:
        print(f"Alerts nicht erzeugt: {e!r}")

    short_cnt = sum(1 for r in results if r.get("isShortCandidate"))
    print(
        f"Anomalien: {sum(1 for r in results if r.get('anomalyLevel'))} "
        f"(Alarm: {sum(1 for r in results if r.get('anomalyLevel') == 'Alarm')}) · "
        f"Aufgeladen: {sum(1 for r in results if r.get('buildupLevel') == 'Aufgeladen')} · "
        f"Aufbau: {sum(1 for r in results if r.get('buildupLevel') == 'Aufbau')}"
    )
    print(f"Fertig! {len(results)} Aktien ({short_cnt} Short-Kandidaten) in data.json gespeichert.")


if __name__ == "__main__":
    main()
