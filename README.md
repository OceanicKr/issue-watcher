# issue-watcher

Get a WhatsApp or Telegram message within about a minute of someone opening an issue on any GitHub repo you pick, so you can be first to fix it.

- Pure Python 3 standard library, nothing to `pip install`
- Works with **any public repo**, including ones you don't own. It polls the GitHub API, so you don't need webhooks or admin access.
- Uses ETags, so idle checks are cheap and don't use up your rate limit (with a token)
- Doesn't spam you with old issues on first run: it records the current newest issue and only tells you about later ones
- If a WhatsApp send fails, it tries again on the next check
- Optional filters: only certain labels (`good first issue`, `bug`, …), and skipping bot authors

Example message:

```
🐛 New issue in fastapi/fastapi
#12345: Crash when using Depends with async generator
by @someone · 🏷 bug

Steps to reproduce: create an endpoint that …

https://github.com/fastapi/fastapi/issues/12345
gh issue view 12345 -R fastapi/fastapi
```

## Quick start

```bash
cp .env.example .env
```

1. Put the repos you want into [`repos.txt`](repos.txt), one `owner/repo` per line (`#` starts a comment). Change this list through a pull request, so every addition is reviewed and kept in the history. To add a repo only on one machine, put it in `REPOS=` in `.env` instead; that list is added on top of `repos.txt`.
2. Add a GitHub token. If you use the `gh` CLI, run `gh auth token` and paste the output into `GITHUB_TOKEN=`.
3. Try it with `WHATSAPP_PROVIDER=console` first (it prints messages to the terminal instead of sending them):

```bash
python3 issue_watcher.py --once -v
```

4. Set up a WhatsApp provider (below), then send a test message:

```bash
python3 issue_watcher.py --test
```

5. Run it for real:

```bash
python3 issue_watcher.py
```

## Providers

Set `WHATSAPP_PROVIDER` to one of these, or to several separated by commas (e.g. `telegram,callmebot`). With several, an alert counts as delivered if at least one of them gets it through.

| Provider | Cost | Setup | Notes |
|---|---|---|---|
| **telegram** | Free | 2 min | Instant and reliable, with no limits or expiry. Recommended. |
| **callmebot** | Free | 1 min | WhatsApp. Unofficial; sometimes closed to new signups ("bot is full"). |
| **twilio** | Free sandbox, then paid | 5 min | Reliable. The sandbox needs a re-join message every 72h. |
| **meta** | Free tier | 15+ min | Official Cloud API. Plain text only arrives within 24h of your last message to the bot. |

### Telegram (recommended)
**Shortcut for GitHub Actions:** create the bot (steps 1–2 below), then run `python3 setup_telegram.py`. It asks for the token, finds your chat ID, saves the secrets and variables to the repo, and sends a test message.

1. In Telegram, open **@BotFather**, send `/newbot`, and pick a name and a username ending in `bot`.
2. BotFather replies with a token like `123456789:AAH...`. That's your `TELEGRAM_BOT_TOKEN`.
3. Open your new bot (BotFather links to it) and press **Start**.
4. Get your chat ID with either of these:
   - Open `https://api.telegram.org/bot<TOKEN>/getUpdates` in a browser and copy the number after `"chat":{"id":`
   - Or run `TELEGRAM_BOT_TOKEN=<TOKEN> python3 issue_watcher.py --telegram-chat-id`
5. Set `WHATSAPP_PROVIDER=telegram`, `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`.

### CallMeBot
1. Save **+34 644 51 95 23** in your phone contacts. (Check https://www.callmebot.com/blog/free-api-whatsapp-messages/ for the current number.)
2. Send it the WhatsApp message `I allow callmebot to send me messages`.
3. It replies with your API key. Put that in `.env`:
   ```
   WHATSAPP_PROVIDER=callmebot
   CALLMEBOT_PHONE=+91XXXXXXXXXX
   CALLMEBOT_APIKEY=123456
   ```

### Twilio
1. Create a free account and open **Messaging → Try it out → Send a WhatsApp message**.
2. Send the `join <word>` code from your phone to the sandbox number.
3. Fill in `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN` and `WHATSAPP_TO`, and set `WHATSAPP_PROVIDER=twilio`.

### Meta Cloud API
1. Create an app at developers.facebook.com and add the WhatsApp product.
2. Copy the temporary access token and the Phone number ID, and add your number as a recipient.
3. Fill in `META_ACCESS_TOKEN`, `META_PHONE_NUMBER_ID` and `WHATSAPP_TO`, and set `WHATSAPP_PROVIDER=meta`.
4. Send the business number a message from your phone every day. This keeps the 24h window open so plain-text alerts arrive.

## Run it 24/7 for free

### Option A: GitHub Actions (no server, no credit card)
The workflow in [.github/workflows/watch.yml](.github/workflows/watch.yml) runs the watcher on GitHub's servers every 5 minutes.

1. Push this folder to a **public** GitHub repo. Actions minutes are unlimited for public repos. Your secrets stay hidden even in a public repo.
2. In the repo, go to **Settings → Secrets and variables → Actions** and add:
   - **Variables:** `WHATSAPP_PROVIDER` (e.g. `telegram`), and optionally `REPOS` (extra repos on top of `repos.txt`), `LABELS_ANY` and `KEYWORD_WATCH`. The workflow stays idle until `WHATSAPP_PROVIDER` is set.
   - **Secrets:** your provider's keys, e.g. `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`
3. Go to **Actions → Issue watcher → Run workflow**, tick *send test message*, and check that the message reaches your phone.

You don't need a GitHub token, because the workflow uses the one built into Actions. The last-seen issue numbers are kept in the Actions cache between runs. The workflow also re-enables itself on each run, so GitHub doesn't switch it off after 60 days without activity.

Trade-off: alerts arrive 5 to 15 minutes after an issue is opened, because GitHub's scheduler runs late at busy times.

### Option B: Oracle Cloud Always Free VM (fastest alerts)
Oracle's Always Free tier gives you a small Linux VM that runs permanently at no cost. Signup needs a card for identity verification; the free resources aren't charged. The smallest VM is plenty for this script. On the VM:

```bash
git clone <your repo> ~/OpenSource && cd ~/OpenSource && cp .env.example .env   # then edit .env
```

Then install the systemd service as described below. This gives you alerts within about 60 seconds.

### systemd (any Linux machine you keep on)
See the comments at the top of [issue-watcher.service](issue-watcher.service).

**cron**, as an alternative (checks every minute):
```
* * * * * cd ~/OpenSource && /usr/bin/python3 issue_watcher.py --once >> watcher.log 2>&1
```

Your laptop has to be on for either one to work. For 24/7 alerts, use Option A or B above, or a Raspberry Pi / old phone running Termux.

## Tips for getting your fix in first

- Choose active repos where maintainers merge outside PRs. Look at recent merged PRs from non-members.
- Use `LABELS_ANY=good first issue,help wanted,bug` so you only hear about issues that are open to contributors.
- Use `KEYWORD_WATCH` for busy repos where you only care about certain issues. It alerts only when the
  title contains one of the words, and the message starts with 🎯. For example, to hear when KubeEdge
  posts LFX mentorship projects and when the first pre-task write-ups appear:
  ```
  KEYWORD_WATCH=cncf/mentoring:kubeedge|ianvs,kubeedge/ianvs:pre-task|pre-test|lfx|mentorship
  ```
  Matching ignores case, spaces, hyphens and underscores (`pre-task` matches `[PRE - Task 1]`).
  `LABELS_ANY` doesn't apply to these repos. A repo can be in both `REPOS` and `KEYWORD_WATCH`.
- When the alert arrives, comment on the issue right away ("I'd like to work on this"), then open a draft PR fast.
- Read each repo's `CONTRIBUTING.md` before your first PR, so you don't get bounced over style or CLA problems.

## Files
- `issue_watcher.py`: the watcher
- `repos.txt`: the repos to watch, one per line
- `.env`: your settings (git-ignored)
- `state.json`: the last issue number seen per repo (git-ignored). Delete a repo's entry to reset its baseline.
