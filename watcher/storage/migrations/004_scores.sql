CREATE TABLE scores (                          -- the AI's judgement, at most one per ad
  ad_id            TEXT PRIMARY KEY REFERENCES ads(ad_id),
  search_id        INTEGER NOT NULL REFERENCES searches(id),  -- whose wishes it was judged by
  score            INTEGER NOT NULL,           -- 0-10, taste only
  reason           TEXT NOT NULL,
  bargain          INTEGER NOT NULL,
  model            TEXT NOT NULL,
  tokens_in        INTEGER NOT NULL,
  tokens_out       INTEGER NOT NULL,
  created_at       TEXT NOT NULL
);
ALTER TABLE searches ADD COLUMN wishes TEXT NOT NULL DEFAULT '';           -- what the AI should know about this search
ALTER TABLE feedback ADD COLUMN reasons_json TEXT NOT NULL DEFAULT '[]';   -- from the "Why?" form
ALTER TABLE feedback ADD COLUMN note TEXT NOT NULL DEFAULT '';
-- Ratings are now: love | like | pass | never
UPDATE feedback SET rating='like' WHERE rating='up';
UPDATE feedback SET rating='pass' WHERE rating='down';
