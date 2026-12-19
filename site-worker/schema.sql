-- model-wars-runs D1 database: one row per uploaded run.
-- A run is listed on the site while published_at is set and unpublished_at is empty.
CREATE TABLE IF NOT EXISTS runs (
  run_id TEXT PRIMARY KEY,
  record_sha256 TEXT NOT NULL,   -- sha256 of the run.json stored in R2
  prompt_sha256 TEXT,            -- sha256 of the exact prompt the model was sent
  stored_at TEXT NOT NULL,
  round_id TEXT,                 -- the site round it's listed under
  result_id TEXT,
  listing_json TEXT,             -- the result card, in the site's catalog format
  published_at TEXT,
  unpublished_at TEXT
);
CREATE INDEX IF NOT EXISTS runs_published ON runs (published_at) WHERE published_at IS NOT NULL;
