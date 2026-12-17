"""Liest Nachrichten anderer Bots/Kanaele aus dem Posteingang des eigenen Bots (getUpdates),
ordnet sie Aktien aus data.json zu und haengt sie als News an.
Beeinflusst keine Scores. Ohne Token oder bei Fehlern passiert nichts."""
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone

import requests

DATA_FILE = "data.json"
INBOX_FILE = "news_inbox.json"
TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
KEEP_DAYS = int(os.environ.get("NEWS_KEEP_DAYS", "14") or 14)
SHOW_DAYS = int(os.environ.get("NEWS_SHOW_DAYS", "5") or 5)
SOURCES = {x.strip().lstrip("@").lower() for x in os.environ.get("NEWS_SOURCES", "").split(",") if x.strip()}
CHAT_ID = os.environ.get("NEWS_CHAT_ID", "").strip()
LABEL = os.environ.get("NEWS_LABEL", "Telegram").strip() or "Telegram"
STOP = {"THE", "AND", "FOR", "ALL", "NEW", "NOW", "ONE", "TOP", "CEO", "CFO", "USA", "ETF", "IPO", "EPS", "USD", "EUR", "SEC",
        "FDA", "GDP", "CPI", "FED", "AI", "IT", "ON", "BIG", "ARE", "CAN", "HAS", "OUT", "SEE", "WAS", "NYSE", "DAX", "RSI", "SMA"}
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


def clean_name(name):
    n = LEGAL.sub(" ", str(name or ""))
    return re.sub(r"\s+", " ", re.sub(r"[,.]", " ", n)).strip()


def build_index(stocks):
    tick = {}
    names = {}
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
    found = []
    for m in re.finditer(r"(?:\$|\(|NASDAQ:|NYSE:|XETRA:)\s*([A-Z]{1,6}(?:[.-][A-Z]{1,2})?)\b", text):
        t = m.group(1)
        if t in tick and tick[t] not in found:
            found.append(tick[t])
    for m in re.finditer(r"\b([A-Z]{3,5})\b", text):
        t = m.group(1)
        if t in tick and t not in STOP and tick[t] not in found and tick[t] == t:
            found.append(t)
    low = text.lower()
    for nm, t in names.items():
        if t not in found and re.search(r"(?<![\w])" + re.escape(nm) + r"(?![\w])", low):
            found.append(t)
    return found


def headline(text):
    for ln in str(text).splitlines():
        ln = re.sub(r"\s+", " ", ln).strip(" -•*_")
        if len(ln) >= 8:
            return ln[:160]
    return str(text)[:160]


def accept(update):
    """Gibt (id, ts, quelle, text) zurueck oder None."""
    msg = update.get("channel_post") or update.get("message")
    if not isinstance(msg, dict):
        return None
    text = msg.get("text") or msg.get("caption") or ""
    if not text.strip():
        return None
    frm = msg.get("from") or {}
    chat = msg.get("chat") or {}
    is_chan = "channel_post" in update
    if not is_chan and not frm.get("is_bot"):
        return None
    uname = str(frm.get("username") or chat.get("username") or chat.get("title") or "").lstrip("@")
    if SOURCES and uname.lower() not in SOURCES:
        return None
    if CHAT_ID and str(chat.get("id")) != CHAT_ID:
        return None
    ts = datetime.fromtimestamp(msg.get("date") or 0, tz=timezone.utc).isoformat()
    return f"{chat.get('id')}:{msg.get('message_id')}", ts, uname or "unbekannt", text


def process(updates, inbox, tick, names):
    seen = {i["id"] for i in inbox}
    new = 0
    for u in updates:
        a = accept(u)
        if not a or a[0] in seen:
            continue
        mid, ts, src, text = a
        inbox.append({"id": mid, "ts": ts, "src": src, "text": text[:1500], "tickers": find_tickers(text, tick, names)})
        seen.add(mid)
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
        add = [{"title": headline(i["text"]), "publisher": f"{LABEL}: {i['src']}", "date": i["ts"][:10], "url": ""} for i in mine[:3]]
        s["news"] = (add + news)[:8]
        s["tgNews"] = bool(add)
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
    inbox = state.get("items") if isinstance(state, dict) else []
    offset = int(state.get("offset") or 0) if isinstance(state, dict) else 0
    new = 0
    if TOKEN:
        try:
            params = {"timeout": 0, "limit": 100, "allowed_updates": json.dumps(["message", "channel_post"])}
            if offset:
                params["offset"] = offset
            r = requests.get(f"https://api.telegram.org/bot{TOKEN}/getUpdates", params=params, timeout=25)
            data = r.json() if r.status_code == 200 else {}
            ups = data.get("result") or []
            if r.status_code != 200:
                print(f"Kanal-News: getUpdates HTTP {r.status_code} {r.text[:100]}")
            if ups:
                tick, names = build_index(stocks)
                new = process(ups, inbox, tick, names)
                offset = max(u.get("update_id", 0) for u in ups) + 1
        except Exception as e:
            print(f"Kanal-News: Abruf fehlgeschlagen ({type(e).__name__})")
    else:
        print("Kanal-News: TELEGRAM_BOT_TOKEN fehlt, nutze nur gespeicherte Meldungen")
    tick, names = build_index(stocks)
    for i in inbox:
        i["tickers"] = find_tickers(i["text"], tick, names)
    hits = attach(stocks, inbox)
    save(INBOX_FILE, {"offset": offset, "items": inbox})
    save(DATA_FILE, stocks_doc)
    print(f"Kanal-News: {new} neue Nachrichten, {len(inbox)} gespeichert, {hits} Aktien mit Treffer")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f"Kanal-News übersprungen: {e!r}")
    sys.exit(0)
