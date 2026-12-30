# Kleinanzeigen Watcher

Watches saved searches on kleinanzeigen.de and shows matching ads to a small group of people, who rate them.

## Language

**Ad**:
One listing on kleinanzeigen.de.
_Avoid_: Listing, item, offer

**Search**:
A saved set of filters and rules that the watcher checks regularly. It is active, paused or archived.
_Avoid_: Query, alert, subscription

**Filter**:
A condition the site applies before the watcher sees an ad, such as category, place or colour.
_Avoid_: Rule

**Rule**:
A condition the watcher applies itself to an ad the site returned, such as the price limit or a block word.
_Avoid_: Filter

**Match**:
An ad that passed the rules of a search.
_Avoid_: Hit, result

**Card**:
The message that shows one match. An ad gets at most one card, even if several searches match it.
_Avoid_: Notification, post

**Ad page**:
The ad's own page on the site, with the full description, all photos and attributes.
_Avoid_: Product page, detail page

**Distance step**:
How far an ad is from the owner's home in one word: close, medium or far.
_Avoid_: Radius (that is a filter around a search's place)

**Search channel**:
The channel that holds the cards of exactly one search.
_Avoid_: Feed, topic

**Control panel**:
The one message that shows the watcher's state and all searches, and from which people operate it.
_Avoid_: Menu, dashboard

**Status page**:
What the watcher tells one person about its last 7 days: health, AI and searches.
_Avoid_: Dashboard, report

**Outage**:
A stretch without a successful check, long enough that several were missed. A pause is not an outage.
_Avoid_: Downtime, gap

**Trouble**:
What ends a streak: an outage, a block, a crash, or an ad that could not be delivered.
_Avoid_: Error (one failed check is an error, but no trouble)

**Streak**:
The time since the last trouble.
_Avoid_: Uptime

**Rating**:
A person's judgement of an ad: love, like, pass or never. It is shared: the latest one counts for everybody.
_Avoid_: Vote, reaction, score

**Taste score**:
The AI's judgement, from 0 to 10, of how well an ad fits the group's taste. People give ratings, the AI gives scores.
_Avoid_: Rating

**Taste description**:
The one text that tells the AI what the group likes and doesn't want.
_Avoid_: Prompt, profile

**Wishes**:
What the AI should know about one search only. They win over the taste description, but reject nothing.
_Avoid_: Rules, filters

**Bargain**:
An ad whose price is far below what such an item usually costs. Independent of the taste score.
