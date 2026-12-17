# 👑 Bobby B Bot — Discord version

[![CI](https://github.com/bobby-b-bot/discord-v2/actions/workflows/ci.yml/badge.svg)](https://github.com/bobby-b-bot/discord-v2/actions/workflows/ci.yml) [![Latest release](https://img.shields.io/github/v/release/bobby-b-bot/discord-v2)](https://github.com/bobby-b-bot/discord-v2/releases/latest) [![Docker image](https://img.shields.io/badge/docker-ghcr.io-2496ED?logo=docker&logoColor=white)](https://github.com/orgs/bobby-b-bot/packages/container/package/discord-v2) [![License](https://img.shields.io/github/license/bobby-b-bot/discord-v2)](LICENSE) [![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/downloads/) [![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff) [![Ko-fi](https://img.shields.io/badge/Ko--fi-support-FF5E5B?logo=ko-fi&logoColor=white)](https://ko-fi.com/L3L814HD5)

The Discord version of Bobby B Bot: write one of its keywords in a server the bot is in, mention it, reply to one of its messages or send it a DM, and it replies with a random quote. Add it to your server via [this link](https://bit.ly/2C0kogN).

This is version 2, a rewrite that works like the [Reddit](https://github.com/bobby-b-bot/reddit-v2) and [Telegram](https://github.com/bobby-b-bot/telegram-v2) versions 2. The original bot is kept at the [`legacy-v1` tag of bobby-b-bot/discord](https://github.com/bobby-b-bot/discord/tree/legacy-v1).

---

## 💬 How to use it

- **Keywords:** write `bobby b`, `bobbyb` or `bobby-b` in a message, in any case. They also match inside longer words, so "BobbyB's" works too.
- **Talking to the bot:** mention it (`@Bobby B`), reply to one of its messages, or send it a DM, and it replies even without a keyword.

The bot never replies to other bots or webhooks (so two bots can't reply to each other forever), or to users on its blocklist. Its replies never ping anyone, even if a quote contains `@everyone`.

---

## ✨ What's new in version 2

| | Version 1 | Version 2 |
|---|---|---|
| Configuration | `quotes.json` in the [utils](https://github.com/bobby-b-bot/utils) repo | Edited live in a password-protected web control panel, stored in Postgres |
| Replies to | Mentions | Keywords, mentions, replies to the bot, DMs |
| History | — | Database, with analytics: replies over time, keyword vs. mention, top servers, keywords and users |
| Running it | `.env`, `logging_config.ini`, cloning two repos side by side | One `docker compose up -d`, or a stack in Dockhand / Portainer |
| Safety | — | Optional hourly cap, per-user cooldown and per-server limit; automatic recovery from Discord and network errors; health check |
| Library | discord.py 1.2 | discord.py 2 |

---

## 🚀 Running it

1. **Get the bot token.** In the [Discord Developer Portal](https://discord.com/developers/applications), open the bot's application → **Bot** → **Reset Token**, and copy it. Resetting stops any copy of the old bot that still uses the old token.
2. **Let the bot read messages.** On the same **Bot** page, turn on **Message Content Intent** and save. Without it, Discord only shows the bot the text of messages that mention it and of DMs, so keywords are never seen.
   - If the bot is in **100 or more servers**, Discord has to approve this intent first: apply on the same page. Until it's approved, set `READ_MESSAGE_CONTENT=false` and the bot answers mentions, replies and DMs only, like version 1.
3. **Configure.** Clone this repo and create a `.env` file next to `docker-compose.yml` (or enter the same variables in Dockhand / Portainer):

   ```env
   DISCORD_BOT_TOKEN=the_token_from_the_developer_portal
   POSTGRES_PASSWORD=pick_a_strong_password
   WEB_UI_PASSWORD=pick_another_strong_password
   ```

4. **Start it:**

   ```bash
   docker compose up -d
   ```

5. Open the control panel at http://localhost:5002 and log in as `admin` with `WEB_UI_PASSWORD`.

The quotes and keywords for a new install come from [`src/discordbot/defaults.json`](src/discordbot/defaults.json) and are only used for an **empty** database. After the first start, change them in the control panel; editing the file then has no effect.

> 🔑 **The token is a password.** Anyone who has it controls the bot. Never commit `.env` (it's in `.gitignore`). If it ever leaks, reset it in the Developer Portal.

### Updating

Each release is listed under [Releases](https://github.com/bobby-b-bot/discord-v2/releases), with what changed and anything to do when updating, and publishes a ready-built image: `ghcr.io/bobby-b-bot/discord-v2:<version>`. `docker-compose.yml` runs that image. To stay on one release, set `BOT_VERSION` (e.g. `BOT_VERSION=2.0.0`) in `.env` or Dockhand / Portainer; unset means the latest.

```bash
git pull                 # the new docker-compose.yml, if it changed
docker compose pull      # download the release's image
docker compose up -d     # restart the bot on it
```

Run all three: `docker-compose.yml` and the image go together. An image already on your server, `latest` included, doesn't update by itself: `docker compose pull` gets the new one.

To go back, set `BOT_VERSION` to the previous release and run the last two commands. Going back to **2.1.0 or earlier** also needs that release's `docker-compose.yml`, because 2.1.1 changed how the database password is passed (an older image with the newer file fails with `fe_sendauth: no password supplied`): e.g. `git checkout v2.1.0 -- docker-compose.yml`, and `git checkout HEAD -- docker-compose.yml` to return to the current one. Changed the code yourself? `docker compose up -d --build` builds it from this folder instead.

### Changing the database password

Postgres reads `POSTGRES_PASSWORD` only when it first creates the database, so changing the variable alone locks the bot out. Change it inside Postgres first:

```bash
docker compose exec db psql -U bot_user -d discord_bot -c '\password bot_user'   # asks for the new one twice
```

Then set `POSTGRES_PASSWORD` to the same value (in `.env` or Dockhand / Portainer) and run `docker compose up -d`. A long random password made of letters and digits, e.g. from `openssl rand -hex 24`, is easiest to copy around.

### Running it next to the other bots

The control panel is on port **5002** of the host (5000 inside the container), so it doesn't clash with the Reddit (5000) and Telegram (5001) bots. To use another port, set `WEB_UI_PORT` (in `.env` or your deployment tool's environment settings), e.g. `WEB_UI_PORT=5004`. `docker-compose.yml` stays unchanged, so updates never conflict with it.

---

## ⚙️ Settings

All settings are environment variables. Only `DISCORD_BOT_TOKEN` and `POSTGRES_PASSWORD` are required. See [`.env.example`](.env.example) for a commented list.

| Variable | Default | Description |
|---|---|---|
| `DISCORD_BOT_TOKEN` | — | Bot token from the Developer Portal (**required**) |
| `POSTGRES_PASSWORD` | — | Password for the bundled Postgres (**required** with Docker). Any characters work. To change it later, see [Changing the database password](#changing-the-database-password) |
| `DATABASE_URL` | built by Compose | Postgres connection string; set it yourself only without Docker |
| `DATABASE_PASSWORD` | set by Compose | Password for `DATABASE_URL`, given separately so any characters work (in the URL, `%` `@` `/` `:` `#` would break it) |
| `WEB_UI_USERNAME` | `admin` | Control panel login |
| `WEB_UI_PASSWORD` | _(empty)_ | Control panel password. Empty = the panel only listens inside the container, so it's unreachable |
| `WEB_UI_PORT` | `5002` | The host's port for the control panel (Docker only) |
| `WEB_UI_BIND` | _(every address)_ | The host address to open that port on (Docker only). `127.0.0.1` keeps the panel off your network, for use through an SSH tunnel or a reverse proxy |
| `READ_MESSAGE_CONTENT` | `true` | Read every message for keywords (needs the Message Content intent). `false` = answer only mentions, replies and DMs |
| `TRIGGER_MATCH` | `substring` | `substring`: keywords match anywhere, even inside words. `word`: whole words only |
| `REPLY_TO_MENTIONS` | `true` | Also reply to mentions, replies to the bot and DMs, without a keyword |
| `MAX_REPLIES_PER_HOUR` | `0` (off) | Most replies per rolling hour, in total |
| `AUTHOR_COOLDOWN_HOURS` | `0` (off) | Don't reply to the same user again within this many hours |
| `MAX_REPLIES_PER_SERVER_PER_HOUR` | `0` (off) | Most replies per rolling hour in one server, so one busy server can't use them all |
| `AUTHOR_RETENTION_DAYS` | `90` | After this many days, erase who sent each message the bot replied to (user ID and username). The rest stays for the statistics. `0` = keep forever. See [Privacy](#-privacy) |
| `DB_POLL_INTERVAL` | `10` | Seconds between checks for config changes made in the control panel |
| `RETRY_PAUSE` | `60` | Seconds to wait after a failed start (bad token, intent not allowed, no network). The wait doubles after each failure, up to 15 minutes |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING` or `ERROR` |
| `LOG_FILE` | _(empty)_ | Also write logs to this file (stdout is always on) |
| `TIMEZONE` | `UTC` | For log times and the analytics default, as a name like `Europe/London` or `America/Sao_Paulo` |
| `BOT_DEFAULTS_FILE` | built-in | Path to your own first-run defaults file (same format as `defaults.json`) |
| `BRAND_NAME`, `BRAND_TAGLINE`, `BRAND_ICON`, `BRAND_LOGO_URL`, `BRAND_ACCENT_COLOR` | from `defaults.json` | Control panel branding. `BRAND_ICON=none` hides the icon |

### Blocking users

In the control panel's **Blocked Users** box, enter a username (with or without `@`) or a user ID. IDs are safer because usernames can change. To copy an ID, turn on **Developer Mode** in Discord (User Settings → Advanced), then right-click the user → **Copy User ID**.

### Responses and formatting

Responses can use Discord's formatting: `[text](link)`, `**bold**`, `*italic*`. Discord messages are limited to 2,000 characters.

---

## 🔒 Privacy

The bot reads messages only to look for its keywords and never stores their text. For each reply it stores the message ID, the server (or DM), the user's ID and username, the keyword and the quote it sent, and the time. Once a day it erases the user ID and username from replies older than `AUTHOR_RETENTION_DAYS` (90 days by default), so the statistics keep working without keeping who said what.

The public bot's [Privacy Policy](PRIVACY.md) and [Terms of Service](TERMS.md) are in this repo. Running your own copy? Then you are the one storing this data: write your own, or at least change the contact details in them.

To remove one user's replies from the history straight away, e.g. after a deletion request (`<user-id>` is their Discord user ID):

```bash
docker compose exec db psql -U bot_user -d discord_bot \
  -c "DELETE FROM replied_messages WHERE author_id = <user-id>;"
```

---

## 🩺 Health check and monitoring

`GET /health` (no login needed) returns `200` when the database answers and the bot was connected to Discord in the last 2 minutes, and `503` otherwise. discord.py reconnects by itself after a dropped connection, so a short outage doesn't count. The Docker image uses `/health` as its `HEALTHCHECK`, so `docker ps` shows the container as `healthy` or `unhealthy`. Tools like Dockhand can send a notification when it turns unhealthy.

Docker doesn't restart an unhealthy container on its own: `restart: unless-stopped` only reacts to the process exiting.

---

## 🛠 Development

```bash
python -m venv .venv
. .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -e ".[dev]"

ruff check .                  # lint
pytest                        # tests; the database ones are skipped without DATABASE_URL
```

To run the database tests too, start a throwaway Postgres and point `DATABASE_URL` at it:

```bash
docker run -d --name discord-bot-test -e POSTGRES_DB=discord_bot_test \
  -e POSTGRES_USER=bot_user -e POSTGRES_PASSWORD=bot_password -p 5435:5432 postgres:16-alpine
DATABASE_URL=postgresql://bot_user:bot_password@localhost:5435/discord_bot_test pytest
```

GitHub Actions runs the lint and all tests, with a Postgres service, on every push and pull request.

### How the code is organised

| File | What it does |
|---|---|
| `src/discordbot/bot.py` | Reads messages, decides whether to reply, sends replies, connects to Discord |
| `src/discordbot/db.py` | All Postgres queries: config, reply history, rate-limit counts, analytics |
| `src/discordbot/web_ui.py` + `templates/index.html` | The control panel and `/health` |
| `src/discordbot/watcher.py` | Picks up config changes from the database without a restart |
| `src/discordbot/config.py` | Reads the environment variables |
| `src/discordbot/defaults.json` | Keywords and quotes for a new install |

---

## 🤝 How to contribute

Feature requests such as new quotes are welcome via issues on GitHub! You can also contribute by donating via [Ko-fi](https://ko-fi.com/L3L814HD5) or [PayPal](http://paypal.me/FSZanettini) to keep the servers running.

## 📄 License

[MIT](LICENSE)
