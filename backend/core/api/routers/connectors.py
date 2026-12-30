"""Connector endpoints: link outside data accounts and import from them.

The Hugging Face connector lets a user browse and import Hub datasets with
their own account. Linking works two ways: the OAuth flow when the deployment
has registered an OAuth app, or a pasted access token as the fallback. Either
way the credential lands encrypted in :class:`core.connectors.vault.ConnectorVault`
and only ever leaves the server inside requests to Hugging Face.

The other providers share one generic set of routes keyed by provider slug:
save credentials, browse, preview, import, plus OAuth start/callback for the
ones in :data:`core.connectors.registry.OAUTH_PROVIDERS`.

On the Mac (``local_mode``) a provider with a credential in the Mac's own
vault runs in process, as on hosted. A provider without one runs the dataset
tools of the account's hosted connection through the hosted MCP proxy with
the desktop token (SKY-1240). Hugging Face with neither reads public data
anonymously.

Imports reuse the library's gated save, so the per-file cap, dedupe and the
storage quota apply exactly as they do to an upload.
"""

from __future__ import annotations

import json
import secrets
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated, Any, Literal, TypeVar
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from ...billing.mcp_broker import McpEndpointAuthError, McpToolRefusalError, McpToolsBroker
from ...billing.mcp_oauth_client import STATUS_PENDING, McpOAuthError
from ...billing.model_gateway import _approval_mark, _auth_failure_reason, _desktop_token
from ...config import settings
from ...connectors import github, github_repo, registry, repo_hosts
from ...connectors import huggingface as hf
from ...connectors import oauth as generic_oauth
from ...connectors.credentials import connector_secret, refuse_mac_repo_host
from ...connectors.dataset_mcp import (
    BROWSE_TOOL,
    HUB_DATASET_FIELDS,
    PREVIEW_TOOL,
    READ_MAX_CHARS,
    READ_TOOL,
    TOO_LARGE_KEY,
    WHOLE_READ_HEADER,
    WHOLE_READ_VALUE,
    dataset_provider,
    is_linked,
    link_connection,
    unlink_connection,
)
from ...connectors.github_create_repo import CreatedRepository, RepoCreateError, create_repository_with_files
from ...connectors.github_repo import RepoFetchError
from ...connectors.pruning import browse_importable
from ...connectors.transport import SecondaryLimitError, label
from ...connectors.vault import ConnectorSecret, ConnectorVault
from ...local import git_access, hosted_link
from ...local.folder_tree import FolderTreeError, folder_entries, is_private_name
from ...local.picked_folders import is_picked, picked_root
from ...service_gateway.agents.repo_browser import folder_root, read_folder_bytes
from ...storage.dataset_library import DatasetLibraryStore, PostgresDatasetBlobStore
from ..auth import AuthenticatedUser, get_authenticated_user
from ..dataset_access import ShareRole
from ..errors import DomainError
from .dataset_library import SaveDatasetResponse, _summary, save_rows_gated
from .mcp_connections import end_sign_in

SEARCH_LIMIT_MAX = 100
GITHUB_FILE_MAX_BYTES = 1024 * 1024
# A content search reads the disk on each query, so it stops at a count and at a time.
FOLDER_SEARCH_MATCHES = 200
FOLDER_SEARCH_SECONDS = 5.0
FOLDER_SEARCH_TEXT_MAX = 300
# A download or a file copy from a chat. FILE_BYTES_MAX in file-source.ts and COPY_FILE_MAX_BYTES in copy-file.ts match it.
RAW_FILE_MAX_BYTES = 25 * 1024 * 1024
# GitHub's own rule for a repository name: letters, digits, ``.``, ``-`` and ``_``, at most 100.
# GitHub itself refuses ``.`` and ``..``; the route maps that refusal to 422.
GITHUB_REPO_NAME_PATTERN = r"^[A-Za-z0-9._-]{1,100}$"
GITHUB_OBJECTIVE_MAX_CHARS = 20000
GITHUB_SCORER_MAX_CHARS = 200_000
GITHUB_CASES_MAX_ITEMS = 10_000
# The cases file goes into one git commit from memory; this keeps the push small.
GITHUB_CASES_MAX_BYTES = 5 * 1024 * 1024
# GitLab paths may hold subgroups, so they can be longer than GitHub's ``owner/name``.
REPO_PATH_MAX = 1024
# macOS PATH_MAX; a local folder path is never longer.
LOCAL_FOLDER_PATH_MAX = 1024
# The hosted MCP proxy answers these refusals when the connection must sign in again.
HOSTED_AUTH_REASONS = frozenset({"reauthentication_required", "missing_link", "oauth_upgrade_required"})
# One hosted tool call reads a whole item from the provider, so a call may take long.
HOSTED_TOOL_SECONDS = 120.0
# A hosted server without whole reads reads the whole item again for each page,
# so a paged import has a total time limit.
HOSTED_IMPORT_SECONDS = 300.0
# A page has at least one row unless the provider misbehaves; this stops a loop that makes no progress.
HOSTED_IMPORT_MAX_PAGES = 1000
# Each hosted browse page lists the whole level again: 20 pages are 2000 entries.
HOSTED_BROWSE_MAX_PAGES = 20
# The Mac runs in process when hosted has no link or no connection for the provider.
_IN_PROCESS_CODES = frozenset({"hosted_link.not_linked", "hosted_link.not_configured", "connectors.not_connected"})
# Limits of the paged hosted import that a public Hugging Face split can avoid in process.
_HOSTED_IMPORT_LIMIT_CODES = frozenset(
    {
        "connectors.import_too_many_rows",
        "connectors.import_too_slow",
        "connectors.import_changed",
        "connectors.row_too_wide",
        "connectors.import_too_large",
    }
)
# Hosted refusals that a public Hub read avoids: it runs anonymously in process.
_HUB_ANONYMOUS_CODES = frozenset(
    {"connectors.tool_not_auto", "mcp_connection.disabled", "desktop.scope_missing", "connectors.provider_error"}
)
# The record connectors read at most ``connector_import_max_rows`` rows
# (``records.row_cap``); a file provider has only the byte cap.
RECORD_PROVIDERS = frozenset({"langfuse", "notion"})
OtherRepoHost = Literal["gitlab"]
HubAnswer = TypeVar("HubAnswer")


class ConnectorStatus(BaseModel):
    """One provider's link state for the caller, never carrying the secret."""

    provider: str
    connected: bool
    status: str | None = None
    account_label: str | None = None
    auth_method: str | None = None
    oauth_available: bool
    connected_at: str | None = None


class ConnectorListResponse(BaseModel):
    """Envelope for ``GET /connectors``."""

    connectors: list[ConnectorStatus]


class SaveTokenRequest(BaseModel):
    """Body for the pasted-token fallback."""

    token: str = Field(min_length=1, max_length=512)


class OAuthStartResponse(BaseModel):
    """Where to send the browser to start the OAuth flow."""

    authorize_url: str


# Optional body for the start step. An unknown field, such as a return URL, is
# refused: the server alone decides where a sign-in returns.
class OAuthStartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    client: Literal["ios", "ios-staging"] | None = Field(
        default=None, description="The phone app that the sign-in returns to. Leave it out for the web app."
    )


# Body for the signed-in finish step. The state is the encrypted payload from
# the start step; Fernet tokens are several hundred characters long.
class OAuthFinishRequest(BaseModel):
    state: str = Field(min_length=1, max_length=4096)
    code: str = Field(min_length=1, max_length=2048)


class HubDataset(BaseModel):
    """One Hub search hit."""

    id: str
    author: str | None = None
    downloads: int = 0
    likes: int = 0
    private: bool = False
    gated: bool = False
    last_modified: str | None = None


class HubSearchResponse(BaseModel):
    """Envelope for the Hub dataset search."""

    datasets: list[HubDataset]


class HubSplit(BaseModel):
    """One ``(config, split)`` of a Hub dataset with its known size."""

    config: str
    split: str
    num_rows: int | None = None
    num_bytes: int | None = None


class HubSplitsResponse(BaseModel):
    """Envelope for the split listing."""

    splits: list[HubSplit]


class HubColumn(BaseModel):
    """A column of a split as the dataset viewer describes it."""

    name: str
    type: str


class HubPreviewResponse(BaseModel):
    """The first rows of a split."""

    columns: list[HubColumn]
    rows: list[dict[str, Any]]
    num_rows_total: int | None = None


class ImportRequest(BaseModel):
    """Body for importing one split into the caller's library."""

    repo_id: str = Field(min_length=1, max_length=255)
    config: str = Field(min_length=1, max_length=255)
    split: str = Field(min_length=1, max_length=255)
    name: str | None = Field(default=None, max_length=255)


class CredentialsRequest(BaseModel):
    """Body for linking a keys-based provider (or a pasted token)."""

    fields: dict[str, str] = Field(default_factory=dict)


class BrowseEntry(BaseModel):
    """One folder or file in a provider's listing."""

    ref: str
    name: str
    kind: str
    size: int | None = None
    modified: str | None = None


class BrowseResponse(BaseModel):
    """Envelope for ``GET /connectors/{provider}/browse``."""

    entries: list[BrowseEntry]
    location_url: str | None = Field(
        default=None, description="Where this location opens on the provider's own site, when it has one."
    )
    truncated: bool = Field(
        default=False, description="Whether the location has more entries than the listing shows; search narrows it."
    )


class RefImportRequest(BaseModel):
    """Body for importing one browsed file into the caller's library."""

    ref: str = Field(min_length=1, max_length=2048)
    name: str | None = Field(default=None, max_length=255)


class GithubRepository(BaseModel):
    """One repository the GitHub picker offers."""

    full_name: str
    private: bool = False
    description: str | None = None
    language: str | None = None
    default_branch: str | None = None
    pushed_at: str | None = None


class GithubRepositoriesResponse(BaseModel):
    """Envelope for ``GET /connectors/github/repos``."""

    repositories: list[GithubRepository]


class GithubBranchesResponse(BaseModel):
    """A repository's branch names and its default branch."""

    default_branch: str | None = None
    branches: list[str]


class RepoCommit(BaseModel):
    """One recent commit of a repository branch."""

    sha: str
    title: str = ""
    date: str | None = None


class RepoCommitsResponse(BaseModel):
    """A branch's newest commits, newest first."""

    commits: list[RepoCommit]


class GithubTreeEntry(BaseModel):
    """One file or folder of a repository tree."""

    path: str
    type: Literal["file", "dir"]


class GithubTreeResponse(BaseModel):
    """Every file and folder of a repository at one branch."""

    entries: list[GithubTreeEntry]
    truncated: bool = Field(default=False, description="GitHub listed only part of a very large tree.")


class FolderMatch(BaseModel):
    path: str
    line: int
    text: str


class FolderSearchResponse(BaseModel):
    matches: list[FolderMatch]
    truncated: bool = Field(default=False, description="The search stopped early, so more matches can exist.")


class GithubFileResponse(BaseModel):
    """One repository file's text, or why it has none."""

    path: str
    text: str | None = Field(
        default=None, description="The file as UTF-8 text; empty for a binary, oversized or missing file."
    )
    binary: bool = Field(default=False, description="The content holds a NUL byte or is not valid UTF-8.")
    too_large: bool = Field(default=False, description="The file is over the 1 MiB read cap.")
    missing: bool = Field(default=False, description="No regular file exists at this path and ref.")


# Body for ``POST /connectors/github/repos``: a new repository seeded with the task, scorer and cases.
class GithubCreateRepositoryRequest(BaseModel):
    name: str = Field(pattern=GITHUB_REPO_NAME_PATTERN)
    private: bool = True
    description: str | None = Field(default=None, max_length=350)
    objective: str = Field(min_length=1, max_length=GITHUB_OBJECTIVE_MAX_CHARS)
    scorer_code: str | None = Field(default=None, max_length=GITHUB_SCORER_MAX_CHARS)
    cases: list[dict[str, Any]] | None = Field(default=None, max_length=GITHUB_CASES_MAX_ITEMS)


# The new repository and the commit that seeds it.
class GithubCreatedRepository(BaseModel):
    full_name: str
    default_branch: str
    commit: str


def _raw_file(provider: str, path: str, content: bytes | None, too_large: bool) -> Response:
    """Answer one file's bytes as a plain download that no browser can run.

    Args:
        provider: Where the file came from, for the error message.
        path: The file path; its last part names the download.
        content: The file's bytes, or ``None`` when they were not read.
        too_large: Whether the file is over ``RAW_FILE_MAX_BYTES``.

    Returns:
        The bytes, always as ``application/octet-stream``.

    Raises:
        DomainError: 413 for a file over the limit; 404 for a missing one.
    """
    if too_large:
        raise DomainError(
            "connectors.import_too_large", status=413, max_mb=round(RAW_FILE_MAX_BYTES / (1024 * 1024), 1)
        )
    if content is None:
        raise DomainError("connectors.not_found", status=404, provider=label(provider))
    return Response(
        content=content,
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(path.rsplit('/', 1)[-1], safe='')}",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; sandbox",
            "Cache-Control": "private, no-store",
        },
    )


def local_folder(path: str) -> Path:
    """Check that a local folder may be read, and resolve it, with the setup agent's rules (SKY-995).

    Args:
        path: The folder's absolute path.

    Returns:
        The resolved folder.

    Raises:
        DomainError: 404 ``local.not_available`` outside desktop local mode;
            400 ``connectors.invalid_ref`` for a relative, linked or missing folder;
            400 ``local.folder_not_picked`` for one the user did not pick in the app (SKY-1007).
    """
    if not settings.local_mode:
        raise DomainError("local.not_available", status=404)
    try:
        root = folder_root(path)
    except FolderTreeError:
        raise DomainError("connectors.invalid_ref", status=400) from None
    if not is_picked(root, settings.local_state_dir):
        raise DomainError("local.folder_not_picked", status=400)
    return root


def _readable_folder(path: str) -> Path:
    """Resolve a local folder whose files a page may read, as :func:`local_folder`.

    The caller names the folder, so ``<picked>/.git`` as the folder would hide
    that part from the file checks. The parts below the picked folder count too.
    A folder that only a ``.gitignore`` above it leaves out stays readable: the
    user can work in a build folder.

    Args:
        path: The folder's absolute path.

    Returns:
        The resolved folder.

    Raises:
        DomainError: As :func:`local_folder`; 400 ``connectors.invalid_ref`` for a
            folder with a private part (:func:`is_private_name`) below the picked one.
    """
    base = local_folder(path)
    root = picked_root(base, settings.local_state_dir)
    if root is None or any(is_private_name(part) for part in base.relative_to(root).parts):
        raise DomainError("connectors.invalid_ref", status=400)
    return base


def _serving_connection(engine: Any, username: str, provider: str) -> dict[str, Any]:
    """Find the hosted connection that serves a provider's dataset tools to this Mac.

    Args:
        engine: The local database engine.
        username: The local user.
        provider: The connector provider slug.

    Returns:
        The hosted connection item, a dataset connection before a remote one.

    Raises:
        DomainError: 409 ``connectors.not_connected`` when no hosted connection
            serves the provider, plus the errors of :func:`hosted_link.mcp_connections`.
    """
    rows = [
        row
        for row in hosted_link.mcp_connections(engine, username)
        if row.get("status") != STATUS_PENDING
        and dataset_provider(
            str(row.get("kind") or ""), row.get("preset") if isinstance(row.get("preset"), str) else None
        )
        == provider
        and isinstance(row.get("id"), str)
    ]
    if not rows:
        raise DomainError("connectors.not_connected", status=409, provider=label(provider))
    return min(rows, key=lambda row: row.get("kind") != "dataset")


def hosted_connection(engine: Any, username: str, provider: str) -> dict[str, Any] | None:
    """Pick the hosted connection that serves a provider's dataset tools to this Mac.

    A credential in the Mac's own vault (a pasted key or a local database)
    wins, so that provider runs in process as before.

    Args:
        engine: The local database engine.
        username: The local user.
        provider: The connector provider slug.

    Returns:
        The hosted connection item, or ``None`` to run in process: outside
        ``local_mode``, with a local credential, without a hosted link or
        connection, and for Hugging Face when the hosted listing fails, since
        the Hub answers public reads without a token.

    Raises:
        DomainError: The other errors of :func:`hosted_link.mcp_connections`.
    """
    if not settings.local_mode or is_linked(engine, username, provider):
        return None
    try:
        return _serving_connection(engine, username, provider)
    except DomainError as error:
        if provider == hf.PROVIDER or error.code in _IN_PROCESS_CODES:
            return None
        raise


def hosted_dataset_tool(
    engine: Any,
    username: str,
    connection: dict[str, Any],
    provider: str,
    name: str,
    arguments: dict[str, Any],
    *,
    whole: bool = False,
) -> dict[str, Any]:
    """Run one dataset tool of the account's hosted connection through the hosted MCP proxy.

    The Mac sends the call with its desktop token, and hosted runs the tool
    with the credential that it stores (SKY-1240).

    Args:
        engine: The local database engine.
        username: The local user.
        connection: The hosted connection from :func:`hosted_connection`.
        provider: The connector provider slug.
        name: The dataset tool name.
        arguments: The tool arguments.
        whole: Send the import header, so hosted may answer ``"all": true``
            with every row. Only the import sets it.

    Returns:
        The tool's JSON payload.

    Raises:
        DomainError: The tool's own typed failure, or a link, sign-in or
            approval failure; 502 ``connectors.provider_error`` for an answer
            that is not a JSON object.
    """
    broker = McpToolsBroker(
        hosted_link.mcp_proxy_url(connection["id"]),
        check_admission=lambda: None,
        token_source=lambda: _desktop_token(engine, username),
        allow_private=settings.discover_allow_private,
        deadline_seconds=HOSTED_TOOL_SECONDS,
        headers={WHOLE_READ_HEADER: WHOLE_READ_VALUE} if whole else None,
    )
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}}
    try:
        answer = broker.dispatch(body)
    except McpToolRefusalError as error:
        if error.reason in HOSTED_AUTH_REASONS:
            raise DomainError("connectors.expired", status=409, provider=label(provider)) from error
        if error.reason == "disabled":
            raise DomainError("mcp_connection.disabled", status=409, name=str(connection.get("name") or "")) from error
        raise DomainError("connectors.tool_not_auto", status=409, provider=label(provider)) from error
    except McpEndpointAuthError as error:
        if error.insufficient_scope:
            raise DomainError("desktop.scope_missing", status=403, scope="connectors") from error
        # The proxy refused the desktop token itself, so the Mac's link is gone.
        raise DomainError("hosted_link.revoked", status=409) from error
    except McpOAuthError as error:
        raise DomainError(error.code, status=error.status, params=error.params) from error
    except ValueError as error:
        if broker._tool_names is not None and name not in broker._tool_names:
            # A remote connection serves the dataset tools only while hosted holds the provider link.
            raise DomainError("connectors.not_connected", status=409, provider=label(provider)) from error
        raise DomainError("hosted_link.unreachable", status=503) from error
    # The proxy answers a sign-in failure and an approval refusal as tool results (SKY-1253).
    if _auth_failure_reason(answer.body) is not None:
        raise DomainError("connectors.expired", status=409, provider=label(provider))
    if _approval_mark(answer.body) is not None:
        raise DomainError("connectors.tool_not_auto", status=409, provider=label(provider))
    try:
        result = json.loads(answer.body)["result"]
        payload = json.loads(result["content"][0]["text"])
        if not isinstance(payload, dict):
            raise TypeError(type(payload).__name__)
    except (ValueError, LookupError, TypeError) as error:
        raise DomainError("connectors.provider_error", status=502, provider=label(provider), status_code=502) from error
    if result.get("isError"):
        code, status, params = payload.get("code"), payload.get("status"), payload.get("params")
        if not isinstance(code, str) or not isinstance(status, int) or not isinstance(params, dict):
            raise DomainError("connectors.provider_error", status=502, provider=label(provider), status_code=502)
        raise DomainError(code, status=status, params=params)
    return payload


def hosted_browse(
    engine: Any, username: str, connection: dict[str, Any], provider: str, arguments: dict[str, Any]
) -> tuple[list[dict[str, Any]], bool, str | None]:
    """List one level through the hosted browse tool, page by page.

    Args:
        engine: The local database engine.
        username: The local user.
        connection: The hosted connection from :func:`hosted_connection`.
        provider: The connector provider slug.
        arguments: The browse arguments without ``offset``.

    Returns:
        The entries; whether the level has more entries than
        :data:`HOSTED_BROWSE_MAX_PAGES` pages, or than a Hub search returns;
        and the provider's web link to the level, or ``None``.

    Raises:
        DomainError: The errors of :func:`hosted_dataset_tool`.
    """
    rows: list[dict[str, Any]] = []
    offset = 0
    location_url: str | None = None
    for _ in range(HOSTED_BROWSE_MAX_PAGES):
        page = hosted_dataset_tool(engine, username, connection, provider, BROWSE_TOOL, {**arguments, "offset": offset})
        if offset == 0 and isinstance(page.get("location_url"), str):
            location_url = page["location_url"]
        rows.extend(page.get("rows") or [])
        next_offset = page.get("next_offset")
        if not isinstance(next_offset, int) or next_offset <= offset:
            return rows, page.get("truncated") is True, location_url
        offset = next_offset
    return rows, True, location_url


def hosted_dataset_rows(
    engine: Any, username: str, connection: dict[str, Any], provider: str, ref: str
) -> tuple[list[dict[str, Any]], dict[str, Any], str | None]:
    """Read every row of one item through the hosted read tool.

    The first call asks for all the rows (``"all": true``), so hosted reads
    the provider once. A hosted server without whole reads answers one page,
    and the import then reads the next pages. The import keeps the library's
    limits: at most ``dataset_max_file_bytes`` of row JSON and, for a record
    connector, at most ``connector_import_max_rows`` rows, refused early from
    the reported total. The pages must report the same total and row hash, so
    the rows cannot change or move between pages, as an SQL table without an
    order can.

    Args:
        engine: The local database engine.
        username: The local user.
        connection: The hosted connection from :func:`hosted_connection`.
        provider: The connector provider slug.
        ref: The item ref.

    Returns:
        ``(rows, column_schema, default_name)``.

    Raises:
        DomainError: The errors of :func:`hosted_dataset_tool`; 413
            ``import_too_many_rows``, ``import_too_large`` or ``row_too_wide``;
            409 ``import_changed``; 504 ``import_too_slow``; 502 ``provider_error``
            for a read that makes no progress.
    """
    max_bytes = settings.dataset_max_file_bytes
    max_rows = settings.connector_import_max_rows if provider in RECORD_PROVIDERS else None
    deadline = time.monotonic() + HOSTED_IMPORT_SECONDS
    rows: list[dict[str, Any]] = []
    size = 0
    offset = 0
    first: dict[str, Any] | None = None
    page: dict[str, Any] = {}
    for _ in range(HOSTED_IMPORT_MAX_PAGES):
        if time.monotonic() > deadline:
            raise DomainError(
                "connectors.import_too_slow",
                status=504,
                provider=label(provider),
                max_seconds=int(HOSTED_IMPORT_SECONDS),
            )
        arguments: dict[str, Any] = {"ref": ref, "offset": offset}
        if first is None:
            arguments["all"] = True
        page = hosted_dataset_tool(engine, username, connection, provider, READ_TOOL, arguments, whole=first is None)
        total = page.get("num_rows_total")
        if first is None:
            first = page
            if max_rows is not None and isinstance(total, int) and total > max_rows:
                raise DomainError("connectors.import_too_many_rows", status=413, max_rows=max_rows)
        elif not isinstance(first.get("rows_digest"), str) or (total, page.get("rows_digest")) != (
            first.get("num_rows_total"),
            first.get("rows_digest"),
        ):
            raise DomainError("connectors.import_changed", status=409, provider=label(provider))
        page_rows = page.get("rows") or []
        if any(isinstance(row, dict) and row.get(TOO_LARGE_KEY) is True for row in page_rows):
            # The tool sends a placeholder for such a row; an import must not save it as data.
            raise DomainError("connectors.row_too_wide", status=413, provider=label(provider), max_chars=READ_MAX_CHARS)
        # Hosted's whole read measures the same UTF-8 bytes of unescaped JSON.
        size += len(json.dumps(page_rows, default=str, ensure_ascii=False).encode())
        if size > max_bytes:
            raise DomainError("connectors.import_too_large", status=413, max_mb=round(max_bytes / (1024 * 1024), 1))
        rows.extend(page_rows)
        if max_rows is not None and len(rows) > max_rows:
            raise DomainError("connectors.import_too_many_rows", status=413, max_rows=max_rows)
        next_offset = page.get("next_offset")
        if not isinstance(next_offset, int) or next_offset <= offset:
            column_schema = page.get("column_schema")
            name = page.get("name")
            return (
                rows,
                column_schema if isinstance(column_schema, dict) else {},
                name if isinstance(name, str) else None,
            )
        offset = next_offset
    raise DomainError("connectors.provider_error", status=502, provider=label(provider), status_code=502)


def _preview_response(payload: dict[str, Any]) -> HubPreviewResponse:
    """Build the preview response from a hosted preview tool payload.

    Args:
        payload: The tool payload.

    Returns:
        The columns, the first rows and the total row count when known.
    """
    return HubPreviewResponse(
        columns=payload["columns"], rows=payload["rows"], num_rows_total=payload.get("num_rows_total")
    )


def create_connectors_router(*, job_store) -> APIRouter:
    """Build the connectors router.

    Args:
        job_store: Storage backend whose ``engine`` carries ``user_connectors``
            and the dataset library tables.

    Returns:
        A configured :class:`APIRouter` under ``/connectors``.
    """
    vault = ConnectorVault(job_store.engine)
    library = DatasetLibraryStore(job_store.engine, PostgresDatasetBlobStore(job_store.engine))
    router = APIRouter()

    def _status(user: AuthenticatedUser) -> ConnectorListResponse:
        """Describe every provider's link state for the caller.

        Args:
            user: The caller.

        Returns:
            The list envelope; one entry per supported provider, or only
            GitHub for a phone.
        """
        views = vault.views(user.username)
        entries: list[ConnectorStatus] = []
        for provider, available in [(hf.PROVIDER, hf.oauth_available())] + [
            (name, registry.oauth_available(name)) for name in registry.PROVIDERS
        ]:
            if user.phone and provider != github.PROVIDER:
                continue
            # The Mac never uses an old repository host token, so it does not show it as linked.
            view = None if settings.local_mode and provider in repo_hosts.HOSTS else views.get(provider)
            entries.append(
                ConnectorStatus(
                    provider=provider,
                    connected=view is not None,
                    status=view.status if view else None,
                    account_label=view.account_label if view else None,
                    auth_method=view.auth_method if view else None,
                    oauth_available=available,
                    connected_at=view.connected_at.isoformat() if view else None,
                )
            )
        return ConnectorListResponse(connectors=entries)

    def _modes_to_keep(username: str, provider: str) -> dict[str, str] | None:
        """Tell the dataset connection whether a credential save is a new link.

        Call it before the save. A new credential for a linked provider must
        not turn a dataset tool that the user set to ``prompt`` back to ``auto``.

        Args:
            username: The caller.
            provider: The provider slug.

        Returns:
            ``None`` for a new link, or ``{}`` to keep the current modes.
        """
        return {} if is_linked(vault.engine, username, provider) else None

    def _redirect_uri(request: Request) -> str:
        """Resolve the OAuth callback URL for this deployment.

        Args:
            request: The incoming request, used when no explicit URI is set.

        Returns:
            The absolute callback URL registered on the OAuth app.
        """
        return settings.hf_oauth_redirect_uri or str(request.url_for("huggingface_oauth_callback"))

    def _settings_redirect(error: str | None = None) -> RedirectResponse:
        """Send the browser back to the Connectors tab, optionally with an error.

        Args:
            error: Domain error code to surface, if the link failed.

        Returns:
            A 303 redirect into the frontend.
        """
        params = {"settings": "connectors"}
        if error:
            params["connector_error"] = error
        return RedirectResponse(f"{settings.app_public_url.rstrip('/')}/?{urlencode(params)}", status_code=303)

    def _finish_redirect(provider: str, state: str, code: str) -> RedirectResponse:
        """Pass the state and code to the web app, which finishes the sign-in.

        Args:
            provider: Provider slug the sign-in is for.
            state: The encrypted state minted at start.
            code: Authorization code from the provider.

        Returns:
            A 303 redirect to the Connectors tab with the values in the URL
            fragment, which the browser does not send to any server or put in
            a ``Referer`` header.
        """
        fragment = urlencode({"oauth_flow": f"connector:{provider}", "oauth_state": state, "oauth_code": code})
        return RedirectResponse(
            f"{settings.app_public_url.rstrip('/')}/?{urlencode({'settings': 'connectors'})}#{fragment}",
            status_code=303,
        )

    @router.get("/connectors", response_model=ConnectorListResponse, summary="List the caller's linked accounts")
    def list_connectors(
        user: Annotated[AuthenticatedUser, Depends(get_authenticated_user)],
    ) -> ConnectorListResponse:
        """Return every supported provider with the caller's link state.

        Args:
            user: Authenticated caller.

        Returns:
            The connector list.
        """
        return _status(user)

    @router.put(
        "/connectors/huggingface/token",
        response_model=ConnectorListResponse,
        summary="Link Hugging Face with a pasted access token",
    )
    def save_huggingface_token(
        body: SaveTokenRequest,
        user: Annotated[AuthenticatedUser, Depends(get_authenticated_user)],
    ) -> ConnectorListResponse:
        """Verify a personal access token against Hugging Face and store it.

        Args:
            body: The token.
            user: Authenticated caller.

        Returns:
            The updated connector list.

        Raises:
            DomainError: 400 when Hugging Face rejects the token; 503 when the
                vault is not configured.
        """
        token = body.token.strip()
        account = hf.verify_token(token)
        known = _modes_to_keep(user.username, hf.PROVIDER)
        vault.save(user.username, hf.PROVIDER, access_token=token, auth_method="token", account_label=account)
        link_connection(vault.engine, user.username, hf.PROVIDER, approvals=known)
        return _status(user)

    @router.delete(
        "/connectors/huggingface",
        response_model=ConnectorListResponse,
        summary="Unlink Hugging Face",
    )
    def remove_huggingface(
        user: Annotated[AuthenticatedUser, Depends(get_authenticated_user)],
    ) -> ConnectorListResponse:
        """Forget the caller's Hugging Face credentials; a no-op when unlinked.

        Args:
            user: Authenticated caller.

        Returns:
            The updated connector list.
        """
        vault.remove(user.username, hf.PROVIDER)
        unlink_connection(vault.engine, user.username, hf.PROVIDER)
        return _status(user)

    @router.post(
        "/connectors/huggingface/oauth/start",
        response_model=OAuthStartResponse,
        summary="Begin the Hugging Face OAuth flow",
    )
    def start_huggingface_oauth(
        request: Request,
        user: Annotated[AuthenticatedUser, Depends(get_authenticated_user)],
    ) -> OAuthStartResponse:
        """Mint the authorization URL the browser should visit.

        Args:
            request: Incoming request, for deriving the callback URL.
            user: Authenticated caller.

        Returns:
            The authorize URL.

        Raises:
            DomainError: 503 when the OAuth app or the vault is not configured.
        """
        return OAuthStartResponse(authorize_url=hf.build_authorize_url(user.username, _redirect_uri(request)))

    @router.get(
        "/connectors/huggingface/oauth/callback",
        name="huggingface_oauth_callback",
        include_in_schema=False,
    )
    def huggingface_oauth_callback(
        request: Request,
        code: str | None = None,
        state: str | None = None,
        error: str | None = None,
    ) -> RedirectResponse:
        """Pass the state and code to the web app, which finishes the sign-in.

        This route has no session, because auth is a bearer header. So it
        trades no code itself: the signed-in finish route checks that the
        caller started the sign-in, which blocks an account-link hijack.

        Args:
            request: Incoming request.
            code: Authorization code from Hugging Face.
            state: The encrypted state minted at start.
            error: Hugging Face's error code when the user declined.

        Returns:
            A redirect with an error code, or with the state and code in the
            fragment. An MCP connection sign-in (SKY-1240) ends like the MCP
            callback, with a one-time handle.
        """
        client = generic_oauth.connection_client(state) if state else None
        if client is not None:
            return end_sign_in(client, code=code, state=state, iss=None, error=error)
        if error or not code or not state:
            return _settings_redirect("connectors.hf_oauth_failed")
        return _finish_redirect(hf.PROVIDER, state, code)

    @router.post(
        "/connectors/huggingface/oauth/finish",
        response_model=ConnectorListResponse,
        summary="Finish the Hugging Face OAuth flow",
    )
    def finish_huggingface_oauth(
        body: OAuthFinishRequest,
        user: Annotated[AuthenticatedUser, Depends(get_authenticated_user)],
    ) -> ConnectorListResponse:
        """Trade the code for tokens when the caller started this sign-in.

        Args:
            body: The state and code from the callback.
            user: Authenticated caller.

        Returns:
            The updated connector list.

        Raises:
            DomainError: 400 for a forged or expired state, or a refused code;
                403 when another user started the sign-in; 503 when the OAuth
                app or the vault is not configured.
        """
        payload = hf.parse_state(body.state)
        # An MCP connection sign-in ends only with its one-time handle.
        if "m" in payload:
            raise DomainError("connectors.hf_oauth_state_invalid", status=400)
        if payload["u"] != user.username:
            raise DomainError("connectors.hf_oauth_state_invalid", status=403)
        tokens = hf.exchange_code(body.code, payload["v"], payload["r"])
        label = hf.fetch_userinfo(tokens.access_token)
        known = _modes_to_keep(user.username, hf.PROVIDER)
        vault.save(
            user.username,
            hf.PROVIDER,
            access_token=tokens.access_token,
            auth_method="oauth",
            account_label=label,
            refresh_token=tokens.refresh_token,
            expires_at=tokens.expires_at,
            scopes=tokens.scope,
        )
        link_connection(vault.engine, user.username, hf.PROVIDER, approvals=known)
        return _status(user)

    def _hub_read(
        username: str,
        tool: str,
        arguments: dict[str, Any],
        hosted: Callable[[dict[str, Any]], HubAnswer],
        local: Callable[[str | None], HubAnswer],
    ) -> HubAnswer:
        """Run one Hugging Face read on the hosted connection, or in process when the Mac should.

        Args:
            username: The caller.
            tool: The dataset tool name.
            arguments: The tool arguments.
            hosted: Builds the answer from the hosted tool's payload.
            local: Reads in process with the given Hub token, or anonymously with ``None``.

        Returns:
            The answer. The read runs in process with a token on the Mac,
            outside ``local_mode``, or when hosted cannot serve the Hub. When
            hosted refuses the call, an anonymous read with no stored
            credential still answers public data.

        Raises:
            DomainError: The other errors of :func:`hosted_dataset_tool`, and a
                refusal of hosted when the anonymous read fails too, as for a
                private dataset.
        """
        connection = hosted_connection(job_store.engine, username, hf.PROVIDER)
        if connection is None:
            return local(hf.current_token(vault, username))
        try:
            payload = hosted_dataset_tool(job_store.engine, username, connection, hf.PROVIDER, tool, arguments)
        except DomainError as error:
            if error.code in _IN_PROCESS_CODES or error.code.startswith("hosted_link."):
                return local(hf.current_token(vault, username))
            if error.code not in _HUB_ANONYMOUS_CODES:
                raise
            try:
                return local(None)
            except DomainError:
                raise error from None
        return hosted(payload)

    def _import_hf(username: str, body: ImportRequest) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """Read every row of one Hub split, on the hosted connection or in process.

        Args:
            username: The caller.
            body: Which split to import.

        Returns:
            ``(rows, column_schema)``.

        Raises:
            DomainError: The errors of :func:`hosted_dataset_rows` that an
                anonymous read cannot avoid, or of :func:`hf.import_split`.
        """
        connection = hosted_connection(job_store.engine, username, hf.PROVIDER)
        if connection is not None:
            ref = f"{body.repo_id}/{body.config}/{body.split}"
            try:
                rows, column_schema, _ = hosted_dataset_rows(job_store.engine, username, connection, hf.PROVIDER, ref)
                return rows, column_schema
            except DomainError as error:
                if error.code in _HOSTED_IMPORT_LIMIT_CODES or error.code in _HUB_ANONYMOUS_CODES:
                    # A public split that hosted refuses or that is over a hosted
                    # import limit still imports anonymously, as before.
                    try:
                        return hf.import_split(None, body.repo_id, body.config, body.split)
                    except DomainError:
                        raise error from None
                if error.code not in _IN_PROCESS_CODES and not error.code.startswith("hosted_link."):
                    raise
        token = hf.current_token(vault, username)
        return hf.import_split(token, body.repo_id, body.config, body.split)

    @router.get(
        "/connectors/huggingface/datasets",
        response_model=HubSearchResponse,
        summary="Search Hugging Face Hub datasets",
    )
    def search_huggingface_datasets(
        user: Annotated[AuthenticatedUser, Depends(get_authenticated_user)],
        search: str = Query(default="", max_length=200),
        limit: int = Query(default=30, ge=1, le=SEARCH_LIMIT_MAX),
    ) -> HubSearchResponse:
        """Search the Hub as the caller (anonymously when unlinked).

        Args:
            user: Authenticated caller.
            search: Free-text query.
            limit: Maximum hits.

        Returns:
            The matching datasets, most downloaded first.
        """
        return _hub_read(
            user.username,
            BROWSE_TOOL,
            {"query": search, "limit": limit},
            lambda payload: HubSearchResponse(
                datasets=[
                    HubDataset(
                        id=row["ref"], **{key: row[key] for key in HUB_DATASET_FIELDS if row.get(key) is not None}
                    )
                    for row in payload["rows"][:limit]
                ]
            ),
            lambda token: HubSearchResponse(
                datasets=[HubDataset(**d) for d in hf.search_datasets(token, search, limit)]
            ),
        )

    @router.get(
        "/connectors/huggingface/datasets/{repo_id:path}/splits",
        response_model=HubSplitsResponse,
        summary="List a Hub dataset's configs and splits",
    )
    def list_huggingface_splits(
        repo_id: str,
        user: Annotated[AuthenticatedUser, Depends(get_authenticated_user)],
    ) -> HubSplitsResponse:
        """List the importable splits of one dataset.

        Args:
            repo_id: Hub repo id, e.g. ``owner/name``.
            user: Authenticated caller.

        Returns:
            The splits with row and byte counts when known.
        """
        return _hub_read(
            user.username,
            BROWSE_TOOL,
            {"path": repo_id},
            lambda payload: HubSplitsResponse(
                splits=[
                    HubSplit(
                        config=part[1], split=part[2], num_rows=row.get("num_rows"), num_bytes=row.get("num_bytes")
                    )
                    for row in payload["rows"]
                    for part in [row["ref"].rsplit("/", 2)]
                ]
            ),
            lambda token: HubSplitsResponse(splits=[HubSplit(**s) for s in hf.list_splits(token, repo_id)]),
        )

    @router.get(
        "/connectors/huggingface/datasets/{repo_id:path}/preview",
        response_model=HubPreviewResponse,
        summary="Preview the first rows of a split",
    )
    def preview_huggingface_split(
        repo_id: str,
        user: Annotated[AuthenticatedUser, Depends(get_authenticated_user)],
        config: str = Query(min_length=1, max_length=255),
        split: str = Query(min_length=1, max_length=255),
    ) -> HubPreviewResponse:
        """Show a handful of rows before importing.

        Args:
            repo_id: Hub repo id.
            user: Authenticated caller.
            config: Dataset config.
            split: Split name.

        Returns:
            Columns, the first rows and the split's total row count.
        """
        return _hub_read(
            user.username,
            PREVIEW_TOOL,
            {"ref": f"{repo_id}/{config}/{split}"},
            _preview_response,
            lambda token: HubPreviewResponse(**hf.preview_rows(token, repo_id, config, split)),
        )

    @router.post(
        "/connectors/huggingface/import",
        response_model=SaveDatasetResponse,
        summary="Import a Hub split into the caller's library",
    )
    def import_huggingface_split(
        body: ImportRequest,
        user: Annotated[AuthenticatedUser, Depends(get_authenticated_user)],
    ) -> SaveDatasetResponse:
        """Download a split's parquet files and save the rows as a library dataset.

        Args:
            body: Which split to import and what to call it.
            user: Authenticated caller.

        Returns:
            The saved entry and whether an identical one already existed.

        Raises:
            DomainError: 413 when the split exceeds the file cap; 409 over the
                storage quota or when the split cannot be served.
        """
        rows, column_schema = _import_hf(user.username, body)
        name = (body.name or "").strip() or f"{body.repo_id} · {body.split}"
        record, deduped = save_rows_gated(
            job_store,
            library,
            owner=user.username,
            name=name,
            source=hf.PROVIDER,
            rows=rows,
            column_schema=column_schema,
        )
        return SaveDatasetResponse(dataset=_summary(record, ShareRole.owner), deduplicated=deduped)

    def _provider_redirect_uri(request: Request, provider: str) -> str:
        """Resolve a generic provider's OAuth callback URL.

        Args:
            request: The incoming request, used when no explicit URI is set.
            provider: Provider slug.

        Returns:
            The absolute callback URL registered on that provider's OAuth app.
        """
        configured = generic_oauth.registered_redirect_uri(provider)
        return configured or str(request.url_for("connector_oauth_callback", provider=provider))

    def _secret(username: str, provider: str) -> ConnectorSecret:
        """Load the caller's credential for a generic provider; see :func:`connector_secret`."""
        return connector_secret(vault, username, provider)

    def _github_secret(username: str) -> ConnectorSecret:
        """Load the caller's GitHub credential for the repository picker.

        Args:
            username: The caller.

        Returns:
            The credential.

        Raises:
            DomainError: As :func:`connector_secret`, or GitHub's own failure when it did not answer
                the token refresh, because a reconnect does not help then.
        """
        try:
            return _secret(username, github.PROVIDER)
        except DomainError as error:
            if (outage := generic_oauth.refresh_outage(error)) is not None:
                raise outage from error
            raise

    @contextmanager
    def _picker_limits() -> Generator[None]:
        """Report GitHub's secondary rate limit to the picker as a limit, not as a refusal that blocks the repository.

        Raises:
            DomainError: 429 ``connectors.rate_limited`` for that limit; any other failure as it is.
        """
        try:
            yield
        except SecondaryLimitError as error:
            raise DomainError("connectors.rate_limited", status=429, params=error.params) from error

    def _optional_github_token(username: str) -> str | None:
        """Load the caller's GitHub token, or ``None`` to read a public repository anonymously.

        Args:
            username: The caller.

        Returns:
            The bearer token, or ``None`` when GitHub is not linked, and
            always on the Mac, which uses no GitHub token.

        Raises:
            DomainError: 409 ``connectors.expired`` when the link expired, and as :func:`_github_secret`.
        """
        if settings.local_mode:
            return None
        try:
            return _github_secret(username).access_token
        except DomainError as error:
            # An expired link still asks for a reconnect: an anonymous read would hide the user's private repositories.
            if error.code != "connectors.not_connected":
                raise
            return None

    @router.get(
        "/connectors/github/repos",
        response_model=GithubRepositoriesResponse,
        summary="List the caller's GitHub repositories for the repository picker",
        tags=["agent"],
    )
    def list_github_repositories(
        user: Annotated[AuthenticatedUser, Depends(get_authenticated_user)],
        search: str = Query(default="", max_length=200),
    ) -> GithubRepositoriesResponse | JSONResponse:
        """List repositories the linked account can see, most recently pushed first.

        Args:
            user: Authenticated caller.
            search: Optional ``owner/name`` filter; a full ``owner/name`` also
                offers that public repository when the account lacks it.

        Returns:
            The repositories with their visibility, description, language,
            default branch and last push. In the desktop app, the computer's own git lists them.

        Raises:
            HTTPException: 502 in the desktop app when the computer's git or ``gh`` fails.
        """
        if method := git_access.method_for(github.PROVIDER):
            try:
                repos = git_access.list_repositories(method, search)
            except RepoFetchError as error:
                raise HTTPException(status_code=502, detail=str(error)) from error
            # ``private`` is null for a typed repository that git reads, as the ``/local/git-access`` list sends it.
            return JSONResponse({"repositories": repos})
        with _picker_limits():
            repos = github.list_repositories(_github_secret(user.username), search)
        return GithubRepositoriesResponse(repositories=[GithubRepository(**r) for r in repos])

    def _create_seeded(
        create: Callable[[dict[str, str]], CreatedRepository], body: GithubCreateRepositoryRequest
    ) -> GithubCreatedRepository:
        """Build the first commit's files from the request and create the repository with them.

        The first commit holds ``README.md`` with the objective, plus
        ``scorer.py`` when a scorer is given and ``data/cases.jsonl`` (one JSON
        object per line) when cases are given.

        Args:
            create: Creates the repository on its host with the given files.
            body: Name, visibility, optional description, the objective text,
                and the optional scorer code and cases.

        Returns:
            The new repository, its default branch and the first commit.

        Raises:
            HTTPException: 409 for a taken name, 413 for oversized cases,
                422 for a name the host refuses, 502 when the host refuses the request or the first push fails.
        """
        files = {"README.md": f"# {body.name}\n\n{body.objective.strip()}\n"}
        if body.scorer_code and body.scorer_code.strip():
            files["scorer.py"] = body.scorer_code if body.scorer_code.endswith("\n") else body.scorer_code + "\n"
        if body.cases:
            cases = "".join(json.dumps(case, ensure_ascii=False) + "\n" for case in body.cases)
            if len(cases.encode("utf-8")) > GITHUB_CASES_MAX_BYTES:
                raise HTTPException(
                    status_code=413,
                    detail=f"The cases are larger than {GITHUB_CASES_MAX_BYTES // (1024 * 1024)} MiB. Use fewer cases.",
                )
            files["data/cases.jsonl"] = cases
        try:
            created = create(files)
        except RepoCreateError as error:
            message = str(error)
            # The library words its errors for the user but has no error kind, so the wording picks the status.
            if "already has a repository" in message:
                status = 409
            elif "does not accept" in message:
                status = 422
            else:
                status = 502
            raise HTTPException(status_code=status, detail=message) from error
        return GithubCreatedRepository(
            full_name=created.full_name, default_branch=created.default_branch, commit=created.commit
        )

    @router.post(
        "/connectors/github/repos",
        response_model=GithubCreatedRepository,
        status_code=201,
        summary="Create a GitHub repository seeded with the run's objective, scorer and cases",
        tags=["agent"],
    )
    def create_github_repository(
        body: GithubCreateRepositoryRequest,
        user: Annotated[AuthenticatedUser, Depends(get_authenticated_user)],
    ) -> GithubCreatedRepository:
        """Create a repository in the linked account, seeded with the run's task, scorer and data.

        The first commit holds ``README.md`` with the objective, plus
        ``scorer.py`` when a scorer is given and ``data/cases.jsonl`` (one JSON
        object per line) when cases are given.

        Args:
            body: Name, visibility, optional description, the objective text,
                and the optional scorer code and cases.
            user: Authenticated caller.

        Returns:
            The new repository, its default branch and the first commit.

        Raises:
            DomainError: 409 ``connectors.not_connected`` when GitHub is not linked, and as :func:`_github_secret`.
            HTTPException: 409 for a taken name, 413 for oversized cases,
                422 for a name GitHub refuses, 502 when GitHub refuses the request or the first push fails.
        """
        with _picker_limits():
            token = _github_secret(user.username).access_token
        return _create_seeded(
            lambda files: create_repository_with_files(
                token, body.name, files, private=body.private, description=body.description or None
            ),
            body,
        )

    @router.post(
        "/connectors/{provider}/repos",
        response_model=GithubCreatedRepository,
        status_code=201,
        summary="Create a GitLab repository seeded with the run's objective, scorer and cases",
    )
    def create_host_repository(
        provider: OtherRepoHost,
        body: GithubCreateRepositoryRequest,
        user: Annotated[AuthenticatedUser, Depends(get_authenticated_user)],
    ) -> GithubCreatedRepository:
        """Create a repository in the linked GitLab account, seeded like the GitHub one.

        Args:
            provider: ``gitlab``.
            body: Name, visibility, optional description, the objective text,
                and the optional scorer code and cases.
            user: Authenticated caller.

        Returns:
            The new repository, its default branch and the first commit.

        Raises:
            DomainError: 409 ``connectors.not_connected`` when the host is not linked.
            HTTPException: 409 for a taken name, 413 for oversized cases,
                422 for a name the host refuses, 502 when the host refuses the request or the first push fails.
        """
        token = _secret(user.username, provider).access_token
        return _create_seeded(
            lambda files: repo_hosts.create_repository_with_files(
                provider, token, body.name, files, private=body.private, description=body.description or None
            ),
            body,
        )

    @router.get(
        "/connectors/github/branches",
        response_model=GithubBranchesResponse,
        summary="List a GitHub repository's branches",
    )
    def list_github_branches(
        user: Annotated[AuthenticatedUser, Depends(get_authenticated_user)],
        repo: str = Query(min_length=3, max_length=201),
    ) -> GithubBranchesResponse:
        """List a repository's branch names with its default branch.

        Args:
            user: Authenticated caller.
            repo: The repository as ``owner/name``.

        Returns:
            The default branch and up to 300 branch names. In the desktop app, the computer's own git lists them.

        Raises:
            HTTPException: 502 in the desktop app when the computer's git cannot read the repository.
        """
        if method := git_access.method_for(github.PROVIDER):
            try:
                return GithubBranchesResponse(**git_access.list_branches(method, repo))
            except RepoFetchError as error:
                raise HTTPException(status_code=502, detail=str(error)) from error
        with _picker_limits():
            return GithubBranchesResponse(**github.list_branches(_optional_github_token(user.username), repo))

    @router.get(
        "/connectors/github/commits",
        response_model=RepoCommitsResponse,
        summary="List a GitHub branch's newest commits",
    )
    def list_github_commits(
        user: Annotated[AuthenticatedUser, Depends(get_authenticated_user)],
        repo: str = Query(min_length=3, max_length=201),
        branch: str = Query(default="", max_length=255),
    ) -> RepoCommitsResponse:
        """List a branch's newest commits, for pinning the commit a run starts from.

        Args:
            user: Authenticated caller.
            repo: The repository as ``owner/name``.
            branch: Branch name; empty for the default branch.

        Returns:
            Up to 20 commits, newest first.
        """
        commits = github_repo.list_commits(_optional_github_token(user.username), repo, branch)
        return RepoCommitsResponse(commits=[RepoCommit(**c) for c in commits])

    @router.get(
        "/connectors/github/tree",
        response_model=GithubTreeResponse,
        summary="List every file and folder of a GitHub repository at a branch",
    )
    def github_repository_tree(
        user: Annotated[AuthenticatedUser, Depends(get_authenticated_user)],
        repo: str = Query(min_length=3, max_length=201),
        branch: str = Query(default="", max_length=255),
    ) -> GithubTreeResponse:
        """List a repository's whole tree, for choosing the paths an agent may edit.

        Args:
            user: Authenticated caller.
            repo: The repository as ``owner/name``.
            branch: Branch name or commit id; empty for the default branch.

        Returns:
            Every file and folder path, and whether GitHub truncated the tree.
        """
        return GithubTreeResponse(**github.tree_entries(_optional_github_token(user.username), repo, branch))

    @router.get(
        "/connectors/github/file",
        response_model=GithubFileResponse,
        summary="Read one file of a GitHub repository at a branch or commit",
    )
    def github_repository_file(
        user: Annotated[AuthenticatedUser, Depends(get_authenticated_user)],
        repo: str = Query(min_length=3, max_length=201),
        path: str = Query(min_length=1, max_length=github.FILE_PATH_MAX),
        ref: str = Query(default="", max_length=255),
    ) -> GithubFileResponse:
        """Read one repository file for the read-only code view, opened lazily per file.

        Args:
            user: Authenticated caller.
            repo: The repository as ``owner/name``.
            path: File path inside the repository.
            ref: Branch name or commit id; empty for the default branch.

        Returns:
            The file's text, or flags for a binary, oversized or missing file.

        Raises:
            DomainError: 400 ``connectors.invalid_ref`` for a path that is
                absolute, walks out with ``..`` or points into ``.git``.
        """
        token = _optional_github_token(user.username)
        return GithubFileResponse(**github.read_repo_file(token, repo, ref, path, GITHUB_FILE_MAX_BYTES))

    @router.get(
        "/connectors/github/raw",
        response_class=Response,
        summary="Download one file of a GitHub repository at a branch or commit",
    )
    def github_repository_raw_file(
        user: Annotated[AuthenticatedUser, Depends(get_authenticated_user)],
        repo: str = Query(min_length=3, max_length=201),
        path: str = Query(min_length=1, max_length=github.FILE_PATH_MAX),
        ref: str = Query(default="", max_length=255),
    ) -> Response:
        """Send one repository file's bytes, for a download, a file copy or an image preview.

        Args:
            user: Authenticated caller.
            repo: The repository as ``owner/name``.
            path: File path inside the repository.
            ref: Branch name or commit id; empty for the default branch.

        Returns:
            The file's bytes.

        Raises:
            DomainError: As :func:`github_repository_file` for a bad path; see also :func:`_raw_file`.
        """
        clean = github.clean_file_path(path)
        found = github.file_at(_optional_github_token(user.username), repo, ref.strip(), clean, RAW_FILE_MAX_BYTES)
        return _raw_file("github", clean, found["content"], found["too_large"])

    # Declared before the ``{provider}`` routes, so ``/connectors/local/...`` keeps its own handlers.
    @router.get(
        "/connectors/local/tree",
        response_model=GithubTreeResponse,
        summary="List every file and folder of a local folder (desktop app only)",
    )
    def local_folder_tree(
        user: Annotated[AuthenticatedUser, Depends(get_authenticated_user)],
        path: str = Query(min_length=1, max_length=LOCAL_FOLDER_PATH_MAX),
    ) -> GithubTreeResponse:
        """List a local folder's tree with the run's filter, for the Metric step's explorer.

        Args:
            user: Authenticated caller.
            path: The folder's absolute path.

        Returns:
            Every kept file and folder path, and whether the listing stopped early.

        Raises:
            DomainError: See :func:`local_folder`.
        """
        base = _readable_folder(path)
        try:
            entries, truncated = folder_entries(base)
        except (FolderTreeError, OSError):
            raise DomainError("connectors.invalid_ref", status=400) from None
        return GithubTreeResponse(entries=entries, truncated=truncated)

    @router.get(
        "/connectors/local/file",
        response_model=GithubFileResponse,
        summary="Read one file of a local folder (desktop app only)",
    )
    def local_folder_file(
        user: Annotated[AuthenticatedUser, Depends(get_authenticated_user)],
        path: str = Query(min_length=1, max_length=LOCAL_FOLDER_PATH_MAX),
        file: str = Query(min_length=1, max_length=github.FILE_PATH_MAX),
    ) -> GithubFileResponse:
        """Read one local folder file for the read-only code view, opened lazily per file.

        Args:
            user: Authenticated caller.
            path: The folder's absolute path.
            file: The file path from the folder root.

        Returns:
            The file's text, or flags for a binary, oversized or missing file.
            A file the run would not copy (``.env*``, gitignored) reads as missing.

        Raises:
            DomainError: 400 ``connectors.invalid_ref`` for a path that is
                absolute, walks out with ``..``, names a ``.env*`` file or goes
                through a link; see also :func:`local_folder`.
        """
        base = _readable_folder(path)
        try:
            # The reader checks this one path against the run's copy filter, so a click never walks the whole folder.
            content, cut = read_folder_bytes(base, file, GITHUB_FILE_MAX_BYTES)
        except DomainError as error:
            if error.code != "connectors.not_found":
                raise
            return GithubFileResponse(path=file, missing=True)
        except (FolderTreeError, OSError):
            raise DomainError("connectors.invalid_ref", status=400) from None
        if cut:
            return GithubFileResponse(path=file, too_large=True)
        # Strict decoding, as the GitHub route does, so a real U+FFFD in valid UTF-8 stays text.
        if b"\x00" in content:
            return GithubFileResponse(path=file, binary=True)
        try:
            text = content.decode("utf-8")
        except UnicodeDecodeError:
            return GithubFileResponse(path=file, binary=True)
        return GithubFileResponse(path=file, text=text)

    @router.get(
        "/connectors/local/search",
        response_model=FolderSearchResponse,
        summary="Find text in the files of a local folder (desktop app only)",
    )
    def local_folder_search(
        user: Annotated[AuthenticatedUser, Depends(get_authenticated_user)],
        path: str = Query(min_length=1, max_length=LOCAL_FOLDER_PATH_MAX),
        q: str = Query(min_length=2, max_length=200),
    ) -> FolderSearchResponse:
        """Find the lines that hold a text, in the files that the tree route lists.

        Args:
            user: Authenticated caller.
            path: The folder's absolute path.
            q: The text to find, in any letter case.

        Returns:
            The matching lines in tree order, and whether the search stopped early.

        Raises:
            DomainError: See :func:`local_folder`.
        """
        base = _readable_folder(path)
        try:
            entries, truncated = folder_entries(base)
        except (FolderTreeError, OSError):
            raise DomainError("connectors.invalid_ref", status=400) from None
        files = {str(entry["path"]) for entry in entries if entry["type"] == "file"}
        wanted = q.casefold()
        matches: list[FolderMatch] = []
        deadline = time.monotonic() + FOLDER_SEARCH_SECONDS
        for entry in entries:
            if entry["type"] != "file" or entry["size"] > GITHUB_FILE_MAX_BYTES:
                continue
            if time.monotonic() > deadline:
                return FolderSearchResponse(matches=matches, truncated=True)
            file = str(entry["path"])
            try:
                content, _ = read_folder_bytes(base, file, GITHUB_FILE_MAX_BYTES, files)
            except (DomainError, FolderTreeError, OSError):
                # The file changed or went away since the listing.
                continue
            if b"\x00" in content:
                continue
            for number, line in enumerate(content.decode("utf-8", errors="replace").split("\n"), 1):
                if wanted not in line.casefold():
                    continue
                if len(matches) == FOLDER_SEARCH_MATCHES:
                    return FolderSearchResponse(matches=matches, truncated=True)
                matches.append(FolderMatch(path=file, line=number, text=line.strip()[:FOLDER_SEARCH_TEXT_MAX]))
        return FolderSearchResponse(matches=matches, truncated=truncated)

    @router.get(
        "/connectors/local/raw",
        response_class=Response,
        summary="Download one file of a local folder (desktop app only)",
    )
    def local_folder_raw_file(
        user: Annotated[AuthenticatedUser, Depends(get_authenticated_user)],
        path: str = Query(min_length=1, max_length=LOCAL_FOLDER_PATH_MAX),
        file: str = Query(min_length=1, max_length=github.FILE_PATH_MAX),
    ) -> Response:
        """Send one local folder file's bytes, under the same rules as :func:`local_folder_file`.

        Args:
            user: Authenticated caller.
            path: The folder's absolute path.
            file: The file path from the folder root.

        Returns:
            The file's bytes.

        Raises:
            DomainError: As :func:`local_folder_file` for a refused path; see also :func:`_raw_file`.
        """
        base = _readable_folder(path)
        try:
            content, cut = read_folder_bytes(base, file, RAW_FILE_MAX_BYTES)
        except DomainError as error:
            if error.code != "connectors.not_found":
                raise
            return _raw_file("local", file, None, False)
        except (FolderTreeError, OSError):
            raise DomainError("connectors.invalid_ref", status=400) from None
        return _raw_file("local", file, content, cut)

    # Declared after the GitHub routes, so ``/connectors/github/...`` keeps its own handlers.
    @router.get(
        "/connectors/{provider}/repos",
        response_model=GithubRepositoriesResponse,
        summary="List the caller's GitLab repositories for the repository picker",
        tags=["agent"],
    )
    def list_host_repositories(
        provider: OtherRepoHost,
        user: Annotated[AuthenticatedUser, Depends(get_authenticated_user)],
        search: str = Query(default="", max_length=200),
    ) -> GithubRepositoriesResponse:
        """List repositories the linked GitLab account can see, most recently updated first.

        Args:
            provider: ``gitlab``.
            user: Authenticated caller.
            search: Optional path filter; a full path also offers that public repository.

        Returns:
            The repositories in the same shape as the GitHub list.
        """
        module = repo_hosts.host(provider)
        repos = module.list_repositories(_secret(user.username, provider), search)
        return GithubRepositoriesResponse(repositories=[GithubRepository(**r) for r in repos])

    @router.get(
        "/connectors/{provider}/branches",
        response_model=GithubBranchesResponse,
        summary="List a GitLab repository's branches",
    )
    def list_host_branches(
        provider: OtherRepoHost,
        user: Annotated[AuthenticatedUser, Depends(get_authenticated_user)],
        repo: str = Query(min_length=3, max_length=REPO_PATH_MAX),
    ) -> GithubBranchesResponse:
        """List a repository's branch names with its default branch.

        Args:
            provider: ``gitlab``.
            user: Authenticated caller.
            repo: The repository path; GitLab paths may include subgroups.

        Returns:
            The default branch and up to 300 branch names.
        """
        module = repo_hosts.host(provider)
        return GithubBranchesResponse(**module.list_branches(_secret(user.username, provider), repo))

    @router.get(
        "/connectors/{provider}/commits",
        response_model=RepoCommitsResponse,
        summary="List a GitLab branch's newest commits",
    )
    def list_host_commits(
        provider: OtherRepoHost,
        user: Annotated[AuthenticatedUser, Depends(get_authenticated_user)],
        repo: str = Query(min_length=3, max_length=REPO_PATH_MAX),
        branch: str = Query(default="", max_length=255),
    ) -> RepoCommitsResponse:
        """List a branch's newest commits, for pinning the commit a run starts from.

        Args:
            provider: ``gitlab``.
            user: Authenticated caller.
            repo: The repository path; GitLab paths may include subgroups.
            branch: Branch name; empty for the default branch.

        Returns:
            Up to 20 commits, newest first.
        """
        module = repo_hosts.host(provider)
        commits = module.list_commits(_secret(user.username, provider), repo, branch)
        return RepoCommitsResponse(commits=[RepoCommit(**c) for c in commits])

    @router.get(
        "/connectors/{provider}/tree",
        response_model=GithubTreeResponse,
        summary="List every file and folder of a GitLab repository at a branch",
    )
    def host_repository_tree(
        provider: OtherRepoHost,
        user: Annotated[AuthenticatedUser, Depends(get_authenticated_user)],
        repo: str = Query(min_length=3, max_length=REPO_PATH_MAX),
        branch: str = Query(default="", max_length=255),
    ) -> GithubTreeResponse:
        """List a repository's whole tree, for choosing the paths an agent may edit.

        Args:
            provider: ``gitlab``.
            user: Authenticated caller.
            repo: The repository path.
            branch: Branch name or commit id; empty for the default branch.

        Returns:
            Every file and folder path, and whether the listing stopped early.
        """
        module = repo_hosts.host(provider)
        return GithubTreeResponse(**module.repository_tree(_secret(user.username, provider), repo, branch))

    @router.get(
        "/connectors/{provider}/file",
        response_model=GithubFileResponse,
        summary="Read one file of a GitLab repository at a branch or commit",
    )
    def host_repository_file(
        provider: OtherRepoHost,
        user: Annotated[AuthenticatedUser, Depends(get_authenticated_user)],
        repo: str = Query(min_length=3, max_length=REPO_PATH_MAX),
        path: str = Query(min_length=1, max_length=github.FILE_PATH_MAX),
        ref: str = Query(default="", max_length=255),
    ) -> GithubFileResponse:
        """Read one repository file for the read-only code view.

        Args:
            provider: ``gitlab``.
            user: Authenticated caller.
            repo: The repository path.
            path: File path inside the repository.
            ref: Branch name or commit id; empty for the default branch.

        Returns:
            The file's text, or flags for a binary, oversized or missing file.

        Raises:
            DomainError: 400 ``connectors.invalid_ref`` for a path that leaves
                the repository or points into ``.git``.
        """
        module = repo_hosts.host(provider)
        secret = _secret(user.username, provider)
        return GithubFileResponse(**module.read_repo_file(secret.access_token, repo, ref, path, GITHUB_FILE_MAX_BYTES))

    @router.get(
        "/connectors/{provider}/raw",
        response_class=Response,
        summary="Download one file of a GitLab repository at a branch or commit",
    )
    def host_repository_raw_file(
        provider: OtherRepoHost,
        user: Annotated[AuthenticatedUser, Depends(get_authenticated_user)],
        repo: str = Query(min_length=3, max_length=REPO_PATH_MAX),
        path: str = Query(min_length=1, max_length=github.FILE_PATH_MAX),
        ref: str = Query(default="", max_length=255),
    ) -> Response:
        """Send one repository file's bytes, for a download, a file copy or an image preview.

        Args:
            provider: ``gitlab``.
            user: Authenticated caller.
            repo: The repository path.
            path: File path inside the repository.
            ref: Branch name or commit id; empty for the default branch.

        Returns:
            The file's bytes.

        Raises:
            DomainError: As :func:`host_repository_file` for a bad path; see also :func:`_raw_file`.
        """
        clean = github.clean_file_path(path)
        token = _secret(user.username, provider).access_token
        found = repo_hosts.host(provider).file_at(token, repo, ref.strip(), clean, RAW_FILE_MAX_BYTES)
        return _raw_file(provider, clean, found["content"], found["too_large"])

    @router.put(
        "/connectors/{provider}/credentials",
        response_model=ConnectorListResponse,
        summary="Link a provider with pasted credentials",
    )
    def save_connector_credentials(
        provider: str,
        body: CredentialsRequest,
        user: Annotated[AuthenticatedUser, Depends(get_authenticated_user)],
    ) -> ConnectorListResponse:
        """Validate the credentials against the provider and store them encrypted.

        Args:
            provider: Provider slug.
            body: Provider-specific credential fields.
            user: Authenticated caller.

        Returns:
            The updated connector list.

        Raises:
            DomainError: 400 when the provider rejects the credentials; 409
                for a repository host in the desktop app; 503 when the vault key is unset.
        """
        module = registry.get_provider(provider)
        refuse_mac_repo_host(provider)
        credential = module.verify_credentials(body.fields)
        known = _modes_to_keep(user.username, provider)
        vault.save(
            user.username,
            provider,
            access_token=credential.secret,
            auth_method=credential.auth_method,
            account_label=credential.account_label,
        )
        link_connection(vault.engine, user.username, provider, approvals=known)
        return _status(user)

    @router.delete(
        "/connectors/{provider}",
        response_model=ConnectorListResponse,
        summary="Unlink a provider",
    )
    def remove_connector(
        provider: str,
        user: Annotated[AuthenticatedUser, Depends(get_authenticated_user)],
    ) -> ConnectorListResponse:
        """Forget the caller's credentials for a provider; a no-op when unlinked.

        Args:
            provider: Provider slug.
            user: Authenticated caller.

        Returns:
            The updated connector list.
        """
        registry.get_provider(provider)
        vault.remove(user.username, provider)
        unlink_connection(vault.engine, user.username, provider)
        return _status(user)

    @router.post(
        "/connectors/{provider}/oauth/start",
        response_model=OAuthStartResponse,
        summary="Begin a provider's OAuth flow",
    )
    def start_connector_oauth(
        provider: str,
        request: Request,
        user: Annotated[AuthenticatedUser, Depends(get_authenticated_user)],
        body: OAuthStartRequest | None = None,
    ) -> OAuthStartResponse:
        """Mint the authorization URL the browser should visit.

        Args:
            provider: Provider slug; one of the OAuth-capable providers.
            request: Incoming request, for deriving the callback URL.
            user: Authenticated caller.
            body: The phone app that starts the sign-in; absent for the web app.

        Returns:
            The authorize URL.

        Raises:
            DomainError: 400 when this deployment does not serve the phone app, its
                request has query parameters, or a phone does not name its app; 404 when the provider has no OAuth
                flow, or a phone asks for a provider other than GitHub; 409 for a
                repository host in the desktop app; 503 when its OAuth app or the vault
                is not configured.
        """
        module = registry.get_provider(provider)
        if provider not in registry.OAUTH_PROVIDERS:
            raise DomainError("connectors.unknown_provider", status=404, provider=provider)
        refuse_mac_repo_host(provider)
        client = body.client if body else None
        if client is None:
            # Without its app, the sign-in of a phone would end in the web app.
            if user.phone:
                raise DomainError("connectors.phone_client_refused", status=400)
            url = generic_oauth.build_authorize_url(
                module.oauth_app(), user.username, _provider_redirect_uri(request, provider)
            )
            return OAuthStartResponse(authorize_url=url)
        if provider != github.PROVIDER:
            raise DomainError("connectors.unknown_provider", status=404, provider=provider)
        # The route reads no query, so a return URL there would be ignored in silence.
        if not generic_oauth.accepts_phone(client) or request.query_params:
            raise DomainError("connectors.phone_client_refused", status=400)
        nonce = secrets.token_urlsafe(32)
        url = generic_oauth.build_authorize_url(
            module.oauth_app(), user.username, _provider_redirect_uri(request, provider), phone=(client, nonce)
        )
        generic_oauth.remember_phone_nonce(vault.engine, user.username, nonce)
        return OAuthStartResponse(authorize_url=url)

    @router.get(
        "/connectors/{provider}/oauth/callback",
        name="connector_oauth_callback",
        include_in_schema=False,
    )
    def connector_oauth_callback(
        provider: str,
        request: Request,
        code: str | None = None,
        state: str | None = None,
        error: str | None = None,
        installation_id: str | None = None,
        setup_action: str | None = None,
    ) -> RedirectResponse:
        """Pass the state and code to the web app, which finishes the sign-in.

        Unauthenticated like the Hugging Face callback, so it trades no code
        itself: the signed-in finish route checks the caller.

        Args:
            provider: Provider slug.
            request: Incoming request.
            code: Authorization code.
            state: The encrypted state minted at start.
            error: The provider's error code when the user declined.
            installation_id: Set by GitHub when the user returns from installing the GitHub App.
            setup_action: Set by GitHub with ``installation_id`` (``install`` or ``update``).

        Returns:
            A redirect with an error code, or with the state and code in the
            fragment. An MCP connection sign-in (SKY-1240) ends like the MCP
            callback, with a one-time handle. A phone sign-in returns to the
            fixed URL of its app.
        """
        if provider not in registry.OAUTH_PROVIDERS:
            return _settings_redirect("connectors.unknown_provider")
        client = generic_oauth.connection_client(state) if state else None
        if client is not None:
            return end_sign_in(client, code=code, state=state, iss=None, error=error)
        phone = generic_oauth.phone_client(state) if state else None
        if phone is not None:
            app_url = generic_oauth.phone_callback_url(phone, state=state, code=code, error=error)
            if app_url is None:
                return _settings_redirect("connectors.oauth_failed")
            return RedirectResponse(app_url, status_code=303)
        # An App install started on github.com returns here with a code but no state or PKCE
        # verifier, so the code is not traded; the existing link keeps working.
        if provider == "github" and not error and not state and (installation_id or setup_action):
            return _settings_redirect()
        if error or not code or not state:
            return _settings_redirect("connectors.oauth_failed")
        return _finish_redirect(provider, state, code)

    @router.post(
        "/connectors/{provider}/oauth/finish",
        response_model=ConnectorListResponse,
        summary="Finish a provider's OAuth flow",
    )
    def finish_connector_oauth(
        provider: str,
        body: OAuthFinishRequest,
        user: Annotated[AuthenticatedUser, Depends(get_authenticated_user)],
    ) -> ConnectorListResponse:
        """Trade the code for tokens when the caller started this sign-in.

        Args:
            provider: Provider slug; one of the OAuth-capable providers.
            body: The state and code from the callback.
            user: Authenticated caller.

        Returns:
            The updated connector list.

        Raises:
            DomainError: 400 for a forged, expired or other-provider state, a
                phone state that was used before, a web state from a phone, or a
                refused code; 403 when another user started the sign-in;
                404 when the provider has no OAuth flow; 409 for a repository
                host in the desktop app; 503 when its OAuth app or the vault is not configured.
        """
        module = registry.get_provider(provider)
        if provider not in registry.OAUTH_PROVIDERS:
            raise DomainError("connectors.unknown_provider", status=404, provider=provider)
        refuse_mac_repo_host(provider)
        app = module.oauth_app()
        payload = generic_oauth.parse_state(app, body.state)
        # An MCP connection sign-in ends only with its one-time handle.
        if "m" in payload:
            raise DomainError("connectors.oauth_state_invalid", status=400)
        if payload["u"] != user.username:
            raise DomainError("connectors.oauth_state_invalid", status=403)
        # Only a phone state works one time, so a phone finishes no other state.
        if user.phone and "c" not in payload:
            raise DomainError("connectors.oauth_state_invalid", status=400)
        # Spent before the exchange, so two requests at the same time cannot both use the state.
        if "c" in payload and not (
            generic_oauth.accepts_phone(payload["c"])
            and generic_oauth.spend_phone_nonce(vault.engine, user.username, payload.get("n", ""))
        ):
            raise DomainError("connectors.oauth_state_invalid", status=400)
        tokens = generic_oauth.exchange_code(app, body.code, payload["v"], payload["r"])
        known = _modes_to_keep(user.username, provider)
        vault.save(
            user.username,
            provider,
            access_token=tokens.access_token,
            auth_method="oauth",
            account_label=module.fetch_account_label(tokens.access_token),
            refresh_token=tokens.refresh_token,
            expires_at=tokens.expires_at,
            scopes=tokens.scope,
        )
        link_connection(vault.engine, user.username, provider, approvals=known)
        return _status(user)

    @router.get(
        "/connectors/{provider}/browse",
        response_model=BrowseResponse,
        summary="List folders and importable files at a location",
    )
    def browse_connector(
        provider: str,
        user: Annotated[AuthenticatedUser, Depends(get_authenticated_user)],
        location: str = Query(default="", max_length=2048),
        search: str = Query(default="", max_length=200),
    ) -> BrowseResponse:
        """Browse one level of the provider as the caller.

        Args:
            provider: Provider slug.
            user: Authenticated caller.
            location: Empty for the root, else a folder ref from a previous listing.
            search: Optional name filter.

        Returns:
            Folders first, then importable files.
        """
        module = registry.get_provider(provider)
        connection = hosted_connection(job_store.engine, user.username, provider)
        if connection is not None:
            arguments = {"path": location, "query": search}
            rows, truncated, location_url = hosted_browse(
                job_store.engine, user.username, connection, provider, arguments
            )
            return BrowseResponse(
                entries=[BrowseEntry(**row) for row in rows], truncated=truncated, location_url=location_url
            )
        secret = _secret(user.username, provider)
        entries = browse_importable(module, secret, location, search)
        location_url = module.web_url(secret, location) if hasattr(module, "web_url") else None
        return BrowseResponse(entries=[BrowseEntry(**vars(e)) for e in entries], location_url=location_url)

    @router.get(
        "/connectors/{provider}/preview",
        response_model=HubPreviewResponse,
        summary="Preview the first rows of a file",
    )
    def preview_connector_ref(
        provider: str,
        user: Annotated[AuthenticatedUser, Depends(get_authenticated_user)],
        ref: str = Query(min_length=1, max_length=2048),
    ) -> HubPreviewResponse:
        """Show a handful of rows before importing.

        Args:
            provider: Provider slug.
            user: Authenticated caller.
            ref: A file ref from a listing.

        Returns:
            Columns and the first rows; the total is unknown for files.
        """
        module = registry.get_provider(provider)
        connection = hosted_connection(job_store.engine, user.username, provider)
        if connection is not None:
            payload = hosted_dataset_tool(
                job_store.engine, user.username, connection, provider, PREVIEW_TOOL, {"ref": ref}
            )
            return _preview_response(payload)
        return HubPreviewResponse(**module.preview(_secret(user.username, provider), ref))

    @router.post(
        "/connectors/{provider}/import",
        response_model=SaveDatasetResponse,
        summary="Import a file into the caller's library",
    )
    def import_connector_ref(
        provider: str,
        body: RefImportRequest,
        user: Annotated[AuthenticatedUser, Depends(get_authenticated_user)],
    ) -> SaveDatasetResponse:
        """Download a file and save its rows as a library dataset.

        Args:
            provider: Provider slug.
            body: Which file to import and what to call it.
            user: Authenticated caller.

        Returns:
            The saved entry and whether an identical one already existed.

        Raises:
            DomainError: 413 when the file exceeds the cap; 409 over the storage
                quota or when the file cannot be decoded.
        """
        module = registry.get_provider(provider)
        connection = hosted_connection(job_store.engine, user.username, provider)
        if connection is not None:
            rows, column_schema, name = hosted_dataset_rows(
                job_store.engine, user.username, connection, provider, body.ref
            )
            default_name = name or body.ref
        else:
            rows, column_schema, default_name = module.import_ref(_secret(user.username, provider), body.ref)
        record, deduped = save_rows_gated(
            job_store,
            library,
            owner=user.username,
            name=(body.name or "").strip() or default_name,
            source=provider,
            rows=rows,
            column_schema=column_schema,
        )
        return SaveDatasetResponse(dataset=_summary(record, ShareRole.owner), deduplicated=deduped)

    return router
