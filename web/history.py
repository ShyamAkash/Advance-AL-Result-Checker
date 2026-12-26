"""File lifecycle and reuse of previously saved results."""
import hashlib
from contextvars import ContextVar
from collections import defaultdict
from decimal import Decimal, InvalidOperation

from psycopg.types.json import Jsonb

from web import streams

actor = ContextVar('audit_actor', default='system')


def identity(session):
    label = hashlib.sha256(session['sid'].encode()).hexdigest()[:12]
    return session['role'] + ' / ' + label


def log(conn, action, file_id=None, detail=''):
    conn.execute('''INSERT INTO result_audit(actor,action,file_id,filename,detail)
        VALUES (%s,%s,%s,(SELECT name FROM result_files WHERE id=%s),%s)''',
        (actor.get(),action,file_id,file_id,detail))


def audit(store, action, files, detail=''):
    with store.transaction() as conn:
        for file_id in dict.fromkeys(files):
            log(conn, action, file_id, detail)


def recycle(store, file_id, restore=False):
    from web.store import MissingFile
    with store.transaction() as conn:
        conn.execute('SELECT pg_advisory_xact_lock(7639041202672)')
        row=conn.execute('SELECT deleted_at FROM result_files WHERE id=%s FOR UPDATE',(file_id,)).fetchone()
        if not row or (row['deleted_at'] is not None) != restore:
            raise MissingFile
        if restore:
            conn.execute('UPDATE result_files SET deleted_at=NULL WHERE id=%s',(file_id,))
        else:
            conn.execute('UPDATE result_files SET deleted_at=now() WHERE id=%s',(file_id,))
            conn.execute('DELETE FROM result_active_run WHERE file_id=%s',(file_id,))
            conn.execute('''UPDATE result_items SET lease_owner=NULL,lease_token=NULL,lease_until=NULL
                WHERE file_id=%s AND lease_owner IS NOT NULL''',(file_id,))
            conn.execute('UPDATE result_presence SET file_id=NULL WHERE file_id=%s',(file_id,))
        log(conn,'Restore' if restore else 'Delete',file_id)


def candidate(target, sources):
    """Only fill missing fields. Reject disagreement between saved exam records."""
    from web.store import data_status
    best = max(sources, key=lambda s:sum(bool(v) for v in s['saved'].values()))
    merged = target.copy()
    # Preserve the uploaded district. The other subject slots can be reversed.
    for field in ('Index Number','Island Rank','District Rank','Z-Score','ICT Grade','Subject Stream'):
        values=set()
        for record in [target]+[s['saved'] for s in sources]:
            v=record.get(field)
            if not v:
                continue
            if field=='Subject Stream':
                v=streams.stream_name(v) or v
            if field=='Z-Score':
                try:
                    v=str(Decimal(v).normalize())
                except InvalidOperation:
                    pass
            values.add(v.casefold())
        if len(values)>1:
            return None
    marks={}
    for record in [target]+[s['saved'] for s in sources]:
        for slot in (1,2):
            name=record.get(f'Subject {slot}')
            mark=record.get(f'Mark {slot}')
            if name and mark:
                key=streams.subject_label(name).casefold()
                if marks.setdefault(key,mark)!=mark:
                    return None
    records = [target]+[s['saved'] for s in sources]
    if len(marks)>2 or (any(streams.no_ict(r) for r in records) and any(r.get('ICT Grade') for r in records)):
        return None
    if 'Subject 1' in merged:
        streams.fill_results(merged,best['saved'])
    else:
        for key in merged:
            if not merged[key] and best['saved'].get(key):
                merged[key]=best['saved'][key]
    if data_status(merged)=='complete':
        return merged,best['source']


def reuse(conn,file_id,*,owner=None,item_id=None):
    """Caller holds the target file lock. Never copy another worker's assignment."""
    params=[file_id,owner]
    restriction=''
    if item_id is not None:
        restriction=' AND t.id=%s'
        params.append(item_id)
    rows=conn.execute("""SELECT t.id,t.data,s.data AS saved,s.file_id AS source
        FROM result_items t JOIN result_files f ON f.id=t.file_id
        JOIN result_items s ON s.nic=t.nic AND s.file_id<>t.file_id AND s.status='complete'
        JOIN result_files sf ON sf.id=s.file_id AND sf.exam_year=f.exam_year
        WHERE t.file_id=%s AND t.status IN ('pending','partial','error')
          AND (t.lease_owner IS NULL OR t.lease_owner=%s)
          AND sf.deleted_at IS NULL AND f.deleted_at IS NULL
          AND s.reused_from IS NULL""" +restriction+
        ' ORDER BY t.id,s.updated_at DESC,s.file_id',params).fetchall()
    groups=defaultdict(list)
    for row in rows:
        groups[row['id']].append(row)
    updates=[]
    for key, sources in groups.items():
        match=candidate(sources[0]['data'],sources)
        if match:
            data,origin=match
            updates.append((Jsonb(data),data.get('Result Note',''),origin,key))
    if updates:
        with conn.cursor() as cur:
            cur.executemany("""UPDATE result_items SET status='complete',needs_review=FALSE,data=%s,note=%s,
                reused_from=%s,lease_owner=NULL,lease_until=NULL,lease_token=NULL,updated_at=now()
                WHERE id=%s""",updates)
        conn.execute('UPDATE result_files SET revision=revision+1 WHERE id=%s',(file_id,))
        log(conn,'Reuse',file_id,str(len(updates))+' records')
    return {u[-1] for u in updates}


class CleanupFailed(Exception):
    pass


def _remove_objects(blobs, file_id, file):
    paths = {file['source_path'], file['excel_path']} - {None, ''}
    prefixes = (f'uploads/{file_id}/', f'results/{file_id}/')
    if not all(path.startswith(prefixes) and '..' not in path.split('/') for path in paths):
        raise ValueError('Unexpected storage path')
    blobs.delete_file(file_id, sorted(paths))


def purge(store, blobs, file_id):
    """Serialize with restore, cleanup and workbook updates. Retain the audit trail."""
    from web.store import MissingFile
    with store.transaction() as conn:
        file = conn.execute('''SELECT source_path, excel_path, blob_removed_at FROM result_files
            WHERE id=%s AND deleted_at IS NOT NULL FOR UPDATE''', (file_id,)).fetchone()
        if not file:
            raise MissingFile
        if file['blob_removed_at'] is None:
            try:
                _remove_objects(blobs, file_id, file)
            except Exception as exc:
                raise CleanupFailed from exc
        log(conn, 'Permanent delete', file_id)
        conn.execute('DELETE FROM result_files WHERE id=%s AND deleted_at IS NOT NULL', (file_id,))


def expire(store, blobs, file_id):
    """Coordinate cleanup with workbook writers. Never delete an unowned path."""
    with store.transaction() as conn:
        file=conn.execute('''SELECT source_path,excel_path FROM result_files
            WHERE id=%s AND blob_removed_at IS NULL AND cleanup_due<=clock_timestamp()
            AND EXISTS (SELECT 1 FROM result_file_rows WHERE file_id=result_files.id)
            FOR UPDATE''',(file_id,)).fetchone()
        if not file:
            return False
        if conn.execute('''SELECT 1 FROM result_items i WHERE i.file_id=%s
                AND NOT EXISTS (SELECT 1 FROM result_file_rows r
                    WHERE r.file_id=i.file_id AND r.nic=i.nic) LIMIT 1''',(file_id,)).fetchone():
            raise ValueError('Missing database row mapping')
        _remove_objects(blobs, file_id, file)
        conn.execute("""UPDATE result_files SET blob_removed_at=now(),source_url='',source_path='',
            excel_url=NULL,excel_path=NULL,excel_revision=revision WHERE id=%s""",(file_id,))
        log(conn,'Blob expired',file_id)
        return True
