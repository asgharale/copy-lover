from contextlib import contextmanager

import redis
from django.conf import settings

_client = None


@contextmanager
def dest_lock(key: str, timeout: int = 60, blocking_timeout: int = 30):
    """Redis lock. If Redis is disabled or the lock can't be taken in time, we proceed anyway."""
    global _client
    if not settings.USE_REDIS:
        yield
        return
    if _client is None:
        _client = redis.Redis.from_url(settings.REDIS_URL)
    lock = _client.lock(f"lock:{key}", timeout=timeout, blocking_timeout=blocking_timeout)
    acquired = lock.acquire()
    try:
        yield
    finally:
        if acquired:
            try:
                lock.release()
            except redis.exceptions.LockError:
                pass