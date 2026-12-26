"""Isolated SQL tests for schema upgrades and per-login credential lifetime.

No provider SDK, CAPTCHA service or cloud storage requests are made.
"""
import os
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
from web.store import PostgresStore, SCHEMA


@unittest.skipUnless(os.environ.get('TEST_DATABASE_URL'),'Set TEST_DATABASE_URL for isolated PostgreSQL tests.')
class SessionPrivacyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base=os.environ['TEST_DATABASE_URL'];cls.schema='privacy_test_'+uuid4().hex
        with psycopg.connect(cls.base) as conn:
            conn.execute(sql.SQL('CREATE SCHEMA {}').format(sql.Identifier(cls.schema)))
        cls.store=PostgresStore(make_conninfo(cls.base,options='-c search_path='+cls.schema))
        cls.store.initialize()

    @classmethod
    def tearDownClass(cls):
        with psycopg.connect(cls.base) as conn:
            conn.execute(sql.SQL('DROP SCHEMA {} CASCADE').format(sql.Identifier(cls.schema)))

    def setUp(self):
        self.env=patch.dict(os.environ,{'APP_PASSWORD':'synthetic-user','ADMIN_PASSWORD':'synthetic-admin','SUPERADMIN_PASSWORD':'synthetic-super'})
        self.env.start();self.addCleanup(self.env.stop)
        with self.store.transaction() as conn:
            conn.execute('TRUNCATE result_sessions CASCADE')

    def session(self,sid):
        self.store.record_session(sid,'user',int(time.time())+3600)

    def test_empty_database_initializes_with_valid_foreign_keys(self):
        with self.store.transaction() as conn:
            self.assertIsNotNone(conn.execute("SELECT to_regclass('result_nonecap_keys') AS table_name").fetchone()['table_name'])
        self.session('a'*32)
        self.assertTrue(self.store.save_nonecap_key('a'*32,'synthetic-key'))

    def test_existing_database_upgrade_preserves_data_and_is_repeatable(self):
        schema='privacy_upgrade_'+uuid4().hex
        with psycopg.connect(self.base) as conn:
            conn.execute(sql.SQL('CREATE SCHEMA {}').format(sql.Identifier(schema)))
        try:
            dsn=make_conninfo(self.base,options='-c search_path='+schema)
            start=SCHEMA.index('CREATE TABLE IF NOT EXISTS result_nonecap_keys')
            end=SCHEMA.index(');',start)+2
            old=SCHEMA[:start]+SCHEMA[end:]
            old='\n'.join(line for line in old.splitlines() if not line.startswith('ALTER TABLE result_settings ADD COLUMN IF NOT EXISTS nonecap_'))
            with psycopg.connect(dsn) as conn:
                conn.execute(old,prepare=False)
                conn.execute("INSERT INTO result_sessions(sid,role,expires_at) VALUES ('existing','admin',now()+interval '1 hour')")
            migrated=PostgresStore(dsn);migrated.initialize()
            self.assertTrue(migrated.session_active('existing'))
            self.assertTrue(migrated.save_nonecap_key('existing','synthetic-upgrade-key'))
            PostgresStore(dsn).initialize()
            self.assertEqual(migrated.get_nonecap_key('existing'),'synthetic-upgrade-key')
        finally:
            with psycopg.connect(self.base) as conn:
                conn.execute(sql.SQL('DROP SCHEMA {} CASCADE').format(sql.Identifier(schema)))

    def test_keys_are_encrypted_and_isolated_between_logins(self):
        self.session('a'*32);self.session('b'*32)
        self.assertTrue(self.store.save_nonecap_key('a'*32,'synthetic-key-A'))
        self.assertIsNone(self.store.get_nonecap_key('b'*32))
        self.assertEqual(self.store.get_nonecap_key('a'*32),'synthetic-key-A')
        with self.store.transaction() as conn:
            stored=conn.execute('SELECT encrypted_key FROM result_nonecap_keys').fetchone()['encrypted_key']
        self.assertNotIn('synthetic-key-A',stored)

    def test_logout_deletes_only_that_logins_saved_key(self):
        self.session('a'*32);self.session('b'*32)
        self.store.save_nonecap_key('a'*32,'synthetic-key-A');self.store.save_nonecap_key('b'*32,'synthetic-key-B')
        self.store.end_session('a'*32)
        self.assertIsNone(self.store.get_nonecap_key('a'*32))
        self.assertEqual(self.store.get_nonecap_key('b'*32),'synthetic-key-B')
        with self.store.transaction() as conn:
            self.assertEqual(conn.execute('SELECT count(*) AS n FROM result_nonecap_keys WHERE sid=%s',('a'*32,)).fetchone()['n'],0)

    def test_expired_credentials_are_unreadable_and_removed_on_session_activity(self):
        self.session('a'*32);self.store.save_nonecap_key('a'*32,'synthetic-key')
        with self.store.transaction() as conn:
            conn.execute("UPDATE result_sessions SET expires_at=now()-interval '1 second' WHERE sid=%s",('a'*32,))
        self.assertIsNone(self.store.get_nonecap_key('a'*32))
        self.assertFalse(self.store.save_nonecap_key('a'*32,'replacement'))
        self.session('b'*32)
        with self.store.transaction() as conn:
            self.assertEqual(conn.execute('SELECT count(*) AS n FROM result_nonecap_keys').fetchone()['n'],0)

    def test_tab_credentials_removed_after_logout_and_expiry(self):
        for sid in ('active','ended','expired'):
            self.session(sid)
            with self.store.transaction() as conn:
                conn.execute("INSERT INTO result_nonecap_worker_keys(sid,worker_id,encrypted_key) VALUES (%s,'tab','opaque')",(sid,))
        self.store.end_session('ended')
        with self.store.transaction() as conn:
            self.assertIsNone(conn.execute("SELECT sid FROM result_nonecap_worker_keys WHERE sid='ended'").fetchone())
            conn.execute("UPDATE result_sessions SET expires_at=now()-interval '1 minute' WHERE sid='expired'")
        self.session('new')
        with self.store.transaction() as conn:
            self.assertEqual(conn.execute('SELECT sid FROM result_nonecap_worker_keys').fetchall(),[{'sid':'active'}])

    def test_logout_and_concurrent_key_save_cannot_leave_a_revoked_key(self):
        for _ in range(3):
            sid=uuid4().hex;self.session(sid);barrier=threading.Barrier(2)
            def save():barrier.wait();return self.store.save_nonecap_key(sid,'synthetic-key')
            def logout():barrier.wait();self.store.end_session(sid)
            with ThreadPoolExecutor(2) as pool:
                a=pool.submit(save);b=pool.submit(logout);a.result(5);b.result(5)
            with self.store.transaction() as conn:
                self.assertEqual(conn.execute('SELECT count(*) AS n FROM result_nonecap_keys WHERE sid=%s',(sid,)).fetchone()['n'],0)


if __name__=='__main__':unittest.main()
