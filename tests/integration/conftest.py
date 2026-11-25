import os

os.environ["DATABASE_URL"] = os.environ["TEST_DATABASE_URL"]

import pytest
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from alembic import command
from app.database import get_db
from app.main import app

engine = create_engine(os.environ["TEST_DATABASE_URL"])
TestSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


@pytest.fixture(scope="session", autouse=True)
def apply_migrations():
    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", os.environ["TEST_DATABASE_URL"])
    command.upgrade(config, "head")
    yield


@pytest.fixture(autouse=True)
def clean_database():
    yield
    with engine.begin() as connection:
        connection.execute(
            text(
                "TRUNCATE TABLE list_members, lists, mutes, follows, blocks, reports, "
                "notification_outbox "
                "RESTART IDENTITY CASCADE"
            )
        )


@pytest.fixture
def db_session():
    session = TestSessionLocal()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def client():
    def override_get_db():
        session = TestSessionLocal()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_get_db
    yield TestClient(app)
    app.dependency_overrides.clear()


@pytest.fixture
def session_factory():
    """Fabrica de sesiones independientes.

    Para los tests que necesitan dos conexiones vivas a la vez y por eso no
    pueden compartir la transaccion de db_session.
    """
    return TestSessionLocal
