-- Sprint 03 incremental schema: transactional task_events, api_idempotency, and tasks.checkpoint_ref (07_DB §4-§8)

ALTER TABLE tasks ADD COLUMN checkpoint_ref TEXT;

CREATE TABLE IF NOT EXISTS task_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    type TEXT NOT NULL CHECK(type IN (
        'task.created',
        'task.state_changed',
        'action.started',
        'action.verified',
        'action.failed',
        'human.requested',
        'human.resolved',
        'memory.updated',
        'review.ready',
        'review.invalidated',
        'submission.intent',
        'submission.unknown',
        'submission.verified'
    )),
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_events_task ON task_events(task_id, event_id);

CREATE TABLE IF NOT EXISTS api_idempotency (
    id TEXT PRIMARY KEY,
    route TEXT NOT NULL,
    request_key TEXT NOT NULL,
    request_digest TEXT NOT NULL,
    status_code INTEGER NOT NULL,
    response_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    UNIQUE(route, request_key)
);

CREATE INDEX IF NOT EXISTS idx_idemp_expires ON api_idempotency(expires_at);
