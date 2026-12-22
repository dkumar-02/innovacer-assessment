-- Schema for the golden record service. Plain SQL that also runs on Postgres
-- (JSON is stored as TEXT here; use JSONB on Postgres). The two surrogate "id" columns
-- use SQLite's INTEGER PRIMARY KEY AUTOINCREMENT; on Postgres use GENERATED ... AS IDENTITY.

CREATE TABLE IF NOT EXISTS schema_version (
    version INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS golden_member (
    tenant_id            TEXT    NOT NULL,
    member_key           TEXT    NOT NULL,
    first_name           TEXT,
    last_name            TEXT,
    sex                  TEXT,
    birth_year           INTEGER,
    preferred_language   TEXT,
    phone                TEXT,
    care_manager         TEXT,
    care_manager_search  TEXT,
    risk_level           TEXT,
    snapshot_gaps        TEXT    NOT NULL DEFAULT '[]',
    open_gaps            TEXT    NOT NULL DEFAULT '[]',
    last_contact_at      TEXT,
    last_contact_outcome TEXT,
    contact_phone_ok     INTEGER,
    contact_sms_ok       INTEGER,
    do_not_contact       INTEGER,
    deceased             INTEGER NOT NULL DEFAULT 0,
    enrollment_status    TEXT,
    provenance           TEXT    NOT NULL DEFAULT '{}',
    record_version       INTEGER NOT NULL DEFAULT 1,
    created_at           TEXT    NOT NULL,
    updated_at           TEXT    NOT NULL,
    PRIMARY KEY (tenant_id, member_key)
);
CREATE INDEX IF NOT EXISTS ix_member_care_manager
    ON golden_member (tenant_id, care_manager_search);
CREATE INDEX IF NOT EXISTS ix_member_risk
    ON golden_member (tenant_id, risk_level);

CREATE TABLE IF NOT EXISTS claim_event (
    tenant_id     TEXT NOT NULL,
    member_key    TEXT NOT NULL,
    code          TEXT NOT NULL,
    service_date  TEXT NOT NULL,
    received_date TEXT NOT NULL,
    note          TEXT NOT NULL,
    content_hash  TEXT NOT NULL,
    PRIMARY KEY (tenant_id, member_key, code, service_date)
);

CREATE TABLE IF NOT EXISTS contact_outcome (
    tenant_id    TEXT NOT NULL,
    member_key   TEXT NOT NULL,
    contacted_at TEXT NOT NULL,
    outcome      TEXT NOT NULL,
    tz_assumed   INTEGER NOT NULL DEFAULT 0,
    recorded_at  TEXT NOT NULL,
    recorded_by  TEXT NOT NULL,
    PRIMARY KEY (tenant_id, member_key, contacted_at, outcome)
);

CREATE TABLE IF NOT EXISTS pull_run (
    pull_id     TEXT NOT NULL PRIMARY KEY,
    tenant_id   TEXT NOT NULL,
    source      TEXT NOT NULL,
    status      TEXT NOT NULL,
    counts      TEXT NOT NULL DEFAULT '{}',
    reason_code TEXT,
    started_at  TEXT NOT NULL,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_pull_tenant ON pull_run (tenant_id, started_at);

CREATE TABLE IF NOT EXISTS pull_checkpoint (
    pull_id      TEXT    NOT NULL,
    page         INTEGER NOT NULL,
    committed_at TEXT    NOT NULL,
    PRIMARY KEY (pull_id, page)
);

CREATE TABLE IF NOT EXISTS dead_letter (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id  TEXT NOT NULL,
    pull_id    TEXT NOT NULL,
    source     TEXT NOT NULL,
    position   TEXT NOT NULL,
    error_code TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_dead_letter_tenant ON dead_letter (tenant_id, error_code);

CREATE TABLE IF NOT EXISTS audit_log (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id TEXT NOT NULL,
    actor     TEXT NOT NULL,
    action    TEXT NOT NULL,
    record_id TEXT,
    detail    TEXT NOT NULL DEFAULT '{}',
    status    INTEGER,
    at        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_audit_tenant ON audit_log (tenant_id, at);

-- Token-to-member mapping for vendor exports. Tokens are per campaign. Cascadia keeps this
-- mapping; the vendor only ever sees the token.
CREATE TABLE IF NOT EXISTS export_token (
    tenant_id       TEXT NOT NULL,
    campaign_id     TEXT NOT NULL,
    token           TEXT NOT NULL,
    member_key      TEXT NOT NULL,
    first_issued_at TEXT NOT NULL,
    PRIMARY KEY (tenant_id, campaign_id, token)
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_export_token_member
    ON export_token (tenant_id, campaign_id, member_key);
