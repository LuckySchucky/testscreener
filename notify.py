"""Versendet neue Alerts (alerts.json) per ntfy und/oder Telegram.

Kanäle werden über Umgebungsvariablen (GitHub Secrets) aktiviert:
  NTFY_TOPIC                    (optional NTFY_SERVER, Standard https://ntfy.sh)
  TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID
Ohne Konfiguration passiert nichts. Bereits gesendete Alerts stehen in alert_state.json.
"""
import json
import os
import sys
from datetime import datetime, timedelta, timezone

import requests

ALERTS_FILE = "alerts.json"
STATE_FILE = "alert_state.json"
KEEP_DAYS = 10
MAX_CHARS = 3500


def load(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def send_ntfy(text):
    topic = os.environ.get("NTFY_TOPIC", "").strip()
    if not topic:
        return None
    server = os.environ.get("NTFY_SERVER", "https://ntfy.sh").rstrip("/")
    try:
        r = requests.post(
            f"{server}/{topic}",
            data=text.encode("utf-8"),
            headers={"Title": "AlphaPulse", "Tags": "chart_with_upwards_trend"},
            timeout=20,
        )
        r.raise_for_status()
        return True
    except Exception as e:
        print(f"ntfy fehlgeschlagen: {e!r}")
        return False


def send_telegram(text):
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat:
        return None
    try:
        r = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat, "text": text, "disable_web_page_preview": True},
            timeout=20,
        )
        r.raise_for_status()
        return True
    except Exception as e:
        print(f"Telegram fehlgeschlagen: {type(e).__name__}")
        return False


def main():
    alerts = load(ALERTS_FILE, {}).get("alerts", [])
    state = load(STATE_FILE, {})
    now = datetime.now(timezone.utc)
    cutoff = (now - timedelta(days=KEEP_DAYS)).isoformat()
    state = {k: v for k, v in state.items() if v >= cutoff}

    fresh = [a for a in alerts if a.get("key") and a["key"] not in state]
    if not fresh:
        print("Keine neuen Alerts.")
        return 0

    lines, used = [], 0
    for a in fresh:
        line = "- " + a["text"]
        if used + len(line) > MAX_CHARS:
            lines.append(f"... und {len(fresh) - len(lines)} weitere")
            break
        lines.append(line)
        used += len(line) + 1
    text = "AlphaPulse: " + str(len(fresh)) + " neue Hinweise\n" + "\n".join(lines)

    results = [send_ntfy(text), send_telegram(text)]
    if all(r is None for r in results):
        print("Kein Benachrichtigungskanal konfiguriert (NTFY_TOPIC oder TELEGRAM_*). Alerts bleiben offen.")
        return 0
    if any(r is True for r in results):
        stamp = now.isoformat()
        for a in fresh:
            state[a["key"]] = stamp
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=1, sort_keys=True)
        print(f"{len(fresh)} Alerts gesendet.")
    else:
        print("Versand fehlgeschlagen - Alerts bleiben offen.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
