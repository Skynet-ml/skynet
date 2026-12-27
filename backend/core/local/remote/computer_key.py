"""Keep the private keys of phone control in the encrypted vault (SKY-1706).

The signing key is made one time. It names this computer, so it stays when the person signs out: only the paired
phones go away then. The vault is the one of the other secrets of the app.
"""

from __future__ import annotations

import base64
import secrets
import threading

from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat, load_der_private_key
from sqlalchemy import Engine

from ...connectors.vault import ConnectorVault

_SIGNING = "remote_signing_key"
_TLS = "remote_tls_key"
_IDS = "remote_id_key"
_METHOD = "local"
_LOCK = threading.Lock()


def _load(engine: Engine, username: str, name: str) -> bytes | None:
    """Read a key.

    Args:
        engine: The local database.
        username: The local user.
        name: The name of the key.

    Returns:
        The key (PKCS 8, DER), or ``None`` when there is none.

    Raises:
        DomainError: The vault cannot read it. A new key must not replace it then.
    """
    secret = ConnectorVault(engine).resolve(username, name)
    return base64.b64decode(secret.access_token) if secret is not None else None


def _store(engine: Engine, username: str, name: str, key: bytes) -> None:
    """Write a key.

    Args:
        engine: The local database.
        username: The local user.
        name: The name of the key.
        key: The key (PKCS 8, DER).
    """
    ConnectorVault(engine).save(
        username, name, access_token=base64.b64encode(key).decode("ascii"), auth_method=_METHOD, account_label=None
    )


def signing_key(engine: Engine, username: str) -> ec.EllipticCurvePrivateKey:
    """Return the signing key of this computer, and make it the first time.

    Args:
        engine: The local database.
        username: The local user.

    Returns:
        The P-256 key.

    Raises:
        DomainError: The vault cannot be used.
        TypeError: The stored key is of another kind.
    """
    with _LOCK:
        stored = _load(engine, username, _SIGNING)
        if stored is None:
            key = ec.generate_private_key(ec.SECP256R1())
            _store(engine, username, _SIGNING, key.private_bytes(Encoding.DER, PrivateFormat.PKCS8, NoEncryption()))
            return key
    loaded = load_der_private_key(stored, None)
    if not isinstance(loaded, ec.EllipticCurvePrivateKey):
        raise TypeError("The signing key is not a P-256 key")
    return loaded


def id_key(engine: Engine, username: str) -> bytes:
    """Return the secret that makes the opaque ids of accounts, keys and repositories, and make it the first time.

    Args:
        engine: The local database.
        username: The local user.

    Returns:
        32 bytes that stay the same.

    Raises:
        DomainError: The vault cannot be used.
    """
    with _LOCK:
        stored = _load(engine, username, _IDS)
        if stored is None:
            stored = secrets.token_bytes(32)
            _store(engine, username, _IDS, stored)
    return stored


def load_tls_key(engine: Engine, username: str) -> bytes | None:
    """Return the TLS key of the direct connection.

    Args:
        engine: The local database.
        username: The local user.

    Returns:
        The key (PKCS 8, DER), or ``None`` when there is none.
    """
    return _load(engine, username, _TLS)


def store_tls_key(engine: Engine, username: str, key: bytes) -> None:
    """Write the TLS key of the direct connection.

    Args:
        engine: The local database.
        username: The local user.
        key: The key (PKCS 8, DER).
    """
    _store(engine, username, _TLS, key)
