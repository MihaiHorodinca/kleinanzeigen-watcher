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

1. **Create the bot.** In Telegram, open a chat with `@BotFather`, send `/newbot`, and follow the steps. It gives you a token.
2. **Open a chat with your new bot and send it any message.** A bot cannot write to you first.
3. **Find your chat ID**, for example by sending a message to `@userinfobot`. It is a plain number.
4. **Copy `.env.example` to `.env`** and fill in both values. Keep this file private: whoever has the token controls the bot.
5. **Start:**

   ```powershell
   docker compose up -d --build
   ```

6. **Check:** send the bot `/test`. Then send it what you are looking for, like `kommode bis 50`.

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

The replaced database is kept in the volume as `watcher.before-restore`. Copy `.env` somewhere safe yourself, because backups do not include it.

## Windows: keeping it running

- Docker Desktop starts only after someone signs in. In its settings, turn on "Start Docker Desktop when you sign in".
- The watcher pauses while the PC sleeps and checks once when it wakes. To run around the clock on mains power: `powercfg /change standby-timeout-ac 0`.
- After a restart, the container comes back by itself once Docker runs.

## Troubleshooting

| Problem | What to do |
| --- | --- |
| Container keeps restarting | `docker compose logs --tail 20`. Usually `.env` is missing a value, or `settings.yaml` has a typo; the log names it. |
| Bot does not answer | Check the chat ID in `.env`; other chats are ignored without a reply. Make sure the watcher runs on only one machine. |
| Log says "Conflict: terminated by other getUpdates request" | A second copy is running somewhere. Stop it. |
| ⚠️ Blocked | Nothing. It waits and tries again. `/resume` tries at once. |
| ⚠️ Ads could not be read | The site changed. See "Development" in the README. |
| No matches | `/status` shows new and passed ads. If ads are new but none pass, loosen the rules in `/searches`. |
| Docker does not start | Restart Windows, then run `wsl --status`. |
