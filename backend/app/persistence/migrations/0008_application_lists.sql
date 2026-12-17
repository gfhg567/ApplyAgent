-- Application lists (投递清单): batch import, ordered queueing, and per-item task linkage.
CREATE TABLE IF NOT EXISTS application_lists (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('draft', 'running', 'paused', 'completed')),
    revision INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_application_lists_created ON application_lists(created_at, id);

CREATE TABLE IF NOT EXISTS application_list_items (
    id TEXT PRIMARY KEY,
    list_id TEXT NOT NULL REFERENCES application_lists(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    apply_url TEXT NOT NULL,
    job_ref TEXT,
    task_id TEXT,
    resume_version_id TEXT,
    company_name TEXT NOT NULL,
    title TEXT NOT NULL,
    batch_name TEXT,
    external_id TEXT,
    state TEXT NOT NULL DEFAULT 'invalid',
    error_code TEXT,
    error_message TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_application_list_items_list
    ON application_list_items(list_id, position);
