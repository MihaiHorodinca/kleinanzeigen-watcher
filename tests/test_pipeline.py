import asyncio
from dataclasses import replace
from datetime import timedelta

import pytest

from tests.helpers import SETTINGS, ad, ad_html, add, statuses
from watcher.collector.collect import is_old
from watcher.collector.fetch import FetchError
from watcher.config import BERLIN
from watcher.models import PriceType, SearchState
from watcher.notify.base import SendError
from watcher.pipeline import resend_wait
from watcher.storage import repo


def page(start, count=25, **kw):
    """Newest first: higher ids are newer."""
    return [ad(start - i, minutes_ago=60 + i, **kw) for i in range(count)]


async def first_run(watcher, site, notifier, key="kommode"):
    site.pages[key] = [page(1000)]
    await watcher.run()
    notifier.cards.clear()
    notifier.texts.clear()
    site.requests.clear()


async def test_first_run_takes_exactly_the_starter_batch(db, site, watcher, notifier):
    await add(db)
    site.pages["kommode"] = [page(1000), page(900)]
    s = await watcher.run()
    st = await statuses(db)
    assert len(site.requests) == 1 and s.new_ads == 10 and s.notified == 10
    assert notifier.cards == [str(1000 - i) for i in range(10)]  # newest first
    assert "10 of 10" in notifier.texts[0]
    assert [v for v in st.values()].count("seen_baseline") == 15


async def test_first_run_reads_more_pages_for_a_bigger_batch(db, site, watcher):
    await add(db, initial_lookback=50)
    site.pages["kommode"] = [[ad(5000, is_top=True)] + page(1000), page(900), page(800)]
    assert (await watcher.run()).new_ads == 50
    assert len(site.requests) == 2


async def test_second_run_is_idempotent(db, site, watcher, notifier):
    await add(db)
    await first_run(watcher, site, notifier)
    before = await db.all("SELECT * FROM ad_matches")
    s = await watcher.run()
    assert (s.new_ads, s.notified, notifier.cards) == (0, 0, [])
    assert [tuple(r) for r in before] == [tuple(r) for r in await db.all("SELECT * FROM ad_matches")]


async def test_bumped_old_ad_does_not_hide_newer_ones_and_top_ads_never_count(db, site, watcher, notifier):
    await add(db)
    await first_run(watcher, site, notifier)
    top = ad(9999, posted_at=None)
    bumped = ad(995, minutes_ago=0)  # already known, back at the top
    site.pages["kommode"] = [[top, bumped, ad(1001, minutes_ago=0)] + page(1000, 22)]
    s = await watcher.run()
    assert notifier.cards == ["1001"] and s.top_skipped == 1
    assert "9999" not in await statuses(db)


async def test_old_ads_sliding_up_from_page_two_are_not_new(db, site, watcher, notifier):
    await add(db)
    await first_run(watcher, site, notifier)
    site.pages["kommode"] = [page(990, 15) + [ad(500 - i, minutes_ago=3000) for i in range(10)]]
    await watcher.run()
    assert notifier.cards == [] and (await statuses(db))["500"] == "seen_baseline"


async def test_catches_up_over_pages_after_downtime(db, site, watcher, notifier, caplog):
    await add(db)
    await first_run(watcher, site, notifier)
    fresh = [[ad(2000 - 25 * p - i, minutes_ago=0) for i in range(25)] for p in range(4)]
    site.pages["kommode"] = fresh
    s = await watcher.run()
    assert s.new_ads == 75 and len(site.requests) == 3
    assert any(r.message == "catch_up_limit" for r in caplog.records)


async def test_every_match_gets_its_own_card(db, site, watcher, notifier):
    await add(db)
    await first_run(watcher, site, notifier)
    # Posted slightly ahead: just after a full minute, ads a few seconds old would predate the baseline.
    site.pages["kommode"] = [[ad(1100 - i, minutes_ago=(i - 9) / 60) for i in range(9)] + page(1000, 16)]
    s = await watcher.run()
    assert notifier.cards == [str(n) for n in range(1092, 1101)]  # the newest ends up lowest
    assert notifier.texts == [] and s.notified == 9
    assert await repo.queued(db) == []


async def test_vb_and_free_pass_a_price_limit(db, site, watcher, notifier):
    await add(db, min_price_eur=20, max_price_eur=60)
    site.pages["kommode"] = [[ad(5, price_type=PriceType.VB, price_eur=None), ad(4, price_type=PriceType.FREE, price_eur=None),
                              ad(3, price_eur=61), ad(2, price_eur=60)]]
    await watcher.run()
    assert notifier.cards == ["5", "4", "2"]
    row = await db.one("SELECT * FROM ad_matches WHERE ad_id='3'")
    assert (row["status"], row["reject_rule"], row["search_version"]) == ("rejected_rule", "price", 1)


async def test_overlapping_searches_each_judge_but_send_once(db, site, watcher, notifier):
    await add(db, "lampen", max_price_eur=10)
    await add(db, "vintage")
    await add(db, "retro")
    for k in ("lampen", "vintage", "retro"):
        site.pages[k] = [[ad(1)]]
    await watcher.run()
    assert notifier.cards == ["1"]
    assert [(await statuses(db, i))["1"] for i in (1, 2, 3)] == ["rejected_rule", "notified", "duplicate"]


@pytest.mark.parametrize("how", ["replace_link", "restore"])
async def test_new_link_or_restore_sends_only_newer_ads(db, site, watcher, notifier, how):
    s = await add(db)
    await first_run(watcher, site, notifier)
    if how == "restore":
        await repo.set_state(db, s.id, SearchState.ARCHIVED)
        s = await repo.restore_search(db, s.id)
    else:
        s = await repo.update_criteria(db, s.id, how, rebaseline=True, link=s.link + "+x:y")
    assert s.version == 2 and s.first_run_done and s.state == "active"
    site.pages["kommode"] = [[ad(7001, minutes_ago=-1)] + [ad(7000 - i, minutes_ago=5 + i) for i in range(24)], page(6000)]
    await watcher.run()
    assert notifier.cards == ["7001"] and len(site.requests) == 1
    assert len(await db.all("SELECT * FROM search_versions")) == 2


async def test_link_replaced_during_the_run_drops_the_result(db, site, watcher, notifier):
    s = await add(db)
    site.pages["kommode"] = [page(1000)]

    async def replace_link(_):
        await repo.update_criteria(db, s.id, "replace_link", link="other")
    site.hook = replace_link
    await watcher.run()
    assert await statuses(db) == {} and not (await repo.get_search(db, s.id)).first_run_done


async def test_search_added_during_a_run_is_included(db, site, watcher, notifier):
    await add(db)
    site.pages |= {"kommode": [[ad(1)]], "lampe": [[ad(2)]]}

    async def add_other(_):
        site.hook = None
        await add(db, "lampe")
    site.hook = add_other
    await watcher.run()
    assert notifier.cards == ["1", "2"]


async def test_outage_keeps_messages_queued_for_as_long_as_it_lasts(db, site, watcher, notifier):
    await add(db)
    site.pages["kommode"] = [[ad(1)]]
    notifier.fail = SendError("offline", counts=False)
    for _ in range(5):
        await watcher.run()
    assert notifier.attempts == 5  # gives up for the run after the first failure
    assert (await statuses(db))["1"] == "notify_queued"
    notifier.fail = None
    await watcher.run()
    assert notifier.cards == ["1"] and (await statuses(db))["1"] == "notified"


async def test_rejected_message_fails_after_three_attempts(db, site, watcher, notifier):
    await add(db)
    site.pages["kommode"] = [[ad(1)]]
    notifier.fail = SendError("bad", counts=True)
    for _ in range(4):
        await watcher.run()
    assert notifier.attempts == 6  # header and card, three times each
    assert (await statuses(db))["1"] == "notify_failed"


async def test_blocks_back_off_and_alert_once(db, site, watcher, notifier):
    await add(db)
    site.pages["kommode"] = [[ad(1)]]
    site.status = 403
    minutes = []
    for _ in range(4):
        assert (await watcher.run()).outcome == "blocked"
        until = repo.parse_ts(await repo.kv_get(db, "backoff_until"))
        minutes.append(round((until - repo.now_utc()).total_seconds() / 60))
        assert (await watcher.run()).outcome == "skipped"
        await repo.kv_set(db, backoff_until=repo.ts(repo.now_utc()))
    assert minutes == [30, 60, 120, 120] and len(site.requests) == 4
    assert len(notifier.texts) == 1 and "blocked the watcher (HTTP 403)" in notifier.texts[0]  # at the first block
    site.status = 200
    assert (await watcher.run()).outcome == "ok"
    assert await repo.kv_get(db, "block_streak") is None


async def test_network_error_is_not_a_block_and_stops_early(db, site, watcher):
    for k in ("a", "b", "c"):
        await add(db, k)
    site.error = FetchError("offline")
    s = await watcher.run()
    assert s.outcome == "error" and len(site.requests) == 2
    assert await repo.kv_get(db, "backoff_until") is None


async def test_crash_in_one_search_alerts_and_spares_the_others(db, site, watcher, notifier):
    await add(db, "a")
    await add(db, "b")
    site.pages["b"] = [[ad(1)]]  # "a" is missing, so parsing it raises
    s = await watcher.run()
    assert s.outcome == "error" and notifier.cards == ["1"]
    assert any("⚠️" in t for t in notifier.texts)


async def test_parser_drift_and_zero_card_alerts(db, site, watcher, notifier):
    await add(db)
    await first_run(watcher, site, notifier)
    site.parse_errors = 10
    await watcher.run()
    assert "10 of 35" in notifier.texts.pop()
    site.parse_errors = 0
    await db.conn.execute("DELETE FROM notifications WHERE kind='alert'")
    site.pages["kommode"] = [[]]
    for _ in range(5):
        await watcher.run()
    assert len(notifier.texts) == 1 and "3 runs" in notifier.texts[0]


async def test_quiet_alert_needs_active_searches_and_unpaused_time(db, site, watcher, notifier):
    s = await add(db)
    await first_run(watcher, site, notifier)
    old = repo.ts(repo.now_utc() - timedelta(hours=13))
    await db.conn.execute("UPDATE ad_matches SET created_at=?", (old,))
    await db.conn.execute("UPDATE searches SET created_at=?", (old,))
    await repo.set_state(db, s.id, SearchState.PAUSED)
    await watcher.run()
    await repo.set_state(db, s.id, SearchState.ACTIVE)
    await watcher.set_paused(False)
    await watcher.run()
    assert notifier.texts == []
    await repo.kv_set(db, resumed_at=old)
    await watcher.run()
    assert "12 hours" in notifier.texts[0]


async def test_pause_stops_collecting_and_sending(db, site, watcher, notifier):
    await add(db)
    site.pages["kommode"] = [[ad(1)]]
    await watcher.set_paused(True)
    assert (await watcher.run()).outcome == "skipped"
    assert site.requests == [] and notifier.attempts == 0
    await watcher.set_paused(False)
    assert (await watcher.run()).outcome == "ok"
    assert notifier.refreshed == 1


async def test_only_one_run_at_a_time(db, site, watcher):
    await add(db)
    site.pages["kommode"] = [[ad(1)]]
    gate = asyncio.Event()

    async def wait(_):
        await gate.wait()
    site.hook = wait
    assert await watcher.run_now()
    while not site.requests:
        await asyncio.sleep(0)
    assert not await watcher.run_now() and await watcher.run() is None
    gate.set()


async def test_run_timeout_is_recorded(db, site, watcher):
    await add(db)
    c = SETTINGS.collector.model_copy(update={"run_timeout_seconds": 0.01})
    watcher.settings = SETTINGS.model_copy(update={"collector": c})

    async def hang(_):
        await asyncio.sleep(5)
    site.hook = hang
    s = await watcher.run()
    assert (s.outcome, s.error) == ("error", "run timed out")
    assert (await repo.last_run(db))["outcome"] == "error"


async def test_dry_run_changes_nothing(db, site, watcher, notifier):
    await add(db)
    site.pages["kommode"] = [page(1000)]
    [(_, ads, s)] = await watcher.dry_run()
    assert len(ads) == 10 and s.new_ads == 10 and notifier.attempts == 0
    for table in ("ads", "ad_matches", "notifications", "runs"):
        assert await db.scalar(f"SELECT COUNT(*) FROM {table}") == 0
    assert not (await repo.get_search(db, 1)).first_run_done


def test_date_only_ads_on_the_cutoff_day_count_as_new():
    cutoff = repo.now_utc().astimezone(BERLIN).replace(hour=14)
    midnight = cutoff.replace(hour=0, minute=0, second=0, microsecond=0)
    a = replace(ad(1), posted_at=midnight, posted_date_only=True)
    assert not is_old(a, cutoff)
    assert is_old(replace(a, posted_at=midnight - timedelta(days=1)), cutoff)


# ---------------------------------------------------------------- resending after an outage

async def until(condition):
    async with asyncio.timeout(5):
        while not condition():
            await asyncio.sleep(0.005)


@pytest.fixture
def fast_resend(monkeypatch):
    monkeypatch.setattr("watcher.pipeline.RESEND_SECONDS", (0.01, 0.03))


async def test_a_cut_connection_is_retried_without_a_new_run(db, site, watcher, notifier, fast_resend):
    await add(db)
    site.pages["kommode"] = [[ad(2), ad(1)]]
    send_card = notifier.send_card

    async def cut_after_first(search_id, a):
        msg = await send_card(search_id, a)
        notifier.fail = SendError("offline", counts=False)
        return msg
    notifier.send_card = cut_after_first
    assert (await watcher.run()).notified == 1
    requests = len(site.requests)
    await until(lambda: notifier.attempts >= 6)  # header, card, then only failures
    assert notifier.cards == ["2"] and (await statuses(db))["1"] == "notify_queued"
    assert await db.scalar("SELECT MAX(attempts) FROM notifications") == 0

    notifier.send_card, notifier.fail = send_card, None
    await until(lambda: watcher._resender.done())
    assert notifier.cards == ["2", "1"] and len(notifier.texts) == 1
    assert (await statuses(db))["1"] == "notified" and await repo.queued(db) == []
    assert len(site.requests) == requests and await db.scalar("SELECT COUNT(*) FROM runs") == 1
    attempts = notifier.attempts
    await asyncio.sleep(0.1)
    assert notifier.attempts == attempts


async def test_resend_stops_during_a_pause_and_resume_sends(db, site, watcher, notifier, fast_resend):
    await add(db)
    site.pages["kommode"] = [[ad(1)]]
    notifier.fail = SendError("offline", counts=False)
    await watcher.run()
    await watcher.set_paused(True)
    notifier.fail = None
    await until(lambda: watcher._resender.done())
    assert notifier.cards == [] and len(await repo.queued(db)) == 2
    await watcher.set_paused(False)
    await watcher.run()
    assert notifier.cards == ["1"]


async def test_resend_does_not_use_up_a_rejected_messages_attempts(db, site, watcher, notifier, fast_resend):
    await add(db)
    site.pages["kommode"] = [[ad(1)]]
    notifier.fail = SendError("bad", counts=True)
    await watcher.run()
    assert watcher._resender is None  # a rejection is no outage
    async with db.tx() as conn:
        await repo.queue_header(conn, "later", 1, None, repo.now_utc())
    await watcher.send_queued(resend=True)
    assert [r["attempts"] for r in await db.all("SELECT attempts FROM notifications ORDER BY id")] == [1, 1, 1]


async def test_a_run_that_gets_through_resets_the_waiting_time(db, site, watcher, notifier):
    await add(db)
    site.pages["kommode"] = [[ad(1)]]
    notifier.fail = SendError("offline", counts=False)
    for _ in range(3):
        await watcher.run()
    assert (watcher._resend_at - repo.now_utc()).total_seconds() > 100
    notifier.fail = None
    await watcher.run()
    assert (watcher._outages, watcher._resend_at) == (0, None) and notifier.cards == ["1"]


def test_resend_waiting_times():
    for failures, seconds in enumerate((30, 60, 120, 300, 600, 600, 600)):
        assert seconds * 0.9 <= resend_wait(failures) <= seconds * 1.1


# ---------------------------------------------------------------- the ads' own pages

async def test_every_match_is_completed_from_its_page_once(db, site, watcher, notifier):
    await add(db, max_price_eur=60)
    site.pages["kommode"] = [[ad(3), ad(2, price_eur=99), ad(1)]]
    site.ad_pages["3"] = ad_html("Kommode 3", "Aus Eiche.<br>80 x 40 x 90 cm", {"Zustand": "Gut", "Material": "Holz"}, (50.9, 7.0))
    s = await watcher.run()
    assert site.ad_requests == ["3", "1"] and s.pages_fetched == 3  # not the rejected one
    full = notifier.ads[0]
    assert (full.description, full.position) == ("Aus Eiche. 80 x 40 x 90 cm", (50.9, 7.0))
    assert full.attributes == {"Zustand": "Gut", "Material": "Holz"}
    assert await repo.card(db, "3") == full  # a tap on 👍 draws the same card again
    await watcher.run()
    assert len(site.ad_requests) == 2


async def test_a_deleted_ad_gets_no_card(db, site, watcher, notifier):
    await add(db)
    site.pages["kommode"] = [[ad(3), ad(2), ad(1)]]
    site.ad_pages |= {"3": 404, "2": ad_html("Gelöscht Kommode 2")}
    s = await watcher.run()
    assert notifier.cards == ["1"] and s.notified == 1 and await repo.queued(db) == []
    assert await statuses(db) == {"3": "gone", "2": "gone", "1": "notified"}


async def test_a_page_that_fails_costs_only_the_details(db, site, watcher, notifier):
    await add(db)
    site.pages["kommode"] = [[ad(n) for n in range(6, 0, -1)]]
    site.ad_pages |= {"6": 503, "5": "<html>etwas anderes</html>", "4": FetchError("offline"), "3": 503}
    s = await watcher.run()
    assert s.outcome == "ok" and notifier.cards == ["6", "5", "4", "3", "2", "1"]
    assert site.ad_requests == ["6", "5", "4"]  # three in a row: the connection is probably down


async def test_a_block_on_an_ad_page_stops_everything_and_alerts(db, site, watcher, notifier):
    await add(db)
    site.pages["kommode"] = [[ad(3), ad(2), ad(1)]]
    site.ad_pages["2"] = 403
    s = await watcher.run()
    assert (s.outcome, s.error, s.notified) == ("blocked", "HTTP 403 on an ad page", 3)
    assert notifier.cards == ["3", "2", "1"] and site.ad_requests == ["3", "2"]
    assert "⚠️ Kleinanzeigen blocked the watcher" in notifier.texts[-1]
    row = await repo.last_run(db)
    assert (row["outcome"], row["notified"], row["pages_fetched"]) == ("blocked", 3, 3)
    assert (await watcher.run()).outcome == "skipped" and len(site.requests) == 1
    await repo.kv_set(db, backoff_until=None)
    site.pages["kommode"], site.ad_pages["9"] = [[ad(9, minutes_ago=-1)]], 429
    await watcher.run()
    assert await repo.kv_get(db, "block_streak") == "2"  # searches that work in between do not reset it


async def test_block_words_check_the_whole_description(db, site, watcher, notifier):
    await add(db, "lampen", block_words=("ikea",), block_in_snippet=True)
    await add(db, "vintage")
    await add(db, "retro", block_words=("ikea",))
    site.pages |= {"lampen": [[ad(2), ad(1)]], "vintage": [[ad(1)]], "retro": [[ad(2)]]}
    site.ad_pages |= {"1": ad_html("x", "ganz unten: IKEA"), "2": ad_html("x", "ganz unten: IKEA")}
    sent = []

    async def send_card(search_id, a):
        sent.append((search_id, a.ad_id))
        return 1
    notifier.send_card = send_card
    await watcher.run()
    assert sorted(sent) == [(2, "1"), (3, "2")]  # another search that also matched takes over
    assert (await statuses(db, 1)) == {"1": "rejected_rule", "2": "rejected_rule"}
    site.pages = {"lampen": [[ad(5, minutes_ago=-1)]], "vintage": [[]], "retro": [[]]}
    site.ad_pages["5"] = ad_html("x", "IKEA")
    await watcher.run()
    assert len(sent) == 2 and await repo.queued(db) == []


async def test_pages_are_loaded_even_while_discord_is_unreachable(db, site, watcher, notifier, fast_resend):
    await add(db)
    site.pages["kommode"] = [[ad(2), ad(1)]]
    notifier.fail = SendError("offline", counts=False)
    await watcher.run()
    assert site.ad_requests == ["2", "1"]
    notifier.fail = None
    await until(lambda: watcher._resender.done())
    assert [a.page_state for a in notifier.ads] == ["ok", "ok"] and len(site.ad_requests) == 2
