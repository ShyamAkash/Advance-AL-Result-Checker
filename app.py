from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import io
import json
import os
import secrets
import time
from pathlib import Path
from typing import Literal
from urllib.parse import quote
from uuid import UUID, uuid4

import psycopg
from fastapi import BackgroundTasks, Depends, FastAPI, File, Form, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, StrictBool
from starlette.concurrency import run_in_threadpool

from web import csv_results, reports, history, cleanup
from web.blobs import VercelBlobs, XLSX_TYPE, XLSM_TYPE
from web.core import COLUMNS, MAX_ROWS, MAX_UPLOAD_BYTES, SUBJECT, update_workbook, import_workbook, valid_nic, template_layout
from web.official import OfficialError, OfficialTimeout, fetch_official
from web.nonecap import solve_nonecap, NonecapError
from web import rclone_drive as onedrive
from web.store import LeaseLost, MissingFile, PostgresStore, RunBusy, StorageNotConfigured, api_key_fingerprint

ROOT = Path(__file__).parent
MANUAL_LOOKUP_TIMEOUT_SECONDS = 25
PUBLIC_SITE_KEY = '883479e0-e276-482c-915f-00b65eaa4356'
app = FastAPI(title='Results', docs_url=None, redoc_url=None, openapi_url=None)
app.mount('/static', StaticFiles(directory=ROOT / 'web' / 'static'), name='static')
STORE = PostgresStore()
BLOBS = VercelBlobs()


def get_store():
    return STORE


def get_blobs():
    return BLOBS


def auth_configured():
    user, admin = os.environ.get('APP_PASSWORD', ''), os.environ.get('ADMIN_PASSWORD', '')
    superadmin = os.environ.get('SUPERADMIN_PASSWORD', '')
    return bool(user and admin and user != admin and (not superadmin or superadmin not in {user,admin}))


def signing_key():
    raw = '\0'.join(os.environ.get(k,'') for k in ('SESSION_SECRET','APP_PASSWORD','ADMIN_PASSWORD','SUPERADMIN_PASSWORD'))
    return hashlib.sha256(('results-session-v2\0'+raw).encode()).digest()


def sign_session(role, sid=None, expiry=None):
    data = {'role':role, 'sid':sid or uuid4().hex, 'exp':expiry or int(time.time())+8*3600}
    encoded = base64.urlsafe_b64encode(json.dumps(data, separators=(',', ':')).encode()).decode().rstrip('=')
    signature = hmac.new(signing_key(), encoded.encode(), hashlib.sha256).hexdigest()
    return encoded+'.'+signature


def verified_cookie(request: Request):
    if not auth_configured():
        raise HTTPException(503, 'Set different APP_PASSWORD and ADMIN_PASSWORD values.')
    cookie = request.cookies.get('ict_session', '')
    try:
        encoded, signature = cookie.split('.')
        expected = hmac.new(signing_key(), encoded.encode(), hashlib.sha256).hexdigest()
        if not secrets.compare_digest(signature, expected):
            raise ValueError
        data = json.loads(base64.urlsafe_b64decode(encoded+'='*(-len(encoded)%4)))
        if data['role'] not in {'user','admin','superadmin'} or not isinstance(data['sid'],str) or len(data['sid'])!=32:
            raise ValueError
        if not (time.time() < data['exp'] <= time.time()+9*3600):
            raise ValueError
        return data
    except (ValueError, TypeError, KeyError, UnicodeError):
        raise HTTPException(401, 'Sign in.') from None


def authenticated(request: Request,store=Depends(get_store)):
    session=verified_cookie(request)
    if not store.session_active(session['sid']):
        raise HTTPException(401,'Sign in.')
    return session


def admin_session(session=Depends(authenticated)):
    if session['role'] not in {'admin','superadmin'}:
        raise HTTPException(403, 'Admin only.')
    return session


def superadmin_session(session=Depends(authenticated)):
    if session['role']!='superadmin' or not os.environ.get('SUPERADMIN_PASSWORD'):
        raise HTTPException(403, 'Superadmin only.')
    return session


def owner(session, worker):
    return session['sid']+':'+str(worker)


@app.exception_handler(StorageNotConfigured)
async def storage_config_error(request, exc):
    return JSONResponse(status_code=503, content={'detail':str(exc)})


@app.exception_handler(psycopg.Error)
async def db_error(request, exc):
    return JSONResponse(status_code=503, content={'detail':'Database unavailable.'})


@app.exception_handler(onedrive.OneDriveError)
async def onedrive_error(request,exc):
    return JSONResponse(status_code=400,content={'detail':str(exc)})


@app.exception_handler(MissingFile)
async def missing_file(request, exc):
    return JSONResponse(status_code=404, content={'detail':'File not found.'})


@app.exception_handler(RunBusy)
async def run_busy(request, exc):
    error_kind = 'key_busy' if getattr(exc, 'reason', None) == 'key_busy' else 'run_busy'
    return JSONResponse(status_code=409, content={
        'error_kind': error_kind,
        'detail': getattr(exc, 'message', None) or 'This file is already running. Wait for it to finish or stop before starting another run.',
    })


@app.exception_handler(LeaseLost)
async def expired_assignment(request, exc):
    return JSONResponse(status_code=409, content={'detail':'Assignment expired. Get another NIC.'})


@app.middleware('http')
async def response_headers(request: Request, call_next):
    origin=request.headers.get('origin')
    if request.method in {'POST','PUT','DELETE','PATCH'} and origin and origin!=str(request.base_url).rstrip('/'):
        return JSONResponse(status_code=403,content={'detail':'Different origin.'})
    try:
        identity=history.identity(verified_cookie(request))
    except HTTPException:
        identity='anonymous'
    token=history.actor.set(identity)
    try:
        response = await call_next(request)
    finally:
        history.actor.reset(token)
    response.headers['X-Content-Type-Options']='nosniff'
    response.headers.setdefault('Referrer-Policy','same-origin')
    if request.url.path.startswith('/api/'):
        response.headers['Cache-Control']='no-store'
    return response


@app.get('/')
@app.get('/admin')
@app.get('/superadmin')
def index():
    return FileResponse(ROOT/'web'/'static'/'index.html')


def default_exam_year():
    year = os.environ.get('EXAM_YEAR', '').strip()
    return year if len(year) == 4 and year.isascii() and year.isdigit() else '2026'


@app.get('/api/config')
def config(request: Request):
    try:
        role = verified_cookie(request)['role']
    except HTTPException:
        role = None
    return {'role':role, 'auth_configured':auth_configured(),
            'storage_configured':bool(os.environ.get('DATABASE_URL') and os.environ.get('BLOB_READ_WRITE_TOKEN')),
            'year':default_exam_year(), 'columns':COLUMNS,
            'subject':SUBJECT, 'sitekey':os.environ.get('HCAPTCHA_SITEKEY',PUBLIC_SITE_KEY)}


class Login(BaseModel):
    password: str = Field(max_length=1024)


@app.post('/api/session')
def login(body: Login, response: Response, request: Request, store=Depends(get_store)):
    if not auth_configured():
        raise HTTPException(503, 'Set different APP_PASSWORD and ADMIN_PASSWORD values.')
    if os.environ.get('SUPERADMIN_PASSWORD') and secrets.compare_digest(body.password, os.environ['SUPERADMIN_PASSWORD']):
        role='superadmin'
    elif secrets.compare_digest(body.password, os.environ['ADMIN_PASSWORD']):
        role='admin'
    elif secrets.compare_digest(body.password, os.environ['APP_PASSWORD']):
        role='user'
    else:
        raise HTTPException(401, 'Incorrect password.')
    sid=uuid4().hex;expiry=int(time.time())+8*3600
    store.record_session(sid,role,expiry,request.headers.get('user-agent',''))
    response.set_cookie('ict_session',sign_session(role,sid,expiry),max_age=8*3600,httponly=True,
                        secure=bool(os.environ.get('VERCEL')),samesite='lax',path='/')
    return {'role':role, 'redirect':'/superadmin' if role=='superadmin' else '/admin' if role=='admin' else '/'}


@app.delete('/api/session')
def logout(response: Response,session=Depends(authenticated),store=Depends(get_store)):
    try:
        store.release_session(session['sid'])
        store.end_session(session['sid'])
    except (psycopg.Error,StorageNotConfigured):pass
    response.delete_cookie('ict_session',path='/')
    return {'ok':True}


@app.get('/api/files')
def list_files(tasks: BackgroundTasks, completed: bool=False, session=Depends(authenticated),
               store=Depends(get_store), blobs=Depends(get_blobs)):
    tasks.add_task(cleanup.sweep,store,blobs)
    return {'files':store.list_files(admin=session['role'] in {'admin','superadmin'}, completed=completed)}


@app.get('/api/files/{file_id}')
def get_file(file_id: UUID, session=Depends(authenticated), store=Depends(get_store)):
    return store.get_file(file_id)


def workbook_type(name):
    return XLSM_TYPE if Path(name).suffix.lower() == '.xlsm' else XLSX_TYPE


def publish_snapshot(store, blobs, file_id):
    with store.workbook_update(file_id, for_blob=True) as (file, records, conn):
        if file.get('blob_removed_at'):
            return True
        # Existing deployments may still point at a generated result snapshot.
        current = file['excel_revision'] >= file['revision'] and file['excel_path'] == file['source_path']
        generated = csv_results.is_generated(file)
        if current and generated and any(row.get('_invalid') for row in records):
            # Refresh previously synced CSV exports once, even if no new results arrive.
            current = blobs.get(file['source_url']).endswith(csv_results.INVALID_ROWS_VERSION)
        if current:
            return True
        if generated:
            content = csv_results.render(records)
        else:
            content = update_workbook(blobs.get(file['source_url']), records, has_title_row=file['has_title_row'])
        blob = blobs.put(file['source_path'], content, workbook_type(file['name']), overwrite=True)
        store.mark_workbook(conn, file_id, file['revision'], blob)
    return True


def try_snapshot(store, blobs, file_id):
    try:
        return publish_snapshot(store,blobs,file_id)
    except Exception:
        # The database commit is authoritative. A failed Blob update is
        # visible to admins and can be retried without resubmitting CAPTCHA.
        return False


def schedule_onedrive_sync(tasks, store, file_id, file):
    if file.get('onedrive_connected') is True:
        tasks.add_task(onedrive.sync, store, file_id)


@app.post('/api/admin/files/preview')
async def preview_upload(file: UploadFile=File(...), session=Depends(admin_session)):
    name = (file.filename or 'input.xlsx').replace('\\', '/').split('/')[-1][:200]
    extension = Path(name).suffix.lower()
    if extension not in {'.csv', '.xlsx', '.xlsm'}:
        raise HTTPException(400, 'Upload a CSV or Excel file.')
    content = await file.read(MAX_UPLOAD_BYTES + 1)
    try:
        if extension == '.csv':
            imported = await run_in_threadpool(csv_results.read_ids, content)
            fmt = 'CSV'
        else:
            imported = await run_in_threadpool(import_workbook, content)
            def detect_format():
                from openpyxl import load_workbook
                from web import streams
                book = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
                try:
                    if streams.sheets(book):
                        return '2026 Template'
                    sheet = book.worksheets[0]
                    first = next(sheet.iter_rows(min_row=1, max_row=1, max_col=13, values_only=True))
                    roster, _ = template_layout(first)
                    return '6-Column Roster' if roster else 'Legacy Excel'
                finally:
                    book.close()
            fmt = await run_in_threadpool(detect_format)
    except Exception as exc:
        raise HTTPException(400, str(exc) if isinstance(exc, ValueError) else 'Invalid Excel file.') from None

    from web.store import data_status
    complete = partial = pending = invalid = 0
    invalid_preview = []
    seen = set()
    for record in imported.records:
        nic = record.get('NIC', '')
        if nic and nic in seen:
            continue
        if nic:
            seen.add(nic)
        if record.get('_invalid') or not valid_nic(nic):
            invalid += 1
            if len(invalid_preview) < 10:
                invalid_preview.append(nic or '(blank)')
        else:
            status = data_status(record)
            if status == 'complete':
                complete += 1
            elif status == 'partial':
                partial += 1
            else:
                pending += 1
    return {
        'filename': name,
        'format': fmt,
        'total': complete + partial + pending + invalid,
        'complete': complete,
        'partial': partial,
        'pending': pending,
        'invalid': invalid,
        'invalid_preview': invalid_preview,
        'missing_rows': imported.missing_rows,
    }


@app.post('/api/admin/files')
async def upload_file(tasks: BackgroundTasks, file: UploadFile=File(...), year: str | None = Form(None),
                      session=Depends(admin_session),store=Depends(get_store),blobs=Depends(get_blobs)):
    name=(file.filename or 'input.xlsx').replace('\\','/').split('/')[-1][:200]
    extension=Path(name).suffix.lower()
    if extension not in {'.csv','.xlsx','.xlsm'}:
        raise HTTPException(400, 'Upload a CSV or Excel file.')
    if year is None:
        year = default_exam_year()
    if len(year)!=4 or not year.isascii() or not year.isdigit():
        raise HTTPException(400, 'Invalid year.')
    content=await file.read(MAX_UPLOAD_BYTES+1)
    try:
        if extension == '.csv':
            imported = await run_in_threadpool(csv_results.read_ids, content)
            name = name[:-4] + '.xlsx'
            source_name = csv_results.BLOB_NAME
            content = await run_in_threadpool(csv_results.template)
        else:
            imported = await run_in_threadpool(import_workbook, content)
            source_name = f'original{extension}'
    except Exception as exc:
        raise HTTPException(400,str(exc) if isinstance(exc,ValueError) else 'Invalid Excel file.') from None
    blobs.ready()
    # Check database setup before storing the upload.
    await run_in_threadpool(store.initialize)
    file_id=uuid4()
    try:
        source=await run_in_threadpool(blobs.put,f'uploads/{file_id}/{source_name}',content,workbook_type(name))
    except Exception:
        raise HTTPException(503,'Could not save upload to Blob.') from None
    try:
        result=await run_in_threadpool(store.create_file,file_id,name,year,source,imported.records,has_title_row=imported.has_title_row)
    except Exception:
        try: await run_in_threadpool(blobs.delete,source['pathname'])
        except Exception: pass
        raise
    tasks.add_task(cleanup.schedule,file_id)
    synced=await run_in_threadpool(try_snapshot,store,blobs,file_id)
    return {**result,'excel_synced':synced,'missing_rows':imported.missing_rows}


class DeleteFile(BaseModel):
    confirmed: StrictBool


@app.delete('/api/admin/files/{file_id}')
def delete_file(file_id: UUID, body: DeleteFile, session=Depends(admin_session),
                store=Depends(get_store), blobs=Depends(get_blobs)):
    if not body.confirmed:
        raise HTTPException(400,'Confirm deletion.')
    history.recycle(store,file_id)
    return {'ok':True}


@app.post('/api/superadmin/files/{file_id}/restore')
def restore_file(file_id: UUID,session=Depends(superadmin_session),store=Depends(get_store)):
    history.recycle(store,file_id,restore=True)
    return {'ok':True}


@app.delete('/api/superadmin/files/{file_id}/permanent')
def purge_file(file_id: UUID, body: DeleteFile, session=Depends(superadmin_session),
               store=Depends(get_store), blobs=Depends(get_blobs)):
    if not body.confirmed:
        raise HTTPException(400, 'Confirm permanent deletion.')
    try:
        history.purge(store, blobs, file_id)
    except history.CleanupFailed:
        raise HTTPException(503, 'Storage cleanup failed. File kept in the recycle bin.') from None
    return {'ok': True}


class Worker(BaseModel):
    worker_id: UUID


class Assignment(Worker):
    item_id: UUID
    lease_token: UUID


class Verification(Assignment):
    captcha_token: str = Field(min_length=10,max_length=16384)


@app.post('/api/files/{file_id}/claim')
def claim(file_id: UUID, body: Worker, tasks: BackgroundTasks, session=Depends(authenticated),
          store=Depends(get_store), blobs=Depends(get_blobs)):
    key_hash = resolve_own_key_hash(session, store, worker_id=str(body.worker_id))
    kwargs = {'key_hash': key_hash} if key_hash else {}
    item=store.claim(file_id, owner(session, body.worker_id), **kwargs)
    if item is None:
        file=store.get_file(file_id)
        if file.get('reused'):
            tasks.add_task(try_snapshot,store,blobs,file_id)
            schedule_onedrive_sync(tasks,store,file_id,file)
    return {'item': item}


@app.post('/api/files/{file_id}/stop')
def stop_run(file_id: UUID, body: Worker, session=Depends(authenticated), store=Depends(get_store)):
    return {'stopped': store.stop_run(file_id, owner(session, body.worker_id))}


@app.post('/api/files/{file_id}/heartbeat')
def heartbeat(file_id: UUID,body: Assignment,session=Depends(authenticated),store=Depends(get_store)):
    item=store.lease(file_id,body.item_id,owner(session,body.worker_id),body.lease_token)
    return {'lease_until':item['lease_until']}


@app.post('/api/files/{file_id}/release')
def release(file_id: UUID,body: Assignment,session=Depends(authenticated),store=Depends(get_store)):
    store.release(file_id,body.item_id,owner(session,body.worker_id),body.lease_token,defer=True)
    return {'ok':True}


@app.post('/api/files/{file_id}/lookup')
async def lookup(file_id: UUID,body: Verification,background_tasks: BackgroundTasks,session=Depends(authenticated),
                 store=Depends(get_store),blobs=Depends(get_blobs)):
    actor=owner(session,body.worker_id)
    assigned=await run_in_threadpool(store.lease,file_id,body.item_id,actor,body.lease_token,check_saved=True)
    file=await run_in_threadpool(store.get_file,file_id)
    if assigned.get('status')=='complete':
        synced=await run_in_threadpool(try_snapshot,store,blobs,file_id)
        schedule_onedrive_sync(background_tasks,store,file_id,file)
        return {'item':assigned,'message':'Reused saved result.','excel_synced':synced}
    try:
        result = await asyncio.wait_for(
            fetch_official(assigned['nic'], body.captcha_token, file['exam_year']),
            timeout=MANUAL_LOOKUP_TIMEOUT_SECONDS,
        )
    except OfficialTimeout as exc:
        raise HTTPException(504, exc.message) from None
    except asyncio.TimeoutError:
        raise HTTPException(504, 'Lookup exceeded its time limit. No upstream HTTP status available.') from None
    except OfficialError as exc:
        if exc.kind=='captcha':
            raise HTTPException(422,exc.message) from None
        saved=await run_in_threadpool(store.finish,file_id,body.item_id,actor,body.lease_token,
                                     None,None if exc.kind=='invalid' else exc.message,exc.kind=='invalid')
        synced=await run_in_threadpool(try_snapshot,store,blobs,file_id)
        if exc.kind=='invalid':
            schedule_onedrive_sync(background_tasks,store,file_id,file)
            return {'item':saved,'message':'Invalid NIC.','excel_synced':synced}
        raise HTTPException(502,exc.message) from None
    saved=await run_in_threadpool(store.finish,file_id,body.item_id,actor,body.lease_token,result['values'])
    synced=await run_in_threadpool(try_snapshot,store,blobs,file_id)
    schedule_onedrive_sync(background_tasks,store,file_id,file)
    return {'item':saved,'message':'Saved.' if saved['status']=='complete' else 'Partially saved.','excel_synced':synced}


@app.get('/api/files/{file_id}/rows')
def saved_rows(file_id: UUID, offset: int=Query(0,ge=0,le=MAX_ROWS),
               view: Literal['saved','complete','partial','pending','all','invalid','error','review']='saved',
               q: str = Query('', max_length=160),
               session=Depends(authenticated),store=Depends(get_store)):
    rows=store.rows(file_id,offset,51,view=view,search=q)
    return {'rows':rows[:50], 'has_more':len(rows)>50, 'offset':offset}


@app.post('/api/files/{file_id}/items/{item_id}/retry')
def retry_item(file_id: UUID, item_id: UUID, session=Depends(authenticated), store=Depends(get_store)):
    retried = store.retry_items(file_id, item_id=item_id)
    if not retried:
        raise HTTPException(409, 'Retry requires an idle invalid or review row with a correctly formatted NIC.')
    return {'retried': retried, 'file': store.get_file(file_id)}


@app.post('/api/admin/files/{file_id}/retry')
def retry_all_items(file_id: UUID, session=Depends(admin_session), store=Depends(get_store)):
    retried = store.retry_items(file_id)
    return {'retried': retried, 'file': store.get_file(file_id)}


@app.get('/api/admin/files/{file_id}/rows')
def file_rows(file_id: UUID,offset:int=0,session=Depends(admin_session),store=Depends(get_store)):
    return {'rows':store.rows(file_id,max(0,offset),50)}


def reconstructed(store,file_id, snapshot=None):
    file,records=snapshot or store.snapshot(file_id)
    content=csv_results.render(records,report=True)
    name=Path(file['name']).stem+'.xlsx'
    history.audit(store,'Download rebuilt',[file_id])
    return StreamingResponse(io.BytesIO(content),media_type=XLSX_TYPE,
        headers={'Content-Disposition':"attachment; filename*=UTF-8''"+quote(name,safe=''),
                 'X-Excel-Synced':str(bool(file.get('blob_removed_at'))).lower(),'X-Reconstructed':'true'})


@app.get('/api/files/{file_id}/excel')
def download_excel(file_id: UUID,session=Depends(authenticated),store=Depends(get_store),blobs=Depends(get_blobs)):
    file=store.metadata(file_id)
    if file.get('blob_removed_at'):
        return reconstructed(store,file_id)
    synced=try_snapshot(store,blobs,file_id)
    try:
        if not synced and csv_results.is_generated(file):
            _, records = store.snapshot(file_id)
            content = csv_results.render(records)
        else:
            content = blobs.get(file['source_url'])
            if not synced:
                # Keep the formatting of an uploaded Excel workbook.
                _, records = store.snapshot(file_id)
                content = update_workbook(content, records, has_title_row=file['has_title_row'])
    except Exception:
        # A Blob can disappear before its expiry transaction commits. Keep
        # the saved report downloadable even when the original is offline.
        snapshot = store.snapshot(file_id)
        if snapshot[1]:
            return reconstructed(store, file_id, snapshot)
        raise HTTPException(503,'Workbook unavailable.') from None
    history.audit(store,'Download',[file_id])
    return StreamingResponse(io.BytesIO(content),media_type=workbook_type(file['name']),
        headers={'Content-Disposition':"attachment; filename*=UTF-8''"+quote(file['name'],safe=''),
                 'X-Excel-Synced':str(synced).lower()})


@app.get('/api/admin/files/{file_id}/excel')
def admin_download_excel(file_id: UUID,session=Depends(admin_session),store=Depends(get_store),blobs=Depends(get_blobs)):
    return download_excel(file_id,session,store,blobs)


@app.get('/api/admin/files/{file_id}/original')
def download_original(file_id: UUID,session=Depends(admin_session),store=Depends(get_store),blobs=Depends(get_blobs)):
    file=store.metadata(file_id)
    if file.get('blob_removed_at'):
        return reconstructed(store,file_id)
    try:
        content=blobs.get(file['source_url'])
    except Exception:
        raise HTTPException(503,'Workbook unavailable.') from None
    history.audit(store,'Download original',[file_id])
    return StreamingResponse(io.BytesIO(content),media_type='application/octet-stream',
        headers={'Content-Disposition':"attachment; filename*=UTF-8''"+quote(file['name'],safe='')})


@app.post('/api/admin/files/{file_id}/sync')
def sync_excel(file_id: UUID,session=Depends(admin_session),store=Depends(get_store),blobs=Depends(get_blobs)):
    if not try_snapshot(store,blobs,file_id):
        raise HTTPException(503,'Excel sync pending.')
    synced=onedrive.sync(store,file_id)
    if not synced:
        file=store.get_file(file_id)
        if file.get('onedrive_retry_at'):
            raise HTTPException(423,onedrive.WORKBOOK_LOCKED_MESSAGE)
        raise HTTPException(503,'OneDrive sync pending.')
    return {'ok':True}


def shared_pool_allowed(session, settings):
    # Pooled keys are shared credentials and must obey the common-key permission.
    return session['role'] == 'superadmin' or bool(
        settings.get('nonecap_enabled') and settings.get('nonecap_common_key_allowed'))


@app.get('/api/nonecap/settings')
def nonecap_settings(worker_id: str | None = Query(None, max_length=128),
                     session=Depends(authenticated), store=Depends(get_store)):
    settings = store.get_nonecap_settings()
    is_superadmin = session['role'] == 'superadmin'
    own_key = None
    if is_superadmin or (settings.get('nonecap_enabled') and settings.get('nonecap_user_keys_allowed')):
        own_key = store.get_nonecap_key(session['sid'], worker_id=worker_id) if worker_id else store.get_nonecap_key(session['sid'])
    has_own_key = bool(own_key)
    common_key = os.environ.get('NONECAP_API') or os.environ.get('NONECAP_API_KEY')
    is_common_key = bool(has_own_key and common_key and api_key_fingerprint(own_key) == api_key_fingerprint(common_key))
    key_suffix = own_key[-4:] if isinstance(own_key, str) and len(own_key) >= 4 else ''
    common_configured = bool(common_key)
    enabled = is_superadmin or bool(settings.get('nonecap_enabled'))
    user_keys_allowed = is_superadmin or bool(settings.get('nonecap_user_keys_allowed'))
    common_key_allowed = is_superadmin or bool(settings.get('nonecap_common_key_allowed'))
    return {'enabled': enabled,
            'user_keys_allowed': user_keys_allowed,
            'common_key_allowed': common_key_allowed,
            'common_key_configured': common_configured,
            'has_own_key': has_own_key,
            'is_common_key': is_common_key,
            'key_suffix': key_suffix,
            'pool_count': int(store.pool_key_count()) if shared_pool_allowed(session, settings) else 0,
            'nonecap_enabled': bool(settings.get('nonecap_enabled')),
            'nonecap_user_keys_allowed': bool(settings.get('nonecap_user_keys_allowed')),
            'nonecap_common_key_allowed': bool(settings.get('nonecap_common_key_allowed'))}


class NonecapSettings(BaseModel):
    enabled: StrictBool
    user_keys_allowed: StrictBool
    common_key_allowed: StrictBool | None = None


@app.put('/api/superadmin/nonecap/settings')
def set_nonecap_settings(body: NonecapSettings, session=Depends(superadmin_session), store=Depends(get_store)):
    if body.common_key_allowed is None:
        return store.set_nonecap_settings(body.enabled, body.user_keys_allowed)
    return store.set_nonecap_settings(body.enabled, body.user_keys_allowed, body.common_key_allowed)


class NonecapKey(BaseModel):
    api_key: str = Field(min_length=1, max_length=512)
    worker_id: str | None = Field(default=None, max_length=128)


@app.put('/api/nonecap/key')
def set_nonecap_key(body: NonecapKey, session=Depends(authenticated), store=Depends(get_store)):
    settings = store.get_nonecap_settings()
    is_superadmin = session['role'] == 'superadmin'
    if not is_superadmin and (not settings.get('nonecap_enabled') or not settings.get('nonecap_user_keys_allowed')):
        raise HTTPException(403, 'Custom API keys are not enabled.')
    key=body.api_key.strip()
    if not key:
        raise HTTPException(400,'Enter an API key.')
    saved = store.save_nonecap_key(session['sid'], key, worker_id=body.worker_id) if body.worker_id else store.save_nonecap_key(session['sid'], key)
    if not saved:
        raise HTTPException(401,'Sign in.')
    common_key = os.environ.get('NONECAP_API') or os.environ.get('NONECAP_API_KEY')
    is_common_key = bool(common_key and api_key_fingerprint(key) == api_key_fingerprint(common_key))
    key_suffix = key[-4:] if len(key) >= 4 else ''
    return {'ok': True, 'is_common_key': is_common_key, 'key_suffix': key_suffix}


@app.delete('/api/nonecap/key')
def delete_nonecap_key(worker_id: str | None = Query(None, max_length=128),
                       session=Depends(authenticated), store=Depends(get_store)):
    if worker_id:
        store.delete_nonecap_key(session['sid'], worker_id=worker_id)
    else:
        store.delete_nonecap_key(session['sid'])
    return {'ok': True}

class PoolKeyCreate(BaseModel):
    api_key: str = Field(min_length=1, max_length=512)
    label: str = Field(default='', max_length=80)


class PoolKeyUpdate(BaseModel):
    enabled: StrictBool


@app.get('/api/superadmin/nonecap/keys')
def list_pool_keys(session=Depends(superadmin_session), store=Depends(get_store)):
    return {'keys': store.list_key_pool()}


@app.post('/api/superadmin/nonecap/keys')
def create_pool_key(body: PoolKeyCreate, session=Depends(superadmin_session), store=Depends(get_store)):
    key = body.api_key.strip()
    if not key:
        raise HTTPException(400, 'Enter an API key.')
    return {'key': store.add_pool_key(key, label=body.label)}


@app.patch('/api/superadmin/nonecap/keys/{key_id}')
def patch_pool_key(key_id: UUID, body: PoolKeyUpdate, session=Depends(superadmin_session), store=Depends(get_store)):
    updated = store.update_pool_key(key_id, body.enabled)
    if not updated:
        raise HTTPException(404, 'API key not found.')
    return {'key': updated}


@app.delete('/api/superadmin/nonecap/keys/{key_id}')
def remove_pool_key(key_id: UUID, session=Depends(superadmin_session), store=Depends(get_store)):
    if not store.delete_pool_key(key_id):
        raise HTTPException(404, 'API key not found.')
    return {'ok': True}



def resolve_own_key_hash(session, store, worker_id=None):
    settings = store.get_nonecap_settings()
    if not isinstance(settings, dict):
        return None
    is_superadmin = session['role'] == 'superadmin'
    if not is_superadmin and (not settings.get('nonecap_enabled') or not settings.get('nonecap_user_keys_allowed')):
        return None
    api_key = store.get_nonecap_key(session['sid'], worker_id=str(worker_id)) if worker_id else store.get_nonecap_key(session['sid'])
    if not isinstance(api_key, str) or not api_key.strip():
        return None
    return api_key_fingerprint(api_key)


def resolve_nonecap_api_key(session, settings, store, worker_id=None):
    is_superadmin = session['role'] == 'superadmin'
    if not is_superadmin and not settings.get('nonecap_enabled'):
        raise HTTPException(403, 'Auto-solve is not enabled.')
    api_key = None
    if is_superadmin or settings.get('nonecap_user_keys_allowed'):
        api_key = store.get_nonecap_key(session['sid'], worker_id=str(worker_id)) if worker_id else store.get_nonecap_key(session['sid'])
    if api_key:
        return api_key
    if not is_superadmin and not settings.get('nonecap_common_key_allowed'):
        if settings.get('nonecap_user_keys_allowed'):
            raise HTTPException(403, 'Common API key is disabled for users. Enter your own API key.')
        raise HTTPException(403, 'Common API key is disabled by superadmin.')
    api_key = os.environ.get('NONECAP_API') or os.environ.get('NONECAP_API_KEY', '')
    if not api_key:
        raise HTTPException(503, 'No API key configured for auto-solve.')
    return api_key


class AutoSolve(Assignment):
    pass


class AutoSolveBatch(Worker):
    count: int = Field(default=5, ge=1, le=150)
    item_id: UUID | None = None
    lease_token: UUID | None = None


@app.post('/api/files/{file_id}/auto-solve')
async def auto_solve(file_id: UUID, body: AutoSolve, background_tasks: BackgroundTasks, session=Depends(authenticated),
                     store=Depends(get_store), blobs=Depends(get_blobs)):
    settings = await run_in_threadpool(store.get_nonecap_settings)
    pool_keys = []
    if shared_pool_allowed(session, settings) and hasattr(store, 'active_pool_keys'):
        maybe_pool = await run_in_threadpool(store.active_pool_keys)
        if isinstance(maybe_pool, list):
            pool_keys = maybe_pool
    pool_id = None
    if pool_keys:
        api_key = pool_keys[0]['api_key']
        pool_id = pool_keys[0].get('id')
        key_hash = None
    else:
        api_key = await run_in_threadpool(resolve_nonecap_api_key, session, settings, store, worker_id=str(body.worker_id))
        key_hash = api_key_fingerprint(api_key)
    actor = owner(session, body.worker_id)
    assigned = await run_in_threadpool(store.lease, file_id, body.item_id, actor, body.lease_token, key_hash=key_hash, check_saved=True)
    file = await run_in_threadpool(store.get_file, file_id)
    if assigned.get('status')=='complete':
        synced=await run_in_threadpool(try_snapshot,store,blobs,file_id)
        schedule_onedrive_sync(background_tasks,store,file_id,file)
        return {'item':assigned,'message':'Reused saved result.','excel_synced':synced}
    try:
        result = await solve_nonecap(assigned['nic'], api_key, file['exam_year'])
    except NonecapError as exc:
        if pool_id and hasattr(store, 'record_pool_key_outcome'):
            if exc.kind == 'key':
                await run_in_threadpool(store.record_pool_key_outcome, pool_id, error=exc.message, cooldown_seconds=300)
            elif exc.kind == 'rate_limit':
                wait = max(int(getattr(exc, 'retry_after', None) or 15), 5)
                await run_in_threadpool(store.record_pool_key_outcome, pool_id, error=exc.message, cooldown_seconds=wait)
        if exc.kind == 'invalid':
            saved = await run_in_threadpool(store.finish, file_id, body.item_id, actor, body.lease_token,
                                            None, None, True)
            synced = await run_in_threadpool(try_snapshot, store, blobs, file_id)
            schedule_onedrive_sync(background_tasks, store, file_id, file)
            return {'item': saved, 'message': 'Invalid NIC.', 'excel_synced': synced}
        if exc.kind == 'unavailable':
            await run_in_threadpool(store.finish, file_id, body.item_id, actor, body.lease_token,
                                    None, exc.message, False)
            await run_in_threadpool(try_snapshot, store, blobs, file_id)
            return JSONResponse(status_code=502, content={'detail': exc.message, 'error_kind': exc.kind})
        status_map = {
            'key': 402,
            'rate_limit': 429,
            'captcha': 422,
            'captcha_unavailable': 503,
        }
        content = {'detail': exc.message, 'error_kind': exc.kind}
        if getattr(exc, 'retry_after', None) is not None:
            content['retry_after'] = exc.retry_after
        return JSONResponse(status_code=status_map.get(exc.kind, 502), content=content)
    saved = await run_in_threadpool(store.finish, file_id, body.item_id, actor, body.lease_token, result['values'])
    if pool_id and hasattr(store, 'record_pool_key_outcome'):
        await run_in_threadpool(store.record_pool_key_outcome, pool_id, used=True)
    synced = await run_in_threadpool(try_snapshot, store, blobs, file_id)
    schedule_onedrive_sync(background_tasks, store, file_id, file)
    return {'item': saved, 'message': 'Saved.' if saved['status'] == 'complete' else 'Partially saved.', 'excel_synced': synced}


@app.post('/api/files/{file_id}/auto-solve-batch')
async def auto_solve_batch(file_id: UUID, body: AutoSolveBatch, background_tasks: BackgroundTasks, session=Depends(authenticated),
                           store=Depends(get_store), blobs=Depends(get_blobs)):
    if (body.item_id is None) != (body.lease_token is None):
        raise HTTPException(422, 'Provide both item_id and lease_token.')
    settings = await run_in_threadpool(store.get_nonecap_settings)
    pool_keys = []
    if shared_pool_allowed(session, settings) and hasattr(store, 'active_pool_keys'):
        maybe_pool = await run_in_threadpool(store.active_pool_keys)
        if isinstance(maybe_pool, list):
            pool_keys = maybe_pool
    if pool_keys:
        api_key = pool_keys[0]['api_key']
        # Pool keys are shared credentials; keep key_hash=None so _check_run_key
        # treats them consistently with the common key instead of requiring a personal key.
        key_hash = None
    else:
        api_key = await run_in_threadpool(resolve_nonecap_api_key, session, settings, store, worker_id=str(body.worker_id))
        key_hash = api_key_fingerprint(api_key)
    actor = owner(session, body.worker_id)
    items = await run_in_threadpool(
        store.claim_batch, file_id, actor, body.count,
        item_id=body.item_id, lease_token=body.lease_token, key_hash=key_hash,
    )
    file = await run_in_threadpool(store.get_file, file_id)
    if not items:
        if file.get('reused') and not file['excel_synced']:
            file['excel_synced']=await run_in_threadpool(try_snapshot,store,blobs,file_id)
            schedule_onedrive_sync(background_tasks,store,file_id,file)
        return {
            'claimed': 0, 'solved': 0, 'partial': 0, 'invalid': 0, 'errors': 0, 'released': 0,
            'results': [], 'stop_reason': None, 'error': None, 'retry_after': None,
            'excel_synced': file['excel_synced'], 'file': file,
        }

    sem = asyncio.Semaphore(max(1, min(len(items), body.count, 150)))

    async def solve_one(idx, item):
        chosen = pool_keys[idx % len(pool_keys)] if pool_keys else None
        key_to_use = chosen['api_key'] if chosen else api_key
        pool_id = chosen['id'] if chosen else None
        async with sem:
            try:
                result = await solve_nonecap(item['nic'], key_to_use, file['exam_year'])
                return {'item': item, 'ok': True, 'values': result['values'], 'pool_id': pool_id}
            except NonecapError as exc:
                return {
                    'item': item, 'ok': False, 'kind': exc.kind, 'pool_id': pool_id,
                    'message': exc.message, 'retry_after': getattr(exc, 'retry_after', None),
                }
            except Exception as exc:
                return {
                    'item': item, 'ok': False, 'kind': 'captcha_unavailable', 'pool_id': pool_id,
                    'message': f'CAPTCHA service error: {str(exc)[:150]}', 'retry_after': None,
                }

    outcomes = await asyncio.gather(*(solve_one(idx, item) for idx, item in enumerate(items)))

    def commit_outcomes():
        solved = partial = invalid = errors = released = 0
        changed = False
        has_key_error = False
        has_rate_limit = False
        first_error = None
        key_error_msg = None
        rate_error_msg = None
        retry_after = None
        results = []
        pool_updates = {}
        def note_pool(pid, *, used=False, error='', cooldown_seconds=0):
            if not pid:
                return
            entry = pool_updates.setdefault(pid, {'usage_inc': 0, 'error': '', 'cooldown_seconds': 0})
            if used:
                entry['usage_inc'] += 1
            if error:
                entry['error'] = error
            if cooldown_seconds > entry['cooldown_seconds']:
                entry['cooldown_seconds'] = int(cooldown_seconds)
        for outcome in outcomes:
            item = outcome['item']
            item_owner = item.get('lease_owner') or actor
            item_uuid = UUID(str(item['id']))
            item_token = UUID(str(item['lease_token'])) if item.get('lease_token') else None
            if outcome['ok']:
                try:
                    saved = store.finish(file_id, item_uuid, item_owner, item_token, outcome['values'])
                    note_pool(outcome.get('pool_id'), used=True)
                    changed = True
                    if saved['status'] == 'complete':
                        solved += 1
                    else:
                        partial += 1
                    results.append({'id': item['id'], 'nic': item['nic'], 'status': saved['status'],
                                    'message': 'Saved.' if saved['status'] == 'complete' else 'Partially saved.'})
                except LeaseLost:
                    errors += 1
                    results.append({'id': item['id'], 'nic': item['nic'], 'status': 'lease_lost', 'message': 'Lease expired.'})
            elif outcome['kind'] == 'invalid':
                try:
                    store.finish(file_id, item_uuid, item_owner, item_token, None, None, True)
                    changed = True
                    invalid += 1
                    results.append({'id': item['id'], 'nic': item['nic'], 'status': 'invalid', 'message': 'Invalid NIC.'})
                except LeaseLost:
                    errors += 1
                    results.append({'id': item['id'], 'nic': item['nic'], 'status': 'lease_lost', 'message': 'Lease expired.'})
            elif outcome['kind'] == 'unavailable':
                errors += 1
                if not first_error:
                    first_error = outcome['message']
                try:
                    store.finish(file_id, item_uuid, item_owner, item_token, None, outcome['message'], False)
                    changed = True
                except LeaseLost:
                    pass
                results.append({'id': item['id'], 'nic': item['nic'], 'status': 'error',
                                'error_kind': 'unavailable', 'message': outcome['message']})
            else:
                released += 1
                errors += 1
                kind = outcome['kind']
                if kind == 'key':
                    note_pool(outcome.get('pool_id'), error=outcome['message'], cooldown_seconds=300)
                    has_key_error = True
                    if not key_error_msg:
                        key_error_msg = outcome['message']
                elif kind == 'rate_limit':
                    wait = max(int(outcome.get('retry_after') or 15), 5)
                    note_pool(outcome.get('pool_id'), error=outcome['message'], cooldown_seconds=wait)
                    has_rate_limit = True
                    if not rate_error_msg:
                        rate_error_msg = outcome['message']
                    if outcome.get('retry_after') is not None:
                        retry_after = max(retry_after or 0, outcome['retry_after'])
                if not first_error:
                    first_error = outcome['message']
                store.release(file_id, item_uuid, item_owner, item_token, defer=False)
                results.append({'id': item['id'], 'nic': item['nic'], 'status': 'released',
                                'error_kind': kind, 'message': outcome['message']})
        if pool_updates and hasattr(store, 'record_pool_key_outcome'):
            for pid, upd in pool_updates.items():
                store.record_pool_key_outcome(
                    pid,
                    used=upd['usage_inc'] > 0,
                    usage_inc=upd['usage_inc'],
                    error=upd['error'],
                    cooldown_seconds=upd['cooldown_seconds'],
                )
        synced = try_snapshot(store, blobs, file_id) if changed else file['excel_synced']
        updated_file = store.get_file(file_id)
        stop_reason = None
        if has_key_error:
            still_healthy = bool(pool_keys and hasattr(store, 'active_pool_keys') and len(store.active_pool_keys()) > 0)
            if not still_healthy:
                stop_reason = 'key'
                first_error = key_error_msg
        elif has_rate_limit and (solved + partial + invalid) == 0:
            stop_reason = 'rate_limit'
            first_error = rate_error_msg
        return {
            'claimed': len(items),
            'solved': solved,
            'partial': partial,
            'invalid': invalid,
            'errors': errors,
            'released': released,
            'results': results,
            'stop_reason': stop_reason,
            'error': first_error,
            'retry_after': retry_after,
            'excel_synced': synced,
            'file': updated_file,
        }

    batch = await run_in_threadpool(commit_outcomes)
    if batch['solved'] or batch['partial'] or batch['invalid']:
        schedule_onedrive_sync(background_tasks, store, file_id, batch['file'])
    return batch


class Presence(Worker):
    file_id: UUID | None = None
    page: Literal['files','work','data','superadmin'] = 'files'
    visible: StrictBool = True
    leaving: StrictBool = False


@app.post('/api/presence')
def presence(body: Presence, request: Request, session=Depends(authenticated),store=Depends(get_store)):
    ok=store.presence(session['sid'],session['role'],session['exp'],body.worker_id,body.file_id,
                      body.page,body.visible,request.headers.get('user-agent',''),body.leaving)
    if not ok:
        raise HTTPException(401,'Sign in.')
    return {'ok':True}


@app.get('/api/superadmin/overview')
def overview(tasks: BackgroundTasks,session=Depends(superadmin_session),store=Depends(get_store),blobs=Depends(get_blobs)):
    tasks.add_task(cleanup.sweep,store,blobs)
    setup=onedrive.readiness()
    return {**store.dashboard(),'onedrive_configured':setup['ready'],
            'onedrive_setup':setup,'onedrive_provider':'rclone'}


@app.post('/api/superadmin/onedrive/connect')
async def connect_onedrive(file: UploadFile=File(...),name: str=Form(''),session=Depends(superadmin_session),store=Depends(get_store)):
    content=await file.read(onedrive.MAX_CONFIG_BYTES+1)
    if len(content)>onedrive.MAX_CONFIG_BYTES:
        raise HTTPException(400,'Connection file is too large.')
    try:config=json.loads(content)
    except (ValueError,UnicodeError):raise HTTPException(400,'Upload a valid connection JSON file.') from None
    return await run_in_threadpool(onedrive.connect_import,store,config,name.strip()[:200])


@app.get('/api/superadmin/onedrive/setup')
def onedrive_setup(session=Depends(superadmin_session)):
    return FileResponse(ROOT/'tools'/'connect_onedrive.py',media_type='text/x-python',filename='connect_onedrive.py')


@app.get('/api/superadmin/onedrive/callback')
def retired_onedrive_callback(session=Depends(superadmin_session)):
    raise HTTPException(410,'Use a OneDrive connection file to reconnect.')


@app.post('/api/files/{file_id}/onedrive/sync')
def sync_onedrive(file_id: UUID,session=Depends(authenticated),store=Depends(get_store)):
    store.get_file(file_id)
    return {'synced':onedrive.sync(store,file_id)}


@app.delete('/api/superadmin/onedrive/connections/{connection_id}')
def disconnect_onedrive(connection_id: UUID,body: DeleteFile,session=Depends(superadmin_session),store=Depends(get_store)):
    if not body.confirmed:
        raise HTTPException(400,'Confirm disconnection.')
    onedrive.disconnect(store,connection_id)
    return {'ok':True}


class OneDriveFile(BaseModel):
    connection_id: UUID
    url: str = Field(min_length=10,max_length=4096)
    year: str = Field(pattern=r'^[0-9]{4}$')


@app.post('/api/superadmin/onedrive/files')
def link_onedrive_file(body: OneDriveFile,background_tasks: BackgroundTasks,session=Depends(superadmin_session),store=Depends(get_store),blobs=Depends(get_blobs)):
    item,content=onedrive.resolve(store,body.connection_id,body.url)
    try:
        imported=import_workbook(content)
    except ValueError as exc:
        raise HTTPException(400,str(exc)) from None
    name=str(item['name']).replace('\\','/').split('/')[-1][:200]
    file_id=uuid4();extension=Path(name).suffix.lower();source=blobs.put(f'uploads/{file_id}/original{extension}',content,workbook_type(name))
    created=False
    try:
        result=store.create_file(file_id,name,body.year,source,imported.records,has_title_row=imported.has_title_row)
        created=True
        onedrive.link(store,file_id,body.connection_id,item)
    except Exception as exc:
        if created:
            store.delete_file(file_id,lambda id,paths:blobs.delete_file(id,paths))
        else:
            blobs.delete(source['pathname'])
        if isinstance(exc,psycopg.errors.UniqueViolation):
            raise HTTPException(409,'This OneDrive workbook is already linked.') from None
        raise
    background_tasks.add_task(cleanup.schedule,file_id)
    synced=try_snapshot(store,blobs,file_id)
    background_tasks.add_task(onedrive.sync, store, file_id)
    return {**result,'excel_synced':synced,'missing_rows':imported.missing_rows}


@app.get('/superadmin/data')
def data_page(session=Depends(superadmin_session)):
    return FileResponse(ROOT/'web'/'data.html', headers={'Cache-Control':'no-store'})


@app.get('/api/superadmin/data/options')
def data_options(session=Depends(superadmin_session), store=Depends(get_store)):
    return reports.options(store)


@app.post('/api/superadmin/data')
def data_search(body: reports.Filters, session=Depends(superadmin_session), store=Depends(get_store)):
    return reports.search(store, body)


@app.post('/api/superadmin/data/export')
def data_export(body: reports.Filters, session=Depends(superadmin_session), store=Depends(get_store)):
    return reports.export(store, body)


@app.post('/api/superadmin/compare')
def compare(body: reports.Comparison, download: bool=False, session=Depends(superadmin_session),
            store=Depends(get_store)):
    return reports.comparison(store,body,download)


@app.get('/api/superadmin/activity/{section}')
def activity(section: Literal['bin','audit','duplicates'], page: int=Query(1,ge=1),
             search: str=Query('',max_length=160),session=Depends(superadmin_session),store=Depends(get_store)):
    return reports.activity(store,section,page,search)
