"""One guard for the code that creates, wipes or drops tables in a throwaway PostgreSQL database.

The host part of a URL does not prove which server libpq connects to: query keys, environment
variables and service files can name another one.
"""

from __future__ import annotations

import os

from sqlalchemy import make_url

LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
# Each other key is refused: ``service`` and a nested ``dsn`` hide a host, and ``dbname`` replaces the database that
# the caller put in the URL.
_KNOWN_QUERY_KEYS = frozenset(
    {"host", "hostaddr", "port", "user", "password", "sslmode", "connect_timeout", "application_name", "options"}
)


def foreign_database_targets(db_url: str, disposable_host: str | None = None) -> list[str]:
    """Return each part of a database URL or of the libpq environment that is not proven local.

    Every host that is named must be local, also a URL host that the query replaces or one that libpq
    would ignore, so the guard does not depend on which name wins. No host at all, or a folder, is a
    local Unix socket.

    Args:
        db_url: The SQLAlchemy URL of a PostgreSQL database.
        disposable_host: The name of one throwaway server that is also allowed.

    Returns:
        The names of the refused parts, with no password. An empty list means that the server is local
        or the disposable one.
    """
    url = make_url(db_url)
    foreign = [f"query key {key!r}" for key in url.query if key not in _KNOWN_QUERY_KEYS]
    foreign += [name for name in ("PGSERVICE", "PGSERVICEFILE") if os.environ.get(name)]
    arguments = url.get_dialect()().create_connect_args(url)[1]
    named = [("host", url.host), ("host", arguments.get("host")), ("hostaddr", arguments.get("hostaddr"))]
    named += [(name, os.environ.get(name)) for name in ("PGHOST", "PGHOSTADDR")]
    for name, hosts in named:
        for host in (hosts or "").split(","):
            if host and host not in LOOPBACK_HOSTS and host != disposable_host and not host.startswith("/"):
                foreign.append(f"{name}={host!r}")
    return list(dict.fromkeys(foreign))
