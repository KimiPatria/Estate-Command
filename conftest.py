"""Test-run setup shared by every test module."""

import pytest


@pytest.fixture(scope="session", autouse=True)
def _temporary_account_store(tmp_path_factory):
    """Accounts and sessions go to a temporary file, never the real access.db."""
    import access
    access.use_db(tmp_path_factory.mktemp("access") / "access.db")
    yield
