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
from urllib.parse import quote_plus

import requests
import yfinance as yf


def _ascii_lower(s: str) -> str:
    s = str(s)
    for a, b in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("Ä", "Ae"), ("Ö", "Oe"), ("Ü", "Ue"), ("ß", "ss")):
        s = s.replace(a, b)
    s = unicodedata.normalize("NFKD", s)
    return "".join(ch for ch in s if not unicodedata.combining(ch)).lower()


def _clean_company_name(name: str) -> str:
    name = re.sub(r"\[.*?\]|\^.*?\^", "", str(name)).strip()
    core = re.sub(
        r"\b(AG & Co\. KGaA|SE & Co\. KGaA|AG & Co\.|& Co\. KGaA|KGaA|AG|SE|S\.A\.|N\.V\.|NV|Group|Holding|Stiftung)\b\.?",
        " ",
        name,
        flags=re.IGNORECASE,
    )
    core = re.sub(r"\s+", " ", core).strip(" &.,-")
    core = re.sub(r"\s*&\s*Co\.?$", "", core).strip(" &.,-")
    return core or name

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
    from universe_and_market import NARRATIVE_KEYWORDS, _name_token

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
