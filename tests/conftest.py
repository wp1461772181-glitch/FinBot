import os
import re
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, make_url


_DEFAULT_TEST_DATABASE_URL = (
    "postgresql+psycopg://market_evidence:market_evidence_dev@localhost:55432/test_market_evidence"
)
_TEST_DATABASE_NAME = re.compile(r"test_[a-z0-9_]+")


def _make_disposable_database_url() -> URL:
    """Return a unique PostgreSQL database URL reserved for this pytest run.

    ``DATABASE_URL`` is deliberately ignored so tests cannot mutate the
    developer database.  Set ``TEST_DATABASE_URL`` to a PostgreSQL URL whose
    database name begins with ``test_`` when the local defaults are unsuitable.
    """
    configured_url = make_url(os.getenv("TEST_DATABASE_URL", _DEFAULT_TEST_DATABASE_URL))
    if configured_url.get_backend_name() != "postgresql":
        raise RuntimeError("TEST_DATABASE_URL must use PostgreSQL")
    if not configured_url.database or not _TEST_DATABASE_NAME.fullmatch(configured_url.database):
        raise RuntimeError(
            "TEST_DATABASE_URL must name a database beginning with 'test_' to protect development data"
        )

    disposable_name = f"{configured_url.database}_{uuid4().hex}"
    if len(disposable_name) > 63:
        raise RuntimeError("TEST_DATABASE_URL database name leaves no room for a disposable test suffix")

    return configured_url.set(database=disposable_name)


_DISPOSABLE_DATABASE_URL = _make_disposable_database_url()
os.environ["DATABASE_URL"] = _DISPOSABLE_DATABASE_URL.render_as_string(hide_password=False)
# Never let a normal local pytest run discover a real developer owner-login
# file. Auth tests opt in explicitly with generated tmp_path configuration.
os.environ["PERSONAL_CHAT_LOGIN_PATH"] = os.path.join(
    os.path.abspath(os.getenv("TMPDIR", "/tmp")), f"pytest-missing-owner-{uuid4().hex}.json"
)
# Credential encryption is a deployment setting, not a developer-machine secret.
# Keep the suite hermetic on CI where neither MODEL_CREDENTIAL_KEY nor
# APP_API_ACCESS_KEY is present.
os.environ.setdefault("MODEL_CREDENTIAL_KEY", "pytest-model-credential-key-0123456789abcdef")
# The archive build worker could reach SEC: no test starts it through the app; its own tests switch it on with a faked build.
os.environ["FINBOT_ARCHIVE_BUILDS"] = "off"
# The helper is on by default in the app (11-28); the kernel's tests describe the tool list without it, and the helper's own tests turn it on.
os.environ["FINBOT_HELPER"] = "off"
# The kernel tests were written for turns that start low; tests/test_kernel_tiers.py checks the default (mid) on its own.
os.environ.setdefault("FINBOT_KERNEL_START_TIER", "low")
# The 「此刻」 line (time and channel) is on in the app; the kernel tests describe the messages without it, tests/test_humanlike.py turns it on.
os.environ["FINBOT_KERNEL_SCENE"] = "off"
# Forecasting is frozen (12-06) and the model is not offered it in production.  The kernel's tests use ``forecast`` and
# ``revise_forecast`` as their examples of a paid, third-tier operation and of a card with materials to tick, and that code still
# serves the pages and cards already waiting; they run with it offered.  tests/test_forecast_model_tools.py covers the default.
os.environ["FORECAST_MODEL_TOOLS"] = "on"

# These imports must remain after DATABASE_URL is set so every application
# module and test shares the disposable database engine.
from app.database import engine
from app.main import app


@pytest.fixture(scope="session", autouse=True)
def disposable_database():
    admin_url = _DISPOSABLE_DATABASE_URL.set(database="postgres")
    admin_engine = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    created = False
    try:
        with admin_engine.connect() as connection:
            connection.execute(text(f'CREATE DATABASE "{_DISPOSABLE_DATABASE_URL.database}"'))
        created = True
        yield
    finally:
        engine.dispose()
        try:
            if created:
                with admin_engine.connect() as connection:
                    connection.execute(
                        text(f'DROP DATABASE IF EXISTS "{_DISPOSABLE_DATABASE_URL.database}" WITH (FORCE)')
                    )
        finally:
            admin_engine.dispose()


@pytest.fixture(scope="session")
def client():
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture(autouse=True)
def _no_latest_known_unless_asked(request, monkeypatch):
    """The "latest known" block reads the shared test database, and its known-symbol cache is process-wide (any test that starts the app
    warms it).  A test of something else must not get a block because an earlier test left rows or a warm cache behind: here every
    ``block_for`` is empty unless the test file is about the block itself or the test sets its own."""
    from app import latest_known
    if request.module.__name__.rsplit(".", 1)[-1] == "test_latest_known":
        yield
        return

    async def nothing(*args, **kwargs):
        return None, []

    monkeypatch.setattr(latest_known, "block_for", nothing)
    yield
