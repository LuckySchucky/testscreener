import json
import math
import os
import random
import re
import time
import unicodedata
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import quote_plus

import requests
import yfinance as yf

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
}

FUNDAMENTAL_REFRESH_HOURS = 24
INFO_WORKERS = 4
ENRICH_WORKERS = 5
MAX_ENRICH_STOCKS = 110
MAX_ISIN_LOOKUPS = 80

LEGAL_SUFFIX_RE = re.compile(
    r"\b(AG & Co\. KGaA|SE & Co\. KGaA|AG & Co\.|& Co\. KGaA|KGaA|AG|SE|S\.A\.|N\.V\.|NV|Group|Holding|Stiftung)\b\.?",
    re.IGNORECASE,
)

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


def warn(msg: str) -> None:
    print(f"WARNUNG: {msg}")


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
    if isinstance(raw_val, (list, tuple)):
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
        except Exception:
            pass
        time.sleep(0.4)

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
