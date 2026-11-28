"""Delegated Microsoft OAuth and allowlisted Business/SharePoint workbook writes.

No Graph proxy is exposed to clients. Tokens and MSAL state are encrypted at rest.
The linked workbook NIC layout is fixed at import; structural edits stop publishing.
"""
from __future__ import annotations

import base64
from email.utils import parsedate_to_datetime
import hashlib
import io
import json
import os
import re
import time
from urllib.parse import quote, urljoin, urlsplit
from uuid import uuid4

import httpx
import msal
from cryptography.fernet import Fernet, InvalidToken
from openpyxl import load_workbook
from web.core import COLUMNS, MAX_UPLOAD_BYTES, import_workbook, normalize_nic
from web.store import MissingFile

GRAPH='https://graph.microsoft.com/v1.0'
SCOPES=['Files.ReadWrite','User.Read']
DOWNLOAD_DOMAINS = (
    'sharepoint.com', 'sharepointonline.com', '1drv.com', '1drv.ms',
    'live.com', 'livefilestore.com', 'onedrive.com', 'svc.ms',
)
WORKBOOK_LOCKED_MESSAGE = 'OneDrive has the workbook locked. Close it in Excel or Excel for web. Sync will retry.'


class OneDriveError(Exception):
    pass


class GraphError(OneDriveError):
    def __init__(self, status_code, message, retry_after=None):
        super().__init__(message)
        self.status_code = status_code
        self.retry_after = retry_after


def locked_retry_delay(value):
    if not value:
        return 15
    if re.fullmatch(r'[0-9]{1,9}', value):
        return max(1, int(value))
    try:
        return max(1, parsedate_to_datetime(value).timestamp() - time.time())
    except (ValueError, TypeError, OverflowError, OSError):
        return 15


def cipher():
    try:
        return Fernet(os.environ.get('ONEDRIVE_TOKEN_KEY','').encode())
    except (ValueError,TypeError):
        raise OneDriveError('Set a valid ONEDRIVE_TOKEN_KEY.') from None


def configured():
    try:
        settings();cipher()
        return True
    except OneDriveError:
        return False


def settings():
    values={k:os.environ.get(k,'').strip() for k in ('MS_CLIENT_ID','MS_CLIENT_SECRET','MS_REDIRECT_URI')}
    if not all(values.values()):
        raise OneDriveError('Configure Microsoft client ID, secret and redirect URI.')
    uri=urlsplit(values['MS_REDIRECT_URI'])
    if not uri.hostname or uri.username or uri.password or (uri.scheme!='https' and not (uri.scheme=='http' and uri.hostname in {'localhost','127.0.0.1'})) or uri.path!='/api/superadmin/onedrive/callback' or uri.query or uri.fragment:
        raise OneDriveError('Invalid Microsoft redirect URI.')
    tenant=os.environ.get('MS_TENANT_ID','organizations')
    if not tenant or any(c not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-.' for c in tenant):
        raise OneDriveError('Invalid Microsoft tenant.')
    values['authority']='https://login.microsoftonline.com/'+tenant
    return values


def seal(value):
    return cipher().encrypt(json.dumps(value).encode()).decode()


def unseal(value):
    try:
        return json.loads(cipher().decrypt(value.encode()))
    except (InvalidToken,ValueError,TypeError):
        raise OneDriveError('Microsoft credentials cannot be decrypted. Reconnect the account.') from None


def client(cache=None):
    cfg=settings()
    return msal.ConfidentialClientApplication(cfg['MS_CLIENT_ID'],authority=cfg['authority'],
        client_credential=cfg['MS_CLIENT_SECRET'],token_cache=cache)


def start(store,session):
    cfg=settings();cipher()
    flow=client().initiate_auth_code_flow(SCOPES,redirect_uri=cfg['MS_REDIRECT_URI'],prompt='select_account')
    if not flow.get('auth_uri') or not flow.get('state'):
        raise OneDriveError('Could not start Microsoft sign-in.')
    state_hash=hashlib.sha256(flow['state'].encode()).hexdigest()
    with store.transaction() as conn:
        conn.execute('DELETE FROM result_microsoft_flows WHERE expires_at<now() OR sid=%s',(session['sid'],))
        conn.execute('INSERT INTO result_microsoft_flows(state_hash,sid,encrypted_flow) VALUES (%s,%s,%s)',
                     (state_hash,session['sid'],seal(flow)))
    return flow['auth_uri']


def callback(store,session,params):
    state=params.get('state','')
    if not state or len(state)>2048:
        raise OneDriveError('Microsoft sign-in expired. Try again.')
    with store.transaction() as conn:
        flow=conn.execute('''DELETE FROM result_microsoft_flows WHERE state_hash=%s AND sid=%s
            AND expires_at>now() RETURNING encrypted_flow''',
            (hashlib.sha256(state.encode()).hexdigest(),session['sid'])).fetchone()
    if not flow:
        raise OneDriveError('Microsoft sign-in expired. Try again.')
    cache=msal.SerializableTokenCache()
    try:
        result=client(cache).acquire_token_by_auth_code_flow(unseal(flow['encrypted_flow']),params)
    except ValueError:
        raise OneDriveError('Microsoft sign-in validation failed.') from None
    if 'access_token' not in result:
        raise OneDriveError('Microsoft sign-in was cancelled or denied.')
    accounts=cache.find(msal.TokenCache.CredentialType.ACCOUNT)
    if len(accounts)!=1:
        raise OneDriveError('Microsoft account could not be identified.')
    account=accounts[0]
    graph=Graph(result['access_token'])
    profile=graph.request('GET','/me?$select=id,displayName,mail,userPrincipalName')
    # Explicitly reject Personal drives rather than replacing an actively coedited file.
    drive=graph.request('GET','/me/drive?$select=driveType')
    if drive.get('driveType') not in {'business','documentLibrary'}:
        raise OneDriveError('Use OneDrive for Business or SharePoint. Personal OneDrive is not supported.')
    with store.transaction() as conn:
        saved=conn.execute('''INSERT INTO result_onedrive_connections(id,account_key,display_name,email,encrypted_cache)
            VALUES (%s,%s,%s,%s,%s) ON CONFLICT(account_key) DO UPDATE SET
            display_name=excluded.display_name,email=excluded.email,encrypted_cache=excluded.encrypted_cache,refreshed_at=now() RETURNING id''',
            (uuid4(),account['home_account_id'],str(profile.get('displayName') or '')[:200],
             str(profile.get('mail') or profile.get('userPrincipalName') or account.get('username') or '')[:300],seal(cache.serialize()))).fetchone()
        conn.execute("UPDATE result_onedrive_files SET connection_id=%s,sync_error='Reconnected. Retry sync.' WHERE account_key=%s AND connection_id IS NULL",(saved['id'],account['home_account_id']))


def access_token(store,connection_id):
    # One lock covers refresh and cache rotation across all Vercel instances.
    with store.transaction() as conn:
        row=conn.execute('SELECT * FROM result_onedrive_connections WHERE id=%s FOR UPDATE',(connection_id,)).fetchone()
        if not row:
            raise OneDriveError('Microsoft account disconnected. Ask superadmin to reconnect.')
        cache=msal.SerializableTokenCache();cache.deserialize(unseal(row['encrypted_cache']))
        auth=client(cache);accounts=auth.get_accounts()
        if not accounts:
            raise OneDriveError('Reconnect the Microsoft account.')
        result=auth.acquire_token_silent(SCOPES,account=accounts[0])
        if not result or 'access_token' not in result:
            raise OneDriveError('Microsoft authorization expired. Reconnect the account.')
        if cache.has_state_changed:
            conn.execute('UPDATE result_onedrive_connections SET encrypted_cache=%s,refreshed_at=now() WHERE id=%s',
                         (seal(cache.serialize()),connection_id))
        return result['access_token']


def microsoft_url(url):
    try:
        p=urlsplit(url);host=(p.hostname or '').lower()
        return p.scheme=='https' and not p.username and not p.password and p.port in (None,443) and (
            host in {'1drv.ms','onedrive.live.com'} or host.endswith('.sharepoint.com'))
    except ValueError:
        return False


def share_path(url):
    if not microsoft_url(url):
        raise OneDriveError('Enter a OneDrive for Business or SharePoint sharing link.')
    return '/shares/u!'+base64.urlsafe_b64encode(url.encode()).decode().rstrip('=')+'/driveItem'


class Graph:
    def __init__(self, token, timeout=15):
        self.token=token
        self.timeout=timeout

    def request(self, method, path, **kwargs):
        if not path.startswith('/') or path.startswith('//'):
            raise OneDriveError('Invalid Microsoft resource.')
        try:
            response=httpx.request(method,GRAPH+path,headers={**kwargs.pop('headers',{}),'Authorization':'Bearer '+self.token},
                                   timeout=self.timeout,follow_redirects=False,**kwargs)
            if response.status_code>=400:
                messages={401:'Microsoft authorization expired. Reconnect the account.',
                          403:'Microsoft denied access to this workbook.',404:'OneDrive workbook not found.',
                          409:'Workbook is busy. Retry sync.',412:'Workbook changed. Retry sync.',
                          423:WORKBOOK_LOCKED_MESSAGE,429:'Microsoft is busy. Retry sync later.'}
                raise GraphError(response.status_code,
                                 messages.get(response.status_code,'Microsoft workbook service unavailable. Retry sync.'),
                                 retry_after=response.headers.get('retry-after'))
            if response.status_code==204:
                return {}
            if response.is_redirect:
                return response
            return response.json()
        except (httpx.HTTPError,ValueError):
            raise OneDriveError('Microsoft workbook service unavailable. Retry sync.') from None

    def download(self,path,*,deadline=None):
        url=GRAPH+path+'/content'
        response=self.request('GET',path+'/content')
        if not isinstance(response,httpx.Response) or not response.is_redirect:
            raise OneDriveError('Microsoft workbook download unavailable.')
        # The download location is issued by Graph, never supplied by a browser.
        # Do not forward bearer tokens to preauthenticated download URLs.
        try:
            for _ in range(4):
                location=response.headers.get('location')
                if not location:
                    raise OneDriveError('Microsoft returned a download redirect without a location.')
                url=urljoin(url,location)
                timeout=self.timeout
                if deadline is not None:
                    timeout=min(timeout,deadline-time.monotonic())
                if timeout<=0:
                    raise OneDriveError('OneDrive workbook download timed out. Retry.')
                parts=urlsplit(url);host=(parts.hostname or '').lower()
                allowed_host=host in ('graph.microsoft.com','my.microsoftpersonalcontent.com') or any(
                    host==domain or host.endswith('.'+domain) for domain in DOWNLOAD_DOMAINS
                )
                if parts.scheme!='https' or parts.username is not None or parts.password is not None or parts.port not in (None,443) or not allowed_host:
                    safe_host=f' ({host})' if re.fullmatch(r'[a-z0-9.-]{1,253}',host) else ''
                    raise OneDriveError(f'Microsoft returned an unsupported download host{safe_host}.')
                with httpx.stream('GET',url,timeout=timeout,follow_redirects=False) as response:
                    if response.is_redirect:
                        continue
                    if response.status_code!=200:
                        raise OneDriveError('Microsoft workbook download unavailable.')
                    data=bytearray()
                    for block in response.iter_bytes():
                        if deadline is not None and time.monotonic()>=deadline:
                            raise OneDriveError('OneDrive workbook download timed out. Retry.')
                        data.extend(block)
                        if len(data)>MAX_UPLOAD_BYTES:
                            raise OneDriveError('Workbook exceeds 3 MB.')
                    return bytes(data)
        except httpx.TimeoutException:
            raise OneDriveError('OneDrive workbook download timed out. Retry.') from None
        except (httpx.HTTPError,ValueError):
            raise OneDriveError('Microsoft workbook download unavailable.') from None
        raise OneDriveError('Microsoft workbook download unavailable.')


def item_path(drive_id,item_id):
    return '/drives/'+quote(drive_id,safe='')+'/items/'+quote(item_id,safe='')


def resolve(store,connection_id,url):
    graph=Graph(access_token(store,connection_id))
    item=graph.request('GET',share_path(url),headers={'Prefer':'redeemSharingLink'})
    item=item.get('remoteItem') or item
    drive_id=item.get('parentReference',{}).get('driveId');item_id=item.get('id')
    if not drive_id or not item_id or not item.get('file') or not str(item.get('name','')).lower().endswith('.xlsx'):
        raise OneDriveError('Link an .xlsx workbook.')
    drive=graph.request('GET','/drives/'+quote(drive_id,safe='')+'?$select=driveType')
    if drive.get('driveType') not in {'business','documentLibrary'}:
        raise OneDriveError('Use OneDrive for Business or SharePoint. Personal OneDrive is not supported.')
    path=item_path(drive_id,item_id)
    content=graph.download(path)
    latest=graph.request('GET',path+'?$select=eTag')
    if not item.get('eTag') or latest.get('eTag')!=item['eTag']:
        raise OneDriveError('Workbook changed during import. Try again.')
    return {**item,'drive_id':drive_id,'item_id':item_id},content


def link(store,file_id,connection_id,item):
    with store.transaction() as conn:
        account=conn.execute('SELECT account_key FROM result_onedrive_connections WHERE id=%s',(connection_id,)).fetchone()
        if not account:
            raise OneDriveError('Microsoft account disconnected.')
        conn.execute('''INSERT INTO result_onedrive_files(file_id,connection_id,account_key,drive_id,item_id,web_url)
            VALUES (%s,%s,%s,%s,%s,%s)''',
            (file_id,connection_id,account['account_key'],item['drive_id'],item['item_id'],item.get('webUrl','')))


def disconnect(store,connection_id):
    with store.transaction() as conn:
        # FK retains linked files and results, removes their credential association.
        row=conn.execute('DELETE FROM result_onedrive_connections WHERE id=%s RETURNING id',(connection_id,)).fetchone()
        if not row:
            raise OneDriveError('Microsoft account already disconnected.')
        conn.execute("UPDATE result_onedrive_files SET sync_error='Microsoft account disconnected.' WHERE connection_id IS NULL")


def sync(store,file_id):
    try:
        with store.workbook_update(file_id) as (file,records,conn):
            linked=conn.execute('SELECT * FROM result_onedrive_files WHERE file_id=%s',(file_id,)).fetchone()
            if not linked:
                return True
            if linked['synced_revision']>=file['revision'] and not linked['sync_error']:
                return True
            graph=Graph(access_token(store,linked['connection_id']))
            path=item_path(linked['drive_id'],linked['item_id'])
            content=graph.download(path)
            imported=import_workbook(content)
            if imported.has_title_row!=file['has_title_row'] or [r['NIC'] for r in imported.records]!=[r['NIC'] for r in records]:
                raise OneDriveError('NIC rows changed in OneDrive. Restore the original NIC layout before syncing.')
            by_nic={r['NIC']:r for r in records}
            book=load_workbook(io.BytesIO(content),read_only=True,data_only=True)
            try:
                sheet=book.worksheets[0];sheet_name=sheet.title
                changes=[]
                for row in sheet.iter_rows(min_row=2 if file['has_title_row'] else 1,max_col=7):
                    nic=normalize_nic(row[0].value)
                    record=by_nic.get(nic)
                    if not record:
                        continue
                    values=[record.get(c) if record.get(c) and str(row[i+1].value or '')!=str(record[c]) else None for i,c in enumerate(COLUMNS[1:])]
                    if any(v is not None for v in values):
                        # Excel's values API can interpret leading formula characters.
                        values=["'"+v if isinstance(v,str) and v.startswith(('=','+','-','@')) else v for v in values]
                        changes.append((row[0].row,values))
            finally:
                book.close()
            # Only changed rows are written. Consecutive rows share one request.
            groups=[]
            for row,values in changes:
                if groups and groups[-1][0]+len(groups[-1][1])==row and len(groups[-1][1])<250:
                    groups[-1][1].append(values)
                else:
                    groups.append((row,[values]))
            if len(groups)>20:
                raise OneDriveError('Too many separated rows to sync at once. Use a workbook with consecutive NIC rows.')
            sheet_path=path+"/workbook/worksheets/"+quote(sheet_name,safe='')
            for row,values in groups:
                # Recheck NICs immediately before writing to avoid known row moves.
                check=graph.request('GET',sheet_path+f"/range(address='A{row}:A{row+len(values)-1}')?$select=values")
                wanted=[normalize_nic(v[0]) for v in check.get('values',[])]
                # Compare with the downloaded physical row layout (including duplicates).
                source=load_workbook(io.BytesIO(content),read_only=True,data_only=True)
                try:expected=[normalize_nic(source.worksheets[0].cell(n,1).value) for n in range(row,row+len(values))]
                finally:source.close()
                if wanted!=expected:
                    raise OneDriveError('NIC rows moved during sync. Restore their original positions and retry.')
                graph.request('PATCH',sheet_path+f"/range(address='B{row}:G{row+len(values)-1}')",json={'values':values})
            conn.execute('''UPDATE result_onedrive_files SET synced_revision=%s,last_synced_at=now(),sync_error=''
                WHERE file_id=%s''',(file['revision'],file_id))
        return True
    except MissingFile:
        # An admin deleted the file after its Blob save. Never recreate it.
        return True
    except OneDriveError as exc:
        with store.transaction() as conn:
            conn.execute('UPDATE result_onedrive_files SET sync_error=%s WHERE file_id=%s',(str(exc),file_id))
        return False
    except (httpx.HTTPError,ValueError,KeyError,TypeError):
        with store.transaction() as conn:
            conn.execute("UPDATE result_onedrive_files SET sync_error='OneDrive sync failed. Retry sync.' WHERE file_id=%s",(file_id,))
        return False
