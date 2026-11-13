from __future__ import annotations

import hashlib
import hmac
import io
import os
import secrets
import time
import zipfile
from pathlib import Path

import httpx
from fastapi import Depends, FastAPI, File, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from web.core import COLUMNS, MAX_ROWS, MAX_UPLOAD_BYTES, SUBJECT, export_workbook, import_nics, normalize_nic, normalize_result, valid_nic

ROOT = Path(__file__).parent
API_URL = 'https://result.doenets.lk/result/service/AlResult'
# This is the public site key used by the official result page, not a secret.
PUBLIC_SITE_KEY = '883479e0-e276-482c-915f-00b65eaa4356'
app = FastAPI(title='ictfromabc · A/L Results Desk', docs_url=None, redoc_url=None)
app.mount('/static', StaticFiles(directory=ROOT / 'web' / 'static'), name='static')


def password():
    return os.environ.get('APP_PASSWORD', '')


def deployed():
    return bool(os.environ.get('VERCEL'))


def session_token(expiry: int) -> str:
    stamp = str(expiry)
    signature = hmac.new(password().encode(), ('ict-results-session:' + stamp).encode(), hashlib.sha256).hexdigest()
    return stamp + '.' + signature


def authenticated(request: Request):
    if not password():
        if deployed():
            raise HTTPException(503, 'Set APP_PASSWORD in Vercel environment variables, then redeploy.')
        return
    cookie = request.cookies.get('ict_session', '')
    try:
        expiry = int(cookie.split('.')[0])
        if expiry < time.time() or expiry > time.time() + 9 * 3600:
            raise ValueError
        if not secrets.compare_digest(cookie, session_token(expiry)):
            raise ValueError
    except (ValueError, TypeError):
        raise HTTPException(401, 'Sign in to continue.')


@app.middleware('http')
async def private_responses(request: Request, call_next):
    response = await call_next(request)
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['Referrer-Policy'] = 'same-origin'
    if request.url.path.startswith('/api/'):
        response.headers['Cache-Control'] = 'no-store'
    return response


@app.get('/')
def index():
    return FileResponse(ROOT / 'web' / 'static' / 'index.html')


@app.get('/api/config')
def config(request: Request):
    signed_in = True
    try:
        authenticated(request)
    except HTTPException:
        signed_in = False
    return {'subject': SUBJECT, 'columns': COLUMNS, 'max_rows': MAX_ROWS,
            'year': os.environ.get('EXAM_YEAR', '2025'),
            'sitekey': os.environ.get('HCAPTCHA_SITEKEY', PUBLIC_SITE_KEY),
            'requires_password': bool(password()) or deployed(), 'signed_in': signed_in,
            'configured': not deployed() or bool(password())}


class Login(BaseModel):
    password: str = Field(max_length=1024)


@app.post('/api/session')
def login(body: Login, response: Response):
    if not password():
        if deployed():
            raise HTTPException(503, 'Set APP_PASSWORD in Vercel, then redeploy.')
    elif not secrets.compare_digest(body.password, password()):
        raise HTTPException(401, 'Incorrect password.')
    response.set_cookie('ict_session', session_token(int(time.time()) + 8 * 3600),
                        max_age=8 * 3600, httponly=True, secure=deployed(), samesite='strict', path='/')
    return {'ok': True}


@app.delete('/api/session')
def logout(response: Response):
    response.delete_cookie('ict_session', path='/')
    return {'ok': True}


@app.post('/api/import', dependencies=[Depends(authenticated)])
async def import_sheet(file: UploadFile = File(...)):
    if Path(file.filename or '').suffix.lower() not in {'.xlsx', '.xlsm'}:
        raise HTTPException(400, 'Upload an .xlsx or .xlsm workbook.')
    content = await file.read(MAX_UPLOAD_BYTES + 1)
    try:
        nics = import_nics(content)
    except Exception as exc:
        raise HTTPException(400, str(exc) if isinstance(exc, ValueError) else 'Could not read this workbook.') from exc
    return {'rows': [{'nic': nic, 'valid': valid_nic(nic)} for nic in nics]}


class Lookup(BaseModel):
    nic: str = Field(min_length=1, max_length=40)
    year: str = Field(pattern=r'^[0-9]{4}$')
    captcha_token: str = Field(min_length=10, max_length=16384)


async def fetch_official(nic: str, token: str):
    # One valid human verification per lookup. No CAPTCHA solving or token reuse.
    async with httpx.AsyncClient(timeout=25) as client:
        response = await client.get(API_URL, params={'index': '', 'nic': nic, 'h-captcha-response': token},
                                    headers={'Accept': 'application/json'})
        response.raise_for_status()
        return response.json()


@app.post('/api/lookup', dependencies=[Depends(authenticated)])
async def lookup(body: Lookup):
    nic = normalize_nic(body.nic)
    if not valid_nic(nic):
        raise HTTPException(400, 'Enter a valid 12-digit NIC or old NIC ending in V/X.')
    try:
        data = await fetch_official(nic, body.captcha_token)
        return normalize_result(data, nic, body.year)
    except httpx.TimeoutException:
        raise HTTPException(504, 'The official results service timed out. Complete a fresh CAPTCHA and retry.')
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code in {400, 401, 403, 429}:
            raise HTTPException(422, 'Verification was rejected or the service is busy. Complete a fresh CAPTCHA on the official page using the helper, then retry.') from None
        raise HTTPException(502, 'The official results service is unavailable. Retry later.') from None
    except httpx.RequestError:
        raise HTTPException(502, 'Could not connect to the official results service.') from None
    except (ValueError, TypeError, KeyError):
        # Avoid returning upstream exception strings that could contain tokens or NICs.
        raise HTTPException(422, 'The result could not be verified for this NIC and year. Check the exam year and complete a fresh CAPTCHA on the official page.') from None


class Export(BaseModel):
    rows: list[dict[str, str | None]] = Field(max_length=MAX_ROWS)
    year: str = Field(default='2025', pattern=r'^[0-9]{4}$')


@app.post('/api/export', dependencies=[Depends(authenticated)])
def export(body: Export):
    data = export_workbook(body.rows)
    return StreamingResponse(io.BytesIO(data), media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                             headers={'Content-Disposition': f'attachment; filename="ICT_Results_{body.year}.xlsx"'})


@app.get('/api/helper-extension.zip', dependencies=[Depends(authenticated)])
def helper():
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED) as archive:
        for path in (ROOT / 'extension').iterdir():
            if path.is_file():
                archive.write(path, 'ict-results-helper/' + path.name)
    output.seek(0)
    return StreamingResponse(output, media_type='application/zip', headers={'Content-Disposition': 'attachment; filename="ict-results-helper.zip"'})
