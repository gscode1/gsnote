-- Usage log for `gsnote stats`. Pruned to 90 days at startup; not part of /export.
CREATE TABLE search_log (
  id             INTEGER PRIMARY KEY,
  at             TEXT NOT NULL,     -- UTC ISO-8601
  caller         TEXT NOT NULL,     -- mcp | http
  space          TEXT,              -- normalized filter; NULL = all spaces
  category       TEXT,
  has_query      INTEGER NOT NULL,  -- 0 = listing (newest notes)
  broad          INTEGER NOT NULL,
  returned       INTEGER NOT NULL,
  top_similarity REAL
);
CREATE INDEX idx_search_log_at ON search_log(at);
-- save_memory calls, so a save that found similar memories can be matched to a preceding search
CREATE TABLE save_log (
  at      TEXT NOT NULL,
  space   TEXT NOT NULL,
  similar INTEGER NOT NULL          -- number of similar memories returned
);
CREATE INDEX idx_save_log_at ON save_log(at);
