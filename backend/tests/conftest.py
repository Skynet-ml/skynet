"""Test configuration for Skynet backend.

Requirements:
    - BACKEND_AUTH_SECRET in backend/.env (for test_load.py)
    - PostgreSQL that the backend server uses (for test_load.py)
    - Backend server running on localhost:8000 (for test_load.py)
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
from pathlib import Path
from uuid import uuid4

import pytest
import requests  # type: ignore[import-untyped]
from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from core.config import settings
from core.storage.models import UserModel

load_dotenv(Path(__file__).resolve().parents[1] / ".env")

_BASE_URL = "http://localhost:8000"
_TEST_AUTH_GROUP = "skynet-tests"
_ENSURED_ACCOUNTS: set[str] = set()


def _base64url(value: bytes) -> str:
    """Encode bytes as unpadded base64url text."""
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


def _ensure_account(username: str) -> None:
    """Create the ``users`` row a live-server test identity needs to authenticate.

    The backend refuses a session JWT whose account row is missing (SKY-150),
    so each synthetic identity gets an internal row with a hash that never
    verifies. Each identity is checked once per test session.

    Args:
        username: Account identity to create when missing.
    """
    if username in _ENSURED_ACCOUNTS:
        return
    engine = create_engine(settings.remote_db_url.get_secret_value())
    with Session(engine) as session:
        if session.get(UserModel, username) is None:
            session.add(UserModel(email=username, name=username, password_hash="", is_internal=True))
            session.commit()
    engine.dispose()
    _ENSURED_ACCOUNTS.add(username)


def backend_auth_headers(username: str = "backend-test") -> dict[str, str]:
    """Build the bearer auth header expected by protected live-server tests.

    Args:
        username: Subject/name claim to place in the signed backend token.

    Returns:
        HTTP headers containing a signed bearer token.
    """
    secret = os.getenv("BACKEND_AUTH_SECRET")
    if not secret:
        pytest.skip(
            "BACKEND_AUTH_SECRET not set — live-server auth tests need a backend token secret",
        )
    _ensure_account(username)
    now = int(time.time())
    header = _base64url(json.dumps({"alg": "HS256", "typ": "JWT"}).encode("utf-8"))
    payload = _base64url(
        json.dumps(
            {
                "aud": "skynet-backend",
                "iss": "skynet-frontend",
                "sub": username,
                "name": username,
                "role": "user",
                "groups": [_TEST_AUTH_GROUP],
                "iat": now,
                "exp": now + 3600,
                "jti": str(uuid4()),
            },
        ).encode("utf-8"),
    )
    signature = _base64url(
        hmac.new(
            secret.encode("utf-8"),
            f"{header}.{payload}".encode("ascii"),
            hashlib.sha256,
        ).digest(),
    )
    return {"Authorization": f"Bearer {header}.{payload}.{signature}"}


def is_server_available() -> bool:
    """Return ``True`` when the backend at ``localhost:8000`` answers ``/health``.

    Returns:
        ``True`` on a 200 response within a 2 s timeout, ``False`` for any
        connection error or non-200 status.
    """
    try:
        return requests.get(f"{_BASE_URL}/health", timeout=2).status_code == 200
    except (requests.RequestException, OSError):
        return False


requires_server = pytest.mark.skipif(
    not is_server_available(),
    reason="Backend server not running on localhost:8000 — start with: cd backend && .venv/bin/python main.py",
)
