"""Access checks and credential privacy tests. No external provider calls."""
import unittest
from unittest.mock import MagicMock, patch
from uuid import uuid4
from web.store import PostgresStore
import test_web


class AccessSafetyTests(unittest.TestCase):
    setUp = test_web.AuthAndApiTests.setUp
    signin = test_web.AuthAndApiTests.signin

    def test_settings_with_disabled_permissions_do_not_read_credentials(self):
        self.signin(True)
        for enabled in (True, False):
            self.store.get_nonecap_settings.return_value = {
                'nonecap_enabled': enabled,
                'nonecap_common_key_allowed': False,
                'nonecap_user_keys_allowed': False,
            }
            self.store.get_nonecap_settings.reset_mock()
            response = self.client.get('/api/nonecap/settings')
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()['pool_count'], 0)
            self.assertFalse(response.json()['has_own_key'])
            self.store.get_nonecap_settings.assert_called_once_with()
        self.store.get_nonecap_key.assert_not_called()
        self.store.active_pool_keys.assert_not_called()
        self.store.pool_key_count.assert_not_called()

    def test_settings_reads_only_metadata_for_allowed_shared_credentials(self):
        self.signin(True)
        self.store.get_nonecap_settings.return_value = {
            'nonecap_enabled': True,
            'nonecap_common_key_allowed': True,
            'nonecap_user_keys_allowed': False,
        }
        self.store.pool_key_count.return_value = 2
        self.store.get_nonecap_settings.reset_mock()
        response = self.client.get('/api/nonecap/settings')
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['pool_count'], 2)
        self.store.get_nonecap_settings.assert_called_once_with()
        self.store.pool_key_count.assert_called_once_with()
        self.store.active_pool_keys.assert_not_called()
        self.store.get_nonecap_key.assert_not_called()

    def test_ordinary_roles_cannot_use_pool_when_shared_permission_is_disabled(self):
        for admin in (False, True):
            for enabled in (False, True):
                with self.subTest(admin=admin, enabled=enabled):
                    self.signin(admin)
                    self.store.get_nonecap_settings.return_value = {
                        'nonecap_enabled': enabled,
                        'nonecap_user_keys_allowed': False,
                        'nonecap_common_key_allowed': False,
                    }
                    self.store.active_pool_keys.return_value = [{'id': str(uuid4()), 'api_key': 'synthetic'}]
                    self.store.get_nonecap_key.return_value = None
                    result = self.client.post(f'/api/files/{self.file_id}/auto-solve-batch',
                        json={'worker_id': str(self.worker), 'count': 5})
                    self.assertEqual(result.status_code, 403, result.text)
        self.store.active_pool_keys.assert_not_called()
        self.store.claim_batch.assert_not_called()
        self.store.finish.assert_not_called()

    def test_pool_count_query_does_not_select_key_material(self):
        store = PostgresStore()
        conn = MagicMock()
        conn.execute.return_value.fetchone.return_value = {'n': 3}
        with patch.object(store, 'transaction') as txn:
            txn.return_value.__enter__.return_value = conn
            self.assertEqual(store.pool_key_count(), 3)
        query = conn.execute.call_args.args[0].lower()
        self.assertIn('count(*)', query)
        self.assertNotIn('encrypted_key', query)
        self.assertNotIn('api_key', query)
