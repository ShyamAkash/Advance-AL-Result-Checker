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

-- Each file can have one active run, and each API key can run only one file at a time.
CREATE TABLE IF NOT EXISTS result_active_run (
    file_id UUID PRIMARY KEY REFERENCES result_files(id) ON DELETE CASCADE,
    worker TEXT NOT NULL,
    key_hash TEXT,
    expires_at TIMESTAMPTZ NOT NULL
);
-- Legacy writers use ON CONFLICT (id). New reservations leave id null.
-- Restore the column too if a previous preview already removed it.
ALTER TABLE result_active_run ADD COLUMN IF NOT EXISTS id INTEGER CHECK (id = 1);
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = current_schema()
          AND table_name = 'result_active_run'
          AND column_name = 'id'
          AND is_nullable = 'NO'
    ) THEN
        ALTER TABLE result_active_run DROP CONSTRAINT result_active_run_pkey;
        ALTER TABLE result_active_run ALTER COLUMN id DROP NOT NULL;
        ALTER TABLE result_active_run ADD PRIMARY KEY (file_id);
    END IF;
END $$;
ALTER TABLE result_active_run ADD COLUMN IF NOT EXISTS key_hash TEXT;
CREATE UNIQUE INDEX IF NOT EXISTS result_active_run_legacy_id ON result_active_run(id);
CREATE UNIQUE INDEX IF NOT EXISTS result_active_run_worker ON result_active_run(worker);
CREATE UNIQUE INDEX IF NOT EXISTS result_active_run_key_hash
    ON result_active_run(key_hash) WHERE key_hash IS NOT NULL;

-- During rollback a legacy INSERT must return no row (busy) while newer
-- reservations exist, even between assignments. Serialize with _reserve_run.
CREATE OR REPLACE FUNCTION guard_legacy_result_run() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM pg_advisory_xact_lock(7639041202672);
    DELETE FROM result_active_run WHERE id IS NULL AND expires_at <= clock_timestamp();
    IF EXISTS (SELECT 1 FROM result_active_run WHERE id IS NULL) THEN
        RETURN NULL;
    END IF;
    RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS guard_legacy_result_run ON result_active_run;
CREATE TRIGGER guard_legacy_result_run BEFORE INSERT ON result_active_run
    FOR EACH ROW WHEN (NEW.id = 1) EXECUTE FUNCTION guard_legacy_result_run();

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
-- Hold uncertain outcomes for explicit review. Imported partials have zero attempts.
DO $review$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
        WHERE table_schema=current_schema() AND table_name='result_items' AND column_name='needs_review') THEN
        ALTER TABLE result_items ADD COLUMN needs_review BOOLEAN NOT NULL DEFAULT FALSE;
        UPDATE result_items SET needs_review=TRUE
            WHERE status IN ('pending','partial','error') AND attempts>0 AND lease_owner IS NULL;
    END IF;
END
$review$;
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
    id INTEGER PRIMARY KEY CHECK (id=1)
);
INSERT INTO result_settings(id) VALUES (1) ON CONFLICT (id) DO NOTHING;

-- NoneCap auto-solve settings (superadmin-controlled)
ALTER TABLE result_settings ADD COLUMN IF NOT EXISTS nonecap_enabled BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE result_settings ADD COLUMN IF NOT EXISTS nonecap_user_keys_allowed BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE result_settings ADD COLUMN IF NOT EXISTS nonecap_common_key_allowed BOOLEAN NOT NULL DEFAULT FALSE;

CREATE TABLE IF NOT EXISTS result_sessions (
    sid TEXT PRIMARY KEY,
    role TEXT NOT NULL CHECK (role IN ('user','admin','superadmin')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at TIMESTAMPTZ NOT NULL,
    signed_out BOOLEAN NOT NULL DEFAULT FALSE,
    agent TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS result_nonecap_keys (
    sid TEXT PRIMARY KEY REFERENCES result_sessions(sid) ON DELETE CASCADE,
    encrypted_key TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS result_presence (
    sid TEXT NOT NULL REFERENCES result_sessions(sid) ON DELETE CASCADE,
    worker_id UUID NOT NULL,
    file_id UUID REFERENCES result_files(id) ON DELETE SET NULL,
    page TEXT NOT NULL,
    visible BOOLEAN NOT NULL DEFAULT TRUE,
    last_seen TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY(sid,worker_id)
);
CREATE INDEX IF NOT EXISTS result_presence_seen ON result_presence(last_seen);
CREATE TABLE IF NOT EXISTS result_microsoft_flows (
    state_hash TEXT PRIMARY KEY,
    sid TEXT NOT NULL,
    encrypted_flow TEXT NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL DEFAULT now()+interval '10 minutes'
);
CREATE TABLE IF NOT EXISTS result_onedrive_connections (
    id UUID PRIMARY KEY,
    account_key TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL,
    email TEXT NOT NULL,
    encrypted_cache TEXT NOT NULL,
    connected_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    refreshed_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS result_onedrive_files (
    file_id UUID PRIMARY KEY REFERENCES result_files(id) ON DELETE CASCADE,
    connection_id UUID REFERENCES result_onedrive_connections(id) ON DELETE SET NULL,
    account_key TEXT NOT NULL,
    drive_id TEXT NOT NULL,
    item_id TEXT NOT NULL,
    web_url TEXT NOT NULL,
    synced_revision BIGINT NOT NULL DEFAULT -1,
    last_synced_at TIMESTAMPTZ,
    sync_error TEXT NOT NULL DEFAULT '',
    UNIQUE(drive_id,item_id)
);

CREATE INDEX IF NOT EXISTS result_sessions_seen ON result_sessions(last_seen);
CREATE INDEX IF NOT EXISTS result_microsoft_flows_expiry ON result_microsoft_flows(expires_at);

ALTER TABLE result_onedrive_connections ADD COLUMN IF NOT EXISTS provider TEXT NOT NULL DEFAULT 'msgraph';
ALTER TABLE result_onedrive_files ADD COLUMN IF NOT EXISTS sync_retry_at TIMESTAMPTZ;

ALTER TABLE result_files ADD COLUMN IF NOT EXISTS deleted_at TIMESTAMPTZ;
ALTER TABLE result_files ADD COLUMN IF NOT EXISTS blob_removed_at TIMESTAMPTZ;
ALTER TABLE result_files ADD COLUMN IF NOT EXISTS cleanup_due TIMESTAMPTZ;
ALTER TABLE result_files ALTER COLUMN cleanup_due SET DEFAULT (now()+interval '4 hours');
UPDATE result_files SET cleanup_due=created_at+interval '4 hours' WHERE cleanup_due IS NULL;
CREATE INDEX IF NOT EXISTS result_cleanup_due ON result_files(cleanup_due) WHERE blob_removed_at IS NULL;
ALTER TABLE result_items ADD COLUMN IF NOT EXISTS reused_from UUID REFERENCES result_files(id) ON DELETE SET NULL;
CREATE INDEX IF NOT EXISTS result_duplicates_by_nic ON result_items(nic,file_id) WHERE status<>'invalid';
CREATE INDEX IF NOT EXISTS result_saved_nic ON result_items(nic,file_id) WHERE status='complete';
CREATE TABLE IF NOT EXISTS result_audit (
    id BIGSERIAL PRIMARY KEY,
    occurred_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    file_id UUID,
    filename TEXT,
    detail TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS result_audit_file ON result_audit(file_id,id DESC);

CREATE TABLE IF NOT EXISTS result_nonecap_worker_keys (
    sid TEXT NOT NULL REFERENCES result_sessions(sid) ON DELETE CASCADE,
    worker_id TEXT NOT NULL,
    encrypted_key TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY(sid, worker_id)
);

CREATE TABLE IF NOT EXISTS result_nonecap_key_pool (
    id UUID PRIMARY KEY,
    label TEXT NOT NULL DEFAULT '',
    encrypted_key TEXT NOT NULL,
    enabled BOOLEAN NOT NULL DEFAULT TRUE,
    last_error TEXT NOT NULL DEFAULT '',
    cooldown_until TIMESTAMPTZ,
    usage_count BIGINT NOT NULL DEFAULT 0,
    last_used_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS result_items_available_idx
    ON result_items(file_id, status, position)
    WHERE status IN ('pending','partial','error');
