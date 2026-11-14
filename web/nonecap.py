from __future__ import annotations
import os
from web.official import OfficialError, fetch_official

HCAPTCHA_SITEKEY = '883479e0-e276-482c-915f-00b65eaa4356'
PAGE_URL = 'https://result.doenets.lk/'


class NonecapError(Exception):
    def __init__(self, kind: str, message: str):
        self.kind = kind
        self.message = message
        super().__init__(message)


async def solve_nonecap(nic: str, api_key: str, exam_year: str) -> dict:
    """Solve hCaptcha via NoneCap, then fetch official examination results."""
    from nonecap import AsyncNoneCap, NoneCapError, AuthenticationError, InsufficientCreditsError

    sitekey = os.environ.get('HCAPTCHA_SITEKEY') or HCAPTCHA_SITEKEY
    try:
        async with AsyncNoneCap(api_key=api_key) as nc:
            solve = await nc.solve(
                type='hcaptcha',
                sitekey=sitekey,
                url=PAGE_URL,
            )
            captcha_token = solve.token
            if not captcha_token:
                raise NonecapError('captcha', 'CAPTCHA solve returned no token.')
    except (AuthenticationError, InsufficientCreditsError):
        raise NonecapError('key', 'Invalid or depleted NoneCap API key.') from None
    except NoneCapError as exc:
        msg = str(exc)
        if any(kw in msg.lower() for kw in ('key', 'auth', 'credit', 'balance', 'unauthorized', 'forbidden', 'quota')):
            raise NonecapError('key', 'Invalid or depleted NoneCap API key.') from None
        raise NonecapError('captcha', f'CAPTCHA solving failed: {msg[:150]}') from None
    except Exception as exc:
        raise NonecapError('captcha', f'CAPTCHA service error: {str(exc)[:150]}') from None

    try:
        return await fetch_official(nic, captcha_token, exam_year)
    except OfficialError as exc:
        raise NonecapError(exc.kind, exc.message) from exc
