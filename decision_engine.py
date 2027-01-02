"""AlphaPulse 2027 decision layer.

Pure, testable helpers for setup states, structure zones, catalyst/theme
classification, regime marks and an honest decision box.  This module never
places orders and never invents missing market data: unavailable inputs stay
explicitly unavailable and block an actionable label.
"""

from __future__ import annotations

import json
import math
import os
import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

# --- Named thresholds (all new decision thresholds live here) ---
DECISION_SCHEMA_VERSION = 1
ZONE_MAX_WIDTH_ATR = 1.5
ZONE_TOUCH_GAP_BARS = 5
HURDLE_MAX_DIST_PCT = 8.0
HURDLE_NEAR_DIST_PCT = 3.0
BREAKOUT_VOLUME_RATIO_MIN = 1.5
BREAKOUT_CONFIRM_CLOSES = 2
STOP_MIN_ATR = 0.8
STOP_MAX_ATR = 3.0
STOP_STRUCTURE_BUFFER_ATR = 0.30
CRV_MIN_ACTIONABLE = 1.5
ACTIONABLE_MIN_CONVICTION = 50
ACTIONABLE_MIN_FUNDA_LONG = 35
CRV_DISPLAY_CAP = 4.0
EXTENDED_RET20_PCT = 35.0
EXTENDED_EMA21_ATR = 3.0
EXTENDED_RSI_MIN = 68.0
PULLBACK_MAX_DIST_PCT = 25.0
EARNINGS_BLOCK_DAYS = 5
DATA_QUALITY_MIN_ACTIONABLE = 50
DATA_STALE_CALENDAR_DAYS = 5
SHORT_HISTORY_BARS = 65
BASE_MIN_BARS = 20
BASE_MAX_RANGE_PCT = 18.0
BASE_NEAR_HURDLE_PCT = 6.0
THEME_ACTIVE_BREADTH_PCT = 60.0
THEME_ACTIVE_AVG_RET5_PCT = 2.0
THEME_EXTENDED_RET5_PCT = 15.0
CATALYST_HARD_EXPIRY_DAYS = 14
CATALYST_SOFT_EXPIRY_DAYS = 5
CATALYST_OPINION_EXPIRY_DAYS = 2
REGIME_ROUND_STEP_FRACTION = 0.01
GEX_MIN_OPEN_INTEREST = 100
TARGET_MAX_DIST_PCT = 60.0
# P0 2027-01-01: Pullback/Rueckeroberung nur in der Zone handelbar (kein
# versteckter Zonenmitte-Einstieg), CRV/Stueckzahl auch ab aktuellem Kurs.
ENTRY_ZONE_ACTIONABLE_STATES = ("pullback_aktiv", "rueckeroberung")
# P0 (2027): hurdle selection. Structure beats gaps/EMA confluence, a wide
# zone is never the leading hurdle, and a just-broken structure zone stays
# the confirmation hurdle instead of a far untouched resistance.
HURDLE_JUST_BROKEN_MAX_ATR = 1.0
PIVOT_CLUSTER_TOL_ATR = 0.35
PIVOT_CLUSTER_TOL_PCT = 1.0
# P1 (2027): home-market calendar/freshness and GEX flip validation.
GEX_FLIP_MAX_DIST_PCT = 10
MARKET_FRESH_MAX_CALENDAR_DAYS = DATA_STALE_CALENDAR_DAYS
# P1 package: one action vocabulary, entry tolerance, breakout retest, stops.
ACTION_GREEN_MAX_ATR_ABOVE_ZONE = 0.25
BREAKOUT_RETEST_ATR = 0.5
MULTI_TOUCH_RESISTANCE_MIN_TOUCHES = 2
BARELY_BROKEN_PIVOT_MAX_ATR = 0.5
VOLUME_SESSION_MIN_PROGRESS = 0.05
FX_MAX_AGE_CALENDAR_DAYS = 5
SHARE_CURRENCIES = ("EUR", "USD", "HKD", "KRW", "SEK")
PULLBACK_HALTEN_MAX_DIST_PCT = 8.0
# P2/P3 (2027): unknown listings must not silently inherit the US calendar.
US_FALLBACK_CURRENCIES = ("USD",)
# Duplicate baskets removed from themes.json; aliases keep old names from
# resurrecting a second radar row if an older themes.json is merged later.
THEME_BASKET_ALIASES = {
    "ki & rechenzentren": "KI-Chips & Infrastruktur",
    "krypto & miner": "Krypto-Miner",
}
# Former mixed basket: space names stay with satellites, defence names with Drohnen.
THEME_RAUMFAHRT_RUESTUNG_SPACE = ("RKLB", "RDW", "ASTS", "LUNR", "SPCX", "PL", "BKSY")
MARKET_HOLIDAYS = {
    "DE": {"2026-01-01", "2026-04-03", "2026-04-06", "2026-05-01", "2026-12-24", "2026-12-25", "2026-12-26", "2026-12-31",
           "2027-01-01", "2027-03-26", "2027-03-29", "2027-05-01", "2027-12-24", "2027-12-25", "2027-12-26", "2027-12-31"},
    "EU": {"2026-01-01", "2026-04-03", "2026-04-06", "2026-05-01", "2026-12-25", "2026-12-26",
           "2027-01-01", "2027-03-26", "2027-03-29", "2027-05-01", "2027-12-25", "2027-12-26"},
    "US": {"2026-01-01", "2026-01-19", "2026-02-16", "2026-04-03", "2026-05-25", "2026-06-19", "2026-07-03",
           "2026-09-07", "2026-11-26", "2026-12-25",
           "2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26", "2027-05-31", "2027-06-18",
           "2027-07-05", "2027-09-06", "2027-11-25", "2027-12-24"},
    # KRX cash-market full closes 2026/2027. 2027-01-04 opens late; it is not a full close.
    "KR": {"2026-01-01", "2026-02-16", "2026-02-17", "2026-02-18", "2026-03-02", "2026-05-01", "2026-05-05",
           "2026-05-25", "2026-06-03", "2026-07-17", "2026-08-17", "2026-09-24", "2026-09-25", "2026-10-05",
           "2026-10-09", "2026-12-25", "2026-12-31",
           "2027-01-01", "2027-02-08", "2027-02-09", "2027-03-01", "2027-05-03", "2027-05-05", "2027-05-13",
           "2027-07-19", "2027-08-16", "2027-09-14", "2027-09-15", "2027-09-16", "2027-10-04", "2027-10-11",
           "2027-12-27", "2027-12-31"},
    # ASX cash-market full closes. Early closes stay trading days.
    "AU": {"2026-01-01", "2026-01-26", "2026-04-03", "2026-04-06", "2026-06-08", "2026-12-25", "2026-12-28",
           "2027-01-01", "2027-01-26", "2027-03-26", "2027-03-29", "2027-06-14", "2027-12-27", "2027-12-28"},
    # HKEX securities-market full closes. Half days stay trading days.
    "HK": {"2026-01-01", "2026-02-17", "2026-02-18", "2026-02-19", "2026-04-03", "2026-04-06", "2026-04-07",
           "2026-05-01", "2026-05-25", "2026-06-19", "2026-07-01", "2026-10-01", "2026-10-19", "2026-12-25",
           "2027-01-01", "2027-02-08", "2027-02-09", "2027-03-26", "2027-03-29", "2027-04-05", "2027-05-13",
           "2027-06-09", "2027-07-01", "2027-09-16", "2027-10-01", "2027-10-08", "2027-12-27"},
}
MARKET_SUFFIXES = {
    "DE": "DE", "F": "DE", "PA": "EU", "AS": "EU", "MI": "EU", "MC": "EU", "BR": "EU",
    "ST": "EU", "CO": "EU", "HE": "EU", "OL": "EU", "WA": "EU", "L": "EU", "IR": "EU",
    "LS": "EU", "VI": "EU", "SW": "EU", "PR": "EU",
    "KS": "KR", "KQ": "KR", "AX": "AU", "HK": "HK",
}
# Local cash session used only to mark a running daily candle. Calendar `open`
# stays the trading-day flag used by existing gates.
MARKET_SESSIONS = {
    "US": ("America/New_York", 9, 30, 16, 0),
    "DE": ("Europe/Berlin", 9, 0, 17, 30),
    "EU": ("Europe/Berlin", 9, 0, 17, 30),
    "KR": ("Asia/Seoul", 9, 0, 15, 30),
    "AU": ("Australia/Sydney", 10, 0, 16, 0),
    "HK": ("Asia/Hong_Kong", 9, 30, 16, 0),
}

SETUP_LABELS = {
    "beobachtung": "Beobachtung",
    "basis_aufbau": "Basis / Aufbau",
    "vor_huerde": "Vor Hürde",
    "ausbruch_unbestaetigt": "Ausbruch unbestätigt",
    "ausbruch_bestaetigt": "Ausbruch bestätigt",
    "retest_watch": "Retest / Pullback-Watch",
    "pullback_aktiv": "Pullback-Setup aktiv",
    "rueckeroberung": "Rückeroberung / Reclaim",
    "extended": "Extended – nicht jagen",
    "fehlausbruch": "Fehlausbruch",
    "bodenbildung": "Bodenbildung",
    "box_ausbruch_watch": "Box / Flagge – Ausbruch abwarten",
    "short_kandidat": "Short-Kandidat",
    "failed_reclaim_short": "Failed-Reclaim-Short",
}

DEFAULT_THEMES = [
    {"name": "Seltene Erden", "description": "Rare-earth miners and processors",
     "tickers": ["MP", "CRML", "USAR", "AREC", "UUUU", "METC", "LYSCF"],
     "keywords": ["rare earth", "seltene erden", "neodymium", "dysprosium", "magnet"]},
    {"name": "Uran", "description": "Uranium miners and nuclear fuel",
     "tickers": ["CCJ", "UEC", "UUUU", "LEU", "DNN", "NXE", "URG"],
     "keywords": ["uranium", "yellowcake"]},
    {"name": "Lithium", "description": "Lithium miners and battery materials",
     "tickers": ["ALB", "SQM", "LAC", "SGML"],
     "keywords": ["lithium", "spodumene", "brine"]},
    {"name": "KI-Chips & Infrastruktur", "description": "AI chips, servers, networking, power and cooling",
     "tickers": ["NVDA", "AVGO", "AMD", "MU", "SMCI", "VRT", "ORCL", "DELL", "ANET", "TSM", "ASML", "ARM",
                 "MRVL", "CRDO", "ALAB", "NBIS", "IREN", "CLS", "COHR", "SNDK", "ANT", "SIVE.ST", "SKHY"],
     "keywords": ["artificial intelligence", "ai chip", "gpu", "data center", "datacenter", "hyperscaler", "llm"]},
    {"name": "Drohnen & Verteidigung", "description": "Drones, defence and security",
     "tickers": ["AVAV", "KTOS", "RHM.DE", "HAG.DE", "LMT", "NOC", "RTX", "GD", "ONDS", "R3NK.DE", "AXON"],
     "keywords": ["drone", "drohne", "defence", "defense", "military", "missile", "pentagon", "nato"]},
    {"name": "Biotech & FDA", "description": "Biotech, pharma and FDA catalysts",
     "tickers": ["LLY", "NVO", "VKTX", "HIMS", "BBIO", "VRTX", "ALKS"],
     "keywords": ["fda", "phase 1", "phase 2", "phase 3", "clinical trial", "biotech", "oncology"]},
    {"name": "Krypto-Miner", "description": "Crypto exchanges, brokers and miners",
     "tickers": ["COIN", "HOOD", "MSTR", "MARA", "RIOT", "CLSK", "BTDR", "CIFR", "WULF", "HUT", "IREN"],
     "keywords": ["bitcoin miner", "crypto miner", "hashrate", "bitcoin"]},
    {"name": "Öl & Gas", "description": "Oil, gas and energy services",
     "tickers": ["XOM", "CVX", "OXY", "SHEL", "TTE", "BP", "EQNR", "SLB", "HAL"],
     "keywords": ["oil price", "crude", "natural gas", "opec", "lng"]},
    {"name": "Solar & Speicher", "description": "Solar, batteries and storage",
     "tickers": ["SNG.DE", "ENPH", "FSLR", "RUN", "SEDG", "NXT", "EOSE", "BE", "ENR.DE"],
     "keywords": ["solar", "photovoltaic", "battery storage", "energiespeicher"]},
    {"name": "Raumfahrt & Satelliten", "description": "Space, satellites and launch",
     "tickers": ["RKLB", "RDW", "ASTS", "LUNR", "SPCX", "PL", "BKSY"],
     "keywords": ["satellite", "satellit", "rocket", "launch", "spacex", "raumfahrt"]},
    {"name": "Quanten", "description": "Quantum computing and post-quantum security",
     "tickers": ["IONQ", "RGTI", "QBTS", "QUBT", "ARQQ", "LAES", "BTQ"],
     "keywords": ["quantum", "qubit", "quanten"]},
    {"name": "Robotik", "description": "Robotics and automation",
     "tickers": ["ISRG", "TER", "ROK", "CGNX", "PATH", "SYM"],
     "keywords": ["robotics", "robotik", "humanoid", "automation"]},
    {"name": "Halbleiter-Ausrüstung", "description": "Semiconductor equipment",
     "tickers": ["ASML", "AMAT", "LRCX", "KLAC", "AEHR", "AIXA.DE", "SMHN.DE"],
     "keywords": ["semiconductor equipment", "wafer", "lithography", "foundry"]},
    {"name": "Stromnetz & Energieinfrastruktur", "description": "Grid, power and energy infrastructure",
     "tickers": ["VRT", "ETN", "PWR", "GEV", "BE", "CEG", "VST", "TLN", "ENR.DE", "PRY.MI"],
     "keywords": ["power grid", "stromnetz", "electricity demand", "grid equipment", "transformer"]},
]


def _num(value):
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value)) else None


def _round(value, digits=2):
    value = _num(value)
    return round(value, digits) if value is not None else None


def _pct_change(new, old):
    new, old = _num(new), _num(old)
    return (new / old - 1.0) * 100.0 if new is not None and old not in (None, 0) else None


def _series(hist, field):
    if hist is None:
        return []
    try:
        values = hist[field].dropna().tolist()
    except Exception:
        return []
    out = []
    for value in values:
        number = _num(value)
        if number is not None:
            out.append(number)
    return out


def _index_dates(hist):
    if hist is None:
        return []
    try:
        return [str(value)[:10] for value in hist.index]
    except Exception:
        return []


def _ema(values, period):
    if len(values) < period or period <= 0:
        return None
    alpha = 2.0 / (period + 1.0)
    result = values[0]
    for value in values[1:]:
        result = alpha * value + (1.0 - alpha) * result
    return result


def _sma(values, period):
    return sum(values[-period:]) / period if len(values) >= period else None


THEME_ETF_SYMBOLS = ("REMX", "LIT", "XBI")
THEME_REMOVED_SYMBOLS = ("PLL", "SUSS.DE", "LAZR", "ELVR")


def _clean_theme_tickers(tickers):
    blocked = set(THEME_ETF_SYMBOLS) | set(THEME_REMOVED_SYMBOLS)
    out = []
    for raw in tickers or []:
        sym = str(raw).upper().strip()
        if sym and sym not in blocked and sym not in out:
            out.append(sym)
    return out


def load_theme_definitions(path="themes.json"):
    """Load themes.json as the ticker source of truth.

    DEFAULT_THEMES only fill a missing file or missing keywords. They must not
    put removed tickers back into a cleaned themes.json.
    """
    defaults = {}
    for theme in DEFAULT_THEMES:
        defaults[theme["name"].lower()] = {
            "name": theme["name"],
            "description": theme.get("description", ""),
            "tickers": _clean_theme_tickers(theme.get("tickers", [])),
            "keywords": list(theme.get("keywords", [])),
        }
    loaded = []
    try:
        with open(path, encoding="utf-8") as handle:
            payload = json.load(handle)
        loaded = payload.get("themes", []) if isinstance(payload, dict) else []
    except Exception:
        loaded = []
    if not loaded:
        return list(defaults.values())
    by_name = {}
    for theme in loaded:
        name = str(theme.get("name") or "").strip()
        if not name:
            continue
        incoming = _clean_theme_tickers(theme.get("tickers", []))
        keywords = [str(x).lower() for x in theme.get("keywords", [])]
        if name.lower() == "raumfahrt & rüstung":
            space = [t for t in incoming if t in THEME_RAUMFAHRT_RUESTUNG_SPACE]
            defence = [t for t in incoming if t not in THEME_RAUMFAHRT_RUESTUNG_SPACE]
            for target_name, tickers in (
                ("Raumfahrt & Satelliten", space),
                ("Drohnen & Verteidigung", defence),
            ):
                current = by_name.setdefault(target_name.lower(), {
                    "name": target_name, "description": "", "tickers": [], "keywords": [],
                })
                current["tickers"] = list(dict.fromkeys(current["tickers"] + tickers))
            continue
        alias = THEME_BASKET_ALIASES.get(name.lower())
        if alias:
            name = alias
        base = defaults.get(name.lower(), {"description": "", "keywords": []})
        current = by_name.setdefault(name.lower(), {
            "name": name, "description": "", "tickers": [], "keywords": [],
        })
        current["name"] = name
        current["description"] = str(theme.get("description") or current["description"] or base.get("description") or "")
        current["tickers"] = list(dict.fromkeys(current["tickers"] + incoming))
        current["keywords"] = list(dict.fromkeys(current["keywords"] + keywords + list(base.get("keywords") or [])))
    return list(by_name.values())


_CATALYST_RULES = [
    ("dilution", "hard", "negative", r"\b(at-the-market|atm offering|public offering|share offering|stock offering|capital raise|kapitalerhöhung|verwässerung|dilution|new shares|shares issued|ausgabepreis)\b"),
    ("legal_regulatory", "hard", "negative", r"\b(lawsuit|klage|investigation|ermittlung|probe|recall|rückruf|bankrupt|insolven|delist|export ban|exportverbot|sanctions?|sanktionen)\b"),
    ("contract_order", "hard", "positive", r"\b(contract|auftrag|order|bestellung|award|framework agreement|rahmenvertrag|purchase agreement|liefervertrag)\b"),
    ("fda_clinical", "hard", "mixed", r"\b(fda approval|fda approves|fda rejects|complete response letter|phase [123].{0,40}(results|data|endpoint)|clinical trial results|zulassung)\b"),
    ("earnings_guidance", "hard", "mixed", r"\b(earnings beat|beats estimates|misses estimates|raises guidance|cuts guidance|lowers guidance|prognose (angehoben|gesenkt)|quartalszahlen|revenue beat|revenue miss)\b"),
    ("m_and_a", "hard", "positive", r"\b(acquisition|acquires|merger|takeover|übernahme|strategic investment|strategische beteiligung)\b"),
    ("financing", "soft", "mixed", r"\b(financing|finanzierung|credit facility|kreditlinie|loan agreement|debt financing|convertible notes?)\b"),
    ("analyst", "soft", "mixed", r"\b(upgrade|downgrade|price target|kursziel|heraufgestuft|herabgestuft|outperform|underperform)\b"),
    ("opinion", "opinion", "unclear", r"\b(top \d+ stocks?|stocks? to buy|why .{0,40} could|may be|might be|opinion|commentary|watchlist|trending|stocktwits|reddit|wsb)\b"),
]

_NEGATIVE_WORDS = re.compile(r"\b(miss|misses|cut|cuts|lower|lowers|reject|rejected|fail|failed|warn|downgrade|gesenkt|verfehlt|abgelehnt|gescheitert)\b", re.I)
_POSITIVE_WORDS = re.compile(r"\b(beat|beats|raise|raises|approval|approved|win|wins|award|contract|order|upgrade|angehoben|gewonnen)\b", re.I)


def classify_catalyst_text(text, source="", date=None, now=None):
    """Classify one headline/message without treating opinion as a catalyst."""
    raw = str(text or "").strip()
    low = raw.lower()
    category, strength, direction = "none", "none", "unclear"
    for cat, strength_candidate, direction_candidate, pattern in _CATALYST_RULES:
        if re.search(pattern, low, re.I):
            category, strength, direction = cat, strength_candidate, direction_candidate
            break
    if category in ("fda_clinical", "earnings_guidance", "analyst"):
        if _NEGATIVE_WORDS.search(low):
            direction = "negative"
        elif _POSITIVE_WORDS.search(low):
            direction = "positive"
    if strength == "hard":
        expiry = CATALYST_HARD_EXPIRY_DAYS
        reason = "Harter Katalysator: konkretes Ereignis, aber Preisbestätigung bleibt nötig."
    elif strength == "soft":
        expiry = CATALYST_SOFT_EXPIRY_DAYS
        reason = "Weicher Katalysator: Kontext, kein eigenständiges Einstiegssignal."
    elif strength == "opinion":
        expiry = CATALYST_OPINION_EXPIRY_DAYS
        reason = "Meinung/Aggregator/Social: kein Score- oder Setup-Boost."
    else:
        expiry = 0
        reason = "Kein harter Katalysator erkannt."
    age_days = None
    if date:
        try:
            parsed = datetime.fromisoformat(str(date).replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            reference = now or datetime.now(timezone.utc)
            age_days = max(0.0, (reference - parsed).total_seconds() / 86400.0)
        except Exception:
            age_days = None
    expired = bool(age_days is not None and expiry and age_days > expiry)
    return {
        "category": category,
        "strength": strength,
        "direction": direction,
        "source": str(source or ""),
        "date": str(date)[:10] if date else None,
        "ageDays": _round(age_days, 1),
        "expiryDays": expiry,
        "expired": expired,
        "scoreBoostAllowed": bool(strength == "hard" and direction == "positive" and not expired),
        "reason": reason,
        "title": raw[:240],
    }


def _keyword_in_text(keyword, text):
    """Word-boundary keyword match ('uran' must not hit 'insurance')."""
    pattern = r"\b" + re.escape(str(keyword).lower()).replace(r"\ ", r"\s+") + r"\b"
    return bool(re.search(pattern, text))


def assess_stock_catalyst(stock, now=None):
    assessments = []
    ticker = str(stock.get("ticker") or "").upper()
    name_token = re.sub(r"[^a-z0-9 ]", " ", str(stock.get("name") or "").lower()).split()
    name_token = name_token[0] if name_token else ""
    for item in stock.get("news") or []:
        if not isinstance(item, dict):
            continue
        assessment = classify_catalyst_text(
            item.get("title"), item.get("publisher") or "", item.get("date"), now=now)
        title = str(item.get("title") or "")
        relevant = bool(
            str(item.get("publisher") or "") == "SEC EDGAR"
            or (ticker and re.search(r"\b" + re.escape(ticker.split(".")[0]) + r"\b", title, re.I))
            or (len(name_token) >= 4 and name_token in title.lower())
        )
        assessment["tickerRelevant"] = relevant
        if not relevant and assessment["strength"] == "hard":
            assessment["strength"] = "soft"
            assessment["scoreBoostAllowed"] = False
            assessment["reason"] = "Ereignis erkannt, aber Ticker/Firma in der Headline nicht bestätigt: nur Kontext."
        assessments.append(assessment)
    if stock.get("latestUpgrade"):
        assessments.append(classify_catalyst_text(stock["latestUpgrade"], "Analysten-Update", now=now))
    order = {"hard": 0, "soft": 1, "opinion": 2, "none": 3}
    # A live hard negative dominates the headline assessment, so the table
    # badge, decisionBox.catalyst and the hard-negative blocker agree.
    assessments.sort(key=lambda x: (
        x["expired"],
        0 if (x["strength"] == "hard" and x["direction"] == "negative" and not x["expired"]) else 1,
        order.get(x["strength"], 9),
        x["ageDays"] if x["ageDays"] is not None else 999))
    best = assessments[0] if assessments else classify_catalyst_text("")
    return {
        **best,
        "items": assessments[:6],
        "hardCount": sum(1 for x in assessments if x["strength"] == "hard" and not x["expired"]),
        "negativeHard": any(x["strength"] == "hard" and x["direction"] == "negative" and not x["expired"] for x in assessments),
    }


def parse_group_message(text, known_tickers=None, theme_definitions=None):
    """Parse a Signals-style group message into tickers, moves and theme."""
    raw = str(text or "")
    known = {str(x).upper() for x in (known_tickers or [])}
    moves = {}
    patterns = [
        r"\$([A-Z]{1,6}(?:[.-][A-Z]{1,2})?)\b[^%\n]{0,24}?([+-]?\d+(?:[.,]\d+)?)\s*%",
        r"\b([A-Z]{2,6}(?:[.-][A-Z]{1,2})?)\b\s*[:\-]?\s*([+-]\d+(?:[.,]\d+)?)\s*%",
    ]
    for pattern in patterns:
        for ticker, pct in re.findall(pattern, raw):
            ticker = ticker.upper()
            if known and ticker not in known:
                continue
            try:
                moves[ticker] = float(pct.replace(",", "."))
            except ValueError:
                pass
    for ticker in re.findall(r"\$([A-Z]{1,6}(?:[.-][A-Z]{1,2})?)\b", raw):
        ticker = ticker.upper()
        if not known or ticker in known:
            moves.setdefault(ticker, None)
    definitions = theme_definitions or load_theme_definitions()
    low = raw.lower()
    matched_theme = None
    best_hits = 0
    for theme in definitions:
        hits = sum(1 for keyword in theme.get("keywords", []) if keyword and _keyword_in_text(keyword, low))
        member_hits = sum(1 for ticker in theme.get("tickers", []) if ticker in moves)
        score = hits * 2 + member_hits
        if score > best_hits:
            best_hits = score
            matched_theme = theme["name"]
    values = [value for value in moves.values() if value is not None]
    advancers = sum(1 for value in values if value > 0)
    return {
        "theme": matched_theme if best_hits else None,
        "tickers": sorted(moves),
        "movesPct": moves,
        "memberCount": len(moves),
        "advancers": advancers,
        "breadthPct": _round(100.0 * advancers / len(values), 1) if values else None,
        "avgMovePct": _round(sum(values) / len(values), 2) if values else None,
        "leader": max(moves, key=lambda x: moves[x] if moves[x] is not None else -999) if moves else None,
        "extendedTickers": sorted(t for t, v in moves.items() if v is not None and v >= THEME_EXTENDED_RET5_PCT),
        "temporary": bool(len(moves) >= 3),
        "decision": "Themen-Läufer aktiv – starke Pluswerte nicht jagen, Pullback abwarten" if len(moves) >= 3 and advancers >= 2 else "Kein bestätigter Gruppenlauf",
    }


def effective_theme(stock):
    """Canonical single theme for badges/filters: temporaryTheme overrides
    themePrimary. `themes` keeps every membership and is NOT a filter key,
    so a stock with primary 'Seltene Erden' never lands in an exclusive
    'Uran' filter just because it also sits in the uranium basket."""
    temporary = stock.get("temporaryTheme") or {}
    return temporary.get("theme") or stock.get("themePrimary") or None


def assign_themes(results, theme_definitions=None):
    """Attach basket membership and compute a theme radar from live results.

    Theme separation: 'Uran' is the narrow uranium-miners/fuel basket;
    'Nuklear & Uran' is the broader basket (reactors, nuclear power and
    utilities) that overlaps it. Membership in both is expected — the
    exclusive UI filter uses themePrimary/themeEffective only.
    """
    definitions = theme_definitions or load_theme_definitions()
    by_ticker = {str(r.get("ticker") or "").upper(): r for r in results}
    memberships = defaultdict(list)
    for theme in definitions:
        for ticker in theme.get("tickers", []):
            memberships[str(ticker).upper()].append(theme["name"])
    for stock in results:
        ticker = str(stock.get("ticker") or "").upper()
        basket_names = list(memberships.get(ticker, []))
        keyword_names = []
        text = " ".join(str(stock.get(k) or "") for k in ("name", "sector", "industry", "catalystTopic")).lower()
        for theme in definitions:
            if theme["name"] not in basket_names and any(_keyword_in_text(k, text) for k in theme.get("keywords", [])):
                keyword_names.append(theme["name"])
        # Basket order in themes.json is the deterministic primary key.
        # Keyword-only hits stay membership, never outrank a basket.
        stock["themes"] = list(dict.fromkeys(basket_names + keyword_names))
        stock["themePrimary"] = basket_names[0] if basket_names else (keyword_names[0] if keyword_names else None)
        stock["themeEffective"] = effective_theme(stock)
    radar = []
    for theme in definitions:
        members = [by_ticker[t] for t in theme.get("tickers", []) if t in by_ticker]
        if not members:
            continue
        ret5 = [_num(m.get("ret5d")) for m in members]
        ret5 = [x for x in ret5 if x is not None]
        rs = [_num(m.get("rs3m")) for m in members]
        rs = [x for x in rs if x is not None]
        advancers = sum(1 for x in ret5 if x > 0)
        breadth = 100.0 * advancers / len(ret5) if ret5 else None
        avg_ret5 = sum(ret5) / len(ret5) if ret5 else None
        leaders = sorted(members, key=lambda m: (_num(m.get("ret5d")) or -999), reverse=True)[:5]
        extended = [m["ticker"] for m in members if (_num(m.get("ret5d")) or 0) >= THEME_EXTENDED_RET5_PCT or m.get("extended")]
        active = bool(breadth is not None and avg_ret5 is not None and breadth >= THEME_ACTIVE_BREADTH_PCT and avg_ret5 >= THEME_ACTIVE_AVG_RET5_PCT)
        radar.append({
            "name": theme["name"],
            "description": theme.get("description", ""),
            "keywords": theme.get("keywords", []),
            "membersPresent": len(members),
            "membersConfigured": len(theme.get("tickers", [])),
            "breadthPct": _round(breadth, 1),
            "avgRet5Pct": _round(avg_ret5, 2),
            "avgRs3mPct": _round(sum(rs) / len(rs), 2) if rs else None,
            "leaders": [{"ticker": m["ticker"], "ret5Pct": _num(m.get("ret5d")), "setupState": m.get("setupState")} for m in leaders],
            "extendedTickers": extended,
            "state": "aktiv" if active else "beobachten",
            "decision": "Thema läuft – Leader nicht jagen, Nachzügler nur mit eigenem Trigger/Pullback" if active else "Kein bestätigter Gruppenlauf",
        })
    radar.sort(key=lambda x: ((x["breadthPct"] or 0), (x["avgRet5Pct"] or -999)), reverse=True)
    return radar


def _pivot_levels(values, kind, k=5, lookback=250):
    tail = values[-lookback:]
    pivots = []
    for i in range(k, len(tail) - k):
        window = tail[i - k:i + k + 1]
        if kind == "high" and tail[i] >= max(window):
            pivots.append((tail[i], i))
        if kind == "low" and tail[i] <= min(window):
            pivots.append((tail[i], i))
    return pivots, len(tail)


def _independent_touches(indices):
    count, last = 0, -10**9
    for index in sorted(indices):
        if index - last >= ZONE_TOUCH_GAP_BARS:
            count += 1
            last = index
    return count


def _zone_dict(low, high, price, atr, touches=1, age=None, source="", kind="R"):
    low, high = _num(low), _num(high)
    if low is None or high is None or price <= 0:
        return None
    if high < low:
        low, high = high, low
    width = high - low
    width_atr = width / atr if atr else None
    return {
        "type": kind,
        "low": _round(low),
        "high": _round(high),
        "mid": _round((low + high) / 2.0),
        "widthPct": _round(width / price * 100.0, 2),
        "widthAtr": _round(width_atr, 2),
        "widthOk": bool(width_atr is not None and width_atr <= ZONE_MAX_WIDTH_ATR),
        "distPct": _round(_pct_change(low, price) if kind == "R" else _pct_change(high, price), 2),
        "touches": int(touches or 0),
        "ageBars": age,
        "source": source,
        "state": "aktiv",
    }


def compute_ema_levels(stock, hist=None):
    closes = _series(hist, "Close") or [_num(x) for x in (stock.get("history") or []) if _num(x) is not None]
    bars = int(stock.get("historyBars") or len(closes) or 0)
    levels = {}
    for period in (20, 50, 100, 200):
        value = _ema(closes, period) if bars >= period and len(closes) >= min(period, 60) else None
        # The 60-close frontend history cannot reconstruct a true EMA100/200.
        if hist is None and period > 60:
            value = _num(stock.get("sma200")) if period == 200 and bars >= 200 else None
            levels[f"ema{period}"] = {"value": _round(value), "available": value is not None,
                                      "proxy": "SMA200" if value is not None else None}
        else:
            levels[f"ema{period}"] = {"value": _round(value), "available": value is not None, "proxy": None}
    price, atr = _num(stock.get("price")) or 0, _num(stock.get("atr14")) or 0
    available = [(name, data["value"]) for name, data in levels.items() if data["value"]]
    clusters = []
    for name, value in available:
        placed = False
        for cluster in clusters:
            tolerance = max(0.75 * atr, price * 0.02)
            if abs(value - cluster["mid"]) <= tolerance:
                cluster["levels"].append(name)
                cluster["low"] = min(cluster["low"], value)
                cluster["high"] = max(cluster["high"], value)
                cluster["mid"] = (cluster["low"] + cluster["high"]) / 2.0
                placed = True
                break
        if not placed:
            clusters.append({"levels": [name], "low": value, "high": value, "mid": value})
    for cluster in clusters:
        cluster["low"], cluster["high"], cluster["mid"] = _round(cluster["low"]), _round(cluster["high"]), _round(cluster["mid"])
        cluster["state"] = "hurdle" if cluster["low"] > price else ("support" if cluster["high"] < price else "inside")
        cluster["distPct"] = _round(_pct_change(cluster["mid"], price), 2)
        cluster["isCluster"] = len(cluster["levels"]) >= 2
    return {"levels": levels, "clusters": clusters}


def _hurdle_source_rank(source):
    """Lower wins: real structure first, gaps/EMA clusters are context."""
    text = str(source or "")
    if text.startswith("EMA-Cluster"):
        return 3
    if text.startswith("Gap"):
        return 2
    if text in ("20T-Hoch", "60T-Hoch", "52W-Hoch", "3-Jahres-Hoch", "Allzeithoch", "Mehrjahres-/Allzeithoch"):
        return 1
    return 0


def _candidate_hurdles(stock, hist, ema_info):
    price, atr = _num(stock.get("price")) or 0, _num(stock.get("atr14")) or 0
    candidates = []
    highs, closes = _series(hist, "High"), _series(hist, "Close")
    if highs:
        pivots, tail_len = _pivot_levels(highs, "high", k=5, lookback=250)
        tolerance = max(PIVOT_CLUSTER_TOL_ATR * atr, price * PIVOT_CLUSTER_TOL_PCT / 100.0)
        used = set()
        for level, index in pivots:
            if index in used:
                continue
            group = [(p, i) for p, i in pivots if abs(p - level) <= tolerance]
            for _, i in group:
                used.add(i)
            touches = _independent_touches([i for _, i in group])
            zone = _zone_dict(min(p for p, _ in group), max(p for p, _ in group), price, atr,
                              touches=touches, age=tail_len - 1 - max(i for _, i in group),
                              source="Pivot-Hochs", kind="R")
            if zone:
                # A single pivot still needs a tradable zone width.
                if zone["high"] - zone["low"] < 0.35 * atr:
                    zone = _zone_dict(level - 0.2 * atr, level + 0.2 * atr, price, atr,
                                      touches=touches, age=zone["ageBars"], source="Pivot-Hoch", kind="R")
                candidates.append(zone)
        for label, lookback in (("20T-Hoch", 20), ("60T-Hoch", 60), ("52W-Hoch", 252)):
            prior_highs = highs[:-1]  # today's high is not its own hurdle
            if len(prior_highs) >= min(lookback, 20):
                window = prior_highs[-lookback:]
                level = max(window)
                age = len(window) - 1 - max(range(len(window)), key=lambda i: window[i])
                zone = _zone_dict(level - 0.2 * atr, level + 0.2 * atr, price, atr,
                                  touches=1, age=age, source=label, kind="R")
                if zone:
                    candidates.append(zone)
    for zone in stock.get("srZones") or []:
        if zone.get("type") in ("R", "I"):
            item = _zone_dict(zone.get("low"), zone.get("high"), price, atr,
                              touches=zone.get("touches"), age=zone.get("age"),
                              source="SR-Zone" if zone.get("type") == "R" else "Innenzone / nahe Ausbruchszone", kind="R")
            if item:
                candidates.append(item)
    for gap in stock.get("gapZones") or []:
        if gap.get("type") == "gap_down":
            item = _zone_dict(gap.get("low"), gap.get("high"), price, atr,
                              touches=2, age=gap.get("age"), source="Gap-Hürde", kind="R")
            if item:
                candidates.append(item)
    for zone in stock.get("weeklyZones") or []:
        if zone.get("type") == "R" and _num(zone.get("price")):
            level = _num(zone["price"])
            candidates.append(_zone_dict(level - 0.2 * atr, level + 0.2 * atr, price, atr,
                                         touches=2, source="Wochenzone", kind="R"))
    for label, level in (("52W-Hoch", stock.get("prevHigh252") or stock.get("high52w")),
                         ("3-Jahres-Hoch", stock.get("high3yPrice")),
                         ("Allzeithoch", stock.get("athPrice") if stock.get("athAvailable") else None)):
        level = _num(level)
        if level:
            candidates.append(_zone_dict(level - 0.2 * atr, level + 0.2 * atr, price, atr,
                                         touches=1, source=label, kind="R"))
    for cluster in ema_info.get("clusters", []):
        if cluster["state"] in ("hurdle", "inside") and cluster["isCluster"]:
            candidates.append(_zone_dict(cluster["low"] - 0.2 * atr, cluster["high"] + 0.2 * atr, price, atr,
                                         touches=len(cluster["levels"]), source="EMA-Cluster " + "/".join(cluster["levels"]), kind="R"))
    # Deduplicate near-identical zones, preferring more touches / narrower width.
    candidates = [c for c in candidates if c and c["high"] >= price * 0.97 and c["low"] <= price * (1 + HURDLE_MAX_DIST_PCT / 100.0)]
    # A surpassed lookback high is no longer a hurdle. Real structure/gap/
    # weekly/pivot zones stay available just below price so a fresh breakout
    # can be labelled unconfirmed/confirmed; EMA clusters are confluence.
    candidates = [c for c in candidates if not (
        c.get("source") in ("20T-Hoch", "60T-Hoch", "52W-Hoch") and c["high"] <= price
    )]
    # P0: annotate priority/width, then drop zones that are too wide to be a
    # tradable hurdle (they stay visible in srZonesEnriched, just not here).
    for candidate in candidates:
        candidate["sourceRank"] = _hurdle_source_rank(candidate.get("source"))
        candidate["hurdleWidthAtr"] = candidate.get("widthAtr")
    candidates = [c for c in candidates
                  if c.get("widthAtr") is None or c["widthAtr"] <= ZONE_MAX_WIDTH_ATR]

    def _just_broken(zone):
        # A break by less than the zone padding (0.2 ATR) is still price
        # sitting on the zone, not a break: the next hurdle above wins.
        return bool(
            atr and zone["high"] < price
            and 0.2 * atr <= (price - zone["high"]) <= HURDLE_JUST_BROKEN_MAX_ATR * atr
            and zone.get("sourceRank", 9) <= 1
        )

    def _barely_broken_pivot(zone):
        return bool(
            atr and str(zone.get("source") or "").startswith("Pivot")
            and zone["high"] < price
            and (price - zone["high"]) <= BARELY_BROKEN_PIVOT_MAX_ATR * atr
        )

    # P1: an unbroken resistance with several touches beats a pivot that
    # price has only barely cleared. A farther just-broken pivot can still
    # stay the confirmation hurdle when no such resistance sits above price.
    multi_touch_above = [
        z for z in candidates
        if z.get("low") is not None and z["low"] > price
        and int(z.get("touches") or 0) >= MULTI_TOUCH_RESISTANCE_MIN_TOUCHES
        and z.get("sourceRank", 9) == 0
    ]
    barely_broken_pivot = any(_barely_broken_pivot(z) for z in candidates)
    prefer_unbroken_resistance = bool(multi_touch_above and barely_broken_pivot)

    candidates.sort(key=lambda z: (
        0 if (prefer_unbroken_resistance and z in multi_touch_above) else 1,
        0 if _just_broken(z) and not prefer_unbroken_resistance else 1,
        z.get("sourceRank", 9), 0 if z["high"] > price else 1,
        abs(z["low"] - price), -z["touches"],
        z["widthAtr"] if z["widthAtr"] is not None else 99,
    ))
    deduped = []
    for candidate in candidates:
        if any(abs(candidate["mid"] / existing["mid"] - 1.0) <= 0.01 for existing in deduped):
            continue
        deduped.append(candidate)
    return deduped[:6]


def _support_candidates(stock, hist, ema_info):
    price, atr = _num(stock.get("price")) or 0, _num(stock.get("atr14")) or 0
    candidates = []
    for zone in stock.get("srZones") or []:
        if zone.get("type") in ("S", "I"):
            item = _zone_dict(zone.get("low"), zone.get("high"), price, atr,
                              touches=zone.get("touches"), age=zone.get("age"), source="SR-Support", kind="S")
            if item and item["widthOk"]:
                candidates.append(item)
    for gap in stock.get("gapZones") or []:
        if gap.get("type") == "gap_up":
            item = _zone_dict(gap.get("low"), gap.get("high"), price, atr,
                              touches=1, age=gap.get("age"), source="offene Gap-Zone", kind="S")
            if item:
                candidates.append(item)
    for zone in stock.get("weeklyZones") or []:
        if zone.get("type") == "S" and _num(zone.get("price")):
            level = _num(zone["price"])
            candidates.append(_zone_dict(level - 0.2 * atr, level + 0.2 * atr, price, atr,
                                         touches=2, source="Wochen-Support", kind="S"))
    for cluster in ema_info.get("clusters", []):
        if cluster["state"] in ("support", "inside"):
            candidates.append(_zone_dict(cluster["low"], cluster["high"], price, atr,
                                         touches=len(cluster["levels"]), source="EMA-Cluster " + "/".join(cluster["levels"]), kind="S"))
    closes = _series(hist, "Close")
    ema21 = _ema(closes, 21) if closes else None
    if ema21 and ema21 < price:
        candidates.append(_zone_dict(ema21 - 0.25 * atr, ema21 + 0.25 * atr, price, atr,
                                     touches=1, source="EMA21", kind="S"))
    candidates = [c for c in candidates if c and c["high"] <= price * 1.01 and c["low"] >= price * (1 - PULLBACK_MAX_DIST_PCT / 100.0)]
    candidates.sort(key=lambda z: z["high"], reverse=True)
    deduped = []
    for candidate in candidates:
        if any(abs(candidate["mid"] / existing["mid"] - 1.0) <= 0.01 for existing in deduped):
            continue
        deduped.append(candidate)
    return deduped[:6]


def _parse_day(value):
    try:
        return datetime.strptime(str(value)[:10], "%Y-%m-%d").date()
    except Exception:
        return None


def _week_friday(day):
    return day + timedelta(days=(4 - day.weekday()) % 7)


def _calendar_weekly_bars(dates, closes, highs, lows):
    """Group daily bars into calendar weeks ending Friday."""
    if not dates or len(dates) != len(closes):
        return [], [], []
    buckets = []
    current_key = None
    bucket = []
    for idx, raw in enumerate(dates):
        day = _parse_day(raw)
        if day is None or idx >= len(closes):
            continue
        key = _week_friday(day)
        high = highs[idx] if idx < len(highs) else closes[idx]
        low = lows[idx] if idx < len(lows) else closes[idx]
        if current_key is None:
            current_key = key
        if key != current_key:
            buckets.append(bucket)
            bucket = []
            current_key = key
        bucket.append((closes[idx], high, low))
    if bucket:
        buckets.append(bucket)
    weekly_close = [item[-1][0] for item in buckets if item]
    weekly_high = [max(row[1] for row in item) for item in buckets if item]
    weekly_low = [min(row[2] for row in item) for item in buckets if item]
    return weekly_close, weekly_high, weekly_low


def _calendar_monthly_closes(dates, closes):
    if not dates or len(dates) != len(closes):
        return []
    buckets = []
    current_key = None
    last = None
    for idx, raw in enumerate(dates):
        day = _parse_day(raw)
        if day is None:
            continue
        key = (day.year, day.month)
        if current_key is None:
            current_key = key
        if key != current_key:
            if last is not None:
                buckets.append(last)
            current_key = key
        last = closes[idx]
    if last is not None:
        buckets.append(last)
    return buckets


def _weekly_monthly_marks(stock, hist):
    price = _num(stock.get("price")) or 0
    closes, highs, lows = _series(hist, "Close"), _series(hist, "High"), _series(hist, "Low")
    result = {"weeklyBottom": None, "longTermMarks": [], "longTermRegime": "unbekannt",
              "longTermNote": "Keine ausreichende Wochen-/Monatshistorie."}
    if len(closes) < 120:
        weekly = stock.get("weeklyZones") or []
        result["longTermMarks"] = [{"type": z.get("type"), "price": z.get("price"),
                                    "distPct": z.get("distPct"), "source": "Wochenzone"} for z in weekly]
        return result
    # Calendar weeks end on Friday (W-FRI). Five-bar blocks from series start
    # are not weeks: a Thursday-ending series would mix Friday and Monday.
    dates = _index_dates(hist)
    weekly_close, weekly_high, weekly_low = _calendar_weekly_bars(dates, closes, highs or closes, lows or closes)
    result["weeklyBasis"] = "W-FRI" if weekly_close else None
    monthly_close = _calendar_monthly_closes(dates, closes)
    if len(weekly_close) >= 30:
        recent_lows = weekly_low[-12:]
        higher_lows = len(recent_lows) >= 8 and min(recent_lows[-4:]) > min(recent_lows[:4])
        intermediate_high = max(weekly_high[-12:-1]) if len(weekly_high) > 12 else max(weekly_high[:-1])
        result["weeklyBottom"] = {
            "higherLows": bool(higher_lows),
            "intermediateHigh": _round(intermediate_high),
            "confirmed": bool(higher_lows and weekly_close[-1] > intermediate_high),
            "trigger": f"Wochenschluss über {_round(intermediate_high)}",
        }
        sma40w = _sma(weekly_close, 40)
        if sma40w:
            result["longTermRegime"] = "aufwärts" if weekly_close[-1] > sma40w else "abwärts / defensiv"
            result["longTermNote"] = f"Wochenschluss {'über' if weekly_close[-1] > sma40w else 'unter'} 40-Wochen-Schnitt {_round(sma40w)}."
    marks = []
    for label, values, kind in (("Wochenhoch", weekly_high, "R"), ("Wochen­tief", weekly_low, "S")):
        pivots, _ = _pivot_levels(values, "high" if kind == "R" else "low", k=3, lookback=260)
        levels = [p for p, _ in pivots if (p > price if kind == "R" else p < price)]
        if levels:
            level = min(levels) if kind == "R" else max(levels)
            marks.append({"type": kind, "price": _round(level), "distPct": _round(_pct_change(level, price), 1), "source": label})
    if highs and lows:
        high, low = max(highs), min(lows)
        for ratio in (0.382, 0.5, 0.618):
            level = high - ratio * (high - low)
            if abs(_pct_change(level, price) or 999) <= 35:
                marks.append({"type": "R" if level > price else "S", "price": _round(level),
                              "distPct": _round(_pct_change(level, price), 1),
                              "source": f"Langfrist-Retracement {int(ratio * 100)} %"})
    result["longTermMarks"] = sorted(marks, key=lambda x: abs(x["distPct"] or 999))[:6]
    return result


def _base_breakout(stock, hist, hurdle):
    closes, highs, lows, volumes = (_series(hist, "Close"), _series(hist, "High"),
                                    _series(hist, "Low"), _series(hist, "Volume"))
    price, atr = _num(stock.get("price")) or 0, _num(stock.get("atr14")) or 0
    ret20 = _num(stock.get("ret20d"))
    if ret20 is None and len(closes) > 20:
        ret20 = _pct_change(closes[-1], closes[-21])
    ema21 = _ema(closes, 21) if closes else None
    dist_ema21_atr = (price - ema21) / atr if ema21 and atr else None
    extended = bool(
        (ret20 is not None and ret20 >= EXTENDED_RET20_PCT)
        or (dist_ema21_atr is not None and dist_ema21_atr >= EXTENDED_EMA21_ATR and (_num(stock.get("rsi")) or 0) >= EXTENDED_RSI_MIN)
        or ((_num(stock.get("distBuyZone1Pct")) or 0) >= 20 and (_num(stock.get("rsi")) or 0) >= EXTENDED_RSI_MIN)
    )
    base = {"detected": False, "state": "keine Basis erkannt", "extended": extended,
            "ret20Pct": _round(ret20, 1), "distEma21Atr": _round(dist_ema21_atr, 2)}
    if len(closes) >= 45:
        prior_high = max(highs[-45:-5]) if highs else max(closes[-45:-5])
        prior_low = min(lows[-45:-5]) if lows else min(closes[-45:-5])
        range_pct = _pct_change(prior_high, prior_low)
        vol_recent = sum(volumes[-5:]) / 5 if len(volumes) >= 25 else None
        vol_prior = sum(volumes[-25:-5]) / 20 if len(volumes) >= 25 else None
        vol_build = vol_recent / vol_prior if vol_recent and vol_prior else None
        near = hurdle and abs(hurdle["low"] / price - 1.0) * 100 <= BASE_NEAR_HURDLE_PCT
        detected = bool(range_pct is not None and range_pct <= BASE_MAX_RANGE_PCT and (near or stock.get("buildupLevel")))
        base.update({
            "detected": detected,
            "baseLow": _round(prior_low), "baseHigh": _round(prior_high),
            "rangePct": _round(range_pct, 1), "volumeBuildRatio": _round(vol_build, 2),
            "state": "extended nach Basis-Ausbruch" if extended else ("Basis vor Hürde" if detected else "keine enge Basis"),
        })
    elif stock.get("buildupLevel"):
        base.update({"detected": True, "state": "Aufbau/Kompression erkannt",
                     "baseHigh": _num(stock.get("buildupPivot"))})
    return base


def _target_ladder(stock, entry, direction=1):
    price = _num(stock.get("price")) or 0
    raw = []
    if direction > 0:
        for zone in stock.get("srZones") or []:
            if zone.get("type") == "R" and _num(zone.get("high")):
                raw.append(("Struktur-Hürde", _num(zone["high"]), "structure"))
        for zone in stock.get("weeklyZones") or []:
            if zone.get("type") == "R" and _num(zone.get("price")):
                raw.append(("Wochenzone", _num(zone["price"]), "structure"))
        for gap in stock.get("gapZones") or []:
            if gap.get("type") == "gap_down" and _num(gap.get("high")):
                raw.append(("Gap-Zone", _num(gap["high"]), "structure"))
        for label, value in (("52W-Hoch", stock.get("prevHigh252") or stock.get("high52w")),
                             ("3-Jahres-Hoch", stock.get("high3yPrice")),
                             ("Allzeithoch", stock.get("athPrice") if stock.get("athAvailable") else None)):
            if _num(value):
                raw.append((label, _num(value), "structure"))
        for label, value in (("Analysten-Mittel (Kontext)", stock.get("targetMean")),
                             ("Analysten-Hoch (Kontext)", stock.get("targetHigh"))):
            if _num(value):
                raw.append((label, _num(value), "analyst_context"))
        raw = [x for x in raw if x[1] > max(entry, price) * 1.005 and (x[2] != "structure" or x[1] <= entry * (1 + TARGET_MAX_DIST_PCT / 100.0))]
        raw.sort(key=lambda x: (x[2] != "structure", x[1]))
        # Structure targets first in price order; analyst context only after
        # structure, and only above the highest structure target, so a
        # context value can never appear as a smaller "Ziel 2".
        structure = sorted([x for x in raw if x[2] == "structure"], key=lambda x: x[1])
        analyst = sorted([x for x in raw if x[2] != "structure"], key=lambda x: x[1])
        if structure:
            analyst = [x for x in analyst if x[1] > structure[-1][1]]
        ordered = structure + analyst
    else:
        for zone in stock.get("srZones") or []:
            if zone.get("type") == "S" and _num(zone.get("low")):
                raw.append(("Struktur-Support", _num(zone["low"]), "structure"))
        for zone in stock.get("weeklyZones") or []:
            if zone.get("type") == "S" and _num(zone.get("price")):
                raw.append(("Wochen-Support", _num(zone["price"]), "structure"))
        if _num(stock.get("shortTargetMid")):
            raw.append(("Short-Zielzone", _num(stock["shortTargetMid"]), "structure"))
        ordered = sorted([x for x in raw if x[1] < min(entry, price) * 0.995 and x[1] >= entry * (1 - TARGET_MAX_DIST_PCT / 100.0)], key=lambda x: x[1], reverse=True)
    analyst_high = _num(stock.get("targetHigh"))
    ladder = []
    for label, value, kind in ordered:
        if any(abs(value / item["price"] - 1.0) <= 0.01 for item in ladder):
            continue
        ladder.append({
            "label": label,
            "price": _round(value),
            "distPct": _round(_pct_change(value, price), 1),
            "kind": kind,
            "isContextOnly": kind != "structure",
            # P0: a structure target above the analyst high is allowed only
            # as labelled structure, never silently as a normal target.
            "aboveAnalystHigh": bool(
                kind == "structure" and analyst_high is not None and value > analyst_high
            ),
        })
        if len(ladder) >= 4:
            break
    return ladder


def _crv(entry, stop, target, direction=1):
    if entry is None or stop is None or target is None:
        return None
    risk = (entry - stop) * direction
    reward = (target - entry) * direction
    return reward / risk if risk > 0 and reward > 0 else None


def home_market_for_stock(stock):
    """Home market from ticker suffix, then currency.

    Mapped suffixes win over a stored homeMarket, so a stale US mark on
    .KS/.KQ/.AX/.HK cannot keep the US calendar. Unmapped suffixes and
    currencies outside US_FALLBACK_CURRENCIES are UNKNOWN: calendarFallback
    stays true and the market is not treated as open.
    """
    ticker = str(stock.get("ticker") or "").upper()
    if "." in ticker:
        suffix = ticker.rsplit(".", 1)[-1]
        if suffix in MARKET_SUFFIXES:
            return MARKET_SUFFIXES[suffix]
        return "UNKNOWN"
    explicit = str(stock.get("homeMarket") or stock.get("market") or "").upper()
    if explicit in MARKET_HOLIDAYS or explicit == "UNKNOWN":
        # Explicit US is kept only for unsuffixed listings. A stored US mark
        # must not override a mapped suffix; that case returned above.
        if explicit != "US":
            return explicit
    currency = str(stock.get("currency") or "").upper()
    if currency == "EUR":
        return "EU"
    if currency == "KRW":
        return "KR"
    if currency == "HKD":
        return "HK"
    if currency == "AUD":
        return "AU"
    if currency == "SEK":
        return "EU"
    if currency in US_FALLBACK_CURRENCIES or not currency:
        return "US"
    return "UNKNOWN"


def market_status(market, now=None):
    """Trading-day calendar check (weekend/holiday); intraday hours are not gated."""
    moment = now or datetime.now(timezone.utc)
    if getattr(moment, "tzinfo", None) is None and hasattr(moment, "replace"):
        moment = moment.replace(tzinfo=timezone.utc)
    market = str(market or "US").upper()
    # Trading-day checks keep the calendar date of the supplied timestamp.
    # Session-open checks convert to the exchange timezone separately.
    day = moment.date() if hasattr(moment, "date") else datetime.now(timezone.utc).date()
    calendar_known = market in MARKET_HOLIDAYS
    is_holiday = day.isoformat() in MARKET_HOLIDAYS.get(market, set())
    is_weekend = day.weekday() >= 5
    trading_day = bool(calendar_known and not is_weekend and not is_holiday)
    reason = "Kalender unbekannt" if not calendar_known else (
        "Wochenende" if is_weekend else ("Feiertag" if is_holiday else "Handelstag")
    )
    return {
        "market": market, "date": day.isoformat(),
        "open": trading_day,
        "reason": reason,
        "calendarKnown": calendar_known,
        "calendarFallback": not calendar_known,
    }


def market_session_state(market, now=None):
    """Whether the cash session is open right now, plus elapsed session fraction."""
    moment = now or datetime.now(timezone.utc)
    if getattr(moment, "tzinfo", None) is None:
        moment = moment.replace(tzinfo=timezone.utc)
    status = market_status(market, now=moment)
    session = MARKET_SESSIONS.get(str(market or "").upper())
    if not session or not status["open"]:
        return {"sessionOpen": False, "progress": 1.0 if status["open"] else 0.0,
                "localDate": status["date"], "calendarKnown": status["calendarKnown"]}
    tz_name, oh, om, ch, cm = session
    local = moment.astimezone(ZoneInfo(tz_name))
    start = local.replace(hour=oh, minute=om, second=0, microsecond=0)
    end = local.replace(hour=ch, minute=cm, second=0, microsecond=0)
    if local < start or local >= end:
        return {"sessionOpen": False, "progress": 1.0 if local >= end else 0.0,
                "localDate": local.date().isoformat(), "calendarKnown": True}
    span = max((end - start).total_seconds(), 1.0)
    progress = min(1.0, max(0.0, (local - start).total_seconds() / span))
    return {"sessionOpen": True, "progress": progress,
            "localDate": local.date().isoformat(), "calendarKnown": True}


def last_bar_is_incomplete(stock, now=None):
    """Running daily candle while the home-market cash session is still open."""
    if stock.get("lastBarIncomplete") is True:
        return True
    if stock.get("lastBarIncomplete") is False and stock.get("lastBarDate"):
        # Explicit completed mark from score_stock wins when the session flag was computed.
        session = market_session_state(home_market_for_stock(stock), now=now)
        last_bar = str(stock.get("lastBarDate") or "")[:10]
        return bool(session["sessionOpen"] and last_bar and last_bar == session["localDate"])
    session = market_session_state(home_market_for_stock(stock), now=now)
    last_bar = str(stock.get("lastBarDate") or "")[:10]
    return bool(session["sessionOpen"] and last_bar and last_bar == session["localDate"])


def trade_action(stock):
    """Single action vocabulary for Telegram, alerts, table and modal.

    handeln only when the decision box is actionable. Green only when that
    is true and price is inside the entry zone or at most
    ACTION_GREEN_MAX_ATR_ABOVE_ZONE ATR above it. Missing decisionBox is
    Legacy and never a plan.
    """
    stock = stock or {}
    box = stock.get("decisionBox") if isinstance(stock.get("decisionBox"), dict) else None
    if not box:
        return {
            "action": "kein Trade",
            "label": "Legacy, kein Plan",
            "green": False,
            "legacy": True,
            "reason": "Keine decisionBox",
        }
    state = str(box.get("setupState") or stock.get("setupState") or "")
    decision = str(box.get("decision") or "")
    price = _num(stock.get("price"))
    atr = _num(stock.get("atr14")) or 0.0
    lo, hi = _num(box.get("entryZoneLow")), _num(box.get("entryZoneHigh"))
    direction = str(box.get("direction") or "long")
    in_or_near = False
    if price is not None and lo is not None and hi is not None:
        if direction == "short":
            floor = lo - ACTION_GREEN_MAX_ATR_ABOVE_ZONE * atr
            in_or_near = floor <= price <= hi
        else:
            cap = hi + ACTION_GREEN_MAX_ATR_ABOVE_ZONE * atr
            in_or_near = lo <= price <= cap
    if state in ("extended", "fehlausbruch") or decision.startswith("Kein Trade"):
        action = "kein Trade"
    elif box.get("actionable") and not (box.get("blockers") or []):
        action = "handeln"
    else:
        action = "warten"
    green = bool(action == "handeln" and box.get("actionable") and in_or_near)
    label = {"handeln": "Handeln", "warten": "Warten", "kein Trade": "Kein Trade"}[action]
    return {
        "action": action,
        "label": label,
        "green": green,
        "legacy": False,
        "reason": decision or label,
    }


def long_stop_below_invalidation(entry_low, invalidation, swing_stop, atr):
    """Long invariant: stop < invalidation <= entry_low.

    stop = min(swingStructStop, entry_low - buffer), then forced strictly
    below invalidation when a buffer is available.
    """
    entry_low = _num(entry_low)
    invalidation = _num(invalidation)
    swing_stop = _num(swing_stop)
    atr = _num(atr) or 0.0
    if entry_low is None:
        return None, invalidation
    if invalidation is None or invalidation > entry_low:
        invalidation = entry_low
    buffer = STOP_STRUCTURE_BUFFER_ATR * atr if atr else 0.0
    candidates = []
    if swing_stop is not None:
        candidates.append(swing_stop)
    if buffer:
        candidates.append(entry_low - buffer)
    stop = min(candidates) if candidates else None
    if stop is not None and invalidation is not None and stop >= invalidation:
        stop = invalidation - (buffer if buffer else max(abs(invalidation) * 0.001, 0.01))
    return stop, invalidation


def shares_blocked_reason(stock):
    currency = str((stock or {}).get("currency") or "").upper()
    if currency not in SHARE_CURRENCIES:
        return "Stückzahl nicht berechenbar"
    if currency != "EUR" and (stock or {}).get("fxToEur") is None and (stock or {}).get("fxBlocked"):
        return "Stückzahl nicht berechenbar"
    return None


def build_data_freshness_by_market(results, now=None):
    """Per-market freshness from each stock's lastBarDate (additive summary)."""
    moment = now or datetime.now(timezone.utc)
    today = moment.date() if hasattr(moment, "date") else datetime.now(timezone.utc).date()
    output = {}
    for stock in results or []:
        market = home_market_for_stock(stock)
        row = output.setdefault(market, {"market": market, "count": 0, "fresh": 0,
                                         "stale": 0, "latestLastBarDate": None})
        row["count"] += 1
        last_bar = str(stock.get("lastBarDate") or "")[:10]
        if last_bar:
            row["latestLastBarDate"] = max(row["latestLastBarDate"] or "", last_bar)
            try:
                age = (today - datetime.strptime(last_bar, "%Y-%m-%d").date()).days
            except Exception:
                age = None
            if age is not None and age <= MARKET_FRESH_MAX_CALENDAR_DAYS:
                row["fresh"] += 1
            else:
                row["stale"] += 1
        else:
            row["stale"] += 1
    for row in output.values():
        row["isFresh"] = bool(row["count"] and row["stale"] == 0)
    return output


def _halten_intact_trend(stock):
    """Intact uptrend that can host a pullback even when rating is halten."""
    status = str(stock.get("status") or "")
    price = _num(stock.get("price"))
    sma50 = _num(stock.get("sma50"))
    sma200 = _num(stock.get("sma200"))
    if status in ("Klarer Abwärtstrend", "Korrektur / Abwärtstrend"):
        return False
    if status in ("Starker Aufwärtstrend", "Gesunder Rücksetzer", "Erster Ausbruch", "Trend-Fortsetzung"):
        return True
    if price and sma50 and price > sma50 and (sma200 is None or price > sma200) and stock.get("sma50Rising"):
        return True
    return False


def _halten_pullback_active(stock, price):
    if str(stock.get("rating") or "") != "halten" or not _halten_intact_trend(stock):
        return False
    lo = _num(stock.get("pullbackZoneLow"))
    hi = _num(stock.get("pullbackZoneHigh"))
    if lo and hi and lo <= price <= hi:
        return True
    return False


def enrich_stock_decision(stock, hist=None, regime=None, data_as_of=None, now=None):
    """Add setup state, structure fields and decisionBox to one stock dict."""
    price = _num(stock.get("price")) or 0
    atr = _num(stock.get("atr14")) or 0
    closes = _series(hist, "Close")
    volumes = _series(hist, "Volume")
    incomplete_bar = last_bar_is_incomplete(stock, now=now)
    stock["lastBarIncomplete"] = bool(incomplete_bar)
    confirm_closes = closes[:-1] if incomplete_bar and len(closes) >= 2 else closes
    confirm_volumes = volumes[:-1] if incomplete_bar and len(volumes) >= 2 else volumes
    ema_info = compute_ema_levels(stock, hist)
    hurdles = _candidate_hurdles(stock, hist, ema_info)
    supports = _support_candidates(stock, hist, ema_info)
    hurdle = hurdles[0] if hurdles else None
    support = supports[0] if supports else None
    longterm = _weekly_monthly_marks(stock, hist)
    base = _base_breakout(stock, hist, hurdle)
    catalyst = assess_stock_catalyst(stock, now=now)
    home_market = home_market_for_stock(stock)
    mkt_status = market_status(home_market, now=now)

    # Enrich legacy SR zones without removing or renaming any legacy field.
    enriched_zones = []
    for zone in stock.get("srZones") or []:
        item = dict(zone)
        width_atr = ((_num(zone.get("high")) or 0) - (_num(zone.get("low")) or 0)) / atr if atr else None
        item["widthAtr"] = _round(width_atr, 2)
        item["widthOk"] = bool(width_atr is not None and width_atr <= ZONE_MAX_WIDTH_ATR)
        item["decisionUsable"] = bool(item["widthOk"] and int(zone.get("touches") or 0) >= 2)
        enriched_zones.append(item)
    stock["srZonesEnriched"] = enriched_zones
    stock["emaLevels"] = ema_info["levels"]
    stock["emaClusters"] = ema_info["clusters"]
    stock["nearBreakoutZone"] = hurdle
    stock["hurdleWidthAtr"] = hurdle.get("widthAtr") if hurdle else None
    stock["hurdleSourceRank"] = hurdle.get("sourceRank") if hurdle else None
    stock["nearSupportZone"] = support
    stock["weeklyBottom"] = longterm["weeklyBottom"]
    stock["weeklyBasis"] = longterm.get("weeklyBasis")
    stock["longTermMarks"] = longterm["longTermMarks"]
    stock["longTermRegime"] = longterm["longTermRegime"]
    stock["longTermNote"] = longterm["longTermNote"]
    stock["baseBreakout"] = base
    stock["catalystAssessment"] = catalyst
    stock["catalystStrength"] = catalyst["strength"]
    stock["catalystDirection"] = catalyst["direction"]
    stock["catalystCategory"] = catalyst["category"]

    gap_pullback = any(
        gap.get("type") == "gap_up" and _num(gap.get("high")) and _num(gap["high"]) < price
        and int(gap.get("age") or 999) <= 20
        for gap in stock.get("gapZones") or []
    )
    rsi = _num(stock.get("rsi")) or 0
    extended = bool(base["extended"] or stock.get("extended") or (gap_pullback and rsi >= EXTENDED_RSI_MIN))
    stock["extendedGeneral"] = extended
    if extended:
        stock["extended"] = True
    pullback_zone = None
    if support and support["high"] < price:
        pullback_zone = {"low": support["low"], "high": support["high"], "source": support["source"]}
        if stock.get("pullbackZoneLow") is None:
            stock["pullbackZoneLow"] = support["low"]
            stock["pullbackZoneHigh"] = support["high"]

    vol_ratio = _num(stock.get("volRatioCompleted") if incomplete_bar else stock.get("volRatio")) or 0
    if incomplete_bar and stock.get("volRatioCompleted") is None and confirm_volumes and len(confirm_volumes) >= 2:
        avg_vol = sum(confirm_volumes[-21:-1]) / max(1, len(confirm_volumes[-21:-1]))
        vol_ratio = (confirm_volumes[-1] / avg_vol) if avg_vol else 0
    breakout_state = None
    confirm_price = confirm_closes[-1] if incomplete_bar and confirm_closes else price
    if hurdle:
        if confirm_price < hurdle["low"]:
            breakout_state = "vor_huerde"
        elif confirm_price <= hurdle["high"]:
            breakout_state = "ausbruch_unbestaetigt"
        else:
            recent_closes = confirm_closes[-BREAKOUT_CONFIRM_CLOSES:] if confirm_closes else [confirm_price]
            # A running daily candle never confirms a breakout.
            confirmed = (not incomplete_bar) and bool(
                vol_ratio >= BREAKOUT_VOLUME_RATIO_MIN
                or (len(recent_closes) >= 2 and all(x > hurdle["high"] for x in recent_closes))
            )
            breakout_state = "ausbruch_bestaetigt" if confirmed else "ausbruch_unbestaetigt"
        if confirm_closes and len(confirm_closes) >= 6 and max(confirm_closes[-6:-1]) > hurdle["high"] and confirm_price < hurdle["low"]:
            breakout_state = "fehlausbruch"

    if stock.get("isShortCandidate"):
        state = "failed_reclaim_short" if stock.get("shortSetup") == "Failed-Reclaim-Short" else "short_kandidat"
    elif stock.get("retestState") == "aktiv" or _halten_pullback_active(stock, price):
        state = "pullback_aktiv"
    elif gap_pullback and rsi >= EXTENDED_RSI_MIN:
        state = "extended"
    elif extended and hurdle and (_num(stock.get("ret20d")) or 0) >= 60 and not stock.get("shortHistory"):
        state = "extended"
    elif (hurdle and price < hurdle["low"] and not base["detected"]
          and stock.get("buildupLevel") in ("Aufgeladen", "Aufbau")):
        # Compression in front of the hurdle is the box watch; the loose
        # fehlausbruch close-window must not pre-empt it.
        state = "box_ausbruch_watch"
    elif breakout_state == "fehlausbruch":
        state = "fehlausbruch"
    elif breakout_state == "ausbruch_bestaetigt":
        state = breakout_state
    elif stock.get("reclaimSma50") or stock.get("reclaimSma200"):
        state = "rueckeroberung"
    elif stock.get("retestState") == "wartend":
        state = "retest_watch"
    elif breakout_state == "ausbruch_unbestaetigt":
        state = breakout_state
    elif (longterm["weeklyBottom"] and longterm["weeklyBottom"].get("higherLows")
          and (longterm["weeklyBottom"].get("confirmed") or not hurdle)):
        # P0: a confirmed weekly bottom (or one without a nearer hurdle) is
        # its own state, not a footnote under the next daily hurdle.
        state = "bodenbildung"
    elif hurdle and breakout_state == "vor_huerde":
        if base["detected"]:
            state = "basis_aufbau"
        elif stock.get("buildupLevel") in ("Aufgeladen", "Aufbau"):
            # P0: compression in front of a hurdle without a detected base
            # is the box/flag watch, so the state stays reachable.
            state = "box_ausbruch_watch"
        else:
            state = "vor_huerde"
    elif extended:
        state = "extended"
    elif longterm["weeklyBottom"] and longterm["weeklyBottom"].get("higherLows"):
        state = "bodenbildung"
    elif stock.get("buildupLevel") in ("Aufgeladen", "Aufbau"):
        state = "box_ausbruch_watch"
    elif pullback_zone and (gap_pullback or stock.get("roleReversal") or stock.get("retestState") == "wartend" or _halten_intact_trend(stock)):
        state = "retest_watch"
    elif stock.get("retestState") == "wartend":
        state = "retest_watch"
    else:
        state = "beobachtung"

    direction = -1 if state in ("short_kandidat", "failed_reclaim_short") else 1
    entry_low = entry_high = entry_ref = trigger = invalidation = stop = None
    confirmation = "fehlt"
    conversion = None
    if direction < 0:
        entry_low, entry_high = _num(stock.get("shortZone1Low")), _num(stock.get("shortZone1High"))
        entry_ref = _num(stock.get("shortZone1Mid")) or ((entry_low + entry_high) / 2 if entry_low and entry_high else price)
        stop = _num(stock.get("shortStop"))
        invalidation = stop
        trigger = f"Rücklauf in Short-Zone {entry_low}–{entry_high} und schwacher Schluss"
        confirmation = "vorhanden" if price >= (entry_low or price) else "fehlt: Rücklauf in die Short-Zone"
        conversion = trigger
    elif state == "extended":
        if pullback_zone:
            entry_low, entry_high = pullback_zone["low"], pullback_zone["high"]
            entry_ref = (entry_low + entry_high) / 2
            invalidation = entry_low
            stop = entry_low - STOP_STRUCTURE_BUFFER_ATR * atr if atr else None
        trigger = "Pullback an Struktur und starker Schluss / Reclaim"
        conversion = trigger
    elif state in ("pullback_aktiv", "retest_watch"):
        if _num(stock.get("pullbackZoneLow")) and _num(stock.get("pullbackZoneHigh")):
            entry_low, entry_high = _num(stock.get("pullbackZoneLow")), _num(stock.get("pullbackZoneHigh"))
        elif pullback_zone:
            entry_low, entry_high = pullback_zone["low"], pullback_zone["high"]
        entry_ref = (entry_low + entry_high) / 2 if entry_low and entry_high else price
        invalidation = entry_low
        stop = entry_low - STOP_STRUCTURE_BUFFER_ATR * atr if entry_low and atr else _num(stock.get("swingStructStop"))
        strong = stock.get("strongCloseCompleted") if incomplete_bar else stock.get("strongClose")
        confirmation = "vorhanden" if state == "pullback_aktiv" and strong and not incomplete_bar else (
            "fehlt: laufende Tageskerze" if incomplete_bar else "fehlt: starker Schluss nach Zonentest"
        )
        trigger = "Starker Schluss nach Test der Pullback-Zone"
        conversion = trigger
    elif state == "rueckeroberung":
        if _num(stock.get("pullbackZoneLow")) and _num(stock.get("pullbackZoneHigh")):
            entry_low, entry_high = _num(stock.get("pullbackZoneLow")), _num(stock.get("pullbackZoneHigh"))
        elif pullback_zone and pullback_zone["high"] >= price * 0.90:
            entry_low, entry_high = pullback_zone["low"], pullback_zone["high"]
        else:
            entry_low, entry_high = _num(stock.get("buyZone1Low")), _num(stock.get("buyZone1High"))
        entry_ref = (entry_low + entry_high) / 2 if entry_low and entry_high else price
        invalidation = entry_low
        stop = _num(stock.get("swingStructStop")) or (entry_low - STOP_STRUCTURE_BUFFER_ATR * atr if entry_low and atr else None)
        trigger = "Reclaim hält über SMA50/200; Einstieg nur nahe der Rückeroberungs-/Pullback-Zone"
        conversion = trigger
    elif hurdle:
        entry_low = entry_high = entry_ref = hurdle["high"]
        trigger = f"Tagesschluss über {hurdle['high']} mit Volumen ≥ {BREAKOUT_VOLUME_RATIO_MIN:.1f}×"
        invalidation = hurdle["low"]
        stop = hurdle["low"] - STOP_STRUCTURE_BUFFER_ATR * atr if atr else None
        if state == "ausbruch_bestaetigt":
            # Confirmed breakout is not a market-price chase. Entry is the
            # hurdle top through a 0.5 ATR retest band; price above that waits.
            entry_low = hurdle["high"]
            entry_high = hurdle["high"] + BREAKOUT_RETEST_ATR * atr if atr else hurdle["high"]
            entry_ref = (entry_low + entry_high) / 2.0
            confirmation = "fehlt: laufende Tageskerze" if incomplete_bar else "vorhanden"
            trigger = "Ausbruch bestätigt; Einstieg nur im Retest Hürdenoberkante bis +0,5 ATR"
            conversion = "Retest hält über Hürdenoberkante"
        elif state == "ausbruch_unbestaetigt":
            confirmation = "fehlt: Tagesschluss und Volumenbestätigung"
            conversion = trigger
        else:
            confirmation = "fehlt: Tagesschluss über Hürde"
            conversion = trigger
    else:
        entry_low, entry_high = _num(stock.get("buyZone1Low")), _num(stock.get("buyZone1High"))
        entry_ref = _num(stock.get("buyZone1Mid")) or price
        stop = _num(stock.get("swingStructStop")) or _num(stock.get("stopLoss"))
        invalidation = entry_low
        trigger = "Klare Struktur/Hürde und Bestätigung abwarten"
        conversion = trigger
        if state == "bodenbildung" and longterm["weeklyBottom"] and longterm["weeklyBottom"].get("trigger"):
            # Weekly bottom without a daily hurdle: the weekly close over
            # the intermediate high is the conversion condition.
            trigger = str(longterm["weeklyBottom"]["trigger"])
            conversion = trigger

    if state == "extended":
        confirmation = "fehlt: Pullback an Struktur und starker Schluss"
    elif state == "rueckeroberung":
        strong = stock.get("strongCloseCompleted") if incomplete_bar else stock.get("strongClose")
        confirmation = "vorhanden" if strong and not incomplete_bar else (
            "fehlt: laufende Tageskerze" if incomplete_bar else "fehlt: starker Schluss nach Rückeroberung"
        )
    elif confirmation == "fehlt":
        confirmation = "fehlt: klare Struktur und Bestätigung"
    # Invalidation stays at the structure; the risk stop is widened to the
    # named minimum ATR distance instead of presenting a noise stop.
    if direction > 0 and entry_ref and stop and atr and entry_ref - stop < STOP_MIN_ATR * atr:
        stop = entry_ref - STOP_MIN_ATR * atr
    if direction < 0 and entry_ref and stop and atr and stop - entry_ref < STOP_MIN_ATR * atr:
        stop = entry_ref + STOP_MIN_ATR * atr
    if direction > 0 and entry_low is None:
        # A long box without a zone still needs stop < invalidation <= entry_low.
        # Use the stored swing structure; do not invent a market-price entry.
        swing = _num(stock.get("swingStructStop"))
        if swing and atr:
            invalidation = swing
            entry_low = swing + STOP_STRUCTURE_BUFFER_ATR * atr
            entry_high = entry_low
            entry_ref = entry_low
            stop = swing - STOP_STRUCTURE_BUFFER_ATR * atr
    if direction > 0:
        stop, invalidation = long_stop_below_invalidation(
            entry_low, invalidation, stock.get("swingStructStop"), atr
        )
        # Minimum distance is measured again after the structural clamp so a
        # widened stop cannot climb back through the invalidation.
        if entry_ref and stop and atr and entry_ref - stop < STOP_MIN_ATR * atr:
            stop = entry_ref - STOP_MIN_ATR * atr
        if stop is not None and invalidation is not None and stop >= invalidation:
            stop = invalidation - (STOP_STRUCTURE_BUFFER_ATR * atr if atr else 0.01)
    ladder = _target_ladder(stock, entry_ref or price, direction=direction)
    structure_targets = [x for x in ladder if not x["isContextOnly"]]
    crv1_raw = _crv(entry_ref, stop, structure_targets[0]["price"], direction) if structure_targets else None
    crv2_raw = _crv(entry_ref, stop, structure_targets[1]["price"], direction) if len(structure_targets) > 1 else None
    # P0: ehrliche Werte ab aktuellem Kurs + benannte Einstiegsbasis.
    crv1_at_price_raw = _crv(price, stop, structure_targets[0]["price"], direction) if structure_targets else None
    entry_basis = "zone_mid" if (entry_low and entry_high and entry_high > entry_low
                                 and entry_ref is not None
                                 and abs(entry_ref - (entry_low + entry_high) / 2) < 1e-9) else "price"
    # Stueckzahl mit dem schlechteren Einstieg (Zonenmitte vs. Kurs):
    # Long = hoeherer Einstieg, Short = niedrigerer Einstieg.
    worse_entry = None
    if entry_ref and price:
        worse_entry = max(entry_ref, price) if direction > 0 else min(entry_ref, price)
    share_block = shares_blocked_reason(stock)
    shares_worse = None if share_block else (
        int(100 // abs(worse_entry - stop)) if worse_entry and stop and abs(worse_entry - stop) > 0 else None
    )
    shares_at_price = None if share_block else (
        int(100 // abs(price - stop)) if price and stop and abs(price - stop) > 0 else None
    )
    stop_dist_atr = abs(entry_ref - stop) / atr if entry_ref and stop and atr else None
    stop_dist_pct = abs(entry_ref - stop) / entry_ref * 100 if entry_ref and stop else None

    blockers = []
    warnings = []
    if stock.get("shortHistory") or int(stock.get("historyBars") or 0) < SHORT_HISTORY_BARS:
        warnings.append(f"Kurze Historie ({stock.get('historyBars')} Kerzen): EMA200/Fundamentaldaten nur eingeschränkt verfügbar")
    if catalyst["negativeHard"]:
        blockers.append("Harter negativer Katalysator")
    conviction = _num(stock.get("conviction_score"))
    if conviction is not None and conviction < ACTIONABLE_MIN_CONVICTION:
        blockers.append(f"Conviction zu niedrig ({conviction:.0f} < {ACTIONABLE_MIN_CONVICTION})")
    funda = _num(stock.get("funda_score"))
    if direction > 0 and funda is not None and funda < ACTIONABLE_MIN_FUNDA_LONG:
        blockers.append(f"Fundamentalqualität zu niedrig ({funda:.0f} < {ACTIONABLE_MIN_FUNDA_LONG})")
    if catalyst["strength"] == "opinion":
        warnings.append("Nur Meinung/Aggregator-News: kein Katalysator-Boost")
    days_earnings = stock.get("daysToEarnings")
    if isinstance(days_earnings, int) and 0 <= days_earnings <= EARNINGS_BLOCK_DAYS:
        blockers.append(f"Earnings in {days_earnings} Tag(en)")
    if (_num(stock.get("dataQuality")) or 0) < DATA_QUALITY_MIN_ACTIONABLE:
        blockers.append("Datenqualität zu niedrig")
    last_bar = str(stock.get("lastBarDate") or "")[:10]
    if last_bar:
        try:
            age = ((now or datetime.now(timezone.utc)).date() - datetime.strptime(last_bar, "%Y-%m-%d").date()).days
            if age > DATA_STALE_CALENDAR_DAYS:
                blockers.append(f"Kursdaten veraltet ({age} Kalendertage)")
        except Exception:
            warnings.append("Datenstand der letzten Kerze nicht prüfbar")
    if stop_dist_atr is not None and stop_dist_atr < STOP_MIN_ATR - 1e-9:
        blockers.append(f"Stopp zu eng ({stop_dist_atr:.2f} ATR < {STOP_MIN_ATR:.1f})")
    if stop_dist_atr is not None and stop_dist_atr > STOP_MAX_ATR:
        blockers.append(f"Stopp zu weit ({stop_dist_atr:.2f} ATR > {STOP_MAX_ATR:.1f})")
    if not structure_targets:
        blockers.append("Kein Struktur-Ziel 1")
    elif crv1_raw is None or crv1_raw < CRV_MIN_ACTIONABLE:
        blockers.append(f"CRV Ziel 1 zu schwach ({_round(crv1_raw, 2) if crv1_raw is not None else '—'} < {CRV_MIN_ACTIONABLE})")
    if state == "extended":
        blockers.append("Extended: nicht hinterherlaufen")
    elif extended:
        warnings.append("Kurs ist kurzfristig extended: Trigger/Pullback statt Markt Kauf")
    if confirmation.startswith("fehlt"):
        blockers.append(confirmation)
    if state in ENTRY_ZONE_ACTIONABLE_STATES and entry_low and entry_high:
        if price > entry_high:
            blockers.append("Kurs über Einstiegszone: warten, Limit in der Zone")
        elif price < entry_low:
            blockers.append("Kurs unter Einstiegszone: warten, Limit in der Zone")
    if state == "ausbruch_bestaetigt" and entry_low and entry_high:
        if price > entry_high:
            blockers.append("Kurs über Einstiegszone: warten, Limit in der Zone")
        elif price < entry_low:
            blockers.append("Kurs unter Einstiegszone: warten, Limit in der Zone")
    if incomplete_bar:
        blockers.append("Laufende Tageskerze: Bestätigung erst nach Schluss")
        warnings.append("Tageskerze noch unvollständig, solange der Heimatmarkt offen ist")
    if share_block:
        warnings.append(share_block)
    stale_buy_zone = bool(_num(stock.get("buyZone1High")) and price > _num(stock["buyZone1High"]) * 1.15)
    if stale_buy_zone:
        warnings.append("Legacy-Kaufzone veraltet/weit unter Kurs: Entscheidungsbox nutzt Struktur statt alter Zone")
    if not hurdle and any(
        (zone.get("type") == "R" and not zone.get("widthOk")) for zone in enriched_zones
    ):
        warnings.append(
            f"Nächste Widerstandszone breiter als {ZONE_MAX_WIDTH_ATR:.1f} ATR: keine präzise Hürde, nur Kontext"
        )
    if structure_targets and structure_targets[0].get("aboveAnalystHigh"):
        warnings.append(
            "Struktur-Ziel 1 liegt über dem Analysten-Hoch: nur als Struktur-Szenario gekennzeichnet, kein Analystenziel"
        )

    if not mkt_status.get("calendarKnown"):
        blockers.append(f"Börsenkalender unbekannt ({home_market}): kein stiller US-Fallback")
    elif not mkt_status["open"]:
        blockers.append(f"Heimatmarkt geschlossen ({home_market}: {mkt_status['reason']})")
    actionable_states = {"ausbruch_bestaetigt", "pullback_aktiv", "rueckeroberung", "short_kandidat", "failed_reclaim_short"}
    actionable = bool(state in actionable_states and not blockers)
    if actionable:
        decision = "Long-Setup" if direction > 0 else "Short-Setup"
    elif state == "extended":
        decision = "Kein Trade – Extended, Pullback abwarten"
    elif state in ("vor_huerde", "basis_aufbau", "box_ausbruch_watch"):
        decision = "Beobachten – Trigger abwarten"
    elif state in ENTRY_ZONE_ACTIONABLE_STATES and any("Limit in der Zone" in b for b in blockers):
        decision = "Warten – Limit in der Zone"
    elif state == "fehlausbruch":
        decision = "Kein Trade – Fehlausbruch"
    elif state == "ausbruch_bestaetigt" and any("Limit in der Zone" in b for b in blockers):
        decision = "Warten – Limit in der Zone"
    else:
        decision = "Beobachten"

    stock["homeMarket"] = home_market
    stock["marketOpen"] = mkt_status["open"]
    stock["calendarFallback"] = bool(mkt_status.get("calendarFallback"))
    stock["setupState"] = state
    stock["setupStateLabel"] = SETUP_LABELS[state]
    stock["setupType"] = state
    stock["setupBlockers"] = blockers
    stock["setupWarnings"] = warnings
    stock["confirmationMissing"] = confirmation if confirmation.startswith("fehlt") else None
    stock["conversionCondition"] = conversion
    stock["targetLadder"] = ladder
    stock["crvTarget1Raw"] = _round(crv1_raw, 2)
    stock["crvTarget1"] = _round(min(crv1_raw, CRV_DISPLAY_CAP), 2) if crv1_raw is not None else None
    stock["crvTarget1AtPriceRaw"] = _round(crv1_at_price_raw, 2)
    stock["crvTarget1AtPrice"] = _round(min(crv1_at_price_raw, CRV_DISPLAY_CAP), 2) if crv1_at_price_raw is not None else None
    stock["sharesPer100RiskAtPrice"] = shares_at_price
    stock["entryBasis"] = entry_basis
    stock["crvTarget2Raw"] = _round(crv2_raw, 2)
    stock["crvTarget2"] = _round(min(crv2_raw, CRV_DISPLAY_CAP), 2) if crv2_raw is not None else None
    stock["decisionBox"] = {
        "schemaVersion": DECISION_SCHEMA_VERSION,
        "decision": decision,
        "actionable": actionable,
        "direction": "long" if direction > 0 else "short",
        "setupState": state,
        "setupLabel": SETUP_LABELS[state],
        "confirmation": confirmation,
        "entryZoneLow": _round(entry_low),
        "entryZoneHigh": _round(entry_high),
        "entryReference": _round(entry_ref),
        "trigger": trigger,
        "conversionCondition": conversion,
        "invalidation": _round(invalidation),
        "stop": _round(stop),
        "stopDistPct": _round(stop_dist_pct, 2),
        "stopDistAtr": _round(stop_dist_atr, 2),
        "targets": ladder,
        "crvTarget1": stock["crvTarget1"],
        "crvTarget1Raw": stock["crvTarget1Raw"],
        "crvTarget2": stock["crvTarget2"],
        "crvTarget2Raw": stock["crvTarget2Raw"],
        "riskPctDepot": 1.0,
        "sharesPer100Risk": shares_worse,
        "sharesPer100RiskAtPrice": shares_at_price,
        "crvTarget1AtPrice": stock["crvTarget1AtPrice"],
        "crvTarget1AtPriceRaw": stock["crvTarget1AtPriceRaw"],
        "entryBasis": entry_basis,
        "horizon": "Swing 5–20 Handelstage",
        "catalyst": {k: catalyst.get(k) for k in ("category", "strength", "direction", "source", "date", "reason", "expired")},
        "themes": stock.get("themes") or [],
        "themePrimary": stock.get("themePrimary"),
        "regime": regime,
        "homeMarket": home_market,
        "marketOpen": mkt_status["open"],
        "marketStatus": mkt_status,
        "calendarFallback": bool(mkt_status.get("calendarFallback")),
        "dataAsOf": data_as_of or stock.get("lastBarDate"),
        "historyBars": stock.get("historyBars"),
        "shortHistory": bool(stock.get("shortHistory")),
        "blockers": blockers,
        "warnings": warnings,
        "legacyBuyZoneStale": stale_buy_zone,
        "note": "Paper-/Beobachtungslogik, kein bewiesener Edge und kein Anlagerat.",
        "sharesBlockReason": share_block,
        "lastBarIncomplete": bool(incomplete_bar),
    }
    action = trade_action(stock)
    stock["tradeAction"] = action["action"]
    stock["tradeActionLabel"] = action["label"]
    stock["tradeActionGreen"] = action["green"]
    stock["decisionBox"]["tradeAction"] = action["action"]
    stock["decisionBox"]["tradeActionLabel"] = action["label"]
    stock["decisionBox"]["tradeActionGreen"] = action["green"]
    stock["decisionBox"]["legacyPlan"] = False
    # P0: Legacy-Huerdenfelder aus der Decision-Engine fuellen/markieren,
    # damit hurdleState nie dem setupState widerspricht.
    stock["hurdleStateLegacy"] = stock.get("hurdleState")
    if state in ("vor_huerde", "basis_aufbau", "box_ausbruch_watch"):
        stock["hurdleState"] = "vor_huerde"
    elif state in ("ausbruch_bestaetigt", "ausbruch_unbestaetigt"):
        stock["hurdleState"] = "ausbruch"
    elif state == "fehlausbruch":
        stock["hurdleState"] = "fehlausbruch"
    else:
        stock["hurdleState"] = None
    if hurdle:
        stock["hurdleLow"] = _round(hurdle.get("low"))
        stock["hurdleHigh"] = _round(hurdle.get("high"))
        stock["hurdleTrigger"] = _round(hurdle.get("high"))
        stock["hurdleInvalidation"] = _round(hurdle.get("low"))
        stock["hurdleDistPct"] = _round((hurdle["low"] / price - 1.0) * 100.0, 1) if price and hurdle.get("low") else None
        stock["hurdleTouches"] = hurdle.get("touches")
    stock["alertEligible"] = bool(actionable or state in ("vor_huerde", "basis_aufbau", "extended", "pullback_aktiv", "ausbruch_bestaetigt"))
    stock["alertBlockReason"] = None if stock["alertEligible"] else (blockers[0] if blockers else "Kein alertfähiger Setup-Zustand")
    return stock


def _round_mark(price):
    if not price:
        return None
    step = 10 ** max(0, int(math.floor(math.log10(price))) - 1)
    return round(round(price / step) * step, 2)


def compute_regime_marks(history_map):
    """Stable DAX/S&P/Nasdaq marks; display and backtest condition, no hard gate."""
    specs = {"US": ("^GSPC", "S&P 500"), "NASDAQ": ("^NDX", "Nasdaq 100"), "DE": ("^GDAXI", "DAX")}
    output = {}
    for market, (symbol, label) in specs.items():
        hist = (history_map or {}).get(symbol)
        closes, highs, lows = _series(hist, "Close"), _series(hist, "High"), _series(hist, "Low")
        if len(closes) < 60:
            output[market] = {"symbol": symbol, "label": label, "state": "unbekannt",
                              "note": "Keine ausreichende Historie; keine Scheingenauigkeit."}
            continue
        price = closes[-1]
        atr_values = []
        for i in range(max(1, len(closes) - 14), len(closes)):
            atr_values.append(max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1])))
        atr = sum(atr_values) / len(atr_values) if atr_values else price * 0.01
        pivot_candidates, _ = _pivot_levels(highs, "high", k=5, lookback=120)
        support_candidates, _ = _pivot_levels(lows, "low", k=5, lookback=120)
        hurdle_levels = [p for p, _ in pivot_candidates if p > price]
        support_levels = [p for p, _ in support_candidates if p < price]
        hurdle = min(hurdle_levels) if hurdle_levels else max(highs[-25:])
        support = max(support_levels) if support_levels else min(lows[-25:])
        weekly_high = max(highs[-25:])
        weekly_low = min(lows[-25:])
        pivot = _sma(closes, 10)
        ema20, ema50 = _ema(closes, 20), _ema(closes, 50)
        targets = sorted({round(x, 2) for x in [hurdle, weekly_high, hurdle + atr, hurdle + 2 * atr] if x > price})
        supports = sorted({round(x, 2) for x in [support, weekly_low, pivot] if x and x < price}, reverse=True)
        if price >= hurdle * 0.995 and price > ema20:
            state = "gruen"
        elif price >= pivot:
            state = "gelb"
        elif price >= support:
            state = "orange"
        else:
            state = "rot"
        dates = _index_dates(hist)
        output[market] = {
            "symbol": symbol, "label": label, "state": state,
            "price": _round(price), "pivot": _round(pivot),
            "weeklyZone": _round(weekly_low), "weeklyZoneHigh": _round(weekly_high),
            "hurdle": _round(hurdle), "support": _round(support),
            "targets": targets[:4], "supports": supports[:4],
            "invalidation": _round(support), "roundMark": _round_mark(price),
            "ema20": _round(ema20), "ema50": _round(ema50),
            "aboveSma20": bool(price > (_sma(closes, 20) or price)),
            "aboveSma50": bool(price > (_sma(closes, 50) or price)),
            "atr14": _round(atr), "dataAsOf": dates[-1] if dates else None,
            "note": "Anzeige/Backtest-Bedingung, kein hartes Gate",
        }
    return output


def _norm_cdf(x):
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def compute_gex_proxy(symbol, spot, expiry, calls, puts, as_of=None):
    """Daily OI/gamma proxy from a free option chain; observation only."""
    spot = _num(spot)
    if not spot:
        return {"symbol": symbol, "available": False, "reason": "Spot fehlt", "observationOnly": True}
    try:
        expiry_date = datetime.strptime(str(expiry)[:10], "%Y-%m-%d").date()
        days = max(1, (expiry_date - datetime.now(timezone.utc).date()).days)
    except Exception:
        days = 7
    years = days / 365.0
    rows = []
    for kind, frame in (("call", calls), ("put", puts)):
        if frame is None:
            continue
        try:
            records = frame.to_dict("records")
        except Exception:
            records = frame if isinstance(frame, list) else []
        for row in records:
            strike = _num(row.get("strike"))
            oi = _num(row.get("openInterest")) or 0
            iv = _num(row.get("impliedVolatility"))
            if not strike or oi < GEX_MIN_OPEN_INTEREST:
                continue
            gamma = None
            if iv and iv > 0:
                d1 = (math.log(spot / strike) + 0.5 * iv * iv * years) / (iv * math.sqrt(years))
                pdf = math.exp(-0.5 * d1 * d1) / math.sqrt(2 * math.pi)
                gamma = pdf / (spot * iv * math.sqrt(years))
            exposure = (gamma or 0) * oi * 100 * spot * spot * 0.01
            rows.append({"kind": kind, "strike": strike, "openInterest": oi,
                         "gammaExposure": exposure if gamma is not None else None})
    if not rows:
        return {"symbol": symbol, "available": False, "reason": "Keine ausreichenden Optionsdaten",
                "observationOnly": True, "asOf": as_of}
    def wall(kind):
        subset = [r for r in rows if r["kind"] == kind]
        if not subset:
            return None
        return max(subset, key=lambda r: (r["gammaExposure"] or 0, r["openInterest"]))["strike"]
    by_strike = defaultdict(float)
    for row in rows:
        if row["gammaExposure"] is not None:
            by_strike[row["strike"]] += row["gammaExposure"] * (1 if row["kind"] == "call" else -1)
    # Cumulative net gamma across strikes: the flip is where the running
    # total crosses zero, not where a single strike's exposure changes sign.
    flip = None
    cumulative = {}
    running = 0.0
    previous_cumulative = None
    for strike in sorted(by_strike):
        running += by_strike[strike]
        cumulative[strike] = running
        if flip is None and previous_cumulative is not None and previous_cumulative <= 0 <= running:
            flip = strike
        previous_cumulative = running
    flip_dist_pct = _round(_pct_change(flip, spot), 2) if flip else None
    flip_valid = bool(flip and flip_dist_pct is not None
                      and abs(flip_dist_pct) <= GEX_FLIP_MAX_DIST_PCT)
    return {
        "symbol": symbol, "available": True, "spot": _round(spot), "expiry": str(expiry),
        "callWall": _round(wall("call")), "putWall": _round(wall("put")),
        "gammaFlipApprox": _round(flip) if flip_valid else None,
        "gammaFlipCumulative": _round(flip),
        "gammaFlipDistPct": flip_dist_pct,
        "gammaFlipValid": flip_valid,
        "gammaCumulativeByStrike": {_round(k): _round(v, 2) for k, v in cumulative.items()},
        "contractsUsed": len(rows),
        "method": "Tägliche Näherung aus kostenloser Options-Kette (OI + Black-Scholes-Gamma, falls IV vorhanden)",
        "observationOnly": True, "asOf": as_of or datetime.now(timezone.utc).isoformat(),
        "warning": "Kein Intraday-GEX/PIN/HVL; nicht als harte Marke verwenden.",
    }


def validate_gex_proxy(proxy):
    """Additively validate a (possibly reused) GEX proxy dict in place.

    Reused same-day snapshots keep their old keys; the cumulative flip is
    taken from gammaFlipCumulative/gammaFlipApprox and checked against spot.
    """
    if not isinstance(proxy, dict):
        return proxy
    spot = _num(proxy.get("spot"))
    flip = _num(proxy.get("gammaFlipCumulative")) or _num(proxy.get("gammaFlipApprox"))
    if flip:
        proxy.setdefault("gammaFlipCumulative", _round(flip))
    dist = _round(_pct_change(flip, spot), 2) if (flip and spot) else None
    valid = bool(dist is not None and abs(dist) <= GEX_FLIP_MAX_DIST_PCT)
    proxy["gammaFlipDistPct"] = dist
    proxy["gammaFlipValid"] = valid
    proxy["gammaFlipApprox"] = _round(flip) if valid else None
    return proxy


def fetch_gex_proxies(symbols=("SPY", "QQQ")):
    if os.environ.get("ALPHAPULSE_GEX", "1") == "0":
        return {symbol: {"symbol": symbol, "available": False, "reason": "ALPHAPULSE_GEX=0", "observationOnly": True} for symbol in symbols}
    output = {}
    try:
        import yfinance as yf
    except Exception as exc:
        return {symbol: {"symbol": symbol, "available": False, "reason": f"yfinance fehlt: {type(exc).__name__}", "observationOnly": True} for symbol in symbols}
    for symbol in symbols:
        try:
            ticker = yf.Ticker(symbol)
            expiries = list(getattr(ticker, "options", []) or [])
            if not expiries:
                raise ValueError("keine Verfallstermine")
            expiry = expiries[0]
            chain = ticker.option_chain(expiry)
            history = ticker.history(period="5d", interval="1d")
            spot = float(history["Close"].dropna().iloc[-1])
            output[symbol] = compute_gex_proxy(symbol, spot, expiry, chain.calls, chain.puts)
        except Exception as exc:
            output[symbol] = {"symbol": symbol, "available": False,
                              "reason": f"Optionsdaten nicht verfügbar ({type(exc).__name__})",
                              "observationOnly": True}
    return output
