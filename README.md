# 🤖 Reddit Trigger Bot

A Python bot that monitors a set of subreddits for trigger words, and replies whenever someone tags it, with a random pre-approved message. Configuration is stored in **PostgreSQL** and editable live via a **web UI** — no restarts needed.

---

## ✨ Features

| Feature | Detail |
|---|---|
| 🎯 Trigger detection | Case-insensitive; matches anywhere in the text, or whole words only (`TRIGGER_MATCH`) |
| 📣 Mentions | Replies when someone tags the bot (u/YourBot) anywhere on Reddit, no trigger word needed |
| 🎲 Random responses | Picks randomly from your approved reply pool, never the same one twice in a row |
| 🚦 Rate limits | Optional hourly cap, per-user cooldown and per-thread limit (all off by default) |
| 🚫 Blocklist | Never reply to listed users (AutoModerator and the bot itself are always skipped) |
| 💾 Postgres persistence | All config and reply history stored in a database |
| 🔄 Hot-reload | Edit config live — the bot picks up changes within `DB_POLL_INTERVAL` seconds (default 10) |
| 📡 Stream restart | Changing the subreddit list automatically restarts the comment stream |
| 🌐 Web UI | Browser-based control panel to edit config and view analytics |
| 📊 Analytics | Stats on subreddits, trigger words, keyword vs mention replies, activity by hour/day, top authors |
| 🐳 Docker | One-command deploy with `docker compose up` |
| 🔁 Auto-recovery | Bot recovers automatically from network/API errors |

---

## 📁 Project Structure

```
simple-reddit-trigger-bot/        ← repo root
├── src/
│   └── redditbot/                ← installable Python package
│       ├── __init__.py
│       ├── __main__.py           # python -m redditbot / reddit-bot CLI, logging setup
│       ├── bot.py                # Comment stream, trigger matching, reply logic
│       ├── bot_state.py          # Heartbeat shared with the /health endpoint
│       ├── config.py             # Settings from environment variables
│       ├── defaults.json         # First-run config and branding (edit this to make your own bot)
│       ├── defaults.py           # Loads and checks the defaults file
│       ├── validation.py         # Config rules shared by the Web UI and the defaults file
│       ├── watcher.py            # BotDataWatcher (hot-reload from Postgres)
│       ├── db.py                 # All Postgres operations + analytics queries
│       ├── web_ui.py             # Flask web UI + REST API (served by waitress)
│       └── templates/
│           └── index.html        # Browser UI (Config + Analytics tabs)
├── tests/
│   ├── conftest.py               # Shared fixtures (DB tests skip without DATABASE_URL)
│   ├── test_bot.py               # Trigger matching, response selection
│   ├── test_bot_logic.py         # Reply flow, mentions, rate limits, main loop (mocked)
│   ├── test_watcher.py           # Hot-reload
│   ├── test_main.py              # Entry point: credential check, startup order, logging
│   ├── test_config.py            # Env var parsing, credentials, compose wiring, branding
│   ├── test_defaults.py          # Defaults file loading, validation, branding from it
│   ├── test_web_ui.py            # API, auth, validation, size limits, stats, health
│   ├── test_db.py                # DB helpers without a DB
│   └── test_db_analytics.py      # DB + analytics integration tests (needs Postgres)
├── .github/workflows/ci.yml      # Lint + tests against Postgres
├── main.py                       # Convenience root entry point
├── pyproject.toml                # Package metadata, dependencies, tool config
├── Dockerfile
├── docker-compose.yml
├── .env.example
└── README.md
```

---

## 🚀 Quick Start (Docker — recommended)

### 1. Clone the repo
```bash
git clone https://github.com/fzanettini/simple-reddit-trigger-bot.git
cd simple-reddit-trigger-bot
```

### 2. Set up credentials
```bash
cp .env.example .env
```

Edit `.env` (see [Getting Reddit credentials](#-getting-reddit-api-credentials)). At minimum:
```env
REDDIT_CLIENT_ID=your_client_id
REDDIT_CLIENT_SECRET=your_client_secret
REDDIT_USERNAME=your_bot_username
REDDIT_PASSWORD=your_bot_password
POSTGRES_PASSWORD=pick_a_strong_password
WEB_UI_PASSWORD=pick_another_strong_password
```

With Docker Compose you don't need `DATABASE_URL`: it is built from `POSTGRES_PASSWORD` and points at the bundled Postgres.

> **Deploying with Dockhand, Portainer or a similar tool?** You don't need a `.env` file. Enter the same variables in the tool's environment-variable settings for the stack. `docker-compose.yml` passes each one to the bot, and if a required one is missing, Compose names it when you deploy. Empty values mean "use the default".

### 3. Start everything
```bash
docker compose up -d
```

Postgres starts first, tables are created automatically, defaults are seeded, then the bot connects.

### 4. Open the Web UI
```
http://localhost:5000
```

Log in with `WEB_UI_USERNAME` (default `admin`) and `WEB_UI_PASSWORD`. **If `WEB_UI_PASSWORD` is empty, the UI only listens on `127.0.0.1` inside the container and is not reachable from your browser.** This is deliberate, so the UI is never exposed without a password.

> On first run the bot only watches **r/test** (set in [`defaults.json`](#-making-your-own-bot)). Change the subreddits in the UI once you're happy with your triggers and responses, and check each subreddit's rules on bots first.

---

## 🛠 Local Development (without Docker)

### 1. Create a virtual environment
```bash
python -m venv .venv
source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -e ".[dev]"       # installs package + dev deps (pytest, ruff…)
```

### 2. Set up Postgres
Make sure you have a local Postgres instance running, then create a database:
```sql
CREATE DATABASE reddit_bot;
```

### 3. Configure `.env`
```bash
cp .env.example .env
# Edit .env — set the Reddit credentials and DATABASE_URL
```

Running locally, the UI works without a password at `http://127.0.0.1:5000`.

### 4. Run
```bash
python main.py          # convenience wrapper
python -m redditbot     # run as a module
reddit-bot              # console script installed by pip
```

### 5. Lint and test
```bash
ruff check .
pytest
```

Tests that need Postgres are skipped unless `DATABASE_URL` is set, and `pytest` lists any skipped tests at the end of the run. To run the full suite, start a **throwaway** Postgres with Docker. Never point the tests at the bot's real database: they empty its tables.

```powershell
# Once: create the test database container (port 5433 avoids clashing with a local Postgres)
docker run -d --name reddit-bot-test -p 5433:5432 -e POSTGRES_PASSWORD=test -e POSTGRES_DB=reddit_bot_test postgres:16-alpine

# Each session (PowerShell; in bash use `export VAR=value`)
docker start reddit-bot-test
$env:DATABASE_URL = "postgresql://postgres:test@localhost:5433/reddit_bot_test"
$env:REQUIRE_DB = "1"   # fail instead of skipping if the database isn't reachable
pytest
```

CI runs the full suite against Postgres on every push and pull request, with `REQUIRE_DB` set, so database tests can never be skipped there without failing the build.

---

## ⚙️ Configuration

### Bot config (Web UI)

Stored in the **`bot_config` Postgres table** and edited in the Web UI:

| Setting | Description |
|---|---|
| `subreddits` | Subreddits to monitor (`r/` prefix optional) |
| `trigger_words` | Words/phrases that trigger a reply (case-insensitive; see [Matching](#-matching-and-mentions)) |
| `responses` | Pool of approved replies — one is chosen at random |
| `blocked_users` | Usernames the bot never replies to (`u/` prefix optional) |

### Environment variables

| Variable | Required | Default | Description |
|---|---|---|---|
| `REDDIT_CLIENT_ID` | ✅ | — | Reddit app client ID |
| `REDDIT_CLIENT_SECRET` | ✅ | — | Reddit app client secret |
| `REDDIT_USERNAME` | ✅ | — | Bot's Reddit username |
| `REDDIT_PASSWORD` | ✅ | — | Bot's Reddit password |
| `REDDIT_USER_AGENT` | ❌ | `python:reddit-trigger-bot:v1.0 (by /u/<username>)` | Reddit API user agent |
| `DATABASE_URL` | ✅ (non-Docker) | — | Postgres connection string |
| `POSTGRES_PASSWORD` | ✅ (Docker) | — | Password for the bundled Postgres |
| `WEB_UI_USERNAME` | ❌ | `admin` | Web UI login username |
| `WEB_UI_PASSWORD` | ❌ | _(empty)_ | Web UI password. Empty = UI only on `127.0.0.1` |
| `WEB_UI_HOST` / `WEB_UI_PORT` | ❌ | `0.0.0.0` / `5000` | Web UI bind address |
| `BRAND_*` | ❌ | — | Web UI branding, see [Branding](#-branding) |
| `BOT_DEFAULTS_FILE` | ❌ | _(built-in)_ | Path to your own first-run defaults file, see [Making your own bot](#-making-your-own-bot) |
| `TRIGGER_MATCH` | ❌ | `substring` | `substring`: match anywhere in the text. `word`: whole words only |
| `REPLY_TO_MENTIONS` | ❌ | `true` | Reply when someone tags the bot (u/YourBot) anywhere on Reddit |
| `MAX_REPLIES_PER_HOUR` | ❌ | `0` (off) | Max replies in total per rolling hour |
| `AUTHOR_COOLDOWN_HOURS` | ❌ | `0` (off) | Don't reply to the same user again within this many hours |
| `MAX_REPLIES_PER_SUBMISSION` | ❌ | `0` (off) | Max replies in a single post's comment thread |
| `DB_POLL_INTERVAL` | ❌ | `10` | Seconds between config change checks |
| `STREAM_IDLE_SLEEP` | ❌ | `5` | Seconds to wait after a poll with no new comments |
| `STREAM_PAUSE_ON_ERROR` | ❌ | `60` | Seconds to wait after a Reddit/network error. Also the first wait after a failed login, which then doubles up to 15 minutes |
| `LOG_LEVEL` | ❌ | `INFO` | Logging level |
| `LOG_FILE` | ❌ | _(empty)_ | Also log to this file (stdout is always on) |
| `TIMEZONE` | ❌ | `UTC` | Timezone for log timestamps and the analytics tab's default, as an IANA name like `Europe/London` or `America/Sao_Paulo` |

All rate limits are off (`0`) by default. Without them, the only brakes are Reddit's own limits on the account. A broad trigger (with substring matching, `the` matches almost every comment) or a burst of mentions can then post many replies quickly, which risks bans from subreddits or the account being flagged as spam. Consider an hourly cap sized above your normal traffic, e.g. `MAX_REPLIES_PER_HOUR=60`.

---

## 🧩 Making Your Own Bot

This repo is a template. The first-run config and the Web UI branding come from [`src/redditbot/defaults.json`](src/redditbot/defaults.json), so a bot built on it usually only needs its own copy of that file:

```json
{
  "subreddits":    ["learnpython", "python"],
  "trigger_words": ["help me", "anyone know"],
  "responses":     ["Hey! Have you checked the wiki?", "Great question!"],
  "blocked_users": ["some_other_bot"],
  "branding":      { "name": "HelperBot", "icon": "🦉", "accent_color": "#1e90ff" }
}
```

- `subreddits`, `trigger_words` and `responses` are required, non-empty lists. `blocked_users` and `branding` are optional.
- The lists follow the same rules as a save in the Web UI (see [Web UI](#-web-ui)). `branding` takes the `BRAND_*` settings without the prefix, in lower case: `name`, `tagline`, `icon`, `logo_url`, `accent_color`.
- The file is only read into an **empty** database. Once the bot has a config, edit it in the Web UI; changing the file afterwards has no effect on it. Branding is read at every start, and a `BRAND_*` variable overrides the file's value.
- An invalid file stops the bot at startup with a message naming the file and the problem.

To keep pulling in template updates, start your bot from this repo's history and keep it as a remote:

```bash
git clone https://github.com/fzanettini/simple-reddit-trigger-bot.git my-bot
cd my-bot
git remote rename origin template
git remote add origin https://github.com/you/my-bot.git
# edit src/redditbot/defaults.json and README.md, commit, then:
git push -u origin main

git pull template main   # later: bring in template fixes
```

Without changing the code, a Docker deployment can also use another file: mount it into the container and set `BOT_DEFAULTS_FILE` to its path (e.g. `./my-defaults.json:/app/my-defaults.json:ro` and `BOT_DEFAULTS_FILE=/app/my-defaults.json`).

---

## 🎯 Matching and Mentions

**Trigger words** are always case-insensitive. A space in a trigger matches any spacing in the comment, including line breaks. `TRIGGER_MATCH` decides whether a trigger may be part of a longer word:

| Trigger | Comment | `substring` (default) | `word` |
|---|---|---|---|
| `cat` | "Catnip" | ✅ | ❌ |
| `catnip` | "CATNIP!" / "Catnip's" | ✅ | ✅ |
| `help` | "that's helpful" | ✅ | ❌ |
| `cat nip` | "Catnip" | ❌ (the space matters) | ❌ |

With `substring`, keep triggers specific: a short trigger like `help` also fires on "helpful" and "helping".

**Mentions:** when someone writes `u/YourBot` in a comment, Reddit sends the bot a "username mention" in its inbox. With `REPLY_TO_MENTIONS=true` the bot replies to those from **any subreddit**, with no trigger word needed. These still apply:
- the blocklist, plus skipping its own comments and AutoModerator;
- duplicate protection: a comment that contains a trigger *and* tags the bot gets one reply;
- the rate limits.

The analytics count keyword replies and mention replies separately (see [Analytics Tab](#-analytics-tab)). Mention replies have no trigger word, so they don't appear under Top Trigger Words.

Things to know about mentions:
- Reddit only sends a mention notification when a comment tags **3 users or fewer**, and only if the bot account's "username mentions" notifications are on (the default).
- Only mentions that arrive while the bot is running are answered. Mentions sent while it was stopped are skipped.
- Tags in post titles or post text aren't sent as mentions. Only comments are.
- Since mentions can come from any subreddit, check that subreddits where people summon the bot allow bots.

---

## 🗑️ Deleted Comments

| When the comment is deleted | What happens |
|---|---|
| Before the bot sees it | Either it never appears in the stream, or its text is already `[deleted]` and no trigger matches. |
| After it matched, before the reply is posted | Reddit rejects the reply. The bot logs a warning, records nothing, and moves on. The comment is not retried. |
| After the bot replied | Not detected. The reply stays up under a `[deleted]` parent and still counts in analytics and rate limits. |
| The author deletes their account | The comment's author is empty. The bot still replies, stores the author as empty, and skips the per-user cooldown (if enabled). |

Comments **removed by moderators** may still accept replies, so the bot can reply under a removed comment.

---

## 🗄️ Database Schema

Tables are created (and migrated) automatically on startup.

### `bot_config`
| Column | Type | Description |
|---|---|---|
| `key` | TEXT PK | `subreddits`, `trigger_words`, `responses`, or `blocked_users` |
| `value` | JSONB | Array of strings |
| `updated_at` | TIMESTAMPTZ | Updated on every save (drives hot-reload) |

### `replied_comments`
| Column | Type | Description |
|---|---|---|
| `comment_id` | TEXT PK | Reddit comment ID |
| `submission_id` | TEXT | Fullname of the post the comment is in (`t3_…`) |
| `subreddit` | TEXT | Which subreddit the comment was in |
| `source` | TEXT | Why the bot replied: `keyword` (a trigger word matched) or `mention` (it was tagged). Rows from older versions are `keyword` |
| `trigger` | TEXT | Which trigger word matched (empty for mentions) |
| `author` | TEXT | Reddit username of the commenter |
| `response` | TEXT | The reply the bot sent |
| `replied_at` | TIMESTAMPTZ | When the bot replied |

---

## 🌐 Web UI

### ⚙️ Config Tab
- **Subreddits / Trigger Words / Blocked Users** — tag-style inputs (type + Enter to add, `×` to remove)
- **Responses** — each response is a resizable textarea; add/remove freely
- **Save** — writes to Postgres; the bot hot-reloads within `DB_POLL_INTERVAL` seconds

Saved values are checked before they're stored: subreddit names and usernames must follow Reddit's naming rules, trigger words can be at most 100 characters, responses at most 10,000 (Reddit's comment limit), and each list at most 500 items. A save request larger than 6 MB is rejected.

### 📊 Analytics Tab
- **KPI cards** — total replies, keyword replies, mention replies, unique subreddits, unique authors, first/last reply
- **Replies over time** — sparkline chart with 7d / 30d / 90d toggle; a dashed line shows the mentions, and hovering a day shows the keyword/mention split
- **Replies by type** — trigger word vs tagged (u/YourBot)
- **Top subreddits**, **top trigger words**, **top authors**
- **Activity by hour** and **by day of week**
- **Timezone picker** — days, hours and dates are shown in the bot's `TIMEZONE` (UTC unless set); pick another timezone, such as your browser's, and this browser remembers it

### 🎨 Branding

Put your bot's name and look on the control panel with these optional environment variables. Set them like any other variable (`.env`, your deployment tool's settings, or `docker run -e`):

| Variable | Default | What it changes |
|---|---|---|
| `BRAND_NAME` | `Reddit Bot` | Header and browser tab title (max 60 characters) |
| `BRAND_TAGLINE` | _"Edit subreddits, triggers and responses live…"_ | Line under the header (max 200 characters) |
| `BRAND_ICON` | 🤖 | Emoji or short text before the name. Set it to `none` to hide it |
| `BRAND_LOGO_URL` | — | `http(s)://` image shown instead of the icon, also used as the tab icon |
| `BRAND_ACCENT_COLOR` | `#ff4500` | Header highlight colour, as `#rgb` or `#rrggbb` |

```env
BRAND_NAME=HelperBot
BRAND_ICON=🦉
BRAND_ACCENT_COLOR=#1e90ff
```

Invalid values (too long, not a hex colour, not an http(s) link) are logged as a warning at startup and replaced by the default. Branding is read when the bot starts, so restart the container after changing it (`docker compose up -d` does this when `.env` changes).

### Health check
`GET /health` (no auth) returns `200` when the database is reachable and the stream loop has ticked in the last 2 minutes, otherwise `503`. The Docker image uses it as its `HEALTHCHECK`.

---

## 🐳 Docker Reference

```bash
docker compose up -d                 # start all services in the background
docker compose logs -f bot           # view live bot logs
docker compose up -d --build bot     # rebuild after code changes
docker compose down                  # stop all services
docker compose down -v               # stop and wipe the database
```

---

## 📊 Analytics API

```
GET /api/stats?days=30&tz=Europe/London
```

`days` (1–365, default 30) controls the `over_time` window: one entry per day, oldest first and ending today, with zeros for days without replies. `tz` (default: `TIMEZONE`) is the IANA timezone that days and hours are counted in; an unknown name returns `400`. `first_reply` and `last_reply` are always UTC timestamps. Returns:

```json
{
  "timezone":     "Europe/London",
  "overview":     { "total_replies": 42, "keyword_replies": 35, "mention_replies": 7,
                    "unique_subreddits": 3, ... },
  "by_subreddit": [ { "subreddit": "learnpython", "replies": 20 }, ... ],
  "by_source":    [ { "source": "keyword", "replies": 35 },
                    { "source": "mention", "replies": 7 } ],
  "by_trigger":   [ { "trigger": "help me", "hits": 15 }, ... ],
  "by_hour":      [ { "hour": 0, "replies": 2 }, ... ],
  "by_dow":       [ { "day": "Mon", "replies": 8 }, ... ],
  "over_time":    [ { "day": "2026-09-01", "replies": 5, "keyword": 4, "mention": 1 }, ... ],
  "top_authors":  [ { "author": "some_user", "triggers": 4 }, ... ]
}
```

---

## 🔑 Getting Reddit API Credentials

1. Go to **https://www.reddit.com/prefs/apps**
2. Scroll down and click **"Create another app…"**
3. Fill in:
   - **Name**: anything (e.g. `my-trigger-bot`)
   - **Type**: select **script**
   - **Redirect URI**: `http://localhost:8080`
4. Click **Create app**
5. Copy the **client ID** (shown under the app name) and **client secret**
6. Use your bot account's **username** and **password** in `.env`

> ⚠️ Use an account with some karma that isn't brand new: Reddit rate-limits new accounts. Many subreddits ban bots outright, so check their rules before adding them.

---

## 📝 Logging

The bot logs to **stdout** (visible in `docker compose logs`). Set `LOG_FILE` to also write to a file. Timestamps are in `TIMEZONE` (UTC unless set) and end with the UTC offset, e.g. `2026-01-31 09:15:02,481 -0300`.

- `INFO` — normal operation (trigger found, reply sent, rate limit hit, config reloaded)
- `WARNING` — recoverable issues (Reddit API rejected a reply, DB poll failure)
- `ERROR` — network/server errors and failed logins (the bot retries automatically)

If the bot can't log in to Reddit, it keeps running and retries, waiting `STREAM_PAUSE_ON_ERROR` seconds at first and doubling the wait up to 15 minutes. The log says whether Reddit rejected the app's client ID and secret or the username and password, and which settings to check. Meanwhile the Web UI stays reachable and `/health` returns `503`, so Docker shows the container as unhealthy. After fixing the credentials, restart the container to retry straight away.

---

## 🤝 Contributing

1. Fork the repo
2. Create a feature branch: `git checkout -b feature/my-feature`
3. Make sure `ruff check .` and `pytest` pass
4. Commit, push, and open a Pull Request

---

## 📄 License

This project is licensed under the [MIT License](LICENSE) — do whatever you want with it.
