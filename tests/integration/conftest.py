"""Integration fixtures (Exercise 3.3.1; api added for 3.4.2): db_conn, service, api and count().

STAND-IN for the supplied Sprint 2/Starters/Week3/tests/integration/conftest.py,
which was not available. It runs against the seeded contract database
(python -m src.data.seed_database --reset), never bank.db.

Every test runs inside an OUTER transaction that is always rolled back. The
service's own transaction() becomes a SAVEPOINT inside it: its commit releases
the savepoint and its rollback undoes only its own work. So the seeded data is
never changed, and the tests pass when run twice in a row.
"""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, text
from sqlalchemy.orm import sessionmaker

from src.api.main import create_app
from src.data.database_manager import DatabaseManager
from src.data.seed_database import seed_path
from src.services.complaint_service import ComplaintService


@pytest.fixture(scope="session")
def database():
    path = seed_path()
    if not path.exists():
        pytest.skip(f"{path} not found: run python -m src.data.seed_database --reset")
    manager = DatabaseManager(f"sqlite:///{path}")

    # pysqlite starts transactions lazily and cannot nest SAVEPOINTs on its own.
    # Let SQLAlchemy issue BEGIN itself (SQLAlchemy docs, "Serializable isolation /
    # Savepoints / Transactional DDL").
    @event.listens_for(manager.engine, "connect")
    def _no_driver_transactions(dbapi_connection, _record):
        dbapi_connection.isolation_level = None

    @event.listens_for(manager.engine, "begin")
    def _begin(conn):
        conn.exec_driver_sql("BEGIN")

    yield manager
    manager.engine.dispose()


@pytest.fixture
def db_conn(database):
    """One connection holding the outer transaction; rolled back after every test."""
    conn = database.engine.connect()
    outer = conn.begin()
    try:
        yield conn
    finally:
        outer.rollback()
        conn.close()


@pytest.fixture
def service(database, db_conn, monkeypatch):
    """The real ComplaintService. Its transaction() runs as a SAVEPOINT on db_conn."""
    monkeypatch.setattr(database, "_sessions",
                        sessionmaker(bind=db_conn, join_transaction_mode="create_savepoint"))
    return ComplaintService(database)


@pytest.fixture
def api(database, service):
    """The real app over HTTP. Every request's transaction() is a SAVEPOINT on db_conn,
    so a GET sees an earlier PATCH in the same test, and all of it is rolled back after."""
    return TestClient(create_app(db=database, service=service))


def count(conn, table, **where):
    """Rows in `table` matching every column=value in `where` (on the test's connection)."""
    clause = " AND ".join(f"{column} = :{column}" for column in where) or "1 = 1"
    return conn.execute(text(f"SELECT COUNT(*) FROM {table} WHERE {clause}"), where).scalar_one()


def status_of(conn, complaint_id):
    return conn.execute(text("SELECT status FROM complaint WHERE complaint_id = :id"),
                        {"id": complaint_id}).scalar_one()
