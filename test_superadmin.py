"""Role/OAuth/presence tests. Real SQL runs only in an isolated TEST_DATABASE_URL schema."""
import io
import json
import os
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import MagicMock,patch
from uuid import uuid4

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from openpyxl import Workbook
import app as server
import test_web
import test_store
from web import onedrive
from web.core import COLUMNS


class SuperadminApiTests(unittest.TestCase):
    def setUp(self):
        test_web.AuthAndApiTests.setUp(self)
        env=patch.dict(os.environ,{'SUPERADMIN_PASSWORD':'test-super-password'})
        env.start();self.addCleanup(env.stop)
        self.store.session_active.return_value=True
        self.store.dashboard.return_value={'sessions':[],'connections':[],'counts':{}}

    signin=test_web.AuthAndApiTests.signin

    def super_signin(self):
        response=self.client.post('/api/session',json={'password':'test-super-password'})
        self.assertEqual(response.status_code,200,response.text)
        return response

    def test_third_password_routes_superadmin_and_inherits_file_controls(self):
        result=self.super_signin();self.assertEqual(result.json()['redirect'],'/superadmin')
        self.assertEqual(self.client.get('/api/config').json()['role'],'superadmin')
        self.client.get('/api/files');self.store.list_files.assert_called_with(admin=True,completed=False)
        self.assertEqual(self.client.get('/superadmin/data').status_code,200)
        self.assertEqual(self.client.get('/superadmin').status_code,200)
        self.assertNotIn('password',result.json())

    def test_permanent_delete_requires_explicit_confirmation(self):
        self.super_signin()
        url=f'/api/superadmin/files/{self.file_id}/permanent'
        with patch.object(server.history,'purge') as purge:
            for body,code in [({},422),({'confirmed':'true'},422),({'confirmed':False},400)]:
                self.assertEqual(self.client.request('DELETE',url,json=body).status_code,code)
            purge.assert_not_called()
            self.assertEqual(self.client.request('DELETE',url,json={'confirmed':True}).status_code,200)
            purge.assert_called_once()

    def test_every_privileged_endpoint_rejects_users_and_admins(self):
        routes=[('POST','/api/superadmin/compare',{'start':2025,'end':2026}),
                ('GET','/api/superadmin/activity/audit',None),('GET','/api/superadmin/activity/bin',None),
                ('GET','/api/superadmin/activity/duplicates',None),
                ('POST','/api/superadmin/files/'+str(uuid4())+'/restore',{}),
                ('GET','/superadmin/data',None),('GET','/api/superadmin/data/options',None),
                ('POST','/api/superadmin/data',{}),('POST','/api/superadmin/data/export',{}),
                ('DELETE','/api/superadmin/files/'+str(uuid4())+'/permanent',{'confirmed':True}),
                ('GET','/api/superadmin/overview',None),('POST','/api/superadmin/onedrive/connect',{}),
                ('GET','/api/superadmin/onedrive/callback?state=x&code=x',None),
                ('DELETE','/api/superadmin/onedrive/connections/'+str(uuid4()),{'confirmed':True}),
                ('POST','/api/superadmin/onedrive/files',{'url':'https://example.sharepoint.com/abc','year':'2025','connection_id':str(uuid4())})]
        for admin in (False,True):
            self.signin(admin)
            for method,url,body in routes:
                response=self.client.request(method,url,json=body)
                self.assertEqual(response.status_code,403,(admin,url,response.text))
        self.store.dashboard.assert_not_called()

    def test_superadmin_password_must_be_distinct_and_changing_it_invalidates_cookies(self):
        self.super_signin()
        with patch.dict(os.environ,{'SUPERADMIN_PASSWORD':'test-admin-password'}):
            self.assertEqual(self.client.post('/api/session',json={'password':'test-admin-password'}).status_code,503)
        with patch.dict(os.environ,{'SUPERADMIN_PASSWORD':'changed-super-password','SESSION_SECRET':'fixed-secret'}):
            self.assertEqual(self.client.get('/api/files').status_code,401)

    def test_fixed_signing_secret_does_not_prevent_password_revocation(self):
        with patch.dict(os.environ,{'SESSION_SECRET':'fixed-secret'}):
            self.super_signin()
            with patch.dict(os.environ,{'SUPERADMIN_PASSWORD':'new-password'}):
                self.assertEqual(self.client.get('/api/superadmin/overview').status_code,401)

    def test_signed_out_superadmin_cannot_replay_cookie_for_oauth(self):
        self.super_signin();self.store.session_active.return_value=False
        self.assertEqual(self.client.post('/api/superadmin/onedrive/connect',json={}).status_code,401)

    def test_signed_out_user_cookie_is_rejected_on_all_protected_routes(self):
        self.signin();self.store.session_active.return_value=False
        self.assertEqual(self.client.get('/api/files').status_code,401)
        self.store.list_files.assert_not_called()

    def test_presence_role_is_taken_from_signed_cookie(self):
        self.signin();self.store.presence.return_value=True
        response=self.client.post('/api/presence',json={'worker_id':str(uuid4()),'role':'superadmin','page':'files'})
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(self.store.presence.call_args.args[1],'user')

    def test_cross_origin_mutations_rejected_but_same_origin_allowed(self):
        self.super_signin()
        with patch.object(server.onedrive,'connect_import',return_value={'id':str(uuid4()),'name':'School'}) as begin:
            response=self.client.post('/api/superadmin/onedrive/connect',files={'file':('connection.json',b'{}','application/json')},headers={'Origin':'https://evil.example'})
            self.assertEqual(response.status_code,403);begin.assert_not_called()
            response=self.client.post('/api/superadmin/onedrive/connect',files={'file':('connection.json',b'{}','application/json')},headers={'Origin':'http://testserver'})
            self.assertEqual(response.status_code,200)

    def test_disconnect_requires_real_boolean_confirmation(self):
        self.super_signin();url='/api/superadmin/onedrive/connections/'+str(uuid4())
        with patch.object(server.onedrive,'disconnect') as disconnect:
            for body,status in [({},422),({'confirmed':False},400),({'confirmed':'true'},422),({'confirmed':True},200)]:
                self.assertEqual(self.client.request('DELETE',url,json=body).status_code,status)
            disconnect.assert_called_once()

    def test_retired_callback_does_not_accept_authorization_codes(self):
        self.super_signin()
        response=self.client.get('/api/superadmin/onedrive/callback?code=private-code&state=x',follow_redirects=False)
        self.assertEqual(response.status_code,410)
        self.assertNotIn('private-code',response.text)


class MicrosoftValidationTests(unittest.TestCase):
    def test_share_links_are_encoded_and_untrusted_hosts_cannot_be_fetched(self):
        for url in ['http://tenant.sharepoint.com/a','https://evil.com/a','https://tenant.sharepoint.com.evil.com/a',
                    'https://user@tenant.sharepoint.com/a','https://tenant.sharepoint.com:8443/a','file:///etc/passwd']:
            with self.assertRaises(onedrive.OneDriveError):onedrive.share_path(url)
        self.assertTrue(onedrive.share_path('https://tenant.sharepoint.com/:x:/a').startswith('/shares/u!'))

    def test_encryption_key_is_required_and_tokens_are_authenticated(self):
        with patch.dict(os.environ,{'ONEDRIVE_TOKEN_KEY':Fernet.generate_key().decode()}):
            sealed=onedrive.seal({'refresh_token':'test-secret'})
            self.assertNotIn('test-secret',sealed)
            self.assertEqual(onedrive.unseal(sealed),{'refresh_token':'test-secret'})
            with patch.dict(os.environ,{'ONEDRIVE_TOKEN_KEY':Fernet.generate_key().decode()}):
                with self.assertRaises(onedrive.OneDriveError):onedrive.unseal(sealed)

    def test_graph_never_returns_upstream_secret_error_body(self):
        import httpx
        with patch.object(httpx,'request',return_value=httpx.Response(401,json={'secret':'upstream-token'})):
            with self.assertRaises(onedrive.OneDriveError) as error:onedrive.Graph('token').request('GET','/me')
        self.assertNotIn('upstream-token',str(error.exception))
        with self.assertRaises(onedrive.OneDriveError):onedrive.Graph('token').request('GET','https://evil.example')

    def test_download_redirect_rejects_untrusted_hosts_without_revealing_signed_paths(self):
        import httpx
        target = 'https://my.microsoftpersonalcontent.com.untrusted.example/workbook?signature=test-secret'
        with patch.object(httpx, 'request', return_value=httpx.Response(302, headers={'Location': target})), \
             patch.object(httpx, 'stream') as stream:
            with self.assertRaises(onedrive.OneDriveError) as error:
                onedrive.Graph('token').download('/drives/drive-id/items/item-id')
        self.assertIn('my.microsoftpersonalcontent.com.untrusted.example', str(error.exception))
        self.assertNotIn('test-secret', str(error.exception))
        stream.assert_not_called()


@unittest.skipUnless(os.environ.get('TEST_DATABASE_URL'),'Set TEST_DATABASE_URL for isolated SQL tests.')
class SuperadminDatabaseTests(unittest.TestCase):
    setUpClass=classmethod(test_store.PostgresQueueTests.setUpClass.__func__)
    tearDownClass=classmethod(test_store.PostgresQueueTests.tearDownClass.__func__)
    file=test_store.PostgresQueueTests.file

    def setUp(self):
        test_store.PostgresQueueTests.setUp(self)
        with self.store.transaction() as conn:
            conn.execute('TRUNCATE result_sessions,result_microsoft_flows,result_onedrive_connections CASCADE')
        self.env=patch.dict(os.environ,{'ONEDRIVE_TOKEN_KEY':Fernet.generate_key().decode(),
            'MS_CLIENT_ID':'test-client','MS_CLIENT_SECRET':'test-secret','MS_TENANT_ID':'organizations',
            'MS_REDIRECT_URI':'https://results.example/api/superadmin/onedrive/callback'})
        self.env.start();self.addCleanup(self.env.stop)

    def pulse(self,sid,worker,file=None,**kwargs):
        return self.store.presence(sid,'user',int(time.time())+3600,worker,file,'work' if file else 'files',True,**kwargs)

    def connection(self):
        id=uuid4()
        with self.store.transaction() as conn:
            conn.execute('''INSERT INTO result_onedrive_connections(id,account_key,display_name,email,encrypted_cache)
                VALUES (%s,%s,'Result Account','test@example.com',%s)''',(id,str(id),onedrive.seal('{}')))
        return id

    def workbook(self,nics,values=None):
        book=Workbook();book.active.append(COLUMNS)
        for n in nics:book.active.append([n]+[str((values or {}).get(n,{}).get(c,'')) for c in COLUMNS[1:]])
        data=io.BytesIO();book.save(data);book.close();return data.getvalue()

    def test_multiple_tabs_same_session_count_once_and_nics_remain_distinct(self):
        file=self.file(['200012345678','912345678V','200112345678']);tabs=[uuid4() for _ in range(3)]
        self.pulse('a'*32,tabs[0],file);self.pulse('a'*32,tabs[1],file);self.pulse('b'*32,tabs[2],file)
        with ThreadPoolExecutor(3) as pool:
            items=list(pool.map(lambda x:self.store.claim(file,x[0]+':'+str(x[1])),[('a'*32,tabs[0]),('a'*32,tabs[1]),('b'*32,tabs[2])]))
        self.assertEqual(len({i['nic'] for i in items}),3)
        dashboard=self.store.dashboard();summary=dashboard['files'][0]
        self.assertEqual((summary['sessions'],summary['tabs'],summary['editing']),(2,3,3))
        self.assertEqual(dashboard['counts']['online_sessions'],2)
        self.assertEqual(dashboard['counts']['editing'],3)
        encoded=json.dumps(dashboard,default=str)
        self.assertNotIn('a'*32,encoded);self.assertNotIn('lease_token',encoded);self.assertNotIn('encrypted_cache',encoded)

    def test_closed_stale_and_logged_out_tabs_drop_from_presence(self):
        file=self.file(['200012345678']);worker=uuid4();sid='a'*32
        self.pulse(sid,worker,file)
        self.assertTrue(self.pulse(sid,worker,file,leaving=True))
        self.assertEqual(self.store.dashboard()['counts']['tabs'],0)
        self.pulse(sid,worker,file)
        with self.store.transaction() as conn:conn.execute("UPDATE result_presence SET last_seen=now()-interval '76 seconds'")
        self.assertEqual(self.store.dashboard()['counts']['tabs'],0)
        self.pulse(sid,worker,file);self.store.end_session(sid)
        self.assertFalse(self.store.session_active(sid));self.assertFalse(self.pulse(sid,worker,file))
        self.assertEqual(self.store.dashboard()['counts']['online_sessions'],0)

    def test_presence_survives_file_deletion_without_dangling_file(self):
        file=self.file(['200012345678']);self.pulse('a'*32,uuid4(),file)
        self.store.delete_file(file,lambda *args:None)
        self.assertIsNone(self.store.dashboard()['tabs'][0]['file_id'])

    def test_oauth_state_single_use_bound_to_session_and_no_cache_leak(self):
        flow={'state':'random-state','auth_uri':'https://login.microsoftonline.com/test','code_verifier':'private-verifier'}
        auth=MagicMock();auth.initiate_auth_code_flow.return_value=flow
        auth.acquire_token_by_auth_code_flow.return_value={'access_token':'private-access-token'}
        cache=MagicMock();cache.find.return_value=[{'home_account_id':'account-key','username':'test@example.com'}]
        cache.serialize.return_value='private-token-cache'
        with patch.object(onedrive,'client',return_value=auth),patch.object(onedrive.msal,'SerializableTokenCache',return_value=cache),patch.object(onedrive.Graph,'request',side_effect=[{'displayName':'Result Admin','mail':'test@example.com'},{'driveType':'business'}]):
            onedrive.start(self.store,{'sid':'a'*32})
            with self.store.transaction() as conn:
                saved=conn.execute('SELECT encrypted_flow FROM result_microsoft_flows').fetchone()['encrypted_flow']
            self.assertNotIn('private-verifier',saved)
            with self.assertRaises(onedrive.OneDriveError):onedrive.callback(self.store,{'sid':'b'*32},{'state':'random-state','code':'code'})
            onedrive.callback(self.store,{'sid':'a'*32},{'state':'random-state','code':'code'})
            with self.assertRaises(onedrive.OneDriveError):onedrive.callback(self.store,{'sid':'a'*32},{'state':'random-state','code':'code'})
        auth.acquire_token_by_auth_code_flow.assert_called_once()
        with self.store.transaction() as conn:
            saved=conn.execute('SELECT encrypted_cache FROM result_onedrive_connections').fetchone()['encrypted_cache']
        self.assertNotIn('private-token-cache',saved)
        self.assertNotIn('private-token-cache',json.dumps(self.store.dashboard(),default=str))

    def test_expired_flow_is_rejected(self):
        with self.store.transaction() as conn:
            conn.execute("INSERT INTO result_microsoft_flows(state_hash,sid,encrypted_flow,expires_at) VALUES (%s,'s','unused',now()-interval '1 second')",(onedrive.hashlib.sha256(b'expired').hexdigest(),))
        with patch.object(onedrive,'client') as auth:
            with self.assertRaises(onedrive.OneDriveError):onedrive.callback(self.store,{'sid':'s'},{'state':'expired'})
            auth.assert_not_called()

    def test_range_sync_only_writes_changed_results_and_keeps_remote_blank_app_fields(self):
        nic='200012345678';file=self.file(records=[{'NIC':nic,'Student Name':'Student'}]);connection=self.connection()
        onedrive.link(self.store,file,connection,{'drive_id':'drive','item_id':'item','webUrl':'https://tenant.sharepoint.com/a'})
        remote=self.workbook([nic],{nic:{'District Rank':'remote-value'}})
        graph=MagicMock();graph.download.return_value=remote;graph.request.return_value={'values':[[nic]]}
        with patch.object(onedrive,'access_token',return_value='token'),patch.object(onedrive,'Graph',return_value=graph):
            self.assertTrue(onedrive.sync(self.store,file))
        writes=[c for c in graph.request.call_args_list if c.args[0]=='PATCH']
        self.assertEqual(len(writes),1);self.assertTrue(writes[0].args[1].endswith("range(address='B2:G2')"))
        self.assertEqual(writes[0].kwargs['json'],{'values':[['Student',None,None,None,None,None]]})
        self.assertTrue(self.store.get_file(file)['onedrive_synced'])

    def test_moved_nic_or_failed_write_preserves_results_and_reports_pending(self):
        nic='200012345678';file=self.file(records=[{'NIC':nic,'Student Name':'Student'}]);connection=self.connection()
        onedrive.link(self.store,file,connection,{'drive_id':'d','item_id':'i','webUrl':'https://tenant.sharepoint.com/a'})
        graph=MagicMock();graph.download.return_value=self.workbook(['912345678V'])
        with patch.object(onedrive,'access_token',return_value='token'),patch.object(onedrive,'Graph',return_value=graph):
            self.assertFalse(onedrive.sync(self.store,file))
        graph.request.assert_not_called();self.assertEqual(self.store.rows(file)[0]['values']['Student Name'],'Student')
        self.assertFalse(self.store.get_file(file)['onedrive_synced'])
        graph.download.return_value=self.workbook([nic]);graph.request.side_effect=[{'values':[['912345678V']]}]
        with patch.object(onedrive,'access_token',return_value='token'),patch.object(onedrive,'Graph',return_value=graph):
            self.assertFalse(onedrive.sync(self.store,file))
        self.assertFalse(any(c.args[0]=='PATCH' for c in graph.request.call_args_list))

    def test_disconnect_retains_results_and_never_deletes_remote_workbook(self):
        file=self.file(['200012345678']);connection=self.connection()
        onedrive.link(self.store,file,connection,{'drive_id':'d','item_id':'i','webUrl':'https://tenant.sharepoint.com/a'})
        with patch.object(onedrive.Graph,'request') as graph:
            onedrive.disconnect(self.store,connection)
            self.assertFalse(onedrive.sync(self.store,file));graph.assert_not_called()
        self.assertEqual(self.store.get_file(file)['total'],1)
        self.assertIsNone(self.store.dashboard()['files'][0]['onedrive']['connection_id'])

    def test_real_database_login_logout_revokes_replayed_session_cookie(self):
        with patch.dict(os.environ,{'APP_PASSWORD':'user-test','ADMIN_PASSWORD':'admin-test','SUPERADMIN_PASSWORD':'super-test','VERCEL':''}):
            server.app.dependency_overrides[server.get_store]=lambda:self.store
            try:
                with TestClient(server.app) as http:
                    response=http.post('/api/session',json={'password':'super-test'})
                    self.assertEqual(response.status_code,200,response.text)
                    cookie=http.cookies.get('ict_session')
                    self.assertEqual(http.get('/api/superadmin/overview').status_code,200)
                    self.assertEqual(http.delete('/api/session').status_code,200)
                    http.cookies.set('ict_session',cookie)
                    self.assertEqual(http.get('/api/files').status_code,401)
            finally:server.app.dependency_overrides.clear()

    def test_token_cache_refresh_is_serialized_across_concurrent_requests(self):
        connection=self.connection();active=0;maximum=0
        import threading
        guard=threading.Lock()
        def refreshed(*args,**kwargs):
            nonlocal active,maximum
            with guard:active+=1;maximum=max(maximum,active)
            time.sleep(.03)
            with guard:active-=1
            return {'access_token':'access-token'}
        auth=MagicMock();auth.get_accounts.return_value=[{'home_account_id':'account'}]
        auth.acquire_token_silent.side_effect=refreshed
        with patch.object(onedrive,'client',return_value=auth):
            with ThreadPoolExecutor(3) as pool:
                tokens=list(pool.map(lambda _:onedrive.access_token(self.store,connection),range(3)))
        self.assertEqual(tokens,['access-token']*3);self.assertEqual(maximum,1)

    def test_personal_workbooks_rejected_before_download(self):
        graph=MagicMock();graph.request.side_effect=[{'id':'i','name':'a.xlsx','file':{'mimeType':'excel'},'parentReference':{'driveId':'d'}},{'driveType':'personal'}]
        with patch.object(onedrive,'Graph',return_value=graph),patch.object(onedrive,'access_token',return_value='token'):
            with self.assertRaisesRegex(onedrive.OneDriveError,'Personal OneDrive'):
                onedrive.resolve(self.store,uuid4(),'https://1drv.ms/x/test')
        graph.download.assert_not_called()
        self.assertEqual(graph.request.call_args_list[0].kwargs['headers'],{'Prefer':'redeemSharingLink'})

    def test_partial_graph_failure_is_retried_without_losing_database_data(self):
        nic='200012345678';file=self.file(records=[{'NIC':nic,'Student Name':'Student'}]);connection=self.connection()
        onedrive.link(self.store,file,connection,{'drive_id':'d','item_id':'i','webUrl':'https://tenant.sharepoint.com/a'})
        graph=MagicMock();graph.download.return_value=self.workbook([nic]);graph.request.side_effect=[{'values':[[nic]]},onedrive.OneDriveError('Workbook is locked. Retry sync.')]
        with patch.object(onedrive,'Graph',return_value=graph),patch.object(onedrive,'access_token',return_value='token'):
            self.assertFalse(onedrive.sync(self.store,file));self.assertFalse(self.store.get_file(file)['onedrive_synced'])
            graph.request.side_effect=None;graph.request.return_value={'values':[[nic]]}
            self.assertTrue(onedrive.sync(self.store,file))
        self.assertEqual(self.store.rows(file)[0]['values']['Student Name'],'Student')
        self.assertEqual(self.store.dashboard()['files'][0]['onedrive']['sync_error'],'')


if __name__=='__main__':unittest.main()
