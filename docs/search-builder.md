# Feature: build a search inside the bot

Status: built 2026-12-23 for Telegram, moved to Discord forms on 2026-12-30. [link-filters.md](link-filters.md) has the evidence for everything said here about links.

## Goal

Adding a search from the phone takes one form and a few taps, without opening kleinanzeigen.de. Pasting a link works too.

## What people see

1. **New search** on the control panel opens a form: words or a link, maximum price, place (prefilled), radius.
2. The bot answers "Checking…", only for that person, and turns it into the draft:

   > **Kommode**
   > Place: Köln + 10 km
   > Price: up to 50 €
   >
   > 2.431 results before the price limit
   > • three example titles
   >
   > [Category: all ▾]
   > [Material: any ▾]
   > [Colour: any ▾]
   > [Condition: any ▾]
   > [✅ Save] [Words, price, place] [Cancel]

3. A choice in a dropdown loads the new results at once. **Words, price, place** opens the form again.
4. **Save** creates the search and its channel, and starts the first run.

After a mistake in the form, **Try again** opens it with everything still filled in. Several people can build searches at the same time. Bot texts are in English and the site's own names stay German.

## Scope

**The seven fields:** category, place, radius, maximum price, material, colour, condition. The owner chose these on purpose. Do not add others.

**Left out on purpose:** postcodes, districts, towns outside Nordrhein-Westfalen, minimum price, seller, delivery, wanted ads, category-specific attributes (TV type, car year), typed colours or materials, any AI. A shared link still covers the site's own filters among these. The minimum price can still be set when editing a saved search.

## Reading the first message

It applies to the first field of the form when it holds no link. Price and radius typed there win over the other fields.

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
| Category | "All", then up to 24 categories, most results first, as "Haus & Garten › Wohnzimmer (1.137)" | One | Yes |
| Place | A town name, in the form | One | Yes |
| Radius | 5, 10, 20, 30, 50, 100 or 200 km, in the form | One | Yes |
| Price | A maximum, in the form | Number | **No** |
| Material, Colour, Condition | Values from the page with counts, most results first, up to 25 | Several, "or" | Once per change |

- Hide a dropdown when the page offers no values for it.
- Values in use come first in their dropdown, so Discord's limit of 25 never drops one.

**Place.** A typed name is matched against `watcher/collector/towns_nrw.json` (409 towns with their numbers, already in the repository). Ignore case and umlaut spelling, and accept the start of a name. One match is taken at once; 2 to 8 become a dropdown; no match, or more than 8, gives a short hint. "Ratingen" is listed twice with different numbers: show both. The place a search already uses is kept by its number, also outside Nordrhein-Westfalen.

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
- Changed material, colour or condition: load the filtered page for the new count and examples. Unchanged: no request.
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

**Filters** on an opened search shows the same draft, filled from the search's link.

- Parts of the link the builder does not know (seller, delivery, category attributes) are kept unchanged and shown as "Also: …".
- Save writes one version with `changed_by` = `edit` and `rebaseline=True`, so ads already online are not sent. If only the price changed, do not rebaseline.
- A minimum price already set stays. It is changed under **Rules**.
- A search without a place or without words can be edited.
- If someone else changed the search in the meantime, nothing is saved.

## A pasted link

`preview` checks the link as before, then the builder loads it like a saved search. If the page does not confirm every filter, the link can still be saved, but without dropdowns.

## Where it is

| Part | Where |
| --- | --- |
| Read the words, build and read links | `watcher/collector/links.py`, pure functions |
| Read choices and applied filters | `watcher/collector/parse.py` |
| Load and check a page | `watcher/collector/check.py` |
| The draft: loading, changing, saving | `watcher/notify/builder.py` |
| Forms, dropdowns, buttons | `watcher/notify/dialogs.py` |

**Live check, 2026-12-23:** 3 requests. `kommode` in Haus & Garten gave 1,665 results, with Holz or Eiche 724 (675 + 49 on the menu). The page confirmed both values.

**Decided while building:**

- Removing the last tick reuses the page without ticks, so it needs no request.
- When a saved search is opened, a value that has no results right now is kept, not dropped.
- Parts of a link the builder does not know are checked too: seller, delivery and similar by the form's hidden fields, category attributes by the page's own address (`rel=canonical`). So a category attribute blocks a change to a category it does not belong to.
