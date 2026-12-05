import time
from types import SimpleNamespace
from urllib.parse import urlsplit

import psycopg
from flask import Flask, g

import utils.database as database
from config import Config


class FakeCursor:
    def __init__(self, connection):
        self.connection = connection
        self.closed = False

    def fetchone(self):
        if not self.connection.alive:
            raise psycopg.OperationalError('connection terminated')
        return (1,)

    def close(self):
        self.closed = True


class FakePostgresConnection:
    def __init__(self, *, rollback_fails=False):
        self.closed = False
        self.alive = True
        self.rollback_fails = rollback_fails
        self.rollback_calls = 0
        self.autocommit = False
        self.queries = []
        self.pgconn = SimpleNamespace(
            status=psycopg.pq.ConnStatus.OK,
            transaction_status=psycopg.pq.TransactionStatus.IDLE,
        )

    def execute(self, query):
        self.queries.append(query)
        if self.closed or not self.alive:
            raise psycopg.OperationalError('connection terminated')
        if not self.autocommit:
            self.pgconn.transaction_status = psycopg.pq.TransactionStatus.INTRANS
        return FakeCursor(self)

    def rollback(self):
        self.rollback_calls += 1
        if self.rollback_fails:
            raise psycopg.OperationalError('rollback failed')
        self.pgconn.transaction_status = psycopg.pq.TransactionStatus.IDLE

    def close(self):
        self.closed = True
        self.pgconn.status = psycopg.pq.ConnStatus.BAD


def _pool_with_empty_thread_local(monkeypatch):
    pool = database.PostgreSQLConnectionPool()
    monkeypatch.setattr(database._tls, 'pg_pool', [], raising=False)
    return pool


def test_select_connection_is_rolled_back_before_returning_to_pool(monkeypatch):
    pool = _pool_with_empty_thread_local(monkeypatch)
    connection = FakePostgresConnection()
    connection.execute('SELECT 1')
    wrapped = database.PooledConnection(connection, pool)

    wrapped.close()
    wrapped.close()

    assert connection.rollback_calls == 1
    assert (
        connection.pgconn.transaction_status
        == psycopg.pq.TransactionStatus.IDLE
    )
    assert database._tls.pg_pool == [connection]
    assert wrapped.closed


def test_failed_transaction_is_reset_before_connection_reuse(monkeypatch):
    pool = _pool_with_empty_thread_local(monkeypatch)
    connection = FakePostgresConnection()
    connection.pgconn.transaction_status = psycopg.pq.TransactionStatus.INERROR

    pool.put(connection)

    assert connection.rollback_calls == 1
    assert not connection.closed
    assert (
        connection.pgconn.transaction_status
        == psycopg.pq.TransactionStatus.IDLE
    )
    assert database._tls.pg_pool == [connection]


def test_connection_is_discarded_when_rollback_fails(monkeypatch):
    pool = _pool_with_empty_thread_local(monkeypatch)
    connection = FakePostgresConnection(rollback_fails=True)
    connection.pgconn.transaction_status = psycopg.pq.TransactionStatus.INERROR

    pool.put(connection)

    assert connection.rollback_calls == 1
    assert connection.closed
    assert database._tls.pg_pool == []


def test_neon_terminated_connection_is_discarded_on_checkout(monkeypatch):
    pool = _pool_with_empty_thread_local(monkeypatch)
    stale = FakePostgresConnection()
    stale.alive = False
    stale._studyhub_last_used = (
        time.time() - database._POOL_HEALTHCHECK_INTERVAL_SECONDS - 1
    )
    database._tls.pg_pool.append(stale)
    fresh = FakePostgresConnection()
    monkeypatch.setattr(
        pool, '_create_connection', lambda: fresh,
    )

    result = pool.get()

    assert result is fresh
    assert stale.closed
    assert not fresh.closed
    assert fresh.queries == []


def test_recently_used_connection_skips_network_health_check(monkeypatch):
    pool = _pool_with_empty_thread_local(monkeypatch)
    connection = FakePostgresConnection()
    connection._studyhub_last_used = time.time()
    database._tls.pg_pool.append(connection)

    result = pool.get()

    assert result is connection
    assert connection.queries == []
    assert connection.rollback_calls == 0
    assert (
        connection.pgconn.transaction_status
        == psycopg.pq.TransactionStatus.IDLE
    )


def test_idle_connection_is_health_checked_after_interval(monkeypatch):
    pool = _pool_with_empty_thread_local(monkeypatch)
    connection = FakePostgresConnection()
    connection._studyhub_last_used = (
        time.time() - database._POOL_HEALTHCHECK_INTERVAL_SECONDS - 1
    )
    database._tls.pg_pool.append(connection)

    result = pool.get()

    assert result is connection
    assert connection.queries == ['SELECT 1']


def test_pool_metrics_measure_creation_reuse_health_check_and_reset(monkeypatch):
    database_url = 'postgresql://test@localhost/studyhub'
    pool = database.PostgreSQLConnectionPool(database_url=database_url)
    connection = FakePostgresConnection()
    monkeypatch.setattr(
        database.psycopg,
        'connect',
        lambda url, **kwargs: connection,
    )
    app = Flask(__name__)

    with app.test_request_context('/'):
        checked_out = pool.get()
        assert checked_out is connection
        pool.put(checked_out)

        connection._studyhub_last_used = (
            time.time() - database._POOL_HEALTHCHECK_INTERVAL_SECONDS - 1
        )
        checked_out = pool.get()
        assert checked_out is connection
        connection.execute('SELECT application query')
        pool.put(checked_out)

        metrics = g.database_metrics

    assert metrics['pool_checkout_count'] == 2
    assert metrics['pool_checkout_success_count'] == 2
    assert metrics['connection_create_count'] == 1
    assert metrics['connection_create_success_count'] == 1
    assert metrics['connection_reuse_count'] == 1
    assert metrics['health_check_count'] == 1
    assert metrics['health_check_success_count'] == 1
    assert metrics['connection_reset_count'] >= 4
    assert metrics['connection_rollback_count'] == 2
    assert metrics['pool_checkout_ms'] >= 0
    assert metrics['connection_create_ms'] >= 0
    assert metrics['health_check_ms'] >= 0
    assert metrics['connection_reset_ms'] >= 0
    assert metrics['connection_rollback_ms'] >= 0


def test_explicit_url_pool_uses_target_url_without_touching_application_pool(
    monkeypatch,
):
    production_url = (
        'postgresql://migration:secret@production.example/neondb'
    )
    tls_kwargs = {
        'sslmode': 'verify-full',
        'sslrootcert': r'C:\certs\cacert.pem',
    }
    development_url = 'postgresql://dev@development.example/neondb'
    development_pool_marker = object()
    monkeypatch.setattr(Config, 'DATABASE_URL', development_url)
    monkeypatch.setattr(Config, 'DATABASE_CONFIG_ERROR', None)
    monkeypatch.setattr(
        database._tls,
        'pg_pool',
        [development_pool_marker],
        raising=False,
    )
    monkeypatch.setattr(database._tls, 'pg_url_pools', {}, raising=False)
    connect_calls = []

    class ExplicitConnection:
        def __init__(self):
            self.closed = False
            self.pgconn = SimpleNamespace(
                status=psycopg.pq.ConnStatus.OK,
                transaction_status=psycopg.pq.TransactionStatus.IDLE,
            )

        def close(self):
            self.closed = True
            self.pgconn.status = psycopg.pq.ConnStatus.BAD

    connection = ExplicitConnection()

    def fake_connect(url, **kwargs):
        connect_calls.append((url, kwargs))
        return connection

    monkeypatch.setattr(database.psycopg, 'connect', fake_connect)

    wrapped = database.get_connection_for_url(
        production_url,
        connect_kwargs=tls_kwargs,
    )

    assert connect_calls[0][0] == production_url
    assert urlsplit(connect_calls[0][0]).hostname == 'production.example'
    assert connect_calls[0][1] == {
        'row_factory': psycopg.rows.dict_row,
        'connect_timeout': Config.DB_CONNECT_TIMEOUT,
        'application_name': 'studyhub',
        'sslmode': 'verify-full',
        'sslrootcert': r'C:\certs\cacert.pem',
    }
    assert Config.DATABASE_URL == development_url
    assert database._tls.pg_pool == [development_pool_marker]

    wrapped.close()

    assert database._tls.pg_pool == [development_pool_marker]
    assert connection in next(iter(database._tls.pg_url_pools.values()))._connections


def test_readonly_connection_skips_rollback_and_resets_autocommit(monkeypatch):
    pool = _pool_with_empty_thread_local(monkeypatch)
    connection = FakePostgresConnection()
    connection._studyhub_last_used = time.time()
    database._tls.pg_pool.append(connection)

    assert database._POOL_HEALTHCHECK_INTERVAL_SECONDS >= 60

    checked_out = pool.get(readonly=True)
    assert checked_out is connection
    assert connection.autocommit is True

    connection.execute('SELECT 1')
    assert (
        connection.pgconn.transaction_status
        == psycopg.pq.TransactionStatus.IDLE
    )

    wrapped = database.PooledConnection(connection, pool)
    wrapped.close()

    assert connection.rollback_calls == 0
    assert connection.autocommit is False
    assert database._tls.pg_pool == [connection]
