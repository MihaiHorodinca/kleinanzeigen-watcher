import json
import logging
from datetime import datetime, time, timedelta

import httpx
import pytest

from watcher import logs
from watcher.collector.collect import Blocked, fetch_page
from watcher.collector.fetch import FetchError, HttpFetcher, Pacer
from watcher.collector.preview import preview
from watcher.config import BERLIN, ConfigError, load_secrets, load_settings
from watcher.scheduler import Job, Scheduler

SITE = "https://www.kleinanzeigen.de"


def fetcher(handler):
    return HttpFetcher(Pacer(0, 0), transport=httpx.MockTransport(handler))


def redirect(to):
    return httpx.Response(302, headers={"location": to})


async def test_redirects_are_followed_only_within_the_site():
    asked = []

    def handler(req):
        asked.append(str(req.url))
        return {"/a": redirect("/b"), "/b": redirect("https://evil.example/x")}.get(req.url.path, httpx.Response(200))
    async with fetcher(handler) as f:
        with pytest.raises(FetchError):
            await f.get(SITE + "/a")
    assert asked == [SITE + "/a", SITE + "/b"]


async def test_fetcher_errors_and_redirect_loop():
    async with fetcher(lambda r: redirect("/a")) as f:
        with pytest.raises(FetchError, match="too many"):
            await f.get(SITE + "/a")

    def offline(req):
        raise httpx.ConnectError("no network")
    async with fetcher(offline) as f:
        with pytest.raises(FetchError, match="ConnectError"):
            await f.get(SITE + "/a")


@pytest.mark.parametrize("status,error", [(403, Blocked), (429, Blocked), (500, FetchError), (404, FetchError)])
async def test_status_codes(status, error):
    async with fetcher(lambda r: httpx.Response(status)) as f:
        with pytest.raises(error):
            await fetch_page(f, SITE + "/s-kommode/k0")


async def test_page_without_ads_or_empty_marker_is_a_block():
    async with fetcher(lambda r: httpx.Response(200, html="<html><body>Hallo</body></html>")) as f:
        with pytest.raises(Blocked):
            await fetch_page(f, SITE + "/s-kommode/k0")


async def test_pacer_spaces_requests():
    import time as t
    p = Pacer(0.05, 0.06)
    start = t.monotonic()
    for _ in range(3):
        async with p:
            pass
    assert t.monotonic() - start >= 0.09


def test_settings_reject_typos(tmp_path):
    p = tmp_path / "s.yaml"
    p.write_text("schedule:\n  intervall_minutes: 15\n")
    with pytest.raises(ConfigError, match="intervall_minutes"):
        load_settings(p)


def test_secrets_are_required_and_not_printed(monkeypatch, tmp_path):
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "")
    monkeypatch.setenv("DISCORD_SERVER_ID", "123456789012345678")
    with pytest.raises(ConfigError):
        load_secrets(tmp_path / "none")
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "abc.def.ghi")
    assert "abc" not in repr(load_secrets(tmp_path / "none"))
    assert load_secrets(tmp_path / "none").home is None
    monkeypatch.setenv("HOME_LOCATION", " 50.94, 6.96 ")
    secrets = load_secrets(tmp_path / "none")
    assert secrets.home == (50.94, 6.96) and "50.94" not in repr(secrets)
    monkeypatch.setenv("HOME_LOCATION", "Köln")
    with pytest.raises(ConfigError):
        load_secrets(tmp_path / "none")
    monkeypatch.setenv("HOME_LOCATION", "")
    assert secrets.deepseek_key is None
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-secret")
    secrets = load_secrets(tmp_path / "none")
    assert secrets.deepseek_key.get_secret_value() == "sk-secret" and "sk-secret" not in repr(secrets)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "my key")
    with pytest.raises(ConfigError):
        load_secrets(tmp_path / "none")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "")
    monkeypatch.setenv("DISCORD_SERVER_ID", "my server")
    with pytest.raises(ConfigError):
        load_secrets(tmp_path / "none")


def test_log_lines_are_json_without_the_token():
    f = logs.JsonFormatter("abc.def")
    try:
        raise RuntimeError("Bot abc.def")
    except RuntimeError:
        import sys
        r = logging.LogRecord("x", logging.ERROR, "f", 1, "url %s", ("abc.def",), sys.exc_info())
    r.pages = 2
    line = f.format(r)
    assert "abc.def" not in line and json.loads(line)["pages"] == 2 and "traceback" in json.loads(line)


def at(h, m=0, d=23):
    return datetime(2026, 12, d, h, m, tzinfo=BERLIN)


async def noop():
    pass


def test_missed_slots_are_skipped():
    j = Job("x", noop, every=timedelta(minutes=15))
    j.start(at(10))
    assert j.due == at(10)
    j.advance(at(10, 2))
    assert j.due == at(10, 15)
    j.advance(at(18, 7))  # the PC slept
    assert j.due == at(18, 15)


def test_daily_and_jitter():
    j = Job("x", noop, daily_at=time(3, 30))
    j.start(at(4))
    assert j.due == at(3, 30, d=24)
    k = Job("y", noop, every=timedelta(minutes=15), jitter=120)
    k.start(at(10))
    for _ in range(50):
        k.advance(k.due)
        assert abs((k.due - k.base).total_seconds()) <= 120


async def test_scheduler_survives_a_failing_job():
    now, ran = [at(10)], []

    async def sleep(s):
        now[0] += timedelta(seconds=s)

    async def job():
        ran.append(now[0])
        if len(ran) == 3:
            raise KeyboardInterrupt  # ends the endless loop
        raise ValueError
    with pytest.raises(KeyboardInterrupt):
        await Scheduler([Job("x", job, every=timedelta(minutes=15))], BERLIN, sleep, lambda: now[0]).run()
    assert ran == [at(10), at(10, 15), at(10, 30)]
