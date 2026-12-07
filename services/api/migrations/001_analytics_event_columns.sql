-- Complete an older bot_hits table created before analytics event fields existed.
-- Existing hits are retained as crawls; newly collected rows keep using the defaults.
ALTER TABLE bot_hits
    ADD COLUMN IF NOT EXISTS hit_type TEXT NOT NULL DEFAULT 'crawl',
    ADD COLUMN IF NOT EXISTS referer TEXT NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS bytes_sent INTEGER NOT NULL DEFAULT 0;

CREATE INDEX IF NOT EXISTS idx_bot_hits_domain_ts
    ON bot_hits (domain, ts DESC);
