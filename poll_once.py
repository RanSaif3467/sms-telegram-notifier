import hashlib
import json
import os
import sys
import time
from datetime import date, timedelta
from pathlib import Path

import requests
from cryptography.fernet import Fernet, InvalidToken


def get_secret(name):
    value = os.getenv(name, "").strip()
    if not value:
        raise SystemExit(f"GitHub secret missing: {name}")
    return value


TG_TOKEN = get_secret("TG_TOKEN")
TG_CHAT = get_secret("TG_CHAT")
PANEL_API_KEY = get_secret("PANEL_API_KEY")
STATE_KEY = get_secret("STATE_KEY")

try:
    cipher = Fernet(STATE_KEY.encode("ascii"))
except (ValueError, UnicodeEncodeError):
    raise SystemExit("STATE_KEY theek format mein nahi hai.")

API_URL = "https://www.telecomya.com/api/v1/iprn/messages"
STATE_FILE = Path("seen.enc")


def message_key(item):
    fields = ("number", "received_at", "source", "message")
    value = "|".join(str(item.get(field) or "") for field in fields)
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def load_state():
    if not STATE_FILE.exists():
        return None

    try:
        raw = cipher.decrypt(STATE_FILE.read_bytes()).decode("utf-8")
        state = json.loads(raw)
    except (InvalidToken, UnicodeDecodeError, json.JSONDecodeError, OSError):
        raise SystemExit(
            "Encrypted state read nahi hua. STATE_KEY check karein; "
            "purane SMS dobara bhejne se bachne ke liye script rok di."
        )

    if not isinstance(state, dict):
        raise SystemExit("Encrypted state ka format theek nahi hai.")

    return state


def save_state(state):
    raw = json.dumps(state, separators=(",", ":")).encode("utf-8")
    STATE_FILE.write_bytes(cipher.encrypt(raw))


def send_to_telegram(item):
    text = (
        f"SMS on {item.get('number') or ''}\n"
        f"From: {item.get('source') or ''}\n\n"
        f"{item.get('message') or ''}"
    )

    if len(text) > 4096:
        text = text[:4093] + "..."

    try:
        response = requests.post(
            f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
            data={
                "chat_id": TG_CHAT,
                "text": text,
                "disable_web_page_preview": "true",
            },
            timeout=20,
        )
    except requests.RequestException:
        print("Telegram connection problem; next run mein dobara try hoga.")
        return False

    if response.status_code != 200:
        print(f"Telegram HTTP {response.status_code}; token/chat ID check karein.")
        return False

    try:
        result = response.json()
    except ValueError:
        print("Telegram ka jawab samajh nahi aaya; next run mein retry hoga.")
        return False

    if not result.get("ok"):
        print("Telegram ne message accept nahi kiya; token/chat ID check karein.")
        return False

    return True


def main():
    seen = load_state()

    start_date = (date.today() - timedelta(days=1)).isoformat()

    try:
        response = requests.get(
            API_URL,
            params={"per_page": 200, "start_date": start_date},
            headers={
                "Authorization": f"Bearer {PANEL_API_KEY}",
                "Accept": "application/json",
            },
            timeout=20,
        )
    except requests.RequestException:
        print("SMS API connection problem; agle run mein dobara try hoga.")
        return 1

    if response.status_code == 429:
        print("API rate limit lagi; agla scheduled run dobara try karega.")
        return 0

    if response.status_code != 200:
        print(f"SMS API HTTP {response.status_code}; API key check karein.")
        return 1

    try:
        payload = response.json()
    except ValueError:
        print("SMS API ka jawab samajh nahi aaya.")
        return 1

    messages = payload.get("data")
    if not isinstance(messages, list):
        print("API response mein SMS ki list nahi mili.")
        return 1

    if not all(isinstance(item, dict) for item in messages):
        print("API response mein kuch SMS records ka format theek nahi.")
        return 1

    # Pehli run par pehle se maujood SMS record honge, forward nahi honge.
    if seen is None:
        now = int(time.time())
        seen = {message_key(item): now for item in messages}
        save_state(seen)
        print(f"Pehli run: {len(messages)} purane SMS record kiye; koi SMS nahi bheja.")
        return 0

    sent = 0
    had_failure = False

    for item in messages:
        key = message_key(item)

        if key in seen:
            continue

        if send_to_telegram(item):
            seen[key] = int(time.time())
            save_state(seen)
            sent += 1
        else:
            had_failure = True

    # Purane duplicate-check records hata dein.
    cutoff = int(time.time()) - 172800
    clean_state = {}

    for key, timestamp in seen.items():
        try:
            if int(timestamp) > cutoff:
                clean_state[key] = int(timestamp)
        except (ValueError, TypeError):
            pass

    if clean_state != seen:
        seen = clean_state
        save_state(seen)

    if had_failure:
        print("Kuch SMS nahi bheje gaye; agle run mein retry honge.")
        return 1

    if sent:
        print(f"{sent} naya SMS Telegram par bheja.")
    else:
        print("Koi naya SMS nahi mila.")

    return 0


if __name__ == "__main__":
    sys.exit(main())
