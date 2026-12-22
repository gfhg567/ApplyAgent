-- Local site experience library: sanitized, non-personal per-origin hints learned from tasks.
CREATE TABLE IF NOT EXISTS site_experiences (
    id TEXT PRIMARY KEY,
    origin TEXT NOT NULL,
    experience_key TEXT NOT NULL,
    kind TEXT NOT NULL,
    summary TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    confidence REAL NOT NULL DEFAULT 0.5,
    success_count INTEGER NOT NULL DEFAULT 1,
    failure_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(origin, experience_key)
);

CREATE INDEX IF NOT EXISTS idx_site_experiences_origin
    ON site_experiences(origin, confidence DESC, updated_at DESC);
