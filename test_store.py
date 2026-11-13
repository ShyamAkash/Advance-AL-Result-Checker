"""PostgreSQL integration tests. Use TEST_DATABASE_URL for a disposable test database.
Each run creates and removes its own isolated schema; application tables are untouched.
"""
import io
import os
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4
from unittest.mock import MagicMock

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
from openpyxl import load_workbook
from web.store import PostgresStore, LeaseLost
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
        with self.store.transaction() as conn:conn.execute('TRUNCATE result_files CASCADE')

    def file(self,nics=None,records=None):
        file_id=uuid4()
        self.store.create_file(file_id,'test.xlsx','2025',{'url':'https://test/original','pathname':'original'},records or [record(n) for n in nics])
        return file_id

    def test_concurrent_workers_never_get_the_same_nic(self):
        file=self.file(['200012345678','912345678V','200112345678','200212345678'])
        barrier=threading.Barrier(12)
        def claim(index):barrier.wait();return self.store.claim(file,'worker-'+str(index))
        with ThreadPoolExecutor(max_workers=12) as pool:results=list(pool.map(claim,range(12)))
        assigned=[item['nic'] for item in results if item]
        self.assertEqual(len(assigned),4);self.assertEqual(len(set(assigned)),4)

    def test_duplicate_input_rows_share_one_assignment_and_keep_export_order(self):
        file=self.file(['200012345678','200012345678','912345678V'])
        first=self.store.claim(file,'a');second=self.store.claim(file,'b')
        self.assertNotEqual(first['nic'],second['nic']);self.assertIsNone(self.store.claim(file,'c'))
        self.assertEqual(self.store.get_file(file)['total'],2)
        _,rows=self.store.snapshot(file);self.assertEqual([r['NIC'] for r in rows],['200012345678','200012345678','912345678V'])

    def test_repeated_claims_from_one_tab_are_idempotent(self):
        file=self.file(['200012345678','912345678V'])
        with ThreadPoolExecutor(max_workers=8) as pool:items=list(pool.map(lambda _:self.store.claim(file,'one-worker'),range(8)))
        self.assertEqual(len({item['id'] for item in items}),1)
        self.assertEqual(len({item['lease_token'] for item in items}),1)

    def test_different_tabs_with_same_login_get_different_nics(self):
        file=self.file(['200012345678','912345678V'])
        self.assertNotEqual(self.store.claim(file,'same-session:tab-a')['nic'],self.store.claim(file,'same-session:tab-b')['nic'])

    def test_expired_lease_reassigned_and_old_writer_fenced_out(self):
        file=self.file(['200012345678']);old=self.store.claim(file,'a')
        with self.store.transaction() as conn:conn.execute("UPDATE result_items SET lease_until=now()-interval '1 second'")
        new=self.store.claim(file,'b');self.assertNotEqual(new['lease_token'],old['lease_token'])
        with self.assertRaises(LeaseLost):self.store.finish(file,old['id'],'a',old['lease_token'],complete(old['nic']))
        with self.assertRaises(LeaseLost):self.store.lease(file,old['id'],'a',old['lease_token'])
        self.store.finish(file,new['id'],'b',new['lease_token'],complete(new['nic']))
        self.assertEqual(self.store.get_file(file)['complete'],1)

    def test_live_heartbeat_prevents_reassignment(self):
        file=self.file(['200012345678']);item=self.store.claim(file,'a')
        self.store.lease(file,item['id'],'a',item['lease_token'])
        self.assertIsNone(self.store.claim(file,'b'))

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
        self.store.claim(file,'session-a:tab1');self.store.claim(file,'session-a:tab2');other=self.store.claim(file,'session-b:tab1')
        self.store.release_session('session-a')
        self.assertIsNotNone(self.store.claim(file,'session-c:tab1'))
        self.store.lease(file,other['id'],'session-b:tab1',other['lease_token'])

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

    def test_failure_cooldown_then_retry(self):
        file=self.file(['200012345678']);item=self.store.claim(file,'a')
        self.store.finish(file,item['id'],'a',item['lease_token'],error='Service unavailable.')
        self.assertIsNone(self.store.claim(file,'b'))
        with self.store.transaction() as conn:conn.execute("UPDATE result_items SET next_attempt_at=now()-interval '1 second'")
        self.assertEqual(self.store.claim(file,'b')['nic'],item['nic'])

    def test_switching_file_releases_previous_claim(self):
        first=self.file(['200012345678']);second=self.file(['912345678V'])
        self.store.claim(first,'a');self.store.claim(second,'a')
        self.assertIsNotNone(self.store.claim(first,'b'))

    def test_slow_old_excel_snapshot_cannot_replace_newer_snapshot(self):
        file=self.file(['200012345678'])
        newest={'url':'https://test/new','pathname':'new'};old={'url':'https://test/old','pathname':'old'}
        self.assertTrue(self.store.mark_snapshot(file,2,newest)[0])
        self.assertFalse(self.store.mark_snapshot(file,1,old)[0])
        metadata=self.store.metadata(file);self.assertEqual(metadata['excel_path'],'new');self.assertEqual(metadata['excel_revision'],2)

    def test_database_commit_survives_blob_failure_then_sync_recovers(self):
        import app
        file=self.file(['200012345678']);item=self.store.claim(file,'a');self.store.finish(file,item['id'],'a',item['lease_token'],complete(item['nic']))
        blobs=MagicMock();blobs.put.side_effect=RuntimeError('offline')
        self.assertFalse(app.try_snapshot(self.store,blobs,file));self.assertEqual(self.store.get_file(file)['complete'],1)
        blobs.put.side_effect=None;blobs.put.return_value={'url':'https://test/latest','pathname':'latest'}
        self.assertTrue(app.publish_snapshot(self.store,blobs,file));self.assertTrue(self.store.get_file(file)['excel_synced'])
        content=blobs.put.call_args.args[1]
        book=load_workbook(io.BytesIO(content));self.addCleanup(book.close)
        self.assertEqual([c.value for c in book.active[1]],COLUMNS);self.assertEqual(book.active['G2'].value,'A')

    def test_previous_snapshot_cleanup_never_deletes_original_upload(self):
        import app
        file=self.file(['200012345678']);blobs=MagicMock();blobs.put.return_value={'url':'https://test/one','pathname':'one'}
        app.publish_snapshot(self.store,blobs,file)
        item=self.store.claim(file,'a');self.store.finish(file,item['id'],'a',item['lease_token'],complete(item['nic']))
        blobs.put.return_value={'url':'https://test/two','pathname':'two'}
        app.publish_snapshot(self.store,blobs,file)
        blobs.delete.assert_called_with('one');self.assertNotIn('original',[call.args[0] for call in blobs.delete.call_args_list])


if __name__=='__main__':unittest.main(verbosity=2)
