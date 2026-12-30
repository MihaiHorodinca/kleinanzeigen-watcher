# Kleinanzeigen Watcher

An unattended service that checks saved kleinanzeigen.de searches every 15 minutes, applies fixed rules, and posts matching ads in one private Discord server, one channel per search. DeepSeek scores each match against a taste description. Python 3.12, SQLite, one Docker container. No login, no web interface, no HTTP API.

It is **live** on the owner's laptop, in Docker, and messages real people. A checkout on another PC is for development only. Treat commands here as production commands.

Overview for people, and for chats without access to this folder: the Claude Doc "Kleinanzeigen Watcher", <https://claude.ai/artifact/Wk5mV4Ys3p9bBy5kdoWR1e>. What each update brought and what comes next: the Claude Doc "Kleinanzeigen Watcher: releases and progress", <https://claude.ai/artifact/JPUXr1jYC8VHrAJvJtDYvP> (the release page).

## Keep the documentation current

Updating the documentation is part of every change, not a follow-up. The owner wants any chat to be able to understand and use this automation from these files.

| If you change | Update |
| --- | --- |
| Commands, buttons, rules, alerts, settings | `README.md`, this file, the Claude Doc |
| CLI, database schema, status values, log fields, file locations | This file, the Claude Doc |
| Docker, install, backup, restore | `docs/deployment.md`, `docs/move-to-linux.md`, this file and the Claude Doc if their commands change |
| Anything learned about the site's pages or links | `docs/site-check.md`, `docs/link-filters.md` |
| **An update goes live** (every deploy that changes what the owner sees) | The release page: a new top row under "Releases", the "Live now" line, and "Progress" |
| Work on the next version starts, or plans change | "Progress" on the release page |
| An open item is settled, or a new one appears | "Open items" in the Claude Doc; for V1.1, V1.2 and V2 plans, the spec too |

For the Claude Doc, use the Claude Docs connector: read it first, edit only what changed, and set the date under the title. The same goes for the release page. Keep that one very short: one row per update, one line of plain words about what the owner can now do, no technical detail. A deploy is not finished until its row is there; built but not live belongs under "Progress". If the connector is missing, say so in your answer, so the owner knows the doc is behind. Nothing syncs it automatically.

If documents disagree, trust the code, then this file and `README.md`, then the Claude Doc. The spec (`Kleinanzeigen Watcher – Spec v1.md`) is the original V1 plan and is not kept in step with the code. Its "V1.1" and "V1.2" sections and V2 backlog are the current plan for later versions: add new ideas there.

## Rules

- **Keep the load on the site low.** One page per ad that gets a card is the most the owner has accepted (2026-12-30). Do not raise the rate, add parallel requests, log in, or work around a block or captcha. The README says why.
- **Live requests to the site only when needed.** Tests are offline. `search add`, `collect` and `collect --dry-run` all fetch real pages.
- **One running copy.** Two services with the same bot token break each other, also across machines.
- **Never print, log or commit `.env`.** It holds the bot token, the server ID, the DeepSeek key and the owner's home coordinates (`HOME_LOCATION`). Never write the home address, its postcode or the owner's taste description anywhere in the repository.
- **Secrets come from the owner's private repository `secrets`** (`C:\Users\Mihai\Projects\secrets`; read its `README.md` first). `.env` is a copy its script writes: never edit it by hand, never display a value, and let the owner enter new ones.
- **Do not write to the live database by hand.** Use the bot or the CLI, because criteria changes must also write a version row.
- **`docker compose down -v` deletes the database.** Never run it without the owner's explicit yes.
- **Ask before anything that messages the owner or changes their searches**, unless they asked for it.

## Using it from a chat

Run these in the project folder. In Git Bash, `docker` may need `export PATH="$PATH:/c/Program Files/Docker/Docker/resources/bin"`, and commands with `/backups/...` arguments need `MSYS_NO_PATHCONV=1`.

| Task | Command |
| --- | --- |
| Is it running? | `docker compose ps` |
| Recent log | `docker compose logs --tail 50 watcher` |
| List searches | `docker compose exec -T watcher python -m watcher search list` |
| Add a search | `docker compose exec -T watcher python -m watcher search add "<link>" --name "<name>" [--min-price N] [--max-price N] [--starter 10-50]` |
| Show the taste description | `docker compose exec -T watcher python -m watcher taste show` |
| Replace it (UTF-8 text on standard input) | `docker compose exec -T watcher python -m watcher taste set` |
| Back up now | `docker compose exec -T watcher python -m watcher backup` |
| Apply `config/settings.yaml` | `docker compose restart` |
| Apply a changed secret | Send the encrypted file to the laptop and run `put` there (`secrets` repository, "Sending secrets to the laptop"), then `docker compose up -d --force-recreate` |
| Deploy a code change (then update the release page) | See "Deploy to the laptop" |
| Restore | See `docs/deployment.md`; the service must be stopped |

- `search add` checks the link with one live request. The next scheduled run then sends a header and up to `--starter` cards (default 25). A price range in the link becomes the price rule; the flags override it.
- In Discord the owner can also build a search from words, with dropdowns. The CLI only takes links.
- The CLI cannot edit, pause or archive a search, or start a run in the service. The owner does that on the control panel in Discord.
- Do not run `collect` in the container while the service is up. The two do not share a lock or the pause between requests.
- **`.venv\Scripts\python -m watcher ...` uses the development database `data/watcher.db`, not the live one**, which is in the Docker volume.
- CLI errors go to stderr with exit code 1.

Read the live database, read-only:

```powershell
docker compose exec -T watcher python -c "import sqlite3; c=sqlite3.connect('file:/data/watcher.db?mode=ro', uri=True); [print(r) for r in c.execute('SELECT id, started_at, outcome, new_ads, notified, error FROM runs ORDER BY id DESC LIMIT 10')]"
```

## Deploy to the laptop

The live folder is on the owner's laptop, reached over Tailscale and SSH. Addresses and keys are in Claude's memory for this project, not here, because this repository is public. Run the `docker compose` commands above in that folder.

1. Run the tests, commit, and copy the commit over: `git bundle create`, `scp`, then `git pull --ff-only <bundle> main` in the live folder.
2. Keep the running version: `docker tag kleinanzeigen-watcher:local kleinanzeigen-watcher:previous`.
3. `docker compose build` while the old version keeps running. Over SSH, Docker cannot read its Windows login store and stops with "error getting credentials". Point `DOCKER_CONFIG` to a folder whose `config.json` is `{"credHelpers":{"unused.invalid":"none"}}`.
4. `docker compose exec -T watcher python -m watcher backup`, while the old version still runs: the new one would first upgrade the database. Then `docker compose up -d`. Build before you switch, and do not leave merged code unbuilt: `config/` is mounted live, and older code stops at a setting it does not know.
5. Watch the log until a run ends with `"outcome": "ok"`.

To go back: tag `previous` as `local`, then `docker compose up -d --no-build`. Versions before 1.2 stop at `scoring` in `config/settings.yaml`, so comment it out first.

To rehearse first, run the new image beside the live one with its own volume holding a copy of a backup, a test bot, and `tests/shop.py` as the site. **Never use the live bot token for that while the Discord version is live.**

## Database

Schema: `watcher/storage/migrations/`. Times are UTC ISO strings.

| Table | Holds |
| --- | --- |
| `searches` | Current criteria, state (`active`, `paused`, `archived`), `channel_id` and `wishes` (for the AI; not versioned) |
| `search_versions` | Every version of the criteria as JSON; `changed_by` = `add`, `edit`, `replace_link`, `restore` |
| `ads` | What the listing says, once per ad, and what its own page adds; `page_state` = null (not loaded), `ok`, `failed`, `gone` |
| `ad_matches` | What each search decided about each ad |
| `runs` | One row per run; `outcome` = `ok`, `blocked`, `error`, `skipped` |
| `notifications` | Outbox: `match`, `header`, `alert`; `state` = `queued`, `sent`, `failed`, `dropped` (deleted, or rejected after its page was read). Texts are plain, the bot escapes them. `telegram_msg_id` is the message ID, also for Discord |
| `feedback` | `love`, `like`, `pass`, `never`; the latest row per ad counts. `reasons_json` and `note` come from "Why?". `user_id` is the Discord user, null for ratings from Telegram. Until 2026-12-30 there were only 👍 (now `like`) and 👎 (now `pass`) |
| `scores` | The AI's score, reason, bargain mark and tokens, at most one row per ad |
| `kv` | `paused`, `backoff_until`, `block_streak`, `resumed_at`; Discord IDs: `discord_category`, `discord_archive`, `discord_control`, `discord_panel`; AI: `taste`, `ai_spent_<year-month>` in dollars; `streak` (JSON, see `watcher/streak.py`), `last_backup` |

`ad_matches.status`: `new` (being judged), `rejected_rule` (see `reject_rule`, `reject_detail`), `seen_baseline` (already online when the search started, never sent), `duplicate` (another search already sent it), `notify_queued`, `notified`, `notify_failed`, `gone` (deleted before its card was sent).

To change the schema, add the next number, `005_<name>.sql`, to the migrations folder. It is applied at start. Never edit a file that has been live.

## Code

Flow: `scheduler.py` → `pipeline.py` (`Watcher.run`) → `collector/collect.py` (fetch, parse, judge, store) → `health.py` (backoff, alerts) → `notify/sender.py` (send what is queued; `_AdPages.prepare` first completes each ad from its own page and has it scored).

| File | Role |
| --- | --- |
| `watcher/collector/parse.py` | Every selector and all knowledge of the site's HTML |
| `watcher/collector/links.py` | Reads and rewrites search links; the link grammar is in `docs/link-filters.md` |
| `watcher/collector/fetch.py` | HTTP, the 3–8 s gap, host check on every redirect |
| `watcher/collector/preview.py` | Checks a link before it is saved |
| `watcher/collector/check.py` | Loads a page for the search builder and compares what was applied with what was asked |
| `watcher/collector/details.py` | Loads an ad's own page: deleted, blocked, failed or fine |
| `watcher/distance.py` | Close, medium, far |
| `watcher/streak.py` | The streak without trouble, its milestones, and the message after an outage |
| `watcher/scorer.py` | The AI reviewer: prompt, DeepSeek request, checks, spending, its alerts |
| `watcher/collector/towns.py`, `towns_nrw.json` | Town names and numbers |
| `watcher/rules.py` | Rules as pure functions; the first reject wins |
| `watcher/storage/repo.py` | Every query; `db.py` has the connection and `db.tx()` |
| `watcher/notify/base.py` | `Notifier`, the interface for another messenger |
| `watcher/notify/bot.py` | Connection, channels, sending, ratings, control panel |
| `watcher/notify/dialogs.py` | Forms and private messages |
| `watcher/notify/builder.py` | The unfinished search: what it loads and saves, without Discord |
| `watcher/notify/cards.py` | What messages look like |
| `watcher/main.py`, `__main__.py` | Service start and stop; CLI |

V1.1 (built 2026-12-23) added the search builder (`docs/search-builder.md`) and the faster resend (spec, "V1.1"). Discord replaced Telegram after that (spec, "Discord interface"; `docs/adr/0001-discord-replaces-telegram.md`). V1.2 (built 2026-12-30) added the taste score, four ratings and "Why?" (spec, "V1.2"). Its trial is running: `silent_below` stays 0 until the owner has seen how scores and ratings compare.

Things that must stay true:

- All writes go through `db.tx()`. One search's results are stored completely or not at all.
- An ad gets at most one card, enforced by `UNIQUE (ad_id, kind)` in `notifications`.
- Changing a link or radius, or restoring a search, sets `baseline_before`, so old ads are not sent as new.
- A page without ads and without the site's "no results" marker counts as a block, not as zero results.
- Network errors do not use up a message's 3 attempts. It stays queued, and `Watcher._resend` retries it (`RESEND_SECONDS`) without any request to the site. A resend leaves out messages Discord has rejected before; those wait for the next run.
- The search builder saves only what a loaded page confirmed (`check.differences`), or a link that `preview` accepted. `Draft.shown` always belongs to `Draft.query`.
- An ad never waits for the AI: whatever goes wrong in `Scorer.review`, the card goes out without a score.
- Ad texts are untrusted. The AI only returns a number, a sentence and a price estimate, and code decides what happens with them.
- Trouble has one meaning (`GLOSSARY.md`). Whatever new failure counts as trouble must call `Watcher._trouble`.
- The bot asks for no permission to read messages, and reacts only to buttons and forms.
- Buttons on cards and on the panel are found by their ID (`DiscordBot.on_interaction`), so they work after a restart. Cards go through `cards.fixed`, or the library keeps every one in memory.
- Only HTTP 400 counts as a rejected message. With a missing permission or channel, ads wait in the queue.
- A run keeps its lock until every card is out, so two runs never load ad pages at once. A resend never asks the site for anything; that is why ad pages are loaded even while Discord is unreachable.
- A block on an ad page counts like any block. `block_streak` is reset only when a whole run, ad pages included, went through.
- Discord allows two channel renames in 10 minutes, so `place_channel` runs in the background.
- Loading a page takes longer than the 3 seconds Discord waits, so `dialogs.checking` answers first.

## Commits and the public repository

`origin` is public: <https://github.com/MihaiHorodinca/kleinanzeigen-watcher>.

- **Every commit must be fit to publish.** No real ads (texts, numbers, photo links, shop names), no other people's names or contact details, nothing from `.env`. The owner's own name and email address are fine (their decision, 2026-12-23).
- **Push only when the owner asks**, and only the branch they mean.
- The history from before 2026-12-23 was replaced because it held real ads. If a copy of it turns up, never merge or push commits from it.

## Tests

```powershell
.venv\Scripts\python -m pytest -n 4
```

Offline, against `tests/fixtures/`: saved pages named `kommode_*` (the site's real markup with made-up ads) and hand-made ones named `synthetic_*`. Run them before every deploy. If the site's markup changes, save a new page there, replace its ads and visit IDs with made-up data before committing, and fix `parse.py`.

## Agent skills

### Issue tracker

Issues and specs are GitHub issues in this public repo, so the commit rule above applies to them too. The plan for later versions stays in the spec; issues hold the work cut from it. See `docs/agents/issue-tracker.md`.

### Triage labels

The five default labels: `needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: `GLOSSARY.md` and `docs/adr/` at the repo root, created when first needed. See `docs/agents/domain.md`.
