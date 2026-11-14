"""Tests for NoneCap automated captcha solving and settings."""
import os
import unittest
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import app as server
import test_web
from web.nonecap import NonecapError


class NoneCapTests(unittest.TestCase):
    def setUp(self):
        test_web.AuthAndApiTests.setUp(self)
        env = patch.dict(os.environ, {
            'SUPERADMIN_PASSWORD': 'test-super-password',
            'NONECAP_API': 'nc_live_default_test_key',
        })
        env.start()
        self.addCleanup(env.stop)
        self.store.session_active.return_value = True
        self.store.get_nonecap_settings.return_value = {
            'nonecap_enabled': False,
            'nonecap_user_keys_allowed': False,
        }
        self.store.get_nonecap_key.return_value = None

    signin = test_web.AuthAndApiTests.signin

    def super_signin(self):
        response = self.client.post('/api/session', json={'password': 'test-super-password'})
        self.assertEqual(response.status_code, 200, response.text)
        return response

    def test_settings_user_vs_superadmin(self):
        # User session: enabled is False by default
        self.signin(admin=False)
        res = self.client.get('/api/nonecap/settings')
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertFalse(data['enabled'])
        self.assertFalse(data['user_keys_allowed'])
        self.assertFalse(data['has_own_key'])

        # Superadmin session: enabled is True even if disabled for users
        self.super_signin()
        res = self.client.get('/api/nonecap/settings')
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertTrue(data['enabled'])
        self.assertTrue(data['user_keys_allowed'])
        self.assertFalse(data['nonecap_enabled'])

    def test_superadmin_can_update_settings(self):
        self.super_signin()
        self.store.set_nonecap_settings.return_value = {
            'nonecap_enabled': True,
            'nonecap_user_keys_allowed': True,
        }
        res = self.client.put('/api/superadmin/nonecap/settings', json={
            'enabled': True,
            'user_keys_allowed': True,
        })
        self.assertEqual(res.status_code, 200)
        self.store.set_nonecap_settings.assert_called_with(True, True)

    def test_users_cannot_update_settings(self):
        for admin in (False, True):
            self.signin(admin=admin)
            res = self.client.put('/api/superadmin/nonecap/settings', json={
                'enabled': True,
                'user_keys_allowed': True,
            })
            self.assertEqual(res.status_code, 403)

    def test_user_custom_key_forbidden_when_disallowed(self):
        self.signin(admin=False)
        self.store.get_nonecap_settings.return_value = {
            'nonecap_enabled': True,
            'nonecap_user_keys_allowed': False,
        }
        res = self.client.put('/api/nonecap/key', json={'api_key': 'nc_live_user_key'})
        self.assertEqual(res.status_code, 403)

    def test_user_custom_key_allowed_when_enabled(self):
        self.signin(admin=False)
        self.store.get_nonecap_settings.return_value = {
            'nonecap_enabled': True,
            'nonecap_user_keys_allowed': True,
        }
        res = self.client.put('/api/nonecap/key', json={'api_key': 'nc_live_user_key'})
        self.assertEqual(res.status_code, 200)
        self.store.save_nonecap_key.assert_called_once()

        res = self.client.delete('/api/nonecap/key')
        self.assertEqual(res.status_code, 200)
        self.store.delete_nonecap_key.assert_called_once()

    def test_auto_solve_forbidden_for_user_when_disabled(self):
        self.signin(admin=False)
        self.store.get_nonecap_settings.return_value = {
            'nonecap_enabled': False,
            'nonecap_user_keys_allowed': False,
        }
        file_id = uuid4()
        res = self.client.post(f'/api/files/{file_id}/auto-solve', json={
            'worker_id': str(uuid4()),
            'item_id': str(uuid4()),
            'lease_token': str(uuid4()),
        })
        self.assertEqual(res.status_code, 403)

    @patch('app.solve_nonecap', new_callable=AsyncMock)
    def test_auto_solve_success_superadmin(self, mock_solve):
        self.super_signin()
        self.store.get_nonecap_settings.return_value = {
            'nonecap_enabled': False,
            'nonecap_user_keys_allowed': False,
        }
        file_id = uuid4()
        item_id = uuid4()
        token = uuid4()
        worker = uuid4()
        self.store.lease.return_value = {'id': str(item_id), 'nic': '200112345678'}
        self.store.get_file.return_value = {'exam_year': '2025', 'revision': 1}
        self.store.finish.return_value = {'id': str(item_id), 'status': 'complete'}

        mock_solve.return_value = {
            'values': {'Student Name': 'Test Student', 'ICT Grade': 'A'}
        }

        res = self.client.post(f'/api/files/{file_id}/auto-solve', json={
            'worker_id': str(worker),
            'item_id': str(item_id),
            'lease_token': str(token),
        })
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(data['message'], 'Saved.')
        mock_solve.assert_called_once_with('200112345678', 'nc_live_default_test_key', '2025')

    @patch('app.solve_nonecap', new_callable=AsyncMock)
    def test_auto_solve_user_with_own_key(self, mock_solve):
        self.signin(admin=False)
        self.store.get_nonecap_settings.return_value = {
            'nonecap_enabled': True,
            'nonecap_user_keys_allowed': True,
        }
        self.store.get_nonecap_key.return_value = 'nc_live_custom_user_key'

        file_id = uuid4()
        item_id = uuid4()
        token = uuid4()
        worker = uuid4()
        self.store.lease.return_value = {'id': str(item_id), 'nic': '200112345678'}
        self.store.get_file.return_value = {'exam_year': '2025', 'revision': 1}
        self.store.finish.return_value = {'id': str(item_id), 'status': 'complete'}

        mock_solve.return_value = {
            'values': {'Student Name': 'Test Student', 'ICT Grade': 'A'}
        }

        res = self.client.post(f'/api/files/{file_id}/auto-solve', json={
            'worker_id': str(worker),
            'item_id': str(item_id),
            'lease_token': str(token),
        })
        self.assertEqual(res.status_code, 200)
        mock_solve.assert_called_once_with('200112345678', 'nc_live_custom_user_key', '2025')

    @patch('app.solve_nonecap', new_callable=AsyncMock)
    def test_auto_solve_invalid_nic_handling(self, mock_solve):
        self.super_signin()
        file_id = uuid4()
        item_id = uuid4()
        token = uuid4()
        worker = uuid4()
        self.store.lease.return_value = {'id': str(item_id), 'nic': '999999999V'}
        self.store.get_file.return_value = {'exam_year': '2025', 'revision': 1}
        self.store.finish.return_value = {'id': str(item_id), 'status': 'invalid'}

        mock_solve.side_effect = NonecapError('invalid', 'Invalid NIC.')

        res = self.client.post(f'/api/files/{file_id}/auto-solve', json={
            'worker_id': str(worker),
            'item_id': str(item_id),
            'lease_token': str(token),
        })
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(data['message'], 'Invalid NIC.')
        self.assertEqual(data['item']['status'], 'invalid')
