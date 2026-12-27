from __future__ import annotations
import re
from http import HTTPStatus
import httpx
from web.core import normalize_result

API_URL = 'https://result.doenets.lk/result/service/AlResult'


class OfficialError(Exception):
    def __init__(self, kind, message, http_status=None):
        self.kind = kind
        self.message = message
        self.http_status = http_status
        super().__init__(message)


class OfficialTimeout(OfficialError):
    def __init__(self, message='Results service timed out. No upstream HTTP status available.',
                 http_status=None):
        super().__init__('unavailable', message, http_status)


def http_diagnostic(status, detail):
    # Use the standard phrase, not an untrusted response reason/header.
    try:
        phrase = HTTPStatus(status).phrase
    except ValueError:
        phrase = 'Unknown status'
    return f'DoE HTTP {status} {phrase}. {detail}'


def transport_diagnostic(exc):
    # Request exceptions may include the URL with the NIC and CAPTCHA token.
    # Report only the exception class, never the exception text or request.
    return f'DoE request failed ({type(exc).__name__}). No upstream HTTP status available.'


def result_diagnostic(exc):
    # These are fixed messages emitted by normalize_result, not arbitrary
    # upstream data. Never display a student record or an exception payload.
    descriptions = {
        'The results service returned an unexpected response.':
            'Unexpected result response format.',
        'The service returned a different NIC. No result was saved.':
            'The returned NIC did not match. No result was saved.',
        'The official service returned a different exam year. No result was saved.':
            'The returned exam year did not match. No result was saved.',
        'No readable student result was returned. Complete a fresh CAPTCHA and retry.':
            'No readable student result was returned.',
    }
    return descriptions.get(str(exc), 'Unexpected result format (' + type(exc).__name__ + ').')


def error_text(data):
    if isinstance(data, dict):
        parts = []
        for key in ('errMsge','errMsg','message','error','detail','error_description'):
            value = data.get(key)
            if isinstance(value, str):
                parts.append(value)
            elif isinstance(value, dict):
                parts.append(error_text(value))
        return ' '.join(parts)
    return data[:4000] if isinstance(data, str) else ''


def classify_error(data):
    message = re.sub(r'\s+', ' ', error_text(data)).lower()
    if not message:
        return None
    # Verification and outages must not be mislabelled as an invalid student.
    if re.search(r'captcha|verification|token|rate.?limit|too many|temporar|unavailable|timed? out|connection|exception|stack trace', message):
        return 'captcha' if re.search(r'captcha|verification|token', message) else 'unavailable'
    # Missing results can mean unpublished marks or a wrong year. Only
    # explicit identification errors may move a student to a terminal state.
    if re.fullmatch(r'\s*(?:the |given |entered )?(?:'
                    r'(?:invalid|incorrect) (?:nic|national identity card)(?: (?:no|number))?'
                    r'|(?:nic|national identity card)(?: (?:no|number))? (?:is )?(?:invalid|incorrect|not valid)'
                    r')[.! ]*', message):
        return 'invalid'
    return None


async def fetch_official(nic, token, year):
    try:
        async with httpx.AsyncClient(timeout=25) as client:
            response = await client.get(API_URL,
                params={'index':'', 'nic':nic, 'h-captcha-response':token},
                headers={'Accept':'application/json'})
    except httpx.TimeoutException as exc:
        raise OfficialTimeout(transport_diagnostic(exc)) from None
    except httpx.RequestError as exc:
        raise OfficialError('unavailable', transport_diagnostic(exc)) from None
    status = response.status_code
    if status in (408, 504):
        raise OfficialTimeout(http_diagnostic(status, 'Results service timed out.'), status)
    is_json = True
    try:
        data = response.json()
    except ValueError:
        is_json = False
        data = response.text[:4000]
    # The service can return a NIC error payload with HTTP 500. Inspect that
    # payload before mapping its status to a generic server error.
    kind = classify_error(data)
    if status == 429:
        raise OfficialError('unavailable', http_diagnostic(status, 'Results service busy. Retry later.'), status)
    if kind == 'invalid' and status in (200, 400, 422, 500):
        raise OfficialError('invalid', 'Invalid NIC.', status)
    if kind == 'captcha':
        raise OfficialError('captcha', http_diagnostic(status, 'Verification failed. Complete a fresh CAPTCHA.'), status)
    if not response.is_success:
        detail = 'The results service returned an unsuccessful HTTP response.'
        if not is_json:
            detail = 'The results service returned a non-JSON error response.'
        raise OfficialError('unavailable', http_diagnostic(status, detail), status)
    if kind == 'unavailable':
        raise OfficialError('unavailable', http_diagnostic(status, 'The service reported an availability or processing error.'), status)
    if not is_json:
        raise OfficialError('unavailable', http_diagnostic(status, 'The results service returned a non-JSON response.'), status)
    if error_text(data):
        raise OfficialError('unavailable', http_diagnostic(status, 'The service returned an error message instead of a result.'), status)
    try:
        return normalize_result(data, nic, year)
    except (ValueError, TypeError, KeyError) as exc:
        raise OfficialError('unavailable', http_diagnostic(status, result_diagnostic(exc)), status) from None
