# Feature: build a search inside the Telegram bot

Status: defined and built 2026-12-23. Written so that someone without the earlier discussion can build it. Read `CLAUDE.md` first, then [link-filters.md](link-filters.md), which has the evidence for everything said here about links.

## Goal

Adding a search from the phone takes one text message and a few taps, without opening kleinanzeigen.de. Sharing a link keeps working exactly as today.

## What the owner sees

1. The owner sends `kommode bis 50`.
2. The bot answers "Checking…" and turns that message into the builder card:

   > **Kommode**
   > Category: all
   > Place: Köln + 10 km
   > Maximum price: 50 €
   > Material: any · Colour: any · Condition: any
   >
   > 2.431 results before the price limit
   > • three example titles
   >
   > [Category] [Place]
   > [Radius] [Price]
   > [Material] [Colour]
   > [Condition]
   > [✅ Save] [Cancel]

3. A button replaces the card with its choices. "« Back" or "Done" returns to the card.
4. **Save** creates the search and starts the first run, as the link flow does now.

One message is edited throughout. Bot texts are in English and the site's own names stay German, as elsewhere in the bot.

## Scope

**The seven fields:** category, place, radius, maximum price, material, colour, condition. The owner chose these on purpose. Do not add others.

**Left out on purpose:** postcodes, districts, towns outside Nordrhein-Westfalen, minimum price, seller, delivery, wanted ads, category-specific attributes (TV type, car year), typed colours or materials, any AI. A shared link still covers the site's own filters among these. The minimum price can still be set when editing a saved search.

## Reading the first message

It applies to any plain text that is not a link, when no step is waiting for typed input. `/add <text>` does the same.

| Input | Search words | Max price | Radius |
| --- | --- | --- | --- |
| `kommode` | kommode | none | default |
| `kommode bis 50` | kommode | 50 | default |
| `Lampe Messing bis 1.200 € 20 km` | lampe messing | 1200 | 20 |
| `kommode 20km bis 50` | kommode | 50 | 20 |
| `ikea regal 80` | ikea regal 80 | none | default |
| `bis 50` | rejected: "What are you looking for?" | | |

- Only `bis <number>` (optionally with € or Euro) and `<number> km` **at the end** are special, in either order. Everything else is a search word.
- In the search words, every character that is not a letter or digit becomes a space. This keeps `:` and `/` out of the link. Limit: 60 characters.
- Radius: 1 to 200.

## The fields

| Field | Choices | Kind | Site request |
| --- | --- | --- | --- |
| Category | "All", then the up to 8 categories with the most results, as "Haus & Garten › Wohnzimmer (1.137)" | One | Yes |
| Place | Default place, places of existing searches, or type a town name | One | Yes |
| Radius | 5, 10, 20, 30, 50, or type 1–200 | One | Yes |
| Price | Type a maximum, or `off` | Number | **No** |
| Material | Values from the page with counts, most results first | Several, "or" | Once, on Done |
| Colour | Same | Several, "or" | Once, on Done |
| Condition | Same | Several, "or" | Once, on Done |

- Ticking a value only edits the message. Show 8 values, with "More" for the rest.
- Hide a field's button when the page offers no values for it.
- A radius typed on its own replaces only the radius.

**Place.** A typed name is matched against `watcher/collector/towns_nrw.json` (409 towns with their numbers, already in the repository). Ignore case and umlaut spelling, and accept the start of a name. One match is taken at once; 2 to 8 become buttons; no match, or more than 8, gives a short hint. "Ratingen" is listed twice with different numbers: show both. For places of existing searches, take number and name from the search's link.

**Defaults** go in `config/settings.yaml` under `search_defaults`: `place_id: 945`, `place_name: Köln`, `radius_km: 10`. Give them the same defaults in `config.py`, so an older file still loads.

## Building the link

```
/s-<place name>/sortierung:neuste/<words>/k0[c<category>]l<place>r<radius>[+global.farbe:a,b][+global.material:a,b][+global.zustand:a,b]
```

- The codes decide; the names are cosmetic. Put the place name in for readability and leave the category name out.
- Join the words with `-` and percent-encode them. Sort attributes by name, as the site does.
- **The maximum price never goes in the link.** It goes to `max_price_eur`, because the site's price filter hides free and "VB" ads. That is why the card says "before the price limit".
- The result must pass through `parse_link` unchanged.

## Reading the choices from the page

Everything comes from the results page itself, in the embedded `astro-island` data. Keep this in `parse.py`.

| Needed | Where |
| --- | --- |
| Categories with counts | `FilterChips` → `browseMenus.categoryMenu`. `hiddenMenuItems` have only number and count |
| Names for category numbers | `SearchForm` → `categories` |
| Colour, material, condition | `FilterChips` → `browseMenus.attributeMenus`; key, name and count per value |
| Which menu is which | The attribute name in the value's `url` (`global.farbe`, `global.material`, `global.zustand`), not the label |
| What the site applied | Hidden fields `categoryId`, `locationId`, `radius`, `keywords`, and `SearchForm` → `globalFilters` |

Two traps:

- **A menu that is already filtered shows only "Alle".** Take the choices from the page *without* material, colour and condition (the base page), and keep them while the owner picks.
- **`globalFilters` can use other names than the link:** `global.color` for `global.farbe` and `global.condition` for `global.zustand`. A page may use either, so accept both.

## Requests to the site

- New words, category, place or radius: load the base page. If values are ticked, keep those the new page still offers, tell the owner which were dropped, and load the filtered page too.
- Done with changed ticks: load the filtered page for the new count and examples. Unchanged ticks: no request.
- Save: no request, because the current page was already checked.
- Never load anything the owner did not ask for. Use the watcher's existing fetcher, so the 3–8 s gap covers everything. A usual new search needs 1 to 4 requests.
- While the watcher is backing off after a block, make no request and say until when.

## Checking what was applied

The site fails silently: it drops filters it does not accept and shows too many results. After every page load, compare the page's category, place, radius, words, colour, material and condition with what was asked. On a difference, keep the previous card, say what did not work, and never allow saving the unchecked state.

**No results is allowed**, unlike in the link flow: a watcher for something rare is a normal case. Say "No results right now. You will hear when one appears." If the empty page offers no values, those buttons are hidden.

## Saving

- **Name:** the search words with a capital first letter, cut to 40 characters. If taken, add the place, then a number. It can be renamed later.
- **Starter batch and the VB and free-ad settings:** from `search_defaults`.
- **`source_link`:** the built link. **`filter_summary`:** from the page, as in the link flow.
- No change to the database schema.

## Editing an existing search

Add a **Filters** button to the search card, which opens the same builder filled from the search's link.

- Parts of the link the builder does not know (seller, delivery, category attributes) are kept unchanged and shown as "Also: …".
- Save writes one version with `changed_by` = `edit` and `rebaseline=True`, so ads already online are not sent. If only the price changed, do not rebaseline.
- A minimum price already set stays.
- The existing Price and Radius buttons stay as they are.
- A search without a place or without words can be edited; leave out what it does not have.

Build this second. Adding a search is useful without it.

## Fitting into the code

| Part | Where |
| --- | --- |
| Read the message, build and read links | `watcher/collector/links.py`, pure functions |
| Read choices and applied filters | `watcher/collector/parse.py` |
| Load and check a page | Next to `watcher/collector/preview.py` |
| Builder steps and card | New `watcher/notify/builder.py`; `SearchDialogs.pending` still holds the one step in progress |
| Saving | Existing `repo.add_search` and `repo.update_criteria` |

- Telegram allows 64 bytes of callback data, so send positions in the list, not values.
- A tap on an older card, or on a list that has changed since, answers "This button is out of date".
- `/cancel`, any other command, or a restart drops the unfinished search, as today. A new plain text or link starts over.
- `towns_nrw.json` must be added to the package data in `pyproject.toml`.

## Done when

- [x] Every row of the message table is a test.
- [x] Built links match the examples in `link-filters.md`, including umlauts and several values, and `parse_link` leaves them unchanged.
- [x] The choices are read from `kommode_plain.html`; `kommode_material.html` shows the "only Alle" trap is handled.
- [x] Applied filters are read correctly from `kommode_stacked.html`. `kommode_dropped_filter.html` (asked for `tv_video.art_s:fernseher`, not applied) is reported as a difference.
- [x] `kommode_bad_value.html` and `kommode_empty.html` are treated as "no results", not as a block.
- [x] A bot test goes from text to saved search, and one covers each of: outdated button, dropped values after a category change, name already taken, block during a load, backoff.
- [x] A test counts requests: ticking, price and Save cause none.
- [x] The link flow's tests still pass unchanged.
- [x] One live check, at most 6 requests: `kommode bis 50`, Material Holz and Eiche, category Haus & Garten.
- [x] Documentation updated as `CLAUDE.md` says.

**Live check, 2026-12-23:** 3 requests. `kommode` in Haus & Garten gave 1,665 results, with Holz or Eiche 724 (675 + 49 on the menu). The page confirmed both values.

**Decided while building:**

- Removing the last tick reuses the page without ticks, so it needs no request.
- When a saved search is opened, a value that has no results right now is kept, not dropped.
- Parts of a link the builder does not know are checked too: seller, delivery and similar by the form's hidden fields, category attributes by the page's own address (`rel=canonical`). So a category attribute blocks a change to a category it does not belong to.
- `<number> km` alone changes the radius at any step.

Deploying restarts the live service. Ask the owner first, because the 72-hour unattended test would start again.
