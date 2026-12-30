"""The AI reviewer against a fake DeepSeek."""
import json
from datetime import UTC, datetime

import httpx
import pytest
from pydantic import SecretStr

from tests.helpers import SETTINGS, ad, ad_html, add
from watcher import scorer as scorer_module
from watcher.config import Scoring
from watcher.models import PriceType, Score
from watcher.pipeline import Watcher
from watcher.scorer import Scorer, is_bargain, month
from watcher.storage import repo

GOOD = {"score": 8, "reason": "Solid oak", "usual_price_eur": 60}


def alerts(notifier) -> list[str]:
    return [t for t in notifier.texts if t.startswith("⚠️")]


class DeepSeek:
    """`answers`: per request a dict, raw text, a status or an error; the last one repeats."""

    def __init__(self, *answers):
        self.answers, self.requests = list(answers), []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(json.loads(request.content))
        assert request.headers["Authorization"] == "Bearer sk-test"
        a = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(a, Exception):
            raise a
        if isinstance(a, int):
            return httpx.Response(a, text="no")
        content = json.dumps(a) if isinstance(a, dict) else a
        return httpx.Response(200, json={
            "choices": [{"message": {"content": content}}],
            "usage": {"prompt_cache_hit_tokens": 1000, "prompt_cache_miss_tokens": 2000, "completion_tokens": 50}})


@pytest.fixture
def scored(db, site, notifier):
    """Builds a watcher whose reviewer gets these answers."""
    def build(*answers, **settings):
        site.deepseek = DeepSeek(*answers)
        s = Scorer(SecretStr("sk-test"), Scoring(**settings), httpx.MockTransport(site.deepseek))
        return Watcher(db, SETTINGS, notifier, lambda: site, s)
    return build


async def test_a_match_is_scored_once_with_everything_known_about_it(db, site, notifier, scored):
    s = await add(db)
    await repo.kv_set(db, taste="We like {oak}.")
    await repo.set_wishes(db, s.id, "at most 80 cm")
    site.pages["kommode"] = [[ad(1, photos=tuple(f"https://x/{n}.jpg" for n in range(6)))]]
    site.ad_pages["1"] = ad_html("Kommode 1", "Aus Eiche", {"Zustand": "Gut"})
    w = scored(GOOD)
    await w.run()
    await w.run()
    [q] = site.deepseek.requests
    system, user = q["messages"]
    text, *images = user["content"]
    assert "We like {oak}." in system["content"] and [i["image_url"]["url"] for i in images] == [f"https://x/{n}.jpg" for n in range(4)]
    assert all(x in text["text"] for x in ("Wishes for this search: at most 80 cm", "Text: Aus Eiche", "Zustand: Gut", "50 €"))
    assert notifier.ads[0].score == Score(8, "Solid oak") == (await repo.card(db, "1")).score
    row = await db.one("SELECT * FROM scores")
    assert (row["tokens_in"], row["tokens_out"], row["model"]) == (3000, 50, "deepseek-flash")
    assert await repo.spending(db, month()) == pytest.approx((1000 * .006 + 2000 * .3 + 50 * 1.2) / 1e6)


@pytest.mark.parametrize("bad", ["", "   ", "not json", {"score": 11, "reason": "x", "usual_price_eur": 1},
                                 {"score": "8", "reason": "x", "usual_price_eur": 1}, {"score": 8, "usual_price_eur": 1}])
async def test_a_useless_answer_is_asked_again_once(db, site, notifier, scored, bad):
    await add(db)
    await repo.kv_set(db, taste="x")
    site.pages["kommode"] = [[ad(1)]]
    await scored(bad, GOOD).run()
    assert notifier.ads[0].score == Score(8, "Solid oak") and len(site.deepseek.requests) == 2
    site.pages["kommode"] = [[ad(2, minutes_ago=-1)]]
    await scored(bad).run()
    assert notifier.ads[1].score is None and len(site.deepseek.requests) == 2
    assert (await db.scalar("SELECT value FROM kv WHERE key LIKE 'ai_spent%'"))  # useless answers cost money too


async def test_a_photo_that_did_not_load_is_tried_again(db, site, notifier, scored):
    await add(db)
    await repo.kv_set(db, taste="x")
    site.pages["kommode"] = [[ad(1)]]
    w, replies = scored(GOOD), [httpx.Response(400, text="Failed to download image from https://x")]
    w.scorer._transport = httpx.MockTransport(lambda r: replies.pop() if replies else site.deepseek(r))
    await w.run()
    assert notifier.ads[0].score == Score(8, "Solid oak")


async def test_long_reasons_are_cut(db, site, notifier, scored):
    await add(db)
    await repo.kv_set(db, taste="x")
    site.pages["kommode"] = [[ad(1)]]
    await scored(GOOD | {"reason": "word " * 60}).run()
    assert len(notifier.ads[0].score.reason) <= 140


@pytest.mark.parametrize("trouble", [500, 400, httpx.ConnectTimeout("slow"), httpx.ConnectError("offline")])
async def test_ads_never_wait_for_a_broken_reviewer(db, site, notifier, scored, trouble):
    await add(db)
    await repo.kv_set(db, taste="x")
    site.pages["kommode"] = [[ad(n) for n in range(6, 0, -1)]]
    w = scored(trouble)
    await w.run()
    assert len(notifier.cards) == 6 and not any(a.score for a in notifier.ads)
    assert len(site.deepseek.requests) == 3 and not alerts(notifier)  # then it leaves the rest of the run alone
    for n in (7, 8):
        site.pages["kommode"] = [[ad(10 * n + k, minutes_ago=-n) for k in range(3)]]
        await w.run()
    await w.run()
    [alert] = alerts(notifier)
    assert "failed 5 times in a row" in alert


async def test_an_unexpected_reply_is_only_a_missing_score(db, site, notifier, scored):
    await add(db)
    await repo.kv_set(db, taste="x")
    site.pages["kommode"] = [[ad(1)]]
    w = scored(GOOD)
    w.scorer._transport = httpx.MockTransport(lambda _: httpx.Response(200, json=["?"]))
    assert (await w.run()).outcome == "ok" and notifier.cards == ["1"]


@pytest.mark.parametrize("status, words", [(402, "credit is used up"), (401, "refuses the key")])
async def test_credit_and_key_problems_are_reported_at_once(db, site, notifier, scored, status, words):
    await add(db)
    await repo.kv_set(db, taste="x")
    site.pages["kommode"] = [[ad(2), ad(1)]]
    w = scored(status)
    await w.run()
    await w.run()
    [alert] = alerts(notifier)
    assert words in alert and len(notifier.cards) == 2


async def test_the_monthly_limit(db, site, notifier, scored):
    await add(db)
    await repo.kv_set(db, taste="x")
    site.pages["kommode"] = [[ad(n) for n in (3, 2, 1)]]
    w = scored(GOOD, monthly_limit_usd=0.001)  # the second answer goes over it
    await w.run()
    await w.run()
    assert [bool(a.score) for a in notifier.ads].count(True) == 2 and len(notifier.cards) == 3
    [alert] = alerts(notifier)
    assert "used its $0.001 for this month" in alert


async def test_without_a_taste_description_nothing_is_asked(db, site, notifier, scored):
    await add(db)
    site.pages["kommode"] = [[ad(1)]]
    await scored(GOOD).run()
    assert notifier.cards == ["1"] and not site.deepseek.requests


async def test_a_score_survives_an_outage(db, site, notifier, scored, monkeypatch):
    from watcher.notify.base import SendError
    monkeypatch.setattr("watcher.pipeline.RESEND_SECONDS", (1000,))
    await add(db)
    await repo.kv_set(db, taste="x")
    site.pages["kommode"] = [[ad(1)]]
    w = scored(GOOD)
    notifier.fail = SendError("offline", counts=False)
    await w.run()
    notifier.fail = None
    await w.send_queued(resend=True)
    assert notifier.ads[0].score == Score(8, "Solid oak") and len(site.deepseek.requests) == 1
    await w.close()


@pytest.mark.parametrize("price, kind, usual, bargain", [
    (30, PriceType.FIXED, 90, True), (31, PriceType.VB, 90, False), (5, PriceType.FIXED, 79, False),
    (None, PriceType.FREE, 80, True), (None, PriceType.FREE, 40, False), (None, PriceType.VB, 500, False)])
def test_bargains(price, kind, usual, bargain):
    assert is_bargain(ad(1, price_eur=price, price_type=kind), usual) is bargain


def test_the_month_is_the_owners():
    assert month(datetime(2026, 12, 31, 23, 30, tzinfo=UTC)) == "2027-01"
    assert scorer_module.SYSTEM.format(taste="{x}").count("{x}") == 1
