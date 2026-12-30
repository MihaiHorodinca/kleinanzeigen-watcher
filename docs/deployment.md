# Deployment

The watcher runs as one Docker container. The same files work on Windows and Linux.

## What gets installed on Windows

| What | How | Needed for |
| --- | --- | --- |
| WSL 2, without a Linux distribution | `wsl --install --no-distribution` as administrator, then restart | Docker Desktop |
| Docker Desktop 4.103.0 | `winget install --id Docker.DockerDesktop -e --source winget` | Running the watcher |
| Python 3.12 and `.venv` in the project folder | See "Development" in the README | Development and tests only |

This was done on the first PC on 2026-12-23. Virtualization must be enabled in the BIOS; Task Manager → Performance → CPU shows it. On first start, Docker Desktop asks you to accept its terms. You do not need a Docker account.

For Linux, see [move-to-linux.md](move-to-linux.md).

## First start

1. **Create a server** in Discord: **+** in the server list → **Create My Own** → **For me and my friends**.
2. **Create the bot** at <https://discord.com/developers/applications>: **New Application**, then under **Bot** press **Reset Token** and copy the token. On the same page, turn **Public Bot** off, so nobody else can add it. (If Discord refuses, first set **Installation → Install Link** to **None**.) None of the "Privileged Gateway Intents" are needed.
3. **Invite it.** Copy the **Application ID** from **General Information** into this address and open it:

   ```
   https://discord.com/oauth2/authorize?client_id=APPLICATION_ID&scope=bot&permissions=2251799813803024
   ```

   That is: view channels, send messages, embed links, attach files, read message history, manage channels, pin messages.
4. **Copy `.env.example` to `.env`** and fill in the token and the server ID. For the ID, turn on **Settings → Advanced → Developer Mode**, then right-click the server → **Copy Server ID**. For close, medium and far on the cards, also set `HOME_LOCATION`; the file says how. A DeepSeek key turns on the AI reviewer (README). Keep this file private: whoever has the token controls the bot.
5. **Start:**

   ```powershell
   docker compose up -d --build
   ```

6. **Check:** the bot creates `#control` with its panel. Press **New search**.

Everyone you invite to the server can change searches and pause the watcher.

## Everyday commands

Run these in the project folder. They are the same on Linux.

| Task | Command |
| --- | --- |
| Is it running? | `docker compose ps` |
| Follow the log | `docker compose logs -f --tail 50` |
| Stop | `docker compose stop` |
| Start | `docker compose start` |
| Apply a change to `config/settings.yaml` | `docker compose restart` |
| Apply a change to `.env` | `docker compose up -d --force-recreate` |
| Update after a code change | `docker compose up -d --build` |
| List searches | `docker compose run --rm watcher search list` |

Database changes in a new version are applied on start. After getting a new version, always use the update command, not `restart`: the settings file is read from this folder at once, and the old program stops at settings it does not know.

**`docker compose down -v` deletes the database.** Without `-v`, `down` is safe.

## Where things are

| What | Where |
| --- | --- |
| Database | Docker volume `kleinanzeigen-watcher_data` |
| Log files, 14 days | Docker volume `kleinanzeigen-watcher_logs` |
| Backups, the last 7 | `backups/` in the project folder |
| Settings | `config/settings.yaml` |
| Secrets | `.env` |

## Backup and restore

A backup is written every night at 03:30, or at the next start if the last one is over a day old. To make one now:

```powershell
docker compose run --rm watcher backup
```

To restore one, stop the service first:

```powershell
docker compose down
docker compose run --rm watcher restore /backups/watcher-2026-12-23.db --force
docker compose up -d
```

The replaced database is kept in the volume as `watcher.before-restore`. Backups do not include `.env`. The owner's is kept encrypted in a private repository (see `CLAUDE.md`); otherwise, copy it somewhere safe yourself.

## Windows: keeping it running

- Docker Desktop starts only after someone signs in. In its settings, turn on "Start Docker Desktop when you sign in".
- The watcher pauses while the PC sleeps and checks once when it wakes. To run around the clock on mains power: `powercfg /change standby-timeout-ac 0`.
- After a restart, the container comes back by itself once Docker runs.

## Troubleshooting

| Problem | What to do |
| --- | --- |
| Container keeps restarting | `docker compose logs --tail 20`. Usually `.env` is missing a value or the token is wrong, or `settings.yaml` has a typo; the log names it. |
| Bot is offline or does nothing | `docker compose logs --tail 20`. "not in the server" means the invitation or `DISCORD_SERVER_ID` is wrong. "Missing Permissions" means a permission is missing: invite it again with the address above. Ads wait until it works. |
| A button says "This interaction failed" | On a private message: it expired, start again. On a card or the panel: the watcher is not running, or runs twice. |
| ⚠️ Blocked | Nothing. It waits and tries again. **Pause** and then **Resume** tries at once. |
| ⚠️ Ads could not be read | The site changed. See "Development" in the README. |
| No matches | The control panel shows new and passed ads. If ads are new but none pass, open the search and loosen its rules. |
| Docker does not start | Restart Windows, then run `wsl --status`. |
