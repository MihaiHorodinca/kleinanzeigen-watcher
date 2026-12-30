-- From the results page
ALTER TABLE ads ADD COLUMN photos_json TEXT NOT NULL DEFAULT '[]';
ALTER TABLE ads ADD COLUMN commercial INTEGER NOT NULL DEFAULT 0;
-- From the ad's own page, loaded once it is a match
ALTER TABLE ads ADD COLUMN page_state TEXT;  -- null: not loaded | ok | failed | gone
ALTER TABLE ads ADD COLUMN description TEXT NOT NULL DEFAULT '';
ALTER TABLE ads ADD COLUMN attributes_json TEXT NOT NULL DEFAULT '{}';
ALTER TABLE ads ADD COLUMN lat REAL;
ALTER TABLE ads ADD COLUMN lon REAL;
