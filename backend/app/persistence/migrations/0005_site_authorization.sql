-- User-confirmed per-origin real-site authorization (created with explicit consent at task creation)
CREATE TABLE IF NOT EXISTS authorized_origins (
    origin TEXT PRIMARY KEY,
    host TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'task_create',
    authorized_at TEXT NOT NULL,
    last_used_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_authorized_origins_last_used ON authorized_origins(last_used_at);
