import json
import os
import sys
import time
from datetime import datetime, timezone

import requests

ALERTS_FILE = "alerts.json"
SENT_FILE = "telegram_sent.json"
MIN_PRIO = int(os.environ.get("TELEGRAM_MIN_PRIO", "4") or 4)
MAX_PER_RUN = int(os.environ.get("TELEGRAM_MAX_PER_RUN", "10") or 10)
KEEP_DAYS = 14
TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
DRY_RUN = os.environ.get("TELEGRAM_DRY_RUN", "") == "1"


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def send(text):
    if DRY_RUN:
        print("[DRY]", text.replace("\n", " | ")[:200])
        return True
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    try:
        resp = requests.post(url, json={"chat_id": CHAT_ID, "text": text, "disable_web_page_preview": True}, timeout=20)
        if resp.status_code == 429:
            time.sleep(5)
            resp = requests.post(url, json={"chat_id": CHAT_ID, "text": text, "disable_web_page_preview": True}, timeout=20)
        if resp.status_code != 200:
            print(f"Telegram HTTP {resp.status_code}: {resp.text[:150]}")
            return False
        return True
    except Exception as e:
        print(f"Telegram Fehler: {type(e).__name__}")
        return False


def main():
    if not DRY_RUN and (not TOKEN or not CHAT_ID):
        print("Telegram: TELEGRAM_BOT_TOKEN oder TELEGRAM_CHAT_ID fehlt, übersprungen")
        return
    data = load_json(ALERTS_FILE, {})
    alerts = data.get("alerts") if isinstance(data, dict) else []
    if not isinstance(alerts, list) or not alerts:
        print("Telegram: keine Alerts")
        return
    sent = load_json(SENT_FILE, {})
    if not isinstance(sent, dict):
        sent = {}
    now = datetime.now(timezone.utc)
    sent = {k: v for k, v in sent.items() if _age_days(v, now) <= KEEP_DAYS}

    todo = [a for a in alerts if isinstance(a, dict) and a.get("key") and a.get("text")
            and int(a.get("prio", 0)) >= MIN_PRIO and a["key"] not in sent]
    todo.sort(key=lambda a: -int(a.get("prio", 0)))
    todo = todo[:MAX_PER_RUN]
    if not todo:
        print("Telegram: nichts Neues")
        _save(sent)
        return

    ok = 0
    for a in todo:
        icon = "🔔" if int(a["prio"]) >= 5 else "📈"
        if send(f"{icon} AlphaPulse\n{a['text']}"[:3900]):
            sent[a["key"]] = now.isoformat()
            ok += 1
        time.sleep(1.1)
    _save(sent)
    print(f"Telegram: {ok} von {len(todo)} Meldungen gesendet")


def _age_days(iso, now):
    try:
        return (now - datetime.fromisoformat(iso)).days
    except Exception:
        return 999


def _save(sent):
    try:
        with open(SENT_FILE, "w", encoding="utf-8") as f:
            json.dump(sent, f, ensure_ascii=False, indent=1, sort_keys=True)
    except Exception as e:
        print(f"{SENT_FILE} nicht speicherbar: {e}")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f"Telegram übersprungen: {e!r}")
    sys.exit(0)
