-- Sprint 02 incremental migration: Vault, Resume/Profile, Continuous Memory (FTS5 trigram), Company Registry & Jobs
-- Strictly adheres to 07_DB §4 and ADR-005 (FTS5 trigram indexes ONLY non-private semantic text).

CREATE TABLE IF NOT EXISTS companies (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    group_name TEXT,
    category TEXT NOT NULL,
    industry TEXT NOT NULL,
    career_url TEXT NOT NULL,
    ats_hint TEXT,
    source TEXT NOT NULL,
    validity_status TEXT NOT NULL DEFAULT 'active' CHECK(validity_status IN ('active','invalid','unknown')),
    verified_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_companies_filter ON companies(category, industry, validity_status);

CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    company_id TEXT REFERENCES companies(id),
    company_name TEXT NOT NULL,
    external_id TEXT,
    title TEXT NOT NULL,
    batch_name TEXT,
    apply_url TEXT NOT NULL,
    canonical_key TEXT NOT NULL UNIQUE,
    location TEXT,
    source TEXT NOT NULL,
    observed_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_jobs_company_ext ON jobs(company_id, external_id);

CREATE TABLE IF NOT EXISTS vault_secrets (
    id TEXT PRIMARY KEY,
    record_key TEXT NOT NULL,
    version INTEGER NOT NULL,
    sensitivity TEXT NOT NULL CHECK(sensitivity IN ('private','secret')),
    nonce_b64 TEXT NOT NULL,
    ciphertext_b64 TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(record_key, version)
);

CREATE TABLE IF NOT EXISTS attachments (
    id TEXT PRIMARY KEY,
    vault_ref TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL,
    mime TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    purpose TEXT NOT NULL DEFAULT 'resume',
    status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','deleted')),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS resume_versions (
    id TEXT PRIMARY KEY,
    attachment_id TEXT NOT NULL REFERENCES attachments(id),
    parse_status TEXT NOT NULL CHECK(parse_status IN ('parsed','needs_manual_input','failed')),
    extracted_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS profile_fields (
    id TEXT PRIMARY KEY,
    field_key TEXT NOT NULL,
    entity_key TEXT NOT NULL DEFAULT 'self',
    current_revision_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(field_key, entity_key)
);

CREATE TABLE IF NOT EXISTS profile_revisions (
    id TEXT PRIMARY KEY,
    field_id TEXT NOT NULL REFERENCES profile_fields(id),
    version INTEGER NOT NULL,
    value_plain TEXT,
    value_vault_ref TEXT,
    sensitivity TEXT NOT NULL CHECK(sensitivity IN ('public','private','secret')),
    source_type TEXT NOT NULL CHECK(source_type IN ('resume_parse','user_confirmed','human_answer','import')),
    source_ref TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('pending','confirmed','superseded','deleted')),
    updated_at TEXT NOT NULL,
    expires_at TEXT,
    UNIQUE(field_id, version),
    CHECK((value_plain IS NOT NULL) OR (value_vault_ref IS NOT NULL))
);

CREATE INDEX IF NOT EXISTS idx_profile_rev_field_status ON profile_revisions(field_id, status, version);

CREATE TABLE IF NOT EXISTS memory_entries (
    id TEXT PRIMARY KEY,
    mem_key TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('profile','private','preference','semantic','episodic')),
    value_plain TEXT,
    value_vault_ref TEXT,
    scope_type TEXT NOT NULL CHECK(scope_type IN ('task_only','job_scope','profile')),
    scope_id TEXT NOT NULL DEFAULT 'global',
    source_ref TEXT NOT NULL,
    sensitivity TEXT NOT NULL CHECK(sensitivity IN ('public','private','secret')),
    status TEXT NOT NULL CHECK(status IN ('pending','confirmed','conflict','superseded','deleted')),
    version INTEGER NOT NULL DEFAULT 1,
    expires_at TEXT,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_memory_lookup ON memory_entries(mem_key, scope_type, scope_id, status);

-- FTS5 virtual table (ADR-005: trigram tokenizer for Chinese substring search).
-- SECURITY INVARIANT: ONLY non-private/non-secret confirmed semantic/preference text may be inserted here!
CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(
    entry_id UNINDEXED,
    mem_key,
    searchable_text,
    tokenize = 'trigram'
);
