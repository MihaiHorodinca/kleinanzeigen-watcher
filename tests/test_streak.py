"""The streak without trouble, and the Status page."""
from datetime import UTC, datetime, timedelta

import pytest

from tests.helpers import ad, add
from watcher import streak
from watcher.models import MatchStatus, Score
from watcher.notify.base import SendError
from watcher.pipeline import Watcher
from watcher.storage import repo
from watcher.streak import Streak, span

T = datetime(2026, 12, 1, 12, tzinfo=UTC)
WAIT, MIN, DAY = timedelta(minutes=45), timedelta(minutes=1), timedelta(days=1)


def check(s: Streak, at: datetime) -> bool:
    return s.good(at, at + MIN, WAIT)


# ---------------------------------------------------------------- the rules

def test_one_or_two_missed_checks_do_not_end_it():
    s = Streak()
    assert not check(s, T) and not check(s, T + 45 * MIN)
    assert s.since == T + MIN and s.record == 0


def test_an_outage_ends_it_when_the_last_check_was():
    s = Streak()
    check(s, T)
    check(s, T + 31 * MIN)
    assert check(s, T + 2 * DAY)
    assert s.record == 31 * 60 and s.since == T + 2 * DAY + MIN


def test_trouble_restarts_it_and_keeps_the_best_record():
    s = Streak(since=T, last_good=T + 3 * DAY)
    s.trouble(T + 3 * DAY, WAIT)
    s.trouble(T + 3 * DAY + MIN, WAIT)  # still in trouble
    assert s.since is None and s.record == 3 * 86400
    check(s, T + 3 * DAY + 15 * MIN)
    s.trouble(T + 3 * DAY + 30 * MIN, WAIT)
    assert s.record == 3 * 86400


def test_a_pause_stops_the_clock():
    s = Streak(since=T, last_good=T + DAY)
    s.pause(T + DAY)
    s.pause(T + 2 * DAY)  # pressed again
    assert s.seconds(T + 9 * DAY, WAIT) == 86400 and "1 day without trouble" in s.line(T + 9 * DAY, WAIT)
    s.resume(T + 9 * DAY)
    s.resume(T + 10 * DAY)
    assert not check(s, T + 9 * DAY + MIN) and s.seconds(T + 9 * DAY + MIN, WAIT) == 86400 + 60


def test_milestones_and_records_are_announced_once():
    s, said = Streak(since=T, record=8 * 86400.0), {}
    for d in range(120):
        s.last_good = T + d * DAY
        if text := s.cheer(s.last_good, WAIT):
            said[d] = text
    assert said == {7: "🎉 7 days without trouble!", 9: "🏆 New record: 9 days without trouble!",
                    30: "🎉 30 days without trouble!", 100: "🎉 100 days without trouble!"}
    assert Streak(since=T, last_good=T + DAY, record=3600.0).cheer(T + DAY, WAIT) is None  # beating an hour is no news


def test_line():
    s = Streak()
    assert s.line(T, WAIT) == ""
    s = Streak(since=T, last_good=T + 2 * DAY, record=5 * 86400.0)
    assert s.line(T + 2 * DAY, WAIT) == "🏆 2 days without trouble · record: 5 days"
    assert s.line(T + 3 * DAY, WAIT).startswith("🔧 No successful check since <t:")
    s.trouble(T + 2 * DAY, WAIT)
    assert s.line(T + 2 * DAY, WAIT).startswith("🔧")


@pytest.mark.parametrize("seconds, text", [(0, "less than an hour"), (3600, "1 hour"), (86399, "23 hours"), (86400, "1 day"), (2.5 * 86400, "2 days")])
def test_span(seconds, text):
    assert span(seconds) == text


# ---------------------------------------------------------------- in the service

async def history(db, *runs):
    """(minutes ago, outcome, error) of finished runs; each takes a minute."""
    now = repo.now_utc()
    async with db.tx() as conn:
        for ago, outcome, error in runs:
            t = now - timedelta(minutes=ago)
            await conn.execute("INSERT INTO runs (started_at,finished_at,outcome,error) VALUES (?,?,?,?)",
                               (repo.ts(t), repo.ts(t + MIN), outcome, error))


async def state(db) -> Streak:
    return await streak.load(db, WAIT)


async def days(db) -> int:
    return round((await state(db)).seconds(repo.now_utc(), WAIT) / 86400)


async def test_it_starts_from_the_stored_runs(db):
    day = 1440
    await history(db, (5 * day, "ok", None), (3 * day, "blocked", "x"), (3 * day - 15, "ok", None),
                  *((m, "error" if m == day else "ok", None) for m in range(3 * day - 30, 0, -15)))
    s = await state(db)
    assert round(s.seconds(repo.now_utc(), WAIT) / 86400) == 3 and s.record == 0  # not the two days of silence


@pytest.fixture
async def running(db, site, watcher):
    """Two days of good checks, the last one 15 minutes ago."""
    await add(db)
    site.pages["kommode"] = [[ad(1)]]
    await history(db, *((m, "ok", None) for m in range(2880, 0, -15)))
    await watcher.run()
    assert await days(db) == 2
    return watcher


async def test_an_error_does_not_end_it_but_a_block_does(db, site, running):
    site.status = 503
    assert (await running.run()).outcome == "error" and await days(db) == 2
    site.status = 403
    await running.run()
    s = await state(db)
    assert s.since is None and s.record == pytest.approx(2 * 86400, abs=2000)


async def test_a_block_on_an_ad_page_ends_it(db, site, running):
    site.pages["kommode"], site.ad_pages["2"] = [[ad(2, minutes_ago=-1)]], 403
    await running.run()
    assert (await state(db)).since is None


async def test_a_crash_ends_it(db, running, monkeypatch):
    async def boom():
        raise RuntimeError
    await running.guarded("Maintenance", boom)
    assert (await state(db)).since is None


async def test_an_undeliverable_ad_ends_it_but_no_connection_does_not(db, site, notifier, running, monkeypatch):
    monkeypatch.setattr("watcher.pipeline.RESEND_SECONDS", (1000,))
    site.pages["kommode"] = [[ad(2, minutes_ago=-1)]]
    notifier.fail = SendError("offline", counts=False)
    await running.run()
    assert await days(db) == 2
    notifier.fail = SendError("rejected", counts=True)
    for _ in range(3):
        assert await days(db) == 2
        await running.run()
    assert await days(db) == 0


async def test_pause_and_resume(db, running):
    await running.set_paused(True)
    assert (await state(db)).paused_at
    await running.set_paused(False)
    await running.run()
    assert await days(db) == 2 and (await state(db)).paused_at is None


@pytest.mark.parametrize("rows, words", [
    ([], "offline for 72 hours"),
    ([(4310, "error", "x")], "offline for 72 hours"),  # the last check before the laptop slept
    ([(m, "error", "x") for m in range(4305, 0, -15)], "No check succeeded for 72 hours"),
    ([(4305, "blocked", "x")] + [(m, "skipped", "backoff") for m in range(4290, 0, -15)], None)])
async def test_after_an_outage_it_says_what_happened(db, site, notifier, watcher, rows, words):
    await add(db)
    site.pages["kommode"] = [[ad(1)]]
    await history(db, (4322, "ok", None))
    await repo.kv_set(db, streak=None)
    await streak._change(db, WAIT, lambda s: None)  # as it was before the outage
    await history(db, *rows)
    await watcher.run()
    await watcher.run()
    said = [t for t in notifier.texts if "hours" in t]
    assert len(said) == bool(words) and all(words in t for t in said)
    assert await days(db) == 0


async def test_a_milestone_is_sent_silently_once(db, site, notifier, running):
    await streak._change(db, WAIT, lambda s: setattr(s, "since", repo.now_utc() - 7 * DAY))
    await running.run()
    assert notifier.texts[-1] == "🎉 7 days without trouble!" and notifier.silent
    await running.run()
    assert sum("🎉" in t for t in notifier.texts) == 1


# ---------------------------------------------------------------- the Status page

async def sent(db, s, n, score=None, rating=None, days_ago=1):
    now = repo.now_utc()
    async with db.tx() as conn:
        await repo.upsert_ad(conn, ad(n), now)
        await repo.insert_match(conn, str(n), s, MatchStatus.NOTIFIED, now)
        await conn.execute("INSERT INTO notifications (ad_id,search_id,kind,state,created_at,sent_at) VALUES (?,?,'match','sent',?,?)",
                           (str(n), s.id, repo.ts(now), repo.ts(now - days_ago * DAY)))
    if score is not None:
        await repo.save_score(db, str(n), s.id, Score(score, "x"), "m", 1, 1)
        async with db.tx() as conn:
            await conn.execute("UPDATE scores SET created_at=? WHERE ad_id=?", (repo.ts(now - days_ago * DAY - MIN), str(n)))
    if rating:
        await repo.add_feedback(db, str(n), "never", 1)  # replaced by the next one
        await repo.add_feedback(db, str(n), rating, 1)


async def test_status_page(phone, bot, db):
    a, b, _ = await add(db), await add(db, "lampe"), await add(db, "leer")
    await repo.set_state(db, b.id, "paused")
    await repo.kv_set(db, taste="x", last_backup=repo.ts(repo.now_utc()))
    await repo.add_spending(db, streak_month(), 1.234)
    await history(db, *((m, "ok", None) for m in range(60, 0, -15)), (3, "error", "x"), (2, "skipped", "paused"))
    ratings = ["love", "like", "like", "pass", "never"] * 2
    for n, (score, rating) in enumerate(zip([9, 4, 3, 3, 5] * 2, ratings)):
        await sent(db, a, n, score, rating)
    await sent(db, a, 20)            # no score although there were some already
    await sent(db, a, 21, days_ago=3)  # from before the first score
    await sent(db, b, 30, 7)
    await sent(db, b, 31, None, "never", days_ago=8)  # too old
    await phone.panel("Status")
    text = phone.text
    assert "5 checks · 0 blocks · 1 errors" in text and "last backup <t:" in text
    assert "$1.23 of $20 this month · 11 ads scored · 1 without a score" in text
    assert "Agrees with you on 60% of 10 rated ads" in text
    assert "**Kommode** · 12 ads · average 4.8\n😍 2 · 🙂 4 · 😐 2 · 🚫 2" in text
    assert "**Lampe** · 1 ads · average 7.0\n😍 0 · 🙂 0 · 😐 0 · 🚫 0" in text and "**Leer** · 0 ads\n" in text


def streak_month() -> str:
    from watcher.scorer import month
    return month()


async def test_status_page_of_a_new_or_a_huge_installation(phone, bot, db):
    await phone.panel("Status")
    assert "none yet" in phone.text and "off, there is no taste description" in phone.text and phone.text.endswith("None yet")
    assert "after 10 rated ads with a score, now 0" in phone.text
    for n in range(40):
        await add(db, f"search {n} " + "x" * 20)
    await phone.panel("Status")
    assert len(phone.text) <= 2000 and phone.text.endswith("more")


async def test_the_streak_is_on_the_panel(phone, bot, server, db):
    await history(db, *((m, "ok", None) for m in range(2880, 0, -15)))
    await bot.refresh()
    assert "🏆 1 day without trouble · record: 1 day" in server.panel.text or "🏆 2 days" in server.panel.text


async def test_the_service_records_nothing_when_run_from_the_command_line(db, site):
    await add(db)
    site.pages["kommode"] = [[ad(1)]]
    from tests.helpers import SETTINGS
    assert (await Watcher(db, SETTINGS, None, lambda: site).run()).outcome == "ok"
    assert (await state(db)).last_good
