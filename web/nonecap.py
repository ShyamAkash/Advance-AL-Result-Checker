from __future__ import annotations
import os
from web.official import OfficialError, fetch_official

HCAPTCHA_SITEKEY = '883479e0-e276-482c-915f-00b65eaa4356'
PAGE_URL = 'https://result.doenets.lk/'
SOLVE_TIMEOUT_SECONDS = 45.0


class NonecapError(Exception):
    def __init__(self, kind: str, message: str, *, retry_after: int | None = None):
        self.kind = kind
        self.message = message
        self.retry_after = retry_after
        super().__init__(message)


async def solve_nonecap(nic: str, api_key: str, exam_year: str) -> dict:
    """Solve hCaptcha via NoneCap, then fetch official examination results."""
    from nonecap import (
        AsyncNoneCap,
        NoneCapError,
        AuthenticationError,
        PermissionDeniedError,
        InsufficientCreditsError,
        RateLimitError,
        ServiceUnavailableError,
        APIConnectionError,
        APITimeoutError,
        SolveTimeoutError,
        SolveFailedError,
        ValidationError,
    )

    sitekey = os.environ.get('HCAPTCHA_SITEKEY') or HCAPTCHA_SITEKEY
    try:
        async with AsyncNoneCap(api_key=api_key) as nc:
            solve = await nc.solve(
                type='hcaptcha',
                sitekey=sitekey,
                url=PAGE_URL,
                timeout=SOLVE_TIMEOUT_SECONDS,
            )
            captcha_token = solve.token
            if not captcha_token:
                raise NonecapError('captcha', 'CAPTCHA solve returned no token.')
    except NonecapError:
        raise
    except (AuthenticationError, PermissionDeniedError):
        raise NonecapError('key', 'Invalid or unauthorized NoneCap API key.') from None
    except InsufficientCreditsError:
        raise NonecapError('key', 'NoneCap API key has insufficient credits.') from None
    except RateLimitError as exc:
        raise NonecapError(
            'rate_limit',
            'NoneCap rate or concurrency limit reached. Retry shortly.',
            retry_after=getattr(exc, 'retry_after', None),
        ) from None
    except (ServiceUnavailableError, APIConnectionError, APITimeoutError, SolveTimeoutError):
        raise NonecapError(
            'captcha_unavailable',
            'CAPTCHA solver timed out or is temporarily unavailable.',
        ) from None
    except (SolveFailedError, ValidationError) as exc:
        raise NonecapError('captcha', f'CAPTCHA solving failed: {str(exc)[:150]}') from None
    except NoneCapError as exc:
        msg = str(exc)
        lowered = msg.lower()
        if any(kw in lowered for kw in ('key', 'auth', 'credit', 'balance', 'unauthorized', 'forbidden', 'quota')):
            raise NonecapError('key', 'Invalid or depleted NoneCap API key.') from None
        if any(kw in lowered for kw in ('rate', 'concurrency', 'limit', 'too many')):
            raise NonecapError('rate_limit', f'NoneCap rate limit: {msg[:150]}') from None
        if any(kw in lowered for kw in ('timeout', 'timed out', 'maintenance', 'unavailable', 'connection')):
            raise NonecapError('captcha_unavailable', f'CAPTCHA service unavailable: {msg[:150]}') from None
        raise NonecapError('captcha', f'CAPTCHA solving failed: {msg[:150]}') from None
    except Exception as exc:
        raise NonecapError('captcha_unavailable', f'CAPTCHA service error: {str(exc)[:150]}') from None

    try:
        return await fetch_official(nic, captcha_token, exam_year)
    except OfficialError as exc:
        raise NonecapError(exc.kind, exc.message) from exc
