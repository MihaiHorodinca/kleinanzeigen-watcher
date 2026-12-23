# Moving to the Linux machine

About 15 minutes. Searches, history and ratings all come along.

**Never run both machines at once.** Two copies compete for the same Telegram bot, and both stop working properly.

## 1. On Windows: stop and pack

In PowerShell, in the project folder:

```powershell
docker compose run --rm watcher backup
docker compose down
```

`backups\` now holds `watcher-<today>.db`. Do not add `-v` to `down`: that deletes the database.

Copy the whole project folder to the Linux machine, for example with a USB stick. You can leave out `.venv`. Make sure these two came along, since Git does not include them:

- `.env`
- `backups/watcher-<today>.db`

## 2. On Linux: install Docker

Follow the official steps for your system: <https://docs.docker.com/engine/install/>. Then:

```bash
sudo systemctl enable --now docker
sudo usermod -aG docker $USER   # then log out and in again
docker compose version          # must print a version
```

## 3. Restore and start

In the project folder:

```bash
chmod 600 .env
mkdir -p backups && sudo chown -R 10001 backups   # the container's user
docker compose build
docker compose run --rm watcher restore /backups/watcher-<today>.db
docker compose up -d
```

## 4. Check

```bash
docker compose ps               # "Up"
docker compose run --rm watcher search list
docker compose logs --tail 20
```

In Telegram, `/status` answers and `/searches` shows everything. Ads you already received are not sent again.

## 5. Keep the laptop awake

```bash
sudo systemctl mask sleep.target suspend.target hibernate.target
```

In `/etc/systemd/logind.conf` set `HandleLidSwitch=ignore`, then restart the machine. Docker and the watcher start on their own, without anyone signing in. If the BIOS can switch the laptop on after a power cut, enable it.

## 6. Clean up Windows

Once Linux has run for a few days, delete the old copy on Windows. This removes its database for good:

```powershell
docker compose down -v
```
