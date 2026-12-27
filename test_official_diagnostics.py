"""Official-service error diagnostics using synthetic responses only."""
import unittest
from unittest.mock import patch

import httpx

from web import official
from web.core import SUBJECT


NIC = '200012345678'
TOKEN = 'synthetic-private-credential'
RESULT = {
    'year': '2025', 'name': 'Example Student', 'nic': NIC,
    'districtRank': '15', 'islandRank': '120', 'zScore': '2.3456',
    'stream': 'Physical Science',
    'subjectResults': [{'subjectName': SUBJECT, 'subjectResult': 'A'}],
    'studentInfo': [],
}


class OfficialDiagnosticTests(unittest.IsolatedAsyncioTestCase):
    async def request(self, handler):
        client = httpx.AsyncClient(
            transport=httpx.MockTransport(handler), trust_env=False)
        with patch.object(official.httpx, 'AsyncClient', return_value=client):
            return await official.fetch_official(NIC, TOKEN, '2025')

    async def error(self, status, payload, kind='unavailable', text=False):
        with self.assertRaises(official.OfficialError) as caught:
            await self.request(lambda _: httpx.Response(
                status, **({'text': payload} if text else {'json': payload})))
        exc = caught.exception
        self.assertEqual(exc.kind, kind)
        self.assertEqual(exc.http_status, status)
        self.assertIn(f'DoE HTTP {status}', exc.message)
        self.assertNotIn(NIC, exc.message)
        self.assertNotIn(TOKEN, exc.message)
        return exc

    async def test_http_errors_report_upstream_status_not_application_502(self):
        for status, phrase in ((403, 'Forbidden'), (500, 'Internal Server Error'),
                               (503, 'Service Unavailable'), (429, 'Too Many Requests')):
            with self.subTest(status=status):
                exc = await self.error(status, {'message': 'Server error'})
                self.assertIn(phrase, exc.message)

    async def test_unknown_status_still_reports_number(self):
        exc = await self.error(599, {'message': 'Server error'})
        self.assertIn('Unknown status', exc.message)

    async def test_http_200_service_errors_are_not_successful_results(self):
        exc = await self.error(200, {'message': 'Service temporarily unavailable'})
        self.assertIn('availability or processing error', exc.message)
        exc = await self.error(200, {'message': 'Candidate details not found'})
        self.assertIn('error message instead of a result', exc.message)

    async def test_html_error_does_not_expose_payload(self):
        body = f'<html>private record {NIC} {TOKEN}</html>'
        exc = await self.error(502, body, text=True)
        self.assertIn('non-JSON', exc.message)
        self.assertNotIn('<html>', exc.message)

    async def test_json_error_does_not_expose_payload(self):
        exc = await self.error(500, {'message': f'Private record {NIC} {TOKEN}'})
        self.assertNotIn('Private record', exc.message)

    async def test_transport_error_has_no_http_status(self):
        def handler(request):
            raise httpx.ConnectError(f'Failed request: {request.url}', request=request)
        with self.assertRaises(official.OfficialError) as caught:
            await self.request(handler)
        exc = caught.exception
        self.assertEqual(exc.kind, 'unavailable')
        self.assertIsNone(exc.http_status)
        self.assertIn('ConnectError', exc.message)
        self.assertIn('No upstream HTTP status available', exc.message)
        self.assertNotIn(TOKEN, exc.message)
        self.assertNotIn(NIC, exc.message)

    async def test_transport_timeout_is_distinct_from_http_timeout(self):
        def handler(request):
            raise httpx.ReadTimeout(f'Failed request: {request.url}', request=request)
        with self.assertRaises(official.OfficialTimeout) as caught:
            await self.request(handler)
        self.assertIsNone(caught.exception.http_status)
        self.assertIn('ReadTimeout', caught.exception.message)
        self.assertNotIn(TOKEN, caught.exception.message)

        for status in (408, 504):
            exc = await self.error(status, {'message': 'Gateway error'})
            self.assertIsInstance(exc, official.OfficialTimeout)

    async def test_identity_or_year_mismatch_does_not_expose_returned_record(self):
        exc = await self.error(200, {**RESULT, 'nic': '912345678V'})
        self.assertIn('NIC did not match', exc.message)
        self.assertNotIn('912345678V', exc.message)
        exc = await self.error(200, {**RESULT, 'year': '2024'})
        self.assertIn('exam year did not match', exc.message)

    async def test_explicit_invalid_nic_keeps_existing_classification(self):
        with self.assertRaises(official.OfficialError) as caught:
            await self.request(lambda _: httpx.Response(
                500, json={'errMsge': 'Invalid NIC Number'}))
        self.assertEqual(caught.exception.kind, 'invalid')
        self.assertEqual(caught.exception.message, 'Invalid NIC.')
        self.assertEqual(caught.exception.http_status, 500)

    async def test_verification_error_keeps_existing_classification(self):
        exc = await self.error(403, {'errMsge': f'Invalid CAPTCHA {NIC} {TOKEN}'}, kind='captcha')
        self.assertIn('Verification failed', exc.message)

    async def test_successful_result_is_unchanged(self):
        result = await self.request(lambda _: httpx.Response(200, json=RESULT))
        self.assertEqual(result['values']['ICT Grade'], 'A')
