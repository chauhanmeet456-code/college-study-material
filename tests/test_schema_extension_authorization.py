import pytest

from config import Config
import utils.database as database


REMOTE_URL = 'postgresql://test-user:test-password@remote.example/studyhub'


def _configure_remote_postgres(
    monkeypatch,
    *,
    run_extensions=True,
    allow_remote_schema=False,
    approved_host='remote.example',
):
    monkeypatch.setattr(Config, 'IS_RENDER', False)
    monkeypatch.setattr(Config, 'DATABASE_CONFIG_ERROR', None)
    monkeypatch.setattr(Config, 'DATABASE_URL', REMOTE_URL)
    monkeypatch.setattr(Config, 'USE_POSTGRES', True)
    monkeypatch.setattr(Config, 'USE_SQLITE', False)
    monkeypatch.setattr(Config, 'RUN_SCHEMA_EXTENSIONS', run_extensions)
    monkeypatch.setattr(
        Config, 'ALLOW_REMOTE_SCHEMA_EXTENSIONS', allow_remote_schema
    )
    monkeypatch.setattr(
        Config, 'APPROVED_REMOTE_DATABASE_HOST', approved_host
    )
    monkeypatch.setattr(Config, 'SECRET_KEY', 'test-secret')


def test_sqlite_app_startup_skips_schema_extensions_by_default(
    monkeypatch, caplog
):
    from app import create_app

    monkeypatch.setattr(Config, 'IS_RENDER', False)
    monkeypatch.setattr(Config, 'DATABASE_CONFIG_ERROR', None)
    monkeypatch.setattr(Config, 'DATABASE_URL', None)
    monkeypatch.setattr(Config, 'USE_POSTGRES', False)
    monkeypatch.setattr(Config, 'USE_SQLITE', True)
    monkeypatch.setattr(Config, 'RUN_SCHEMA_EXTENSIONS', False)
    monkeypatch.setattr(Config, 'SECRET_KEY', 'test-secret')

    def unexpected_connection():
        raise AssertionError('disabled schema extensions must not connect')

    monkeypatch.setattr(database, 'get_connection', unexpected_connection)

    with caplog.at_level('ERROR', logger='studyhub.app'):
        app = create_app()

    assert app
    assert (
        'One or more database schema extensions could not be initialized.'
        not in caplog.text
    )
    assert database.ensure_schema_extensions() is False


def test_postgres_schema_extensions_are_disabled_without_run_flag(monkeypatch):
    _configure_remote_postgres(monkeypatch, run_extensions=False)

    def unexpected_connection():
        raise AssertionError('disabled schema extensions must not connect')

    monkeypatch.setattr(database, 'get_connection', unexpected_connection)

    assert database.ensure_schema_extensions() is False


def test_app_startup_refuses_remote_schema_changes_without_authorization(
    monkeypatch,
):
    from app import create_app

    _configure_remote_postgres(monkeypatch, allow_remote_schema=False)

    def unexpected_connection():
        raise AssertionError('authorization must be checked before connecting')

    monkeypatch.setattr(database, 'get_connection', unexpected_connection)

    with pytest.raises(
        database.SchemaExtensionAuthorizationError,
        match='ALLOW_REMOTE_SCHEMA_EXTENSIONS',
    ):
        create_app()


def test_remote_worker_uses_the_same_schema_authorization(monkeypatch):
    from utils import notification_worker

    _configure_remote_postgres(monkeypatch, allow_remote_schema=False)

    def unexpected_connection():
        raise AssertionError('authorization must be checked before connecting')

    monkeypatch.setattr(database, 'get_connection', unexpected_connection)

    with pytest.raises(
        database.SchemaExtensionAuthorizationError,
        match='ALLOW_REMOTE_SCHEMA_EXTENSIONS',
    ):
        notification_worker.run_worker(once=True)


def test_worker_uses_existing_queue_when_schema_extensions_are_disabled(
    monkeypatch,
):
    from utils import notification_worker

    monkeypatch.setattr(Config, 'IS_RENDER', False)
    monkeypatch.setattr(Config, 'DATABASE_CONFIG_ERROR', None)
    monkeypatch.setattr(Config, 'DATABASE_URL', None)
    monkeypatch.setattr(Config, 'USE_POSTGRES', False)
    monkeypatch.setattr(Config, 'USE_SQLITE', True)
    monkeypatch.setattr(Config, 'RUN_SCHEMA_EXTENSIONS', False)

    class Connection:
        closed = False

        def close(self):
            self.closed = True

    connection = Connection()
    monkeypatch.setattr(
        notification_worker, 'get_connection', lambda: connection
    )
    monkeypatch.setattr(
        notification_worker, '_has_table', lambda *_args: True
    )
    monkeypatch.setattr(
        notification_worker,
        'ensure_schema_extensions',
        lambda: pytest.fail('disabled worker startup must not run schema DDL'),
    )
    monkeypatch.setattr(
        notification_worker.notif_mod.OTPManager,
        'is_configured',
        lambda: True,
    )
    monkeypatch.setattr(
        notification_worker.notif_mod.NotificationService,
        'process_pending',
        lambda **_kwargs: (2, 1),
    )

    assert notification_worker.run_worker(once=True) == (2, 1)
    assert connection.closed


def test_worker_exits_when_queue_table_is_missing_and_extensions_are_disabled(
    monkeypatch,
):
    from utils import notification_worker

    monkeypatch.setattr(Config, 'IS_RENDER', False)
    monkeypatch.setattr(Config, 'DATABASE_CONFIG_ERROR', None)
    monkeypatch.setattr(Config, 'DATABASE_URL', None)
    monkeypatch.setattr(Config, 'USE_POSTGRES', False)
    monkeypatch.setattr(Config, 'USE_SQLITE', True)
    monkeypatch.setattr(Config, 'RUN_SCHEMA_EXTENSIONS', False)

    class Connection:
        closed = False

        def close(self):
            self.closed = True

    connection = Connection()
    monkeypatch.setattr(
        notification_worker, 'get_connection', lambda: connection
    )
    monkeypatch.setattr(
        notification_worker, '_has_table', lambda *_args: False
    )
    monkeypatch.setattr(
        notification_worker,
        'ensure_schema_extensions',
        lambda: pytest.fail('disabled worker startup must not run schema DDL'),
    )
    monkeypatch.setattr(
        notification_worker.notif_mod.OTPManager,
        'is_configured',
        lambda: pytest.fail('worker must not start without its queue table'),
    )

    assert notification_worker.run_worker(once=True) == (0, 0)
    assert connection.closed


def test_unapproved_remote_host_is_rejected_before_connection(monkeypatch):
    _configure_remote_postgres(
        monkeypatch,
        allow_remote_schema=True,
        approved_host='different.example',
    )

    def unexpected_connection():
        raise AssertionError('host approval must be checked before connecting')

    monkeypatch.setattr(database, 'get_connection', unexpected_connection)

    with pytest.raises(
        database.SchemaExtensionAuthorizationError,
        match='does not match',
    ):
        database.ensure_schema_extensions()


class _FakeCursor:
    def __init__(self, connection):
        self.connection = connection

    def execute(self, query, params=None):
        self.connection.statements.append((query, params))
        return self

    def close(self):
        return None

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.close()


class _FakeConnection:
    def __init__(self):
        self.statements = []
        self.closed = False
        self.commit_count = 0

    def cursor(self):
        return _FakeCursor(self)

    def execute(self, query, params=None):
        self.statements.append((query, params))
        return _FakeCursor(self)

    def commit(self):
        self.commit_count += 1

    def close(self):
        self.closed = True


def test_approved_remote_app_startup_uses_only_mocked_connection(monkeypatch):
    from app import create_app

    _configure_remote_postgres(monkeypatch, allow_remote_schema=True)
    connection = _FakeConnection()
    monkeypatch.setattr(database, 'get_connection', lambda: connection)
    monkeypatch.setattr(database, '_has_table', lambda *_args: True)
    monkeypatch.setattr(database, '_has_column', lambda *_args: True)

    app = create_app()

    assert app
    assert connection.closed
    assert connection.commit_count == 1
    assert len(connection.statements) == 18
    assert all(
        statement.lstrip().upper().startswith('CREATE INDEX')
        for statement, _params in connection.statements
    )


def test_init_postgres_requires_confirmation_before_connecting(
    monkeypatch,
):
    import init_postgres

    _configure_remote_postgres(monkeypatch, allow_remote_schema=True)
    monkeypatch.delenv('CONFIRM_POSTGRES_SCHEMA_INIT', raising=False)

    def unexpected_connect(*_args, **_kwargs):
        raise AssertionError('confirmation must be checked before connecting')

    monkeypatch.setattr(init_postgres.psycopg, 'connect', unexpected_connect)

    with pytest.raises(RuntimeError, match='CONFIRM_POSTGRES_SCHEMA_INIT=YES'):
        init_postgres.init_postgres()


def test_confirmed_postgres_initializer_uses_mock_connection_only(
    monkeypatch,
):
    import init_postgres

    _configure_remote_postgres(monkeypatch, allow_remote_schema=True)
    monkeypatch.setenv('CONFIRM_POSTGRES_SCHEMA_INIT', 'YES')
    connection = _FakeConnection()
    connect_args = []

    def fake_connect(url, **kwargs):
        connect_args.append((url, kwargs))
        return connection

    monkeypatch.setattr(init_postgres.psycopg, 'connect', fake_connect)

    init_postgres.init_postgres()

    assert connect_args[0][0] == REMOTE_URL
    assert connection.statements[0][0] == init_postgres.SCHEMA_SQL
    assert connection.commit_count == 1
    assert connection.closed
