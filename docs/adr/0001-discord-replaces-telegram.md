# Discord replaces Telegram

One Telegram chat mixed the ads of every search, at 150 to 250 ads a day. On 2026-12-30 we moved to a private Discord server, because it gives each search its own channel, forms with dropdowns, and replies only one person sees. Telegram was removed instead of kept beside it: every card, button and dialog would otherwise be built and tested twice.

## Considered options

- **Both messengers at once:** rejected for the double work above.
- **One forum post per ad:** good for discussing an ad, but each ad needs an extra tap, and Discord limits the number of open posts in a server.
- **One Discord channel for everything:** keeps the problem we wanted to solve.

## Consequences

- The bot reads no typed text, so it needs no permission to read messages. Everything happens through buttons and forms.
- An ad still gets one card in total. If two searches match it, it appears only in the channel of the search that found it first.
