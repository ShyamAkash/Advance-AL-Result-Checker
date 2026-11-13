CREATE TABLE IF NOT EXISTS result_files (
    id UUID PRIMARY KEY,
    name TEXT NOT NULL,
    exam_year TEXT NOT NULL,
    has_title_row BOOLEAN NOT NULL DEFAULT TRUE,
    source_url TEXT NOT NULL,
    source_path TEXT NOT NULL,
    revision BIGINT NOT NULL DEFAULT 0,
    excel_revision BIGINT NOT NULL DEFAULT -1,
    excel_url TEXT,
    excel_path TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- Existing uploads used row 1 as a title before this flag was introduced.
-- Adding the column backfills TRUE once; reruns preserve headerless uploads.
ALTER TABLE result_files ADD COLUMN IF NOT EXISTS has_title_row BOOLEAN NOT NULL DEFAULT TRUE;

CREATE TABLE IF NOT EXISTS result_items (
    id UUID PRIMARY KEY,
    file_id UUID NOT NULL REFERENCES result_files(id) ON DELETE CASCADE,
    nic TEXT NOT NULL,
    position INTEGER NOT NULL,
    data JSONB NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending','partial','error','complete','invalid')),
    note TEXT NOT NULL DEFAULT '',
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    lease_owner TEXT,
    lease_token UUID,
    lease_until TIMESTAMPTZ,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE(file_id,nic),
    CHECK ((lease_owner IS NULL AND lease_token IS NULL AND lease_until IS NULL)
        OR (lease_owner IS NOT NULL AND lease_token IS NOT NULL AND lease_until IS NOT NULL))
);
CREATE UNIQUE INDEX IF NOT EXISTS result_one_lease_per_worker
    ON result_items(lease_owner) WHERE lease_owner IS NOT NULL;
CREATE INDEX IF NOT EXISTS result_work_queue ON result_items(file_id,status,next_attempt_at,position);
CREATE TABLE IF NOT EXISTS result_file_rows (
    file_id UUID NOT NULL,
    ordinal INTEGER NOT NULL,
    nic TEXT NOT NULL,
    PRIMARY KEY(file_id,ordinal),
    FOREIGN KEY(file_id,nic) REFERENCES result_items(file_id,nic) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS result_settings (
    id INTEGER PRIMARY KEY CHECK (id=1),
    official_page_enabled BOOLEAN NOT NULL DEFAULT FALSE
);
INSERT INTO result_settings(id) VALUES (1) ON CONFLICT (id) DO NOTHING;
