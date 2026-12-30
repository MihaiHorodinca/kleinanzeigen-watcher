"""Typed queries. Functions that take `conn` must be called inside `db.tx()`."""
from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta

import aiosqlite

from ..models import AdPage, AdSummary, MatchStatus, NewSearch, PriceType, Queued, RunStats, Score, Search, SearchState
from .db import Database


def now_utc() -> datetime:
    return datetime.now(UTC)


def ts(dt: datetime | None) -> str | None:
    """UTC ISO-8601 at fixed width, so string order equals time order."""
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ") if dt else None


def parse_ts(s: str | None) -> datetime | None:
    return datetime.fromisoformat(s) if s else None


# ---------------------------------------------------------------- searches

CRITERIA = (
    "name", "link", "source_link", "filter_summary", "min_price_eur", "max_price_eur",
    "allow_vb_without_price", "allow_free", "block_words", "block_in_snippet",
    "required_words", "initial_lookback",
)
_JSON = {"block_words": "block_words_json", "required_words": "required_words_json"}


def _search(r: aiosqlite.Row) -> Search:
    return Search(
        id=r["id"], name=r["name"], state=SearchState(r["state"]), link=r["link"],
        source_link=r["source_link"], filter_summary=r["filter_summary"],
        min_price_eur=r["min_price_eur"], max_price_eur=r["max_price_eur"],
        allow_vb_without_price=bool(r["allow_vb_without_price"]), allow_free=bool(r["allow_free"]),
        block_words=tuple(json.loads(r["block_words_json"])), block_in_snippet=bool(r["block_in_snippet"]),
        required_words=tuple(json.loads(r["required_words_json"])), initial_lookback=r["initial_lookback"],
        version=r["version"], first_run_done=bool(r["first_run_done"]),
        baseline_before=parse_ts(r["baseline_before"]), zero_streak=r["zero_streak"],
        last_run_at=parse_ts(r["last_run_at"]), last_new_ads=r["last_new_ads"], channel_id=r["channel_id"],
        created_at=parse_ts(r["created_at"]), wishes=r["wishes"],
    )


def criteria(s: Search | NewSearch) -> dict:
    return {k: list(v) if isinstance(v := getattr(s, k), tuple) else v for k in CRITERIA}


def _db_value(key: str, value):
    return json.dumps(list(value), ensure_ascii=False) if key in _JSON else value


async def _write_version(conn, search_id: int, version: int, s, changed_by: str, now: str) -> None:
    await conn.execute(
        "INSERT INTO search_versions VALUES (?,?,?,?,?)",
        (search_id, version, json.dumps(criteria(s), ensure_ascii=False), changed_by, now),
    )


async def add_search(db: Database, new: NewSearch) -> Search:
    """Raises sqlite3.IntegrityError when the name is taken."""
    now = ts(now_utc())
    cols = [_JSON.get(k, k) for k in CRITERIA]
    vals = [_db_value(k, getattr(new, k)) for k in CRITERIA]
    async with db.tx() as conn:
        cur = await conn.execute(
            f"INSERT INTO searches ({','.join(cols)},created_at,updated_at) "
            f"VALUES ({','.join('?' * len(cols))},?,?)", (*vals, now, now))
        search_id = cur.lastrowid
        await _write_version(conn, search_id, 1, new, "add", now)
    return await get_search(db, search_id)


async def get_search(db: Database, search_id: int) -> Search | None:
    r = await db.one("SELECT * FROM searches WHERE id=?", (search_id,))
    return _search(r) if r else None


async def name_taken(db: Database, name: str) -> bool:
    return bool(await db.scalar("SELECT 1 FROM searches WHERE name=?", (name,)))


async def list_searches(db: Database, *states: SearchState) -> list[Search]:
    """Searches in the given states (default: all), by name."""
    states = states or tuple(SearchState)
    rows = await db.all(
        f"SELECT * FROM searches WHERE state IN ({','.join('?' * len(states))}) ORDER BY name COLLATE NOCASE",
        states)
    return [_search(r) for r in rows]


async def due_searches(db: Database) -> list[Search]:
    """Active searches, longest-waiting first, so a timeout never starves the same one."""
    rows = await db.all("SELECT * FROM searches WHERE state='active' ORDER BY last_run_at IS NOT NULL, last_run_at, id")
    return [_search(r) for r in rows]


async def update_criteria(
    db: Database, search_id: int, changed_by: str = "edit", *, rebaseline: bool = False, **changes
) -> Search:
    """Change criteria and write exactly one version row, atomically.

    `changed_by`: edit | replace_link | restore. `rebaseline=True` whenever the link now covers
    other ads, so ads already online are stored but not sent.
    A restore also sets the state back to active.
    """
    if unknown := set(changes) - set(CRITERIA):
        raise ValueError(f"not criteria fields: {unknown}")
    now = now_utc()
    async with db.tx() as conn:
        r = await db.one("SELECT * FROM searches WHERE id=?", (search_id,))
        if r is None:
            raise KeyError(search_id)
        updated = _search(r).with_changes(**changes)
        version = updated.version + 1
        sets = {_JSON.get(k, k): _db_value(k, v) for k, v in changes.items()}
        sets |= {"version": version, "updated_at": ts(now)}
        if changed_by == "restore":
            sets["state"] = SearchState.ACTIVE.value
        if rebaseline and updated.first_run_done:
            sets["baseline_before"] = ts(now.replace(second=0, microsecond=0))
        await conn.execute(
            f"UPDATE searches SET {','.join(f'{k}=?' for k in sets)} WHERE id=?", (*sets.values(), search_id))
        await _write_version(conn, search_id, version, updated, changed_by, ts(now))
    return await get_search(db, search_id)


async def set_state(db: Database, search_id: int, state: SearchState) -> None:
    """Pause, resume or archive. Not a criteria change, so no version. Restore uses update_criteria."""
    async with db.tx() as conn:
        await conn.execute("UPDATE searches SET state=?, updated_at=? WHERE id=?", (state, ts(now_utc()), search_id))


async def set_channel(db: Database, search_id: int, channel_id: int) -> None:
    async with db.tx() as conn:
        await conn.execute("UPDATE searches SET channel_id=? WHERE id=?", (channel_id, search_id))


async def set_wishes(db: Database, search_id: int, wishes: str) -> None:
    async with db.tx() as conn:
        await conn.execute("UPDATE searches SET wishes=?, updated_at=? WHERE id=?", (wishes, ts(now_utc()), search_id))


async def restore_search(db: Database, search_id: int) -> Search:
    return await update_criteria(db, search_id, "restore", rebaseline=True)


async def new_ads_since(db: Database, search_id: int, since: datetime) -> int:
    return await db.scalar(
        "SELECT COUNT(*) FROM ad_matches WHERE search_id=? AND created_at>=? AND status<>'seen_baseline'",
        (search_id, ts(since)))


async def finish_search_run(conn, search_id: int, *, now: datetime, new_ads: int, first_run: bool, zero_streak: int) -> None:
    await conn.execute(
        "UPDATE searches SET last_run_at=?, last_new_ads=?, zero_streak=?, first_run_done=1, "
        "baseline_before=CASE WHEN ? THEN ? ELSE baseline_before END WHERE id=?",
        (ts(now), new_ads, zero_streak, first_run, ts(now.replace(second=0, microsecond=0)), search_id))


# ---------------------------------------------------------------- ads

_AD = "a.*, s.score, s.reason, s.bargain"  # what _ad reads, with scores joined as s


def _ad(r: aiosqlite.Row) -> AdSummary:
    return AdSummary(
        ad_id=r["ad_id"], url=r["url"], title=r["title"], price_eur=r["price_eur"],
        price_type=PriceType(r["price_type"]), location_text=r["location_text"], distance_km=r["distance_km"],
        posted_at=parse_ts(r["posted_at"]), posted_date_only=bool(r["posted_date_only"]), snippet=r["snippet"],
        thumb_url=r["thumb_url"], shipping=bool(r["shipping"]), commercial=bool(r["commercial"]),
        photos=tuple(json.loads(r["photos_json"])), page_state=r["page_state"], description=r["description"],
        attributes=json.loads(r["attributes_json"]), position=(r["lat"], r["lon"]) if r["lat"] is not None else None,
        score=Score(r["score"], r["reason"], bool(r["bargain"])) if r["score"] is not None else None)


async def known_ids(db: Database, search_id: int, ad_ids: Iterable[str]) -> set[str]:
    """Of these ads, the ones this search has already judged."""
    ids = list(ad_ids)
    if not ids:
        return set()
    rows = await db.all(
        f"SELECT ad_id FROM ad_matches WHERE search_id=? AND ad_id IN ({','.join('?' * len(ids))})", (search_id, *ids))
    return {r["ad_id"] for r in rows}


async def usually_has_results(db: Database, search_id: int) -> bool:
    return bool(await db.scalar("SELECT 1 FROM ad_matches WHERE search_id=? LIMIT 1", (search_id,)))


async def upsert_ad(conn, ad: AdSummary, now: datetime) -> None:
    n = ts(now)
    await conn.execute(
        "INSERT INTO ads (ad_id,url,title,price_eur,price_type,location_text,distance_km,shipping,posted_at,"
        "posted_date_only,snippet,thumb_url,commercial,photos_json,first_seen_at,last_seen_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
        "ON CONFLICT(ad_id) DO UPDATE SET last_seen_at=excluded.last_seen_at",
        (ad.ad_id, ad.url, ad.title, ad.price_eur, ad.price_type.value, ad.location_text, ad.distance_km,
         ad.shipping, ts(ad.posted_at), ad.posted_date_only, ad.snippet, ad.thumb_url, ad.commercial,
         json.dumps(ad.photos), n, n))


async def save_page(db: Database, ad_id: str, state: str, page: AdPage | None = None) -> None:
    """`state`: ok | failed | gone."""
    p = page or AdPage()
    lat, lon = p.position or (None, None)
    async with db.tx() as conn:
        await conn.execute(
            "UPDATE ads SET page_state=?, description=?, attributes_json=?, lat=?, lon=? WHERE ad_id=?",
            (state, p.description, json.dumps(p.attributes, ensure_ascii=False), lat, lon, ad_id))


async def insert_match(conn, ad_id: str, search: Search, status: MatchStatus, now: datetime) -> bool:
    """False when this search already judged the ad."""
    cur = await conn.execute(
        "INSERT INTO ad_matches (ad_id,search_id,search_version,status,created_at,updated_at) VALUES (?,?,?,?,?,?) "
        "ON CONFLICT DO NOTHING", (ad_id, search.id, search.version, status.value, ts(now), ts(now)))
    return cur.rowcount > 0


async def set_match(conn, ad_id: str, search_id: int, status: MatchStatus, now: datetime,
                    rule: str | None = None, detail: str | None = None) -> None:
    await conn.execute(
        "UPDATE ad_matches SET status=?, reject_rule=?, reject_detail=?, updated_at=? WHERE ad_id=? AND search_id=?",
        (status.value, rule, detail, ts(now), ad_id, search_id))


# ---------------------------------------------------------------- notifications

async def queue_match(conn, ad_id: str, search_id: int, run_id: int | None, batch: str, now: datetime) -> bool:
    """False when the ad already has a card (from another search)."""
    cur = await conn.execute(
        "INSERT INTO notifications (ad_id,search_id,run_id,kind,batch,state,created_at) "
        "VALUES (?,?,?,'match',?,'queued',?) ON CONFLICT DO NOTHING", (ad_id, search_id, run_id, batch, ts(now)))
    return cur.rowcount > 0


async def queue_header(conn, text: str, search_id: int, run_id: int | None, now: datetime) -> None:
    await conn.execute(
        "INSERT INTO notifications (search_id,run_id,kind,text,state,created_at) VALUES (?,?,'header',?,'queued',?)",
        (search_id, run_id, text, ts(now)))


async def queue_alert(db: Database, alert_type: str, text: str, cooldown: timedelta = timedelta(hours=6)) -> bool:
    """Queue an alert unless the same type was raised within the cooldown."""
    now = now_utc()
    async with db.tx() as conn:
        if await db.scalar("SELECT 1 FROM notifications WHERE alert_type=? AND created_at>?",
                           (alert_type, ts(now - cooldown))):
            return False
        await conn.execute(
            "INSERT INTO notifications (kind,alert_type,text,state,created_at) VALUES ('alert',?,?,'queued',?)",
            (alert_type, text, ts(now)))
    return True


async def queued(db: Database) -> list[Queued]:
    rows = await db.all(
        "SELECT n.id AS nid, n.alert_type, n.kind, n.batch, n.text, n.attempts, n.search_id, " + _AD +
        " FROM notifications n LEFT JOIN ads a ON a.ad_id=n.ad_id LEFT JOIN scores s ON s.ad_id=n.ad_id "
        "WHERE n.state='queued' ORDER BY n.id")
    return [Queued(r["nid"], r["kind"], r["batch"], r["text"], r["attempts"], r["search_id"],
                   _ad(r) if r["ad_id"] else None, silent=r["alert_type"] == "streak") for r in rows]


async def mark_sent(db: Database, notification_id: int, msg_id: int) -> None:
    now = ts(now_utc())
    async with db.tx() as conn:
        # The column is named after the first messenger. Renaming it would stop older versions from working.
        await conn.execute("UPDATE notifications SET state='sent', telegram_msg_id=?, sent_at=?, last_error=NULL "
                           "WHERE id=?", (msg_id, now, notification_id))
        await _match_status(conn, notification_id, MatchStatus.NOTIFIED, now)


async def mark_send_error(db: Database, notification_id: int, error: str, *, counts: bool, max_attempts: int = 3) -> bool:
    """`counts=False` for network trouble: the message stays queued however long the outage lasts.

    True when that was the last attempt."""
    now = ts(now_utc())
    async with db.tx() as conn:
        await conn.execute(
            "UPDATE notifications SET attempts=attempts+?, last_error=?, "
            "state=CASE WHEN attempts+?>=? THEN 'failed' ELSE state END WHERE id=?",
            (int(counts), error[:500], int(counts), max_attempts, notification_id))
        failed = await db.scalar("SELECT state FROM notifications WHERE id=?", (notification_id,)) == "failed"
        if failed:
            await _match_status(conn, notification_id, MatchStatus.FAILED, now)
    return failed


async def _match_status(conn, notification_id: int, status: MatchStatus, now: str) -> None:
    await conn.execute(
        "UPDATE ad_matches SET status=?, updated_at=? WHERE (ad_id, search_id) IN "
        "(SELECT ad_id, search_id FROM notifications WHERE id=? AND kind='match')", (status.value, now, notification_id))


async def card(db: Database, ad_id: str) -> AdSummary | None:
    """The ad, if it has a card."""
    r = await db.one(
        f"SELECT {_AD} FROM notifications n JOIN ads a ON a.ad_id=n.ad_id LEFT JOIN scores s ON s.ad_id=n.ad_id "
        "WHERE n.kind='match' AND n.ad_id=?", (ad_id,))
    return _ad(r) if r else None


async def drop(db: Database, q: Queued, status: MatchStatus, rule: str | None = None, detail: str | None = None) -> int | None:
    """The queued ad gets no card from this search. If another search also matched it, that one takes over.

    Returns that search's ID. An ad that is gone is gone for all of them.
    """
    now = now_utc()
    async with db.tx() as conn:
        await set_match(conn, q.ad.ad_id, q.search_id, status, now, rule, detail)
        other = None if status is MatchStatus.GONE else await db.scalar(
            "SELECT search_id FROM ad_matches WHERE ad_id=? AND status='duplicate' ORDER BY search_id LIMIT 1", (q.ad.ad_id,))
        if other:
            await conn.execute("UPDATE notifications SET search_id=? WHERE id=?", (other, q.id))
            await set_match(conn, q.ad.ad_id, other, MatchStatus.QUEUED, now)
        else:
            await conn.execute("UPDATE notifications SET state='dropped' WHERE id=?", (q.id,))
    return other


# ---------------------------------------------------------------- feedback

async def add_feedback(db: Database, ad_id: str, rating: str, user_id: int) -> bool:
    """False when the ad is unknown."""
    async with db.tx() as conn:
        if not await db.scalar("SELECT 1 FROM ads WHERE ad_id=?", (ad_id,)):
            return False
        await conn.execute("INSERT INTO feedback (ad_id,rating,user_id,created_at) VALUES (?,?,?,?)",
                           (ad_id, rating, user_id, ts(now_utc())))
    return True


async def last_feedback(db: Database, ad_id: str) -> tuple[str, tuple[str, ...], str] | None:
    """The rating that counts, with its reasons and note."""
    r = await db.one("SELECT * FROM feedback WHERE ad_id=? ORDER BY id DESC LIMIT 1", (ad_id,))
    return (r["rating"], tuple(json.loads(r["reasons_json"])), r["note"]) if r else None


async def explain_feedback(db: Database, ad_id: str, reasons: Iterable[str], note: str) -> None:
    async with db.tx() as conn:
        await conn.execute("UPDATE feedback SET reasons_json=?, note=? WHERE id=(SELECT MAX(id) FROM feedback WHERE ad_id=?)",
                           (json.dumps(list(reasons)), note, ad_id))


# ---------------------------------------------------------------- the AI reviewer

async def save_score(db: Database, ad_id: str, search_id: int, s: Score, model: str, tokens_in: int, tokens_out: int) -> None:
    async with db.tx() as conn:
        await conn.execute("INSERT OR REPLACE INTO scores VALUES (?,?,?,?,?,?,?,?,?)",
                           (ad_id, search_id, s.value, s.reason, s.bargain, model, tokens_in, tokens_out, ts(now_utc())))


async def add_spending(db: Database, month: str, dollars: float) -> None:
    async with db.tx() as conn:
        await conn.execute("INSERT INTO kv VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=CAST(value AS REAL)+excluded.value",
                           (f"ai_spent_{month}", dollars))


async def spending(db: Database, month: str) -> float:
    return float(await kv_get(db, f"ai_spent_{month}") or 0)


# ---------------------------------------------------------------- runs and status

async def start_run(db: Database, outcome: str | None = None, error: str | None = None) -> int:
    """Open a run row. With an outcome ('skipped') the row is complete right away."""
    now = ts(now_utc())
    async with db.tx() as conn:
        cur = await conn.execute("INSERT INTO runs (started_at,finished_at,outcome,error) VALUES (?,?,?,?)",
                                 (now, now if outcome else None, outcome, error))
        return cur.lastrowid


async def finish_run(db: Database, s: RunStats) -> None:
    async with db.tx() as conn:
        await conn.execute(
            "UPDATE runs SET finished_at=?, outcome=?, pages_fetched=?, cards_parsed=?, parse_errors=?, new_ads=?, "
            "top_skipped=?, rejected=?, notified=?, error=? WHERE id=?",
            (ts(now_utc()), s.outcome, s.pages_fetched, s.cards_parsed, s.parse_errors, s.new_ads, s.top_skipped,
             s.rejected, s.notified, s.error, s.run_id))


async def close_stale_runs(db: Database) -> None:
    """Runs left open by a crash or power cut. Called once at startup."""
    async with db.tx() as conn:
        await conn.execute("UPDATE runs SET outcome='error', finished_at=?, error='interrupted' WHERE outcome IS NULL",
                           (ts(now_utc()),))


async def last_run(db: Database) -> aiosqlite.Row | None:
    return await db.one("SELECT * FROM runs WHERE outcome IS NOT NULL AND outcome<>'skipped' ORDER BY id DESC LIMIT 1")


async def day_counts(db: Database, since: datetime) -> dict[str, int]:
    """{'new', 'passed', 'sent'} since the given time. Baseline ads are not counted as new."""
    s = ts(since)
    return {
        "new": await db.scalar("SELECT COUNT(DISTINCT ad_id) FROM ad_matches WHERE created_at>=? AND status<>'seen_baseline'", (s,)),
        "passed": await db.scalar("SELECT COUNT(*) FROM notifications WHERE kind='match' AND state<>'dropped' AND created_at>=?", (s,)),
        "sent": await db.scalar("SELECT COUNT(*) FROM notifications WHERE kind='match' AND state='sent' AND sent_at>=?", (s,)),
    }


async def last_new_ad_at(db: Database) -> datetime | None:
    return parse_ts(await db.scalar("SELECT MAX(created_at) FROM ad_matches WHERE status<>'seen_baseline'"))


async def week_health(db: Database, since: datetime) -> dict[str, int]:
    """Finished runs since then, by outcome."""
    rows = await db.all("SELECT outcome, COUNT(*) AS n FROM runs WHERE started_at>=? AND outcome IS NOT NULL GROUP BY 1", (ts(since),))
    return {r["outcome"]: r["n"] for r in rows}


_RATED = "(SELECT ad_id, rating FROM feedback WHERE id IN (SELECT MAX(id) FROM feedback GROUP BY ad_id))"


async def week_ai(db: Database, since: datetime, good_from: int) -> dict[str, int]:
    """Of the cards sent since then: `scored`, `unscored` (once there were scores), `rated` (both), `agreed`."""
    r = await db.one(
        "SELECT COUNT(s.score) AS scored, "
        "COALESCE(SUM(s.score IS NULL AND n.sent_at>=(SELECT MIN(created_at) FROM scores)), 0) AS unscored, "
        "COALESCE(SUM(s.score IS NOT NULL AND f.rating IS NOT NULL), 0) AS rated, "
        "COALESCE(SUM((s.score>=?)=(f.rating IN ('love','like'))), 0) AS agreed "
        f"FROM notifications n LEFT JOIN scores s ON s.ad_id=n.ad_id LEFT JOIN {_RATED} f ON f.ad_id=n.ad_id "
        "WHERE n.kind='match' AND n.state='sent' AND n.sent_at>=?", (good_from, ts(since)))
    return dict(r)


async def week_searches(db: Database, since: datetime) -> list[aiosqlite.Row]:
    """Searches that are active or sent something: `name`, `ads`, each rating, `average`. Most ads first."""
    return await db.all(
        "SELECT x.name, COUNT(n.id) AS ads, AVG(s.score) AS average, "
        + ", ".join(f"COALESCE(SUM(f.rating='{k}'), 0) AS {k}" for k in ("love", "like", "pass", "never")) +
        " FROM searches x LEFT JOIN notifications n ON n.search_id=x.id AND n.kind='match' AND n.state='sent' AND n.sent_at>=? "
        f"LEFT JOIN scores s ON s.ad_id=n.ad_id LEFT JOIN {_RATED} f ON f.ad_id=n.ad_id "
        "GROUP BY x.id HAVING ads>0 OR x.state='active' ORDER BY ads DESC, x.name COLLATE NOCASE", (ts(since),))


# ---------------------------------------------------------------- kv: paused, backoff_until, block_streak

async def kv_get(db: Database, key: str) -> str | None:
    return await db.scalar("SELECT value FROM kv WHERE key=?", (key,))


async def kv_set(db: Database, **values: str | None) -> None:
    """None deletes the key."""
    async with db.tx() as conn:
        for k, v in values.items():
            if v is None:
                await conn.execute("DELETE FROM kv WHERE key=?", (k,))
            else:
                await conn.execute("INSERT INTO kv VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (k, v))


# ---------------------------------------------------------------- retention

async def cleanup(db: Database, now: datetime | None = None) -> dict[str, int]:
    """Drop rejected decisions after 90 days (unless still listed) and run rows after 60."""
    now = now or now_utc()
    old = ts(now - timedelta(days=90))
    async with db.tx() as conn:
        m = await conn.execute(
            "DELETE FROM ad_matches WHERE status='rejected_rule' AND created_at<? "
            "AND ad_id IN (SELECT ad_id FROM ads WHERE last_seen_at<?)", (old, old))
        a = await conn.execute(
            "DELETE FROM ads WHERE last_seen_at<? AND ad_id NOT IN (SELECT ad_id FROM ad_matches) "
            "AND ad_id NOT IN (SELECT ad_id FROM feedback) "
            "AND ad_id NOT IN (SELECT ad_id FROM notifications WHERE ad_id IS NOT NULL)", (old,))
        r = await conn.execute("DELETE FROM runs WHERE started_at<?", (ts(now - timedelta(days=60)),))
    return {"matches": m.rowcount, "ads": a.rowcount, "runs": r.rowcount}
