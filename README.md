# Kleinanzeigen Watcher

Checks your Kleinanzeigen searches every 15 minutes, filters new ads with fixed rules, and sends each match to your private Telegram chat. No login, no AI, no open ports.

- **Set up, update, back up:** [docs/deployment.md](docs/deployment.md)
- **Move to the Linux machine:** [docs/move-to-linux.md](docs/move-to-linux.md)
- **What we know about the site's pages:** [docs/site-check.md](docs/site-check.md)
- **How filters work in search links:** [docs/link-filters.md](docs/link-filters.md)
- **For Claude and developers (interfaces, database, rules for changes):** [CLAUDE.md](CLAUDE.md)
- **Full specification:** [Kleinanzeigen Watcher – Spec v1.md](Kleinanzeigen%20Watcher%20–%20Spec%20v1.md). Where this README and the spec differ, this README is right.

## Quick start

1. Install Docker ([deployment.md](docs/deployment.md)).
2. Copy `.env.example` to `.env` and fill in the bot token and your chat ID.
3. Run `docker compose up -d --build`.
4. In Telegram, send the bot `/test`, then share a Kleinanzeigen search link with it.

## Using the bot

| Command | What it does |
| --- | --- |
| Share a link, or `/add <link>` | Add a search |
| `/searches` | List and edit searches; `/searches archived` shows archived ones |
| `/status` | Last run and today's numbers |
| `/pause`, `/resume` | Stop and restart all checking and sending |
| `/run` | Check now |
| `/today` | Today's matches |
| `/export` | All searches and their history as a file |
| `/test` | Send a sample card |
| `/cancel` | Leave a half-finished dialog |

Build the search on kleinanzeigen.de with its own filters, then share the address of the results page. Links to saved searches do not work, because they need a login.

## How ads are judged

- A price range in the link becomes a rule of the watcher. This way "VB" ads without a number and free ads still come through; the site itself would hide them.
- Block words look at the title only, unless you turn on the description for a search. At least one required word must be in the title or description.
- A new search sends its newest ads (10–50) once as a starter batch. After that, only ads posted later are sent. The same applies after you change the link or radius, or restore a search.
- Every search judges every ad it finds, but you get at most one card per ad.
- More than 8 matches at once become 5 cards and one summary.

Global settings are in `config/settings.yaml`. Restart after a change: `docker compose restart`.

## Alerts

Messages with ⚠️ report blocks by the site, unreadable pages, 12 hours without any new ad, and internal errors. Each kind comes at most once every 6 hours. After a block the watcher waits 30, 60, then 120 minutes. It never tries to get around one.

## The site's rules

Kleinanzeigen's terms do not allow automated access, and its `robots.txt` excludes generic bots from search pages with a sort order, price or radius. This tool requests such pages. That was accepted knowingly for private use at a low rate: about one page per search every 15 minutes, 3–8 seconds apart, never logged in. The site may block your connection at any time. Do not raise the rate or run it for others.

## Development

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -e ".[dev]"
.venv\Scripts\python -m pytest -n 4
```

Tests are offline. `python -m watcher --help` lists the command-line tools; `collect --once --dry-run` shows what would be sent without changing anything.

| Part | File |
| --- | --- |
| Everything about the site's HTML | `watcher/collector/parse.py` |
| Links | `watcher/collector/links.py` |
| One search, one run | `watcher/collector/collect.py` |
| Whole run, pause and backoff | `watcher/pipeline.py` |
| Rules | `watcher/rules.py` |
| Database | `watcher/storage/` |
| Telegram | `watcher/notify/` |
| Alerts | `watcher/health.py` |

If the site changes and alerts say ads cannot be read, save a new page to `tests/fixtures/`, fix `parse.py`, and run the tests.
