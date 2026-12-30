ALTER TABLE searches ADD COLUMN channel_id INTEGER;  -- the search's Discord channel
ALTER TABLE feedback ADD COLUMN user_id INTEGER;     -- who tapped; null for ratings from Telegram
