-- Sprint 01 initial schema (6 core tables; 07_DB §4-§6 + Gate A approved human_requests)

CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    job_ref TEXT NOT NULL,
    profile_fixture_ref TEXT NOT NULL,
    apply_url_ref TEXT NOT NULL,
    allowed_origin TEXT NOT NULL,
    form_type TEXT NOT NULL,
    application_key TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN (
        'queued','running','waiting_human','paused','review',
        'submitting','verifying','succeeded','failed','cancelled'
    )),
    revision INTEGER NOT NULL DEFAULT 0,
    thread_id TEXT NOT NULL UNIQUE,
    lease_owner TEXT,
    lease_until TEXT,
    control_request TEXT CHECK(control_request IS NULL OR control_request IN ('pause','cancel')),
    error_code TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_tasks_state_created ON tasks(state, created_at);

CREATE TABLE IF NOT EXISTS action_journal (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(id),
    action_key TEXT NOT NULL,
    observation_id TEXT,
    page_fingerprint TEXT,
    field_ref TEXT,
    operation TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('intent','verified','failed','denied','unknown')),
    attempt_no INTEGER NOT NULL DEFAULT 1,
    evidence_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(task_id, action_key, attempt_no)
);

CREATE INDEX IF NOT EXISTS idx_journal_task_created ON action_journal(task_id, created_at);

CREATE TABLE IF NOT EXISTS human_requests (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(id),
    request_key TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN (
        'missing_field','conflict','login','captcha','unsupported_control','review','submission_unknown'
    )),
    field_key TEXT NOT NULL,
    field_label TEXT NOT NULL,
    required INTEGER NOT NULL DEFAULT 1 CHECK(required IN (0, 1)),
    question_schema_json TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('pending','resolved','cancelled')),
    answer_ref TEXT,
    remember_scope TEXT CHECK(remember_scope IS NULL OR remember_scope IN ('task_only','job_scope','profile')),
    created_at TEXT NOT NULL,
    resolved_at TEXT,
    UNIQUE(task_id, request_key)
);

CREATE INDEX IF NOT EXISTS idx_human_requests_task_status ON human_requests(task_id, status);

CREATE TABLE IF NOT EXISTS review_snapshots (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(id),
    revision INTEGER NOT NULL,
    target_origin TEXT NOT NULL,
    digest TEXT NOT NULL,
    manifest_json TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('pending','approved','invalid','consumed')),
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    approved_at TEXT,
    UNIQUE(task_id, revision)
);

CREATE INDEX IF NOT EXISTS idx_review_task_status ON review_snapshots(task_id, status);

CREATE TABLE IF NOT EXISTS submission_attempts (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(id),
    review_id TEXT NOT NULL UNIQUE REFERENCES review_snapshots(id),
    status TEXT NOT NULL CHECK(status IN ('intent','verified_success','verified_failure','unknown')),
    intent_at TEXT NOT NULL,
    result_at TEXT,
    evidence_json TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_submission_task ON submission_attempts(task_id, intent_at);

CREATE TABLE IF NOT EXISTS application_records (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL UNIQUE REFERENCES tasks(id),
    job_ref TEXT NOT NULL,
    application_key TEXT NOT NULL,
    result TEXT NOT NULL CHECK(result IN ('verified_success','manual_marked','failed')),
    receipt_id TEXT,
    submitted_at TEXT NOT NULL,
    evidence_json TEXT NOT NULL
);
