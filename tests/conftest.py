"""Fixtures every suite shares: the session's private Postgres and API clients whose writes roll back."""

import copy
import uuid
from collections.abc import Callable
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from dataclasses import field

import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy import create_engine
from sqlalchemy import make_url
from sqlalchemy import pool
from sqlalchemy import text
from sqlalchemy.orm import Session
from sqlalchemy.orm import sessionmaker

from slate.api import API_PREFIX
from slate.api.callers import get_current_caller
from slate.api.main import create_api
from slate.api.oidc_auth import OIDCIdentity
from slate.api.oidc_auth import ScopedClient
from slate.api.oidc_auth import get_oidc_identity
from slate.config import Settings
from slate.config import get_settings
from slate.database.session import get_db_engine
from slate.database.session import get_sqlalchemy_session
from tests.environment import APP
from tests.environment import CREATE_ROLES
from tests.environment import OWNER
from tests.environment import OWNER_PASSWORD
from tests.environment import PrivateServices
from tests.environment import alembic_config
from tests.session_database import get_test_runner_settings
from tests.session_database import get_transactional_session
from tests.session_database import set_test_connection
from tests.session_database import test_settings

# A test names a resource route below the prefix: `/issues` reaches `/api/v1/issues`.
API_BASE_URL = f'http://testserver{API_PREFIX}'

# The person a logged-in client calls as. Their `sub` is what a close naming no actor records.
TEST_PERSON = OIDCIdentity(subject='test-person', client_id='slate-cli-test')


@pytest.fixture(scope='session', autouse=True)
def private_services():
    with PrivateServices(test_settings) as services:
        yield services


@pytest.fixture
def app_writes_the_trail(private_services):
    """slate_app may write audit_trail for one test, which stands in for an import the owner ran."""
    private_services.run_as_owner(f'GRANT INSERT, UPDATE ON audit_trail TO {APP}')
    yield
    private_services.run_as_owner(f'REVOKE INSERT, UPDATE ON audit_trail FROM {APP}')


@pytest.fixture(scope='session')
def api(private_services):
    return create_api(settings=test_settings)


@contextmanager
def transactional_api_client(api, caller: Callable[[], OIDCIdentity | ScopedClient] | None, engine: Engine | None = None):
    """A client and a session sharing one transaction, which is rolled back when the test ends.

    `engine` defaults to the session's database.
    """
    connection = (engine or get_db_engine(test_settings)).connect()
    transaction = connection.begin()
    set_test_connection(connection)
    session = Session(bind=connection, join_transaction_mode='create_savepoint')
    original_overrides = api.dependency_overrides.copy()
    api.dependency_overrides[get_sqlalchemy_session] = get_transactional_session
    api.dependency_overrides[get_settings] = get_test_runner_settings
    if caller is not None:
        api.dependency_overrides[get_current_caller] = caller
    try:
        yield TestClient(api, base_url=API_BASE_URL), session
    finally:
        api.dependency_overrides = original_overrides
        session.close()
        set_test_connection(None)
        transaction.rollback()
        connection.close()


@pytest.fixture
def txn_api(api):
    """A client with no caller set: the real token chain runs, so a test overrides `get_oidc_identity`."""
    with transactional_api_client(api, caller=None) as client_and_session:
        yield client_and_session


@pytest.fixture
def txn_api_logged_in(api):
    """A client calling as `TEST_PERSON`."""
    with transactional_api_client(api, caller=lambda: TEST_PERSON) as client_and_session:
        yield client_and_session


# A database migrated to head once, which each committing test copies as a database of its own.
COMMITTED_TEMPLATE = 'slate_committed_template'


def database_uri(private_services: PrivateServices, database: str) -> str:
    return make_url(private_services.superuser_uri()).set(database=database).render_as_string(hide_password=False)


@pytest.fixture(scope='session')
def committed_template(private_services) -> Iterator[str]:
    """Create the template as a deployment creates its database, with the two roles' grants, and migrate it as the owner."""
    admin = create_engine(private_services.superuser_uri(), isolation_level='AUTOCOMMIT', poolclass=pool.NullPool)
    with admin.connect() as connection:
        connection.execute(text(f'CREATE DATABASE {COMMITTED_TEMPLATE}'))
    inside = create_engine(database_uri(private_services, COMMITTED_TEMPLATE), isolation_level='AUTOCOMMIT', poolclass=pool.NullPool)
    with inside.connect() as connection:
        for statement in CREATE_ROLES:
            if not statement.startswith('CREATE ROLE'):
                connection.execute(text(statement.format(owner=OWNER, app=APP, database=COMMITTED_TEMPLATE)))
    inside.dispose()
    postgres = private_services.settings.postgres
    owner = make_url(postgres.db_uri).set(username=OWNER, password=OWNER_PASSWORD, database=COMMITTED_TEMPLATE)
    command.upgrade(alembic_config(owner.render_as_string(hide_password=False)), 'head')
    try:
        yield COMMITTED_TEMPLATE
    finally:
        with admin.connect() as connection:
            connection.execute(text(f'DROP DATABASE IF EXISTS {COMMITTED_TEMPLATE} WITH (FORCE)'))
        admin.dispose()


@dataclass
class CommittedApi:
    """A client whose every request commits, on a database of the test's own, and who it calls as.

    `call_as` sets the token's identity for the requests after it. `engine` is the app's login,
    and `superuser` reaches what no role of the app may, such as rewriting the trail as a restore would.
    """

    client: TestClient
    engine: Engine
    superuser: Engine
    identity: list[OIDCIdentity | ScopedClient] = field(default_factory=list)

    def call_as(self, identity: OIDCIdentity | ScopedClient) -> TestClient:
        self.identity[:] = [identity]
        return self.client


@pytest.fixture
def committed_api(api, private_services, committed_template) -> Iterator[CommittedApi]:
    """The API on a fresh copy of the template, each request in its own committed transaction.

    The change feed serves only rows whose transaction has ended, so a test of it cannot share one
    transaction that rolls back. Calls go as `TEST_PERSON` until `call_as` names another identity.
    """
    database = f'slate_committed_{uuid.uuid4().hex[:12]}'
    admin = create_engine(private_services.superuser_uri(), isolation_level='AUTOCOMMIT', poolclass=pool.NullPool)
    with admin.connect() as connection:
        connection.execute(text(f'CREATE DATABASE {database} TEMPLATE {committed_template} OWNER {OWNER}'))
        connection.execute(text(f'GRANT CONNECT ON DATABASE {database} TO {APP}'))
    settings: Settings = copy.deepcopy(test_settings)
    settings.postgres.database = database
    engine = create_engine(settings.postgres.db_uri, poolclass=pool.NullPool)
    superuser = create_engine(database_uri(private_services, database), poolclass=pool.NullPool)
    sessions = sessionmaker(bind=engine, autoflush=False)

    def committed_session() -> Iterator[Session]:
        with sessions() as session:
            yield session

    calls = CommittedApi(TestClient(api, base_url=API_BASE_URL), engine, superuser, [TEST_PERSON])
    original_overrides = api.dependency_overrides.copy()
    api.dependency_overrides[get_sqlalchemy_session] = committed_session
    api.dependency_overrides[get_settings] = lambda: copy.deepcopy(settings)
    api.dependency_overrides[get_oidc_identity] = lambda: calls.identity[0]
    try:
        yield calls
    finally:
        api.dependency_overrides = original_overrides
        engine.dispose()
        superuser.dispose()
        with admin.connect() as connection:
            connection.execute(text(f'DROP DATABASE {database} WITH (FORCE)'))
        admin.dispose()
