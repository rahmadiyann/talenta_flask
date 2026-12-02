"""
Authentication helper functions for Talenta API
"""

import re
import time
import threading
from typing import Optional, Dict

# Per-account cookie-login cache. Each clock job (and its retries) used to log in
# fresh, so two accounts firing at the same minute plus retries hammered Mekari's
# login endpoint and got rate-limited ("Login failed: 200 OK"). Caching the
# session cookie per account for a few minutes cuts that login volume sharply.
# Keyed by EMAIL (unique per account) so one account's session is never reused
# for another.
_cookie_lock = threading.Lock()
_COOKIE_CACHE: Dict[str, Dict] = {}   # email -> {'cookies': str, 'exp': float}
_COOKIE_TTL = 480                      # 8 minutes


def invalidate_cookies(email: str) -> None:
    """Drop a cached cookie session (e.g. after a 401) so the next call re-logs in."""
    with _cookie_lock:
        _COOKIE_CACHE.pop(email, None)


def _normalize_cookie(raw: Optional[str]) -> str:
    """
    Accept a cookie string as stored. If the user pasted only the PHPSESSID value
    from the browser (no ``name=``), add the cookie name so it forms a valid
    Cookie header.
    """
    raw = (raw or '').strip()
    if not raw:
        return ''
    if '=' not in raw:
        return 'PHPSESSID=' + raw
    return raw


def get_cookies_for_account(account: Dict, force_refresh: bool = False) -> str:
    """
    Get authentication cookies for a specific account.

    Prefers automatic email/password authentication (cached per account for a few
    minutes to avoid re-logging-in on every clock attempt) and falls back to a
    manual cookie stored on the account.

    Args:
        account: Account dict with email/password and/or cookies.
        force_refresh: skip the cache and perform a fresh login (used after a 401).

    Returns:
        Cookie string.

    Raises:
        Exception: If no usable credentials are configured or auth fails.
    """
    from src.api import talenta
    from src.core.logger import get_logger

    logger = get_logger('talenta_auth')

    email = account.get('email') or ''
    password = account.get('password') or ''
    manual_cookies = _normalize_cookie(account.get('cookies'))
    label = account.get('label')

    # A manual browser cookie is preferred for the clock path: it skips Mekari's
    # login, which gets rate-limited after repeated automated attempts. On a
    # force_refresh (triggered by a 401) the cookie is stale, so fall through to
    # a fresh email/password login instead.
    if manual_cookies and not force_refresh:
        logger.info(f"🍪 Using manual cookie for '{label}' (bypasses login)")
        return manual_cookies

    if email and password:
        if not force_refresh:
            with _cookie_lock:
                entry = _COOKIE_CACHE.get(email)
                if entry and entry['exp'] > time.time():
                    return entry['cookies']

        logger.info(f"🔐 Authenticating account '{label}' with email/password...")
        try:
            cookies = talenta.fetch_cookies(email, password)
            with _cookie_lock:
                _COOKIE_CACHE[email] = {'cookies': cookies, 'exp': time.time() + _COOKIE_TTL}
            return cookies
        except Exception as error:
            logger.warning(f'⚠️  Automatic authentication failed: {error}')
            if manual_cookies:
                logger.info('🔄 Falling back to manual cookie...')
                return manual_cookies
            raise

    if manual_cookies:
        logger.info(f"🍪 Using manual cookie authentication for '{label}'")
        return manual_cookies

    raise Exception(
        f"Account '{label}' has no usable credentials. "
        "Set email/password or a manual cookie."
    )


def get_cookies():
    """
    Get authentication cookies (automatic or manual)

    Returns:
        Cookie string

    Raises:
        Exception: If authentication fails
    """
    # Import here to avoid circular dependency
    from src.api import talenta
    from src.config import config_local
    from src.core.logger import get_logger

    logger = get_logger('talenta_auth')

    # Check if email and password are provided for automatic authentication
    if config_local.EMAIL and config_local.PASSWORD:
        logger.info('🔐 Using automatic authentication with email/password...')
        try:
            return talenta.fetch_cookies(config_local.EMAIL, config_local.PASSWORD)
        except Exception as error:
            logger.warning(f'⚠️  Automatic authentication failed: {error}')
            logger.info('🔄 Falling back to manual cookies...')

            if not config_local.COOKIES_TALENTA or config_local.COOKIES_TALENTA == 'PHPSESSID=<value>':
                raise Exception(
                    'Manual cookies not configured. Please set either EMAIL/PASSWORD or COOKIES_TALENTA in config.py'
                )
            return config_local.COOKIES_TALENTA

    # Fallback to manual cookies
    if not config_local.COOKIES_TALENTA or config_local.COOKIES_TALENTA == 'PHPSESSID=<value>':
        raise Exception(
            'Authentication not configured. Please set either:\n'
            '1. EMAIL and PASSWORD for automatic authentication, OR\n'
            '2. COOKIES_TALENTA for manual cookie authentication\n'
            'Check config.py for examples.'
        )

    logger.info('🍪 Using manual cookie authentication...')
    return config_local.COOKIES_TALENTA


def extract_authenticity_token(html: str) -> Optional[str]:
    """
    Extract authenticity token from login page HTML

    Args:
        html: HTML content of the login page

    Returns:
        The authenticity token or None if not found
    """
    token_patterns = [
        r'name="authenticity_token" value="([^"]+)"',
        r'<input[^>]*name="authenticity_token"[^>]*value="([^"]+)"',
        r'authenticity_token[^"]*"([^"]+)"',
    ]

    for pattern in token_patterns:
        match = re.search(pattern, html)
        if match:
            return match.group(1)

    return None


def extract_cookies(headers: Dict[str, str]) -> str:
    """
    Extract cookies from response headers

    Args:
        headers: Response headers dictionary

    Returns:
        Formatted cookie string
    """
    set_cookie = headers.get('set-cookie', '')

    if not set_cookie:
        return ''

    # Split by comma and extract cookie name=value pairs
    cookies = []
    for cookie in set_cookie.split(','):
        cookie_part = cookie.strip().split(';')[0]
        if cookie_part:
            cookies.append(cookie_part)

    return '; '.join(cookies)
