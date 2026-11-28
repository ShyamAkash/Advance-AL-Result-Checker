from __future__ import annotations
import re
import httpx
from web.core import normalize_result

API_URL = 'https://result.doenets.lk/result/service/AlResult'


class OfficialError(Exception):
    def __init__(self, kind, message):
        self.kind = kind
        self.message = message
        super().__init__(message)


class OfficialTimeout(OfficialError):
    def __init__(self):
        super().__init__('unavailable', 'Results service timed out.')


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
    if re.search(r'\bno (?:matching )?(?:results?|records?|candidates?|students?) (?:were )?found\b', message):
        return 'invalid'
    identity = r'(?:nic|index(?: number)?|candidate|student|record|result|details)'
    negative = r'(?:invalid|incorrect|not valid|not found|not exist|doesn.t exist|no matching|no results?|no records?|no candidate|no student|cannot find|could not find)'
    if re.search(identity+r'.{0,100}'+negative, message) or re.search(negative+r'.{0,100}'+identity, message):
        return 'invalid'
    return None


async def fetch_official(nic, token, year):
    try:
        async with httpx.AsyncClient(timeout=25) as client:
            response = await client.get(API_URL,
                params={'index':'', 'nic':nic, 'h-captcha-response':token},
                headers={'Accept':'application/json'})
    except httpx.TimeoutException:
        raise OfficialTimeout() from None
    except httpx.RequestError:
        raise OfficialError('unavailable', 'Results service unavailable.') from None
    if response.status_code in (408, 504):
        raise OfficialTimeout()
    try:
        data = response.json()
    except ValueError:
        data = response.text[:4000]
    # The service can return a NIC error payload with HTTP 500. Inspect that
    # payload before mapping its status to a generic server error.
    kind = classify_error(data)
    if kind == 'invalid':
        raise OfficialError('invalid', 'Invalid NIC.')
    if kind == 'captcha':
        raise OfficialError('captcha', 'Complete a fresh CAPTCHA.')
    if response.status_code == 429:
        raise OfficialError('unavailable', 'Results service busy. Retry later.')
    if not response.is_success or kind == 'unavailable':
        raise OfficialError('unavailable', 'Results service unavailable.')
    if error_text(data):
        raise OfficialError('unavailable', 'Result could not be retrieved.')
    try:
        return normalize_result(data, nic, year)
    except (ValueError, TypeError, KeyError):
        raise OfficialError('unavailable', 'Result does not match this NIC and exam year.') from None
