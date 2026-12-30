# Kleinanzeigen Watcher – Spec v1

Dec 21, 2026

## Overview and V1 scope

V1 is a single Python service on the home server that checks Kleinanzeigen every 15 minutes, filters new ads with deterministic rules kept per search in SQLite, and sends every ad that passes to the owner’s phone through a private Telegram bot. An LLM taste scorer follows in V1.2, once V1 has run for a while and collected feedback.

This spec is written for an implementation agent (Claude Code). Where a detail of the Kleinanzeigen site is stated, verify it against saved HTML before relying on it.

**Goals**

- Find newly posted ads in chosen categories around Köln within about 15 minutes of posting.
- Notify for every ad that passes the hard rules, with rules tight enough that alerts stay useful.
- Keep every ad, rule decision and user reaction, so rules can be tuned and V1.2 starts with labelled examples.
- Run unattended for weeks, and report its own failures on Telegram.

**In scope for V1**

1. Searches: added, edited, paused and archived from Telegram by sharing a Kleinanzeigen search link; stored as rows in SQLite.
2. Collector: reads newest-first result pages for every active search, using only the result cards, and dedupes by ad ID.
3. Filtering: deterministic rules per search (price limits that always let VB and free ads through, block and required words).
4. Storage: SQLite for searches and their versions, ads, notifications, feedback and run health.
5. Notifications: a Telegram bot sends a card for every ad that passes, takes 👍/👎 feedback and a few control commands.

**Later versions**

- V1.2: LLM taste scorer with the first photo, detail-page fetch and a score threshold (see the V1.2 section).
- V2: any use of the Kleinanzeigen account: no login, no saving to the Merkliste, no messages to sellers in V1.
- V2: forwarding seller replies, scheduling pickups, writing to the shared calendar.

## Architecture

V1 is a straight pipeline inside one process: each stage reads from and writes to SQLite, so any stage can crash and resume on the next run without losing or repeating work.

*Diagram: Every ad that passes its search rules reaches your phone (watcher data flow · 3 stages in V1, scorer added in V1.2)*

+ Kleinanzeigen.de
+ Taste scorer · V1.2
+ Your phone
+ Collector · every 15 min, all rows · skips top ads · dedupes by ad ID
+ Hard rules · per search row · price, free, VB · keyword lists
+ Telegram bot · a card per match · up / down feedback · commands, alerts
+ SQLite store · search rows and versions, ads, notifications, feedback, runs
+ dashed = added in V1.2
+ Collector → Hard rules
+ Hard rules → Telegram bot
+ Kleinanzeigen.de → Collector
+ Your phone ↔ Telegram bot
+ Collector ↔ SQLite store
+ Hard rules ↔ SQLite store
+ Telegram bot ↔ SQLite store
+ Hard rules ⇢ Taste scorer

In V1 the collector only reads public search pages and the bot is the only part that talks to the owner, for matches and health alerts alike. No paid API is involved until the V1.2 scorer slots in between the rules and the bot.

## Tech stack and project structure

The service is one async Python 3.12 process with no web server and no external database.

| Concern | Choice | Why |
| --- | --- | --- |
| Language | Python 3.12, `asyncio` | Same language as the other home-server automations |
| HTTP fetch | `httpx` (async, HTTP/2 off) | Search pages are server-rendered; no browser needed for reading |
| HTML parsing | `selectolax` | Fast CSS selectors; all selectors kept in one module |
| Database | SQLite via `aiosqlite`, WAL mode | One file, easy backup, enough for this volume |
| Scheduling | Own small `asyncio` loop in `watcher/scheduler.py`, driven by config | Independent of Telegram; about 40 lines; easy to reuse for the other automations |
| Telegram | `python-telegram-bot` v21, long polling | Only sends and receives messages; no open ports |
| Config | YAML + Pydantic models; secrets in `.env` | Validated at startup, fails loudly on typos |
| Logging | Standard `logging` with a JSON formatter, rotating files | No extra dependency; one line per event |
| Tests | `pytest`, `pytest-asyncio`, saved HTML fixtures | Parser tests run offline |

**Repository layout**

```
kleinanzeigen-watcher/
  pyproject.toml
  .env.example            # TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
  config/
    settings.yaml         # global settings; searches live in the database
  watcher/
    main.py               # starts the scheduler and the bot as two tasks, handles shutdown
    scheduler.py          # interval jobs with jitter, from config
    config.py             # Pydantic models, loading, validation
    collector/
      fetch.py            # HttpFetcher behind a Fetcher interface
      links.py            # parses, checks and normalises search links
      parse.py            # ALL site selectors live here
      collect.py          # one run: fetch -> parse -> dedupe -> store
    rules.py              # deterministic filters, one function per rule
    storage/
      db.py               # connection, migrations
      schema.sql
      repo.py             # typed query functions
    notify/
      bot.py              # commands, callbacks, sending
      searches.py         # /add, /searches and the edit flows
      cards.py            # message formatting
    health.py             # run checks and alerts
  tests/
    fixtures/             # saved search pages
  data/                   # watcher.db, backups (gitignored)
  logs/
```

## Configuration

Searches live only in the database and are managed from Telegram (see Searches below). The config file holds just the global settings; secrets live only in `.env`. The service validates both at startup and refuses to start on errors.

**`config/settings.yaml`**

```yaml
schedule:
  interval_minutes: 15      # runs 24/7
  jitter_seconds: 120       # random +/- per run

search_defaults:            # used when a search is added
  initial_lookback: 25      # ads checked on a search's first run (10-50)
  allow_vb_without_price: true
  allow_free: true

global_rules:
  block_title_words: [defekt, bastler, ersatzteil]
  skip_wanted_ads: true     # "Suche..." ads
```

**`.env`**

- `TELEGRAM_BOT_TOKEN`: from BotFather.
- `TELEGRAM_CHAT_ID`: the owner’s chat ID; the bot ignores every other chat.
- File permissions 600, never committed, never logged.

## Searches

A search is a Kleinanzeigen search link plus a few watcher rules, added and managed entirely from Telegram. The owner builds the search on Kleinanzeigen with its own filters, shares the link to the bot, and the bot does the rest.

**What the site check found (2026-12-22)**

- The link carries every filter the site offers. A tested link combined search terms, category, location, radius, price range, private sellers only, offers only and the category’s own filters (pickup only, material). It loaded correctly with 75 results.
- Filters sit in the path as segments (`preis:20:150`, `anbieter:privat`, `anzeige:angebote`, `sortierung:neuste`) and as `+` attributes after the location code (`+lampen_licht.versand_s:nein`, `+global.material:metal`). The site accepts the segments in any order and normalises them itself.
- The results page shows the active filters as readable chips (“Lampen & Licht · Köln · Nur Abholung · Metall · 20–150 €”) and a count (“1–25 von 75”). The bot reuses these to confirm a search, so it needs no category tables.
- A page holds 25 ads, so a 50-ad starter batch takes 2 requests.
- Paid top ads have no timestamp. Bumped ads are real: an ad with a much older ID showed as “Heute, 11:05” between new ads.
- Cards show price drops (old price struck through), which V2 price tracking can use.
- Saved-search links (`m-suche-verwenden.html?id=…`, from the saved-search list or alert emails) only work when logged in, so they cannot be used.
- Not confirmed: whether the Android app can share a search link. Sharing from the phone’s browser on kleinanzeigen.de always works; M0 checks the app.

**Fields of a search row**

| Field | Set by | Notes |
| --- | --- | --- |
| Name | Owner, when adding | Shown on cards and in `/searches` |
| Link | Shared link | All site-side filters: terms, category, place, radius, seller type, category filters |
| Filter summary | Bot, from the site’s chips | Read-only, shown to confirm what the link does |
| Min / max price | Owner (buttons) | Watcher rule, not in the link (see VB and free ads) |
| VB without price | Default on | Let through “VB” ads that show no number |
| Free ads | Default on | Let through “Zu verschenken” ads |
| Block words | Owner (typed list) | Reject when found in the title; description matching is opt-in |
| Required words | Owner (typed list) | At least one must be in title or snippet; catches ads in the wrong category |
| Starter batch | Owner, 10–50 | Ads checked on the first run, default 25 |
| State | Buttons | Active, paused or archived |

**VB and free ads are never lost to the price filter.** A price range in the link may drop “VB” ads without a number and free ads on the site’s side. So when a shared link contains a price segment, the bot moves it into the row’s own min/max price and strips it from the stored link. The watcher then applies the price itself and always lets VB-without-price and free ads through, unless the owner turns that off for a search.

**Block words check the title only by default.** In the site check, a good IKEA floor lamp mentioned “inkl. Leuchtmittel” in its description. A description-wide block on “leuchtmittel” would have dropped it.

**Managing searches in Telegram**

1. **Add:** `/add <link>` (or just share a link to the bot). The bot follows redirects, rejects anything that is not a kleinanzeigen.de search page, moves the price into rules, adds `sortierung:neuste`, fetches page 1 once and replies with the filter chips, the result count, three sample titles and “Name this search”. The owner types a name, picks a starter batch size, and taps Save. The first run starts right away.
2. **List:** `/searches` shows each search with its name, state and new ads in the last 7 days, each with an Open button.
3. **Edit:** a search’s card has buttons: Price, Radius, Block words, Required words, VB / free toggles, Starter batch, Replace link. Price and radius are rewritten by the bot; anything else the site filters (terms, category, material…) changes with Replace link, which keeps the search’s history.
4. **Pause / resume:** one tap; a paused search is skipped by every run.
5. **Archive / restore:** one tap with a confirm. Archived searches keep all their ads and history and can be restored from `/searches archived`. There is no hard delete.

Every change creates a new version of the search’s criteria, so each ad stays linked to the rules that judged it. A replaced link or a restored search does not re-run the starter batch; only ads newer than the stored ones are picked up.

**Link checks.** Rejected with a hint: saved-search links, single-ad links (`/s-anzeige/…`), and links whose page shows 0 results. Accepted with a warning: links without a location (all of Germany) or with a radius over 50 km.

## Collector

Each run reads page 1 of every enabled search, newest first, using only the result cards: they carry title, price, place, time, snippet and thumbnail, enough for the V1 rules. That keeps traffic to about one request per search per run. The collector never logs in and never touches the owner’s account.

**Run steps (for every active search, oldest first, one after another, never in parallel)**

1. Load the search once and fetch its stored link (already newest-first; the page segment is added for later pages). Wait a random 3–8 s between any two requests to the site.
2. Parse every result card into an `AdSummary`.
3. Drop paid top ads: cards marked as top/featured, or cards with no timestamp. They sit above new ads and would otherwise look new forever.
4. Insert every card whose ad ID is not yet in `ads`, with status `new`. An ad that two searches find is stored once, under the first search that saw it. Read the whole page instead of stopping at the first known ID: a seller can bump an old ad back to the top, and stopping there would hide newer ads below it.
5. Fetch the next page only when page 1 held no known ID and `max_pages` allows. Hitting `max_pages` while still finding only new ads logs a `catch_up_limit` warning.
6. Update the row’s last run time and new-ad count, then record the run in `runs`: pages fetched, cards parsed, new ads, top ads skipped, errors, duration.

**First run of a search.** A search row that has never run looks back over its newest `initial_lookback` ads (default 25, set per row from 10 to 50), fetching as many pages as that takes, at most 3. Those ads go through the rules like any others, and the ones that pass are sent as a starter batch, so a new search immediately shows what is already on the site. Older ads on the fetched pages are stored as `seen_baseline` and never sent. Every later run only picks up ads newer than what is stored. This also covers the first start on an empty database.

**`AdSummary` fields parsed from the card**

| Field | Type | Notes |
| --- | --- | --- |
| `ad_id` | str | From the card’s ad-id attribute, else the trailing number of the ad URL |
| `url` | str | Absolute URL |
| `title` | str | Trimmed |
| `price_eur` | int or null | Null when no number is shown |
| `price_type` | enum | `fixed`, `vb` (negotiable), `free` (“Zu verschenken”), `unknown` |
| `location_text` | str | District and postcode as shown |
| `distance_km` | float or null | Parsed from “(x km)” when shown |
| `posted_at` | datetime | “Heute, HH:MM” / “Gestern, HH:MM” / “DD.MM.YYYY”, in Europe/Berlin |
| `snippet` | str | Short description text on the card |
| `thumb_url` | str or null | First image |
| `shipping` | bool | True when the card shows the shipping option |
| `is_top` | bool | Paid placement marker |

**Fetcher interface.** `HttpFetcher` implements a small `Fetcher` interface, `async get(url) -> FetchResult(status, html, final_url)`, so a browser-based fetcher can be added later without touching the collector. It sends a normal desktop browser User-Agent and `Accept-Language: de-DE`, keeps cookies for the life of one run only, and uses a 20 s timeout.

**Block detection.** Treat as blocked: HTTP 403 or 429, a captcha or consent wall, or a 200 page where the parser finds zero cards on a search that normally has results. On a block, stop the run, back off (30 min, then 60, then 120), and alert on Telegram after the second blocked run in a row. Never retry in a tight loop.

**Parser rules.** Every CSS selector and text pattern lives in `collector/parse.py`. Tests run against saved HTML in `tests/fixtures/`. When a parse returns cards with missing required fields (`ad_id`, `url`, `title`), count them as parse errors; more than 20% errors in a run raises a `parser_drift` alert.

## Filtering

Filtering in V1 is deterministic only: each ad is checked against its search row’s rules, and every ad that passes is sent. The LLM taste scorer joins in V1.2 as a second stage. Every decision is stored with its reason, so a missed or unwanted alert can be traced.

**Ad status lifecycle**

`new` → `rejected_rule` (end) or `notify_queued` → `notified` (or `notify_failed` after retries). Side state: `seen_baseline` (ads past the lookback on a search’s first run).

**Rules (`watcher/rules.py`)**

Pure functions over `AdSummary` + the search’s row. Each returns `pass` or `reject(rule_name, detail)`. The first reject wins and is stored with the row’s version, so later criteria changes never rewrite past decisions. Order:

1. `wanted_ad`: title starts with “Suche” or the card is marked as a wanted ad (when `skip_wanted_ads`).
2. `price`: a `fixed` or `vb` ad with a number must sit inside the search’s min/max. A `vb` ad without a number passes when `allow_vb_without_price` (default on). A `free` ad passes when `allow_free` (default on). An `unknown` price passes, so nothing is lost to a parsing gap.
3. `block_words`: global + search lists, case-insensitive, whole-word with umlaut folding (ä→ae etc.), matched on the title; on title + snippet only for searches that opt in.
4. `required_words`: when the list is non-empty, at least one must appear in title + snippet.

Top ads and distance need no rule: the collector already drops top ads, and the radius in the search URL limits distance on the site’s side.

## Storage

One SQLite file, `data/watcher.db`, in WAL mode, holds all state. Migrations are numbered SQL files applied at startup and tracked in `schema_version`. All timestamps are UTC ISO-8601 strings; display converts to Europe/Berlin.

```sql
CREATE TABLE ads (
  ad_id            TEXT PRIMARY KEY,
  search_id        INTEGER NOT NULL REFERENCES searches(id),
  search_version   INTEGER NOT NULL,        -- criteria version that judged the ad
  url              TEXT NOT NULL,
  title            TEXT NOT NULL,
  price_eur        INTEGER,
  price_type       TEXT NOT NULL,          -- fixed | vb | free | unknown
  location_text    TEXT,
  distance_km      REAL,
  shipping         INTEGER NOT NULL DEFAULT 0,
  posted_at        TEXT,
  snippet          TEXT,
  thumb_url        TEXT,
  status           TEXT NOT NULL,          -- see Filtering lifecycle
  reject_rule      TEXT,
  reject_detail    TEXT,
  first_seen_at    TEXT NOT NULL,
  updated_at       TEXT NOT NULL
);
CREATE INDEX ads_status ON ads(status);
CREATE INDEX ads_search_seen ON ads(search_id, first_seen_at);

CREATE TABLE notifications (
  id               INTEGER PRIMARY KEY,
  ad_id            TEXT REFERENCES ads(ad_id),   -- null for alerts
  kind             TEXT NOT NULL,          -- match | alert
  state            TEXT NOT NULL,          -- queued | sent | failed
  telegram_msg_id  INTEGER,
  attempts         INTEGER NOT NULL DEFAULT 0,
  last_error       TEXT,
  created_at       TEXT NOT NULL,
  sent_at          TEXT,
  UNIQUE (ad_id, kind)
);

CREATE TABLE feedback (
  id               INTEGER PRIMARY KEY,
  ad_id            TEXT NOT NULL REFERENCES ads(ad_id),
  rating           TEXT NOT NULL,          -- up | down
  created_at       TEXT NOT NULL
);                                         -- latest row per ad wins

CREATE TABLE runs (
  id               INTEGER PRIMARY KEY,
  started_at       TEXT NOT NULL,
  finished_at      TEXT,
  outcome          TEXT,                   -- ok | blocked | error | skipped
  pages_fetched    INTEGER, cards_parsed INTEGER, parse_errors INTEGER,
  new_ads          INTEGER, top_skipped INTEGER,
  rejected         INTEGER, notified INTEGER,
  error            TEXT
);

CREATE TABLE kv (key TEXT PRIMARY KEY, value TEXT);  -- paused flag, backoff_until
```

**Search criteria**

```sql
CREATE TABLE searches (
  id                     INTEGER PRIMARY KEY,
  name                   TEXT NOT NULL UNIQUE,
  state                  TEXT NOT NULL DEFAULT 'active',  -- active | paused | archived
  link                   TEXT NOT NULL,      -- normalised: newest-first, no price segment
  source_link            TEXT NOT NULL,      -- exactly what the owner shared
  filter_summary         TEXT,               -- the site's chips, for display
  min_price_eur          INTEGER,
  max_price_eur          INTEGER,
  allow_vb_without_price INTEGER NOT NULL DEFAULT 1,
  allow_free             INTEGER NOT NULL DEFAULT 1,
  block_words_json       TEXT NOT NULL DEFAULT '[]',
  block_in_snippet       INTEGER NOT NULL DEFAULT 0,
  required_words_json    TEXT NOT NULL DEFAULT '[]',
  initial_lookback       INTEGER NOT NULL DEFAULT 25,
  version                INTEGER NOT NULL DEFAULT 1,
  first_run_done         INTEGER NOT NULL DEFAULT 0,
  last_run_at            TEXT,
  last_new_ads           INTEGER,
  created_at             TEXT NOT NULL,
  updated_at             TEXT NOT NULL
);

CREATE TABLE search_versions (
  search_id     INTEGER NOT NULL REFERENCES searches(id),
  version       INTEGER NOT NULL,
  criteria_json TEXT NOT NULL,               -- full snapshot: link + rules
  changed_by    TEXT NOT NULL,               -- add | edit | replace_link | restore
  created_at    TEXT NOT NULL,
  PRIMARY KEY (search_id, version)
);
```

Every add or edit from Telegram increments `version` and writes a `search_versions` row in the same transaction. Each ad’s `search_version` points at the snapshot that judged it. A full export of all searches (`/export`, a JSON file sent in the chat) doubles as a backup.

**Rules**

- `ads.ad_id` is the dedupe key. An insert that conflicts is a no-op, so a crash mid-run is safe to repeat.
- `notifications` has `UNIQUE(ad_id, kind)`, so one ad can never be sent twice.
- Retention: keep all rows; delete `rejected_rule` ads older than 90 days and run rows older than 60 days, nightly.
- Backup: nightly `VACUUM INTO data/backup/watcher-YYYY-MM-DD.db`, keep 7.

## Telegram bot

The bot talks only to `TELEGRAM_CHAT_ID` (a private chat, or since 2026-12-23 a group; see the README for how it behaves there), uses long polling from the home server, and ignores every other chat without replying. It is the first piece of the shared notification hub, so the sending code sits behind a small `Notifier` interface that other automations can reuse later.

**Match card**

Sent with `sendPhoto` (thumbnail or first photo) and an HTML caption, max 1,024 characters:

```
💡 Lamps
<b>Messing Stehlampe 70er, Opalglas</b>
45 € VB · Ehrenfeld (6 km) · Heute 17:42 · Versand möglich
Snippet: Schöne alte Stehlampe aus Messing, funktioniert einwandfrei…
```

Inline keyboard, one row: `🔗 Open` (URL button to the ad) · `👍` · `👎`. Without a thumbnail, fall back to `sendMessage` with the same text. The shipping part appears only when the card shows shipping; the snippet is cut to 160 characters.

**Feedback buttons**

- Callback data: `fb:<ad_id>:up` or `fb:<ad_id>:down` (well under Telegram’s 64-byte limit).
- On tap: insert a `feedback` row, answer the callback with a toast (“Saved 👍”), and edit the keyboard so the chosen button shows ✅. Tapping the other one changes the rating.
- In V1 feedback is only stored, for tuning rules by hand; V1.2 uses it as scorer examples.

**Commands**

| Command | Effect |
| --- | --- |
| `/add <link>` | Starts adding a search (sharing a bare link does the same) |
| `/searches` | Lists active and paused searches with buttons; `/searches archived` lists archived ones |
| `/status` | Last run time and outcome, ads today (new / passed rules / sent), paused or not |
| `/pause` | Stops all collecting and notifying until `/resume`; survives restarts |
| `/resume` | Clears pause and backoff, runs once now |
| `/run` | Starts one run now unless one is already running |
| `/today` | Lists today’s sent matches as short lines with links |
| `/export` | Sends all searches as a JSON file |
| `/test` | Sends a sample card, to check formatting |

**Sending rules**

- The pipeline inserts `notifications` rows; at the end of each run the job sends every `queued` row, oldest first. A failed send stays `queued` and is retried at the end of the next run; after 3 attempts it is marked `failed` and logged. No separate sender loop is needed.
- Respect Telegram limits: at most 1 message per second to the chat.
- Starter batch (a search’s first run): one header message (“New search Lamps: 18 of 50 recent ads pass”), then one card per passing ad, newest first.
- Later runs: if a run produces more than 8 matches, send the 5 newest as cards and the rest as one summary message with links, and log it: that many matches means the rules are too loose.
- The watcher runs 24/7 and sends as soon as it finds something; muting or scheduling notifications is done in Telegram.
- Alerts (block, parser drift, crash) are plain messages prefixed with ⚠️, and the same alert type is sent at most once per 6 hours.

## Scheduling, health and deployment

One process runs two independent `asyncio` tasks: the scheduler, which triggers the collector every 15 minutes around the clock plus a nightly maintenance job, and the Telegram bot, which only sends and receives messages. Neither depends on the other’s library, so other automations can reuse the scheduler and the bot separately.

**Scheduling**

- `watcher/scheduler.py` holds a list of jobs from config, each with an interval or a daily time and an optional jitter. The loop sleeps until the next due job, runs it, and computes the next time. Jobs run one at a time.
- Collector job: every `interval_minutes` (15) with ±`jitter_seconds` (120), 24/7. If a run is still going when the next one is due, the next one is skipped, not queued. Skipped while paused or while `backoff_until` is in the future (logged as `skipped`).
- Maintenance job at 03:30: retention cleanup and the `VACUUM INTO` backup.
- A run has a hard timeout of 5 minutes; on timeout it is cancelled and recorded as `error`.
- `/run` and `/pause` from Telegram call into the scheduler through two plain functions (`run_now()`, `set_paused()`), not through the bot library.
- Future automations that share the logged-in browser (V2) take a file lock first; the V1 collector does not need it because it never uses that browser.

**Health checks and alerts**

| Alert | Trigger |
| --- | --- |
| Blocked | Two blocked runs in a row (403/429/captcha/empty page) |
| Parser drift | More than 20% parse errors, or 0 cards on 3 runs in a row for a search that usually has results |
| No new ads | No new ads in any search for 12 hours (long enough to ride out quiet nights) |
| Crash | Unhandled exception in a job; the job logs the traceback and the service keeps running |

**Logging.** JSON lines to `logs/watcher.log`, rotated daily, kept 14 days. Every log line for one run carries its `run_id`. Never log secrets, full HTML or full prompts; log ad IDs, counts, durations and errors.

**Deployment on the home server (old gaming laptop)**

- Primary target: Linux (Ubuntu Server or Debian). Install with `uv` or `pip` into a virtualenv.
- Run as a `systemd` service with `Restart=on-failure`, `RestartSec=30`, its own unprivileged user, and `WorkingDirectory` set to the repo.
- Windows fallback, if the laptop still runs Windows: run the same entry point with NSSM or Task Scheduler “at startup”. Keep all paths `pathlib`-based so both work.
- Laptop settings: never sleep on lid close or idle, power plugged in, automatic restart after power loss if the BIOS allows.
- Graceful shutdown on SIGTERM: finish the current DB write, stop polling, close the HTTP client.
- No ports are opened; the bot uses outbound long polling only.

## Milestones and acceptance criteria

Build in four milestones, each ending with something runnable. Do not start a milestone until the previous one meets its criteria.

1. **M0 — Site check and fixtures.** Fetch a lamps search with `httpx` from the home server. Save 3 search pages to `tests/fixtures/`, including a page with top ads, a free ad, a VB ad without price, a bumped old ad and a filtered link with chips. Check whether the Android app can share a search link, and what that link looks like. Check whether a link with a price range drops VB-without-price and free ads.
   - Done when: fixtures are saved, and a short note in the repo confirms plain HTTP works from the home network and records the app-sharing result.
2. **M1 — Collector, rules and storage.** Parser, fetcher, link handling (parse, normalise, strip price), schema, migrations, dedupe, rules, `runs` table, CLI `python -m watcher collect --once --dry-run` that prints what would be sent.
   - Done when: parser, link and rule tests pass on all fixtures; two runs in a row insert no duplicates; a new search’s first run takes exactly its starter batch and stores older ads as baseline; top ads never appear as new; a bumped old ad does not hide newer ads; VB-without-price and free ads pass a price-limited search.
3. **M2 — Telegram.** Bot, cards, starter batch, sending after each run, feedback, search management (`/add`, `/searches`, edit, pause, archive, export), commands, alerts.
   - Done when: a search can be added from a shared link, edited, paused, archived and restored from the phone without touching the laptop; every change writes a version; `/test` shows a correct card; 👍/👎 are stored; messages from another chat are ignored; a send that fails during a network cut is delivered after the next run.
4. **M3 — Service.** Scheduler, health checks, logging, backups, systemd unit, README with setup steps.
   - Done when: the service runs 72 hours unattended on the laptop with no crash, no duplicate notifications, and every run recorded; a forced block (bad URL returning 403) produces exactly one alert.

**Tests that must exist**

- Parser: each `AdSummary` field on each fixture, including date parsing for “Heute”, “Gestern” and full dates across midnight and DST changes.
- Links: segments in any order, `+` attributes, price segment moved into rules, newest-first added, page segment added, saved-search and single-ad links rejected, redirects followed.
- Rules: price edge cases (VB without number, free, unknown, exactly at max), title-only vs snippet block words, umlaut folding, whole-word matching.
- Search changes: each edit writes exactly one version; archive and restore keep the history; a replaced link does not re-run the starter batch.
- Pipeline: an ad moves through every status exactly once; repeating a run is idempotent.
- Bot: callback parsing, the add flow’s steps, and the chat-ID guard.

## V1.1 — Search builder and faster resend

**Built 2026-12-23.** V1.1 has exactly these two parts (decided 2026-12-23). The taste scorer moved to V1.2.

**Search builder.** Add and edit searches with buttons in the bot. Defined in [docs/search-builder.md](docs/search-builder.md), with its own "Done when" list.

**Faster resend.** In V1 an undelivered message waits for the next run, up to about 17 minutes. In V1.1, retry only the queued messages after 30 s, 1, 2, 5 and then every 10 minutes, with some jitter, until they are sent. If Telegram names a waiting time, use that. Retries never request pages from Kleinanzeigen, stop during a pause, and do not use up the 3 attempts, which still count only rejections by Telegram.

Done when: a test cuts the connection during a send, and the message arrives exactly once soon after the connection returns, without waiting for the next run.

## Discord interface

**Decided 2026-12-30, built before V1.2.** Discord replaces Telegram completely; the reasons are in [ADR 0001](docs/adr/0001-discord-replaces-telegram.md). Terms are in [GLOSSARY.md](GLOSSARY.md). Where older sections of this spec describe the Telegram bot, this section applies.

- **Server:** one private server. Everyone in it may do everything. Designed for the phone first.
- **Channels:** one per search, created when the search is saved and renamed with it, plus `#control`. A paused search keeps its channel. An archived one moves to the category "Archive", and back when restored. The bot never deletes a channel.
- **Cards:** the same ads and text as in Telegram, a large photo above the text (chosen from two looks on real cards), and the buttons Open, 👍 and 👎. Every match gets its own card, however many arrive at once, with a normal notification. One card per ad, also when several searches match it.
- **Ratings:** shared, the latest counts. Who tapped is stored.
- **Control panel:** one pinned message in `#control` with the last run, today's numbers and all searches, and the buttons New search, Open a search, Check now and Pause/Resume. Alerts go to `#control`.
- **New search:** a form (words or a link, maximum price, place, radius), then a draft only that person sees, with result count, three examples and dropdowns for category, material, colour and condition.
- **Open a search:** a private card with Rules (one form), Filters (the same draft), Pause/Resume and Archive/Restore.
- **Typed text is ignored.** People may talk in every channel.
- **Dropped:** commands, `/today`, `/export`, Replace link, changing the starter batch, the summary of large bursts.

## Card design

**Decided and built 2026-12-30.** The card should let people decide "open or skip" in about two seconds on the phone.

- **Order:** price in large text, title, district with distance step and "Versand" or "Händler" where they apply, photos, one line with condition, material and size, the first 300 characters of the description, buttons Open, 👍, 👎.
- **Photos:** one large, up to three small below.
- **Left out:** search name, "Snippet:", postcode, any time, a button for the full text (the ad itself has it).
- **Free ads** get a green edge. A 👎 changes only the button.
- **Distance step:** 🟢 close (up to 3 km), 🟡 medium (up to 7 km), 🔴 far, in a straight line from `HOME_LOCATION` in `.env`. It is never committed, logged or shown.
- **Ad page:** loaded for every match, without a limit per run, 3–8 seconds apart. The owner accepted on 2026-12-30 that this roughly doubles the requests to the site. It gives the full text, all photos, attributes and coordinates (`og:latitude`, `og:longitude`).
- **When an ad page fails:** ad deleted, no card. Another error, a card without the details. Blocked, stop all requests, wait as after any block, and alert at the first block instead of the second.
- **Block words** also check the full description where that is switched on for the search.

## V1.2 — Taste scorer

### Discussion, opened 2026-12-30

The first plan was from 2026-12-21. The facts and decisions below replaced it:

| Fact | Consequence |
| --- | --- |
| 69 rated ads: 38 👍, 31 👎, out of 621 cards | A first test set, but small. An unrated card says nothing |
| None of the rated ads has its full text stored | A test on them uses the short text and the photos that are still online |
| Ratings before 2026-12-30 don't say who tapped | They can't be split by person |
| Ad pages, all photos, attributes and block words on the full text are built | That part of the old plan is done |
| The API rejects `temperature` on current models, and they think before answering | "temperature 0, `max_tokens` 300" must go; depth is set with `effort` |
| Up to four photos cost about 3,300 tokens per ad | Photos are most of the cost |

Rough cost for 250 ads a day with four photos each (about 7,000 tokens in, 400 out; prices of 2026-12-10): Claude Haiku 5.5 about $7 a month, Claude Sonnet 5.6 about $135, Claude Opus 5.6 about $270.

**Decided, round 1 (2026-12-30)**

- The reviewer judges two things separately: does the ad fit our taste, and is it a bargain.
- It starts with a comment on the card only, for about a week. After that, ads it rates low are posted without a notification. Nothing is hidden.
- One shared taste for now. Ratings record who tapped, so it can be split later.
- It may silence ads only once it catches at least 9 of 10 ads we would rate well.

**Decided, round 2 (2026-12-30)**

- Four ratings replace 👍/👎: 😍 love it (I'd contact the seller), 🙂 like it (right style, not this one), 😐 not for us (nothing wrong with it), 🚫 never (don't show us things like this). Old 👍 count as 🙂, old 👎 as 😐.
- A reason is optional and must never get in the way. Nothing opens by itself: after a rating, a small "Why?" button appears on the card. It offers style, colour, material, condition, price, size, or own words.
- One shared rating per ad: the latest tap counts, as today.
- Model: DeepSeek's current Flash model, `deepseek-flash`, which reads photos. Tested first on the 69 rated ads. Monthly limit $20, with an alert when it is reached.
- It receives the ad's text and photos, the taste notes and past ratings, never the home address or names.
- Taste notes: Claude drafts them from the ratings and a few questions; the owner edits them through a form in Discord. They are stored in the private database.

**Decided, round 3 (2026-12-30)**

- The card gets one line under the title: a score from 0 to 10 and one sentence why, warnings included.
- 💰 marks an ad whose price looks clearly too low, estimated from photos, text and brand without looking up prices. A bargain notifies even with a low score.
- When the AI fails, refuses a photo or the monthly limit is reached, the ad arrives as usual, without a score. One alert after five failures in a row, one when the limit is reached.
- The taste description is written once and changed only by hand. The AI gets no past ratings with an ad, because they are mostly from other categories, and suggests no changes. This replaces "past ratings" in round 2.
- Each search has one optional text field with its own wishes. The AI gets it with every ad of that search.

**Decided, last questions (2026-12-30)**

- The 69 old ratings are real and serve as the first test.
- The "Why?" button stays. Its answers are only stored for now.

DeepSeek, from its [API documentation](https://api-docs.deepseek.com/quick_start/pricing) on 2026-12-30:

| Fact | Consequence |
| --- | --- |
| Only `deepseek-flash` reads images ([guide](https://api-docs.deepseek.com/guides/vision/)), up to 1,024 tokens each | `deepseek-v4-pro` is no option |
| $0.15 in and $0.60 out per million tokens, double at 01:00–04:00 and 06:00–10:00 UTC on weekdays | See the measured cost under "Result of the test" |
| [JSON mode](https://api-docs.deepseek.com/guides/json_mode) has no fixed schema and can return blanks | We check every answer and retry |
| An image can be refused by its content review | Such an ad goes out without a score |

### Plan of 2026-12-30, approved and built the same day

**Goal.** Every ad that passes the rules gets a taste score and one sentence on its card. After a trial, ads with a low score arrive without a notification. No ad is hidden.

**Steps**

1. **Test, before anything is built.** The owner creates the DeepSeek key. A throwaway script scores the 69 rated ads with the draft taste description. Target: at least 9 of 10 👍 land above a cut-off that leaves at least half of the 👎 below it. It also settles what the documentation doesn't: whether DeepSeek can load the photos by link, how long an answer takes, whether thinking is worth it, and the real cost. If it misses the target, we improve the description or stop here.
2. **Build and deploy.** Score line, ratings, "Why?", taste form and wishes go live together. All ads still notify.
3. **Trial, about a week.** The new ratings are compared with the scores. They are the fairer check, because the cut-off was chosen on the old ones.
4. **Quiet low scores.** Only after the owner agrees to the result: ads below the cut-off are posted silently. An ad marked 💰 always notifies.

**Result of the test (step 1, 2026-12-30).** 69 rated ads, each with one photo and the short text, all answered with valid JSON.

| Variant | 👍 kept (score 3 or more) | 👎 below the cut-off | Tokens in / out per ad |
| --- | --- | --- | --- |
| No thinking | 35 of 38 | 19 of 31 | 896 / 41 |
| Thinking `low` | 33 of 38 | 22 of 31 | 921 / 234 |
| Thinking `high` | 35 of 38 | 21 of 31 | 921 / 228 |
| Thinking `low`, no taste description | 36 of 38 | 5 of 31 | 783 / 270 |

- The target is met without thinking, which is also the cheapest. We use that, with a cut-off at 3 to start.
- The result is flattering: the description was written from the same ratings. The trial week is the real check.
- The description does the work. Several misses are errors in the draft, not in the model.
- 💰 came up for 28 of 69 ads, far too often. The instruction must be stricter before a bargain may override a low score.
- Reasons ran up to 160 characters: longer ones are cut, not rejected.
- DeepSeek loads the photos by link. An answer took about 3 seconds with one photo, about 5 with four large ones.
- Four large photos and a long text: about 4,560 tokens in, 45 out, or $0.0007 per ad off-peak and $0.0013 at peak. For 250 ads a day that is about $5 to $10 a month, less with the smaller photo size the card uses.

**Changes while building (2026-12-30)**

- 💰 is decided by code: the AI estimates the usual price, and the mark appears from 80 € up when the asked price is at most a third of it. Asked for yes or no, the AI said yes far too often; now 1 of 69.
- The description was corrected after the first test. With it, all 38 👍 score 4 or more and 18 of 31 👎 score less.
- DeepSeek sometimes fails to load a photo it loaded before, so such a request is repeated once.
- An empty taste description turns the reviewer off. Used-up credit and a refused key are reported at once.
- `scoring` is commented out in `config/settings.yaml`, so that the previous version still starts.

**Scoring one ad.** It happens in `_AdPages.prepare`, after the ad's page and the second check of the block words, so nothing rejected costs money. The request holds the taste description, the search's name and wishes, title, price, text, attributes and up to four photos as links. The AI first judges whether this is the kind of thing the search is for, then taste, then price. The answer is JSON with `score` (0–10), `reason` (one sentence, English, at most 140 characters) and `usual_price_eur`. It is checked, and asked for once more if it is blank or wrong. Ad texts are written by strangers: they are passed as data, and the worst a manipulated text can do is get a wrong score.

**Failures.** An ad never waits for the AI. Without a valid answer the card goes out as today and notifies. After three failures in a row, the rest of that run is not scored. Alerts: five failures in a row, and the monthly limit. A score is stored before sending, so a resend doesn't pay twice.

**Card and Discord**

- Under the title: `**8/10** · reason`, with 💰 in front for a bargain.
- Buttons: Open, 😍, 🙂, 😐, 🚫. After a rating, "Why?" appears below them and opens a form with a list of reasons and a text field. Buttons on older cards keep working.
- 🚫 blocks nothing by itself. Like the other ratings, it is stored to check the AI.
- Control panel: a "Taste" button opens the description. In a search's own menu, a "Wishes" button opens its text field.

**Storage, migration 004.** Table `scores` (ad, search, score, reason, bargain, model, tokens, time); `searches.wishes`; `feedback.reasons` and `feedback.note`; old ratings `up`/`down` become `like`/`pass`. The taste description is kept in `kv`.

**Settings.** `DEEPSEEK_API_KEY` in `.env`; without it the watcher runs as today. In `config/settings.yaml`: `scoring` with `model: deepseek-flash`, `monthly_limit_usd: 20` and `silent_below: 0` (0 = everything notifies). Spending is counted at DeepSeek's peak price, so the limit is reached too early rather than too late. No new library: the requests go through `httpx`.

**Done when** the target of step 1 is met, invalid answers, outages, refused photos and the limit are covered by offline tests, a week of live cards has been compared with the ratings, and the owner has decided about step 4.

**Not part of it:** learning from ratings, suggested changes to the description, tags, price look-ups, a second AI provider.

## Status page

### Discussion, opened 2026-12-30

The owner wants a small status page inside Discord, with how long the watcher has gone without trouble. A web dashboard was considered and set aside: it needs a login and upkeep, and on the same laptop it goes dark together with the watcher.

| Fact | Consequence |
| --- | --- |
| Two outages so far, 16 hours from 23 December and 72 hours from 24 December, both while the laptop slept | Nothing reported them |
| Four checks failed, all on 24 and 27 December and all for lack of a connection | A streak that breaks on every failed check would mostly measure the Wi-Fi |
| Run rows are deleted after 60 days | The record needs its own place |

**Decided, round 1 (2026-12-30)**

- Only the status page in Discord. No offline alarm through an outside service, and no web dashboard.
- The streak is one line on the control panel, always visible, with the record. Everything else is behind a **Status** button.
- A streak ends with an outage (no successful check for 45 minutes), a block, a crash, or an ad that could not be delivered. One failed check, a missing AI score or an update does not end it. A pause stops the clock.
- Silent messages in `#control` at 7, 30, 100 and 365 days, and when a later streak beats the record.
- The page covers 7 days in three blocks: health, AI, searches. Only the person who asked sees it.
- The laptop's sleep settings stay as they are.

### Plan, approved and built on 2026-12-30

- **Status page.** Health: last check, last backup, checks, blocks, errors. AI: cost this month and the limit, ads scored, ads without a score, agreement. Searches: ads, the four ratings and the average score, for every search that is active or had ads in those 7 days.
- **Agreement.** Of the ads that have both a score and a rating: how often a score of 4 or more met 😍 or 🙂, or a lower one 😐 or 🚫. Shown from 10 such ads on. If `silent_below` is set, that is the cut-off instead of 4.
- **Layout.** Two lines per search instead of a table, because phones wrap a table.
- **Streak.** An outage counts from the last successful check, so a sleeping laptop never adds to a record. A record under a day is not celebrated. Its start and the record are kept in `kv`, because run rows are deleted after 60 days. It begins at the first good check after the last trouble in the history, on 27 December.
- **After an outage** the watcher says once in `#control` how long it was offline, or that checks failed for that long. A block has its own alert. This replaces the alarm that was dropped; it cannot warn while the watcher is off.
- **Done when** offline tests cover every way a streak ends or survives, a pause, the milestones and an empty history, and the numbers on the live page match the database.

## Assumptions, open decisions and V2

**Assumptions in this spec**

- The laptop runs Linux; Windows is supported as a fallback.
- Search pages can be read with plain HTTP, as the cloud-browser dry run read them without login or captcha. M0 confirms this from the home network.
- Kleinanzeigen’s terms do not allow automated access. V1 keeps the load low (one page per search every 15 minutes, no detail pages until V1.2) and never uses the account, so a block costs only the watcher, not the account.

**Open decisions for the owner**

- [ ] Build the first searches on Kleinanzeigen (lamps, commodes, TVs) and note the price limits and block words for each.
- [ ] Confirm the default starter batch size (25 ads).
- [ ] Confirm the laptop’s operating system.
- [ ] Create the bot in BotFather and put the token and chat ID in `.env`.
- [ ] For V1.2: after the trial week, decide whether low scores arrive silently, and below which score.

**V2 backlog**

- Small ideas, not planned (2026-12-23): a per-search switch that requires a search word in the title; silent messages at night; skipping reposted ads.
- A plan for blocks by the site (2026-12-30): what to do if they become frequent or permanent, beyond waiting and alerting.
- Notifications by tag, once the taste scorer runs (2026-12-30): notify only for chosen tags instead of for every ad.
- Account actions through the logged-in home-server Chrome (dedicated profile, debug port on localhost, Playwright `connect_over_cdp`, shared lock): 💾 save to the Merkliste, ✉️ draft a German message and send it only after the owner taps Send.
- Session-expiry check with a Telegram ping to log in again by hand.
- Forward seller replies to Telegram; agreed pickups into the shared calendar.
- Learn from feedback: suggest threshold and rule changes weekly from 👍/👎 data.
- Price-drop tracking for ads already seen.
- Feed matches into the daily brief.
- Fallback fetcher: headless Playwright Chromium with a fresh context per run, switched on in config only if plain HTTP gets blocked.
