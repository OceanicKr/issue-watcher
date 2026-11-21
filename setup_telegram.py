#!/usr/bin/env python3
"""
One-shot Telegram setup for issue-watcher on GitHub Actions.

Before running: in Telegram, message @BotFather, send /newbot, and copy the token.

    python3 setup_telegram.py

It will:
  1. ask for the bot token (hidden input, never printed or saved to disk)
  2. wait for you to press Start on your bot, and read your chat id
  3. store TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID as GitHub Actions secrets
  4. set the WHATSAPP_PROVIDER and REPOS variables
  5. send you a test message and trigger the workflow's test run

Needs the GitHub CLI (`gh`) logged in with access to the repo.
"""

from __future__ import annotations

import getpass
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request


def tg(token: str, method: str, payload: dict | None = None) -> dict:
    url = f"https://api.telegram.org/bot{token}/{method}"
    data = json.dumps(payload).encode() if payload else None
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        return json.loads(e.read() or b"{}") or {"ok": False, "description": str(e)}


def gh(*args: str, stdin: str | None = None, check: bool = True) -> str:
    p = subprocess.run(["gh", *args], input=stdin, capture_output=True, text=True)
    if check and p.returncode != 0:
        sys.exit(f"gh {' '.join(args[:3])} failed: {p.stderr.strip()}")
    return p.stdout.strip()


def detect_repo() -> str:
    out = gh("repo", "view", "--json", "nameWithOwner", "-q", ".nameWithOwner", check=False)
    return out or input("GitHub repo running the watcher (owner/name): ").strip()


def main() -> None:
    repo = sys.argv[1] if len(sys.argv) > 1 else detect_repo()
    print(f"Setting up Telegram alerts for {repo}\n")

    # 1. token
    while True:
        token = getpass.getpass("Paste the bot token from @BotFather (input hidden): ").strip()
        me = tg(token, "getMe")
        if me.get("ok"):
            bot = me["result"]["username"]
            print(f"✓ Token works - bot is @{bot}")
            break
        print(f"✗ Telegram rejected that token ({me.get('description', 'unknown error')}). Try again.")

    # 2. chat id
    print(f"\nNow open https://t.me/{bot} on your phone and press START (or send 'hi').")
    print("Waiting for your message", end="", flush=True)
    chat_id = None
    for _ in range(60):  # ~3 minutes
        for upd in reversed(tg(token, "getUpdates").get("result", [])):
            chat = (upd.get("message") or {}).get("chat")
            if chat:
                chat_id, who = chat["id"], chat.get("first_name") or chat.get("username")
                break
        if chat_id:
            break
        print(".", end="", flush=True)
        time.sleep(3)
    print()
    if not chat_id:
        sys.exit("No message received. Press START on the bot and run this script again.")
    print(f"✓ Got your chat id ({who})")

    # 3. secrets (values go to gh over stdin, never on the command line)
    gh("secret", "set", "TELEGRAM_BOT_TOKEN", "-R", repo, stdin=token)
    gh("secret", "set", "TELEGRAM_CHAT_ID", "-R", repo, stdin=str(chat_id))
    print("✓ Saved TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID as GitHub secrets")

    # 4. variables
    gh("variable", "set", "WHATSAPP_PROVIDER", "-R", repo, "--body", "telegram")
    current = gh("variable", "get", "REPOS", "-R", repo, check=False)
    prompt = "\nRepos to watch, comma-separated owner/repo"
    prompt += f" [Enter keeps: {current}]: " if current else ": "
    repos = ""
    while not repos:
        raw = input(prompt).strip() or current
        repos = ",".join(r.strip().removeprefix("https://github.com/").strip("/")
                         for r in raw.split(",") if r.strip())
    gh("variable", "set", "REPOS", "-R", repo, "--body", repos)
    print(f"✓ WHATSAPP_PROVIDER=telegram, REPOS={repos}")

    # 5. tests
    sent = tg(token, "sendMessage", {"chat_id": chat_id,
              "text": "✅ issue-watcher is set up. New issues will show up here."})
    print("✓ Sent a test message - check Telegram" if sent.get("ok")
          else f"✗ Test message failed: {sent.get('description')}")
    run = subprocess.run(["gh", "workflow", "run", "watch.yml", "-R", repo, "-f", "test=true"],
                         capture_output=True, text=True)
    if run.returncode == 0:
        print("✓ Triggered the GitHub Actions test run - a second message arrives in ~1 min")
    else:
        print(f"✗ Couldn't trigger the Actions test run: {run.stderr.strip()}")
    print(f"\nDone. Runs every 5 min: https://github.com/{repo}/actions")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit("\nCancelled.")
