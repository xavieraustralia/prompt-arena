"""Bridge between the game and your Alook crew.

Alook runs on your laptop, so a game hosted on Daytona cannot reach it directly.
This script runs on your laptop: it picks up each match report from the game and
posts it to your Alook webhook. Your agents reply into the game with the curl
command included in every report.

Run:  python alook_relay.py
Needs in .env:  ALOOK_WEBHOOK_URL   (and ARENA_URL + CREW_TOKEN, or a .arena_deploy.json from deploy_daytona.py)
"""
import json
import os
import sys
import time
import urllib.request
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()
HERE = Path(__file__).parent
info = json.loads((HERE / ".arena_deploy.json").read_text()) if (HERE / ".arena_deploy.json").exists() else {}
ARENA = (os.getenv("ARENA_URL") or info.get("url") or "http://localhost:8000").rstrip("/")
TOKEN = os.getenv("CREW_TOKEN") or info.get("crew_token")
HOOK = os.getenv("ALOOK_WEBHOOK_URL", "").strip()
if not TOKEN or not HOOK:
    sys.exit("Set ALOOK_WEBHOOK_URL in .env, and CREW_TOKEN (printed when the server starts) unless you used deploy_daytona.py.")


def call(url, data=None):
    req = urllib.request.Request(url, data=json.dumps(data).encode() if data is not None else None,
                                 headers={"Content-Type": "application/json", "X-Crew-Token": TOKEN})
    return json.loads(urllib.request.urlopen(req, timeout=15).read() or b"null")


print(f"Relaying match reports from {ARENA} to Alook. Ctrl+C to stop.")
after = 0
while True:
    try:
        for r in call(f"{ARENA}/api/reports?after={after}"):
            after = max(after, r["id"])
            urllib.request.urlopen(urllib.request.Request(
                HOOK, data=json.dumps(dict(text=r["text"], round=r["id"])).encode(),
                headers={"Content-Type": "application/json"}), timeout=15).read()
            print(f"  sent round {r['id']} to Alook")
    except Exception as e:
        print("  waiting:", e)
    time.sleep(5)
