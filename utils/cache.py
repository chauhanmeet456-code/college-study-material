"""Safe bounded TTL caching for public, non-sensitive StudyHub read queries.

Design principles:
- Zero paid dependencies required: defaults to a thread-safe bounded LRU+TTL
  in-process cache (ideal for Render single-worker ``gthread`` deployments).
- Optional Redis L2: enabled only when ``CACHE_REDIS_URL`` or ``REDIS_URL`` is
  configured and the ``redis`` package is installed; degrades gracefully on any
  Redis error so application requests never fail.
- Security guardrails: explicitly refuses to cache keys associated with OTPs,
  OAuth state/tokens/codes, passwords, sessions, or user-private data, and
  returns deep copies so caller mutations cannot corrupt cached entries.
"""

import copy
import hashlib
import json
import logging
import threading
import time
from collections import OrderedDict

from flask import g, has_app_context, has_request_context, current_app

from config import Config

_cache_logger = logging.getLogger('studyhub.cache')

# Substrings that must NEVER appear in shared cache keys.
_BLOCKED_KEY_FRAGMENTS = (
    'otp',
    'oauth',
    'token',
    'secret',
    'password',
    'session',
    'private',
    'favorite',
    'credential',
)


def _is_forbidden_key(key):
    lowered = str(key or '').lower()
    return any(fragment in lowered for fragment in _BLOCKED_KEY_FRAGMENTS)


def _is_unsafe_value(value):
    """Reject database connections, cursors, or callable/un-copyable objects."""
    if callable(value):
        return True
    mod = getattr(type(value), '__module__', '') or ''
    name = type(value).__name__.lower()
    if (
        'sqlite3' in mod
        or 'psycopg' in mod
        or 'pymysql' in mod
        or 'cursor' in name
        or 'connection' in name
    ):
        return True
    return False


def _json_default(obj):
    if hasattr(obj, 'isoformat'):
        return obj.isoformat()
    raise TypeError(f'Object of type {type(obj).__name__} is not JSON serializable')


def cache_scope():
    """Return a short deterministic scope identifier for the active DB target."""
    if Config.USE_SQLITE:
        raw = f'sqlite:{Config.SQLITE_DB}'
    elif Config.USE_POSTGRES:
        raw = f'postgres:{Config.DATABASE_URL or ""}'
    else:
        raw = f'mysql:{Config.MYSQL_HOST}:{Config.MYSQL_PORT}:{Config.MYSQL_DB}'
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()[:12]


def is_cache_enabled():
    """Return whether application caching is active for the current context."""
    if not getattr(Config, 'CACHE_ENABLED', True):
        return False
    if has_app_context():
        if not current_app.config.get('CACHE_ENABLED', True):
            return False
        if current_app.testing and not current_app.config.get('CACHE_IN_TESTING', False):
            return False
    elif getattr(Config, 'TESTING', False) and not getattr(Config, 'CACHE_IN_TESTING', False):
        return False
    return True


class SafeTTLCache:
    """Thread-safe bounded LRU+TTL in-memory cache with optional Redis L2."""

    def __init__(self, max_items=512, default_ttl=60):
        self._max_items = max(16, int(max_items or 512))
        self._default_ttl = max(1, int(default_ttl or 60))
        self._lock = threading.RLock()
        self._entries = OrderedDict()
        self._namespace_versions = {}
        self._redis_client = None
        self._redis_url = None
        self._redis_retry_after = 0.0
        self._stats = {
            'hits': 0,
            'misses': 0,
            'sets': 0,
            'invalidations': 0,
            'evictions': 0,
            'errors': 0,
            'rejected_keys': 0,
            'redis_hits': 0,
            'redis_misses': 0,
            'redis_errors': 0,
        }

    def configure(self, max_items=None, default_ttl=None):
        with self._lock:
            if max_items is not None:
                self._max_items = max(16, int(max_items))
                while len(self._entries) > self._max_items:
                    self._entries.popitem(last=False)
                    self._stats['evictions'] += 1
            if default_ttl is not None:
                self._default_ttl = max(1, int(default_ttl))

    def _get_redis(self):
        redis_url = str(getattr(Config, 'CACHE_REDIS_URL', '') or '').strip()
        if not redis_url:
            return None
        now = time.monotonic()
        if now < self._redis_retry_after:
            return None
        if self._redis_client is not None and self._redis_url == redis_url:
            return self._redis_client
        try:
            import redis  # Optional dependency
            client = redis.Redis.from_url(
                redis_url,
                socket_connect_timeout=1.5,
                socket_timeout=1.5,
                decode_responses=True,
            )
            self._redis_client = client
            self._redis_url = redis_url
            return client
        except Exception as exc:
            self._stats['redis_errors'] += 1
            self._stats['errors'] += 1
            self._redis_client = None
            self._redis_retry_after = now + 30.0
            _cache_logger.debug('Optional Redis cache disabled (%s)', type(exc).__name__)
            return None

    def _scoped_key(self, key):
        return f'{cache_scope()}:{key}'

    @staticmethod
    def _namespace_of(key):
        return str(key).split(':', 1)[0] + ':'

    def _redis_full_key(self, redis_client, scoped_key, raw_key):
        ns = self._namespace_of(raw_key)
        ver_key = f'studyhub:cache:ver:{cache_scope()}:{ns}'
        ver = redis_client.get(ver_key)
        if ver is None:
            ver = '1'
        return f'studyhub:cache:{ver}:{scoped_key}'

    def _record_request_metric(self, hit, elapsed_ms):
        if not has_request_context():
            return
        metrics = getattr(g, 'cache_metrics', None)
        if metrics is None:
            metrics = {'hits': 0, 'misses': 0, 'cache_ms': 0.0}
            g.cache_metrics = metrics
        if hit:
            metrics['hits'] += 1
        else:
            metrics['misses'] += 1
        metrics['cache_ms'] += elapsed_ms

    def get(self, key):
        if _is_forbidden_key(key):
            with self._lock:
                self._stats['rejected_keys'] += 1
            return None
        started = time.perf_counter()
        scoped = self._scoped_key(key)
        now = time.monotonic()
        with self._lock:
            item = self._entries.get(scoped)
            if item is not None:
                value, expires_at = item
                if expires_at > now:
                    self._entries.move_to_end(scoped)
                    self._stats['hits'] += 1
                    self._record_request_metric(
                        True, (time.perf_counter() - started) * 1000,
                    )
                    return copy.deepcopy(value)
                self._entries.pop(scoped, None)

        redis_client = self._get_redis()
        if redis_client is not None:
            try:
                rkey = self._redis_full_key(redis_client, scoped, key)
                raw = redis_client.get(rkey)
                if raw is not None:
                    decoded = json.loads(raw)
                    with self._lock:
                        self._stats['hits'] += 1
                        self._stats['redis_hits'] += 1
                        self._store_l1(scoped, decoded, self._default_ttl, now)
                    self._record_request_metric(
                        True, (time.perf_counter() - started) * 1000,
                    )
                    return copy.deepcopy(decoded)
                with self._lock:
                    self._stats['redis_misses'] += 1
            except Exception as exc:
                with self._lock:
                    self._stats['redis_errors'] += 1
                    self._stats['errors'] += 1
                self._redis_retry_after = time.monotonic() + 30.0
                _cache_logger.debug('Redis cache get failed (%s)', type(exc).__name__)

        with self._lock:
            self._stats['misses'] += 1
        self._record_request_metric(False, (time.perf_counter() - started) * 1000)
        return None

    def _store_l1(self, scoped, value, ttl, now):
        if scoped in self._entries:
            self._entries.move_to_end(scoped)
        self._entries[scoped] = (copy.deepcopy(value), now + ttl)
        while len(self._entries) > self._max_items:
            self._entries.popitem(last=False)
            self._stats['evictions'] += 1

    def set(self, key, value, ttl=None):
        if _is_forbidden_key(key) or _is_unsafe_value(value):
            with self._lock:
                self._stats['rejected_keys'] += 1
            return False
        effective_ttl = max(1, int(ttl if ttl is not None else self._default_ttl))
        scoped = self._scoped_key(key)
        now = time.monotonic()
        try:
            cloned = copy.deepcopy(value)
        except Exception as exc:
            with self._lock:
                self._stats['errors'] += 1
            _cache_logger.debug('Cache serialization skipped (%s)', type(exc).__name__)
            return False

        with self._lock:
            self._store_l1(scoped, cloned, effective_ttl, now)
            self._stats['sets'] += 1

        redis_client = self._get_redis()
        if redis_client is not None:
            try:
                rkey = self._redis_full_key(redis_client, scoped, key)
                payload = json.dumps(cloned, default=_json_default)
                redis_client.setex(rkey, effective_ttl, payload)
            except Exception as exc:
                with self._lock:
                    self._stats['redis_errors'] += 1
                    self._stats['errors'] += 1
                self._redis_retry_after = time.monotonic() + 30.0
                _cache_logger.debug('Redis cache set failed (%s)', type(exc).__name__)
        return True

    def delete(self, key):
        scoped = self._scoped_key(key)
        with self._lock:
            removed = self._entries.pop(scoped, None) is not None
            if removed:
                self._stats['invalidations'] += 1
        redis_client = self._get_redis()
        if redis_client is not None:
            try:
                rkey = self._redis_full_key(redis_client, scoped, key)
                redis_client.delete(rkey)
            except Exception:
                with self._lock:
                    self._stats['redis_errors'] += 1
                    self._stats['errors'] += 1

    def invalidate_prefixes(self, *prefixes):
        if not prefixes:
            return
        scope_prefix = f'{cache_scope()}:'
        normalized = tuple(prefixes)
        with self._lock:
            to_delete = [
                k for k in self._entries.keys()
                if k.startswith(scope_prefix)
                and any(k[len(scope_prefix):].startswith(p) for p in normalized)
            ]
            for k in to_delete:
                self._entries.pop(k, None)
            if to_delete:
                self._stats['invalidations'] += len(to_delete)

        redis_client = self._get_redis()
        if redis_client is not None:
            seen_ns = set()
            for prefix in normalized:
                ns = self._namespace_of(prefix)
                if ns in seen_ns:
                    continue
                seen_ns.add(ns)
                try:
                    ver_key = f'studyhub:cache:ver:{cache_scope()}:{ns}'
                    redis_client.incr(ver_key)
                except Exception:
                    with self._lock:
                        self._stats['redis_errors'] += 1
                        self._stats['errors'] += 1

    def clear(self):
        with self._lock:
            self._entries.clear()
            self._stats['invalidations'] += 1

    def metrics(self):
        with self._lock:
            snapshot = dict(self._stats)
            snapshot['size'] = len(self._entries)
            snapshot['max_items'] = self._max_items
            snapshot['default_ttl'] = self._default_ttl
            return snapshot


_shared_cache = SafeTTLCache(
    max_items=getattr(Config, 'CACHE_MAX_ITEMS', 512),
    default_ttl=getattr(Config, 'CACHE_DEFAULT_TTL', 60),
)


def configure_cache(max_items=None, default_ttl=None):
    _shared_cache.configure(max_items=max_items, default_ttl=default_ttl)


def cache_get(key):
    if not is_cache_enabled():
        return None
    try:
        return _shared_cache.get(key)
    except Exception as exc:
        _cache_logger.warning('Cache get error (%s)', type(exc).__name__)
        return None


def cache_set(key, value, ttl=None):
    if not is_cache_enabled():
        return False
    try:
        return _shared_cache.set(key, value, ttl=ttl)
    except Exception as exc:
        _cache_logger.warning('Cache set error (%s)', type(exc).__name__)
        return False


def cache_delete(key):
    try:
        _shared_cache.delete(key)
    except Exception as exc:
        _cache_logger.warning('Cache delete error (%s)', type(exc).__name__)


def cache_invalidate(*prefixes):
    try:
        _shared_cache.invalidate_prefixes(*prefixes)
    except Exception as exc:
        _cache_logger.warning('Cache invalidation error (%s)', type(exc).__name__)


def cache_clear():
    _shared_cache.clear()


def get_cache_metrics():
    return _shared_cache.metrics()
