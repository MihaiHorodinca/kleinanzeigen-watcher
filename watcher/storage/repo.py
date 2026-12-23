"""Typed queries. Functions that take `conn` must be called inside `db.tx()`."""
from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta

import aiosqlite

from ..models import AdSummary, MatchStatus, NewSearch, PriceType, Queued, RunStats, Search, SearchState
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
        last_run_at=parse_ts(r["last_run_at"]), last_new_ads=r["last_new_ads"],
        created_at=parse_ts(r["created_at"]),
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


async def restore_search(db: Database, search_id: int) -> Search:
    return await update_criteria(db, search_id, "restore", rebaseline=True)


async def new_ads_since(db: Database, search_id: int, since: datetime) -> int:
    return await db.scalar(
        "SELECT COUNT(*) FROM ad_matches WHERE search_id=? AND created_at>=? AND status<>'seen_baseline'",
        (search_id, ts(since)))


async def export_searches(db: Database) -> dict:
    rows = await db.all("SELECT * FROM search_versions ORDER BY search_id, version")
    history: dict[int, list] = {}
    for r in rows:
        history.setdefault(r["search_id"], []).append({
            "version": r["version"], "changed_by": r["changed_by"], "created_at": r["created_at"],
            "criteria": json.loads(r["criteria_json"])})
    return {
        "exported_at": ts(now_utc()),
        "searches": [
            {"id": s.id, "state": s.state.value, "version": s.version, **criteria(s), "history": history.get(s.id, [])}
            for s in await list_searches(db)
        ],
    }


async def finish_search_run(conn, search_id: int, *, now: datetime, new_ads: int, first_run: bool, zero_streak: int) -> None:
    await conn.execute(
        "UPDATE searches SET last_run_at=?, last_new_ads=?, zero_streak=?, first_run_done=1, "
        "baseline_before=CASE WHEN ? THEN ? ELSE baseline_before END WHERE id=?",
        (ts(now), new_ads, zero_streak, first_run, ts(now.replace(second=0, microsecond=0)), search_id))


# ---------------------------------------------------------------- ads

def _ad(r: aiosqlite.Row) -> AdSummary:
    return AdSummary(
        ad_id=r["ad_id"], url=r["url"], title=r["title"], price_eur=r["price_eur"],
        price_type=PriceType(r["price_type"]), location_text=r["location_text"], distance_km=r["distance_km"],
        posted_at=parse_ts(r["posted_at"]), posted_date_only=bool(r["posted_date_only"]), snippet=r["snippet"],
        thumb_url=r["thumb_url"], shipping=bool(r["shipping"]))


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
        "posted_date_only,snippet,thumb_url,first_seen_at,last_seen_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
        "ON CONFLICT(ad_id) DO UPDATE SET last_seen_at=excluded.last_seen_at",
        (ad.ad_id, ad.url, ad.title, ad.price_eur, ad.price_type.value, ad.location_text, ad.distance_km,
         ad.shipping, ts(ad.posted_at), ad.posted_date_only, ad.snippet, ad.thumb_url, n, n))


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
        "SELECT n.id AS nid, n.kind, n.batch, n.text, n.attempts, s.name AS search_name, a.* "
        "FROM notifications n LEFT JOIN ads a ON a.ad_id=n.ad_id LEFT JOIN searches s ON s.id=n.search_id "
        "WHERE n.state='queued' ORDER BY n.id")
    return [Queued(r["nid"], r["kind"], r["batch"], r["text"], r["attempts"], r["search_name"],
                   _ad(r) if r["ad_id"] else None) for r in rows]


async def mark_sent(db: Database, ids: Iterable[int], msg_id: int) -> None:
    now = ts(now_utc())
    async with db.tx() as conn:
        for i in ids:
            await conn.execute("UPDATE notifications SET state='sent', telegram_msg_id=?, sent_at=?, last_error=NULL "
                               "WHERE id=?", (msg_id, now, i))
            await _match_status(conn, i, MatchStatus.NOTIFIED, now)


async def mark_send_error(db: Database, ids: Iterable[int], error: str, *, counts: bool, max_attempts: int = 3) -> None:
    """`counts=False` for network trouble: the message stays queued however long the outage lasts."""
    now = ts(now_utc())
    async with db.tx() as conn:
        for i in ids:
            await conn.execute(
                "UPDATE notifications SET attempts=attempts+?, last_error=?, "
                "state=CASE WHEN attempts+?>=? THEN 'failed' ELSE state END WHERE id=?",
                (int(counts), error[:500], int(counts), max_attempts, i))
            if await db.scalar("SELECT state FROM notifications WHERE id=?", (i,)) == "failed":
                await _match_status(conn, i, MatchStatus.FAILED, now)


async def _match_status(conn, notification_id: int, status: MatchStatus, now: str) -> None:
    await conn.execute(
        "UPDATE ad_matches SET status=?, updated_at=? WHERE (ad_id, search_id) IN "
        "(SELECT ad_id, search_id FROM notifications WHERE id=? AND kind='match')", (status.value, now, notification_id))


async def sent_since(db: Database, since: datetime) -> list[tuple[str, AdSummary]]:
    """(search name, ad) for every match sent since then, oldest first."""
    rows = await db.all(
        "SELECT s.name AS search_name, a.* FROM notifications n JOIN ads a ON a.ad_id=n.ad_id "
        "JOIN searches s ON s.id=n.search_id WHERE n.kind='match' AND n.state='sent' AND n.sent_at>=? ORDER BY n.id",
        (ts(since),))
    return [(r["search_name"], _ad(r)) for r in rows]


# ---------------------------------------------------------------- feedback

async def add_feedback(db: Database, ad_id: str, rating: str) -> bool:
    """False when the ad is unknown (e.g. the /test card)."""
    async with db.tx() as conn:
        if not await db.scalar("SELECT 1 FROM ads WHERE ad_id=?", (ad_id,)):
            return False
        await conn.execute("INSERT INTO feedback (ad_id,rating,created_at) VALUES (?,?,?)", (ad_id, rating, ts(now_utc())))
    return True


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
        "passed": await db.scalar("SELECT COUNT(*) FROM notifications WHERE kind='match' AND created_at>=?", (s,)),
        "sent": await db.scalar("SELECT COUNT(*) FROM notifications WHERE kind='match' AND state='sent' AND sent_at>=?", (s,)),
    }


async def last_new_ad_at(db: Database) -> datetime | None:
    return parse_ts(await db.scalar("SELECT MAX(created_at) FROM ad_matches WHERE status<>'seen_baseline'"))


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
