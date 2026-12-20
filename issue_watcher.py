#!/usr/bin/env python3
"""
issue-watcher: get a WhatsApp message the moment a new issue is opened
in any GitHub repo you choose.

Pure Python standard library - no pip install needed.

Usage:
    python3 issue_watcher.py            # run forever, polling every POLL_INTERVAL seconds
    python3 issue_watcher.py --once     # check once and exit (for cron)
    python3 issue_watcher.py --test     # send a test WhatsApp message and exit

Configuration lives in a .env file next to this script (see .env.example).
"""

from __future__ import annotations

import argparse
import base64
import json
import logging
import os
import re
import signal
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
USER_AGENT = "issue-watcher/1.0"
log = logging.getLogger("issue-watcher")


# --------------------------------------------------------------------------- #
# Config
# --------------------------------------------------------------------------- #

def load_dotenv(path: Path) -> None:
    """Minimal .env loader: KEY=VALUE lines, # comments, optional quotes.
    Real environment variables win over the file."""
    if not path.exists():
        return
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        os.environ.setdefault(key, value)


def env(name: str, default: str | None = None, required: bool = False) -> str:
    # Empty counts as unset (CI passes missing secrets as empty strings).
    value = os.environ.get(name) or default
    if required and not value:
        sys.exit(f"Missing required setting {name} (put it in .env)")
    return value or ""


def csv_env(name: str) -> list[str]:
    return [x.strip() for x in env(name).split(",") if x.strip()]


def file_repos(path: Path) -> list[str]:
    """Read owner/repo entries from a file: one per line (commas also work),
    blank lines and # comments ignored. A missing file means no entries."""
    if not path.exists():
        return []
    repos = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0]
        for item in line.split(","):
            item = item.strip()
            if not item:
                continue
            if item.count("/") != 1:
                sys.exit(f"Bad entry {item!r} in {path.name}: expected owner/repo")
            repos.append(item)
    return repos


def _squash(text: str) -> str:
    """Lowercase and drop spaces, hyphens and underscores, so the keyword
    "pretask" matches "PRE-TASK", "Pre Task" and "[PRE - Task 1]"."""
    return re.sub(r"[\s_-]+", "", text.lower())


def keyword_env(name: str) -> dict[str, list[str]]:
    """Parse "owner/repo:word|other word,owner2/repo2:word" into
    {"owner/repo": ["word", "other word"], ...}."""
    watch: dict[str, list[str]] = {}
    for item in csv_env(name):
        repo, _, words = item.partition(":")
        keywords = [w.strip() for w in words.split("|") if _squash(w)]
        if "/" not in repo or not keywords:
            sys.exit(f"Bad {name} entry {item!r}: expected owner/repo:word|word")
        watch[repo.strip()] = keywords
    return watch


# --------------------------------------------------------------------------- #
# HTTP helper
# --------------------------------------------------------------------------- #

class HTTPError(Exception):
    def __init__(self, status: int, body: str, headers: dict):
        super().__init__(f"HTTP {status}: {body[:300]}")
        self.status, self.body, self.headers = status, body, headers


def http(method: str, url: str, *, headers: dict | None = None,
         data: bytes | None = None, timeout: int = 20):
    """Returns (status, headers, body_text). 304 is returned, not raised."""
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("User-Agent", USER_AGENT)
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, dict(resp.headers), resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        if e.code == 304:
            return 304, dict(e.headers), body
        raise HTTPError(e.code, body, dict(e.headers)) from None


# --------------------------------------------------------------------------- #
# WhatsApp senders
# --------------------------------------------------------------------------- #

class Sender:
    max_len = 4000

    def send(self, text: str) -> None:
        raise NotImplementedError

    def clip(self, text: str) -> str:
        return text if len(text) <= self.max_len else text[: self.max_len - 1] + "…"


class ConsoleSender(Sender):
    """Prints instead of sending - for trying things out."""
    def send(self, text: str) -> None:
        print("\n" + "=" * 60 + "\n" + text + "\n" + "=" * 60, flush=True)


class CallMeBotSender(Sender):
    """Free, personal-use WhatsApp API. Setup takes ~1 minute (see README)."""
    max_len = 1500

    def __init__(self):
        self.phone = env("CALLMEBOT_PHONE", required=True)
        self.apikey = env("CALLMEBOT_APIKEY", required=True)

    def send(self, text: str) -> None:
        qs = urllib.parse.urlencode(
            {"phone": self.phone, "text": self.clip(text), "apikey": self.apikey})
        status, _, body = http("GET", f"https://api.callmebot.com/whatsapp.php?{qs}")
        # CallMeBot answers 200 even on some errors; check the body.
        if status != 200 or "error" in body.lower()[:500]:
            raise RuntimeError(f"CallMeBot failed ({status}): {body[:300]}")


class TwilioSender(Sender):
    """Twilio WhatsApp (sandbox works for personal use)."""
    max_len = 1600

    def __init__(self):
        self.sid = env("TWILIO_ACCOUNT_SID", required=True)
        self.token = env("TWILIO_AUTH_TOKEN", required=True)
        self.from_ = env("TWILIO_WHATSAPP_FROM", "+14155238886")  # Twilio sandbox number
        self.to = env("WHATSAPP_TO", required=True)

    def send(self, text: str) -> None:
        wa = lambda n: n if n.startswith("whatsapp:") else f"whatsapp:{n}"
        data = urllib.parse.urlencode(
            {"From": wa(self.from_), "To": wa(self.to), "Body": self.clip(text)}).encode()
        auth = base64.b64encode(f"{self.sid}:{self.token}".encode()).decode()
        http("POST", f"https://api.twilio.com/2010-04-01/Accounts/{self.sid}/Messages.json",
             headers={"Authorization": f"Basic {auth}",
                      "Content-Type": "application/x-www-form-urlencoded"},
             data=data)


class MetaSender(Sender):
    """Official WhatsApp Cloud API (Meta). Free-form text only arrives inside the
    24h window after you last messaged the business number - see README."""
    max_len = 4000

    def __init__(self):
        self.token = env("META_ACCESS_TOKEN", required=True)
        self.phone_id = env("META_PHONE_NUMBER_ID", required=True)
        self.to = env("WHATSAPP_TO", required=True).lstrip("+")
        self.version = env("META_API_VERSION", "v21.0")

    def send(self, text: str) -> None:
        payload = {"messaging_product": "whatsapp", "to": self.to, "type": "text",
                   "text": {"body": self.clip(text), "preview_url": True}}
        http("POST", f"https://graph.facebook.com/{self.version}/{self.phone_id}/messages",
             headers={"Authorization": f"Bearer {self.token}",
                      "Content-Type": "application/json"},
             data=json.dumps(payload).encode())


class TelegramSender(Sender):
    """Telegram bot - free, instant, no expiry. Setup in README."""
    max_len = 4096

    def __init__(self):
        self.token = env("TELEGRAM_BOT_TOKEN", required=True)
        self.chat_id = env("TELEGRAM_CHAT_ID", required=True)

    def _post(self, text: str, markdown: bool) -> None:
        payload = {"chat_id": self.chat_id, "text": self.clip(text),
                   "disable_web_page_preview": True}
        if markdown:
            payload["parse_mode"] = "Markdown"
        http("POST", f"https://api.telegram.org/bot{self.token}/sendMessage",
             headers={"Content-Type": "application/json"},
             data=json.dumps(payload).encode())

    def send(self, text: str) -> None:
        try:
            self._post(text, markdown=True)
        except HTTPError as e:
            # Issue titles with stray * _ ` [ break Markdown parsing -> send plain.
            if e.status == 400 and "parse" in e.body.lower():
                self._post(text, markdown=False)
            else:
                raise


class MultiSender(Sender):
    """Sends to several providers. Only fails if every one of them fails,
    so a broken provider can't cause duplicates on the working ones."""

    def __init__(self, senders: dict[str, Sender]):
        self.senders = senders

    def send(self, text: str) -> None:
        errors = []
        for name, s in self.senders.items():
            try:
                s.send(text)
            except Exception as e:
                log.error("%s send failed: %s", name, e)
                errors.append(f"{name}: {e}")
        if len(errors) == len(self.senders):
            raise RuntimeError("all providers failed - " + "; ".join(errors))


SENDERS = {"console": ConsoleSender, "callmebot": CallMeBotSender,
           "twilio": TwilioSender, "meta": MetaSender, "telegram": TelegramSender}


def build_sender(spec: str) -> Sender:
    names = [n.strip().lower() for n in spec.split(",") if n.strip()] or ["console"]
    unknown = [n for n in names if n not in SENDERS]
    if unknown:
        sys.exit(f"Unknown provider(s) {', '.join(unknown)}; choose from: {', '.join(SENDERS)}")
    if len(names) == 1:
        return SENDERS[names[0]]()
    return MultiSender({n: SENDERS[n]() for n in names})


def print_telegram_chat_ids() -> None:
    """Helper: after you message your bot, show the chat id(s) it has seen."""
    token = env("TELEGRAM_BOT_TOKEN", required=True)
    _, _, body = http("GET", f"https://api.telegram.org/bot{token}/getUpdates")
    chats = {}
    for upd in json.loads(body).get("result", []):
        msg = upd.get("message") or upd.get("channel_post") or {}
        chat = msg.get("chat")
        if chat:
            chats[chat["id"]] = chat.get("username") or chat.get("title") or chat.get("first_name")
    if not chats:
        print("No messages yet. Open your bot in Telegram, press Start (or send 'hi'), "
              "then run this again.")
    for cid, who in chats.items():
        print(f"TELEGRAM_CHAT_ID={cid}    ({who})")


# --------------------------------------------------------------------------- #
# GitHub polling
# --------------------------------------------------------------------------- #

class State:
    """Remembers, per repo, the highest issue/PR number already handled and the
    ETag of the last response (304 Not Modified replies don't use rate limit)."""

    def __init__(self, path: Path):
        self.path = path
        self.data: dict = json.loads(path.read_text()) if path.exists() else {}

    def repo(self, name: str) -> dict:
        return self.data.setdefault(name.lower(), {})

    def save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=2))
        tmp.replace(self.path)


class Watcher:
    def __init__(self, sender: Sender, state: State):
        self.sender = sender
        self.state = state
        # repos.txt (versioned, edit it in a PR) plus REPOS from the environment.
        # dict.fromkeys drops duplicates and keeps the order.
        repos_file = Path(env("REPOS_FILE", str(HERE / "repos.txt")))
        self.repos = list(dict.fromkeys(file_repos(repos_file) + csv_env("REPOS")))
        # Repos where only issues whose title contains a keyword are sent.
        self.keyword_watch = keyword_env("KEYWORD_WATCH")
        if not self.repos and not self.keyword_watch:
            sys.exit("Add repos to repos.txt (one owner/repo per line) "
                     "or set REPOS in .env, e.g. REPOS=owner/repo,other/repo")
        self.token = env("GITHUB_TOKEN")
        self.labels_any = {l.lower() for l in csv_env("LABELS_ANY")}
        self.ignore_authors = {a.lower() for a in csv_env("IGNORE_AUTHORS")}
        self.body_preview = int(env("BODY_PREVIEW_CHARS", "280"))
        if not self.token:
            log.warning("No GITHUB_TOKEN set: limited to 60 API calls/hour. "
                        "Add a token for 5000/hour.")

    def gh_headers(self, etag: str | None) -> dict:
        h = {"Accept": "application/vnd.github+json",
             "X-GitHub-Api-Version": "2022-11-28"}
        if self.token:
            h["Authorization"] = f"Bearer {self.token}"
        if etag:
            h["If-None-Match"] = etag
        return h

    def fetch_recent(self, repo: str, etag: str | None):
        # The issues endpoint returns issues AND pull requests, newest first.
        url = (f"https://api.github.com/repos/{repo}/issues"
               "?state=all&sort=created&direction=desc&per_page=50")
        status, headers, body = http("GET", url, headers=self.gh_headers(etag))
        new_etag = headers.get("ETag") or headers.get("Etag")
        if status == 304:
            return None, etag
        return json.loads(body), new_etag

    def targets(self) -> list[tuple[str, list[str] | None]]:
        """(repo, keywords) pairs to check; keywords is None for REPOS entries."""
        return ([(r, None) for r in self.repos]
                + list(self.keyword_watch.items()))

    @staticmethod
    def matched_keyword(issue: dict, keywords: list[str]) -> str | None:
        title = _squash(issue.get("title") or "")
        return next((k for k in keywords if _squash(k) in title), None)

    def wanted(self, issue: dict, keywords: list[str] | None = None) -> bool:
        if "pull_request" in issue:
            return False
        author = (issue.get("user") or {}).get("login", "").lower()
        if author in self.ignore_authors:
            return False
        if keywords is not None:
            # Keyword watches skip the label filter: these issues rarely have labels yet.
            return self.matched_keyword(issue, keywords) is not None
        if self.labels_any:
            names = {l["name"].lower() for l in issue.get("labels", [])}
            if not names & self.labels_any:
                return False
        return True

    def format(self, repo: str, issue: dict, keywords: list[str] | None = None) -> str:
        labels = ", ".join(l["name"] for l in issue.get("labels", []))
        body = re.sub(r"<!--.*?-->", " ", issue.get("body") or "", flags=re.S)  # template comments
        body = re.sub(r"^\s*#+\s*", "", body, flags=re.M)                      # markdown headings
        body = " ".join(body.split())
        if len(body) > self.body_preview:
            body = body[: self.body_preview] + "…"
        header = f"🐛 *New issue* in {repo}"
        if keywords is not None:
            header = f"🎯 *Keyword match* ({self.matched_keyword(issue, keywords)}) in {repo}"
        lines = [
            header,
            f"*#{issue['number']}: {issue['title']}*",
            f"by @{issue['user']['login']}" + (f" · 🏷 {labels}" if labels else ""),
        ]
        if body:
            lines += ["", body]
        lines += ["", issue["html_url"],
                  f"`gh issue view {issue['number']} -R {repo}`"]
        return "\n".join(lines)

    def check_repo(self, repo: str, keywords: list[str] | None = None) -> None:
        # A keyword watch keeps its own state, so a repo can be in both lists.
        st = self.state.repo(repo if keywords is None else f"{repo}#keywords")
        items, etag = self.fetch_recent(repo, st.get("etag"))
        if items is None:
            log.debug("%s: no changes (304)", repo)
            return

        newest = max((i["number"] for i in items), default=0)
        if "last_number" not in st:
            # First time we see this repo: set a baseline, don't spam old issues.
            st["last_number"] = newest
            st["etag"] = etag
            log.info("%s: baseline set at #%s - watching for anything newer", repo, newest)
            return

        last = st["last_number"]
        fresh = sorted((i for i in items if i["number"] > last), key=lambda i: i["number"])
        for item in fresh:
            if self.wanted(item, keywords):
                log.info("%s: new issue #%s %s", repo, item["number"], item["title"])
                # If sending fails we raise before advancing last_number,
                # so the issue is retried on the next poll.
                self.sender.send(self.format(repo, item, keywords))
            st["last_number"] = item["number"]
            self.state.save()

        # Only remember the ETag once everything in this response was handled,
        # otherwise a failed send would be hidden behind a 304 forever.
        st["etag"] = etag

        if len(fresh) == len(items) and items:
            log.warning("%s: more than %s new items since last check; "
                        "some older ones may have been skipped", repo, len(items))

    def send_latest(self, n: int) -> None:
        """Send the n most recently opened issues across all watched repos
        (ignores and doesn't touch state) - handy to preview what alerts look like."""
        found = []
        for repo, keywords in self.targets():
            try:
                items, _ = self.fetch_recent(repo, None)
                found += [(i["created_at"], repo, i, keywords)
                          for i in items if self.wanted(i, keywords)]
            except Exception as e:
                log.error("%s: %s", repo, e)
        for _, repo, issue, keywords in sorted(found, key=lambda t: t[0], reverse=True)[:n]:
            self.sender.send(self.format(repo, issue, keywords))
            log.info("Sent latest issue %s#%s", repo, issue["number"])

    def check_all(self) -> None:
        for repo, keywords in self.targets():
            try:
                self.check_repo(repo, keywords)
            except HTTPError as e:
                if e.status in (403, 429):
                    reset = e.headers.get("X-RateLimit-Reset") or e.headers.get("x-ratelimit-reset")
                    wait = e.headers.get("Retry-After")
                    log.error("%s: rate limited (retry-after=%s, reset=%s). "
                              "Add a GITHUB_TOKEN or raise POLL_INTERVAL.", repo, wait, reset)
                elif e.status == 404:
                    log.error("%s: not found (typo, or private repo without token access)", repo)
                else:
                    log.error("%s: GitHub error %s", repo, e)
            except Exception as e:  # network blip, sender failure, etc.
                log.error("%s: %s", repo, e)
            finally:
                self.state.save()


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #

def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--once", action="store_true", help="check once and exit")
    ap.add_argument("--test", action="store_true", help="send a test message and exit")
    ap.add_argument("--latest", type=int, metavar="N", default=0,
                    help="send the N newest existing issues as a preview and exit")
    ap.add_argument("--telegram-chat-id", action="store_true",
                    help="print the chat id of whoever messaged your Telegram bot")
    ap.add_argument("--env", default=str(HERE / ".env"), help="path to .env file")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()

    load_dotenv(Path(args.env))
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")

    if args.telegram_chat_id:
        print_telegram_chat_ids()
        return

    # Comma-separated list, e.g. "telegram" or "telegram,callmebot".
    provider = env("WHATSAPP_PROVIDER", "console")
    sender = build_sender(provider)

    if args.test:
        sender.send("✅ issue-watcher is connected. You'll get new GitHub issues here.")
        log.info("Test message sent via %s", provider)
        return

    state = State(Path(env("STATE_FILE", str(HERE / "state.json"))))
    watcher = Watcher(sender, state)
    interval = max(10, int(env("POLL_INTERVAL", "60")))
    if not watcher.token:
        # Unauthenticated: 60 requests/hour total, and 304s still count.
        floor = 65 * len(watcher.targets())
        if interval < floor:
            log.warning("Without a token, raising POLL_INTERVAL to %ss to stay under "
                        "GitHub's 60 requests/hour limit", floor)
            interval = floor

    if args.latest:
        watcher.send_latest(args.latest)
        return

    if args.once:
        watcher.check_all()
        return

    stop = False
    def _stop(*_):
        nonlocal stop
        stop = True
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    log.info("Watching %s via %s every %ss",
             ", ".join(r for r, _ in watcher.targets()), provider, interval)
    while not stop:
        watcher.check_all()
        for _ in range(interval):
            if stop:
                break
            time.sleep(1)
    log.info("Stopped.")


if __name__ == "__main__":
    main()
