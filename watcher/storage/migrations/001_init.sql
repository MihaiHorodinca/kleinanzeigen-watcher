CREATE TABLE searches (
  id                     INTEGER PRIMARY KEY,
  name                   TEXT NOT NULL UNIQUE,
  state                  TEXT NOT NULL DEFAULT 'active',  -- active | paused | archived
  link                   TEXT NOT NULL,      -- normalised: newest-first, no price segment
  source_link            TEXT NOT NULL,      -- exactly what the owner shared
  filter_summary         TEXT NOT NULL DEFAULT '',
  min_price_eur          INTEGER,
  max_price_eur          INTEGER,
  allow_vb_without_price INTEGER NOT NULL DEFAULT 1,
  allow_free             INTEGER NOT NULL DEFAULT 1,
  block_words_json       TEXT NOT NULL DEFAULT '[]',
  block_in_snippet       INTEGER NOT NULL DEFAULT 0,
  required_words_json    TEXT NOT NULL DEFAULT '[]',
  initial_lookback       INTEGER NOT NULL DEFAULT 25,
  version                INTEGER NOT NULL DEFAULT 1,
  first_run_done         INTEGER NOT NULL DEFAULT 0,
  baseline_before        TEXT,               -- unseen ads posted earlier become seen_baseline
  zero_streak            INTEGER NOT NULL DEFAULT 0,
  last_run_at            TEXT,
  last_new_ads           INTEGER,
  created_at             TEXT NOT NULL,
  updated_at             TEXT NOT NULL
);

CREATE TABLE search_versions (
  search_id     INTEGER NOT NULL REFERENCES searches(id),
  version       INTEGER NOT NULL,
  criteria_json TEXT NOT NULL,
  changed_by    TEXT NOT NULL,               -- add | edit | replace_link | restore
  created_at    TEXT NOT NULL,
  PRIMARY KEY (search_id, version)
);

CREATE TABLE ads (                           -- what the listing says
  ad_id            TEXT PRIMARY KEY,
  url              TEXT NOT NULL,
  title            TEXT NOT NULL,
  price_eur        INTEGER,
  price_type       TEXT NOT NULL,            -- fixed | vb | free | unknown
  location_text    TEXT NOT NULL DEFAULT '',
  distance_km      REAL,
  shipping         INTEGER NOT NULL DEFAULT 0,
  posted_at        TEXT,
  posted_date_only INTEGER NOT NULL DEFAULT 0,
  snippet          TEXT NOT NULL DEFAULT '',
  thumb_url        TEXT,
  first_seen_at    TEXT NOT NULL,
  last_seen_at     TEXT NOT NULL
);

CREATE TABLE ad_matches (                    -- what each search decided about it
  ad_id            TEXT NOT NULL REFERENCES ads(ad_id),
  search_id        INTEGER NOT NULL REFERENCES searches(id),
  search_version   INTEGER NOT NULL,
  status           TEXT NOT NULL,            -- see watcher.models.MatchStatus
  reject_rule      TEXT,
  reject_detail    TEXT,
  created_at       TEXT NOT NULL,
  updated_at       TEXT NOT NULL,
  PRIMARY KEY (ad_id, search_id)
);
CREATE INDEX ad_matches_status ON ad_matches(status);
CREATE INDEX ad_matches_search ON ad_matches(search_id, created_at);

CREATE TABLE runs (
  id               INTEGER PRIMARY KEY,
  started_at       TEXT NOT NULL,
  finished_at      TEXT,
  outcome          TEXT,                     -- ok | blocked | error | skipped
  pages_fetched    INTEGER, cards_parsed INTEGER, parse_errors INTEGER,
  new_ads          INTEGER, top_skipped INTEGER,
  rejected         INTEGER, notified INTEGER,
  error            TEXT
);

CREATE TABLE notifications (
  id               INTEGER PRIMARY KEY,
  ad_id            TEXT REFERENCES ads(ad_id),   -- null for headers and alerts
  search_id        INTEGER REFERENCES searches(id),
  run_id           INTEGER,
  kind             TEXT NOT NULL,            -- match | header | alert
  batch            TEXT,                     -- starter | regular
  alert_type       TEXT,
  text             TEXT,                     -- headers and alerts
  state            TEXT NOT NULL,            -- queued | sent | failed
  telegram_msg_id  INTEGER,
  attempts         INTEGER NOT NULL DEFAULT 0,
  last_error       TEXT,
  created_at       TEXT NOT NULL,
  sent_at          TEXT,
  UNIQUE (ad_id, kind)
);
CREATE INDEX notifications_state ON notifications(state);

CREATE TABLE feedback (                      -- latest row per ad wins
  id               INTEGER PRIMARY KEY,
  ad_id            TEXT NOT NULL REFERENCES ads(ad_id),
  rating           TEXT NOT NULL,            -- up | down
  created_at       TEXT NOT NULL
);
CREATE INDEX feedback_ad ON feedback(ad_id);

CREATE TABLE kv (key TEXT PRIMARY KEY, value TEXT);
