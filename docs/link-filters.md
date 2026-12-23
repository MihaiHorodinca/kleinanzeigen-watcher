# How Kleinanzeigen puts filters into a link

Checked on 2026-12-23 with the four saved pages and slow live requests: 20 search pages, 3 place-list pages, `robots.txt` and one script. None was blocked. Counts are for Köln at that time.

## Structure

```
/s-<names>/<filters>/<search words>/<code><attributes>
/s-haus-garten/koeln/sortierung:neuste/anbieter:privat/kommode/k0c80l945r10+global.material:wood,oak
```

**The code decides, the names are decoration.** `/s-quatsch/berlin/.../k0c80l945r10` and a link without any names both returned Haus & Garten in Köln, 1,670 results each. A link can therefore be built from numbers alone.

| Part of the code | Meaning | Limits |
| --- | --- | --- |
| `k0` | Search words are in the segment before it | Left out when there are none |
| `c80` | Category | One only. 15 main and 149 sub-categories, listed in every results page |
| `l945` | Place: state, town or district | One only |
| `r10` | Radius in km | Site offers 1, 2, 3, 5, 10, 15, 20, 30, 50, 100, 150, 200. 7 and 12 also worked |
| `+name:value` | Attribute, repeatable | See below |

## Filters before the search words

| Filter | Values |
| --- | --- |
| `sortierung:` | `neuste` used; `entfernung` appears in `robots.txt`. The menu also has relevance and lowest or highest price. The watcher always uses `neuste` |
| `preis:20:100` | Either side may be empty. Hides free ads and ads without a price, so the watcher applies price itself |
| `anbieter:` | `privat`, `gewerblich` |
| `anzeige:` | `angebote`, `gesuche` |
| `versand:` | `ja` (shipping possible), `nein` (pickup only) |
| `paketdienst:` | `dhl`, `hermes` |
| `direktkaufen:` | `aktiv` |
| `seite:2` | Page |

## Attributes after the code

| Attribute | Works in | Values |
| --- | --- | --- |
| `global.farbe` | Any category that has colours, or none | `weiß`, `braun`, `holz`, `schwarz`, ... |
| `global.material` | Same | `wood`, `solid_wood`, `oak`, `glass`, `metal`, ... |
| `global.zustand` | Same | `new`, `like_new`, `ok`, `alright`, `defect` |
| `<category>.<name>_s` | Only its own category | Choices, e.g. `tv_video.art_s:fernseher`, `wohnzimmer.art_s:regale` |
| `<category>.<name>_i` | Only its own category | Ranges, e.g. `autos.ez_i:2015,2020`, `autos.km_i:,100000` |

- **Several values:** comma means "or". `wood,oak` gave 726, exactly 677 + 49.
- **On the page,** several values stand in one field, joined with a comma (seen for `wood,oak`).
- **Several attributes:** each `+` means "and". Seven filters plus a word and a category worked together.
- **Single or multiple choice** is marked per attribute. Brand and TV type are single; colour, material and condition are multiple. More than one value for a single-choice attribute was not tried.
- **The results page describes its own filters:** names, values, counts and ready-made links are in the `FilterChips` data (`browseMenus.attributeMenus`). There is no need to keep a list of attributes. Values with no results are missing, and a menu that is already filtered shows only "Alle".

## Search words

- All words must match: `kommode ikea` gave 533 of about 2,430.
- The site matches word forms: `kommoden` and `kommode` gave the same 2,431.
- **No exclusion.** `kommode--ikea` was read as `kommode ikea`. The watcher's block words do this job.
- Some results do not have the word in the title.
- "Or" between words and exact phrases were not tried.

## Wrong values fail silently

| Mistake | What the site does |
| --- | --- |
| Unknown attribute value (`global.material:quatsch`) | 0 results, no chip for it |
| Attribute of another category | Redirects to the link without it: more results than asked for |
| Unknown filter value (`anbieter:quatsch`) | Ignores it: more results than asked for |

Any builder must compare what the page says it applied with what was asked. The page's hidden form fields and the `SearchForm` data (`attributeMap`, `globalFilters`) show it. The readable chips are not enough: shipping has none.

## Places

- `/s-katalog-orte.html?locationId=<state>` lists the towns of a state with their numbers, for example 409 for Nordrhein-Westfalen. With a town's number it lists the districts, for example 56 for Köln. `robots.txt` allows these pages.
- Districts work like towns: Ehrenfeld is `l978`, and `l978r5` gave 1,321 results.
- The search box's own place lookup is a `.json` address, which `robots.txt` excludes. It was not used.
- **Open:** whether a postcode has its own number.

## What a link cannot do

- Two places or two categories in one link
- Excluding words
- Filtering by the ad's age
- Limiting the search to titles

Two places or categories need two searches. The watcher covers excluded words with block words, and age does not matter because it only sends new ads.

## The watcher's link code

All 2,326 different search links on the collected pages pass through `parse_link`, `page_url` and `with_radius` with their code part unchanged.
