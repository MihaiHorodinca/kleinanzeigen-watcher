# Site check, 2026-12-23

The ads in the saved pages were later replaced with made-up ones (titles, texts, numbers, photo links, sellers). Markup, prices, places and times are unchanged. "Real" below refers to the original pages.

Four search pages, saved about 14:23 Berlin time with plain `httpx` from the home network. All came back as HTTP 200 with the results in the HTML, so no browser is needed. Four requests say nothing about blocking at a regular pace.

## Does a price range drop VB and free ads?

`kommode_plain` and `kommode_price` are the same search, newest first, without and with `preis:20:100`. The plain page has 25 normal ads (oldest 10:06) and 2 top ads.

| Ads on the plain page | Count | Also on the price page |
| --- | --- | --- |
| Normal, 20–100 € | 10 | 10 |
| Normal, number outside the range | 13 | 0 |
| Normal, "Zu verschenken" | 1 | 0 |
| Normal, price left empty | 1 | 0 |
| Top ad, "VB" without a number | 2 | 0 |

- **Free ads: dropped**, going by one ad. It falls inside the time span the price page covers.
- **Ads with an empty price: dropped**, also going by one ad.
- **VB without a number: probably dropped, not proven.** The only two were top ads, and the price page has no top ads at all, so they may be missing for that reason.
- None of the 50 cards on the two price-filtered pages lacks a number.

This supports the spec: keep the price out of the stored link and apply it in the watcher. The ad with the empty price said "ZU VERSCHENKEN" only in its title. The parser reports it as `unknown`, not `free`.

## Seen for real, or hand-made

| Case | Source |
| --- | --- |
| Fixed price, VB with number, free, empty price | Real |
| Price drop (old price struck through) | Real; old price placed first is hand-made |
| Top ads without a time, VB without a number on them | Real |
| Bumped old ad | Real |
| "Heute", "Gestern", shipping, "Direkt kaufen", PRO | Real |
| Empty search | Real; "similar ads" on it are hand-made |
| VB without a number on a normal ad, 1.234 €, date only, no picture | Hand-made |
| Wanted ad, blocked page, malformed cards | Hand-made |

Hand-made pages are `tests/fixtures/synthetic_*.html`.

## What the parser relies on

- Results: `#srchrslt-adtable article`, with `data-adid` and `data-href`. Page 1 can hold more than 25 cards, because top ads come on top.
- Title `h3 a`, card text `h3 + p`, price in the first `<p>` of the block after it that is not `line-through`.
- Place and time follow the `locationOutline` and `calendarOutline` icons. Distance is in the place row.
- **Top ads:** the page's embedded data (`astro-island` with `resultAds`) has a `topAd` flag per ad. It was true for exactly the two cards without a time. Either sign marks a top ad.
- Count: `#srp-breadcrumb-summary`. No results: `#saved-search-empty-result`.
- **Chips:** links labelled "Filter X entfernen" for place, seller type and offer type. Price and radius have none, so they are read from the form's hidden inputs and shown as "20–100 €" and "Umkreis 10 km".
- Photos: the card uses size `$_2`. The parser asks for `$_59`, which the same page lists as the extra-large version of each photo. Discord loads these: the first 15 cards on 2026-12-23 all had a photo and none fell back to text.

## Not confirmed

- The "Gesuch" badge. The filter list counted 6 wanted ads for this search, but none was on the page.
- What a block page or consent wall looks like. The parser looks for common wordings.
- How a card without a picture looks, and how category filters appear among the chips.
- **Android app:** the owner found no way to share a search link from the app (2026-12-23). Links from a browser are used instead, on the phone or a computer. Since V1.1 the bot can build a search from text and buttons.

## Rules of the site

`robots.txt` disallows generic bots on search URLs with a sort order, price, seller type or common radius, and the site's terms bar automated access. The owner knows this and accepted it for low-volume personal use.

## An ad's own page

Checked on 2026-12-30 with a handful of requests. `robots.txt` does not exclude `/s-anzeige/` pages.

| Needed | Where | Seen |
| --- | --- | --- |
| Title | `#viewad-title` | Yes |
| Description | `#viewad-description-text`, lines split by `<br>` | Yes, 640 characters where the results page cut at 100 |
| Condition, material and more | `#viewad-details .addetailslist--detail`: the name as text, the value in `.addetailslist--detail--value` | Yes: Art, Zustand, Marke, Farbe, Material |
| Position | `og:latitude`, `og:longitude` | Yes, on an ad that shows only its postcode, so expect a rough position |
| Deleted ad | The page stays, status 200, with "Gelöscht" in the title | Once, on a week-old ad; the exact markup was not saved |

- **All photos and the seller type** (`posterType`) are already in the results page's embedded data (`imageList`, `posterType`), so they need no ad page.
- **Not seen yet:** 404 or 410, a redirect to another page, a block page here. The code treats the first two as deleted.
- One request in between got a 280-byte "Error" page with an Akamai reference starting with 30. The status was not recorded. The searches kept working.
