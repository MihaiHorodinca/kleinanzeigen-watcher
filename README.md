# Kleinanzeigen Watcher

Checks your Kleinanzeigen searches every 15 minutes, filters new ads with fixed rules, and posts each match in a private Discord server, one channel per search. If you want, an AI reviewer rates how well each match fits your taste. No login, no open ports.

- **Set up, update, back up:** [docs/deployment.md](docs/deployment.md)
- **Move to the Linux machine:** [docs/move-to-linux.md](docs/move-to-linux.md)
- **What we know about the site's pages:** [docs/site-check.md](docs/site-check.md)
- **How filters work in search links:** [docs/link-filters.md](docs/link-filters.md)
- **For Claude and developers (interfaces, database, rules for changes):** [CLAUDE.md](CLAUDE.md)
- **Full specification:** [Kleinanzeigen Watcher – Spec v1.md](Kleinanzeigen%20Watcher%20–%20Spec%20v1.md). Where this README and the spec differ, this README is right.

## Quick start

1. Install Docker ([deployment.md](docs/deployment.md)).
2. Copy `.env.example` to `.env` and fill in the bot token and your server ID ([how to get them](docs/deployment.md#first-start)).
3. Run `docker compose up -d --build`.
4. In Discord, open `#control` and press **New search**.

## Using the bot

Everyone in the server can do everything, and all share the same searches.

| Where | What |
| --- | --- |
| A search's channel | One card per matching ad: price, title, district and distance, up to four photos, condition, material and size if given, and the start of the description; with the AI reviewer also a score. Buttons: **Open** and the four ratings. A green edge means free. |
| `#control` | The pinned control panel, and alerts |
| "Archive" | Channels of archived searches. The bot never deletes a channel. |

| Button on the control panel | What it does |
| --- | --- |
| **New search** | A form: words like `kommode`, or a Kleinanzeigen link; maximum price, place, radius |
| **Open a search** | Rules, Filters, Wishes, Pause, Archive or Restore |
| **Check now** | One check right away |
| **Pause**, **Resume** | Stop and restart all checking and sending |
| **Taste** | The description the AI reviewer judges by |
| **Status** | The last 7 days, visible only to you: checks and errors, last backup, AI cost, how often the AI agrees with your ratings, and each search's ads, ratings and average score |

**Ratings:** 😍 I'd contact the seller · 🙂 right style, but not this one · 😐 not for us · 🚫 never show things like this. They are shared: the latest tap counts. **Why?** appears after a rating and is optional. Ratings are only stored for now; they change neither the rules nor the scores.

**Distance:** 🟢 close is up to 3 km from your home, 🟡 medium up to 7 km, 🔴 far is more, in a straight line. Your home is `HOME_LOCATION` in `.env`; the cards never show it. Without it, they show the distance from the middle of the search's place.

Forms and search settings are visible only to the person who opened them. They expire 14 minutes after the last tap. The bot does not read messages, so you can talk in every channel. To get fewer notifications, mute a channel in Discord; that affects only you.

**New search with words:** the bot shows the number of results, three examples, and dropdowns for category, material, colour and condition. **Save** creates the channel and starts the first run. `kommode bis 50 20 km` in the first field also sets price and radius. Places are the towns of Nordrhein-Westfalen; the starting place and radius are in `config/settings.yaml` under `search_defaults`. Kleinanzeigen drops filters it does not accept without saying so, so the bot checks each results page and refuses to save anything the page does not confirm.

**New search with a link**, for everything else: build the search on kleinanzeigen.de with its own filters, then paste the address of the results page. Links to saved searches do not work, because they need a login.

## How ads are judged

- A price range in the link becomes a rule of the watcher. This way "VB" ads without a number and free ads still come through; the site itself would hide them.
- Block words look at the title only, unless you turn on the description under **Rules**. At least one required word must be in the title or description.
- A new search sends its newest ads (10–50) once as a starter batch. After that, only ads posted later are sent. The same applies after you change what a search covers, or restore it.
- Every search judges every ad it finds, but you get at most one card per ad.
- Every match gets its own card, however many arrive at once. Before that, the bot loads the ad's own page, so 70 ads at once take about 7 minutes.
- An ad that was deleted in the meantime gets no card. If its page can't be loaded, the card comes with what the results page says.
- If Discord cannot be reached, messages are sent again after 30 seconds, 1, 2, 5 and then every 10 minutes, without asking Kleinanzeigen for anything.

## The AI reviewer (optional)

Each match gets a line like `8/10 · Solid teak, one scratch on top`. The score is about taste only. 💰 marks a price of at most a third of what the AI thinks such an item usually costs, from 80 € up; it is a guess, nothing is looked up.

- **Turn it on:** put a DeepSeek key into `.env` as `DEEPSEEK_API_KEY` and describe your taste with **Taste** in `#control`. An empty description turns it off.
- **Wishes** on a search add what matters only there, like "at most 80 cm wide".
- **An ad never waits for it.** If DeepSeek fails, your credit is used up or the monthly limit is reached, ads arrive without a score, and an alert says so.
- **Limits:** `scoring` in `config/settings.yaml` sets the monthly limit (default $20, counted at DeepSeek's highest price) and `silent_below`: lower scores then arrive without a notification, except with 💰. The default 0 silences nothing.
- **What DeepSeek gets:** the taste description, the search's name and wishes, and the ad's text, price, attributes and photo links. Never your home or who you are.

Global settings are in `config/settings.yaml`. Restart after a change: `docker compose restart`.

## Alerts

Messages with ⚠️ in `#control` report blocks by the site, unreadable pages, 12 hours without any new ad, trouble with the AI reviewer, and internal errors. Each kind comes at most once every 6 hours. A block is reported the first time it happens; then the watcher waits 30, 60, then 120 minutes. It never tries to get around one.

## The streak

The control panel shows how long the watcher has run without trouble, and its record. A streak ends with an outage (no successful check for 45 minutes), a block, a crash, or an ad Discord refused. One failed check, a missing AI score or an update does not end it, and a pause stops the clock. The bot celebrates 7, 30, 100 and 365 days and new records with a silent message.

After an outage it says in `#control` how long it was offline. It cannot warn you while it is off.

## The site's rules

Kleinanzeigen's terms do not allow automated access, and its `robots.txt` excludes generic bots from search pages with a sort order, price or radius. This tool requests such pages. That was accepted knowingly for private use at a low rate: about one page per search every 15 minutes, plus the page of each ad that gets a card, one after another, 3–8 seconds apart, never logged in. The ad pages, added on 2026-12-30, roughly double the requests; the owner accepted that. The site may block your connection at any time. Do not raise the rate further or run it for others.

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
| Search builder: page check, buttons | `watcher/collector/check.py`, `watcher/notify/builder.py`, `dialogs.py` |
| One search, one run | `watcher/collector/collect.py` |
| Whole run, pause and backoff | `watcher/pipeline.py` |
| Rules | `watcher/rules.py` |
| Database | `watcher/storage/` |
| Discord | `watcher/notify/` |
| AI reviewer | `watcher/scorer.py` |
| Alerts | `watcher/health.py` |

If the site changes and alerts say ads cannot be read, save a new page to `tests/fixtures/`, fix `parse.py`, and run the tests.
