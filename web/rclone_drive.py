"""Request-scoped OneDrive transfers using rclone credentials and Microsoft Graph.

Only a whitelisted OneDrive remote is accepted. No generic rclone command API,
remote-control server, shell, user-supplied executable or alternate token host.
"""
from __future__ import annotations
import configparser
from contextlib import contextmanager
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import tempfile
import time
from urllib.parse import quote
from uuid import uuid4

import psycopg
from web.core import MAX_UPLOAD_BYTES, import_workbook, update_workbook
from web.onedrive import (
    Graph, GraphError, OneDriveError, WORKBOOK_LOCKED_MESSAGE, locked_retry_delay,
    seal, unseal, cipher, item_path, share_path, microsoft_url,
)
from web.store import MissingFile

ROOT=Path(__file__).resolve().parents[1]
MAX_CONFIG_BYTES=65536
DEADLINE_SECONDS=35


class ConnectionBusy(OneDriveError):
    pass


def binary_path():
    bundled=ROOT/'vendor'/'rclone'
    if os.name!='nt' and bundled.is_file() and os.access(bundled,os.X_OK):
        return str(bundled)
    if not os.environ.get('VERCEL') and shutil.which('rclone'):
        return shutil.which('rclone')
    raise OneDriveError('OneDrive transfer executable is unavailable. Redeploy with the build step.')


def readiness():
    """Safe diagnostics for superadmin; never return credential values or paths."""
    issues=[]
    if not os.environ.get('ONEDRIVE_TOKEN_KEY','').strip():
        issues.append({'code':'token_key_missing','message':'Set ONEDRIVE_TOKEN_KEY in Vercel, then redeploy.'})
    else:
        try:cipher()
        except OneDriveError:
            issues.append({'code':'token_key_invalid','message':'ONEDRIVE_TOKEN_KEY is invalid. Generate a new Fernet key, update it in Vercel, then redeploy.'})
    try:binary_path()
    except OneDriveError:
        issues.append({'code':'rclone_unavailable','message':'rclone is missing from this deployment. Use the build command python tools/install_rclone.py, then redeploy.'})
    return {'ready':not issues,'issues':issues}


def configured():
    return readiness()['ready']


def require_configured():
    setup=readiness()
    if not setup['ready']:
        raise OneDriveError(' '.join(issue['message'] for issue in setup['issues']))


def normalize_config(value):
    if not isinstance(value,dict):
        raise OneDriveError('Upload a valid OneDrive connection file.')
    if 'remote' in value:
        value=value['remote']
    elif 'type' not in value:
        candidates=[v for v in value.values() if isinstance(v,dict) and v.get('type')=='onedrive']
        if len(candidates)!=1:
            raise OneDriveError('Export exactly one OneDrive connection.')
        value=candidates[0]
    if not isinstance(value,dict) or value.get('type')!='onedrive':
        raise OneDriveError('Only OneDrive connections are supported.')
    allowed={'type','token','drive_id','drive_type','root_folder_id','region','client_id','client_secret'}
    if set(value)-allowed or value.get('client_id') or value.get('client_secret'):
        raise OneDriveError('Use the setup helper to export a default OneDrive connection.')
    if value.get('drive_type') not in {'personal','business','documentLibrary'} or value.get('region','global') not in {'','global'}:
        raise OneDriveError('Unsupported OneDrive connection type or region.')
    for key in ('drive_id','root_folder_id'):
        if (key=='drive_id' or value.get(key)) and not re.fullmatch(r'[A-Za-z0-9_!#.\-]{1,300}',str(value.get(key,''))):
            raise OneDriveError('Invalid OneDrive identifier.')
    try:
        token=json.loads(value['token']) if isinstance(value.get('token'),str) else value['token']
        if not isinstance(token,dict) or not token.get('access_token') or not token.get('refresh_token'):
            raise ValueError
        if any(not isinstance(token[k],str) or len(token[k])>32000 or '\n' in token[k] or '\r' in token[k] for k in ('access_token','refresh_token')):
            raise ValueError
        if token.get('token_type','Bearer').lower()!='bearer':raise ValueError
    except (KeyError,ValueError,TypeError,AttributeError):
        raise OneDriveError('Connection credentials are incomplete. Run the setup helper again.') from None
    result={k:str(v) for k,v in value.items() if k not in {'client_id','client_secret','token'}}
    result['token']=json.dumps(token,separators=(',',':'))
    return result


def workbook_item_path(item):
    name=str(item.get('name',''))
    if not name or '/' in name or '\\' in name or any(ord(c)<32 for c in name) or not name.lower().endswith(('.xlsx','.xlsm')):
        raise OneDriveError('Select an Excel workbook.')
    drive_id=(item.get('parentReference') or {}).get('driveId')
    if not isinstance(drive_id,str) or not drive_id or not isinstance(item.get('id'),str) or not item['id']:
        raise OneDriveError('OneDrive did not return the workbook ID.')
    return item_path(drive_id,item['id'])


class Remote:
    def __init__(self,config):
        self.config=normalize_config(config);self.deadline=time.monotonic()+DEADLINE_SECONDS
        self.temp=None

    def __enter__(self):
        self.temp=tempfile.TemporaryDirectory(prefix='results-drive-',dir='/tmp' if os.environ.get('VERCEL') else None)
        self.folder=Path(self.temp.name);self.config_file=self.folder/'connection.conf'
        self.write_config(self.config)
        return self

    def __exit__(self,*args):
        self.temp.cleanup()

    def write_config(self,value):
        config=configparser.ConfigParser(interpolation=None);config['cloud']=value
        with self.config_file.open('w',encoding='utf-8') as file:config.write(file)
        self.config_file.chmod(0o600)

    def read_token(self):
        config=configparser.ConfigParser(interpolation=None);config.read(self.config_file,encoding='utf-8')
        if config.has_option('cloud','token'):
            candidate={**self.config,'token':config['cloud']['token']}
            self.config['token']=normalize_config(candidate)['token']

    def run(self,*args):
        remaining=self.deadline-time.monotonic()
        if remaining<1:raise OneDriveError('OneDrive sync timed out. Retry sync.')
        command=[binary_path(),'--config',str(self.config_file),'--log-level','ERROR','--retries','1',
                 '--low-level-retries','1','--contimeout','8s','--timeout','12s',*map(str,args)]
        # No application secrets, inherited RCLONE_* overrides or external command hooks.
        env={k:v for k,v in os.environ.items() if k in {'PATH','SSL_CERT_FILE','SSL_CERT_DIR','HTTPS_PROXY','HTTP_PROXY','NO_PROXY'}}
        try:
            result=subprocess.run(command,capture_output=True,timeout=max(1,remaining),env=env,check=False)
        except subprocess.TimeoutExpired:
            raise OneDriveError('OneDrive sync timed out. Retry sync.') from None
        except OSError:
            raise OneDriveError('OneDrive transfer could not start.') from None
        finally:
            self.read_token()
        if result.returncode:
            # Never return provider stderr: it can contain tokens, signed URLs and paths.
            error=result.stderr.lower()
            if b'412' in error or b'precondition' in error:
                raise OneDriveError('Workbook changed during sync. Retry sync.')
            if b'401' in error or b'invalid_grant' in error:
                raise OneDriveError('OneDrive authorization expired. Reconnect the account.')
            if args[0]=='about':
                raise OneDriveError('OneDrive could not verify the connected drive. Check the connection and retry.')
            if b'403' in error:
                raise OneDriveError('OneDrive denied access to this workbook.')
            raise OneDriveError('OneDrive transfer failed. Check access and retry sync.')
        return result.stdout

    def refresh(self):
        self.run('about','cloud:','--json')

    @property
    def graph(self):
        remaining=self.deadline-time.monotonic()
        if remaining<1:raise OneDriveError('OneDrive sync timed out. Retry sync.')
        return Graph(json.loads(self.config['token'])['access_token'],timeout=min(10,remaining))

    def download(self,item):
        if int(item.get('size',MAX_UPLOAD_BYTES+1))>MAX_UPLOAD_BYTES:
            raise OneDriveError('Workbook exceeds 3 MB.')
        return self.graph.download(workbook_item_path(item),deadline=self.deadline)

    def upload(self,item,content):
        etag=item.get('eTag')
        if not isinstance(etag,str) or not etag or len(etag)>500 or '\n' in etag or '\r' in etag:
            raise OneDriveError('Workbook version is unavailable. Refusing to overwrite it.')
        if len(content)>MAX_UPLOAD_BYTES:
            raise OneDriveError('Updated workbook exceeds 3 MB.')
        # Update the resolved file without resolving its name or parent folder.
        path=workbook_item_path(item)
        saved=self.graph.request('PUT',path+'/content',content=content,
                                 headers={'Content-Type':'application/octet-stream','If-Match':etag})
        if not isinstance(saved,dict) or saved.get('id')!=item['id']:
            raise OneDriveError('Microsoft did not confirm the workbook update. Retry sync.')


@contextmanager
def connection(store,connection_id):
    error=None
    with store.transaction() as conn:
        conn.execute("SET LOCAL lock_timeout='3s'")
        if not conn.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0)) AS ok",('drive-connection:'+str(connection_id),)).fetchone()['ok']:
            raise ConnectionBusy('OneDrive connection is busy.')
        row=conn.execute('SELECT * FROM result_onedrive_connections WHERE id=%s FOR UPDATE',(connection_id,)).fetchone()
        if not row or row['provider']!='rclone':
            raise OneDriveError('Reconnect this account using the OneDrive connection file.')
        original=unseal(row['encrypted_cache'])
        with Remote(original) as remote:
            try:yield remote,row
            except Exception as exc:error=exc
            finally:
                if remote.config!=original:
                    conn.execute('UPDATE result_onedrive_connections SET encrypted_cache=%s,refreshed_at=now() WHERE id=%s',
                                 (seal(remote.config),connection_id))
    if error:raise error


def connect_import(store,config,label=''):
    require_configured()
    config=normalize_config(config)
    with Remote(config) as remote:
        remote.refresh()
        drive=remote.graph.request('GET','/drives/'+quote(config['drive_id'],safe='')+'?$select=id,driveType')
        if drive.get('id')!=config['drive_id'] or drive.get('driveType')!=config['drive_type']:
            raise OneDriveError('OneDrive identity does not match the connection file.')
        try:
            profile=remote.graph.request('GET','/me?$select=id,displayName,mail,userPrincipalName')
        except GraphError as exc:
            if exc.status_code not in (401,403):
                raise
            profile={}
        account_id=profile.get('id')
        personal_key=None
        if not isinstance(account_id,str) or not account_id:
            # The default rclone grant can read drives but lacks User.Read for /me.
            own_drive=remote.graph.request('GET','/me/drive?$select=id,owner')
            profile=(own_drive.get('owner') or {}).get('user') or {}
            account_id=profile.get('id')
            # Microsoft can omit the owner ID on personal drives. The /me route
            # identifies the sign-in independently of the selected drive.
            own_drive_id=own_drive.get('id')
            if config['drive_type']=='personal' and isinstance(own_drive_id,str) and own_drive_id:
                personal_key=f"rclone-personal:{own_drive_id}:{config['drive_id']}"
        account_key='rclone:'+account_id+':'+config['drive_id'] if isinstance(account_id,str) and account_id else None
        if not account_key and not personal_key:
            raise OneDriveError('Microsoft did not return the signed-in OneDrive account identity.')
        encrypted=seal(remote.config)
        name=(label or str(profile.get('displayName') or 'OneDrive'))[:200]
        email=str(profile.get('mail') or profile.get('userPrincipalName') or profile.get('email') or '')[:300]
    with store.transaction() as conn:
        key=account_key or personal_key
        if personal_key:
            conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",(personal_key,))
        if account_key and personal_key:
            existing=conn.execute('SELECT 1 FROM result_onedrive_connections WHERE account_key=%s',
                                  (personal_key,)).fetchone()
            if existing:
                key=personal_key
        saved=conn.execute('''INSERT INTO result_onedrive_connections(id,account_key,display_name,email,encrypted_cache,provider)
            VALUES (%s,%s,%s,%s,%s,'rclone') ON CONFLICT(account_key) DO UPDATE SET
            display_name=excluded.display_name,email=excluded.email,encrypted_cache=excluded.encrypted_cache,
            provider='rclone',refreshed_at=now() RETURNING id''',
            (uuid4(),key,name,email,encrypted)).fetchone()
        # Existing Graph links for this verified drive retain all database results.
        conn.execute('''UPDATE result_onedrive_files l
            SET connection_id=%s,account_key=%s,sync_error='Reconnected. Retry sync.',sync_retry_at=NULL
            WHERE l.drive_id=%s AND (l.connection_id IS NULL OR EXISTS(
              SELECT 1 FROM result_onedrive_connections c WHERE c.id=l.connection_id AND c.provider<>'rclone'))''',
            (saved['id'],key,config['drive_id']))
    return {'id':str(saved['id']),'name':name}


def resolve(store,connection_id,value):
    with connection(store,connection_id) as (remote,row):
        remote.refresh()
        if value.startswith(('https://','http://')):
            if not microsoft_url(value):raise OneDriveError('Enter a Microsoft sharing link or a OneDrive workbook path.')
            item=remote.graph.request('GET',share_path(value),headers={'Prefer':'redeemSharingLink'})
            item=item.get('remoteItem') or item
        else:
            path=PurePosixPath(value.replace('\\','/'))
            if not value.strip() or path.is_absolute() or any(p in {'.','..'} for p in value.replace('\\','/').split('/')) or ':' in value or len(value)>2048:
                raise OneDriveError('Enter a relative workbook path, such as Classes/2025.xlsx.')
            root=remote.config.get('root_folder_id')
            prefix=('/items/'+quote(root.split('#')[-1],safe='')) if root else '/root'
            item=remote.graph.request('GET','/drives/'+quote(remote.config['drive_id'],safe='')+prefix+':/'+quote(str(path),safe='/'))
        if not item.get('file') or not item.get('id'):
            raise OneDriveError('Select an Excel workbook.')
        content=remote.download(item)
        drive_id=item['parentReference']['driveId']
        latest=remote.graph.request('GET',item_path(drive_id,item['id'])+'?$select=eTag')
        if not item.get('eTag') or latest.get('eTag')!=item['eTag']:
            raise OneDriveError('Workbook changed during import. Try again.')
        return {**item,'drive_id':drive_id,'item_id':item['id']},content


def link(store,file_id,connection_id,item):
    with store.transaction() as conn:
        account=conn.execute("SELECT account_key FROM result_onedrive_connections WHERE id=%s AND provider='rclone'",(connection_id,)).fetchone()
        if not account:raise OneDriveError('OneDrive account disconnected.')
        conn.execute('''INSERT INTO result_onedrive_files(file_id,connection_id,account_key,drive_id,item_id,web_url)
            VALUES (%s,%s,%s,%s,%s,%s)''',(file_id,connection_id,account['account_key'],item['drive_id'],item['item_id'],item.get('webUrl','')))


def disconnect(store,connection_id):
    with store.transaction() as conn:
        if not conn.execute('DELETE FROM result_onedrive_connections WHERE id=%s RETURNING id',(connection_id,)).fetchone():
            raise OneDriveError('OneDrive account already disconnected.')
        conn.execute("""UPDATE result_onedrive_files SET sync_error='OneDrive account disconnected.',sync_retry_at=NULL
            WHERE connection_id IS NULL""")


def sync(store,file_id):
    try:
        # This lock serializes cloud publishers, without blocking result saves.
        with store.transaction() as conn:
            if not conn.execute('SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0)) AS ok',('drive-file:'+str(file_id),)).fetchone()['ok']:
                return False
            linked=conn.execute('''SELECT *,sync_retry_at>clock_timestamp() AS retry_wait
                FROM result_onedrive_files WHERE file_id=%s''',(file_id,)).fetchone()
            if not linked:return True
            if linked['retry_wait']:return False
            try:
                file,records=store.snapshot(file_id)
                if linked['synced_revision']>=file['revision'] and not linked['sync_error']:return True
                with connection(store,linked['connection_id']) as (remote,account):
                    remote.refresh();path=item_path(linked['drive_id'],linked['item_id'])
                    item=remote.graph.request('GET',path)
                    content=remote.download(item)
                    imported=import_workbook(content)
                    if imported.has_title_row!=file['has_title_row'] or [r['NIC'] for r in imported.records]!=[r['NIC'] for r in records]:
                        raise OneDriveError('NIC rows changed in OneDrive. Restore the original NIC layout before syncing.')
                    # Preserve manually populated remote cells when the app has no value.
                    merged = []
                    for record, original in zip(records, imported.records):
                        row = {key: record.get(key) or value for key, value in original.items()}
                        if record.get('_invalid'):
                            row['_invalid'] = True
                        merged.append(row)
                    if merged!=imported.records:
                        updated=update_workbook(content,merged,has_title_row=file['has_title_row'])
                        if updated!=content:
                            remote.upload(item,updated)
            except (ConnectionBusy,psycopg.errors.LockNotAvailable):return False
            except MissingFile:return True
            except Exception as exc:
                message=str(exc) if isinstance(exc,OneDriveError) else 'OneDrive sync failed. Retry sync.'
                delay=locked_retry_delay(exc.retry_after) if isinstance(exc,GraphError) and exc.status_code==423 else None
                conn.execute('''UPDATE result_onedrive_files
                    SET sync_error=%s,sync_retry_at=clock_timestamp()+(%s * interval '1 second')
                    WHERE file_id=%s AND connection_id IS NOT DISTINCT FROM %s''',
                    (message,delay,file_id,linked['connection_id']))
                return False
            # A result committed during this transfer leaves the file pending.
            conn.execute('''UPDATE result_onedrive_files
                SET synced_revision=%s,last_synced_at=now(),sync_error='',sync_retry_at=NULL
                WHERE file_id=%s AND connection_id=%s''',(file['revision'],file_id,linked['connection_id']))
        return True
    except (ConnectionBusy,psycopg.errors.LockNotAvailable):return False
