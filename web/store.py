from __future__ import annotations

import base64
import hashlib
import hmac
import os
import threading
from contextlib import contextmanager
from cryptography.fernet import Fernet, InvalidToken
from pathlib import Path
from uuid import UUID, uuid4

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from web import streams, history
from web.core import COLUMNS, TEMPLATE_RESULTS, valid_nic, without_invalid_note
from web.monitoring import MonitoringStore

LEASE_SECONDS = 300
SCHEMA = Path(__file__).with_name('schema.sql').read_text()


# Do not erase legacy names from a production database shared with a preview.
RETIRE_ASSIGNMENTS = """
DO $migration$
BEGIN
    IF EXISTS (SELECT 1 FROM information_schema.tables
               WHERE table_schema=current_schema() AND table_name='result_file_staff') THEN
        DELETE FROM result_audit WHERE action='Staff assigned';
        DROP TABLE result_file_staff;
    END IF;
END
$migration$;
"""


def _fernet():
    raw = '\0'.join(os.environ.get(k, '') for k in ('SESSION_SECRET', 'APP_PASSWORD', 'ADMIN_PASSWORD', 'SUPERADMIN_PASSWORD'))
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(('nonecap-key-v1\0' + raw).encode()).digest()))


def api_key_fingerprint(api_key: str | None) -> str | None:
    if not isinstance(api_key, str):
        return None
    key = api_key.strip()
    if not key:
        return None
    raw = '\0'.join(os.environ.get(k, '') for k in ('SESSION_SECRET', 'APP_PASSWORD', 'ADMIN_PASSWORD', 'SUPERADMIN_PASSWORD'))
    secret = hashlib.sha256(('nonecap-key-id-v1\0' + raw).encode()).digest()
    return hmac.new(secret, key.encode(), hashlib.sha256).hexdigest()


class StorageNotConfigured(Exception):
    pass


class MissingFile(Exception):
    pass


class RunBusy(Exception):
    def __init__(self, message: str = 'This file is already running. Wait for it to finish or stop before starting another run.',
                 *, reason: str = 'file_busy'):
        self.message = message
        self.reason = reason
        super().__init__(message)


class LeaseLost(Exception):
    pass


def clean_data(nic: str, data: dict | None = None):
    data = data or {}
    columns = [*COLUMNS, 'Index Number'] if 'Index Number' in data else COLUMNS
    if 'Subject 1' in data:
        columns = (*streams.FIELDS, 'Subject Stream', 'Result Note', '_defaults')
        if '_csv_district' in data:
            columns = (*columns, '_csv_district')
        if '_defaults' not in data:
            # Rows imported before subject overrides had no source metadata.
            defaults = streams.DEFAULT_SUBJECTS.get(data.get('Subject Stream'), ())
            slots = ''.join(str(i) for i, label in enumerate(defaults, 1)
                            if data.get(f'Subject {i}') == label and not data.get(f'Mark {i}'))
            data = {**data, '_defaults': slots}
    return {column: nic if column == 'NIC' else str(data.get(column) or '').strip()[:32000] for column in columns}


def required_fields(data):
    if 'Subject 1' in data:
        return (*streams.RESULT_FIELDS, 'Student Name', 'Subject 1', 'Subject 2', 'Subject Stream')
    return TEMPLATE_RESULTS if 'Index Number' in data else COLUMNS[1:]


def _is_empty_official_result(data):
    """Official service returned candidate info with '-' placeholders for stream/ranks/Z-score."""
    return (
        bool(data.get('Student Name'))
        and bool(data.get('Index Number'))
        and data.get('Subject Stream') == '-'
        and data.get('District Rank') == '-'
        and data.get('Island Rank') == '-'
        and data.get('Z-Score') == '-'
    )


def data_status(data):
    fields = required_fields(data)
    if (
        (streams.no_ict(data) and data.get('Subject Stream'))
        or _is_empty_official_result(data)
        or all(data.get(column) for column in fields)
    ):
        return 'complete'
    progress = streams.RESULT_FIELDS if 'Subject 1' in data else fields
    # A supplied district is roster data, not a saved exam result.
    return 'partial' if any(data.get(column) for column in progress
                            if column != 'District' or not data.get('_csv_district')) else 'pending'


# Both claim paths run under the reservation advisory lock. A duplicate
# stays pending until the other file releases it or supplies a saved result.
AVAILABLE_ITEM = """
    file_id=%s AND status IN ('pending','partial','error')
    AND NOT needs_review AND next_attempt_at<=clock_timestamp()
    AND (lease_until IS NULL OR lease_until<=clock_timestamp())
    AND NOT EXISTS (
        SELECT 1 FROM result_items other
        JOIN result_files source ON source.id=other.file_id
        JOIN result_files target ON target.id=result_items.file_id
        WHERE other.nic=result_items.nic AND other.file_id<>result_items.file_id
          AND source.exam_year=target.exam_year AND source.deleted_at IS NULL
          AND other.lease_until>clock_timestamp()
    )
"""


FILE_SUMMARY = '''
SELECT f.id,f.name,f.exam_year,f.blob_removed_at,
    count(i.reused_from)::int AS reused,
    count(*) FILTER (WHERE i.status<>'invalid' AND EXISTS (
        SELECT 1 FROM result_items d JOIN result_files df ON df.id=d.file_id
        WHERE d.nic=i.nic AND d.file_id<>f.id AND df.exam_year=f.exam_year
        AND df.deleted_at IS NULL AND d.status<>'invalid'))::int AS duplicates,
    f.has_title_row,f.revision,f.excel_revision,f.created_at,
    EXISTS(SELECT 1 FROM result_onedrive_files l WHERE l.file_id=f.id) AS onedrive_linked,
    EXISTS(SELECT 1 FROM result_onedrive_files l JOIN result_onedrive_connections c ON c.id=l.connection_id
        WHERE l.file_id=f.id AND c.provider='rclone') AS onedrive_connected,
    NOT EXISTS(SELECT 1 FROM result_onedrive_files l WHERE l.file_id=f.id AND
       (l.connection_id IS NULL OR l.synced_revision<f.revision OR l.sync_error<>'')) AS onedrive_synced,
    (SELECT l.sync_retry_at FROM result_onedrive_files l WHERE l.file_id=f.id) AS onedrive_retry_at,
    count(*) FILTER (WHERE i.needs_review)::int AS review,
    count(i.id)::int AS total,
    count(*) FILTER (WHERE i.status='complete')::int AS complete,
    count(*) FILTER (WHERE i.status='invalid')::int AS invalid,
    count(*) FILTER (WHERE i.status='partial')::int AS partial,
    count(*) FILTER (WHERE i.status='error')::int AS errors,
    count(*) FILTER (WHERE i.status IN ('pending','partial','error'))::int AS remaining,
    count(*) FILTER (WHERE i.lease_until>clock_timestamp())::int AS active
FROM result_files f JOIN result_items i ON i.file_id=f.id WHERE f.deleted_at IS NULL
'''


def public_file(row):
    row = dict(row)
    row['id'] = str(row['id'])
    row['done'] = row['complete'] + row['invalid']
    row['status'] = 'complete' if not row['remaining'] else 'partial' if row['done'] or row['partial'] else 'incomplete'
    row['excel_synced'] = bool(row.get('blob_removed_at')) or row['excel_revision'] >= row['revision']
    return row


def public_item(row):
    if row is None:
        return None
    return {'id': str(row['id']), 'nic': row['data'].get('NIC', row['nic']), 'values': row['data'],
            'status': row['status'], 'note': row['note'], 'needs_review': row.get('needs_review', False),
            'lease_token': str(row['lease_token']) if row.get('lease_token') else None,
            'lease_until': row.get('lease_until')}


class PostgresStore(MonitoringStore):
    def __init__(self, dsn=None):
        self._dsn = dsn
        self._initialized = False
        self._init_lock = threading.Lock()

    @property
    def dsn(self):
        value = self._dsn or os.environ.get('DATABASE_URL')
        if not value:
            raise StorageNotConfigured('Set DATABASE_URL.')
        return value

    def connect(self):
        return psycopg.connect(self.dsn, connect_timeout=10, row_factory=dict_row,
                               prepare_threshold=None, application_name='results-desk')

    def initialize(self):
        if self._initialized:
            return
        with self._init_lock:
            if self._initialized:
                return
            with self.connect() as conn:
                conn.execute('SELECT pg_advisory_xact_lock(7639041202671)')
                conn.execute(SCHEMA, prepare=False)
                conn.execute("DELETE FROM result_microsoft_flows WHERE expires_at<=now()")
                conn.execute("DELETE FROM result_sessions WHERE (signed_out OR expires_at<=now()) AND last_seen<now()-interval '7 days'")
                if os.getenv('VERCEL_ENV') != 'preview':
                    conn.execute(RETIRE_ASSIGNMENTS, prepare=False)
                conn.execute("""UPDATE result_items
                    SET status='complete', needs_review=FALSE,
                        note=CASE
                            WHEN COALESCE(data->>'ICT Grade', '') = ''
                             AND COALESCE(data->>'Mark 1', '') = ''
                             AND COALESCE(data->>'Mark 2', '') = ''
                            THEN 'No subjects returned'
                            ELSE COALESCE(NULLIF(data->>'Result Note', ''), 'Incomplete official result')
                        END,
                        lease_owner=NULL, lease_token=NULL, lease_until=NULL
                    WHERE status='partial' AND lease_owner IS NULL
                      AND COALESCE(data->>'Student Name', '') <> ''
                      AND COALESCE(data->>'Index Number', '') <> ''
                      AND data->>'Subject Stream' = '-'
                      AND data->>'District Rank' = '-'
                      AND data->>'Island Rank' = '-'
                      AND data->>'Z-Score' = '-'""")
            self._initialized = True

    @contextmanager
    def transaction(self, snapshot=False):
        self.initialize()
        with self.connect() as conn:
            if snapshot:
                conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
            yield conn

    def create_file(self, file_id, name, year, source, records, *, has_title_row=True):
        # A unique item for each NIC prevents duplicate rows being handed to
        # different workers. The original row order is retained separately.
        items = {}
        invalid_ids = set()
        row_keys = []
        for position, record in enumerate(records):
            # Missing NICs identify separate students. Keep this internal join key
            # out of the workbook and the public result data.
            nic = record['NIC'] or f'missing-row-{position}'
            row_keys.append(nic)
            if record.get('_invalid') or not valid_nic(record['NIC']):
                invalid_ids.add(nic)
            data = clean_data(record['NIC'], record)
            if nic in items:
                existing = items[nic]['data']
                if 'Subject 1' in data:
                    streams.fill_results(existing, data)
                else:
                    existing.update({k: v for k, v in data.items() if v})
            else:
                items[nic] = {'id': uuid4(), 'position': position, 'data': data}
        with self.transaction() as conn:
            conn.execute('INSERT INTO result_files(id,name,exam_year,source_url,source_path,has_title_row) VALUES (%s,%s,%s,%s,%s,%s)',
                         (file_id, name, year, source['url'], source['pathname'], has_title_row))
            history.log(conn, 'Upload', file_id, year)
            with conn.cursor() as cur:
                cur.executemany('''INSERT INTO result_items(id,file_id,nic,position,data,status,note)
                    VALUES (%s,%s,%s,%s,%s,%s,%s)''',
                    [(item['id'], file_id, nic, item['position'], Jsonb(item['data']),
                      'invalid' if nic in invalid_ids else data_status(item['data']),
                      'Invalid NIC.' if nic in invalid_ids else item['data'].get('Result Note', '')) for nic, item in items.items()])
                cur.executemany('INSERT INTO result_file_rows(file_id,ordinal,nic) VALUES (%s,%s,%s)',
                                [(file_id, i, key) for i, key in enumerate(row_keys)])
            history.reuse(conn, file_id)
            # A failed summary read must roll back the upload before the caller
            # removes its Blob. Never report a committed import as failed.
            return public_file(conn.execute(FILE_SUMMARY + ' AND f.id=%s GROUP BY f.id', (file_id,)).fetchone())

    def delete_file(self, file_id, remove_blobs):
        # Use the same file lock as publishing. Remove Blob objects before
        # deleting the metadata so failed cleanup can be retried by an admin.
        with self.transaction() as conn:
            file = conn.execute('SELECT * FROM result_files WHERE deleted_at IS NULL AND id=%s FOR UPDATE', (file_id,)).fetchone()
            if not file:
                raise MissingFile
            paths = list(dict.fromkeys(path for path in (file['source_path'], file['excel_path']) if path))
            remove_blobs(file_id, paths)
            # Foreign keys cascade to results, row mappings and active leases.
            conn.execute('DELETE FROM result_files WHERE deleted_at IS NULL AND id=%s', (file_id,))

    def list_files(self, admin=False, completed=False):
        with self.transaction() as conn:
            query = FILE_SUMMARY + ' GROUP BY f.id '
            if completed:
                query += " HAVING count(*) FILTER (WHERE i.status IN ('pending','partial','error'))=0 "
            elif not admin:
                query += " HAVING count(*) FILTER (WHERE i.status IN ('pending','partial','error'))>0 "
            rows = conn.execute(query + ' ORDER BY f.created_at DESC').fetchall()
        return [public_file(row) for row in rows]

    def get_file(self, file_id):
        with self.transaction() as conn:
            row = conn.execute(FILE_SUMMARY + ' AND f.id=%s GROUP BY f.id', (file_id,)).fetchone()
        if not row:
            raise MissingFile
        return public_file(row)

    def rows(self, file_id, offset=0, limit=50, view='all', search=''):
        with self.transaction(snapshot=True) as conn:
            if not conn.execute('SELECT 1 FROM result_files WHERE id=%s AND deleted_at IS NULL', (file_id,)).fetchone():
                raise MissingFile
            filters = {
                'all': '',
                'complete': " AND status='complete'",
                'partial': " AND status='partial'",
                'pending': " AND status='pending'",
                'invalid': " AND status='invalid'",
                'error': " AND status='error'",
                'review': " AND needs_review",
                'saved': """ AND EXISTS (
                    SELECT 1 FROM jsonb_each_text(
                        CASE WHEN data ? 'Subject 1'
                             THEN data - 'NIC' - 'Student Name' - 'Subject Stream' - 'Subject 1' - 'Subject 2' - '_defaults' - '_csv_district'
                             WHEN data ? 'Index Number' THEN data - 'NIC' - 'Student Name'
                             ELSE data - 'NIC' END
                    ) AS field WHERE field.value<>''
                        AND (field.key <> 'District' OR COALESCE(data->>'_csv_district', '') = '')
                )""",
            }
            condition = filters[view]
            params = [file_id]
            term = (search or '').strip()
            if term:
                escaped = term.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
                pattern = f'%{escaped}%'
                condition += " AND (nic ILIKE %s ESCAPE '\\' OR COALESCE(data->>'Student Name','') ILIKE %s ESCAPE '\\')"
                params.extend([pattern, pattern])
            params.extend([limit, offset])
            rows = conn.execute('SELECT id,nic,data,status,note,needs_review FROM result_items WHERE file_id=%s' +
                                condition + ' ORDER BY position LIMIT %s OFFSET %s', params).fetchall()
        return [public_item(row) for row in rows]

    def retry_items(self, file_id, item_id=None):
        with self.transaction() as conn:
            if not conn.execute('SELECT id FROM result_files WHERE deleted_at IS NULL AND id=%s FOR UPDATE', (file_id,)).fetchone():
                raise MissingFile
            # Never revoke a live assignment or queue a blank/malformed ID.
            query = '''SELECT id, data FROM result_items WHERE file_id=%s
                AND status<>'complete' AND (status IN ('invalid','error') OR needs_review)
                AND (lease_until IS NULL OR lease_until<=clock_timestamp())'''
            params = [file_id]
            if item_id is not None:
                query += ' AND id=%s'
                params.append(item_id)
            rows = [r for r in conn.execute(query + ' FOR UPDATE', params)
                    if valid_nic(r['data'].get('NIC', ''))]
            if not rows:
                return 0
            for row in rows:
                if 'Result Note' in row['data']:
                    row['data']['Result Note'] = without_invalid_note(row['data']['Result Note'])
                next_status = data_status(row['data'])
                if next_status == 'complete':
                    next_status = 'partial'
                conn.execute(
                    """UPDATE result_items
                       SET data=%s, status=%s, note='', needs_review=FALSE, next_attempt_at=clock_timestamp(),
                           lease_owner=NULL, lease_token=NULL, lease_until=NULL
                       WHERE id=%s AND file_id=%s""",
                    (Jsonb(row['data']), next_status, row['id'], file_id),
                )
            conn.execute('UPDATE result_files SET revision=revision+1 WHERE id=%s', (file_id,))
            label = f'Retried {len(rows)} review or invalid row' + ('' if len(rows) == 1 else 's')
            history.log(conn, 'Retry', file_id, label)
            return len(rows)

    @staticmethod
    def _check_run_key(conn, file_id, worker, key_hash):
        # Called under the same transaction lock as key changes. Recheck the
        # session here in case its credential changed after request validation.
        common = api_key_fingerprint(os.environ.get('NONECAP_API') or os.environ.get('NONECAP_API_KEY'))
        if not key_hash or key_hash == common:
            # Do not silently move an active personal run to a shared credential.
            if conn.execute('''SELECT 1 FROM result_active_run
                    WHERE file_id=%s AND worker=%s AND key_hash IS NOT NULL
                    AND key_hash IS DISTINCT FROM %s''', (file_id, worker, common)).fetchone():
                raise RunBusy('Stop the current run before changing keys.', reason='key_busy')
            key_hash = None
        else:
            sid, _, tab_worker = worker.partition(':')
            saved = PostgresStore._read_key(conn, sid, tab_worker or None)
            if api_key_fingerprint(saved) != key_hash:
                raise RunBusy('Your API key changed. Reopen the file.', reason='key_busy')

        # Allow the common key alongside distinct personal keys, while blocking
        # two files from using the same key (including two common-key runs).
        if key_hash is None:
            conflict = conn.execute('''SELECT 1 FROM result_active_run WHERE file_id<>%s
                    AND (key_hash IS NULL OR key_hash=%s)
                    LIMIT 1''', (file_id, common)).fetchone()
        else:
            conflict = conn.execute('''SELECT 1 FROM result_active_run WHERE file_id<>%s
                    AND key_hash=%s
                    LIMIT 1''', (file_id, key_hash)).fetchone()
        if conflict:
            raise RunBusy('This API key is already running another file. Use a different API key.',
                          reason='key_busy')
        if conn.execute('''SELECT 1 FROM result_items i WHERE i.file_id<>%s
                AND i.lease_owner IS NOT NULL AND i.lease_until>clock_timestamp()
                AND NOT EXISTS (SELECT 1 FROM result_active_run r WHERE r.file_id=i.file_id)
                LIMIT 1''', (file_id,)).fetchone():
            raise RunBusy('Another file still has an active assignment.')
        return key_hash

    @staticmethod
    def _reserve_run(conn, file_id, worker, key_hash=None):
        # Serialize run reservations briefly so multi-file and per-key checks
        # never race or deadlock across application instances.
        conn.execute('SELECT pg_advisory_xact_lock(7639041202672)')
        if not conn.execute('SELECT 1 FROM result_files WHERE deleted_at IS NULL AND id=%s FOR UPDATE', (file_id,)).fetchone():
            raise MissingFile
        conn.execute('DELETE FROM result_active_run WHERE expires_at<=clock_timestamp()')
        conn.execute('''UPDATE result_items SET lease_owner=NULL,lease_token=NULL,lease_until=NULL
                        WHERE lease_owner IS NOT NULL AND lease_until<=clock_timestamp()''')
        if conn.execute('SELECT 1 FROM result_active_run WHERE file_id=%s AND worker<>%s',
                        (file_id, worker)).fetchone():
            raise RunBusy('This file is already running in another session or tab.', reason='file_busy')
        if conn.execute('SELECT 1 FROM result_active_run WHERE worker=%s AND file_id<>%s',
                        (worker, file_id)).fetchone():
            raise RunBusy('This tab is already running another file. Stop it first.', reason='worker_busy')
        key_hash = PostgresStore._check_run_key(conn, file_id, worker, key_hash)
        # Respect outstanding assignments from before the migration. Also reject
        # a second start while this tab has a batch in flight.
        batch_prefix = worker + ':batch:'
        if conn.execute('''SELECT 1 FROM result_items WHERE file_id=%s AND lease_owner IS NOT NULL
                AND lease_until>clock_timestamp() AND lease_owner<>%s LIMIT 1''',
                (file_id, worker)).fetchone():
            if conn.execute('''SELECT 1 FROM result_items WHERE file_id=%s AND lease_owner IS NOT NULL
                    AND lease_until>clock_timestamp() AND starts_with(lease_owner,%s) LIMIT 1''',
                    (file_id, batch_prefix)).fetchone():
                raise RunBusy('A batch is already running on this file.', reason='batch_busy')
            raise RunBusy('This file is already running in another session or tab.', reason='file_busy')
        if conn.execute('''SELECT 1 FROM result_items WHERE file_id<>%s AND lease_owner IS NOT NULL
                AND lease_until>clock_timestamp() AND (lease_owner=%s OR starts_with(lease_owner,%s)) LIMIT 1''',
                (file_id, worker, batch_prefix)).fetchone():
            raise RunBusy('This tab is already running another file. Stop it first.', reason='worker_busy')
        conn.execute('''INSERT INTO result_active_run (file_id,worker,key_hash,expires_at)
            VALUES (%s,%s,%s,clock_timestamp()+(%s * interval '1 second'))
            ON CONFLICT (file_id) DO UPDATE SET worker=excluded.worker,
                id=NULL, key_hash=excluded.key_hash,
                expires_at=excluded.expires_at''',
            (file_id, worker, key_hash, LEASE_SECONDS))

    @staticmethod
    def _renew_run(conn, file_id, owner, key_hash=None):
        worker = owner.partition(':batch:')[0]
        if key_hash is not None:
            conn.execute('SELECT pg_advisory_xact_lock(7639041202672)')
            conn.execute('DELETE FROM result_active_run WHERE expires_at<=clock_timestamp()')
            key_hash = PostgresStore._check_run_key(conn, file_id, worker, key_hash)
            if not conn.execute('''UPDATE result_active_run
                    SET id=NULL,key_hash=%s,expires_at=clock_timestamp()+(%s * interval '1 second')
                    WHERE file_id=%s AND worker=%s AND expires_at>clock_timestamp()
                    RETURNING file_id''', (key_hash, LEASE_SECONDS, file_id, worker)).fetchone():
                raise LeaseLost
            return
        if not conn.execute('''UPDATE result_active_run
                SET expires_at=clock_timestamp()+(%s * interval '1 second')
                WHERE file_id=%s AND worker=%s AND expires_at>clock_timestamp()
                RETURNING file_id''', (LEASE_SECONDS, file_id, worker)).fetchone():
            raise LeaseLost

    def stop_run(self, file_id, worker):
        with self.transaction() as conn:
            stopped = conn.execute('''DELETE FROM result_active_run
                WHERE file_id=%s AND worker=%s RETURNING file_id''', (file_id, worker)).fetchone()
            if stopped:
                conn.execute('''UPDATE result_items SET lease_owner=NULL,lease_token=NULL,lease_until=NULL
                    WHERE file_id=%s AND (lease_owner=%s OR starts_with(lease_owner,%s))''',
                    (file_id, worker, worker + ':batch:'))
            return bool(stopped)

    def claim(self, file_id, owner, *, key_hash=None):
        with self.transaction() as conn:
            self._reserve_run(conn, file_id, owner, key_hash=key_hash)
            history.reuse(conn,file_id,owner=owner)
            current = conn.execute('''SELECT * FROM result_items WHERE file_id=%s AND lease_owner=%s
                AND lease_until>clock_timestamp() FOR UPDATE''', (file_id, owner)).fetchone()
            if current:
                return public_item(current)
            token = uuid4()
            row = conn.execute(f'''WITH next_item AS (
                SELECT id FROM result_items WHERE {AVAILABLE_ITEM}
                ORDER BY CASE status WHEN 'pending' THEN 0 WHEN 'error' THEN 1 ELSE 2 END,position
                FOR UPDATE SKIP LOCKED LIMIT 1
            ) UPDATE result_items i SET lease_owner=%s,lease_token=%s,
                lease_until=clock_timestamp()+(%s * interval '1 second')
              FROM next_item n WHERE i.id=n.id RETURNING i.*''',
              (file_id, owner, token, LEASE_SECONDS)).fetchone()
            if not row:
                conn.execute('DELETE FROM result_active_run WHERE file_id=%s AND worker=%s', (file_id, owner))
            return public_item(row)

    def claim_batch(self, file_id, owner_prefix, count=5, *, item_id=None, lease_token=None, key_hash=None):
        """Claim up to ``count`` available NICs for concurrent processing."""
        count = max(1, min(int(count), 150))
        with self.transaction() as conn:
            self._reserve_run(conn, file_id, owner_prefix, key_hash=key_hash)
            claimed = []
            if item_id is not None and lease_token is not None:
                current = conn.execute('''UPDATE result_items SET lease_until=clock_timestamp()+(%s * interval '1 second')
                    WHERE id=%s AND file_id=%s AND lease_owner=%s AND lease_token=%s
                      AND lease_until>clock_timestamp() RETURNING *''',
                    (LEASE_SECONDS, item_id, file_id, owner_prefix, lease_token)).fetchone()
                if not current:
                    raise LeaseLost
                claimed.append({**public_item(current), 'lease_owner': current['lease_owner']})
            elif item_id is None:
                current = conn.execute('''UPDATE result_items SET lease_until=clock_timestamp()+(%s * interval '1 second')
                    WHERE file_id=%s AND lease_owner=%s AND lease_until>clock_timestamp() RETURNING *''',
                    (LEASE_SECONDS, file_id, owner_prefix)).fetchone()
                if current:
                    claimed.append({**public_item(current), 'lease_owner': current['lease_owner']})
            reused=history.reuse(conn,file_id,owner=owner_prefix)
            if reused:
                claimed=[item for item in claimed if UUID(item['id']) not in reused]
            needed = count - len(claimed)
            if needed > 0:
                candidates = conn.execute(f'''SELECT id FROM result_items
                    WHERE {AVAILABLE_ITEM}
                    ORDER BY CASE status WHEN 'pending' THEN 0 WHEN 'error' THEN 1 ELSE 2 END, position
                    FOR UPDATE SKIP LOCKED LIMIT %s''', (file_id, needed)).fetchall()
                for candidate in candidates:
                    slot_owner = f'{owner_prefix}:batch:{uuid4().hex[:12]}'
                    slot_token = uuid4()
                    row = conn.execute('''UPDATE result_items
                        SET lease_owner=%s,lease_token=%s,lease_until=clock_timestamp()+(%s * interval '1 second')
                        WHERE id=%s RETURNING *''',
                        (slot_owner, slot_token, LEASE_SECONDS, candidate['id'])).fetchone()
                    if row:
                        claimed.append({**public_item(row), 'lease_owner': row['lease_owner']})
            if not claimed:
                conn.execute('DELETE FROM result_active_run WHERE file_id=%s AND worker=%s', (file_id, owner_prefix))
            return claimed

    def lease(self, file_id, item_id, owner, token, *, key_hash=None, check_saved=False):
        with self.transaction() as conn:
            if check_saved:
                conn.execute('SELECT pg_advisory_xact_lock(7639041202672)')
                if not conn.execute('SELECT 1 FROM result_files WHERE deleted_at IS NULL AND id=%s FOR UPDATE',
                                    (file_id,)).fetchone():
                    raise MissingFile
            self._renew_run(conn, file_id, owner, key_hash=key_hash)
            row = conn.execute('''UPDATE result_items SET lease_until=clock_timestamp()+(%s * interval '1 second')
                WHERE id=%s AND file_id=%s AND lease_owner=%s AND lease_token=%s
                    AND lease_until>clock_timestamp() RETURNING *''',
                (LEASE_SECONDS, item_id, file_id, owner, token)).fetchone()
            if not row:
                raise LeaseLost
            if check_saved and history.reuse(conn,file_id,owner=owner,item_id=item_id):
                row=conn.execute('SELECT * FROM result_items WHERE id=%s',(item_id,)).fetchone()
                conn.execute("""DELETE FROM result_active_run WHERE file_id=%s AND NOT EXISTS
                    (SELECT 1 FROM result_items WHERE file_id=%s AND status IN ('pending','partial','error'))""",
                    (file_id,file_id))
            return public_item(row)

    def release(self, file_id, item_id, owner, token, defer=False):
        with self.transaction() as conn:
            row = conn.execute('''UPDATE result_items SET lease_owner=NULL,lease_token=NULL,lease_until=NULL,
                next_attempt_at=CASE WHEN %s THEN clock_timestamp()+interval '30 seconds' ELSE next_attempt_at END
                WHERE id=%s AND file_id=%s AND lease_owner=%s AND lease_token=%s RETURNING id''',
                (defer, item_id, file_id, owner, token)).fetchone()
            return bool(row)

    def release_session(self, session_id):
        with self.transaction() as conn:
            conn.execute('DELETE FROM result_active_run WHERE starts_with(worker,%s)', (session_id+':',))
            conn.execute('UPDATE result_items SET lease_owner=NULL,lease_token=NULL,lease_until=NULL WHERE starts_with(lease_owner,%s)',
                         (session_id+':',))

    def finish(self, file_id, item_id, owner, token, result=None, error=None, invalid=False):
        with self.transaction() as conn:
            # A claim must not see a lease disappear between checking for
            # saved results and reserving a duplicate in a different file.
            # Shared mode lets independent saves commit concurrently.
            conn.execute('SELECT pg_advisory_xact_lock_shared(7639041202672)')
            # File before item: match publishing/deletion and avoid deadlocks
            # with cascading deletes while a result is being saved.
            if not conn.execute('SELECT id FROM result_files WHERE deleted_at IS NULL AND id=%s FOR UPDATE', (file_id,)).fetchone():
                raise MissingFile
            self._renew_run(conn, file_id, owner)
            row = conn.execute('''SELECT * FROM result_items WHERE id=%s AND file_id=%s AND lease_owner=%s
                AND lease_token=%s AND lease_until>clock_timestamp() FOR UPDATE''',
                (item_id, file_id, owner, token)).fetchone()
            if not row:
                raise LeaseLost
            data = clean_data(row['nic'], row['data'])
            if result and 'Subject 1' in data:
                streams.fill_results(data, result)
            elif result:
                data.update({key: str(value).strip()[:32000] for key, value in result.items()
                             if key in data and key != 'NIC' and value is not None and str(value).strip()})
            status = 'invalid' if invalid else 'error' if error else data_status(data)
            if status == 'pending' and result:
                status = 'partial'
            fields = required_fields(data)
            note = 'Invalid NIC.' if invalid else error or ('Missing: ' + ', '.join(c for c in fields if not data[c]) if status=='partial' else '')
            if status == 'complete':
                if _is_empty_official_result(data) and not data.get('Result Note'):
                    no_marks = not data.get('ICT Grade') and not data.get('Mark 1') and not data.get('Mark 2')
                    note = 'No subjects returned' if no_marks else 'Incomplete official result'
                else:
                    note = data.get('Result Note', '')
            updated = conn.execute('''UPDATE result_items SET data=%s,status=%s,note=%s,attempts=attempts+1,
                lease_owner=NULL,lease_token=NULL,lease_until=NULL,
                needs_review=%s,next_attempt_at=clock_timestamp(),updated_at=clock_timestamp()
                WHERE id=%s RETURNING *''',
                (Jsonb(data), status, note, status in ('partial','error','pending'), item_id)).fetchone()
            conn.execute('UPDATE result_files SET revision=revision+1 WHERE id=%s', (file_id,))
            conn.execute('''DELETE FROM result_active_run WHERE file_id=%s AND NOT EXISTS (
                SELECT 1 FROM result_items WHERE file_id=%s AND status IN ('pending','partial','error')
            )''', (file_id, file_id))
            return public_item(updated)

    def get_nonecap_settings(self):
        with self.transaction() as conn:
            row = conn.execute(
                'SELECT nonecap_enabled, nonecap_user_keys_allowed, nonecap_common_key_allowed '
                'FROM result_settings WHERE id=1').fetchone()
        return dict(row) if row else {
            'nonecap_enabled': False,
            'nonecap_user_keys_allowed': False,
            'nonecap_common_key_allowed': False,
        }

    def set_nonecap_settings(self, enabled, user_keys_allowed, common_key_allowed=None):
        with self.transaction() as conn:
            if common_key_allowed is None:
                row = conn.execute(
                    'UPDATE result_settings SET nonecap_enabled=%s, nonecap_user_keys_allowed=%s WHERE id=1 '
                    'RETURNING nonecap_enabled, nonecap_user_keys_allowed, nonecap_common_key_allowed',
                    (enabled, user_keys_allowed)).fetchone()
            else:
                row = conn.execute(
                    'UPDATE result_settings SET nonecap_enabled=%s, nonecap_user_keys_allowed=%s, '
                    'nonecap_common_key_allowed=%s WHERE id=1 '
                    'RETURNING nonecap_enabled, nonecap_user_keys_allowed, nonecap_common_key_allowed',
                    (enabled, user_keys_allowed, common_key_allowed)).fetchone()
        return dict(row)

    @staticmethod
    def _guard_key_change(conn, sid, worker_id=None):
        conn.execute('SELECT pg_advisory_xact_lock(7639041202672)')
        if worker_id:
            target = f'{sid}:{worker_id}'
            if conn.execute('''SELECT 1 FROM result_active_run WHERE worker=%s
                    AND expires_at>clock_timestamp() LIMIT 1''', (target,)).fetchone():
                raise RunBusy('Stop your active file in this tab before changing or removing its API key.')
            conn.execute('''DELETE FROM result_active_run WHERE worker=%s
                            AND expires_at<=clock_timestamp()''', (target,))
            return
        if conn.execute('''SELECT 1 FROM result_active_run WHERE starts_with(worker,%s)
                AND expires_at>clock_timestamp() LIMIT 1''', (sid + ':',)).fetchone():
            raise RunBusy('Stop your active file before changing or removing your API key.')
        conn.execute('''DELETE FROM result_active_run WHERE starts_with(worker,%s)
                        AND expires_at<=clock_timestamp()''', (sid + ':',))

    def save_nonecap_key(self, sid, api_key, worker_id=None):
        encrypted = _fernet().encrypt(api_key.encode()).decode()
        with self.transaction() as conn:
            self._guard_key_change(conn, sid, worker_id=worker_id)
            # Serialize key creation against logout; never recreate a revoked credential.
            if not conn.execute('''SELECT 1 FROM result_sessions WHERE sid=%s
                AND NOT signed_out AND expires_at>now() FOR UPDATE''',(sid,)).fetchone():
                return False
            if worker_id:
                conn.execute(
                    'INSERT INTO result_nonecap_worker_keys(sid, worker_id, encrypted_key) VALUES (%s, %s, %s) '
                    'ON CONFLICT(sid, worker_id) DO UPDATE SET encrypted_key=excluded.encrypted_key, created_at=now()',
                    (sid, str(worker_id), encrypted))
            else:
                conn.execute(
                    'INSERT INTO result_nonecap_keys(sid, encrypted_key) VALUES (%s, %s) '
                    'ON CONFLICT(sid) DO UPDATE SET encrypted_key=excluded.encrypted_key, created_at=now()',
                    (sid, encrypted))
            return True

    def get_nonecap_key(self, sid, worker_id=None):
        with self.transaction() as conn:
            return self._read_key(conn, sid, worker_id=worker_id)

    @staticmethod
    def _read_key(conn, sid, worker_id=None):
        if worker_id:
            row = conn.execute('''SELECT k.encrypted_key FROM result_nonecap_worker_keys k
                    JOIN result_sessions s ON s.sid=k.sid WHERE s.sid=%s AND k.worker_id=%s
                    AND NOT s.signed_out AND s.expires_at>now()''', (sid, str(worker_id))).fetchone()
            if row:
                try:
                    return _fernet().decrypt(row['encrypted_key'].encode()).decode()
                except (InvalidToken, Exception):
                    return None
        row = conn.execute('''SELECT k.encrypted_key FROM result_nonecap_keys k
                JOIN result_sessions s ON s.sid=k.sid WHERE s.sid=%s
                AND NOT s.signed_out AND s.expires_at>now()''', (sid,)).fetchone()
        if not row:
            return None
        try:
            return _fernet().decrypt(row['encrypted_key'].encode()).decode()
        except (InvalidToken, Exception):
            return None

    def delete_nonecap_key(self, sid, worker_id=None):
        with self.transaction() as conn:
            self._guard_key_change(conn, sid, worker_id=worker_id)
            if worker_id:
                conn.execute('DELETE FROM result_nonecap_worker_keys WHERE sid=%s AND worker_id=%s', (sid, str(worker_id)))
            else:
                conn.execute('DELETE FROM result_nonecap_keys WHERE sid=%s', (sid,))

    def list_key_pool(self):
        with self.transaction() as conn:
            rows = conn.execute(
                '''SELECT id, label, encrypted_key, enabled, last_error, cooldown_until, usage_count, last_used_at, created_at
                   FROM result_nonecap_key_pool ORDER BY created_at ASC'''
            ).fetchall()
        out = []
        fernet = _fernet()
        for row in rows:
            suffix = ''
            try:
                raw = fernet.decrypt(row['encrypted_key'].encode()).decode()
                suffix = raw[-4:] if len(raw) >= 4 else ''
            except (InvalidToken, Exception):
                suffix = ''
            out.append({
                'id': str(row['id']),
                'label': row['label'],
                'enabled': bool(row['enabled']),
                'last_error': row['last_error'],
                'cooldown_until': row['cooldown_until'].isoformat() if row['cooldown_until'] else None,
                'usage_count': int(row['usage_count'] or 0),
                'last_used_at': row['last_used_at'].isoformat() if row['last_used_at'] else None,
                'key_suffix': suffix,
            })
        return out

    def add_pool_key(self, api_key, label=''):
        key_id = uuid4()
        encrypted = _fernet().encrypt(api_key.encode()).decode()
        clean_label = str(label or '').strip()[:80]
        with self.transaction() as conn:
            conn.execute(
                '''INSERT INTO result_nonecap_key_pool(id, label, encrypted_key, enabled)
                   VALUES (%s, %s, %s, TRUE)''',
                (key_id, clean_label, encrypted),
            )
        return {
            'id': str(key_id),
            'label': clean_label,
            'enabled': True,
            'last_error': '',
            'cooldown_until': None,
            'usage_count': 0,
            'last_used_at': None,
            'key_suffix': api_key[-4:] if len(api_key) >= 4 else '',
        }

    def update_pool_key(self, key_id, enabled):
        with self.transaction() as conn:
            row = conn.execute(
                '''UPDATE result_nonecap_key_pool
                   SET enabled=%s,
                       last_error=CASE WHEN %s THEN '' ELSE last_error END,
                       cooldown_until=CASE WHEN %s THEN NULL ELSE cooldown_until END
                   WHERE id=%s RETURNING id, label, enabled''',
                (bool(enabled), bool(enabled), bool(enabled), key_id),
            ).fetchone()
        return dict(row) if row else None

    def delete_pool_key(self, key_id):
        with self.transaction() as conn:
            row = conn.execute(
                'DELETE FROM result_nonecap_key_pool WHERE id=%s RETURNING id', (key_id,)
            ).fetchone()
        return bool(row)

    def pool_key_count(self):
        # Settings polling requires metadata only, never decrypted credentials.
        with self.transaction() as conn:
            row = conn.execute("""SELECT count(*) AS n FROM result_nonecap_key_pool
                WHERE enabled=TRUE AND (cooldown_until IS NULL OR cooldown_until<=clock_timestamp())""").fetchone()
        return int(row['n']) if row else 0

    def active_pool_keys(self):
        with self.transaction() as conn:
            rows = conn.execute(
                '''SELECT id, label, encrypted_key FROM result_nonecap_key_pool
                   WHERE enabled=TRUE AND (cooldown_until IS NULL OR cooldown_until<=clock_timestamp())
                   ORDER BY COALESCE(last_used_at, to_timestamp(0)) ASC, usage_count ASC'''
            ).fetchall()
        fernet = _fernet()
        keys = []
        for row in rows:
            try:
                raw = fernet.decrypt(row['encrypted_key'].encode()).decode().strip()
            except (InvalidToken, Exception):
                continue
            if raw:
                keys.append({'id': str(row['id']), 'label': row['label'], 'api_key': raw})
        return keys

    def record_pool_key_outcome(self, key_id, *, used=False, usage_inc=None, error='', cooldown_seconds=0, disable=False):
        inc = int(usage_inc) if usage_inc is not None else (1 if used else 0)
        mark_used = inc > 0
        with self.transaction() as conn:
            conn.execute(
                '''UPDATE result_nonecap_key_pool
                   SET usage_count = usage_count + %s,
                       last_used_at = CASE WHEN %s THEN clock_timestamp() ELSE last_used_at END,
                       last_error = CASE WHEN %s <> '' THEN %s ELSE last_error END,
                       cooldown_until = CASE WHEN %s > 0 THEN clock_timestamp() + (%s * interval '1 second') ELSE cooldown_until END,
                       enabled = CASE WHEN %s THEN FALSE ELSE enabled END
                   WHERE id=%s''',
                (inc, mark_used, error, error[:200], int(cooldown_seconds), int(cooldown_seconds), bool(disable), key_id),
            )

    def snapshot(self, file_id):
        with self.transaction(snapshot=True) as conn:
            file = conn.execute('SELECT * FROM result_files WHERE deleted_at IS NULL AND id=%s', (file_id,)).fetchone()
            if not file:
                raise MissingFile
            rows = conn.execute('''SELECT i.data, i.status FROM result_file_rows r JOIN result_items i
                ON i.file_id=r.file_id AND i.nic=r.nic WHERE r.file_id=%s ORDER BY r.ordinal''', (file_id,)).fetchall()
        return dict(file), [dict(row['data'], _invalid=True) if row['status']=='invalid' else row['data'] for row in rows]

    def metadata(self, file_id):
        with self.transaction() as conn:
            row = conn.execute('SELECT * FROM result_files WHERE deleted_at IS NULL AND id=%s', (file_id,)).fetchone()
        if not row:
            raise MissingFile
        return dict(row)

    @contextmanager
    def workbook_update(self, file_id, *, for_blob=False):
        # Keep the per-file lock until the Blob overwrite and metadata commit.
        # Other publishers wait here; result commits wait only during this save,
        # never while a person is completing CAPTCHA. Plain MVCC reads below
        # do not acquire item locks. Saves and deletion lock the file first.
        with self.transaction() as conn:
            file = conn.execute('SELECT * FROM result_files WHERE deleted_at IS NULL AND id=%s FOR UPDATE', (file_id,)).fetchone()
            if not file:
                raise MissingFile
            if for_blob and file.get('blob_removed_at'):
                # OneDrive may still need rows after Blob expiry.
                yield dict(file), [], conn
                return
            rows = conn.execute('''SELECT i.data, i.status FROM result_file_rows r JOIN result_items i
                ON i.file_id=r.file_id AND i.nic=r.nic WHERE r.file_id=%s ORDER BY r.ordinal''', (file_id,)).fetchall()
            yield dict(file), [dict(row['data'], _invalid=True) if row['status']=='invalid' else row['data'] for row in rows], conn

    def mark_workbook(self, conn, file_id, revision, blob):
        conn.execute('UPDATE result_files SET excel_revision=%s,excel_url=%s,excel_path=%s WHERE id=%s',
                     (revision, blob['url'], blob['pathname'], file_id))
