"""PostgreSQL integration tests. Use TEST_DATABASE_URL for a disposable test database.
Each run creates and removes its own isolated schema; application tables are untouched.
"""
import io
import os
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4
from unittest.mock import MagicMock, patch

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
from openpyxl import Workbook, load_workbook
from web.store import PostgresStore, LeaseLost, MissingFile, RunBusy, api_key_fingerprint
from web.core import COLUMNS


def record(nic, **values):
    return {'NIC':nic, **values}


def complete(nic):
    return {column:nic if column=='NIC' else 'Example' if column=='Student Name' else 'A' if column=='ICT Grade' else '1' for column in COLUMNS}


@unittest.skipUnless(os.environ.get('TEST_DATABASE_URL'),'Set TEST_DATABASE_URL to run real PostgreSQL tests.')
class PostgresQueueTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base=os.environ['TEST_DATABASE_URL'];cls.schema='result_test_'+uuid4().hex
        with psycopg.connect(cls.base) as conn:conn.execute(sql.SQL('CREATE SCHEMA {}').format(sql.Identifier(cls.schema)))
        cls.store=PostgresStore(make_conninfo(cls.base,options='-c search_path='+cls.schema))
        cls.store.initialize()

    @classmethod
    def tearDownClass(cls):
        with psycopg.connect(cls.base) as conn:conn.execute(sql.SQL('DROP SCHEMA {} CASCADE').format(sql.Identifier(cls.schema)))

    def setUp(self):
        with self.store.transaction() as conn:
            conn.execute('TRUNCATE result_files, result_sessions CASCADE')

    def key(self,sid,value):
        self.store.record_session(sid,'user',int(time.time())+3600)
        self.assertTrue(self.store.save_nonecap_key(sid,value))
        return api_key_fingerprint(value)

    def file(self,nics=None,records=None):
        file_id=uuid4()
        self.store.create_file(file_id,'test.xlsx','2025',{'url':'https://test/original','pathname':'original'},records or [record(n) for n in nics])
        return file_id

    def test_retire_assignments_keeps_other_events_and_results(self):
        from web import history
        file=self.file(records=[complete('200012345678')])
        with self.store.transaction() as conn:
            conn.execute('CREATE TABLE result_file_staff (file_id UUID, name TEXT)')
            conn.execute("INSERT INTO result_file_staff VALUES (%s,'Example')",(file,))
            history.log(conn,'Staff assigned',file,'Example')
        with patch.dict(os.environ,{'VERCEL_ENV':'preview'}):
            PostgresStore(self.store.dsn).initialize()
            with self.store.transaction() as conn:
                self.assertIsNotNone(conn.execute('SELECT 1 FROM result_file_staff').fetchone())
        with patch.dict(os.environ,{'VERCEL_ENV':'production'}):
            for _ in range(2):
                PostgresStore(self.store.dsn).initialize()
        with self.store.transaction() as conn:
            self.assertIsNone(conn.execute("SELECT to_regclass('result_file_staff') AS table_name").fetchone()['table_name'])
            self.assertEqual(conn.execute("SELECT action FROM result_audit WHERE file_id=%s",(file,)).fetchall(),[{'action':'Upload'}])
        self.assertEqual(self.store.get_file(file)['complete'],1)

    def test_purge_after_blob_expiry_does_not_need_storage(self):
        from web import history
        file=self.import_year(2026,[complete('200012345678')])
        with self.store.transaction() as conn:
            conn.execute("UPDATE result_files SET blob_removed_at=now(),source_path='',source_url='' WHERE id=%s",(file,))
        history.recycle(self.store,file)
        blobs=MagicMock()
        history.purge(self.store,blobs,file)
        blobs.delete_file.assert_not_called()

    def test_presence_cannot_revive_signed_out_session(self):
        self.store.record_session('signed-out','admin',int(time.time())+3600)
        worker=uuid4()
        self.assertTrue(self.store.presence('signed-out','admin',int(time.time())+3600,worker,None,'files',True))
        self.store.end_session('signed-out')
        self.assertFalse(self.store.presence('signed-out','admin',int(time.time())+3600,worker,None,'files',True))
        with self.store.transaction() as conn:
            self.assertIsNone(conn.execute("SELECT 1 FROM result_presence WHERE sid='signed-out'").fetchone())

    def test_purge_only_from_bin_and_rolls_back_on_blob_failure(self):
        from web import history
        file=self.import_year(2026,[complete('200012345678')])
        other=self.import_year(2026,[record('200012345678')])
        blobs=MagicMock()
        with self.assertRaises(MissingFile):
            history.purge(self.store,blobs,file)
        blobs.delete_file.assert_not_called()
        history.recycle(self.store,file)
        blobs.delete_file.side_effect=RuntimeError('offline')
        with self.assertRaises(history.CleanupFailed):
            history.purge(self.store,blobs,file)
        history.recycle(self.store,file,restore=True)
        self.assertEqual(self.store.get_file(file)['complete'],1)
        history.recycle(self.store,file)
        blobs.delete_file.side_effect=None
        history.purge(self.store,blobs,file)
        blobs.delete_file.assert_called_with(file,[f'uploads/{file}/original.xlsx'])
        with self.assertRaises(MissingFile):
            history.recycle(self.store,file,restore=True)
        with self.store.transaction() as conn:
            for table in ('result_items','result_file_rows'):
                self.assertIsNone(conn.execute(f'SELECT 1 FROM {table} WHERE file_id=%s',(file,)).fetchone())
            self.assertIsNotNone(conn.execute("SELECT 1 FROM result_audit WHERE file_id=%s AND action='Permanent delete'",(file,)).fetchone())
        self.assertEqual(self.store.get_file(other)['complete'],1)

    def test_retry_keeps_malformed_ids_out_of_queue(self):
        file=self.file(['bad','', '200012345678'])
        self.assertEqual(self.store.retry_items(file),0)
        self.assertEqual(self.store.get_file(file)['invalid'],2)
        self.assertEqual(self.store.claim(file,'a')['nic'],'200012345678')

    def test_duplicate_waits_for_other_file_then_reuses_result(self):
        nic='200012345678'
        first=self.file([nic])
        second=self.file([nic])
        a,b=self.key('a','first'),self.key('b','second')
        item=self.store.claim(first,'a:tab',key_hash=a)
        self.assertIsNone(self.store.claim(second,'b:tab',key_hash=b))
        self.assertEqual(self.store.claim_batch(second,'b:tab',key_hash=b),[])
        self.assertEqual(self.store.get_file(second)['remaining'],1)
        self.store.finish(first,item['id'],'a:tab',item['lease_token'],complete(nic))
        self.assertIsNone(self.store.claim(second,'b:tab',key_hash=b))
        self.assertEqual(self.store.get_file(second)['reused'],1)

    def test_retry_skips_live_lease_and_never_resets_completed_rows(self):
        nic='200012345678'
        file=self.file([nic,'912345678V'])
        item=self.store.claim(file,'a')
        self.store.finish(file,item['id'],'a',item['lease_token'],complete(nic))
        item=self.store.claim(file,'a')
        self.store.finish(file,item['id'],'a',item['lease_token'],error='temporary')
        with self.store.transaction() as conn:
            conn.execute('UPDATE result_items SET needs_review=FALSE WHERE id=%s',(item['id'],))
        item=self.store.claim(file,'a')
        self.assertEqual(self.store.retry_items(file),0)
        self.assertEqual(self.store.retry_items(file,item['id']),0)
        self.store.finish(file,item['id'],'a',item['lease_token'],error='temporary')
        self.assertEqual(self.store.retry_items(file),1)
        self.assertEqual(self.store.snapshot(file)[1][0],complete(nic))

    def test_completed_workbook_upload_and_filtered_report(self):
        from web import core,csv_results,reports
        from test_csv_results import saved
        from fastapi.testclient import TestClient
        import app
        cases=[('NON',('PHYSICS','COMBINED MATHEMATICS')),('ARTS',('HISTORY','LOGIC')),
               ('COMMERCE',('ACCOUNTING','ECONOMICS')),('ET',('ET','SFT')),('BST',('BST','SFT'))]
        data=[saved(str(100000000001+i),stream,pair) for i,(stream,pair) in enumerate(cases)]
        for i,row in enumerate(data):
            row['Island Rank']=str([2,10,20,21,100][i])
            row['District Rank']=str([1,9,10,11,12][i])
            row['ICT Grade']='ABCSF'[i]
            row['Z-Score']=str(i-2)
        original=csv_results.render(data)
        blobs=MagicMock()
        blobs.put.return_value={'url':'mock','pathname':'original.xlsx'}
        blobs.get.return_value=original
        deps={app.get_store:lambda:self.store,app.get_blobs:lambda:blobs,
              app.superadmin_session:lambda:{'role':'superadmin'},app.admin_session:lambda:{'role':'admin'}}
        with patch.dict(app.app.dependency_overrides,deps),TestClient(app.app) as client:
            result=client.post('/api/admin/files',files={'file':('done.xlsx',original)},
                               data={'year':'2026'})
            self.assertEqual(result.status_code,200,result.text)
            self.assertEqual(result.json()['complete'],5)
            self.assertEqual(result.json()['remaining'],0)
            file=result.json()['id']
            self.assertEqual(self.store.list_files(completed=True)[0]['id'],file)
            other=self.file(records=[data[0],record('BAD'),record('200012345678')])
            params={'year':'2026','sort':'island','descending':False}
            report=client.post('/api/superadmin/data',json=params).json()
            stats=report['stats']
            self.assertEqual([stats[k] for k in ('total','complete','passes','graded','island_top','district_top')],[5,5,4,5,2,2])
            self.assertEqual(float(stats['average_z']),0)
            self.assertEqual([r['data']['Island Rank'] for r in report['rows']],['2','10','20','21','100'])
            self.assertEqual({g['label'] for g in report['groups'] if g['category']=='grade'},set('ABCSF'))
            subset={**params,'search':'stud','year':'2026','district':'Colombo','stream':'Maths',
                    'grade':'A','status':'complete','island_below':3,'district_below':2}
            self.assertEqual(client.post('/api/superadmin/data',json=subset).json()['stats']['total'],1)
            for query,count in [({**params,'page':3},5),({'files':[file,str(other)]},8)]:
                export=client.post('/api/superadmin/data/export',json=query)
                self.assertEqual(export.status_code,200)
                book=load_workbook(io.BytesIO(export.content),data_only=True)
                self.assertEqual(book['Arts']['D2'].value,'0012345')
                self.assertEqual(book['Arts']['E2'].value,'B')
                self.assertEqual(book['Arts']['J2'].value,10)
                self.assertEqual(book['Arts']['L2'].value,'Colombo')
                if count==8:
                    self.assertEqual(book['Maths']['N4'].value,'Invalid ID')
                    self.assertEqual(book['Unassigned']['C2'].value,'200012345678')
                book.close()
                self.assertEqual(len(core.import_records(export.content)),count)
            self.assertEqual(client.post('/api/superadmin/data',json={'sort':'invalid'}).status_code,422)
            self.assertEqual(client.post('/api/superadmin/data/export',json={'files':[str(uuid4())]}).status_code,409)

    def import_year(self,year,records):
        file=uuid4()
        self.store.create_file(file,'Class '+str(year)+'.xlsx',str(year),
            {'url':'mock','pathname':f'uploads/{file}/original.xlsx'},records)
        return file

    def test_reuse_and_conflicting_saved_results(self):
        from web import csv_results,reports,history
        from test_csv_results import saved
        nic='200012345678'
        original=saved(nic,'Maths')
        self.import_year(2025,[original])
        csv=csv_results.read_ids((nic+',Galle').encode()).records
        pending=self.import_year(2026,csv)
        self.assertEqual(self.store.get_file(pending)['remaining'],1)
        source=self.import_year(2026,[original])
        self.assertIsNone(self.store.claim(pending,'a'))
        self.assertEqual(self.store.get_file(pending)['reused'],1)
        self.assertEqual(self.store.snapshot(pending)[1][0]['District'],'Galle')
        target=self.import_year(2026,csv)
        self.assertEqual(self.store.get_file(target)['complete'],1)
        self.assertEqual(self.store.get_file(target)['duplicates'],1)
        conflict=self.import_year(2026,[{**original,'ICT Grade':'B'}])
        waiting=self.import_year(2026,csv)
        self.assertEqual(self.store.get_file(waiting)['remaining'],1)
        dup=reports.activity(self.store,'duplicates',1,nic)['rows'][0]
        self.assertEqual((dup['grades'],dup['files'],dup['reused']),('A, B',5,2))
        history.recycle(self.store,conflict)
        self.assertEqual(self.store.claim_batch(waiting,'a'),[])
        self.assertEqual(self.store.get_file(waiting)['complete'],1)
        history.recycle(self.store,source)
        isolated=self.import_year(2026,csv)
        self.assertEqual(self.store.get_file(isolated)['remaining'],1)

    def test_late_result_reuse_with_validated_lease(self):
        from test_csv_results import saved
        from web import csv_results
        nic='200012345678'
        target=self.import_year(2026,csv_results.read_ids(nic.encode()).records)
        item=self.store.claim(target,'a')
        self.import_year(2026,[saved(nic,'Maths')])
        with self.assertRaises(LeaseLost):
            self.store.lease(target,item['id'],'a',uuid4(),check_saved=True)
        self.assertEqual(self.store.get_file(target)['remaining'],1)
        hit=self.store.lease(target,item['id'],'a',item['lease_token'],check_saved=True)
        self.assertEqual(hit['status'],'complete')
        self.assertEqual(self.store.get_file(target)['active'],0)

    def test_recycle_expiration_and_database_only_rebuild(self):
        from web import reports,history,core,csv_results
        import app
        from test_csv_results import saved
        from fastapi.testclient import TestClient
        original=csv_results.render([saved('200012345678','Maths'),saved('200112345678','ET',('ET','SFT'))])
        records=core.import_records(original)
        file=self.import_year(2026,records)
        blobs=MagicMock()
        self.assertFalse(history.expire(self.store,blobs,file))
        history.recycle(self.store,file)
        with self.assertRaises(MissingFile):self.store.claim(file,'a')
        with self.assertRaises(MissingFile):self.store.snapshot(file)
        self.assertEqual(reports.search(self.store,reports.Filters())['stats']['total'],0)
        self.assertEqual(reports.activity(self.store,'bin',1,'Class')[ 'rows'][0]['id'],file)
        with self.store.transaction() as conn:
            conn.execute("UPDATE result_files SET cleanup_due=now()-interval '1 minute' WHERE id=%s",(file,))
        blobs.delete_file.side_effect=RuntimeError('temporary')
        with self.assertRaises(RuntimeError):history.expire(self.store,blobs,file)
        blobs.delete_file.side_effect=None
        self.assertTrue(history.expire(self.store,blobs,file))
        self.assertFalse(history.expire(self.store,blobs,file))
        history.recycle(self.store,file,restore=True)
        deps={app.get_store:lambda:self.store,app.get_blobs:lambda:blobs,app.authenticated:lambda:{'role':'user'}}
        with patch.dict(app.app.dependency_overrides,deps),TestClient(app.app) as client:
            response=client.get(f'/api/files/{file}/excel')
            self.assertEqual(response.status_code,200)
            self.assertEqual(response.headers['X-Reconstructed'],'true')
            self.assertEqual(core.import_records(response.content),records)
        self.assertTrue(app.try_snapshot(self.store,blobs,file))
        blobs.put.assert_not_called()
        blobs.get.assert_not_called()
        log=reports.activity(self.store,'audit',1,str(file))
        self.assertEqual([r['action'] for r in log['rows']],
            ['Download rebuilt','Restore','Blob expired','Delete','Upload'])
        self.assertEqual(reports.search(self.store,reports.Filters())['stats']['complete'],2)

    def test_compare_ict_three_years_deduplicates_and_flags_conflict(self):
        from web import reports
        from fastapi.testclient import TestClient
        import app
        def entries(marks):
            return [{**complete(str(200000000000+i)),'ICT Grade':grade} for i,grade in enumerate(marks)]
        self.import_year(2024,entries('FABCB'))
        self.import_year(2025,entries('CBCAA'))
        self.import_year(2026,entries('ASBC'))
        self.import_year(2026,entries('ASBA'))
        query=reports.Comparison(start=2024,end=2026)
        result=reports.comparison(self.store,query)
        self.assertEqual(result['counts'],dict(Improved=1,Declined=1,Unchanged=1,Conflict=1,Missing=1))
        self.assertEqual(result['rows'][0][2:-1],['F','C','A',2,2,4,'Improved'])
        self.assertEqual(result['rows'][1][-3],-3)
        deps={app.get_store:lambda:self.store,app.superadmin_session:lambda:{'role':'superadmin'}}
        with patch.dict(app.app.dependency_overrides,deps),TestClient(app.app) as client:
            response=client.post('/api/superadmin/compare?download=true',json={'start':2024,'end':2026,'direction':'Improved'})
            self.assertEqual(response.status_code,200)
            book=load_workbook(io.BytesIO(response.content))
            self.assertEqual(book.active.max_row,2)
            self.assertEqual(book.active['H2'].value,4)
            book.close()

    def test_only_one_worker_per_file_and_one_file_per_key(self):
        # Same file: only one worker wins.
        file=self.file(['200012345678','912345678V'])
        keys=[self.key(f'session-{i}',f'key-{i}') for i in range(12)]
        barrier=threading.Barrier(12)
        def start_same(i):
            worker=f'session-{i}:tab'
            barrier.wait()
            try:
                item=self.store.claim(file,worker,key_hash=keys[i])
                return worker,item
            except RunBusy:
                return None
        with ThreadPoolExecutor(max_workers=12) as pool:
            winners=[result for result in pool.map(start_same,range(12)) if result]
        self.assertEqual(len(winners),1)
        worker,item=winners[0]
        self.assertTrue(item)
        self.assertEqual(self.store.get_file(file)['active'],1)
        self.assertTrue(self.store.stop_run(file,worker))

        # Different files with the same API key: only one file wins.
        files=[self.file(['200012345678']) for _ in range(4)]
        shared=[self.key(f'session-{i}','shared-key') for i in range(4)]
        barrier2=threading.Barrier(4)
        def start_same_key(i):
            barrier2.wait()
            try:
                return files[i],f'session-{i}:tab',self.store.claim(files[i],f'session-{i}:tab',key_hash=shared[i])
            except RunBusy as exc:
                self.assertEqual(exc.reason,'key_busy')
                return None
        with ThreadPoolExecutor(max_workers=4) as pool:
            key_winners=[result for result in pool.map(start_same_key,range(4)) if result]
        self.assertEqual(len(key_winners),1)
        self.assertTrue(self.store.stop_run(key_winners[0][0],key_winners[0][1]))

    def test_multiple_files_can_run_concurrently_with_distinct_keys(self):
        files=[self.file([f'20001234567{i}','912345678V']) for i in range(3)]
        workers=[(files[i],f'session-{i}:tab',self.key(f'session-{i}',f'key-{i}')) for i in range(3)]
        claimed=[self.store.claim(f,w,key_hash=k) for f,w,k in workers]
        self.assertTrue(all(claimed))
        for f in files:
            self.assertEqual(self.store.get_file(f)['active'],1)
        # Reusing any active key on a fourth file is rejected.
        extra=self.file(['200112345678'])
        with self.assertRaises(RunBusy) as ctx:
            self.store.claim(extra,'session-9:tab',key_hash=self.key('session-9','key-1'))
        self.assertEqual(ctx.exception.reason,'key_busy')
        # A fourth distinct key can run concurrently right away.
        self.assertIsNotNone(self.store.claim(extra,'session-9:tab',key_hash=self.key('session-9','key-9')))
        # Stopping the owner of key-1 frees only key-1 and its file.
        self.assertTrue(self.store.stop_run(files[1],'session-1:tab'))
        self.assertIsNotNone(self.store.claim(files[1],'session-10:tab',key_hash=self.key('session-10','key-1')))
        with self.assertRaises(RunBusy):
            self.store.claim(files[0],'session-11:tab',key_hash=self.key('session-11','key-11'))

    def test_run_survives_the_gap_between_rows_and_ends_on_completion(self):
        file=self.file(['200012345678','912345678V'])
        other=self.file(['200112345678'])
        key=self.key('a','key-a')
        other_key=self.key('b','key-a')
        first=self.store.claim(file,'a',key_hash=key)
        self.store.finish(file,first['id'],'a',first['lease_token'],complete(first['nic']))
        self.assertFalse(self.store.stop_run(file,'b'))
        self.assertFalse(self.store.stop_run(other,'a'))
        with self.assertRaises(RunBusy):self.store.claim(file,'b',key_hash=other_key)
        with self.assertRaises(RunBusy):self.store.claim_batch(other,'b',key_hash=other_key)
        self.assertEqual(len(self.store.rows(file)),2)
        second=self.store.claim(file,'a',key_hash=key)
        self.store.finish(file,second['id'],'a',second['lease_token'],complete(second['nic']))
        self.assertIsNotNone(self.store.claim(other,'b',key_hash=other_key))

    def test_stop_fences_old_worker_and_allows_immediate_handoff(self):
        file=self.file(['200012345678'])
        old=self.store.claim(file,'a')
        self.assertTrue(self.store.stop_run(file,'a'))
        new=self.store.claim(file,'b')
        self.assertNotEqual(old['lease_token'],new['lease_token'])
        self.assertFalse(self.store.stop_run(file,'a'))
        with self.assertRaises(LeaseLost):self.store.lease(file,old['id'],'a',old['lease_token'])
        self.store.lease(file,new['id'],'b',new['lease_token'])

    def test_claim_batch_claims_five_distinct_nics_and_preserves_current_item(self):
        nics=['200012345678','912345678V','200112345678','200212345678','200312345678','200412345678']
        file=self.file(nics)
        key=self.key('session-a','key-a')
        other_key=self.key('session-b','key-b')
        first=self.store.claim(file,'session-a:worker-1',key_hash=key)
        batch=self.store.claim_batch(file,'session-a:worker-1',5,item_id=first['id'],lease_token=first['lease_token'],key_hash=key)
        self.assertEqual(len(batch),5)
        self.assertEqual(batch[0]['nic'],first['nic'])
        self.assertEqual(len({item['nic'] for item in batch}),5)
        with self.assertRaises(RunBusy):self.store.claim(file,'session-b:worker-2',key_hash=other_key)
        with self.assertRaises(RunBusy):self.store.claim_batch(file,'session-b:worker-2',key_hash=other_key)
        with self.assertRaises(RunBusy):self.store.claim_batch(file,'session-a:worker-1',key_hash=key)
        for item in batch:
            self.store.finish(file,item['id'],item['lease_owner'],item['lease_token'],complete(item['nic']))
        self.assertEqual(self.store.get_file(file)['complete'],5)

    @patch.dict(os.environ,{'NONECAP_API':'shared-default'})
    def test_common_key_allows_distinct_personal_key_but_blocks_second_common_run(self):
        first=self.file(['200012345678'])
        second=self.file(['912345678V'])
        third=self.file(['200112345678'])
        personal=self.key('b','personal')
        common=self.key('a',' shared-default ')
        for exclusive in (None,common):
            item=self.store.claim(first,'a:tab',key_hash=exclusive)
            with self.assertRaises(RunBusy) as ctx:
                self.store.claim(second,'b:tab')
            self.assertEqual(ctx.exception.reason,'key_busy')
            # A different personal key can run concurrently with the common key.
            self.assertIsNotNone(self.store.claim(second,'b:tab',key_hash=personal))
            with self.assertRaises(RunBusy) as ctx:
                self.store.claim(third,'c:tab',key_hash=personal)
            self.assertEqual(ctx.exception.reason,'key_busy')
            self.store.lease(first,item['id'],'a:tab',item['lease_token'],key_hash=common)
            self.assertTrue(self.store.stop_run(first,'a:tab'))
            self.assertTrue(self.store.stop_run(second,'b:tab'))
            # Reverse order: personal key first, then common key.
            self.assertIsNotNone(self.store.claim(second,'b:tab',key_hash=personal))
            self.assertIsNotNone(self.store.claim(first,'a:tab',key_hash=exclusive))
            self.assertTrue(self.store.stop_run(first,'a:tab'))
            self.assertTrue(self.store.stop_run(second,'b:tab'))

    def test_key_changes_require_stop_and_stale_requests_cannot_reacquire(self):
        file=self.file(['200012345678'])
        other=self.file(['912345678V'])
        old=self.key('a','old')
        other_key=self.key('ab','old')
        item=self.store.claim(file,'a:tab',key_hash=old)
        with self.assertRaises(RunBusy):
            self.store.delete_nonecap_key('a')
        with self.assertRaises(RunBusy):
            self.store.save_nonecap_key('a','new')
        self.assertEqual(self.store.get_nonecap_key('a'),'old')
        self.store.lease(file,item['id'],'a:tab',item['lease_token'])
        with self.assertRaises(RunBusy):
            self.store.claim(other,'ab:tab',key_hash=other_key)
        self.assertTrue(self.store.stop_run(file,'a:tab'))
        self.store.delete_nonecap_key('a')
        with self.assertRaises(RunBusy):
            self.store.claim(file,'a:tab',key_hash=old)
        self.assertIsNotNone(self.store.claim(other,'ab:tab',key_hash=other_key))
        self.assertTrue(self.store.save_nonecap_key('a','new'))

    def test_expired_reservation_does_not_block_removing_a_key(self):
        file=self.file(['200012345678'])
        key=self.key('a','old')
        self.store.claim(file,'a:tab',key_hash=key)
        with self.store.transaction() as conn:
            conn.execute("UPDATE result_active_run SET expires_at=now()-interval '1 second'")
            conn.execute("UPDATE result_items SET lease_until=now()-interval '1 second'")
        self.store.delete_nonecap_key('a')
        self.assertIsNone(self.store.get_nonecap_key('a'))
        with self.store.transaction() as conn:
            self.assertIsNone(conn.execute('SELECT 1 FROM result_active_run WHERE key_hash=%s',(key,)).fetchone())

    @patch.dict(os.environ,{'NONECAP_API':'shared-default'})
    def test_existing_personal_run_cannot_switch_to_common_during_overlap(self):
        first=self.file(['200012345678'])
        second=self.file(['912345678V'])
        item=self.store.claim(first,'a:tab',key_hash=self.key('a','first'))
        self.store.claim(second,'b:tab',key_hash=self.key('b','second'))
        with self.assertRaises(RunBusy):
            self.store.lease(first,item['id'],'a:tab',item['lease_token'],
                             key_hash=api_key_fingerprint('shared-default'))
        with self.assertRaises(RunBusy):
            self.store.claim(first,'a:tab')

    def test_skip_keeps_run_until_next_claim_and_no_work_releases_it(self):
        file=self.file(['200012345678'])
        other=self.file(['912345678V'])
        key=self.key('a','key-a')
        other_key=self.key('b','key-a')
        item=self.store.claim(file,'a',key_hash=key)
        self.store.release(file,item['id'],'a',item['lease_token'],defer=True)
        with self.assertRaises(RunBusy):self.store.claim(other,'b',key_hash=other_key)
        self.assertIsNone(self.store.claim(file,'a',key_hash=key))
        self.assertIsNotNone(self.store.claim(other,'b',key_hash=other_key))

    def test_existing_assignment_blocks_same_file_and_same_worker_after_schema_upgrade(self):
        file=self.file(['200012345678'])
        other=self.file(['912345678V'])
        self.store.claim(file,'a')
        with self.store.transaction() as conn:conn.execute('DELETE FROM result_active_run')
        with self.assertRaises(RunBusy):self.store.claim(file,'b')
        with self.assertRaises(RunBusy):self.store.claim(other,'a')
        self.assertIsNotNone(self.store.claim(file,'a'))

    def test_competing_batch_cannot_interrupt_or_stop_another_worker(self):
        file=self.file(['200012345678','912345678V'])
        other=self.file(['200112345678'])
        key=self.key('s1','key-1')
        other_key=self.key('s2','key-1')
        self.store.claim_batch(file,'s1:tab',2,key_hash=key)
        with self.assertRaises(RunBusy):self.store.claim_batch(other,'s2:tab',key_hash=other_key)
        self.assertFalse(self.store.stop_run(file,'s2:tab'))
        self.assertEqual(self.store.get_file(file)['active'],2)
        self.assertTrue(self.store.stop_run(file,'s1:tab'))
        self.assertEqual(self.store.get_file(file)['active'],0)
        self.assertIsNotNone(self.store.claim(other,'s2:tab',key_hash=other_key))

    def test_single_row_active_run_table_migrates_cleanly(self):
        schema='run_upgrade_'+uuid4().hex
        with psycopg.connect(self.base) as conn:
            conn.execute(sql.SQL('CREATE SCHEMA {}').format(sql.Identifier(schema)))
        try:
            dsn=make_conninfo(self.base,options='-c search_path='+schema)
            from web.store import SCHEMA
            with psycopg.connect(dsn) as conn:
                conn.execute(SCHEMA,prepare=False)
                conn.execute('DROP TABLE result_active_run')
                conn.execute('''CREATE TABLE result_active_run (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    file_id UUID NOT NULL REFERENCES result_files(id) ON DELETE CASCADE,
                    worker TEXT NOT NULL,
                    expires_at TIMESTAMPTZ NOT NULL
                )''')
                file=uuid4()
                conn.execute('''INSERT INTO result_files(id,name,exam_year,source_url,source_path)
                    VALUES (%s,'test.xlsx','2026','test','test')''',(file,))
                conn.execute("INSERT INTO result_active_run VALUES (1,%s,'old',now()+interval '5 minutes')",(file,))
            migrated=PostgresStore(dsn);migrated.initialize()
            PostgresStore(dsn).initialize()
            with migrated.transaction() as conn:
                cols={row['column_name'] for row in conn.execute(
                    "SELECT column_name FROM information_schema.columns WHERE table_schema=current_schema() AND table_name='result_active_run'"
                ).fetchall()}
                self.assertEqual(cols,{'id','file_id','worker','key_hash','expires_at'})
                self.assertEqual(conn.execute('SELECT worker FROM result_active_run WHERE id=1').fetchone()['worker'],'old')
                legacy_sql='''INSERT INTO result_active_run AS active (id,file_id,worker,expires_at)
                    VALUES (1,%s,'old',clock_timestamp()+interval '5 minutes')
                    ON CONFLICT (id) DO UPDATE SET file_id=excluded.file_id,worker=excluded.worker,
                        expires_at=excluded.expires_at
                    WHERE active.expires_at<=clock_timestamp()
                       OR (active.file_id=excluded.file_id AND active.worker=excluded.worker)
                    RETURNING id'''
                self.assertEqual(conn.execute(legacy_sql,(file,)).fetchone()['id'],1)
                conn.execute('DELETE FROM result_active_run')
                migrated._reserve_run(conn,file,'new')
                self.assertIsNone(conn.execute(legacy_sql,(file,)).fetchone())
                conn.execute("UPDATE result_active_run SET expires_at=now()-interval '1 second'")
                self.assertEqual(conn.execute(legacy_sql,(file,)).fetchone()['id'],1)
                conn.execute('DELETE FROM result_active_run')
                conn.execute('ALTER TABLE result_active_run DROP COLUMN id CASCADE')
            PostgresStore(dsn).initialize()
            with migrated.transaction() as conn:
                self.assertEqual(conn.execute(legacy_sql,(file,)).fetchone()['id'],1)
        finally:
            with psycopg.connect(self.base) as conn:
                conn.execute(sql.SQL('DROP SCHEMA {} CASCADE').format(sql.Identifier(schema)))

    def test_duplicate_input_rows_share_one_assignment_and_keep_export_order(self):
        file=self.file(['200012345678','200012345678','912345678V'])
        first=self.store.claim(file,'a')
        self.store.finish(file,first['id'],'a',first['lease_token'],complete(first['nic']))
        second=self.store.claim(file,'a')
        self.assertNotEqual(first['nic'],second['nic'])
        with self.assertRaises(RunBusy):self.store.claim(file,'c')
        self.assertEqual(self.store.get_file(file)['total'],2)
        _,rows=self.store.snapshot(file);self.assertEqual([r['NIC'] for r in rows],['200012345678','200012345678','912345678V'])

    def test_repeated_claims_from_one_tab_are_idempotent(self):
        file=self.file(['200012345678','912345678V'])
        with ThreadPoolExecutor(max_workers=8) as pool:items=list(pool.map(lambda _:self.store.claim(file,'one-worker'),range(8)))
        self.assertEqual(len({item['id'] for item in items}),1)
        self.assertEqual(len({item['lease_token'] for item in items}),1)

    def test_different_tabs_with_same_login_conflict(self):
        file=self.file(['200012345678','912345678V'])
        self.store.claim(file,'same-session:tab-a')
        with self.assertRaises(RunBusy):self.store.claim(file,'same-session:tab-b')

    def test_expired_lease_reassigned_and_old_writer_fenced_out(self):
        file=self.file(['200012345678']);old=self.store.claim(file,'a')
        with self.store.transaction() as conn:
            conn.execute("UPDATE result_items SET lease_until=now()-interval '1 second'")
            conn.execute("UPDATE result_active_run SET expires_at=now()-interval '1 second'")
        new=self.store.claim(file,'b');self.assertNotEqual(new['lease_token'],old['lease_token'])
        with self.assertRaises(LeaseLost):self.store.finish(file,old['id'],'a',old['lease_token'],complete(old['nic']))
        with self.assertRaises(LeaseLost):self.store.lease(file,old['id'],'a',old['lease_token'])
        self.store.finish(file,new['id'],'b',new['lease_token'],complete(new['nic']))
        self.assertEqual(self.store.get_file(file)['complete'],1)

    def test_live_heartbeat_prevents_reassignment(self):
        file=self.file(['200012345678']);item=self.store.claim(file,'a')
        self.store.lease(file,item['id'],'a',item['lease_token'])
        with self.assertRaises(RunBusy):self.store.claim(file,'b')

    def test_only_one_completion_can_commit_for_a_lease(self):
        file=self.file(['200012345678']);item=self.store.claim(file,'a');barrier=threading.Barrier(2)
        def finish(_):
            barrier.wait()
            try:self.store.finish(file,item['id'],'a',item['lease_token'],complete(item['nic']));return True
            except LeaseLost:return False
        with ThreadPoolExecutor(max_workers=2) as pool:outcome=list(pool.map(finish,range(2)))
        self.assertEqual(sum(outcome),1);self.assertEqual(self.store.get_file(file)['revision'],1)

    def test_logout_releases_all_tabs_for_only_that_session(self):
        file=self.file(['200012345678','912345678V','200112345678'])
        self.store.claim(file,'session-a:tab1')
        self.store.release_session('session-b')
        with self.assertRaises(RunBusy):self.store.claim(file,'session-c:tab1')
        self.store.release_session('session-a')
        self.assertIsNotNone(self.store.claim(file,'session-c:tab1'))

    def test_partial_retry_merges_fields_without_erasing_saved_data(self):
        file=self.file(records=[record('200012345678',**{'Student Name':'Existing Student','ICT Grade':'A'})]);item=self.store.claim(file,'a')
        remaining={c:'5' for c in COLUMNS[2:-1]}
        saved=self.store.finish(file,item['id'],'a',item['lease_token'],remaining)
        self.assertEqual(saved['status'],'complete');self.assertEqual(saved['values']['Student Name'],'Existing Student')
        self.assertEqual(saved['values']['ICT Grade'],'A')

    def test_complete_file_hidden_from_users_but_visible_to_admins(self):
        file=self.file(records=[complete('200012345678')])
        self.assertEqual(self.store.list_files(False),[]);self.assertEqual(self.store.list_files(True)[0]['id'],str(file))
        self.assertIsNone(self.store.claim(file,'a'))

    def test_invalid_nic_is_terminal_and_not_assigned(self):
        file=self.file(['BAD']);info=self.store.get_file(file)
        self.assertEqual(info['invalid'],1);self.assertEqual(info['status'],'complete');self.assertIsNone(self.store.claim(file,'a'))

    def test_invalid_api_response_keeps_nic_in_database_and_export(self):
        file=self.file(['200012345678']);item=self.store.claim(file,'a')
        self.store.finish(file,item['id'],'a',item['lease_token'],invalid=True)
        self.assertEqual(self.store.get_file(file)['remaining'],0)
        self.assertEqual(self.store.snapshot(file)[1][0]['NIC'],'200012345678')

    def test_failure_requires_explicit_retry_even_after_cooldown(self):
        file=self.file(['200012345678']);item=self.store.claim(file,'a')
        self.store.finish(file,item['id'],'a',item['lease_token'],error='Service unavailable.')
        self.assertIsNone(self.store.claim(file,'a'))
        with self.store.transaction() as conn:conn.execute("UPDATE result_items SET next_attempt_at=now()-interval '1 second'")
        self.assertIsNone(self.store.claim(file,'b'))
        self.assertEqual(self.store.get_file(file)['review'],1)
        self.assertEqual(self.store.rows(file,view='review')[0]['nic'],item['nic'])
        self.assertEqual(self.store.retry_items(file,item['id']),1)
        self.assertEqual(self.store.claim(file,'b')['nic'],item['nic'])

    def test_partial_result_waits_for_review_but_imported_partial_is_available(self):
        file=self.file(records=[record('200012345678',**{'Student Name':'Saved'})])
        item=self.store.claim(file,'a')
        self.store.finish(file,item['id'],'a',item['lease_token'],{'ICT Grade':'A'})
        self.assertIsNone(self.store.claim(file,'a'))
        self.assertEqual(self.store.get_file(file)['remaining'],1)
        self.assertEqual(self.store.rows(file,view='review')[0]['values']['ICT Grade'],'A')
        self.assertEqual(self.store.retry_items(file),1)
        self.assertEqual(self.store.get_file(file)['review'],0)
        self.assertEqual(self.store.claim(file,'a')['values']['Student Name'],'Saved')

    def test_switching_file_requires_stopping_first(self):
        first=self.file(['200012345678']);second=self.file(['912345678V'])
        self.store.claim(first,'a')
        with self.assertRaises(RunBusy):self.store.claim(second,'a')
        self.store.stop_run(first,'a')
        self.assertIsNotNone(self.store.claim(second,'a'))

    def test_completed_files_available_separately_without_joining_active_queue(self):
        active=self.file(['200012345678']);done=self.file(records=[complete('912345678V')])
        self.assertEqual([f['id'] for f in self.store.list_files(completed=True)],[str(done)])
        self.assertEqual([f['id'] for f in self.store.list_files()],[str(active)])
        self.assertIsNone(self.store.claim(done,'reader'))

    def test_row_filters_return_saved_values_and_completed_records_only(self):
        file=self.file(records=[record('200012345678'),record('912345678V',**{'Student Name':'Partial'}),complete('200112345678')])
        self.assertEqual([r['nic'] for r in self.store.rows(file,view='saved')],['912345678V','200112345678'])
        self.assertEqual([r['nic'] for r in self.store.rows(file,view='complete')],['200112345678'])
        self.assertEqual(len(self.store.rows(file,view='all')),3)
        self.assertEqual(self.store.rows(file,offset=1,limit=1,view='saved')[0]['nic'],'200112345678')
        # A service error after a partial save must not hide the saved fields.
        item=self.store.claim(file,'worker');self.store.finish(file,item['id'],'worker',item['lease_token'],error='offline')
        with self.store.transaction() as conn:
            conn.execute("UPDATE result_items SET status='error' WHERE nic='912345678V'")
        self.assertEqual(len(self.store.rows(file,view='saved')),2)

    def test_title_flag_is_persisted_per_file_and_used_to_update_blob(self):
        import app
        nics=['200012345678','912345678V'];file_id=uuid4()
        records=[record(nic) for nic in nics]
        created=self.store.create_file(file_id,'no-title.xlsx','2025',{'url':'https://test/original','pathname':'original'},records,has_title_row=False)
        self.assertFalse(created['has_title_row']);self.assertFalse(self.store.metadata(file_id)['has_title_row'])
        self.assertFalse(self.store.list_files()[0]['has_title_row'])
        blobs=self.blob(nics,has_title_row=False)
        assigned=self.store.claim(file_id,'worker')
        self.assertEqual(assigned['nic'],nics[0])
        self.store.finish(file_id,assigned['id'],'worker',assigned['lease_token'],complete(assigned['nic']))
        self.assertTrue(app.publish_snapshot(self.store,blobs,file_id))
        book=load_workbook(io.BytesIO(blobs.get.return_value));self.addCleanup(book.close)
        self.assertEqual(book.active['A1'].value,nics[0]);self.assertEqual(book.active['G1'].value,'A')
        self.assertEqual(book.active['A2'].value,nics[1]);self.assertEqual(book.active.max_row,2)
        # A different file can still have titles in the same workspace.
        with_title=self.file(['200112345678'])
        self.assertTrue(self.store.metadata(with_title)['has_title_row'])

    def test_migration_marks_existing_files_as_titled_once(self):
        existing=self.file(['200012345678'])
        # This suite owns an isolated disposable schema. Simulate the schema
        # used before has_title_row existed, with a file already uploaded.
        with self.store.transaction() as conn:
            conn.execute('ALTER TABLE result_files DROP COLUMN has_title_row')
        migrated=PostgresStore(self.store.dsn);migrated.initialize()
        self.assertTrue(migrated.metadata(existing)['has_title_row'])
        new=uuid4()
        migrated.create_file(new,'no-title.xlsx','2025',{'url':'https://test/new','pathname':'new'},[record('912345678V')],has_title_row=False)
        # Repeated startup must not mark future headerless files as titled.
        restarted=PostgresStore(self.store.dsn);restarted.initialize()
        self.assertTrue(restarted.metadata(existing)['has_title_row'])
        self.assertFalse(restarted.metadata(new)['has_title_row'])

    def test_delete_cascades_results_rows_and_leases_and_preserves_other_files(self):
        target=self.file(['200012345678','200012345678','912345678V']);other=self.file(['200112345678'])
        item=self.store.claim(target,'worker')
        with self.store.transaction() as conn:
            conn.execute("UPDATE result_files SET excel_path='old-snapshot' WHERE id=%s",(target,))
        cleanup=MagicMock();self.store.delete_file(target,cleanup)
        cleanup.assert_called_once_with(target,['original','old-snapshot'])
        with self.store.transaction() as conn:
            self.assertEqual(conn.execute('SELECT count(*) AS n FROM result_items WHERE file_id=%s',(target,)).fetchone()['n'],0)
            self.assertEqual(conn.execute('SELECT count(*) AS n FROM result_file_rows WHERE file_id=%s',(target,)).fetchone()['n'],0)
        self.assertEqual(self.store.get_file(other)['remaining'],1)
        self.assertIsNotNone(self.store.claim(other,'new-worker'))
        with self.assertRaises(MissingFile):self.store.metadata(target)
        with self.assertRaises(MissingFile):self.store.finish(target,item['id'],'worker',item['lease_token'],complete(item['nic']))
        with self.assertRaises(MissingFile):self.store.claim(target,'another-worker')

    def test_delete_failure_retains_metadata_and_results_for_retry(self):
        target=self.file(records=[complete('200012345678')])
        cleanup=MagicMock(side_effect=RuntimeError('Blob unavailable'))
        with self.assertRaises(RuntimeError):self.store.delete_file(target,cleanup)
        self.assertEqual(self.store.get_file(target)['complete'],1)
        self.assertEqual(self.store.snapshot(target)[1][0]['ICT Grade'],'A')
        self.store.delete_file(target,MagicMock())
        with self.assertRaises(MissingFile):self.store.get_file(target)

    def test_delete_waits_for_publisher_and_prevents_later_blob_recreation(self):
        import app
        target=self.file(['200012345678']);blobs=self.blob(['200012345678'])
        entered=threading.Event();release=threading.Event();deleting=threading.Event()
        original_put=blobs.put.side_effect
        def slow_put(*args,**kwargs):
            entered.set()
            if not release.wait(10):raise RuntimeError('test timed out')
            return original_put(*args,**kwargs)
        blobs.put.side_effect=slow_put
        cleanup=MagicMock()
        def delete():
            deleting.set();self.store.delete_file(target,cleanup)
        with ThreadPoolExecutor(max_workers=2) as pool:
            publishing=pool.submit(app.publish_snapshot,self.store,blobs,target)
            try:
                self.assertTrue(entered.wait(10));removing=pool.submit(delete)
                self.assertTrue(deleting.wait(10));self.assertFalse(removing.done())
            finally:release.set()
            self.assertTrue(publishing.result(10));removing.result(10)
        cleanup.assert_called_once_with(target,['original'])
        self.assertFalse(app.try_snapshot(self.store,blobs,target));self.assertEqual(blobs.put.call_count,1)
        with self.assertRaises(MissingFile):self.store.metadata(target)

    def blob(self, nics, has_title_row=True):
        book=Workbook()
        if has_title_row:book.active.append(['Class list'])
        for nic in nics:book.active.append([nic])
        book.active.column_dimensions['B'].width=42
        data=io.BytesIO();book.save(data);book.close()
        blobs=MagicMock();blobs.get.return_value=data.getvalue()
        def put(path, content, content_type, *, overwrite):
            self.assertEqual(path,'original');self.assertTrue(overwrite)
            blobs.get.return_value=content
            return {'url':'https://test/original','pathname':'original'}
        blobs.put.side_effect=put
        return blobs

    def test_concurrent_overwrites_are_serialized_and_include_newest_results(self):
        import app
        file=self.file(['200012345678','912345678V']);blobs=self.blob(['200012345678','912345678V'])
        first=self.store.claim(file,'a')
        self.store.finish(file,first['id'],'a',first['lease_token'],complete(first['nic']))
        second=self.store.claim(file,'a')
        entered=threading.Event();release=threading.Event();finishing=threading.Event()
        original_put=blobs.put.side_effect
        def slow_put(*args,**kwargs):
            if not entered.is_set():
                entered.set()
                if not release.wait(10):raise RuntimeError('test timed out')
            return original_put(*args,**kwargs)
        blobs.put.side_effect=slow_put
        def finish_second():
            finishing.set()
            self.store.finish(file,second['id'],'a',second['lease_token'],complete(second['nic']))
            return app.publish_snapshot(self.store,blobs,file)
        with ThreadPoolExecutor(max_workers=3) as pool:
            old=pool.submit(app.publish_snapshot,self.store,blobs,file)
            try:
                self.assertTrue(entered.wait(10))
                new=pool.submit(finish_second);self.assertTrue(finishing.wait(10))
                another=pool.submit(app.publish_snapshot,self.store,blobs,file)
                self.assertFalse(old.done());self.assertFalse(new.done())
            finally:release.set()
            self.assertTrue(old.result(10));self.assertTrue(new.result(10));self.assertTrue(another.result(10))
        metadata=self.store.metadata(file)
        self.assertEqual(metadata['excel_path'],'original');self.assertEqual(metadata['excel_revision'],2)
        book=load_workbook(io.BytesIO(blobs.get.return_value));self.addCleanup(book.close)
        self.assertEqual(book.active['G2'].value,'A');self.assertEqual(book.active['G3'].value,'A')
        self.assertEqual(book.active.column_dimensions['B'].width,42)
        blobs.delete.assert_not_called()

    def test_database_commit_survives_blob_failure_then_sync_recovers(self):
        import app
        file=self.file(['200012345678']);item=self.store.claim(file,'a');self.store.finish(file,item['id'],'a',item['lease_token'],complete(item['nic']))
        blobs=self.blob(['200012345678']);put=blobs.put.side_effect;blobs.put.side_effect=RuntimeError('offline')
        self.assertFalse(app.try_snapshot(self.store,blobs,file));self.assertEqual(self.store.get_file(file)['complete'],1)
        self.assertFalse(self.store.get_file(file)['excel_synced'])
        blobs.put.side_effect=put
        self.assertTrue(app.publish_snapshot(self.store,blobs,file));self.assertTrue(self.store.get_file(file)['excel_synced'])
        book=load_workbook(io.BytesIO(blobs.get.return_value));self.addCleanup(book.close)
        self.assertEqual(book.active['A1'].value,'Class list');self.assertEqual(book.active['G2'].value,'A')
        self.assertEqual(book.active.column_dimensions['B'].width,42)

    def test_existing_snapshot_migrates_back_to_uploaded_blob(self):
        import app
        file=self.file(['200012345678']);blobs=self.blob(['200012345678'])
        with self.store.transaction() as conn:
            conn.execute("UPDATE result_files SET excel_revision=revision,excel_url='https://test/old',excel_path='old'")
        self.assertTrue(app.publish_snapshot(self.store,blobs,file))
        self.assertEqual(self.store.metadata(file)['excel_path'],'original');blobs.put.assert_called_once();blobs.delete.assert_not_called()
        # Already current: no extra read or write to Blob.
        self.assertTrue(app.publish_snapshot(self.store,blobs,file));self.assertEqual(blobs.put.call_count,1)


if __name__=='__main__':unittest.main(verbosity=2)
