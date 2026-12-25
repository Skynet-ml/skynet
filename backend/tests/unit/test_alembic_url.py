"""Tests that each Alembic config keeps a database URL that contains ``%``.

An Alembic config reads ``%`` as a placeholder, so an encoded character in the URL raised a
``ValueError`` that also showed the password. The checks here compare inside a boolean, so a
failure does not print the URL.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import sqlalchemy
from alembic.config import Config
from pydantic import SecretStr
from sqlalchemy import make_url

import manage
from alembic import command
from core.config import settings
from core.storage.tests import test_remote_jobstore_postgres as postgres_tests

_ALEMBIC_INI = Path(__file__).resolve().parents[2] / "alembic.ini"

URLS = [
    pytest.param("postgresql+psycopg2://user:word@/db?host=%2Ftmp%2Fpg", id="socket folder in the query"),
    pytest.param("postgresql+psycopg2://user:pa%25ss%40word@localhost:5432/db", id="encoded character in the password"),
]


class ReachedError(Exception):
    """The code got as far as the engine."""


@pytest.mark.parametrize("url", URLS)
def test_env_gives_the_original_url_to_the_engine(
    monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str], url: str
) -> None:
    """``alembic/env.py`` builds its engine from the exact ``REMOTE_DB_URL`` and does not print it.

    Args:
        monkeypatch: Sets the URL and stops before a connection starts.
        capfd: Captures the output.
        url: The database URL.
    """
    engines: list[sqlalchemy.Engine] = []
    engine_from_config = sqlalchemy.engine_from_config

    def stop(*args: Any, **kwargs: Any) -> None:
        """Build the real engine, keep it and stop.

        Args:
            args: The arguments of ``engine_from_config``.
            kwargs: The keyword arguments of ``engine_from_config``.
        """
        engines.append(engine_from_config(*args, **kwargs))
        raise ReachedError

    monkeypatch.delenv("APP_SECRETS_FILE", raising=False)
    monkeypatch.setenv("REMOTE_DB_URL", url)
    monkeypatch.setattr(sqlalchemy, "engine_from_config", stop)
    config = Config(str(_ALEMBIC_INI))
    config.attributes["configure_logger"] = False

    error = ""
    try:
        command.upgrade(config, "head")
    except (ReachedError, ValueError) as raised:
        error = type(raised).__name__

    assert error == "ReachedError"
    same_url = engines[0].url == make_url(url)
    assert same_url
    printed = url in "".join(capfd.readouterr())
    assert not printed


@pytest.mark.parametrize("url", URLS)
@pytest.mark.parametrize("caller", ["manage.py setup", "test database upgrade"])
def test_each_caller_keeps_the_original_url_in_its_config(
    monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str], caller: str, url: str
) -> None:
    """The other two places that set the URL keep it and do not print it.

    Args:
        monkeypatch: Replaces the upgrade and each step that needs a database.
        capfd: Captures the output.
        caller: The code that makes the config.
        url: The database URL.
    """
    urls: list[str | None] = []

    def stop(config: Config, revision: str) -> None:
        """Keep the URL of the config and stop.

        Args:
            config: The Alembic config.
            revision: The target revision.
        """
        urls.append(config.get_main_option("sqlalchemy.url"))
        raise ReachedError

    monkeypatch.setattr(command, "upgrade", stop)
    monkeypatch.setattr(manage, "cmd_check", lambda: None)
    monkeypatch.setattr(settings, "remote_db_url", SecretStr(url))

    try:
        if caller == "manage.py setup":
            manage.cmd_setup()
        else:
            postgres_tests._upgrade_to_head(url)
    except (ReachedError, ValueError, SystemExit):
        pass

    same_url = urls == [url]
    assert same_url
    printed = url in "".join(capfd.readouterr())
    assert not printed
