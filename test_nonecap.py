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
            'nonecap_common_key_allowed': False,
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
        self.assertFalse(data['common_key_allowed'])
        self.assertTrue(data['common_key_configured'])
        self.assertFalse(data['has_own_key'])

        # Superadmin session: enabled is True even if disabled for users
        self.super_signin()
        res = self.client.get('/api/nonecap/settings')
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertTrue(data['enabled'])
        self.assertTrue(data['user_keys_allowed'])
        self.assertTrue(data['common_key_allowed'])
        self.assertFalse(data['nonecap_enabled'])
        self.assertFalse(data['nonecap_common_key_allowed'])

    def test_superadmin_can_update_settings(self):
        self.super_signin()
        self.store.set_nonecap_settings.return_value = {
            'nonecap_enabled': True,
            'nonecap_user_keys_allowed': True,
            'nonecap_common_key_allowed': True,
        }
        res = self.client.put('/api/superadmin/nonecap/settings', json={
            'enabled': True,
            'user_keys_allowed': True,
            'common_key_allowed': True,
        })
        self.assertEqual(res.status_code, 200)
        self.store.set_nonecap_settings.assert_called_with(True, True, True)

        res2 = self.client.put('/api/superadmin/nonecap/settings', json={
            'enabled': True,
            'user_keys_allowed': True,
            'common_key_allowed': False,
        })
        self.assertEqual(res2.status_code, 200)
        self.store.set_nonecap_settings.assert_called_with(True, True, False)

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

    @patch('app.solve_nonecap', new_callable=AsyncMock)
    def test_user_blocked_from_common_key_when_disabled(self, mock_solve):
        self.signin(admin=False)
        self.store.get_nonecap_settings.return_value = {
            'nonecap_enabled': True,
            'nonecap_user_keys_allowed': True,
            'nonecap_common_key_allowed': False,
        }
        self.store.get_nonecap_key.return_value = None
        file_id = uuid4()
        res = self.client.post(f'/api/files/{file_id}/auto-solve', json={
            'worker_id': str(uuid4()),
            'item_id': str(uuid4()),
            'lease_token': str(uuid4()),
        })
        self.assertEqual(res.status_code, 403)
        mock_solve.assert_not_awaited()

    @patch('app.solve_nonecap', new_callable=AsyncMock)
    def test_user_can_use_common_key_when_enabled(self, mock_solve):
        self.signin(admin=False)
        self.store.get_nonecap_settings.return_value = {
            'nonecap_enabled': True,
            'nonecap_user_keys_allowed': False,
            'nonecap_common_key_allowed': True,
        }
        self.store.get_nonecap_key.return_value = 'should-not-be-read'
        file_id = uuid4()
        item_id = uuid4()
        self.store.lease.return_value = {'id': str(item_id), 'nic': '200112345678'}
        self.store.get_file.return_value = {'exam_year': '2025', 'revision': 1}
        self.store.finish.return_value = {'id': str(item_id), 'status': 'complete'}
        mock_solve.return_value = {'values': {'Student Name': 'Test Student', 'ICT Grade': 'A'}}

        res = self.client.post(f'/api/files/{file_id}/auto-solve', json={
            'worker_id': str(uuid4()),
            'item_id': str(item_id),
            'lease_token': str(uuid4()),
        })
        self.assertEqual(res.status_code, 200)
        mock_solve.assert_awaited_once_with('200112345678', 'nc_live_default_test_key', '2025')

    @patch('app.solve_nonecap', new_callable=AsyncMock)
    def test_auto_solve_error_classification_and_lease_handling(self, mock_solve):
        self.super_signin()
        file_id = uuid4()
        item_id = uuid4()
        self.store.lease.return_value = {'id': str(item_id), 'nic': '200112345678'}
        self.store.get_file.return_value = {'exam_year': '2025', 'revision': 1}

        cases = [
            ('key', 'Invalid or unauthorized NoneCap API key.', 402, False),
            ('captcha', 'CAPTCHA solving failed.', 422, False),
            ('rate_limit', 'Rate limit reached.', 429, False),
            ('captcha_unavailable', 'Solver timed out.', 503, False),
            ('unavailable', 'Results service unavailable.', 502, True),
        ]
        for kind, msg, expected_status, should_finish in cases:
            with self.subTest(kind=kind):
                self.store.finish.reset_mock()
                mock_solve.side_effect = NonecapError(kind, msg, retry_after=5 if kind == 'rate_limit' else None)
                res = self.client.post(f'/api/files/{file_id}/auto-solve', json={
                    'worker_id': str(uuid4()),
                    'item_id': str(item_id),
                    'lease_token': str(uuid4()),
                })
                self.assertEqual(res.status_code, expected_status)
                data = res.json()
                self.assertEqual(data['detail'], msg)
                self.assertEqual(data['error_kind'], kind)
                if should_finish:
                    self.store.finish.assert_called_once()
                else:
                    self.store.finish.assert_not_called()

    @patch('app.solve_nonecap', new_callable=AsyncMock)
    def test_auto_solve_batch_runs_five_concurrently(self, mock_solve):
        import asyncio
        self.super_signin()
        file_id = uuid4()
        worker = uuid4()
        items = [
            {
                'id': str(uuid4()),
                'nic': f'20011234567{i}',
                'lease_token': str(uuid4()),
                'lease_owner': f'owner:{i}',
                'status': 'pending',
                'values': {},
                'note': '',
                'lease_until': None,
            }
            for i in range(5)
        ]
        self.store.claim_batch.return_value = items
        self.store.get_file.return_value = {
            'id': str(file_id), 'exam_year': '2025', 'revision': 1,
            'excel_synced': True, 'remaining': 0, 'done': 5, 'total': 5,
        }

        active = 0
        max_active = 0
        all_entered = asyncio.Event()

        async def fake_solve(nic, api_key, year):
            nonlocal active, max_active
            active += 1
            max_active = max(max_active, active)
            if active == 5:
                all_entered.set()
            await asyncio.wait_for(all_entered.wait(), timeout=2)
            active -= 1
            if nic.endswith('3'):
                raise NonecapError('invalid', 'Invalid NIC.')
            if nic.endswith('4'):
                raise NonecapError('captcha', 'CAPTCHA rejected.')
            return {'values': {'Student Name': f'Student {nic}', 'ICT Grade': 'A'}}

        mock_solve.side_effect = fake_solve
        self.store.finish.side_effect = lambda *args, **kwargs: {
            'status': 'invalid' if (len(args) >= 7 and args[6]) or kwargs.get('invalid') else 'complete'
        }

        res = self.client.post(f'/api/files/{file_id}/auto-solve-batch', json={
            'staff_name': 'Sam',
            'worker_id': str(worker),
            'count': 5,
        })
        self.assertEqual(res.status_code, 200, res.text)
        data = res.json()
        self.assertEqual(max_active, 5)
        self.assertEqual(data['claimed'], 5)
        self.assertEqual(data['solved'], 3)
        self.assertEqual(data['invalid'], 1)
        self.assertEqual(data['released'], 1)
        self.assertEqual(data['errors'], 1)
        self.assertIsNone(data['stop_reason'])
        self.store.release.assert_called_once()

    @patch('app.solve_nonecap', new_callable=AsyncMock)
    def test_auto_solve_batch_stops_on_key_error_without_penalizing_items(self, mock_solve):
        self.signin(admin=False)
        self.store.get_nonecap_settings.return_value = {
            'nonecap_enabled': True,
            'nonecap_user_keys_allowed': False,
            'nonecap_common_key_allowed': True,
        }
        file_id = uuid4()
        items = [
            {
                'id': str(uuid4()),
                'nic': f'20011234567{i}',
                'lease_token': str(uuid4()),
                'lease_owner': f'owner:{i}',
                'status': 'pending',
                'values': {},
                'note': '',
                'lease_until': None,
            }
            for i in range(2)
        ]
        self.store.claim_batch.return_value = items
        self.store.get_file.return_value = {
            'id': str(file_id), 'exam_year': '2025', 'revision': 1, 'excel_synced': True, 'remaining': 2,
        }
        mock_solve.side_effect = NonecapError('key', 'NoneCap API key has insufficient credits.')

        res = self.client.post(f'/api/files/{file_id}/auto-solve-batch', json={
            'staff_name': 'Sam',
            'worker_id': str(uuid4()),
            'count': 5,
        })
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(data['stop_reason'], 'key')
        self.assertIn('credits', data['error'])
        self.assertEqual(data['released'], 2)
        self.store.finish.assert_not_called()
        self.assertEqual(self.store.release.call_count, 2)

    def test_auto_solve_uses_key_fingerprint_and_returns_key_busy(self):
        from web.store import RunBusy, api_key_fingerprint
        self.signin(admin=False)
        self.store.get_nonecap_settings.return_value = {
            'nonecap_enabled': True,
            'nonecap_user_keys_allowed': True,
            'nonecap_common_key_allowed': True,
        }
        self.store.get_nonecap_key.return_value = 'nc_live_custom_user_key'
        self.store.lease.side_effect = RunBusy('This API key is already running another file.', reason='key_busy')
        file_id = uuid4()
        res = self.client.post(f'/api/files/{file_id}/auto-solve', json={
            'worker_id': str(uuid4()),
            'item_id': str(uuid4()),
            'lease_token': str(uuid4()),
        })
        self.assertEqual(res.status_code, 409)
        self.assertEqual(res.json()['error_kind'], 'key_busy')
        self.assertEqual(
            self.store.lease.call_args.kwargs['key_hash'],
            api_key_fingerprint('nc_live_custom_user_key'),
        )
        self.assertNotIn('nc_live_custom_user_key', str(self.store.lease.call_args))

        # Common key pasted as a personal key produces the exact same fingerprint.
        self.assertEqual(
            api_key_fingerprint('nc_live_default_test_key'),
            api_key_fingerprint(' nc_live_default_test_key '),
        )
        self.assertNotEqual(
            api_key_fingerprint('nc_live_default_test_key'),
            api_key_fingerprint('nc_live_custom_user_key'),
        )

    def test_claim_passes_own_key_hash_only(self):
        from web.store import api_key_fingerprint
        self.signin(admin=False)
        self.store.get_nonecap_settings.return_value = {
            'nonecap_enabled': True,
            'nonecap_user_keys_allowed': True,
            'nonecap_common_key_allowed': True,
        }
        # No own key: claim does NOT reserve the common key (lets user open a file to enter their own key).
        self.store.get_nonecap_key.return_value = None
        self.store.claim.return_value = None
        file_id = uuid4()
        self.assertEqual(self.client.post(f'/api/files/{file_id}/claim', json={'staff_name':'Sam','worker_id': str(uuid4())}).status_code, 200)
        self.assertNotIn('key_hash', self.store.claim.call_args.kwargs)

        # Own key saved: claim passes its hashed fingerprint.
        self.store.get_nonecap_key.return_value = 'nc_live_user_one'
        self.assertEqual(self.client.post(f'/api/files/{file_id}/claim', json={'staff_name':'Sam','worker_id': str(uuid4())}).status_code, 200)
        self.assertEqual(self.store.claim.call_args.kwargs['key_hash'], api_key_fingerprint('nc_live_user_one'))

    @patch('app.solve_nonecap', new_callable=AsyncMock)
    def test_auto_solve_batch_passes_key_hash_and_propagates_key_busy(self, mock_solve):
        from web.store import RunBusy, api_key_fingerprint
        self.signin(admin=False)
        self.store.get_nonecap_settings.return_value = {
            'nonecap_enabled': True,
            'nonecap_user_keys_allowed': True,
            'nonecap_common_key_allowed': False,
        }
        self.store.get_nonecap_key.return_value = 'nc_live_batch_key'
        self.store.claim_batch.side_effect = RunBusy('This API key is already running another file.', reason='key_busy')
        res = self.client.post(f'/api/files/{uuid4()}/auto-solve-batch', json={
            'staff_name': 'Sam',
            'worker_id': str(uuid4()),
            'count': 5,
        })
        self.assertEqual(res.status_code, 409)
        self.assertEqual(res.json()['error_kind'], 'key_busy')
        self.assertEqual(
            self.store.claim_batch.call_args.kwargs['key_hash'],
            api_key_fingerprint('nc_live_batch_key'),
        )
        mock_solve.assert_not_awaited()


class NoneCapSolverErrorClassificationTests(unittest.IsolatedAsyncioTestCase):
    async def test_sdk_exceptions_map_to_expected_kinds(self):
        from nonecap import (
            AuthenticationError,
            PermissionDeniedError,
            InsufficientCreditsError,
            RateLimitError,
            ServiceUnavailableError,
            SolveTimeoutError,
            SolveFailedError,
        )
        from nonecap._types import Solve
        from web.nonecap import solve_nonecap

        failed_solve = Solve._from_dict({'id': 's1', 'status': 'failed', 'type': 'hcaptcha'})

        cases = [
            (AuthenticationError('bad key', status=401), 'key'),
            (PermissionDeniedError('locked', status=403), 'key'),
            (InsufficientCreditsError('no credits', status=402), 'key'),
            (RateLimitError('slow down', status=429, retry_after=12), 'rate_limit'),
            (ServiceUnavailableError('maintenance', status=503), 'captcha_unavailable'),
            (SolveTimeoutError('timed out'), 'captcha_unavailable'),
            (SolveFailedError(failed_solve), 'captcha'),
        ]
        for exc, expected_kind in cases:
            with self.subTest(exc=type(exc).__name__):
                client = MagicMock()
                client.solve = AsyncMock(side_effect=exc)
                client.__aenter__ = AsyncMock(return_value=client)
                client.__aexit__ = AsyncMock(return_value=False)
                with patch('nonecap.AsyncNoneCap', return_value=client):
                    with self.assertRaises(NonecapError) as caught:
                        await solve_nonecap('200112345678', 'nc_test', '2025')
                self.assertEqual(caught.exception.kind, expected_kind)
                if expected_kind == 'rate_limit':
                    self.assertEqual(caught.exception.retry_after, 12)
