"""Shared test fixtures for the AI News Platform test suite."""

from __future__ import annotations

import pytest


@pytest.fixture()
def settings():
    """Return a Settings instance tuned for testing.

    Overrides the database URL to point at a dedicated test database and
    disables external integrations so unit tests never touch real services.
    """
    from src.core.config import Settings

    return Settings(
        database_url="postgresql+asyncpg://ainews:ainews@localhost:5432/ainews_test",
        debug=True,
        log_format="console",
    )
