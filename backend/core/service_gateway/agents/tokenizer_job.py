"""Find, check and store the tokenizers of new open-weight models, with no person (SKY-1456).

One thread in each hosted API server runs :class:`TokenizerJob`. One server at a
time reads OpenRouter's public list and gets each missing tokenizer from the
model's public Hugging Face repository. The object store keeps the files, the
table ``stored_tokenizers`` says what each model got and why, and every server
copies the files to its own disk. A chat turn reads only
``stored_tokenizers``'s memory, so it never waits for any of this.

The files come from strangers. This module only moves their bytes:
``tokenizer_check`` opens each one first, in a limited process. It never reads
a repository's code or chat template.

A repository behind a gate needs a login whose owner has its access. The files
of such a repository, and of one with its own license, stay in the object store
and on the servers' disks: no release and no answer of the API holds them.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import Engine, func, select
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from core.api.alerts import send_alert
from core.api.observability import TOKENIZER_JOB_LOCK_KEY, advisory_lock
from core.billing.openrouter_prices import MODELS_URL
from core.config import settings
from core.storage.base import ObjectStore
from core.storage.models import StoredTokenizerModel, TokenCountCheckModel
from core.storage.object_store import pack_store

from .open_tokenizers import packed_source, source_for
from .stored_tokenizers import (
    MAX_GAP,
    catalog_name,
    file_path,
    give_back,
    hidden_models,
    hide_models,
    replace_state,
    set_catalog,
    take_notes,
)
from .token_count import counter_name
from .tokenizer_check import BAD_FORMAT

logger = logging.getLogger(__name__)

_TICK_SECONDS = 600.0
_PASS_EVERY = timedelta(hours=24)
_LOOK_AGAIN = timedelta(days=7)
# A failed request says nothing about the model, so the next day's pass asks again.
_LOOK_AGAIN_HTTP = timedelta(hours=12)
_WARN_AGAIN = timedelta(days=30)

# The site showed that there is no usable file. No other reason proves this, so no other one hides a model.
_NO_TOKENIZER = ("no_file", "not_found")

_HOST = "huggingface.co"
_HUB = f"https://{_HOST}"
_REPO = re.compile(r"[\w.-]+/[\w.-]+", re.ASCII)
_COMMIT = re.compile(r"[0-9a-f]{40}")
_CLIENT_NAME = "tokenizer-sync"
_REQUEST_SECONDS = 20.0
# The limit of one request does not stop a server that sends one byte at a time.
_DOWNLOAD_SECONDS = 180.0
_MAX_HOPS = 5
_MAX_INFO = 5 << 20
_MAX_FILE = 50 << 20
_MAX_CONFIG = 2 << 20

_CHECK_SCRIPT = Path(__file__).with_name("tokenizer_check.py")
_CHECK_SECONDS = 30.0

_MIN_CHECKS = 3
_MIN_TURNS = 5
# An alert's text is cut at 3,000 characters, so the rest waits for the next pass.
_WARN_LINES = 15

# The local files whose bytes this process compared with their digest.
_verified: set[Path] = set()


class _SkipError(Exception):
    """A model that gets no tokenizer now. The message is the ``reason`` of its row."""


class _TooManyRequestsError(Exception):
    """Hugging Face asked for a pause."""


class _NoAccessError(Exception):
    """The site refused the request with the login it had, if any."""


class _MissingError(Exception):
    """The site says that the address does not exist."""


def _get(client: httpx.Client, url: str, limit: int, token: str | None = None) -> bytes:
    """Read one file of Hugging Face.

    Args:
        client: The HTTP client.
        url: The address on huggingface.co.
        limit: The most bytes to read.
        token: The login for a repository behind a gate. Only huggingface.co itself gets it.

    Returns:
        The bytes.

    Raises:
        _MissingError: If the site has nothing at the address.
        _NoAccessError: If the site refuses the request.
        _SkipError: If the file is too large, or the site leads elsewhere.
        _TooManyRequestsError: If the site asks for a pause.
        httpx.HTTPError: If the request fails.
    """
    deadline = time.monotonic() + _DOWNLOAD_SECONDS
    target = httpx.URL(url)
    for _ in range(_MAX_HOPS):
        known = target.host == _HOST or target.host.endswith(".hf.co")
        if target.scheme != "https" or target.port is not None or not known:
            raise _SkipError("http")
        # A compressed answer could grow past the limit in one step.
        headers = {"Accept-Encoding": "identity"}
        # The files themselves are on other hosts, whose addresses already hold their own short permission.
        if token and target.host == _HOST:
            headers["Authorization"] = f"Bearer {token}"
        with client.stream("GET", target, headers=headers, follow_redirects=False) as response:
            if response.has_redirect_location:
                target = target.join(response.headers["location"])
                continue
            if response.status_code == 429:
                raise _TooManyRequestsError
            if response.status_code in (401, 403):
                raise _NoAccessError
            if response.status_code == 404:
                raise _MissingError
            response.raise_for_status()
            content = bytearray()
            for chunk in response.iter_raw():
                content += chunk
                if len(content) > limit:
                    raise _SkipError("too_large")
                if time.monotonic() > deadline:
                    raise _SkipError("http")
            return bytes(content)
    raise _SkipError("http")


def _read_info(repo: str, client: httpx.Client, token: str | None) -> tuple[dict[str, Any], bool]:
    """Read what the site says about a repository.

    Args:
        repo: The repository.
        client: The HTTP client.
        token: The login of the owner.

    Returns:
        The answer, and whether only the login can read the repository.

    Raises:
        _SkipError: If the repository is missing, or cannot be read.
    """
    url = f"{_HUB}/api/models/{repo}?blobs=true"
    private = False
    try:
        try:
            content = _get(client, url, _MAX_INFO)
        except _NoAccessError:
            # The site gives this answer to a stranger for a missing repository and for a private one.
            if not token:
                raise
            private = True
            content = _get(client, url, _MAX_INFO, token)
    except _MissingError:
        raise _SkipError("not_found") from None
    except _NoAccessError:
        # A login that ran out gets this answer too, so it does not prove that the repository is missing.
        raise _SkipError("no_access") from None
    return json.loads(content), private


def _check(name: str, content: bytes, config: bytes) -> bytes:
    """Let the limited process open a downloaded file.

    Args:
        name: ``tokenizer.json`` or ``tekken.json``.
        content: The file.
        config: The ``tokenizer_config.json``.

    Returns:
        The ``tokenizer.json`` to store. The process makes it from a ``tekken.json``.

    Raises:
        _SkipError: If the file is not fit for use.
    """
    with tempfile.TemporaryDirectory(prefix="skynet-tokenizer-check-") as folder:
        file, config_file, empty = Path(folder, name), Path(folder, "config.json"), Path(folder, "empty")
        file.write_bytes(content)
        config_file.write_bytes(config)
        empty.mkdir()
        try:
            code = subprocess.run(
                [sys.executable, "-I", str(_CHECK_SCRIPT), str(file), str(config_file)],
                cwd=empty,
                env={},
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=_CHECK_SECONDS,
                check=False,
            ).returncode
        except subprocess.TimeoutExpired:
            raise _SkipError("too_heavy") from None
        if code:
            # Any other code or signal means that the process met one of its limits.
            raise _SkipError("bad_format" if code == BAD_FORMAT else "too_heavy")
        return file.with_name("tokenizer.json").read_bytes()


def fetch_tokenizer(repo: str, client: httpx.Client, store: ObjectStore, token: str | None = None) -> dict[str, Any]:
    """Get the tokenizer of one repository and store it.

    Args:
        repo: The repository that OpenRouter names.
        client: The HTTP client. It must send no login of its own.
        store: The object store.
        token: The login for the repositories behind a gate.

    Returns:
        The columns of ``stored_tokenizers`` that say what the repository gave.

    Raises:
        _TooManyRequestsError: If the site asks for a pause.
    """
    row: dict[str, Any] = {"commit": None, "sha256": None, "size_bytes": None, "license": None, "reason": None}
    gated = False
    try:
        if not _REPO.fullmatch(repo) or ".." in repo:
            # The list is wrong, and that does not say that the model has no tokenizer.
            raise _SkipError("bad_format")
        info, private = _read_info(repo, client, token)
        license_name = (info.get("cardData") or {}).get("license")
        if isinstance(license_name, str):
            row["license"] = license_name[:64]
        files = {item["rfilename"] for item in info["siblings"]}
        name = next((name for name in ("tokenizer.json", "tekken.json") if name in files), None)
        if name is None:
            raise _SkipError("no_file")
        # The site writes a kind of gate, or ``false``. The login goes only where it is necessary, so a login
        # that ran out does not stop the open repositories.
        gated = info.get("gated") is not False
        if gated and not token:
            raise _SkipError("gated")
        login = token if gated or private else None
        if not _COMMIT.fullmatch(info["sha"]):
            raise _SkipError("http")
        row["commit"] = info["sha"]
        base = f"{_HUB}/{repo}/resolve/{info['sha']}"
        content = _get(client, f"{base}/{name}", _MAX_FILE, login)
        config = b"{}"
        if name == "tokenizer.json" and "tokenizer_config.json" in files:
            config = _get(client, f"{base}/tokenizer_config.json", _MAX_CONFIG, login)
        content = _check(name, content, config)
        digest = hashlib.sha256(content).hexdigest()
        store.put(f"tokenizers/{digest}.json", content)
        return row | {"sha256": digest, "size_bytes": len(content), "state": "ready"}
    except _SkipError as skip:
        reason = str(skip)
    except _NoAccessError:
        reason = "gated" if gated else "no_access"
    except _TooManyRequestsError:
        raise
    except Exception as error:  # one model must not end the pass
        logger.warning("Could not get the tokenizer of %s: %s", repo, type(error).__name__)
        reason = "http"
    return row | {"state": "failed" if reason == "http" else "skipped", "reason": reason}


def _aware(moment: datetime) -> datetime:
    """Give a time from the database its zone, which SQLite drops.

    Args:
        moment: The time, in UTC.

    Returns:
        The time with its zone.
    """
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _distrusted(session: Session) -> set[tuple[str, str]]:
    """Find the tokenizers whose counts missed the vendor's own counts too often.

    Args:
        session: The database session.

    Returns:
        The pairs of a model and a tokenizer.
    """
    checks, bad = func.sum(TokenCountCheckModel.checks), func.sum(TokenCountCheckModel.bad)
    pair = (TokenCountCheckModel.model, TokenCountCheckModel.tokenizer)
    found = session.execute(select(*pair).group_by(*pair).having(checks >= _MIN_CHECKS, bad * 2 > checks))
    return {(model, tokenizer) for model, tokenizer in found}


def _is_due(row: StoredTokenizerModel | None, repo: str, distrusted: set[tuple[str, str]], now: datetime) -> bool:
    """Tell whether the pass must look at a model.

    Args:
        row: What the last pass stored for it.
        repo: The repository that OpenRouter names now.
        distrusted: The pairs from :func:`_distrusted`.
        now: The time of the pass.

    Returns:
        ``False`` for a tokenizer in use, so a later push to its repository changes no count.
    """
    # A new login starts the server again, and its first pass then finds what the login opened.
    if row is None or row.repo != repo or row.reason in ("gated", "no_access"):
        return True
    if row.state == "ready" and (row.model, f"stored:{row.sha256}") not in distrusted:
        return False
    return now - _aware(row.checked_at) >= (_LOOK_AGAIN_HTTP if row.reason == "http" else _LOOK_AGAIN)


def read_catalog(client: httpx.Client) -> tuple[set[str], dict[str, str]]:
    """Read OpenRouter's public list of models.

    Args:
        client: The HTTP client.

    Returns:
        The names of all models, and the Hugging Face repository of each open
        one that this package has no tokenizer for.

    Raises:
        ValueError: If the answer is not a list of models.
        httpx.HTTPError: If the request fails.
    """
    response = client.get(MODELS_URL)
    response.raise_for_status()
    rows = [(row["id"].lower(), row.get("hugging_face_id")) for row in response.json()["data"]]
    if not rows:
        raise ValueError("The list of models is empty")
    # A route such as ":free" can name another repository, so the plain name writes last.
    rows.sort(key=lambda row: catalog_name(row[0]) == row[0])
    names = {catalog_name(model) for model, _ in rows}
    repos = {catalog_name(model): repo for model, repo in rows if repo and packed_source(model) is None}
    return names, repos


def run_pass(
    engine: Engine,
    store: ObjectStore,
    client: httpx.Client,
    repos: Mapping[str, str],
    now: datetime,
    token: str | None = None,
) -> bool:
    """Get the tokenizers that are missing. Only the server with the lock calls this.

    Args:
        engine: The database.
        store: The object store.
        client: The HTTP client.
        repos: The repository of each model, from :func:`read_catalog`.
        now: The time of the pass.
        token: The login for the repositories behind a gate.

    Returns:
        ``False`` when Hugging Face asked for a pause, so models are left.
    """
    with Session(engine, expire_on_commit=False) as session:
        rows = {row.model: row for row in session.scalars(select(StoredTokenizerModel))}
        distrusted = _distrusted(session)
    # Many models can share a repository.
    results: dict[str, dict[str, Any]] = {}
    for model, repo in sorted(repos.items()):
        if not _is_due(rows.get(model), repo, distrusted, now):
            continue
        if repo not in results:
            try:
                results[repo] = fetch_tokenizer(repo, client, store, token)
            except _TooManyRequestsError:
                return False
        with Session(engine) as session, session.begin():
            session.merge(StoredTokenizerModel(model=model, repo=repo, checked_at=now, **results[repo]))
    return True


def _is_on_disk(sha256: str, store: ObjectStore) -> bool:
    """Make sure that this computer has a stored tokenizer.

    Args:
        sha256: The digest of the file.
        store: The object store.

    Returns:
        ``False`` when neither the disk nor the store has the right bytes.
    """
    try:
        path = file_path(sha256)
        if path in _verified and path.exists():
            return True
        if not path.exists() or hashlib.sha256(path.read_bytes()).hexdigest() != sha256:
            content = store.get(f"tokenizers/{sha256}.json")
            if hashlib.sha256(content).hexdigest() != sha256:
                logger.error("The stored tokenizer %s has other bytes", sha256)
                return False
            path.parent.mkdir(mode=0o700, exist_ok=True)
            # This also fails when another user of the computer made the folder.
            path.parent.chmod(0o700)
            handle, name = tempfile.mkstemp(dir=path.parent)
            try:
                with os.fdopen(handle, "wb") as file:
                    file.write(content)
                Path(name).replace(path)
            except OSError:
                with contextlib.suppress(OSError):
                    Path(name).unlink()
                raise
    except Exception as error:
        logger.warning("Could not read the stored tokenizer %s: %s", sha256, type(error).__name__)
        return False
    _verified.add(path)
    return True


def refresh(engine: Engine, store: ObjectStore) -> None:
    """Bring this server up to date: the table, then the files, then the memory that the turns read.

    Args:
        engine: The database.
        store: The object store.
    """
    ready = StoredTokenizerModel.state == "ready"
    columns = (StoredTokenizerModel.model, StoredTokenizerModel.sha256, StoredTokenizerModel.repo)
    with Session(engine) as session:
        rows = [tuple(row) for row in session.execute(select(*columns).where(ready))]
        columns = (StoredTokenizerModel.model, StoredTokenizerModel.repo)
        unusable = StoredTokenizerModel.reason.in_(_NO_TOKENIZER)
        without = [tuple(row) for row in session.execute(select(*columns).where(unusable))]
        distrusted = _distrusted(session)
    wanted = [row for row in rows if packed_source(row[0]) is None]
    usable = {sha256 for sha256 in {row[1] for row in wanted} if _is_on_disk(sha256, store)}
    replace_state({model: (sha256, repo) for model, sha256, repo in wanted if sha256 in usable}, distrusted)
    hide_models({model: repo for model, repo in without if packed_source(model) is None})


def flush_notes(engine: Engine) -> None:
    """Add the noted turns of this server to the table. A failed write keeps them for the next one.

    Args:
        engine: The database.
    """
    notes = take_notes()
    if not notes:
        return
    table = TokenCountCheckModel
    insert = postgres_insert if engine.dialect.name == "postgresql" else sqlite_insert
    now = datetime.now(UTC)
    try:
        with Session(engine) as session, session.begin():
            # One order for every server, so two writes cannot wait for each other.
            for (model, method, tokenizer), note in sorted(notes.items(), key=lambda item: item[0]):
                new = insert(table).values(
                    model=model,
                    method=method,
                    tokenizer=tokenizer,
                    turns=note.turns,
                    checks=note.checks,
                    bad=note.bad,
                    last_gap=note.last_gap,
                    last_used_at=now,
                )
                session.execute(
                    new.on_conflict_do_update(
                        index_elements=[table.model, table.method, table.tokenizer],
                        set_={
                            "turns": table.turns + new.excluded.turns,
                            "checks": table.checks + new.excluded.checks,
                            "bad": table.bad + new.excluded.bad,
                            "last_gap": func.coalesce(new.excluded.last_gap, table.last_gap),
                            "last_used_at": new.excluded.last_used_at,
                        },
                    )
                )
    except Exception:
        give_back(notes)
        raise


def warn(engine: Engine, now: datetime) -> None:
    """Send one alert that names the used models whose count needs a person.

    Args:
        engine: The database.
        now: The time.
    """
    with Session(engine) as session, session.begin():
        distrusted = _distrusted(session)
        reasons = {row.model: row.reason for row in session.scalars(select(StoredTokenizerModel))}
        groups: dict[tuple[str, str], list[TokenCountCheckModel]] = {}
        by_vendor: Counter[str] = Counter()
        for row in session.scalars(select(TokenCountCheckModel).order_by(TokenCountCheckModel.model)):
            groups.setdefault((row.model, row.tokenizer), []).append(row)
            if now - _aware(row.last_used_at) <= timedelta(days=7):
                by_vendor[row.model] += row.turns if row.method == "vendor" else -row.turns
        lines: list[str] = []
        for (model, tokenizer), rows in groups.items():
            wrong = [
                row
                for row in rows
                if row.turns >= _MIN_TURNS
                and now - _aware(row.last_used_at) <= timedelta(days=7)
                and (
                    row.method == "estimate"
                    or (model, tokenizer) in distrusted
                    or (row.last_gap is not None and row.last_gap > MAX_GAP and row.bad >= 2)
                )
            ]
            # The turns from before the model got its own tokenizer need nobody.
            # A hidden model is no longer in use. A model that its vendor counts
            # most of the time has exact counts: a busy vendor explains the rest.
            if (
                not wrong
                or by_vendor[model] > 0
                or model in hidden_models()
                or counter_name(model, source_for(model)) != tokenizer
            ):
                continue
            if any(row.warned_at and now - _aware(row.warned_at) < _WARN_AGAIN for row in rows):
                continue
            if len(lines) == _WARN_LINES:
                break
            row = wrong[0]
            gap = "no gap measured" if row.last_gap is None else f"last gap {row.last_gap:.1%}"
            reason = reasons.get(model) or ("lost trust" if (model, tokenizer) in distrusted else "no open tokenizer")
            lines.append(
                f"{model}: {row.method} with {tokenizer[:24]}, {row.turns} turns, {gap}, "
                f"{row.bad} of {row.checks} checks bad, {reason}"
            )
            for row in rows:
                row.warned_at = now
    if lines:
        send_alert("Models with no exact token count", body="\n".join(lines), level="WARNING")


class TokenizerJob:
    """The thread of one server that keeps the tokenizers up to date."""

    def __init__(
        self,
        engine: Engine,
        store: ObjectStore,
        transport: httpx.BaseTransport | None = None,
        token: str | None = None,
    ) -> None:
        """Prepare the job. Nothing starts yet.

        Args:
            engine: The database.
            store: The object store.
            transport: Another way to send the HTTP requests, for tests.
            token: The login for the repositories behind a gate.
        """
        self._engine = engine
        self._store = store
        self._transport = transport
        self._token = token
        self._repos: dict[str, str] = {}
        self._read_at: datetime | None = None
        self._pass_due = False
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        """Start the thread."""
        self._thread = threading.Thread(target=self._run, name="tokenizer-job", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Stop the thread. The end of the server stops a download that still runs."""
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)

    def _run(self) -> None:
        """Run until :meth:`stop`."""
        self.tick()
        while not self._stop_event.wait(_TICK_SECONDS):
            self.tick()

    def tick(self) -> None:
        """Do what is due. A step that fails does not stop the others."""
        self._step(lambda: flush_notes(self._engine))
        # Before the long pass, so a server that starts has its files soon.
        self._step(lambda: refresh(self._engine, self._store))
        self._step(self._lead)

    def _step(self, step: Callable[[], None]) -> None:
        """Run one step.

        Args:
            step: The step.
        """
        try:
            step()
        except Exception:
            logger.warning("A step of the tokenizer job failed", exc_info=True)

    def _lead(self) -> None:
        """Read the list of models once a day, and run the pass when no other server runs it."""
        now = datetime.now(UTC)
        client = httpx.Client(transport=self._transport, timeout=_REQUEST_SECONDS, headers={"User-Agent": _CLIENT_NAME})
        with client:
            if self._read_at is None or now - self._read_at >= _PASS_EVERY:
                names, self._repos = read_catalog(client)
                set_catalog(names)
                self._read_at, self._pass_due = now, True
            if not self._pass_due:
                return
            with advisory_lock(self._engine, TOKENIZER_JOB_LOCK_KEY) as leads:
                if not leads:
                    return
                self._pass_due = not run_pass(self._engine, self._store, client, self._repos, now, self._token)
                refresh(self._engine, self._store)
                warn(self._engine, now)


def start_tokenizer_job(engine: Engine | None) -> TokenizerJob | None:
    """Start the job of this server.

    Args:
        engine: The database.

    Returns:
        The job, or ``None`` when the server has nowhere to keep the files.
    """
    store = pack_store()
    if engine is None or store is None:
        logger.info("No object store: new open models get no tokenizer of their own")
        return None
    secret = settings.hugging_face_token
    job = TokenizerJob(engine, store, token=secret.get_secret_value().strip() if secret else None)
    job.start()
    return job
