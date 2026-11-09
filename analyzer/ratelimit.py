"""Fixed-window rate limiting for analysis requests, stored in the Django cache.

Each analysis costs a paid model call, so requests are capped per user when
logged in and per client IP otherwise. The window is fixed (counts reset at
the start of each window), which is simple and good enough to stop a script
from draining the API quota.

The database cache's `incr` is a read then a write, not atomic, so two
requests landing at the same instant can both slip through. That is an
acceptable margin for a quota guard; a Redis cache would make it exact.
"""

import time

from django.conf import settings
from django.core.cache import cache

DEFAULT_LIMITS = {
    'user': (15, 60 * 60),       # 15 analyses per hour per account
    'anonymous': (5, 60 * 60),   # 5 analyses per hour per IP
}


def client_ip(request):
    """Best-effort client IP.

    Behind Vercel's proxy, REMOTE_ADDR is the proxy, and Vercel sets
    X-Real-IP to the caller's address itself (overwriting anything the
    client sent). Elsewhere the header could be forged, so it is only
    trusted when RATELIMIT_TRUST_PROXY_HEADER is on.
    """
    if getattr(settings, 'RATELIMIT_TRUST_PROXY_HEADER', False):
        forwarded = request.META.get('HTTP_X_REAL_IP')
        if forwarded:
            return forwarded.strip()
    return request.META.get('REMOTE_ADDR', 'unknown')


def _scope(request):
    limits = getattr(settings, 'ANALYSIS_RATE_LIMITS', DEFAULT_LIMITS)
    if request.user.is_authenticated:
        return f'user:{request.user.pk}', limits['user']
    return f'ip:{client_ip(request)}', limits['anonymous']


def check_and_consume(request):
    """Count this request against its limit.

    Returns (allowed, retry_after_seconds). When the limit is already used up,
    nothing is counted and allowed is False.
    """
    identity, (limit, window) = _scope(request)
    now = int(time.time())
    window_start = now - (now % window)
    key = f'ratelimit:analyze:{identity}:{window_start}'

    # add() only writes when the key is missing, so the first request in a
    # window starts the count at 1 with an expiry matching the window.
    if cache.add(key, 1, timeout=window):
        return True, 0

    count = cache.get(key, 0)
    if count >= limit:
        return False, window_start + window - now

    try:
        cache.incr(key)
    except ValueError:
        # The key expired between add() and incr(): this is a fresh window.
        cache.add(key, 1, timeout=window)
    return True, 0
