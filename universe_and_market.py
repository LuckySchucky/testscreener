import json
import math
import os
import random
import re
import time
import unicodedata
import xml.etree.ElementTree as ET
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from io import StringIO
from urllib.parse import quote_plus, urlparse

import numpy as np
import pandas as pd
import requests
import yfinance as yf

from news_and_events import (
    _ascii_lower,
    _clean_company_name,
    _extract_recent_news_and_upgrade,
    infer_narrative_from_news,
)

NAME_OVERRIDES = {
    "005930.KS": "Samsung Electronics",
    "ENR.DE": "Siemens Energy AG",
    "ANT": "Anthropic, PBC",
}
MAX_TICKERS = 1200
# P2: SMA only when the window is complete. Never substitute price or SMA50.
SMA50_MIN_BARS = 50
SMA200_MIN_BARS = 200
# Daily history download. period="3y" is a 3-year high, not an all-time high.
HISTORY_DOWNLOAD_PERIOD = "3y"
# auto_adjust=True: Yahoo OHLC already includes split and dividend adjustment.
HISTORY_AUTO_ADJUST = True
# Same floors as send_telegram.MIN_AVG_VOL / MIN_TURNOVER.
LIQUIDITY_MIN_AVG_VOL = 500_000
LIQUIDITY_MIN_TURNOVER = 2_000_000.0
MOMENTUM_RET20D = 15.0
MOMENTUM_RET5D = 8.0
RECOVERY_MIN_RET10D = 3.0
FAST_REGIME_TICKERS = ("QQQ", "SMH", "XLK", "IWM")
FAST_BREADTH_JUMP_PTS = 8.0      # Breite ueber SMA20 steigt in 5 Tagen um >= 8 Prozentpunkte
FAST_TECH_LEAD_MIN = 2           # mind. 2 Tech-ETFs ueber SMA20 mit positiver 5T-Rendite
INTRADAY_MAX_CANDIDATES = 60
INTRADAY_GAP_MIN_PCT = 3.0
RUNNER_ATR_MULT_3D = 5.0  # entschärft nach Backtest 19.12.: Median negativ        # 3T-Rendite >= 4x ATR% (normiert statt fest %)
RUNNER_ATR_MULT_5D = 7.5
RUNNER_MAX_PER_DAY = 5
NEWHIGH_MIN_VOL_RATIO = 2.0  # entschärft nach Backtest 19.12.
NEWHIGH_MAX_PER_DAY = 5
RS_LEADER_DECILE = 0.90
RS_LEADER_MAX_PER_DAY = 5
SECTOR_INFLOW_MIN_TURNOVER_RATIO = 1.30
SECTOR_INFLOW_MIN_ADVANCERS_PCT = 65.0
EXTENDED_MIN_DIST_ZONE_PCT = 8.0
PULLBACK_MAX_PER_DAY = 5
PULLBACK_MAX_ZONE_WIDTH_PCT = 15.0  # breitere Zonen sind keine Zone, sondern ein Abgrund
PULLBACK_ZONE_TOLERANCE_PCT = 2.0
SR_MIN_TOUCHES = 2
SR_TOUCH_GAP_BARS = 5
SR_MAX_WIDTH_ATR_MULT = 2.0
SR_NEAR_MA_ATR_MULT = 0.5
RETEST_BAND_ATR_MULT = 0.5
SWING_STRUCT_BUFFER_ATR = 0.25
SESSION_TZ_US = "America/New_York"
SESSION_TZ_EU = "Europe/Berlin"
INTRADAY_CONFIRM_MAX = 10
HISTORY_MIN_BARS_DAILY = 20       # darunter keine belastbare Tagesauswertung
HISTORY_FULL_BARS_DAILY = 65      # darunter Kurz-Historie: sichtbar, aber kein Kaufsignal
HISTORY_MIN_BARS_1H = 8
HISTORY_MIN_BARS_15M = 10
SHORT_HISTORY_TECH_CAP = 49
ALERTS_TOTAL_MAX = 30
ALERT_CATEGORY_CAPS = {
    "regime": 1, "focus": 5, "zone": 5, "earn": 5, "short": 5,
    "anomaly": 8, "breakout": 5, "charged": 5, "runner": 5,
    "newhigh": 5, "rsleader": 5, "sectorflow": 2, "pullback": 5,
    "hurdle": 5, "decision": 5, "theme": 3,
}
ANOMALY_SPIKE_VOLUME_RATIO = 1.8
ANOMALY_TOP_N = 12
# Alerts are a capped subset of the anomaly list (list shows ANOMALY_TOP_N,
# at most ANOMALY_ALERT_MAX become alerts; category cap is also 8).
ANOMALY_ALERT_MAX = 8
ANOMALY_RET2_STRONG_PCT = 8.0
ANOMALY_RET2_MIN_PCT = 4.0
BUILDUP_RET10_CHARGED_MAX_PCT = 25.0
FAILED_RECLAIM_LOOKBACK_BARS = 10
# P1: volume of a running daily candle is scaled by elapsed cash-session time.
VOLUME_SESSION_MIN_PROGRESS = 0.05
PULLBACK_HALTEN_MIN_DIST_ZONE_PCT = EXTENDED_MIN_DIST_ZONE_PCT
# P2: dataQuality is field completeness. Stale last bars reduce it and are named.
DATA_QUALITY_STALE_CALENDAR_DAYS = 5
DATA_QUALITY_STALE_PENALTY = 20
COVERAGE_STALE_AFTER_DAYS = DATA_QUALITY_STALE_CALENDAR_DAYS
STRONG_TREND_MIN_ATR_ABOVE_SMA = 0.5
HURDLE_MAX_DIST_PCT = 6.0
HURDLE_MIN_TOUCHES = 2
HURDLE_MAX_PER_DAY = 5
TARGET_LADDER_MAX = 4
CONFLUENCE_NEAR_ATR_MULT = 0.75
GAP_MIN_PCT = 3.0
GAP_LOOKBACK_DAYS = 120
WEEKLY_ZONE_LOOKBACK_WEEKS = 52
REGIME_LIGHT_TICKERS = {"US": "^GSPC", "NASDAQ": "^NDX", "DE": "^GDAXI"}
TECH_FAST_WEIGHT = 0.20          # schnelle Komponenten ersetzen 20% des Tech-Scores
BATCH_SIZE = 125
INFO_WORKERS = 4
ENRICH_WORKERS = 5
MAX_ENRICH_STOCKS = 110
FUNDAMENTAL_REFRESH_HOURS = 24
MAX_DISCOVERED_TICKERS = 95
YAHOO_MOVERS_COUNT = 100  # je Screener (day_gainers, most_actives), vorher 25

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
    "IWM", "DIA", "VOO", "VTI", "XBI", "REMX", "LIT", "XLF", "XLE", "XLK", "XLV", "XLI",
    "XLP", "XLY", "XLB", "XLU", "XLRE", "ARKK", "SQQQ", "TQQQ", "UVXY", "VXX",
    "MACRO"
}

KNOWN_SUFFIXES = (".DE", ".PA", ".AS", ".KS", ".L", ".SW", ".TO", ".HK", ".MI", ".MC", ".ST")

WARNINGS: list[str] = []
# Source endpoints must stay https. Article links are filtered in modal.js.
SOURCE_URL_FINNHUB = "https://finnhub.io/api/v1/company-news"
SOURCE_URL_GOOGLE_NEWS = "https://news.google.com/rss/search"
SOURCE_URL_GDELT = "https://api.gdeltproject.org/api/v2/doc/doc"
SOURCE_URL_YAHOO_QUOTE = "https://finance.yahoo.com/quote/"
SOURCE_URL_TELEGRAM = "https://api.telegram.org"
SOURCE_HTTPS_HOSTS = (
    "finnhub.io", "news.google.com", "api.gdeltproject.org",
    "finance.yahoo.com", "api.telegram.org",
)


def require_https_source_url(url: str) -> str:
    parsed = urlparse(str(url or ""))
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or not host:
        raise ValueError("Quellen-URL muss https sein")
    if not any(host == allowed or host.endswith("." + allowed) for allowed in SOURCE_HTTPS_HOSTS):
        raise ValueError("Quellen-Host nicht freigegeben")
    return url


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
    blocked = False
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
        elif resp.status_code in (403, 429):
            blocked = True
            print(f"Stocktwits-Trending übersprungen (HTTP {resp.status_code})")
        else:
            warn(f"Stocktwits-Trending HTTP {resp.status_code}")
    except Exception as e:
        warn(f"Stocktwits-Trending nicht ladbar: {e}")

    if not trending and not blocked:
        warn("Stocktwits-Trending leer")
    print(f"Stocktwits Trending geladen: {len(trending)} Symbole")
    return trending


def fetch_yahoo_movers() -> list[str]:
    # Liste statt Set: Yahoo-Rangfolge bleibt erhalten, Tagesgewinner zuerst.
    movers: list[str] = []
    seen: set[str] = set()
    screen_fn = getattr(yf, "screen", None)
    if screen_fn is None:
        return movers

    for scr_name in ("day_gainers", "most_actives"):
        try:
            res = screen_fn(scr_name, count=YAHOO_MOVERS_COUNT)
            quotes = res.get("quotes") if isinstance(res, dict) else []
            for q in quotes or []:
                sym = _extract_ticker_from_quote(q)
                if sym and sym not in seen:
                    seen.add(sym)
                    movers.append(sym)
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
    yh_movers = [x for x in dict.fromkeys(map(sanitize_symbol, yh_movers)) if x]
    news_hits = {s for s in map(sanitize_symbol, news_hits) if s}

    # Mover vor Stocktwits: echte Kursbewegung schlaegt Hype (ANT-Fall 19.12.2026,
    # +80 % nach Ausbruch, war in keinem Index und nicht unter Top-25-Gewinnern).
    combined_priority = list(yh_movers) + list(news_hits) + list(st_trending.keys())
    new_symbols: set[str] = set()
    for sym in combined_priority:
        if sym not in existing_set and sym not in new_symbols:
            if len(new_symbols) >= max_new:
                break
            new_symbols.add(sym)

    signal_meta: dict[str, dict] = {}
    all_signal_syms = set(st_trending.keys()) | set(yh_movers) | news_hits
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
    kept = [s for _, s in scored[:MAX_SMALLCAP_KEEP]]
    if len(scored) > MAX_SMALLCAP_KEEP:
        warn(
            f"Small-Cap-Kandidaten-Cap {MAX_SMALLCAP_KEEP}: {len(scored)} aktiv, "
            f"{len(scored) - MAX_SMALLCAP_KEEP} nicht übernommen"
        )
    return kept


def compute_breadth(results: list[dict]) -> dict:
    n = len(results)
    if not n:
        return {"n": 0, "above50": None, "above200": None}
    a50 = sum(1 for r in results if r.get("price") and r.get("sma50") and r["price"] > r["sma50"])
    a200 = sum(1 for r in results if r.get("price") and r.get("sma200") and r["price"] > r["sma200"])
    def _above_sma20(r, back=0):
        h = r.get("history") or []
        if len(h) < 20 + back:
            return None
        window = h[len(h) - 20 - back: len(h) - back] if back else h[-20:]
        return h[-1 - back] > sum(window) / len(window)
    cur = [v for v in (_above_sma20(r) for r in results) if v is not None]
    prev = [v for v in (_above_sma20(r, 5) for r in results) if v is not None]
    above20 = round(100.0 * sum(cur) / len(cur), 1) if cur else None
    above20_5d = round(100.0 * sum(prev) / len(prev), 1) if prev else None
    return {"n": n, "above50": round(100.0 * a50 / n, 1), "above200": round(100.0 * a200 / n, 1),
            "above20": above20, "above20_5d_ago": above20_5d,
            "breadth_change_5d": round(above20 - above20_5d, 1) if above20 is not None and above20_5d is not None else None}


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
            from decision_engine import trade_action
            action = trade_action(r)
            box = r.get("decisionBox") if isinstance(r.get("decisionBox"), dict) else None
            if not box:
                text = (
                    f"{action.get('label')}: Neu in Fokus: {r['name']} ({r['ticker']}) "
                    f"{r['price']} {r['currency']} · Legacy, kein Plan"
                )
            else:
                lo, hi = box.get("entryZoneLow"), box.get("entryZoneHigh")
                zone = f"{lo} – {hi}" if lo is not None and hi is not None else "keine Einstiegszone"
                crv = box.get("crvTarget1")
                crv_txt = f"CRV1 {crv}" if crv is not None else "CRV1 fehlt"
                text = (
                    f"{action.get('label')}: Neu in Fokus: {r['name']} ({r['ticker']}) "
                    f"{r['price']} {r['currency']} · Score {r['total_score']} · Zone {zone} · {crv_txt}"
                )
            alerts.append({
                "key": f"focus|{r['ticker']}|{today}", "prio": 3,
                "text": text,
            })

    watch = _load_watchlist()
    if watch:
        for r in results:
            if r["ticker"] not in watch:
                continue
            dist = r.get("distBuyZone1Pct")
            if r.get("rating") == "kaufen" and isinstance(dist, (int, float)) and -8.0 <= dist <= 1.0:
                from decision_engine import trade_action
                action = trade_action(r)
                box = r.get("decisionBox") if isinstance(r.get("decisionBox"), dict) else None
                if not box:
                    plan = "Legacy, kein Plan"
                else:
                    plan = f"Zone {box.get('entryZoneLow')} – {box.get('entryZoneHigh')} · Stopp {box.get('stop')}"
                alerts.append({
                    "key": f"zone|{r['ticker']}|{today}", "prio": 4,
                    "text": f"{action.get('label')}: Watchlist in Kaufzone: {r['name']} ({r['ticker']}) {r['price']} {r['currency']} · {plan}",
                })
            d = r.get("daysToEarnings")
            if isinstance(d, int) and 0 <= d <= 3:
                alerts.append({
                    "key": f"earn|{r['ticker']}|{r.get('earningsDate')}", "prio": 4,
                    "text": f"Earnings in {d} Tag(en): {r['name']} ({r['ticker']})",
                })
            if r.get("isShortCandidate"):
                from decision_engine import trade_action
                action = trade_action(r)
                box = r.get("decisionBox") if isinstance(r.get("decisionBox"), dict) else None
                if not box or str(box.get("direction") or "") != "short":
                    plan = "Legacy, kein Plan" if not box else "kein Short-Plan in der Entscheidungsbox"
                else:
                    plan = f"Zone {box.get('entryZoneLow')} – {box.get('entryZoneHigh')} · Stopp {box.get('stop')}"
                alerts.append({
                    "key": f"short|{r['ticker']}|{today}", "prio": 2,
                    "text": f"{action.get('label')}: Short-Kandidat (Watchlist): {r['name']} ({r['ticker']}) {r.get('shortSetup') or ''} · {plan}",
                })

    anomalies = [r for r in results if r.get("anomalyLevel") in ("Alarm", "Früh")]
    anomalies.sort(key=lambda r: (r["anomalyLevel"] != "Alarm", -r.get("anomalyScore", 0)))
    for r in anomalies[:ANOMALY_ALERT_MAX]:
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

    # --- Läufer-Alarme (neu, bestehende Alarme unverändert) ---
    week = datetime.now(timezone.utc).strftime("%Y-W%V")
    def _hist(r):
        return r.get("history") or []
    def _ret(r, n):
        h = _hist(r)
        return (h[-1] / h[-n - 1] - 1.0) * 100.0 if len(h) > n and h[-n - 1] else None
    def _sma20(r):
        h = _hist(r)
        return sum(h[-20:]) / 20.0 if len(h) >= 20 else None

    # a) Mehrtages-Läufer, ATR-normiert
    runners = []
    for r in results:
        atr_pct = r.get("atrPct") or 0
        r3, r5 = _ret(r, 3), _ret(r, 5)
        sma20 = _sma20(r)
        close_pos = r.get("intradayClosePos")
        upper_third = (close_pos is not None and close_pos >= 0.66) or bool(r.get("strongClose"))
        if (atr_pct > 0 and r3 is not None and r5 is not None and sma20
                and r3 >= RUNNER_ATR_MULT_3D * atr_pct
                and r5 >= RUNNER_ATR_MULT_5D * atr_pct
                and r["price"] > sma20 and upper_third):
            runners.append((r5 / atr_pct, r, r3, r5))
    runners.sort(key=lambda x: -x[0])
    for score, r, r3, r5 in runners[:RUNNER_MAX_PER_DAY]:
        alerts.append({
            "key": f"runner|{r['ticker']}|{week}", "prio": 4,
            "text": f"Mehrtages-Läufer (Beobachtung, kein Kaufsignal): {r['name']} ({r['ticker']}) {r['price']} {r['currency']} · 3T {r3:+.0f} % · 5T {r5:+.0f} % ({score:.1f}x ATR) · RSI {r.get('rsi')}",
        })

    # b) Neues 52W-Hoch mit Volumenbestätigung
    newhighs = [r for r in results
                if (r.get("distHighPct") or -99) >= -0.5
                and (r.get("volRatio") or 0) >= NEWHIGH_MIN_VOL_RATIO]
    newhighs.sort(key=lambda r: -(r.get("volRatio") or 0))
    for r in newhighs[:NEWHIGH_MAX_PER_DAY]:
        alerts.append({
            "key": f"newhigh|{r['ticker']}|{week}", "prio": 4,
            "text": f"Neues 52W-Hoch (Beobachtung, kein Kaufsignal): {r['name']} ({r['ticker']}) {r['price']} {r['currency']} · Volumen {r.get('volRatio')}x · Tech {r.get('tech_score')}",
        })

    # c) RS-Führer: oberstes Dezil + Verbesserung 5 Tage (RS-Proxy: ret5 - Markt)
    rs_vals = sorted(r["rs3m"] for r in results if isinstance(r.get("rs3m"), (int, float)))
    if len(rs_vals) >= 50:
        cutoff = rs_vals[int(len(rs_vals) * RS_LEADER_DECILE)]
        leaders = [r for r in results
                   if (r.get("rs3m") or -999) >= cutoff and (_ret(r, 5) or 0) > 0
                   and r.get("rating") == "kaufen"]
        leaders.sort(key=lambda r: -(r.get("rs3m") or 0))
        for r in leaders[:RS_LEADER_MAX_PER_DAY]:
            alerts.append({
                "key": f"rsleader|{r['ticker']}|{week}", "prio": 4,
                "text": f"RS-Führer (Beobachtung, kein Kaufsignal): {r['name']} ({r['ticker']}) {r['price']} {r['currency']} · RS 3M {r.get('rs3m'):+.0f} % · 5T {_ret(r, 5):+.0f} %",
            })

    # d) Sektorzufluss Tech/Halbleiter/KI
    sector_groups = {
        "Halbleiter": ("semiconductor",),
        "Tech/KI": ("software", "information technology", "internet", "computer"),
    }
    for label, keys in sector_groups.items():
        items = [r for r in results
                 if any(k in str(r.get("industry") or "").lower() or k in str(r.get("sector") or "").lower()
                        for k in keys)]
        if len(items) < 10:
            continue
        turnover = sum((r.get("price") or 0) * (r.get("avgVolume") or 0) * (r.get("volRatio") or 1) for r in items)
        base = sum((r.get("price") or 0) * (r.get("avgVolume") or 0) for r in items)
        ratio = turnover / base if base else 0
        adv = 100.0 * sum(1 for r in items if (_ret(r, 5) or 0) > 0) / len(items)
        if ratio >= SECTOR_INFLOW_MIN_TURNOVER_RATIO and adv >= SECTOR_INFLOW_MIN_ADVANCERS_PCT:
            alerts.append({
                "key": f"sectorflow|{label}|{today}", "prio": 4,
                "text": f"Sektorzufluss {label}: Umsatz {ratio:.2f}x Ø20T · {adv:.0f} % steigend (5T) · {len(items)} Werte",
            })

    # e) Extended: Rücksetzer-Zone erreicht, max. PULLBACK_MAX_PER_DAY,
    # staerkste Conviction zuerst. Ohne Limit fluteten 38 Treffer alle
    # 30 Alert-Plaetze (Live-Lauf 19.12.2026).
    # P0: Ruecksetzer-Alert nur aus der DecisionBox, "erreicht" nur in der
    # Zone (low <= Kurs <= high), Stopp = decisionBox.stop, kein Legacy-Stopp.
    pullback_hits = []
    for r in results:
        box = r.get("decisionBox") or {}
        lo, hi = box.get("entryZoneLow"), box.get("entryZoneHigh")
        if (r.get("extended") and lo and hi and lo < hi and lo <= r["price"] <= hi
                and box.get("stop") is not None):
            if (hi / lo - 1.0) * 100.0 <= PULLBACK_MAX_ZONE_WIDTH_PCT:
                pullback_hits.append(r)
    pullback_hits.sort(key=lambda r: -(r.get("conviction_score") or 0))
    for r in pullback_hits[:PULLBACK_MAX_PER_DAY]:
        box = r.get("decisionBox") or {}
        lo, hi = box.get("entryZoneLow"), box.get("entryZoneHigh")
        from decision_engine import trade_action
        action = trade_action(r)
        alerts.append({
            "key": f"pullback|{r['ticker']}|{week}", "prio": 5,
            "text": f"{action.get('label')}: Rücksetzer-Zone erreicht: {r['name']} ({r['ticker']}) {r['price']} {r['currency']} · Zone {lo} – {hi} · Stopp {box.get('stop')}",
        })

    # P0: Huerden-Alert nur aus decisionBox/nearBreakoutZone (eine Engine).
    # Ziel1 muss ueber dem Trigger liegen, sonst kein Alert mit Ziel unter Trigger.
    hurdles = []
    for r in results:
        box = r.get("decisionBox") or {}
        zone = r.get("nearBreakoutZone") or {}
        if (r.get("setupState") in ("vor_huerde", "basis_aufbau", "box_ausbruch_watch")
                and zone.get("low") is not None and zone.get("high") is not None
                and not r.get("shortHistory")):
            hurdles.append(r)
    hurdles.sort(key=lambda r: (-(r.get("conviction_score") or 0),
                                ((r.get("nearBreakoutZone") or {}).get("low") or 1e18)))
    for r in hurdles[:HURDLE_MAX_PER_DAY]:
        box = r.get("decisionBox") or {}
        zone = r.get("nearBreakoutZone") or {}
        trigger = zone.get("high")
        targets = [x for x in (box.get("targets") or []) if not x.get("isContextOnly")]
        target = targets[0]["price"] if targets else None
        if target is not None and trigger is not None and target <= trigger:
            continue  # Ziel1 unter Trigger waere widerspruechlich
        dist = round((zone["low"] / r["price"] - 1.0) * 100.0, 1) if r.get("price") else None
        from decision_engine import trade_action
        action = trade_action(r)
        alerts.append({
            "key": f"hurdle|{r['ticker']}|{week}", "prio": 4,
            "text": f"{action.get('label')}: Vor Hürde (Beobachtung): {r['name']} ({r['ticker']}) {r['price']} {r['currency']} · Hürde {zone.get('low')} – {zone.get('high')} ({dist} %, {zone.get('touches')} Berührungen) · Trigger Tagesschluss > {trigger} · Invalidierung < {zone.get('low')} · Ziel1 {target} · CRV1 {box.get('crvTarget1')}",
        })

    decision_alerts = []
    from decision_engine import trade_action
    for r in results:
        box = r.get("decisionBox") or {}
        state = r.get("setupState")
        action = trade_action(r)
        if box.get("actionable") or state in ("vor_huerde", "basis_aufbau", "extended", "ausbruch_bestaetigt", "pullback_aktiv"):
            targets = box.get("targets") or []
            target1 = targets[0]["price"] if targets else None
            decision_alerts.append({
                "key": f"decision|{r['ticker']}|{state}|{week}",
                "prio": 5 if action.get("green") else 4,
                "text": (
                    f"{action.get('label')}: {r['name']} ({r['ticker']}) {r['price']} {r['currency']} · "
                    f"{box.get('decision')} · "
                    f"Bestätigung: {box.get('confirmation')} · Trigger: {box.get('trigger')} · "
                    f"Invalidierung {box.get('invalidation')} · Stopp {box.get('stop')} "
                    f"({box.get('stopDistAtr')} ATR) · Ziel1 {target1} · CRV1 {box.get('crvTarget1')}"
                ),
            })
    decision_alerts.sort(key=lambda a: -a["prio"])
    alerts.extend(decision_alerts[:ALERT_CATEGORY_CAPS["decision"]])

    alerts.sort(key=lambda a: -a["prio"])
    capped, counts = [], {}
    for alert in alerts:
        category = str(alert.get("key") or "").split("|", 1)[0]
        cap = ALERT_CATEGORY_CAPS.get(category, 5)
        if counts.get(category, 0) >= cap:
            continue
        counts[category] = counts.get(category, 0) + 1
        text = str(alert.get("text") or "")
        if not text.startswith(("Handeln:", "Warten:", "Kein Trade:", "Legacy, kein Plan:")):
            parts = str(alert.get("key") or "").split("|")
            ticker = parts[1] if len(parts) >= 3 else None
            stock = next((r for r in results if r.get("ticker") == ticker), None) if ticker else None
            if stock is not None:
                from decision_engine import trade_action
                label = trade_action(stock).get("label") or "Warten"
            else:
                label = "Warten"
            alert = dict(alert)
            alert["text"] = f"{label}: {text}"
        capped.append(alert)
        if len(capped) >= ALERTS_TOTAL_MAX:
            break
    return capped


def load_extra_tickers(path: str = "extra_tickers.txt") -> list[str]:
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = f.read().splitlines()
    except FileNotFoundError:
        return []
    out = []
    for line in raw:
        # Kommentar zuerst abtrennen, erst danach Kommas als Trenner behandeln.
        # Sonst werden Kommentar-Fragmente nach Kommas als Ticker gelesen.
        for part in line.split("#")[0].replace(",", " ").split():
            sym = part.strip().upper()
            if sym and re.fullmatch(r"[A-Z0-9.^=_-]{1,15}", sym):
                out.append(sym)
    return list(dict.fromkeys(out))


def load_theme_tickers(path: str = "themes.json") -> list[str]:
    from decision_engine import THEME_ETF_SYMBOLS, THEME_REMOVED_SYMBOLS, load_theme_definitions
    blocked = set(THEME_ETF_SYMBOLS) | set(THEME_REMOVED_SYMBOLS) | set(NON_EQUITY_SYMBOLS)
    out = []
    for theme in load_theme_definitions(path):
        for sym in theme.get("tickers", []):
            sym = str(sym).strip().upper()
            if sym and sym not in blocked:
                out.append(sym)
    return list(dict.fromkeys(out))


COVERAGE_REASON_NOT_IN_UNIVERSE = "nicht im Universum"
COVERAGE_REASON_CAP_SORTED = "durch Kandidaten-Cap aussortiert"
COVERAGE_REASON_NO_HISTORY = "keine oder zu kurze Kurshistorie (Symbol nicht auflösbar oder unter Mindestlänge)"
COVERAGE_REASON_NOT_SCORED = "nicht bewertet (Score-/Filter-Blocker)"
COVERAGE_REASON_NO_FUNDAMENTALS = "keine Fundamentaldaten"
COVERAGE_REASON_STALE = "veraltete Daten"
COVERAGE_REASON_PRESENT = "vorhanden"


def build_per_ticker_coverage(requested, history_tickers, results,
                              smallcap_candidates=None, smallcap_chosen=None,
                              extra_tickers=None, theme_tickers=None,
                              stale_after_days: int = COVERAGE_STALE_AFTER_DAYS, today=None) -> dict:
    """Per-ticker coverage diagnosis (additive, no schema break).

    Every known ticker gets one entry with a concrete reason instead of
    silently disappearing. ``today`` is a date for the stale check so tests
    stay deterministic.
    """
    from datetime import date as _date

    requested_set = {str(t).upper() for t in (requested or [])}
    history_set = {str(t).upper() for t in (history_tickers or [])}
    cap_candidates = {str(t).upper() for t in (smallcap_candidates or [])}
    cap_chosen = {str(t).upper() for t in (smallcap_chosen or [])}
    by_ticker = {}
    for item in results or []:
        if isinstance(item, dict) and item.get("ticker"):
            by_ticker[str(item["ticker"]).upper()] = item
    universe = list(dict.fromkeys(
        [str(t).upper() for t in (requested or [])]
        + [str(t).upper() for t in (extra_tickers or [])]
        + [str(t).upper() for t in (theme_tickers or [])]
        + [str(t).upper() for t in (smallcap_candidates or [])]
    ))
    reference = today or _date.today()
    per_ticker = {}
    for ticker in universe:
        item = by_ticker.get(ticker)
        if item is not None:
            last_bar = str(item.get("lastBarDate") or "")[:10]
            stale = False
            if last_bar:
                try:
                    stale = (reference - _date.fromisoformat(last_bar)).days > stale_after_days
                except Exception:
                    stale = False
            blockers = item.get("setupBlockers") or []
            present_reason = None
            if stale:
                present_reason = COVERAGE_REASON_STALE
            elif item.get("shortHistory"):
                present_reason = "kurze Historie"
            if item.get("alerted"):
                alert_reason = None
            elif stale:
                alert_reason = COVERAGE_REASON_STALE
            elif blockers:
                alert_reason = f"Setup-Blocker: {blockers[0]}"
            else:
                alert_reason = item.get("alertBlockReason") or "kein Alert (Cap oder kein alertfähiger Zustand)"
            per_ticker[ticker] = {
                "status": COVERAGE_REASON_PRESENT,
                "reason": present_reason,
                "alerted": bool(item.get("alerted")),
                "alertReason": alert_reason,
                "setupState": item.get("setupState"),
                "historyBars": item.get("historyBars"),
                "lastBarDate": item.get("lastBarDate"),
                "fundamentalAvailable": bool(item.get("fundamentalAvailable")),
                "missingFundamentals": item.get("missingFundamentals") or [],
            }
        elif ticker not in requested_set and ticker not in cap_candidates:
            per_ticker[ticker] = {"status": "fehlend", "reason": COVERAGE_REASON_NOT_IN_UNIVERSE,
                                  "alerted": False, "alertReason": COVERAGE_REASON_NOT_IN_UNIVERSE}
        elif ticker in cap_candidates and ticker not in cap_chosen and ticker not in history_set:
            per_ticker[ticker] = {"status": "fehlend", "reason": COVERAGE_REASON_CAP_SORTED,
                                  "alerted": False, "alertReason": COVERAGE_REASON_CAP_SORTED}
        elif ticker not in history_set:
            per_ticker[ticker] = {"status": "fehlend", "reason": COVERAGE_REASON_NO_HISTORY,
                                  "alerted": False, "alertReason": COVERAGE_REASON_NO_HISTORY}
        else:
            per_ticker[ticker] = {"status": "fehlend", "reason": COVERAGE_REASON_NOT_SCORED,
                                  "alerted": False, "alertReason": COVERAGE_REASON_NOT_SCORED}
    return per_ticker


def build_ticker_universe(
    source_lists: dict[str, list[str]] | None = None,
    max_tickers: int | None = None,
    max_discovered: int | None = None,
    discover: bool = True,
) -> tuple[list[str], dict[str, dict]]:
    """Build the scan universe. Extra and theme tickers are kept first.
    Every SDAX name stays. Cap cuts are warned with counts per source."""
    cap = MAX_TICKERS if max_tickers is None else int(max_tickers)
    discovered_cap = MAX_DISCOVERED_TICKERS if max_discovered is None else int(max_discovered)
    if source_lists is None:
        source_lists = {
            "extra": load_extra_tickers(),
            "theme": load_theme_tickers(),
            "seed": list(SEED_UNIVERSE),
            "sp500": extract_symbols_from_tables("https://en.wikipedia.org/wiki/List_of_S%26P_500_companies"),
            "nasdaq100": extract_symbols_from_tables("https://en.wikipedia.org/wiki/List_of_NASDAQ-100_companies"),
            "dax": extract_symbols_from_tables("https://en.wikipedia.org/wiki/DAX", suffix=".DE"),
            "mdax": extract_symbols_from_tables("https://en.wikipedia.org/wiki/MDAX", suffix=".DE"),
            "sdax": resolve_index_by_names(SDAX_URL, "SDAX"),
            "cac40": extract_symbols_from_tables("https://en.wikipedia.org/wiki/CAC_40", suffix=".PA"),
            "de_small": _yahoo_german_screen(),
        }

    protected = ("extra", "theme", "sdax")
    fill_order = ("seed", "sp500", "nasdaq100", "dax", "mdax", "cac40", "de_small")
    source_counts = {name: 0 for name in list(protected) + list(fill_order)}
    dropped = {name: 0 for name in source_counts}

    def _clean(symbols):
        out = []
        seen_local = set()
        for raw in symbols or []:
            sym = str(raw or "").strip().upper()
            if not sym or sym in BLOCKED_TICKERS or sym in seen_local:
                continue
            seen_local.add(sym)
            out.append(sym)
        return out

    cleaned = {name: _clean(source_lists.get(name)) for name in source_counts}
    for name, symbols in cleaned.items():
        source_counts[name] = len(symbols)

    base_limit = max(100, cap - discovered_cap)
    selected = []
    seen = set()

    def _take(sym, source, force=False):
        if sym in seen:
            return
        if not force and len(selected) >= base_limit:
            dropped[source] += 1
            return
        seen.add(sym)
        selected.append(sym)

    for source in protected:
        for sym in cleaned.get(source, []):
            _take(sym, source, force=True)
    for source in fill_order:
        for sym in cleaned.get(source, []):
            _take(sym, source, force=False)

    truncated = {name: n for name, n in dropped.items() if n}
    if truncated or len(selected) > base_limit:
        parts = [
            f"{name} {source_counts[name]} geladen, {dropped[name]} abgeschnitten"
            for name in list(protected) + list(fill_order)
        ]
        warn(
            f"Basislisten-Cap {base_limit} (MAX_TICKERS {cap} minus Entdeckung {discovered_cap}): "
            f"{len(selected)} behalten. " + "; ".join(parts)
        )

    signal_meta, new_symbols = ({}, [])
    if discover:
        signal_meta, new_symbols = discover_dynamic_signals(selected, max_new=discovered_cap)

    final_pool = list(selected)
    final_seen = set(final_pool)
    discovered_dropped = 0
    for sym in new_symbols:
        if sym in final_seen:
            continue
        if len(final_pool) >= cap:
            discovered_dropped += 1
            continue
        final_seen.add(sym)
        final_pool.append(sym)
    if discovered_dropped:
        warn(
            f"Entdeckungs-Cap {cap}: {len(new_symbols)} neue Signale, "
            f"{discovered_dropped} nicht übernommen"
        )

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
        ret2d = ((price / float(close.iloc[-3])) - 1.0) * 100.0 if n > 3 else 0.0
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
        elif vol_ratio >= ANOMALY_SPIKE_VOLUME_RATIO:
            score += 1
            reasons.append(f"Volumen {vol_ratio:.1f}x")

        if ret2d >= ANOMALY_RET2_STRONG_PCT:
            score += 2
            reasons.append(f"2T {ret2d:+.0f} %")
        elif ret2d >= ANOMALY_RET2_MIN_PCT:
            score += 1
            reasons.append(f"2T {ret2d:+.0f} %")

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
            and sma_above(price, sma50)
            and sma_ready(sma200)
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


def build_anomaly_list(results, top_n=ANOMALY_TOP_N):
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

        uptrend_ok = sma_above(price, sma50) and dist60 >= -15.0
        explosive_ok = avg_range_pct >= 2.5
        if ret10 > BUILDUP_RET10_CHARGED_MAX_PCT:
            reasons.append("10T bereits stark gelaufen: kein Aufgeladen")
        if uptrend_ok and explosive_ok and pct_rank <= 0.20 and days >= 3 and range_ratio <= 0.9 and score >= 6 and ret10 <= BUILDUP_RET10_CHARGED_MAX_PCT:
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


def _extract_single_history(df: pd.DataFrame, sym: str, min_rows: int = 60) -> pd.DataFrame | None:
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
        return sub if len(sub) >= min_rows else None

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
    return sub if len(sub) >= min_rows else None


def download_history_batches(tickers: list[str]) -> dict[str, pd.DataFrame]:
    all_tickers = list(dict.fromkeys(["^GSPC", "^NDX", "^GDAXI", "QQQ", "SMH", "XLK", "IWM", "EURUSD=X", "EURHKD=X", "EURKRW=X", "EURSEK=X"] + [b[0] for b in BENCHMARKS.values()] + tickers))
    history_map: dict[str, pd.DataFrame] = {}

    for i in range(0, len(all_tickers), BATCH_SIZE):
        chunk = all_tickers[i:i + BATCH_SIZE]
        print(f"Lade Kurs-Batch {i // BATCH_SIZE + 1}/{(len(all_tickers) - 1) // BATCH_SIZE + 1} ({len(chunk)} Ticker)...")
        try:
            df = yf.download(
                chunk,
                period=HISTORY_DOWNLOAD_PERIOD,
                interval="1d",
                group_by="ticker",
                auto_adjust=HISTORY_AUTO_ADJUST,
                threads=True,
                progress=False,
            )
            for sym in chunk:
                sub = _extract_single_history(df, sym, min_rows=HISTORY_MIN_BARS_DAILY)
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
    info["_daysToEarnings"] = days_until_earnings(old.get("earningsDate"))
    info["_cachedCashBurn"] = bool(old.get("cashBurn"))
    return info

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


def rolling_sma_last(series: pd.Series, window: int):
    """Last SMA only if the full window exists. Never fall back to price."""
    if series is None or len(series) < window:
        return None
    value = series.rolling(window).mean().iloc[-1]
    if pd.isna(value):
        return None
    return float(value)


def sma_ready(sma) -> bool:
    return isinstance(sma, (int, float)) and not isinstance(sma, bool) and math.isfinite(float(sma))


def sma_above(price, sma) -> bool:
    return sma_ready(sma) and price > sma


def sma_below(price, sma) -> bool:
    return sma_ready(sma) and price < sma


def sma_at_or_below(price, sma) -> bool:
    return sma_ready(sma) and price <= sma


def days_until_earnings(earnings_date, now=None):
    """Calendar days to a stored earnings date. Recalculated on every cache hit."""
    if not earnings_date:
        return None
    moment = now or datetime.now(timezone.utc)
    try:
        target = datetime.strptime(str(earnings_date)[:10], "%Y-%m-%d").date()
    except Exception:
        return None
    today = moment.date() if hasattr(moment, "date") else datetime.now(timezone.utc).date()
    return (target - today).days


def evaluate_market_regime(sp500_hist: pd.DataFrame | None) -> dict:
    if sp500_hist is None or len(sp500_hist["Close"]) < 50:
        return {"regime": "Neutral", "mom3m": 0.0, "aboveSma50": True, "aboveSma200": True}

    c = sp500_hist["Close"].dropna()
    price = float(c.iloc[-1])
    sma20 = rolling_sma_last(c, 20)
    sma50 = rolling_sma_last(c, SMA50_MIN_BARS)
    sma200 = rolling_sma_last(c, SMA200_MIN_BARS)
    sma20 = sma20 if sma_ready(sma20) else price
    mom3m = ((price - float(c.iloc[-63])) / float(c.iloc[-63])) * 100.0 if len(c) >= 63 else 0.0
    ret10d = ((price - float(c.iloc[-11])) / float(c.iloc[-11])) * 100.0 if len(c) >= 11 else 0.0

    above20 = price > sma20
    above50 = sma_above(price, sma50)
    above200 = sma_above(price, sma200) if sma_ready(sma200) else False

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


def evaluate_fast_regime(history_map: dict, breadth: dict | None, regime: str) -> dict:
    """Schnelle Ebene: QQQ/SMH/XLK/IWM vs SMA10/20, 5T-Rendite, Breite.
    Trendwende-Fruehsignal mildert Risk-Off-Aufschlaege ab (kein Regime-Wechsel)."""
    etfs = {}
    tech_lead = 0
    for sym in FAST_REGIME_TICKERS:
        df = history_map.get(sym)
        if df is None:
            continue
        c = df["Close"].dropna()
        if len(c) < 21:
            continue
        price = float(c.iloc[-1])
        sma10 = float(c.rolling(10).mean().iloc[-1])
        sma20 = float(c.rolling(20).mean().iloc[-1])
        ret5 = (price / float(c.iloc[-6]) - 1.0) * 100.0
        etfs[sym] = {"aboveSma10": price > sma10, "aboveSma20": price > sma20, "ret5d": round(ret5, 1)}
        if sym in ("QQQ", "SMH", "XLK") and price > sma20 and ret5 > 0:
            tech_lead += 1
    breadth = breadth or {}
    jump = breadth.get("breadth_change_5d") or 0
    qqq = etfs.get("QQQ", {})
    early = bool(
        regime in ("Risk-Off", "Erholung", "Selektiv")
        and jump >= FAST_BREADTH_JUMP_PTS
        and qqq.get("aboveSma20")
        and tech_lead >= FAST_TECH_LEAD_MIN
    )
    return {"etfs": etfs, "techLead": tech_lead, "breadthChange5d": jump,
            "earlySignal": early,
            "label": "Trendwende-Frühsignal" if early else ""}


def fetch_intraday_layer(results: list[dict], max_candidates: int = INTRADAY_MAX_CANDIDATES) -> int:
    """1h-Daten fuer max. 60 Kandidaten (Top-Mover, Fokus, Watchlist).
    Ergaenzt intraday*-Felder; Fehler sind nicht fatal."""
    watch = _load_watchlist()
    ranked = sorted(results, key=lambda r: -abs(r.get("ret5d") or 0))
    cands, seen = [], set()
    for r in ranked:
        if r["ticker"] in watch or r.get("is_core") or r.get("newInFocus") or len(cands) < 30:
            if r["ticker"] not in seen:
                cands.append(r); seen.add(r["ticker"])
        if len(cands) >= max_candidates:
            break
    if not cands:
        return 0
    try:
        df = yf.download([r["ticker"] for r in cands], period="5d", interval="1h",
                         group_by="ticker", auto_adjust=HISTORY_AUTO_ADJUST, threads=True, progress=False)
    except Exception as e:
        warn(f"Intraday-Layer fehlgeschlagen: {e}")
        return 0
    done = 0
    for r in cands:
        sub = _extract_single_history(df, r["ticker"], min_rows=HISTORY_MIN_BARS_1H) if len(cands) > 1 else df
        if sub is None or len(sub) < HISTORY_MIN_BARS_1H:
            r["intradayMissing"] = True
            continue
        try:
            close = sub["Close"].dropna(); vol = sub["Volume"].reindex(close.index).fillna(0)
            last_day = close.index[-1].date()
            today = close[[d.date() == last_day for d in close.index]]
            prev = close[[d.date() != last_day for d in close.index]]
            if len(today) < 2 or prev.empty:
                r["intradayMissing"] = True; continue
            gap = (float(today.iloc[0]) / float(prev.iloc[-1]) - 1.0) * 100.0
            vol_today = float(vol[[d.date() == last_day for d in vol.index]].sum())
            vol_prev = float(vol[[d.date() != last_day for d in vol.index]].tail(7).sum())
            day_high = float(sub["High"].reindex(today.index).max())
            day_low = float(sub["Low"].reindex(today.index).min())
            close_pos = (float(today.iloc[-1]) - day_low) / (day_high - day_low) if day_high > day_low else 0.5
            r["intradayGapPct"] = round(gap, 1)
            r["intradayOpenGapPct"] = round(gap, 1)
            r["intradaySession"] = SESSION_TZ_EU if "." in r["ticker"] else SESSION_TZ_US
            r["intradayGapUp"] = gap >= INTRADAY_GAP_MIN_PCT
            r["intradayVolAccel"] = round(vol_today / vol_prev, 2) if vol_prev > 0 else None
            r["intradayClosePos"] = round(close_pos, 2)
            r["intradayMissing"] = False
            done += 1
        except Exception:
            r["intradayMissing"] = True
    print(f"Intraday-Layer: {done}/{len(cands)} Kandidaten mit 1h-Daten")
    if done == 0 and cands:
        warn(f"Intraday-Layer: 0/{len(cands)} Kandidaten mit 1h-Daten (Wochenende oder Yahoo-Limit)")
    return done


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
    res = [z for z in zones if z["low"] > price * 1.003 and z["touches"] >= SR_MIN_TOUCHES]
    sup = [z for z in zones if z["high"] < price * 0.997 and z["touches"] >= SR_MIN_TOUCHES]
    res.sort(key=lambda z: z["low"])
    sup.sort(key=lambda z: z["high"], reverse=True)
    inside = [z for z in zones if z["low"] * 0.997 <= price <= z["high"] * 1.003 and z["touches"] >= SR_MIN_TOUCHES]
    out = []
    for kind, lst in (("R", res[:2]), ("S", sup[:2])):
        for z in lst:
            out.append({"type": kind, "low": round(z["low"], 2), "high": round(z["high"], 2), "touches": z["touches"], "age": z["age"]})
    for z in inside[:1]:
        out.append({"type": "I", "low": round(z["low"], 2), "high": round(z["high"], 2), "touches": z["touches"], "age": z["age"]})
    return out


def compute_sr_meta(high, low, close, price: float, atr: float, zones: list[dict], sma50: float = 0.0, sma200: float = 0.0, lookback: int = 250, k: int = 5) -> dict:
    """Struktur-Metadaten zu bestehenden srZones (nur ergänzend, ändert keine Zone).
    Unabhängige Berührungen zählen erst nach SR_TOUCH_GAP_BARS Abstand neu.
    Breiten- und MA-Nähe werden in ATR-Einheiten gemessen."""
    try:
        h_ = [float(x) for x in high.tail(lookback).tolist()]
        l_ = [float(x) for x in low.tail(lookback).tolist()]
    except Exception:
        return {"touchesIndependent": {}, "widthAtr": {}, "nearMa": {}, "singleHigh": None}
    n = len(h_)
    pivots: list[tuple[float, int, str]] = []
    for i in range(k, n - k):
        try:
            if h_[i] >= max(h_[i - k:i + k + 1]):
                pivots.append((h_[i], i, "H"))
            if l_[i] <= min(l_[i - k:i + k + 1]):
                pivots.append((l_[i], i, "L"))
        except Exception:
            continue
    out_touches: dict[int, int] = {}
    out_width: dict[int, float] = {}
    out_width_ok: dict[int, bool] = {}
    out_near: dict[int, bool] = {}
    for zi, z in enumerate(zones or []):
        try:
            lo = float(z.get("low", 0.0))
            hi = float(z.get("high", 0.0))
        except Exception:
            continue
        inside = sorted(idx for px, idx, _ in pivots if lo <= px <= hi)
        indep = 0
        last = -10**9
        for idx in inside:
            if idx - last >= SR_TOUCH_GAP_BARS:
                indep += 1
                last = idx
        out_touches[zi] = indep if indep else int(z.get("touches", 0) or 0)
        out_width[zi] = round((hi - lo) / atr, 2) if atr and atr > 0 else 0.0
        out_width_ok[zi] = bool(out_width[zi] <= SR_MAX_WIDTH_ATR_MULT)
        mid = (lo + hi) / 2.0
        dists = [abs(mid - m) / atr for m in (sma50, sma200) if m and atr and atr > 0]
        out_near[zi] = bool(dists and min(dists) <= SR_NEAR_MA_ATR_MULT)
    single = None
    try:
        if h_:
            single = {"price": round(float(max(h_)), 2), "age": int(n - 1 - int(max(range(n), key=lambda i: h_[i])))}
    except Exception:
        single = None
    return {"touchesIndependent": out_touches, "widthAtr": out_width, "widthOk": out_width_ok, "nearMa": out_near, "singleHigh": single}


def fetch_confirm_layer(results: list[dict], max_candidates: int = INTRADAY_CONFIRM_MAX) -> int:
    """15-Minuten-Bestätigung nur für aktive Retests (optional, nie fatal).
    Kandidaten werden nach Conviction sortiert. Bestätigung heißt: Nach Berührung der
    Rücksetzer-Zone schließt eine spätere 15m-Kerze über dem Hoch der Berührungs-Kerze.
    retestConfirm bleibt Beobachtung und ändert weder Rating noch Alerts."""
    cands = [r for r in results
             if r.get("extended") and r.get("retestState") == "aktiv"
             and r.get("pullbackZoneLow") and r.get("pullbackZoneHigh")]
    cands.sort(key=lambda r: (-(r.get("conviction_score") or 0), -(r.get("total_score") or 0)))
    cands = cands[:max_candidates]
    if not cands:
        return 0
    for r in cands:
        r["retestTouchBars"] = None
        r["retestConfirmClose"] = None
        r["retestConfirm"] = None
        r["retestSession"] = SESSION_TZ_EU if "." in r["ticker"] else SESSION_TZ_US
    try:
        df = yf.download([r["ticker"] for r in cands], period="5d", interval="15m",
                         group_by="ticker", auto_adjust=HISTORY_AUTO_ADJUST, threads=True, progress=False)
    except Exception as e:
        warn(f"Confirm-Layer fehlgeschlagen: {e}")
        return 0
    done = 0
    for r in cands:
        try:
            sub = _extract_single_history(df, r["ticker"], min_rows=HISTORY_MIN_BARS_15M) if len(cands) > 1 else df
            if sub is None or len(sub) < HISTORY_MIN_BARS_15M:
                continue
            lo = float(r["pullbackZoneLow"])
            hi = float(r["pullbackZoneHigh"])
            band = max(float(r.get("atr14") or 0.0) * RETEST_BAND_ATR_MULT, hi * PULLBACK_ZONE_TOLERANCE_PCT / 100.0)
            lows = sub["Low"].dropna()
            highs = sub["High"].reindex(lows.index)
            closes = sub["Close"].reindex(lows.index)
            touch = [i for i in range(len(lows)) if float(lows.iloc[i]) <= hi + band and float(highs.iloc[i]) >= lo - band]
            r["retestTouchBars"] = len(touch)
            if touch:
                last = max(touch)
                touch_high = float(highs.iloc[last])
                later_closes = closes.iloc[last + 1:]
                r["retestConfirm"] = bool(len(later_closes) and float(later_closes.max()) > touch_high)
                r["retestConfirmClose"] = round(float(closes.iloc[-1]), 2)
                done += 1
        except Exception:
            continue
    print(f"Confirm-Layer: {done}/{len(cands)} aktive Retests mit 15m-Daten")
    return done



def _round_number_near(price: float) -> float | None:
    if price <= 0:
        return None
    step = 1.0
    while step * 10 <= price:
        step *= 10
    for mult in (1.0, 0.5, 0.25):
        cand = round(price / (step * mult)) * (step * mult)
        if cand > 0 and abs(cand / price - 1.0) <= 0.03:
            return round(cand, 2)
    return None


def _is_third_friday(dt) -> bool:
    try:
        return dt.weekday() == 4 and 15 <= dt.day <= 21
    except Exception:
        return False


def compute_bullexpert_fields(price, close, high, low, volume, sr_zones, sr_meta,
                             buy_low, buy_high, stop_loss, target_mean, target_high,
                             ema8, ema21, sma50, sma200, atr14, extended, retest_state):
    """BulleXpert-Arbeitsweise als Beobachtungsfelder. Keine Rating-Änderung.
    Vor Hürde, Ziel-Leiter, Konfluenz, Gap-Zonen, Rollenwechsel, Wochenzonen."""
    out = {
        "setupType": "retest" if retest_state == "aktiv" else ("extended" if extended else "beobachtung"),
        "hurdleState": None, "hurdleLow": None, "hurdleHigh": None,
        "hurdleDistPct": None, "hurdleTouches": None,
        "hurdleTrigger": None, "hurdleInvalidation": None,
        "targetLadder": [], "crvTarget1": None,
        "confluenceScore": 0, "confluenceReasons": [],
        "gapZones": [], "roleReversal": None, "weeklyZones": [],
        "volumeExpirySuspect": False,
    }
    try:
        resistances = sorted([z for z in (sr_zones or []) if z.get("type") == "R"],
                             key=lambda z: float(z.get("low", 0.0)))
        supports = sorted([z for z in (sr_zones or []) if z.get("type") == "S"],
                          key=lambda z: float(z.get("high", 0.0)), reverse=True)
        nearest_r = resistances[0] if resistances else None
        if nearest_r:
            lo, hi = float(nearest_r["low"]), float(nearest_r["high"])
            dist = (lo / price - 1.0) * 100.0 if price > 0 else 999.0
            touches = int(nearest_r.get("touches", 0) or 0)
            if 0 <= dist <= HURDLE_MAX_DIST_PCT and touches >= HURDLE_MIN_TOUCHES:
                out.update({
                    "setupType": "vor_huerde", "hurdleState": "vor_huerde",
                    "hurdleLow": round(lo, 2), "hurdleHigh": round(hi, 2),
                    "hurdleDistPct": round(dist, 1), "hurdleTouches": touches,
                    "hurdleTrigger": round(hi, 2),
                    "hurdleInvalidation": round(lo, 2),
                })
        # Ausbruch / Rollenwechsel: Schluss über früherer Widerstandszone in letzten 5 Tagen
        if len(close) >= 6 and resistances:
            for z in resistances:
                hi = float(z["high"])
                if price > hi and float(close.iloc[-6:-1].min()) <= hi:
                    out["roleReversal"] = {"zoneLow": round(float(z["low"]), 2),
                                           "zoneHigh": round(hi, 2),
                                           "state": "widerstand_jetzt_support"}
                    if out["hurdleState"] is None:
                        out["setupType"] = "ausbruch"
                        out["hurdleState"] = "ausbruch"
                        out["hurdleLow"] = round(float(z["low"]), 2)
                        out["hurdleHigh"] = round(hi, 2)
                        out["hurdleTrigger"] = round(hi, 2)
                        out["hurdleInvalidation"] = round(float(z["low"]), 2)
                    break
        # Ziel-Leiter: nächste Hürden, 52W-Hoch, Analystenmittel/-hoch als Kontext, nie erfinden
        ladder = []
        for z in resistances[:TARGET_LADDER_MAX]:
            ladder.append({"label": "Hürde", "price": round(float(z["high"]), 2),
                           "distPct": round((float(z["high"]) / price - 1.0) * 100.0, 1)})
        high_52w = float(high.tail(252).max()) if len(high) else price
        if high_52w > price * 1.01:
            ladder.append({"label": "52W-Hoch", "price": round(high_52w, 2),
                           "distPct": round((high_52w / price - 1.0) * 100.0, 1)})
        for label, val in (("Analysten-Mittel", target_mean), ("Analysten-Hoch", target_high)):
            if isinstance(val, (int, float)) and val > price * 1.01:
                ladder.append({"label": label, "price": round(float(val), 2),
                               "distPct": round((float(val) / price - 1.0) * 100.0, 1)})
        dedup = []
        for item in sorted(ladder, key=lambda x: x["price"]):
            if not dedup or abs(item["price"] / dedup[-1]["price"] - 1.0) > 0.01:
                dedup.append(item)
        out["targetLadder"] = dedup[:TARGET_LADDER_MAX]
        entry_mid = (buy_low + buy_high) / 2.0
        risk = entry_mid - stop_loss
        if out["targetLadder"] and risk > 0:
            out["crvTarget1"] = round((out["targetLadder"][0]["price"] - entry_mid) / risk, 2)
        # Konfluenz der Kaufzone: SR-Support, EMA8/21, SMA50/200, runde Zahl
        reasons = []
        score = 0
        mid = entry_mid
        tol = max(atr14 * CONFLUENCE_NEAR_ATR_MULT, mid * 0.01)
        if any(max(buy_low, float(z["low"])) <= min(buy_high, float(z["high"])) for z in supports):
            score += 35; reasons.append("SR-Support")
        for label, val in (("EMA8", ema8), ("EMA21", ema21), ("SMA50", sma50), ("SMA200", sma200)):
            if val and abs(val - mid) <= tol:
                score += 15; reasons.append(label)
        rn = _round_number_near(mid)
        if rn and abs(rn - mid) <= tol:
            score += 15; reasons.append(f"runde Zahl {rn}")
        out["confluenceScore"] = min(100, score)
        out["confluenceReasons"] = reasons
        # Gap-Zonen der letzten 120 Tage
        gaps = []
        n = min(len(close), GAP_LOOKBACK_DAYS)
        for i in range(len(close) - n + 1, len(close)):
            prev_close = float(close.iloc[i - 1])
            day_low, day_high = float(low.iloc[i]), float(high.iloc[i])
            if prev_close > 0 and day_low > prev_close * (1.0 + GAP_MIN_PCT / 100.0):
                gaps.append({"type": "gap_up", "low": round(prev_close, 2), "high": round(day_low, 2),
                             "age": int(len(close) - 1 - i)})
            elif prev_close > 0 and day_high < prev_close * (1.0 - GAP_MIN_PCT / 100.0):
                gaps.append({"type": "gap_down", "low": round(day_high, 2), "high": round(prev_close, 2),
                             "age": int(len(close) - 1 - i)})
        out["gapZones"] = gaps[-3:]
        # Wochenzonen: Pivot-Hochs/-Tiefs auf Wochenbasis, grobe stabile Marken
        weekly = []
        if len(close) >= 60:
            frame = pd.DataFrame({"Close": close, "High": high, "Low": low})
            wk = frame.resample("W-FRI").agg({"Close": "last", "High": "max", "Low": "min"}).dropna().tail(WEEKLY_ZONE_LOOKBACK_WEEKS)
            for kind, series in (("R", wk["High"]), ("S", wk["Low"])):
                vals = [float(v) for v in series]
                pivots = []
                for i in range(2, len(vals) - 2):
                    window = vals[i - 2:i + 3]
                    if (kind == "R" and vals[i] == max(window)) or (kind == "S" and vals[i] == min(window)):
                        pivots.append(vals[i])
                near = [v for v in pivots if (v > price if kind == "R" else v < price)]
                if near:
                    level = min(near) if kind == "R" else max(near)
                    weekly.append({"type": kind, "price": round(level, 2),
                                   "distPct": round((level / price - 1.0) * 100.0, 1)})
        out["weeklyZones"] = weekly
        if len(close):
            out["volumeExpirySuspect"] = _is_third_friday(close.index[-1])
    except Exception:
        pass
    return out


def evaluate_regime_lights(history_map: dict) -> dict:
    """US/DE-Ampel aus eigener Struktur, Anzeige und Backtest-Bedingung, kein hartes Gate."""
    lights = {}
    for market, sym in REGIME_LIGHT_TICKERS.items():
        hist = history_map.get(sym)
        if hist is None or "Close" not in hist or len(hist["Close"].dropna()) < 60:
            lights[market] = {"symbol": sym, "state": "unbekannt"}
            continue
        close = hist["Close"].dropna()
        high = hist["High"].reindex(close.index).fillna(close) if "High" in hist else close
        low = hist["Low"].reindex(close.index).fillna(close) if "Low" in hist else close
        price = float(close.iloc[-1])
        sma20 = float(close.rolling(20).mean().iloc[-1])
        sma50 = float(close.rolling(50).mean().iloc[-1])
        pivot = float(close.tail(10).mean())
        weekly_zone = float(low.tail(25).min())
        hurdle = float(high.tail(25).max())
        if price >= hurdle * 0.995:
            state = "gruen"
        elif price >= pivot:
            state = "gelb"
        elif price >= weekly_zone:
            state = "orange"
        else:
            state = "rot"
        lights[market] = {
            "symbol": sym, "state": state, "price": round(price, 2),
            "pivot": round(pivot, 2), "weeklyZone": round(weekly_zone, 2),
            "hurdle": round(hurdle, 2), "aboveSma20": price > sma20,
            "aboveSma50": price > sma50,
            "note": "Anzeige/Backtest-Bedingung, kein hartes Gate",
        }
    return lights


def score_stock(
    sym: str,
    hist: pd.DataFrame,
    info: dict,
    sp500_3m_ret: float,
    market_regime: str,
    sig_meta: dict | None = None,
    bench_ret: float | None = None,
    bench_name: str = "S&P 500",
    early_signal: bool = False,
    now=None,
) -> dict | None:
    close = hist["Close"].dropna()
    high = hist["High"].reindex(close.index).fillna(close) if "High" in hist else close
    low = hist["Low"].reindex(close.index).fillna(close) if "Low" in hist else close
    volume = hist["Volume"].reindex(close.index).fillna(0.0) if "Volume" in hist else pd.Series(0.0, index=close.index)

    if len(close) < HISTORY_MIN_BARS_DAILY:
        return None
    history_bars = len(close)
    short_history = history_bars < HISTORY_FULL_BARS_DAILY

    price = float(close.iloc[-1])
    prev_price = float(close.iloc[-2]) if len(close) >= 2 else price
    high_52w = float(high.tail(252).max())
    low_60d = float(close.tail(60).min())
    low_52w = float(low.tail(252).min())
    dist_52w = ((price - high_52w) / high_52w) * 100.0 if high_52w > 0 else 0.0

    price_3m_ago = float(close.iloc[-63]) if len(close) >= 63 else float(close.iloc[0])
    ret_3m = ((price - price_3m_ago) / price_3m_ago) * 100.0 if price_3m_ago > 0 else 0.0
    ref_ret = sp500_3m_ret if bench_ret is None else bench_ret
    rs_3m = ret_3m - ref_ret
    def _ret_n(n):
        if len(close) > n and float(close.iloc[-n - 1]) > 0:
            return round((price / float(close.iloc[-n - 1]) - 1.0) * 100.0, 1)
        return None
    mom_6m = _ret_n(126)
    mom_12m = _ret_n(252)

    sma20_s = close.rolling(20).mean()
    sma50_s = close.rolling(50).mean()
    sma200_s = close.rolling(200).mean()

    sma20 = float(sma20_s.iloc[-1]) if pd.notna(sma20_s.iloc[-1]) else price
    sma50 = rolling_sma_last(close, SMA50_MIN_BARS)
    sma200 = rolling_sma_last(close, SMA200_MIN_BARS)

    sma50_10d_ago = None
    if sma_ready(sma50) and len(sma50_s) >= 11 and pd.notna(sma50_s.iloc[-11]):
        sma50_10d_ago = float(sma50_s.iloc[-11])
    sma50_rising = bool(sma_ready(sma50) and sma_ready(sma50_10d_ago) and sma50 >= sma50_10d_ago)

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

    from decision_engine import home_market_for_stock, market_session_state
    last_bar_date = str(close.index[-1])[:10] if len(close) else None
    session = market_session_state(home_market_for_stock({"ticker": sym, "currency": (info or {}).get("currency")}), now=now)
    last_bar_incomplete = bool(session.get("sessionOpen") and last_bar_date and last_bar_date == session.get("localDate"))
    session_progress = float(session.get("progress") or 0.0)
    completed_volume = volume.iloc[:-1] if last_bar_incomplete and len(volume) > 1 else volume
    avg_vol_20 = float(completed_volume.tail(20).mean()) if len(completed_volume) >= 20 else (
        float(completed_volume.mean()) if len(completed_volume) else 0.0
    )
    last_vol = float(volume.iloc[-1]) if len(volume) >= 1 else 0.0
    vol_ratio_raw = round(last_vol / avg_vol_20, 2) if avg_vol_20 > 0 else 1.0
    if last_bar_incomplete:
        scaled_vol = last_vol / max(session_progress, VOLUME_SESSION_MIN_PROGRESS)
        vol_ratio = round(scaled_vol / avg_vol_20, 2) if avg_vol_20 > 0 else 1.0
    else:
        vol_ratio = vol_ratio_raw
    vol_spike = vol_ratio > 1.35
    if last_bar_incomplete and len(close) >= 3:
        prev_price_c = float(close.iloc[-2])
        prev_prev = float(close.iloc[-3])
        prev_h = float(high.iloc[-2])
        prev_l = float(low.iloc[-2])
        prev_rng = prev_h - prev_l
        strong_close_completed = (prev_price_c >= prev_prev) or (prev_rng > 0 and ((prev_price_c - prev_l) / prev_rng) >= 0.6)
        prev_vol = float(volume.iloc[-2])
        vol_ratio_completed = round(prev_vol / avg_vol_20, 2) if avg_vol_20 > 0 else 1.0
    else:
        strong_close_completed = strong_close
        vol_ratio_completed = vol_ratio_raw

    tech_score = 0
    if sma_above(price, sma50):
        tech_score += 22
    if sma_above(price, sma200):
        tech_score += 22
    if sma_ready(sma50) and sma_ready(sma200) and sma50 > sma200:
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

    # Schnelle Komponenten (20% Gewicht, ersetzt entsprechenden Anteil)
    ema8 = float(close.ewm(span=8, adjust=False).mean().iloc[-1])
    ema21 = float(close.ewm(span=21, adjust=False).mean().iloc[-1])
    def _reclaim(sma_s):
        if len(close) < 6 or sma_s.isna().iloc[-6:].any():
            return False
        was_below = bool((close.iloc[-6:-1] <= sma_s.iloc[-6:-1]).any())
        return was_below and price > float(sma_s.iloc[-1])
    reclaim50 = _reclaim(sma50_s)
    reclaim200 = _reclaim(close.rolling(200).mean()) if len(close) >= 200 else False
    breakout20 = price >= float(high.tail(21).iloc[:-1].max()) if len(high) >= 21 else False
    roc10 = ((price / float(close.iloc[-11])) - 1.0) * 100.0 if len(close) > 11 else 0.0
    fast_score = 0
    if ema8 > ema21:
        fast_score += 30
    if reclaim50:
        fast_score += 25
    if reclaim200:
        fast_score += 15
    if breakout20:
        fast_score += 20
    if roc10 >= 5:
        fast_score += 10
    elif roc10 >= 2:
        fast_score += 5
    fast_score = max(0, min(100, fast_score))
    tech_score = int(round((1 - TECH_FAST_WEIGHT) * tech_score + TECH_FAST_WEIGHT * fast_score))
    if short_history:
        tech_score = min(tech_score, SHORT_HISTORY_TECH_CAP)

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
    days_to_earnings = days_until_earnings(earnings_date, now=now) if earnings_date else (
        info.get("_daysToEarnings") if info else None
    )
    if earnings_date and days_to_earnings is not None and days_to_earnings < 0:
        days_to_earnings = None

    # Plausibilität: Yahoo-Ausreißer verwerfen statt in Scores laufen lassen
    plausibility_issues = []
    def _sane(val, lo, hi, label):
        if isinstance(val, (int, float)) and not (lo <= val <= hi):
            plausibility_issues.append(label)
            return None
        return val
    fwd_pe = _sane(fwd_pe, 0.1, 300, "Forward-KGV unplausibel")
    rev_growth = _sane(rev_growth, -0.95, 5.0, "Umsatzwachstum unplausibel")
    profit_margin = _sane(profit_margin, -2.0, 1.0, "Marge unplausibel")
    roe = _sane(roe, -3.0, 3.0, "ROE unplausibel")
    debt_eq = _sane(debt_eq, 0, 5000, "Verschuldung unplausibel")
    if isinstance(target_mean, (int, float)) and price > 0 and not (0.2 * price <= target_mean <= 5 * price):
        plausibility_issues.append("Analystenziel unplausibel")
        target_mean = target_high = target_low = None
    info_price = (info.get("currentPrice") or info.get("regularMarketPrice")) if info else None
    if isinstance(info_price, (int, float)) and info_price > 0 and price > 0:
        if abs(info_price / price - 1.0) > 0.25:
            plausibility_issues.append("Kurs-Abweichung Info vs. Historie")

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

    if (sma_ready(sma50) and sma_ready(sma200)
            and price >= sma50 + STRONG_TREND_MIN_ATR_ABOVE_SMA * atr14
            and price >= sma200 + STRONG_TREND_MIN_ATR_ABOVE_SMA * atr14
            and rs_3m > 5 and rsi <= 72):
        status = "Starker Aufwärtstrend"
    elif sma_above(price, sma50) and sma_at_or_below(price, sma200):
        status = "Erster Ausbruch"
    elif sma_at_or_below(price, sma50) and sma_above(price, sma200) and rsi < 45:
        status = "Gesunder Rücksetzer"
    elif sma_at_or_below(price, sma50) and sma_above(price, sma200):
        status = "Trend-Abkühlung"
    elif sma_below(price, sma200) and dist_52w < -25 and rsi >= 42 and price > sma20:
        status = "Boden-Check"
    elif sma_below(price, sma50) and sma_below(price, sma200) and dist_52w < -20:
        status = "Korrektur / Abwärtstrend"
    elif sma_below(price, sma200) and rs_3m < -10:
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
        and sma_above(price, sma50)
        and vol_ratio >= 1.5
        and atr_pct >= 2.0
        and rsi < 80
        and ((price - prior_high20) / prior_high20) * 100.0 <= 5.0
    ):
        swing_setup = "Ausbruch"
        swing_days = "5–15 Tage"
        swing_mult_stop = 2.0
    elif (
        sma_above(price, sma50)
        and sma50_rising
        and abs(dist_sma20_pct) <= 3.0
        and 40.0 <= rsi <= 55.0
        and vol_ratio <= 1.1
    ):
        swing_setup = "Pullback"
        swing_days = "3–10 Tage"
        swing_mult_stop = 1.5
    elif momentum and sma_below(price, sma50) and ret5d >= MOMENTUM_RET5D:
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
    # Trendwende-Fruehsignal: Aufschlaege halbieren statt hart beibehalten
    soften = 0.5 if (is_risk_off and early_signal) else 1.0
    min_score_trend = 56 + (8 * soften if is_risk_off else 0)
    min_score_breakout = 55 + (8 * soften if is_risk_off else 0)
    min_funda_pullback = 60 + (6 * soften if is_risk_off else 0)
    min_score_bottom = 52 + (8 * soften if is_risk_off else 0)

    is_trend_buy = (
        total_score >= min_score_trend
        and sma_above(price, sma50)
        and sma50_rising
        and strong_close
        and status == "Starker Aufwärtstrend"
        and (not is_risk_off or rs_3m > 4)
    )
    is_breakout_buy = (
        total_score >= min_score_breakout
        and sma_above(price, sma50)
        and strong_close
        and status == "Erster Ausbruch"
        and (rs_3m > (2 if is_risk_off else -3) or vol_spike)
    )
    is_pullback_buy = (
        status == "Gesunder Rücksetzer"
        and sma_above(price, sma200)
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

    if short_history and rating == "kaufen":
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
    if sma_ready(sma50):
        ref_buy1 = min(price, sma20, sma50) if price > sma50 else min(sma20, sma50)
    else:
        ref_buy1 = min(price, sma20)
    buy_zone_1_low = round(ref_buy1 * 0.97, 2)
    buy_zone_1_high = round(ref_buy1 * 1.01, 2)
    buy_zone_1_mid = round((buy_zone_1_low + buy_zone_1_high) / 2.0, 2)
    dist_bz1_pct = round(((price - buy_zone_1_high) / buy_zone_1_high) * 100.0, 1) if buy_zone_1_high > 0 else 0.0
    # Extended: Läufer weit über Kaufzone -> Rücksetzer-Zone statt nur Abwarten
    intact_trend = bool(
        status in ("Starker Aufwärtstrend", "Gesunder Rücksetzer", "Erster Ausbruch")
        or (sma_above(price, sma50) and sma50_rising and sma_above(price, sma200))
    )
    extended = bool(rating == "kaufen" and dist_bz1_pct >= EXTENDED_MIN_DIST_ZONE_PCT)
    # P1: Pullback-Zone auch bei rating halten in intaktem Trend, nicht nur kaufen+extended.
    pullback_eligible = bool(
        extended or (
            rating == "halten" and intact_trend and dist_bz1_pct >= PULLBACK_HALTEN_MIN_DIST_ZONE_PCT
        )
    )
    pullback_zone_low = pullback_zone_high = None
    if pullback_eligible:
        breakout_level = float(close.tail(21).iloc[:-1].max()) if len(close) >= 21 else price
        candidates = [ema8, ema21, breakout_level, buy_zone_1_high]
        below = sorted(c for c in candidates if 0 < c < price)
        if below:
            pullback_zone_high = round(below[-1], 2)
            floor = pullback_zone_high / (1.0 + PULLBACK_MAX_ZONE_WIDTH_PCT / 100.0)
            near = [c for c in below if c >= floor]
            # Untergrenze ist der naechste Strukturanker innerhalb der Breite,
            # sonst pauschal 3 % unter der Obergrenze. Nie min(below): das gab
            # Zonen bis 63 % Breite (Live-Lauf 19.12.2026).
            pullback_zone_low = round(near[0], 2) if len(near) > 1 else round(pullback_zone_high * 0.97, 2)

    ref_buy2 = min(sma200, low_60d * 1.03) if sma_ready(sma200) and sma200 > 0 else low_60d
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

    if sma_ready(sma50):
        ref_short1 = max(price, sma20, sma50) if price < sma50 else max(sma20, sma50)
    else:
        ref_short1 = max(price, sma20)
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
        sma_below(price, sma50)
        and sma_below(price, sma200)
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
        sma_below(price, sma50)
        and sma_below(price, sma200)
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
    # Failed-Reclaim-Short (own logic, tested separately): the price tried
    # to reclaim SMA50 within the lookback window and closed back below both
    # SMAs with a weak close. Squeeze/earnings blocks apply as for shorts.
    is_failed_reclaim_short = False
    try:
        if len(close) >= FAILED_RECLAIM_LOOKBACK_BARS + 2:
            recent_close = close.iloc[-FAILED_RECLAIM_LOOKBACK_BARS - 1:-1]
            recent_sma50 = sma50_s.iloc[-FAILED_RECLAIM_LOOKBACK_BARS - 1:-1]
            attempted_reclaim = bool((recent_close > recent_sma50).any())
            is_failed_reclaim_short = bool(
                attempted_reclaim
                and sma_below(price, sma50)
                and sma_below(price, sma200)
                and weak_close
                and up_down_vol_ratio <= 1.0
                and rs_3m < -3.0
                and short_rr_ratio >= 1.4
                and avg_vol_20 >= 500_000
                and not squeeze_block
                and not earnings_block
            )
    except Exception:
        is_failed_reclaim_short = False
    is_short_candidate = bool(is_failed_reclaim_short or is_rebound_short or is_breakdown_short)
    short_setup = (
        "Failed-Reclaim-Short" if is_failed_reclaim_short
        else ("Rebound-Short" if is_rebound_short
              else ("Breakdown-Short" if is_breakdown_short else None))
    )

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
    currency = info.get("currency") or (
        "EUR" if sym.endswith((".DE", ".PA", ".AS", ".MI", ".MC")) else
        "HKD" if sym.endswith(".HK") else
        "KRW" if sym.endswith((".KS", ".KQ")) else
        "SEK" if sym.endswith(".ST") else
        "AUD" if sym.endswith(".AX") else
        "USD"
    )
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
    try:
        sr_meta = compute_sr_meta(high, low, close, price, atr14, sr_zones, sma50, sma200)
    except Exception:
        sr_meta = {"touchesIndependent": {}, "widthAtr": {}, "nearMa": {}, "singleHigh": None}
    try:
        prev_high_252 = float(high.iloc[:-1].tail(252).max()) if len(high) > 1 else high_52w
    except Exception:
        prev_high_252 = high_52w
    try:
        high_3y = float(high.max())
    except Exception:
        high_3y = high_52w
    # period=3y cannot prove an all-time high. athPrice stays empty unless
    # a later source marks athAvailable.
    ath_price = None
    ath_available = False
    def _overlaps(lo1, hi1, lo2, hi2) -> bool:
        try:
            return max(lo1, lo2) <= min(hi1, hi2)
        except Exception:
            return False
    sr_support_near = None
    sr_resistance_near = None
    try:
        sup = sorted([z for z in sr_zones if z.get("type") == "S"], key=lambda z: z.get("high", 0.0), reverse=True)
        res = sorted([z for z in sr_zones if z.get("type") == "R"], key=lambda z: z.get("low", 0.0))
        if sup:
            sr_support_near = f"{sup[0]['low']} \u2013 {sup[0]['high']}"
        if res:
            sr_resistance_near = f"{res[0]['low']} \u2013 {res[0]['high']}"
    except Exception:
        pass
    buy_zone_structure_overlap = False
    sell_zone_structure_overlap = False
    short_zone_structure_overlap = False
    try:
        for z in sr_zones:
            if z.get("type") == "S" and _overlaps(buy_zone_1_low, buy_zone_1_high, float(z["low"]), float(z["high"])):
                buy_zone_structure_overlap = True
            if z.get("type") == "R" and _overlaps(sell_zone_low, sell_zone_high, float(z["low"]), float(z["high"])):
                sell_zone_structure_overlap = True
            if z.get("type") == "R" and _overlaps(short_zone_1_low, short_zone_1_high, float(z["low"]), float(z["high"])):
                short_zone_structure_overlap = True
    except Exception:
        pass
    retest_state = None
    try:
        if pullback_zone_low and pullback_zone_high:
            band = max(atr14 * RETEST_BAND_ATR_MULT, pullback_zone_high * PULLBACK_ZONE_TOLERANCE_PCT / 100.0)
            if pullback_zone_low - band <= price <= pullback_zone_high + band:
                retest_state = "aktiv"
            elif price > pullback_zone_high:
                retest_state = "wartend"
    except Exception:
        retest_state = None
    swing_struct_stop = swing_struct_target = None
    try:
        if atr14 and atr14 > 0 and len(low) >= 5:
            swing_low_5 = float(low.tail(5).min())
            swing_struct_stop = round(max(0.01, swing_low_5 - SWING_STRUCT_BUFFER_ATR * atr14), 2)
            if swing_struct_stop and swing_struct_stop < price:
                swing_struct_target = round(price + 2.0 * (price - swing_struct_stop), 2)
    except Exception:
        swing_struct_stop = swing_struct_target = None

    bullexpert = compute_bullexpert_fields(
        price, close, high, low, volume, sr_zones, sr_meta,
        buy_zone_1_low, buy_zone_1_high, stop_loss, target_mean, target_high,
        ema8, ema21, sma50, sma200, atr14, extended, retest_state)
    anomaly = detect_anomaly(price, close, high, low, volume, avg_vol_20, vol_ratio, atr14, sma50, sma200)
    buildup = detect_buildup(price, close, high, low, volume, up_down_vol_ratio, sma50)
    if buildup["level"] == "Aufgeladen" and tech_score < 70:
        buildup["level"] = "Aufbau"
        buildup["reasons"] = list(buildup["reasons"]) + ["Tech-Score unter 70"]
    is_catalyst = bool((sig_meta.get("stocktwits") or sig_meta.get("yahooMover") or sig_meta.get("newsHit")) and avg_vol_20 >= 300_000 and (price * avg_vol_20) >= 1_500_000)

    # Datenqualität 0-100: wie vollständig/verlässlich sind die Felder?
    dq_checks = [
        (len(close) >= 252, "Historie < 1 Jahr"),
        (avg_vol_20 >= 100_000, "geringes Volumen"),
        (sector not in (None, "", "Sonstige", "Unknown"), "Sektor unbekannt"),
        (isinstance(fwd_pe, (int, float)) and fwd_pe > 0, "kein Forward-KGV"),
        (isinstance(rev_growth, (int, float)), "kein Umsatzwachstum"),
        (isinstance(profit_margin, (int, float)), "keine Marge"),
        (isinstance(target_mean, (int, float)) and target_mean > 0, "kein Analystenziel"),
        (days_to_earnings is not None, "Earnings-Termin unbekannt"),
        (rec_key is not None, "keine Analysten-Empfehlung"),
        (mom_12m is not None, "keine 12M-Historie"),
    ]
    data_quality = round(100.0 * sum(1 for ok, _ in dq_checks if ok) / len(dq_checks))
    data_quality = max(0, data_quality - 5 * len(plausibility_issues))
    data_issues = [label for ok, label in dq_checks if not ok] + plausibility_issues
    last_bar_age = None
    if last_bar_date:
        try:
            last_bar_age = (datetime.now(timezone.utc).date() - datetime.strptime(str(last_bar_date)[:10], "%Y-%m-%d").date()).days
        except Exception:
            last_bar_age = None
            data_issues.append("Datenstand der letzten Kerze nicht prüfbar")
    if last_bar_age is None or last_bar_age > DATA_QUALITY_STALE_CALENDAR_DAYS:
        data_quality = max(0, data_quality - DATA_QUALITY_STALE_PENALTY)
        data_issues.append("letzte Kerze veraltet oder ohne Datum")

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
        "sma50": round(sma50, 2) if sma_ready(sma50) else None,
        "sma200": round(sma200, 2) if sma_ready(sma200) else None,
        "sma50Available": sma_ready(sma50),
        "sma200Available": sma_ready(sma200),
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
        "extended": extended,
        "pullbackZoneLow": pullback_zone_low,
        "pullbackZoneHigh": pullback_zone_high,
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
        "techFastScore": fast_score,
        "ema8Above21": ema8 > ema21,
        "reclaimSma50": reclaim50,
        "reclaimSma200": reclaim200,
        "breakout20d": breakout20,
        "roc10d": round(roc10, 1),
        "funda_score": funda_score,
        "total_score": total_score,
        "mom3m": round(ret_3m, 1),
        "mom6m": mom_6m,
        "mom12m": mom_12m,
        "dataQuality": data_quality,
        "dataIssues": data_issues,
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
        "srMeta": sr_meta,
        "srSupportNear": sr_support_near,
        "srResistanceNear": sr_resistance_near,
        "buyZoneStructureOverlap": buy_zone_structure_overlap,
        "sellZoneStructureOverlap": sell_zone_structure_overlap,
        "shortZoneStructureOverlap": short_zone_structure_overlap,
        "prevHigh252": round(prev_high_252, 2),
        "high3yPrice": round(high_3y, 2),
        "athPrice": None,
        "athAvailable": ath_available,
        "historyPeriod": HISTORY_DOWNLOAD_PERIOD,
        "historyAutoAdjust": HISTORY_AUTO_ADJUST,
        "historyBars": history_bars,
        "shortHistory": short_history,
        "retestState": retest_state,
        "retestTouchBars": None,
        "retestConfirmClose": None,
        "retestConfirm": None,
        "retestSession": None,
        "swingStructStop": swing_struct_stop,
        "swingStructTarget": swing_struct_target,
        "lastBarDate": last_bar_date,
        "lastBarIncomplete": last_bar_incomplete,
        "sessionProgress": round(session_progress, 3) if last_bar_incomplete else 1.0,
        "volRatioRaw": vol_ratio_raw,
        "volRatioCompleted": vol_ratio_completed,
        "strongCloseCompleted": bool(strong_close_completed),
        "historyStartDate": str(close.index[0])[:10] if len(close) else None,
        "fundamentalAvailable": any(isinstance(v, (int, float)) for v in (
            rev_growth, profit_margin, roe, fwd_pe, target_mean
        )),
        "missingFundamentals": [label for label, value in (
            ("Umsatzwachstum", rev_growth), ("Marge", profit_margin), ("ROE", roe),
            ("Forward-KGV", fwd_pe), ("Analystenziel", target_mean),
        ) if not isinstance(value, (int, float))],
        "liquid": bool(avg_vol_20 >= LIQUIDITY_MIN_AVG_VOL and price * avg_vol_20 >= LIQUIDITY_MIN_TURNOVER),
        "liquidityMinAvgVol": LIQUIDITY_MIN_AVG_VOL,
        "liquidityMinTurnover": LIQUIDITY_MIN_TURNOVER,
        "coverageStatus": "kurze Historie" if short_history else "vorhanden",
        **bullexpert,
        "intradayOpenGapPct": None,
        "intradaySession": None,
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
GDELT_URL = SOURCE_URL_GDELT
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
                resp = requests.get(require_https_source_url(SOURCE_URL_FINNHUB), params=params, timeout=15)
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
                print(f"Finnhub {sym}: {type(e).__name__}")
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
    return f"{require_https_source_url(SOURCE_URL_GOOGLE_NEWS)}?q={quote_plus(q)}&hl={ed['hl']}&gl={ed['gl']}&ceid={ed['ceid']}"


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
