"""OneDrive request isolation, transfer fencing and workbook import regressions.
No live Microsoft account or CAPTCHA service is used.
"""
import io
from contextlib import nullcontext
import json
import os
from pathlib import Path
import subprocess
import unittest
from unittest.mock import MagicMock,patch
from uuid import UUID, uuid4

import httpx
from cryptography.fernet import Fernet
from openpyxl import Workbook,load_workbook
from web import rclone_drive as drive
from web.core import COLUMNS,import_workbook
from web.store import data_status


CONFIG={'type':'onedrive','drive_id':'drive-id','drive_type':'personal',
        'token':json.dumps({'access_token':'synthetic-access','refresh_token':'synthetic-refresh','token_type':'Bearer','expiry':'2099-01-01T00:00:00Z'})}
ITEM={'id':'item-id','name':'Class.xlsx','size':100,'eTag':'"version-1"','file':{'mimeType':'excel'},
      'parentReference':{'id':'parent-id','driveId':'drive-id'},'webUrl':'https://onedrive.live.com/test'}


def workbook(rows):
    book=Workbook();sheet=book.active
    for row in rows:sheet.append(row)
    sheet['B2'].number_format='@';sheet.column_dimensions['B'].width=28
    result=io.BytesIO();book.save(result);book.close();return result.getvalue()


class ImportRecognitionTests(unittest.TestCase):
    def test_custom_and_blank_headers_do_not_discard_saved_results(self):
        complete=['200012345678','Student',0,12,0,'Physical Science','A']
        partial=['912345678V','Partial',None,None,'-0.1200']
        for header in [['Class A'],['NIC','Name','District rank','Island rank','Z score','Stream','Grade'],['NIC',' Student Name ']]:
            imported=import_workbook(workbook([header,complete,partial,['200112345678']]))
            self.assertTrue(imported.has_title_row)
            self.assertEqual([data_status(r) for r in imported.records],['complete','partial','pending'])
            self.assertEqual(imported.records[0]['Z-Score'],'0')
            self.assertEqual(imported.records[0]['District Rank'],'0')
            self.assertEqual(imported.records[1]['Z-Score'],'-0.1200')

    def test_headerless_first_completed_student_is_preserved(self):
        imported=import_workbook(workbook([['200012345678','Student',1,2,'1.1000','Arts','A'],['912345678V','Partial']]))
        self.assertFalse(imported.has_title_row)
        self.assertEqual([data_status(r) for r in imported.records],['complete','partial'])


class DriveReadinessTests(unittest.TestCase):
    def test_missing_key_is_distinguished_from_missing_binary(self):
        with patch.dict(os.environ,{'ONEDRIVE_TOKEN_KEY':''}),patch.object(drive,'binary_path',return_value='/private/rclone'):
            status=drive.readiness()
        self.assertFalse(status['ready']);self.assertEqual([i['code'] for i in status['issues']],['token_key_missing'])

    def test_invalid_key_is_reported_without_echoing_its_value(self):
        with patch.dict(os.environ,{'ONEDRIVE_TOKEN_KEY':'malformed-private-value'}),patch.object(drive,'binary_path',return_value='/private/rclone'):
            status=drive.readiness()
        self.assertEqual(status['issues'][0]['code'],'token_key_invalid')
        self.assertNotIn('malformed-private-value',json.dumps(status))

    def test_missing_binary_is_reported_without_exposing_internal_paths(self):
        with patch.dict(os.environ,{'ONEDRIVE_TOKEN_KEY':Fernet.generate_key().decode()}),patch.object(drive,'binary_path',side_effect=drive.OneDriveError('/private/internal/path')):
            status=drive.readiness()
        self.assertFalse(status['ready']);self.assertEqual(status['issues'][0]['code'],'rclone_unavailable')
        self.assertNotIn('/private/internal/path',json.dumps(status))

    def test_all_missing_requirements_are_reported_together(self):
        with patch.dict(os.environ,{'ONEDRIVE_TOKEN_KEY':''}),patch.object(drive,'binary_path',side_effect=drive.OneDriveError('Unavailable')):
            status=drive.readiness()
        self.assertEqual({i['code'] for i in status['issues']},{'token_key_missing','rclone_unavailable'})

    def test_ready_requires_a_valid_key_and_available_binary(self):
        with patch.dict(os.environ,{'ONEDRIVE_TOKEN_KEY':Fernet.generate_key().decode()}),patch.object(drive,'binary_path',return_value='/private/rclone'):
            self.assertEqual(drive.readiness(),{'ready':True,'issues':[]});self.assertTrue(drive.configured())

    def test_incomplete_setup_cannot_start_credential_refresh(self):
        status={'ready':False,'issues':[{'code':'token_key_missing','message':'Set ONEDRIVE_TOKEN_KEY in Vercel, then redeploy.'}]}
        with patch.object(drive,'readiness',return_value=status),patch.object(drive,'Remote') as remote:
            with self.assertRaisesRegex(drive.OneDriveError,'ONEDRIVE_TOKEN_KEY'):
                drive.connect_import(MagicMock(),CONFIG)
            remote.assert_not_called()


class RcloneSecurityTests(unittest.TestCase):
    def test_rejects_remote_code_execution_hooks_and_alternate_providers(self):
        for option,value in [('type','local'),('token_url','https://evil.example/token'),('auth_url','https://evil.example'),
                             ('client_secret','secret'),('client_id','custom-app'),('config_refresh_token','cmd.exe'),('region','cn')]:
            with self.subTest(option=option),self.assertRaises(drive.OneDriveError):
                drive.normalize_config({**CONFIG,option:value})
        with self.assertRaises(drive.OneDriveError):drive.normalize_config({**CONFIG,'drive_id':'x\n[evil]'})

    def test_accepts_only_one_whitelisted_onedrive_remote(self):
        self.assertEqual(drive.normalize_config({'remote':CONFIG})['drive_id'],'drive-id')
        with self.assertRaises(drive.OneDriveError):drive.normalize_config({'a':CONFIG,'b':CONFIG})
        with self.assertRaises(drive.OneDriveError):drive.normalize_config({**CONFIG,'token':'{}'})

    def test_real_binary_uses_temporary_config_and_can_transfer_local_bytes(self):
        with drive.Remote(CONFIG) as remote:
            folder=remote.folder;source=folder/'source';target=folder/'target';source.write_bytes(b'workbook-test')
            self.assertEqual(remote.config_file.stat().st_mode&0o777,0o600)
            self.assertIn(b'rclone v',remote.run('version'))
            remote.run('copyto',source,target)
            self.assertEqual(target.read_bytes(),b'workbook-test')
        self.assertFalse(folder.exists())

    def test_upload_uses_workbook_id_and_one_conditional_put(self):
        item = {**ITEM, 'parentReference': {'driveId': 'drive-id'}}
        with drive.Remote(CONFIG) as remote, patch.object(httpx, 'request') as request:
            request.return_value = httpx.Response(200, json={'id': item['id']})
            remote.upload(item, b'workbook')
            request.assert_called_once()
            self.assertEqual(request.call_args.args, (
                'PUT', 'https://graph.microsoft.com/v1.0/drives/drive-id/items/item-id/content',
            ))
            self.assertEqual(request.call_args.kwargs['headers']['If-Match'], '"version-1"')
            self.assertEqual(request.call_args.kwargs['content'], b'workbook')
            self.assertFalse(request.call_args.kwargs['follow_redirects'])

            request.reset_mock()
            request.return_value = httpx.Response(412)
            with self.assertRaisesRegex(drive.OneDriveError, 'Workbook changed'):
                remote.upload(item, b'workbook')
            request.assert_called_once()

            request.reset_mock()
            request.return_value = httpx.Response(423, headers={'Retry-After': '45'})
            with self.assertRaisesRegex(drive.GraphError, 'workbook locked') as locked:
                remote.upload(item, b'workbook')
            self.assertEqual(locked.exception.retry_after, '45')
            request.assert_called_once()

            request.reset_mock()
            with self.assertRaises(drive.OneDriveError):
                remote.upload({**item, 'eTag': None}, b'workbook')
            request.assert_not_called()

    def test_subprocess_output_cannot_leak_credentials_and_does_not_inherit_app_secrets(self):
        with drive.Remote(CONFIG) as remote,patch.dict(os.environ,{'NONECAP_API':'private-app-secret','DATABASE_URL':'private-db-secret','RCLONE_CONFIG_CLOUD_TYPE':'local'}):
            result=subprocess.CompletedProcess([],1,stdout=b'',stderr=b'401 secret-access-token')
            with patch.object(subprocess,'run',return_value=result) as run:
                with self.assertRaises(drive.OneDriveError) as error:remote.run('about','cloud:','--json')
            self.assertNotIn('secret-access-token',str(error.exception))
            child=run.call_args.kwargs['env']
            self.assertNotIn('NONECAP_API',child);self.assertNotIn('DATABASE_URL',child)
            self.assertNotIn('RCLONE_CONFIG_CLOUD_TYPE',child)

    def test_timed_out_transfer_is_bounded_and_has_safe_error(self):
        with drive.Remote(CONFIG) as remote:
            with patch.object(subprocess,'run',side_effect=subprocess.TimeoutExpired('rclone',1)):
                with self.assertRaisesRegex(drive.OneDriveError,'timed out'):remote.run('about','cloud:','--json')


class RcloneApiTests(unittest.TestCase):
    def setUp(self):
        import test_web
        test_web.AuthAndApiTests.setUp(self)
        self.env=patch.dict(os.environ,{'SUPERADMIN_PASSWORD':'synthetic-super'})
        self.env.start();self.addCleanup(self.env.stop)
        self.store.session_active.return_value=True

    def signin(self,password):
        self.assertEqual(self.client.post('/api/session',json={'password':password}).status_code,200)

    def test_connection_import_is_superadmin_only_and_does_not_return_tokens(self):
        import app as server
        self.signin('test-admin-password')
        with patch.object(server.onedrive,'connect_import',return_value={'id':str(uuid4()),'name':'School'}) as connect:
            response=self.client.post('/api/superadmin/onedrive/connect',files={'file':('connection.json',json.dumps({'remote':CONFIG}).encode(),'application/json')})
            self.assertEqual(response.status_code,403);connect.assert_not_called()
            self.signin('synthetic-super')
            response=self.client.post('/api/superadmin/onedrive/connect',files={'file':('connection.json',json.dumps({'remote':CONFIG}).encode(),'application/json')})
            self.assertEqual(response.status_code,200)
            self.assertNotIn('synthetic-access',response.text);self.assertNotIn('synthetic-refresh',response.text)

    def test_invalid_config_hooks_are_rejected_without_starting_a_process(self):
        self.signin('synthetic-super')
        with patch.object(subprocess,'run') as execute:
            response=self.client.post('/api/superadmin/onedrive/connect',files={'file':('connection.json',json.dumps({'remote':{**CONFIG,'token_url':'https://evil.example'}}).encode(),'application/json')})
        self.assertEqual(response.status_code,400);execute.assert_not_called()

    def test_sync_requires_an_existing_file_and_uses_only_server_linked_credentials(self):
        import app as server
        from web.store import MissingFile
        self.signin('test-user-password')
        with patch.object(server.onedrive,'sync',return_value=False) as sync:
            response=self.client.post('/api/files/'+str(self.file_id)+'/onedrive/sync',json={'connection_id':str(uuid4())})
            self.assertEqual(response.status_code,200);self.assertEqual(response.json(),{'synced':False})
            sync.assert_called_once_with(self.store,self.file_id)
            self.store.get_file.side_effect=MissingFile
            response=self.client.post('/api/files/'+str(uuid4())+'/onedrive/sync',json={})
            self.assertEqual(response.status_code,404);self.assertEqual(sync.call_count,1)

    def test_setup_download_is_superadmin_only(self):
        self.signin('test-user-password');self.assertEqual(self.client.get('/api/superadmin/onedrive/setup').status_code,403)
        self.signin('synthetic-super');response=self.client.get('/api/superadmin/onedrive/setup')
        self.assertEqual(response.status_code,200);self.assertIn('attachment',response.headers['content-disposition'])


@unittest.skipUnless(os.environ.get('TEST_DATABASE_URL'),'Set TEST_DATABASE_URL for isolated SQL tests.')
class RcloneDatabaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import psycopg
        from psycopg import sql
        from psycopg.conninfo import make_conninfo
        from web.store import PostgresStore
        cls.base=os.environ['TEST_DATABASE_URL'];cls.schema='rclone_test_'+uuid4().hex
        with psycopg.connect(cls.base) as conn:conn.execute(sql.SQL('CREATE SCHEMA {}').format(sql.Identifier(cls.schema)))
        cls.store=PostgresStore(make_conninfo(cls.base,options='-c search_path='+cls.schema));cls.store.initialize()

    @classmethod
    def tearDownClass(cls):
        import psycopg
        from psycopg import sql
        with psycopg.connect(cls.base) as conn:conn.execute(sql.SQL('DROP SCHEMA {} CASCADE').format(sql.Identifier(cls.schema)))

    def setUp(self):
        self.env=patch.dict(os.environ,{'ONEDRIVE_TOKEN_KEY':Fernet.generate_key().decode()});self.env.start();self.addCleanup(self.env.stop)
        with self.store.transaction() as conn:
            conn.execute('TRUNCATE result_files,result_onedrive_connections CASCADE')
        self.connection=uuid4();self.file=uuid4()
        with self.store.transaction() as conn:
            conn.execute("INSERT INTO result_onedrive_connections(id,account_key,display_name,email,encrypted_cache,provider) VALUES (%s,'account','School','test@example.com',%s,'rclone')",(self.connection,drive.seal(CONFIG)))
        self.nic='200012345678';self.store.create_file(self.file,'Class.xlsx','2025',{'url':'blob','pathname':'path'},[{'NIC':self.nic,'Student Name':'Student'}])
        drive.link(self.store,self.file,self.connection,{**ITEM,'drive_id':'drive-id','item_id':'item-id'})
        self.remote=MagicMock();self.remote.config=CONFIG.copy();self.remote.graph.request.return_value=ITEM
        self.remote.download.return_value=workbook([['Custom title'],[self.nic]])
        self.remote.__enter__.return_value=self.remote

    def test_credential_rotation_is_encrypted_and_retained_after_operation_failure(self):
        self.remote.config={**CONFIG,'token':json.dumps({'access_token':'rotated','refresh_token':'rotated-refresh'})}
        with patch.object(drive,'Remote',return_value=self.remote):
            with self.assertRaises(drive.OneDriveError):
                with drive.connection(self.store,self.connection):raise drive.OneDriveError('Provider unavailable')
        with self.store.transaction() as conn:
            stored=conn.execute('SELECT encrypted_cache FROM result_onedrive_connections WHERE id=%s',(self.connection,)).fetchone()['encrypted_cache']
        self.assertNotIn('rotated',stored);self.assertIn('rotated',drive.unseal(stored)['token'])

    def test_reconnect_uses_drive_owner_when_profile_access_is_denied(self):
        profile = {'id': 'microsoft-account', 'displayName': 'Personal OneDrive'}
        verified_drive = {'id': CONFIG['drive_id'], 'driveType': 'personal'}
        with self.store.transaction() as conn:
            conn.execute('UPDATE result_onedrive_connections SET account_key=%s WHERE id=%s',
                         ('rclone:microsoft-account:drive-id', self.connection))
        refreshed = {**CONFIG, 'token': json.dumps({
            'access_token': 'new-access', 'refresh_token': 'new-refresh', 'token_type': 'Bearer',
        })}
        with patch.object(drive.Remote, 'refresh'), patch.object(httpx, 'request') as graph:
            graph.side_effect = [
                httpx.Response(200, json=verified_drive),
                httpx.Response(401, json={'error': {'code': 'InvalidAuthenticationToken'}}),
                httpx.Response(200, json={'owner': {'user': profile}}),
            ]
            self.assertEqual(drive.connect_import(self.store, refreshed),
                             {'id': str(self.connection), 'name': 'Personal OneDrive'})
            self.assertTrue(graph.call_args.args[1].endswith('/me/drive?$select=id,owner'))
            graph.side_effect = None
            graph.reset_mock()
            graph.return_value = httpx.Response(401)
            with self.assertRaisesRegex(drive.OneDriveError, 'authorization expired'):
                drive.connect_import(self.store, CONFIG)
            graph.assert_called_once()
        with self.store.transaction() as conn:
            link = conn.execute('SELECT connection_id FROM result_onedrive_files WHERE file_id=%s',
                                (self.file,)).fetchone()
            saved = conn.execute('SELECT encrypted_cache FROM result_onedrive_connections WHERE id=%s',
                                 (self.connection,)).fetchone()
        self.assertEqual(link['connection_id'], self.connection)
        self.assertEqual(json.loads(drive.unseal(saved['encrypted_cache'])['token'])['access_token'], 'new-access')

    def test_personal_onedrive_can_connect_when_graph_omits_the_owner_id(self):
        drive_metadata = {'id': CONFIG['drive_id'], 'driveType': 'personal'}
        profile = {'displayName': 'Personal OneDrive'}

        def request(method, url, **kwargs):
            if '/drives/' in url:
                return httpx.Response(200, json=drive_metadata)
            if '/me/drive?' in url:
                return httpx.Response(200, json={**drive_metadata, 'owner': {'user': profile}})
            return httpx.Response(403)

        with patch.object(drive.Remote, 'refresh'), patch.object(httpx, 'request', side_effect=request):
            connected = drive.connect_import(self.store, CONFIG)
            self.assertEqual(connected['name'], 'Personal OneDrive')
            self.assertEqual(drive.connect_import(self.store, CONFIG), connected)
            profile['id'] = 'microsoft-account'
            self.assertEqual(drive.connect_import(self.store, CONFIG), connected)

        with patch.object(drive.Remote, 'refresh'), patch.object(httpx, 'request', side_effect=[
            httpx.Response(200, json=drive_metadata),
            httpx.Response(403),
            httpx.Response(200, json={'owner': {'user': {'displayName': 'Missing ID'}}}),
        ]):
            with self.assertRaisesRegex(drive.OneDriveError, 'signed-in OneDrive account identity'):
                drive.connect_import(self.store, CONFIG)

    def test_completed_and_partial_uploads_are_classified_and_only_remaining_nic_is_claimed(self):
        self.store.delete_file(self.file,lambda *args:None)
        records=import_workbook(workbook([['Custom title'],[self.nic,'Complete',1,2,'1.2000','Arts','A'],['912345678V','Partial'],['200112345678']])).records
        self.store.create_file(self.file,'Class.xlsx','2025',{'url':'blob','pathname':'path'},records)
        info=self.store.get_file(self.file);self.assertEqual((info['complete'],info['partial'],info['remaining']),(1,1,2))
        claimed=[self.store.claim(self.file,'worker-'+str(i)) for i in range(2)]
        self.assertNotIn(self.nic,[i['nic'] for i in claimed])

    def test_real_upload_endpoint_returns_imported_complete_and_partial_counts(self):
        import app as server
        from fastapi.testclient import TestClient
        env={'APP_PASSWORD':'synthetic-user','ADMIN_PASSWORD':'synthetic-admin','SUPERADMIN_PASSWORD':'synthetic-super','VERCEL':''}
        blob=MagicMock();blob.put.return_value={'url':'blob','pathname':'uploaded'}
        server.app.dependency_overrides[server.get_store]=lambda:self.store
        server.app.dependency_overrides[server.get_blobs]=lambda:blob
        try:
            with patch.dict(os.environ,env),patch.object(server,'try_snapshot',return_value=True),TestClient(server.app) as client:
                self.assertEqual(client.post('/api/session',json={'password':'synthetic-admin'}).status_code,200)
                content=workbook([['Class list'],[self.nic,'Student',1,2,'0.0000','Arts','A'],['912345678V','Partial']])
                response=client.post('/api/admin/files',files={'file':('Already filled.xlsx',content,'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')},data={'year':'2025'})
                self.assertEqual(response.status_code,200,response.text)
                result=response.json();self.assertEqual((result['complete'],result['partial'],result['remaining']),(1,1,1))
        finally:server.app.dependency_overrides.clear()

    def test_adding_sharing_link_downloads_the_resolved_workbook_by_id(self):
        import app as server
        from fastapi.testclient import TestClient

        link = 'https://1drv.ms/x/example-workbook'
        download_url = 'https://my.microsoftpersonalcontent.com/download'
        delivery_url = 'https://example.svc.ms/workbook'
        item = {**ITEM, 'id': 'linked-item'}
        content = workbook([['NIC'], [self.nic]])
        env = {'APP_PASSWORD': 'synthetic-user', 'ADMIN_PASSWORD': 'synthetic-admin',
               'SUPERADMIN_PASSWORD': 'synthetic-super', 'VERCEL': ''}
        blobs = MagicMock()
        blobs.put.return_value = {'url': 'blob', 'pathname': 'imported'}
        server.app.dependency_overrides[server.get_store] = lambda: self.store
        server.app.dependency_overrides[server.get_blobs] = lambda: blobs
        self.addCleanup(server.app.dependency_overrides.clear)

        with patch.dict(os.environ, env), patch.object(drive.Remote, 'run') as rclone, \
             patch.object(server, 'try_snapshot', return_value=True), \
             patch.object(drive, 'sync') as sync, \
             patch.object(httpx, 'request', side_effect=[
                 httpx.Response(200, json=item),
                 httpx.Response(302, headers={'Location': download_url}),
                 httpx.Response(200, json={'eTag': item['eTag']}),
             ]) as graph, \
             patch.object(httpx, 'stream', side_effect=[
                 nullcontext(httpx.Response(302, headers={'Location': delivery_url})),
                 nullcontext(httpx.Response(302, headers={'Location': '/content'})),
                 nullcontext(httpx.Response(200, content=content)),
             ]) as stream, \
             TestClient(server.app) as client:
            self.assertEqual(client.post('/api/session', json={'password': 'synthetic-super'}).status_code, 200)
            response = client.post('/api/superadmin/onedrive/files', json={
                'connection_id': str(self.connection), 'url': link, 'year': '2025',
            })

        self.assertEqual(response.status_code, 200, response.text)
        sync.assert_called_once_with(self.store, UUID(response.json()['id']))
        rclone.assert_called_once_with('about', 'cloud:', '--json')
        _, share_url = graph.call_args_list[0].args
        self.assertTrue(share_url.endswith(drive.share_path(link)))
        self.assertTrue(graph.call_args_list[1].args[1].endswith('/drives/drive-id/items/linked-item/content'))
        self.assertTrue(graph.call_args_list[2].args[1].endswith('/drives/drive-id/items/linked-item?$select=eTag'))
        self.assertEqual([request.args for request in stream.call_args_list], [
            ('GET', download_url), ('GET', delivery_url), ('GET', 'https://example.svc.ms/content'),
        ])
        self.assertTrue(all('headers' not in request.kwargs for request in stream.call_args_list))
        self.assertEqual(blobs.put.call_args.args[1], content)
        with self.store.transaction() as conn:
            saved = conn.execute('SELECT connection_id FROM result_onedrive_files WHERE item_id=%s',
                                 ('linked-item',)).fetchone()
        self.assertEqual(saved['connection_id'], self.connection)

    def test_transfer_preserves_formatting_and_leaves_newer_database_revision_pending(self):
        def edit_during_transfer(*args):
            # A student save remains possible while cloud I/O is in progress.
            item=self.store.claim(self.file,'concurrent-worker')
            self.store.finish(self.file,item['id'],'concurrent-worker',item['lease_token'],{'ICT Grade':'A'})
        self.remote.upload.side_effect=edit_during_transfer
        with patch.object(drive,'Remote',return_value=self.remote):self.assertTrue(drive.sync(self.store,self.file))
        updated=self.remote.upload.call_args.args[1]
        book=load_workbook(io.BytesIO(updated));self.addCleanup(book.close)
        self.assertEqual(book.active['B2'].value,'Student');self.assertEqual(book.active.column_dimensions['B'].width,28)
        self.assertEqual(book.active['B2'].number_format,'@')
        self.assertFalse(self.store.get_file(self.file)['onedrive_synced'])
        self.assertEqual(self.store.rows(self.file)[0]['values']['ICT Grade'],'A')

    def test_changed_nic_layout_does_not_upload_and_keeps_saved_database_results(self):
        self.remote.download.return_value=workbook([['Title'],['912345678V']])
        with patch.object(drive,'Remote',return_value=self.remote):self.assertFalse(drive.sync(self.store,self.file))
        self.remote.upload.assert_not_called()
        self.assertEqual(self.store.rows(self.file)[0]['values']['Student Name'],'Student')

    def test_conflict_keeps_pending_state_and_never_uses_unconditional_retry(self):
        self.remote.upload.side_effect=drive.OneDriveError('Workbook changed during sync. Retry sync.')
        with patch.object(drive,'Remote',return_value=self.remote):self.assertFalse(drive.sync(self.store,self.file))
        self.assertEqual(self.remote.upload.call_count,1);self.assertFalse(self.store.get_file(self.file)['onedrive_synced'])

    def test_locked_workbook_retries_after_deadline_with_latest_saved_result(self):
        self.remote.upload.side_effect = [
            drive.GraphError(423, drive.WORKBOOK_LOCKED_MESSAGE, retry_after='45'), None,
        ]
        with patch.object(drive, 'Remote', return_value=self.remote):
            self.assertFalse(drive.sync(self.store, self.file))
            self.assertFalse(drive.sync(self.store, self.file))
            self.remote.upload.assert_called_once()
            self.assertIsNotNone(self.store.get_file(self.file)['onedrive_retry_at'])
            item = self.store.claim(self.file, 'worker')
            self.store.finish(self.file, item['id'], 'worker', item['lease_token'], {'ICT Grade': 'A'})
            with self.store.transaction() as conn:
                state = conn.execute("""SELECT sync_error,sync_retry_at>clock_timestamp()+interval '30 seconds' AS waiting
                    FROM result_onedrive_files WHERE file_id=%s""", (self.file,)).fetchone()
                self.assertEqual(state['sync_error'], drive.WORKBOOK_LOCKED_MESSAGE)
                self.assertTrue(state['waiting'])
                conn.execute("""UPDATE result_onedrive_files SET sync_retry_at=clock_timestamp()-interval '1 second'
                    WHERE file_id=%s""", (self.file,))
            self.assertTrue(drive.sync(self.store, self.file))
        status = self.store.get_file(self.file)
        self.assertTrue(status['onedrive_synced'])
        self.assertIsNone(status['onedrive_retry_at'])
        self.assertEqual(self.remote.upload.call_count, 2)
        content = self.remote.upload.call_args.args[1]
        self.assertEqual(import_workbook(content).records[0]['ICT Grade'], 'A')

    def test_sync_skips_upload_when_onedrive_has_the_saved_values(self):
        self.remote.download.return_value = workbook([['Title'], [self.nic, 'Student']])
        with patch.object(drive, 'Remote', return_value=self.remote):
            self.assertTrue(drive.sync(self.store, self.file))
        self.remote.upload.assert_not_called()
        self.assertTrue(self.store.get_file(self.file)['onedrive_synced'])

    def test_disconnect_retains_file_and_original_workbook(self):
        with patch.object(drive,'Remote') as remote:
            drive.disconnect(self.store,self.connection)
            self.assertFalse(drive.sync(self.store,self.file));remote.assert_not_called()
        self.assertEqual(self.store.get_file(self.file)['total'],1)

    def test_parallel_publishers_use_one_transfer_and_other_returns_quickly(self):
        import threading
        from concurrent.futures import ThreadPoolExecutor
        entered=threading.Event();proceed=threading.Event()
        self.remote.download.side_effect=lambda *args:(entered.set(),proceed.wait(3),workbook([['Title'],[self.nic]]))[-1]
        with patch.object(drive,'Remote',return_value=self.remote),ThreadPoolExecutor(2) as pool:
            first=pool.submit(drive.sync,self.store,self.file);self.assertTrue(entered.wait(2))
            second=pool.submit(drive.sync,self.store,self.file)
            self.assertFalse(second.result(1));proceed.set();self.assertTrue(first.result(3))
        self.remote.upload.assert_called_once()


class DriveReadinessApiTests(unittest.TestCase):
    def setUp(self):
        import test_web
        test_web.AuthAndApiTests.setUp(self)
        env=patch.dict(os.environ,{'SUPERADMIN_PASSWORD':'synthetic-super'})
        env.start();self.addCleanup(env.stop)
        self.store.session_active.return_value=True
        self.store.dashboard.return_value={'sessions':[],'connections':[],'counts':{}}

    def signin(self,password):
        self.assertEqual(self.client.post('/api/session',json={'password':password}).status_code,200)

    def test_setup_diagnostics_are_visible_only_to_superadmin(self):
        for password in ['test-user-password','test-admin-password']:
            self.signin(password)
            self.assertEqual(self.client.get('/api/superadmin/overview').status_code,403)
        self.store.dashboard.assert_not_called()

    def test_overview_reports_safe_setup_issues_without_returning_key_values(self):
        self.signin('synthetic-super')
        with patch.dict(os.environ,{'ONEDRIVE_TOKEN_KEY':'private-malformed-value'}),patch.object(drive,'binary_path',return_value='/private/internal/rclone'):
            response=self.client.get('/api/superadmin/overview')
        self.assertEqual(response.status_code,200,response.text)
        self.assertFalse(response.json()['onedrive_configured'])
        self.assertEqual(response.json()['onedrive_setup']['issues'][0]['code'],'token_key_invalid')
        self.assertNotIn('private-malformed-value',response.text);self.assertNotIn('/private/internal/rclone',response.text)

    def test_incomplete_setup_rejects_connection_upload_without_contacting_microsoft(self):
        self.signin('synthetic-super')
        setup={'ready':False,'issues':[{'code':'token_key_missing','message':'Set ONEDRIVE_TOKEN_KEY in Vercel, then redeploy.'}]}
        with patch.object(drive,'readiness',return_value=setup),patch.object(drive,'Remote') as remote:
            response=self.client.post('/api/superadmin/onedrive/connect',files={'file':('connection.json',json.dumps({'remote':CONFIG}).encode(),'application/json')})
        self.assertEqual(response.status_code,400);remote.assert_not_called()
        self.assertIn('ONEDRIVE_TOKEN_KEY',response.json()['detail'])
        self.assertNotIn('synthetic-refresh',response.text)


if __name__=='__main__':unittest.main()
