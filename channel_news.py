"""Liest Nachrichten aus dem Posteingang des eigenen Bots (getUpdates), ordnet sie Aktien aus data.json zu
und haengt sie als News an. Beeinflusst keine Scores. Ohne Token oder bei Fehlern passiert nichts.
Unterstuetzt Kanalbeitraege (channel_post, Bot als Admin) und Nachrichten anderer Bots."""
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone

import requests

from decision_engine import assign_themes, assess_stock_catalyst, classify_catalyst_text, load_theme_definitions, parse_group_message

DATA_FILE = "data.json"
INBOX_FILE = "news_inbox.json"
TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()


def redact_secrets(text):
    raw = str(text or "")
    if TOKEN:
        raw = raw.replace(TOKEN, "[redacted]")
    return re.sub(r"bot[0-9]+:[A-Za-z0-9_-]+", "bot[redacted]", raw)


KEEP_DAYS = int(os.environ.get("NEWS_KEEP_DAYS", "14") or 14)
SHOW_DAYS = int(os.environ.get("NEWS_SHOW_DAYS", "5") or 5)


def _norm(x):
    return re.sub(r"[^a-z0-9]", "", str(x).lower())


SOURCES = {_norm(x) for x in os.environ.get("NEWS_SOURCES", "").split(",") if x.strip()}
CHAT_ID = os.environ.get("NEWS_CHAT_ID", "").strip()
LABEL = os.environ.get("NEWS_LABEL", "Telegram").strip() or "Telegram"
STOP = {"THE", "AND", "FOR", "ALL", "NEW", "NOW", "ONE", "TOP", "CEO", "CFO", "USA", "ETF", "IPO", "EPS", "USD", "EUR", "SEC",
        "FDA", "GDP", "CPI", "FED", "BIG", "ARE", "CAN", "HAS", "OUT", "SEE", "WAS", "NYSE", "DAX", "RSI", "SMA", "STRC"}
LEGAL = re.compile(r"\b(inc|corp|corporation|co|ltd|plc|ag|se|sa|nv|holdings?|group|company|limited|class [abc])\b\.?", re.I)


def load(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def save(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, path)


NEG = re.compile(r"gesenkt|senkt|herabgestuft|downgrad|\bcuts?\b|\blowers?\b|slash|plung|plummet|tumbl|\bfalls?\b|\bdrops?\b|\bmiss(?:es|ed)?\b|warn|\bprobe\b|lawsuit|\bklage|recall|rückruf|insolven|bankrupt|fraud|investigat|ermittl|delist|abgestuft|verfehlt|einbruch", re.I)


def is_negative(item):
    return bool(NEG.search(f"{item.get('title') or ''} {item.get('tag') or ''}"))


def clean_name(name):
    n = LEGAL.sub(" ", str(name or ""))
    return re.sub(r"\s+", " ", re.sub(r"[,.]", " ", n)).strip()


def build_index(stocks):
    tick, names = {}, {}
    for s in stocks:
        t = str(s.get("ticker") or "").upper()
        if not t:
            continue
        tick[t] = t
        base = t.split(".")[0]
        if base != t and base not in tick:
            tick[base] = t
        nm = clean_name(s.get("name")).lower()
        if len(nm) >= 5:
            names.setdefault(nm, set()).add(t)
    names = {k: next(iter(v)) for k, v in names.items() if len(v) == 1}
    return tick, names


def find_tickers(text, tick, names):
    """Cashtags ($AAPL) zuerst, danach Ticker in Klammern, grosse Ticker und Firmennamen."""
    found = []

    def add(t):
        if t in tick and tick[t] not in found:
            found.append(tick[t])

    for m in re.finditer(r"\$([A-Z]{1,6}(?:[.-][A-Z]{1,2})?)\b", text):
        add(m.group(1))
    for m in re.finditer(r"(?:\(|NASDAQ:|NYSE:|XETRA:)\s*([A-Z]{1,6}(?:[.-][A-Z]{1,2})?)\b", text):
        add(m.group(1))
    for m in re.finditer(r"\b([A-Z]{3,5})\b", text):
        t = m.group(1)
        if t not in STOP:
            add(t)
    low = text.lower()
    for nm, t in names.items():
        if t not in found and re.search(r"(?<![\w])" + re.escape(nm) + r"(?![\w])", low):
            found.append(t)
    return found


def parse_post(text, entities):
    """Zerlegt einen Beitrag: Titel, Kategorie-Zeile, Link, Quelle (Domain)."""
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in str(text).splitlines()]
    lines = [ln for ln in lines if ln]
    title = lines[0][:200] if lines else ""
    tag = ""
    for ln in lines[1:4]:
        if ln.startswith("$") or re.search(r"[A-Z]+\s*·\s*\$", ln) or ln.startswith("Meldung") or ln.startswith("Artikel"):
            continue
        tag = ln[:80]
        break
    url = ""
    for en in entities or []:
        if isinstance(en, dict) and en.get("type") == "text_link" and en.get("url"):
            url = str(en["url"])
            break
    if not url:
        m = re.search(r"https?://\S+", str(text))
        url = m.group(0) if m else ""
    url = url if re.match(r"https?://[^\s\"<>]+$", url) else ""
    m = re.search(r"Artikel öffnen\s*·\s*([A-Za-z0-9.-]{3,60})", str(text))
    domain = m.group(1) if m else ""
    return {"title": title, "tag": tag, "url": url, "domain": domain, "breaking": "eilmeldung" in str(text).lower()}


def accept(update, why=None):
    """Gibt ein Dict zurueck oder None. why sammelt Ablehnungsgruende."""
    def no(reason, info=""):
        if why is not None:
            why.setdefault(reason, []).append(info)
        return None

    msg = update.get("channel_post") or update.get("message")
    if not isinstance(msg, dict):
        return no("andere Update-Art (z. B. Mitgliedschaft, bearbeitet)")
    text = msg.get("text") or msg.get("caption") or ""
    frm = msg.get("from") or {}
    chat = msg.get("chat") or {}
    sender = msg.get("sender_chat") or {}
    src = str(frm.get("username") or sender.get("title") or chat.get("title") or chat.get("username") or "").lstrip("@")
    if not text.strip():
        return no("ohne Text (Bild/Datei ohne Beschriftung)", src)
    is_chan = "channel_post" in update
    if not is_chan and not frm.get("is_bot"):
        return no("Absender ist kein Bot", src)
    keys = {_norm(src), _norm(chat.get("username") or ""), _norm(chat.get("title") or "")}
    if SOURCES and not (SOURCES & keys):
        return no("Quelle nicht in NEWS_SOURCES", src)
    if CHAT_ID and str(chat.get("id")) != CHAT_ID:
        return no("andere Chat-ID", str(chat.get("id")))
    ts = datetime.fromtimestamp(msg.get("date") or 0, tz=timezone.utc).isoformat()
    post = parse_post(text, msg.get("entities") or msg.get("caption_entities"))
    post.update({"id": f"{chat.get('id')}:{msg.get('message_id')}", "ts": ts, "src": src or "unbekannt", "text": text[:500]})
    return post


def process(updates, inbox, tick, names, why=None):
    seen = {i["id"] for i in inbox}
    new = 0
    for u in updates:
        a = accept(u, why)
        if not a or a["id"] in seen:
            continue
        a["tickers"] = find_tickers(a["text"], tick, names)
        a["catalyst"] = classify_catalyst_text(a.get("title") or a["text"], a.get("src") or "", a.get("ts"))
        a["group"] = parse_group_message(a["text"], known_tickers=set(tick.values()), theme_definitions=load_theme_definitions())
        inbox.append(a)
        seen.add(a["id"])
        new += 1
    cutoff = (datetime.now(timezone.utc) - timedelta(days=KEEP_DAYS)).isoformat()
    inbox[:] = [i for i in inbox if i["ts"] >= cutoff]
    return new


def attach(stocks, inbox):
    cutoff = (datetime.now(timezone.utc) - timedelta(days=SHOW_DAYS)).isoformat()
    by = {}
    for i in sorted(inbox, key=lambda x: x["ts"], reverse=True):
        if i["ts"] < cutoff:
            continue
        for t in i["tickers"]:
            by.setdefault(t, []).append(i)
    hits = 0
    for s in stocks:
        news = [n for n in (s.get("news") or []) if not str(n.get("publisher") or "").startswith(LABEL)]
        mine = by.get(str(s.get("ticker") or "").upper(), [])
        add = []
        for i in mine[:3]:
            pub = f"{LABEL}: {i['src']}" + (f" · {i['domain']}" if i.get("domain") else "")
            title = (i.get("title") or i["text"][:160])
            add.append({"title": ("Eilmeldung: " if i.get("breaking") else "") + title, "publisher": pub, "date": i["ts"][:10], "url": i.get("url") or ""})
        s["news"] = (add + news)[:8]
        s["tgNews"] = bool(add)
        s["tgBreaking"] = any(i.get("breaking") for i in mine[:3])
        s["tgNewsTs"] = mine[0]["ts"] if mine else None
        s["tgNegative"] = any(is_negative(i) for i in mine[:3])
        s["tgCatalyst"] = mine[0].get("catalyst") if mine else None
        groups = [i.get("group") for i in mine if isinstance(i.get("group"), dict) and i["group"].get("temporary")]
        s["temporaryTheme"] = groups[0] if groups else None
        if groups:
            s["groupMovePct"] = (groups[0].get("movesPct") or {}).get(str(s.get("ticker") or "").upper())
            s["themeBreadthPct"] = groups[0].get("breadthPct")
        assessment = assess_stock_catalyst(s)
        s["catalystAssessment"] = assessment
        s["catalystStrength"] = assessment["strength"]
        s["catalystDirection"] = assessment["direction"]
        s["catalystCategory"] = assessment["category"]
        box = s.get("decisionBox")
        if isinstance(box, dict):
            box["catalyst"] = {k: assessment.get(k) for k in ("category", "strength", "direction", "source", "date", "reason", "expired")}
            if groups:
                box["temporaryTheme"] = groups[0]
                if groups[0].get("theme") and groups[0]["theme"] not in (box.get("themes") or []):
                    box["themes"] = list(box.get("themes") or []) + [groups[0]["theme"]]
        if add:
            hits += 1
    return hits


def main():
    stocks_doc = load(DATA_FILE, {})
    stocks = stocks_doc.get("stocks") if isinstance(stocks_doc, dict) else None
    if not stocks:
        print("Kanal-News: keine data.json, übersprungen")
        return
    state = load(INBOX_FILE, {})
    state = state if isinstance(state, dict) else {}
    inbox = state.get("items") or []
    offset = int(state.get("offset") or 0)
    new = 0
    tick, names = build_index(stocks)
    if TOKEN:
        try:
            params = {"timeout": 0, "limit": 100, "allowed_updates": json.dumps(["message", "channel_post"])}
            if offset:
                params["offset"] = offset
            r = requests.get(f"https://api.telegram.org/bot{TOKEN}/getUpdates", params=params, timeout=25)
            data = r.json() if r.status_code == 200 else {}
            ups = data.get("result") or []
            if r.status_code != 200:
                print(f"Kanal-News: getUpdates HTTP {r.status_code} {redact_secrets(r.text[:100])}")
            if ups:
                why = {}
                new = process(ups, inbox, tick, names, why)
                print(f"Kanal-News: {len(ups)} Updates abgeholt, {new} übernommen")
                for k, v in why.items():
                    print(f"  verworfen ({len(v)}x): {k} {sorted(set(x for x in v if x))[:5]}")
                for i in (inbox[-new:] if new else []):
                    print(f"  {'Treffer ' + ','.join(i['tickers'][:4]) if i['tickers'] else 'ohne Ticker'}: {(i.get('title') or '')[:80]}")
                offset = max(u.get("update_id", 0) for u in ups) + 1
        except Exception as e:
            print(f"Kanal-News: Abruf fehlgeschlagen ({type(e).__name__})")
    else:
        print("Kanal-News: TELEGRAM_BOT_TOKEN fehlt, nutze nur gespeicherte Meldungen")
    for i in inbox:
        i["tickers"] = find_tickers(i["text"], tick, names)
        i["catalyst"] = classify_catalyst_text(i.get("title") or i.get("text") or "", i.get("src") or "", i.get("ts"))
        i["group"] = parse_group_message(i.get("text") or "", known_tickers=set(tick.values()), theme_definitions=load_theme_definitions())
    hits = attach(stocks, inbox)
    try:
        stocks_doc["themeRadar"] = assign_themes(stocks, load_theme_definitions())
        for stock in stocks:
            box = stock.get("decisionBox")
            if isinstance(box, dict):
                themes = list(stock.get("themes") or [])
                temporary = stock.get("temporaryTheme") or {}
                if temporary.get("theme") and temporary["theme"] not in themes:
                    themes.append(temporary["theme"])
                box["themes"] = themes
                box["themePrimary"] = stock.get("themePrimary")
    except Exception as e:
        print(f"Themen-Radar übersprungen: {type(e).__name__}")
    cutoff = (datetime.now(timezone.utc) - timedelta(days=SHOW_DAYS)).isoformat()
    stocks_doc["themeRadarTemporary"] = [
        {**i["group"], "source": i.get("src"), "ts": i.get("ts"), "title": i.get("title")}
        for i in sorted(inbox, key=lambda x: x.get("ts") or "", reverse=True)
        if i.get("ts", "") >= cutoff and isinstance(i.get("group"), dict) and i["group"].get("temporary")
    ][:20]
    save(INBOX_FILE, {"offset": offset, "items": inbox})
    save(DATA_FILE, stocks_doc)
    print(f"Kanal-News: {new} neue Nachrichten, {len(inbox)} gespeichert, {hits} Aktien mit Treffer")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f"Kanal-News übersprungen: {type(e).__name__}")
    sys.exit(0)
