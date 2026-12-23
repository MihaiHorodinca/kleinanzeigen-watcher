# Kleinanzeigen Watcher

Checks your Kleinanzeigen searches every 15 minutes, filters new ads with fixed rules, and sends each match to one Telegram chat, private or a group. No login, no AI, no open ports.

- **Set up, update, back up:** [docs/deployment.md](docs/deployment.md)
- **Move to the Linux machine:** [docs/move-to-linux.md](docs/move-to-linux.md)
- **What we know about the site's pages:** [docs/site-check.md](docs/site-check.md)
- **How filters work in search links:** [docs/link-filters.md](docs/link-filters.md)
- **For Claude and developers (interfaces, database, rules for changes):** [CLAUDE.md](CLAUDE.md)
- **Full specification:** [Kleinanzeigen Watcher – Spec v1.md](Kleinanzeigen%20Watcher%20–%20Spec%20v1.md). Where this README and the spec differ, this README is right.

## Quick start

1. Install Docker ([deployment.md](docs/deployment.md)).
2. Copy `.env.example` to `.env` and fill in the bot token and your chat ID, or a [group](docs/deployment.md#using-it-in-a-group).
3. Run `docker compose up -d --build`.
4. In Telegram, send the bot `/test`, then what you are looking for, for example `kommode bis 50`.

## Using the bot

| Command | What it does |
| --- | --- |
| Send `kommode bis 50 20 km`, or `/add` with it | Build a search with buttons |
| Share a link, or `/add <link>` | Add a search from a link |
| `/searches` | List and edit searches; `/searches archived` shows archived ones |
| `/status` | Last run and today's numbers |
| `/pause`, `/resume` | Stop and restart all checking and sending |
| `/run` | Check now |
| `/today` | Today's matches |
| `/export` | All searches and their history as a file |
| `/test` | Send a sample card |
| `/cancel` | Leave a half-finished dialog |

**With buttons:** `bis <number>` (maximum price) and `<number> km` at the end are optional; everything before them is a search word. The bot shows the results and buttons for category, place, radius, price, material, colour and condition. Save starts the first run. Places are the towns of Nordrhein-Westfalen; the starting place and radius are in `config/settings.yaml` under `search_defaults`. **Filters** on a saved search opens the same buttons for it. Kleinanzeigen drops filters it does not accept without saying so, so the bot checks each results page and refuses to save anything the page does not confirm.

**With a link**, for everything else: build the search on kleinanzeigen.de with its own filters, then share the address of the results page. Links to saved searches do not work, because they need a login.

### In a group

Everyone in the group can use the bot, and all share the same searches. People can also talk there, so the bot reacts only to:

- commands, such as `/add kommode bis 50`
- links to a search; links to a single ad are left alone
- the answer to its own question: plain text within 10 minutes from the person who started that step, or a reply to the bot's message from anyone

There is one open step for the whole group. If two people start something at once, the newer one wins. 👍/👎 is shared too: the latest tap counts.

## How ads are judged

- A price range in the link becomes a rule of the watcher. This way "VB" ads without a number and free ads still come through; the site itself would hide them.
- Block words look at the title only, unless you turn on the description for a search. At least one required word must be in the title or description.
- A new search sends its newest ads (10–50) once as a starter batch. After that, only ads posted later are sent. The same applies after you change the link or radius, or restore a search.
- Every search judges every ad it finds, but you get at most one card per ad.
- More than 8 matches at once become 5 cards and one summary.
- If Telegram cannot be reached, messages are sent again after 30 seconds, 1, 2, 5 and then every 10 minutes, without asking Kleinanzeigen for anything.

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
| Search builder: page check, buttons | `watcher/collector/check.py`, `watcher/notify/builder.py` |
| One search, one run | `watcher/collector/collect.py` |
| Whole run, pause and backoff | `watcher/pipeline.py` |
| Rules | `watcher/rules.py` |
| Database | `watcher/storage/` |
| Telegram | `watcher/notify/` |
| Alerts | `watcher/health.py` |

If the site changes and alerts say ads cannot be read, save a new page to `tests/fixtures/`, fix `parse.py`, and run the tests.
