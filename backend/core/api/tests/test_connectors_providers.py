"""Tests for the generic connectors (GitHub, GitLab, Langfuse and Notion).

Every outbound call is mocked at the :mod:`httpx` boundary inside
:mod:`core.connectors.transport`, so the tests cover credential
validation and storage, the browse/preview/import round-trips through the
shared routes, and the generic OAuth start/callback pair.
"""

from __future__ import annotations

import base64
import io
import json
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import httpx
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from pydantic import SecretStr
from sqlalchemy.orm import Session

from ...config import settings
from ...connectors import github, oauth, tabular
from ...connectors.registry import OAUTH_PROVIDERS, oauth_config_problems
from ...connectors.vault import ConnectorSecret, ConnectorVault
from ...i18n import t_locale
from ...local import folder_tree
from ...local.picked_folders import PICKED_FOLDERS_FILE
from ...storage.dataset_library import DatasetLibraryStore, PostgresDatasetBlobStore
from ...storage.models import McpServerConnectionModel, UserConnectorModel
from ..auth import get_authenticated_user
from ..errors import DomainError
from .test_connectors_pruning import clear_caches, settle_indexes
from .test_connectors_router import (
    _BOB,
    _make_client,
    _response,
    oauth_fragment,
    vault_key,  # noqa: F401 - fixture re-export
)

CSV = b"name,score\nada,1\nbob,2\n"
JSONL = b'{"name": "ada", "score": 1}\n{"name": "bob", "score": 2}\n'


@pytest.fixture(autouse=True)
def _fresh_connector_caches() -> Iterator[None]:
    """Keep cached listings, verdicts, repository trees and tokens from leaking between tests."""
    clear_caches()
    github._trees.clear()
    yield
    settle_indexes()
    clear_caches()
    github._trees.clear()


@pytest.fixture
def generic_oauth_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hide the GitHub, GitLab and Notion OAuth buttons unless a test opts in."""
    monkeypatch.setattr(settings, "github_oauth_client_id", None)
    monkeypatch.setattr(settings, "github_oauth_client_secret", None)
    monkeypatch.setattr(settings, "notion_oauth_client_id", None)
    monkeypatch.setattr(settings, "notion_oauth_client_secret", None)
    monkeypatch.setattr(settings, "github_oauth_redirect_uri", None)
    monkeypatch.setattr(settings, "notion_oauth_redirect_uri", None)
    for field in ("client_id", "client_secret", "redirect_uri"):
        monkeypatch.setattr(settings, f"gitlab_oauth_{field}", None)
    for field in ("slug", "client_id", "client_secret"):
        monkeypatch.setattr(settings, f"github_app_{field}", None)


class _StreamCtx:
    """Minimal stand-in for ``httpx.stream`` yielding fixed bytes."""

    def __init__(self, payload: bytes, status: int = 200) -> None:
        """Remember the bytes to stream.

        Args:
            payload: Body to yield.
            status: Status code to report.
        """
        self._payload = payload
        self.status_code = status

    def __enter__(self) -> _StreamCtx:
        """Enter the context, returning the fake response."""
        return self

    def __exit__(self, *_exc: object) -> None:
        """Leave the context."""

    def iter_bytes(self):
        """Yield the body in one chunk."""
        yield self._payload


def _parquet_bytes(rows: list[dict[str, Any]]) -> bytes:
    """Serialise rows to a parquet file in memory.

    Args:
        rows: Records to write.

    Returns:
        The parquet bytes.
    """
    sink = io.BytesIO()
    pq.write_table(pa.Table.from_pylist(rows), sink)
    return sink.getvalue()


def test_tabular_parses_each_supported_format() -> None:
    """CSV, TSV, JSON (bare or enveloped), JSONL and Parquet all decode to row dicts."""
    expected = [{"name": "ada", "score": "1"}, {"name": "bob", "score": "2"}]
    assert tabular.parse_table(CSV, "a.csv").rows == expected
    assert tabular.parse_table(b"name\tscore\nada\t1\nbob\t2\n", "a.tsv").rows == expected
    typed = [{"name": "ada", "score": 1}, {"name": "bob", "score": 2}]
    assert tabular.parse_table(json.dumps(typed).encode(), "a.json").rows == typed
    assert tabular.parse_table(json.dumps({"data": typed}).encode(), "a.json").rows == typed
    assert tabular.parse_table(JSONL, "a.jsonl").rows == typed
    parquet = tabular.parse_table(_parquet_bytes(typed), "a.parquet")
    assert parquet.rows == typed
    assert parquet.column_schema["column_order"] == ["name", "score"]
    truncated = tabular.parse_table(b"name,score\nada,1\nbo", "a.csv", limit=20, truncated=True)
    assert truncated.rows == [{"name": "ada", "score": "1"}]
    with pytest.raises(DomainError) as raised:
        tabular.parse_table(b'{"no": "list"}', "a.json")
    assert raised.value.code == "connectors.file_unsupported"


def test_status_lists_every_provider(vault_key: str, generic_oauth_off: None) -> None:  # noqa: F811
    """A fresh user sees every provider unlinked, OAuth hidden everywhere."""
    body = _make_client()[0].get("/connectors").json()
    assert [c["provider"] for c in body["connectors"]] == [
        "huggingface",
        "github",
        "gitlab",
        "langfuse",
        "notion",
    ]
    assert all(c["connected"] is False and c["oauth_available"] is False for c in body["connectors"])


def test_unknown_provider_and_unlinked_provider(vault_key: str, generic_oauth_off: None) -> None:  # noqa: F811
    """Unknown slugs 404; browsing before linking 409s with the provider's name."""
    client, _ = _make_client()
    assert client.get("/connectors/dropbox/browse").json()["code"] == "connectors.unknown_provider"
    response = client.get("/connectors/github/browse")
    assert response.status_code == 409
    assert response.json()["params"]["provider"] == "GitHub"


def _github_api(method: str, url: str, **kwargs: Any) -> httpx.Response:
    """Route mocked GitHub API calls by path.

    Args:
        method: HTTP method.
        url: Request URL.
        **kwargs: Ignored request options.

    Returns:
        The canned response.
    """
    path = urlparse(url).path
    if path == "/user":
        return _response(200, {"login": "octo"})
    if path == "/user/repos":
        return _response(200, [{"full_name": "octo/data", "pushed_at": "2026-01-01T00:00:00Z"}])
    if path == "/repos/octo/data/contents/":
        return _response(
            200,
            [
                {"type": "dir", "name": "raw", "path": "raw"},
                {"type": "file", "name": "train.csv", "path": "train.csv", "size": len(CSV)},
                {"type": "file", "name": "README.md", "path": "README.md", "size": 10},
            ],
        )
    if path == "/repos/octo/data/contents/train.csv":
        return _response(200, {"type": "file", "name": "train.csv", "path": "train.csv", "size": len(CSV)})
    raise AssertionError(f"unexpected call {method} {url}")


def test_github_token_browse_preview_and_import(vault_key: str, generic_oauth_off: None) -> None:  # noqa: F811
    """A PAT is verified, stored encrypted, and drives browse, preview and import."""
    client, store = _make_client()
    with patch("core.connectors.transport.CLIENT.request", side_effect=_github_api):
        saved = client.put("/connectors/github/credentials", json={"fields": {"token": "ghp_secret"}})
        assert saved.status_code == 200, saved.text
        entry = next(c for c in saved.json()["connectors"] if c["provider"] == "github")
        assert entry == {**entry, "connected": True, "account_label": "octo", "auth_method": "token"}

        root = client.get("/connectors/github/browse").json()["entries"]
        assert root == [
            {
                "ref": "octo/data",
                "name": "octo/data",
                "kind": "folder",
                "size": None,
                "modified": "2026-01-01T00:00:00Z",
            }
        ]
        tree = client.get("/connectors/github/browse", params={"location": "octo/data"}).json()["entries"]
        assert [(e["name"], e["kind"]) for e in tree] == [("raw", "folder"), ("train.csv", "file")]

        with patch("core.connectors.transport.CLIENT.stream", return_value=_StreamCtx(CSV)) as stream:
            preview = client.get("/connectors/github/preview", params={"ref": "octo/data/train.csv"}).json()
            assert preview["columns"] == [{"name": "name", "type": "string"}, {"name": "score", "type": "string"}]
            assert preview["rows"][0] == {"name": "ada", "score": "1"}
            assert stream.call_args.kwargs["headers"]["Range"].startswith("bytes=0-")
            assert stream.call_args.kwargs["headers"]["Accept"] == "application/vnd.github.raw+json"

            imported = client.post("/connectors/github/import", json={"ref": "octo/data/train.csv"})
    assert imported.status_code == 200, imported.text
    assert imported.json()["dataset"]["name"] == "data/train.csv"
    assert imported.json()["dataset"]["source"] == "github"
    library = DatasetLibraryStore(store.engine, PostgresDatasetBlobStore(store.engine))
    assert library.get_rows(imported.json()["dataset"]["id"]) == [
        {"name": "ada", "score": "1"},
        {"name": "bob", "score": "2"},
    ]


def test_github_import_refuses_oversized_file_before_download(
    vault_key: str,  # noqa: F811
    generic_oauth_off: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The contents metadata size is checked against the cap before any bytes move."""
    monkeypatch.setattr(settings, "dataset_max_file_bytes", 4)
    client, _ = _make_client()
    with (
        patch("core.connectors.transport.CLIENT.request", side_effect=_github_api),
        patch("core.connectors.transport.CLIENT.stream") as stream,
    ):
        client.put("/connectors/github/credentials", json={"fields": {"token": "ghp_secret"}})
        response = client.post("/connectors/github/import", json={"ref": "octo/data/train.csv"})
    assert response.status_code == 413
    assert response.json()["code"] == "connectors.import_too_large"
    stream.assert_not_called()


def _github_picker_api(method: str, url: str, **kwargs: Any) -> httpx.Response:
    """Route mocked GitHub API calls behind the repository picker.

    Args:
        method: HTTP method.
        url: Request URL.
        **kwargs: Request options; ``params`` carries the branch page.

    Returns:
        The canned response.
    """
    path = urlparse(url).path
    if path == "/user":
        return _response(200, {"login": "octo"})
    if path == "/user/repos":
        return _response(
            200,
            [
                {
                    "full_name": "octo/app",
                    "private": True,
                    "description": "The app",
                    "language": "Python",
                    "default_branch": "main",
                    "pushed_at": "2026-01-02T00:00:00Z",
                },
                {"full_name": "octo/docs", "private": False, "description": None, "language": None},
            ],
        )
    if path == "/repos/public/lib":
        return _response(200, {"full_name": "public/lib", "private": False, "default_branch": "trunk"})
    if path == "/repos/nobody/missing":
        return _response(404, {"message": "Not Found"})
    if path == "/repos/octo/app":
        return _response(200, {"full_name": "octo/app", "default_branch": "main"})
    if path == "/repos/octo/app/branches":
        page = kwargs["params"]["page"]
        names = [f"b{(page - 1) * 100 + i}" for i in range(100)] if page < 4 else []
        return _response(200, [{"name": name} for name in names])
    if path == "/repos/octo/app/commits":
        commit = {"sha": "d" * 40, "commit": {"message": "Tune\n\nbody", "committer": {"date": "2026-11-02T00:00:00Z"}}}
        return _response(200, [commit])
    if path == "/repos/octo/app/git/trees/feature%2Fx":
        return _response(
            200,
            {
                "truncated": False,
                "tree": [
                    {"path": "src", "type": "tree"},
                    {"path": "src/app.py", "type": "blob"},
                    {"path": "vendor/lib", "type": "commit"},
                    {"path": "README.md", "type": "blob"},
                ],
            },
        )
    if path == "/repos/octo/app/git/trees/HEAD":
        return _response(200, {"truncated": True, "tree": [{"path": "a.txt", "type": "blob"}]})
    if path == "/repos/octo/app/contents/src/app.py":
        assert kwargs["params"] == {"ref": "abc123"}
        encoded = base64.b64encode(b"print('hi')\n").decode()
        return _response(200, {"type": "file", "size": 12, "encoding": "base64", "content": encoded})
    if path == "/repos/octo/app/contents/logo.png":
        assert kwargs["params"] is None
        encoded = base64.b64encode(b"\x89PNG\x00").decode()
        return _response(200, {"type": "file", "size": 5, "encoding": "base64", "content": encoded})
    if path == "/repos/octo/app/contents/data.bin":
        return _response(200, {"type": "file", "size": 5 * 1024 * 1024, "encoding": "none", "content": ""})
    if path == "/repos/octo/app/contents/gone.py":
        return _response(404, {"message": "Not Found"})
    raise AssertionError(f"unexpected call {method} {url}")


@pytest.mark.usefixtures("vault_key", "generic_oauth_off")
def test_github_picker_lists_repositories_with_details() -> None:
    """The picker gets every repository's details, filtered, plus a typed public one."""
    client, _ = _make_client()
    with patch("core.connectors.transport.CLIENT.request", side_effect=_github_picker_api):
        client.put("/connectors/github/credentials", json={"fields": {"token": "ghp_secret"}})
        listed = client.get("/connectors/github/repos")
        filtered = client.get("/connectors/github/repos", params={"search": "DOCS"}).json()["repositories"]
        typed = client.get("/connectors/github/repos", params={"search": "public/lib"}).json()["repositories"]
        unknown = client.get("/connectors/github/repos", params={"search": "nobody/missing"}).json()
    assert listed.status_code == 200, listed.text
    assert listed.json()["repositories"][0] == {
        "full_name": "octo/app",
        "private": True,
        "description": "The app",
        "language": "Python",
        "default_branch": "main",
        "pushed_at": "2026-01-02T00:00:00Z",
    }
    assert [r["full_name"] for r in filtered] == ["octo/docs"]
    assert typed[0]["full_name"] == "public/lib"
    assert typed[0]["default_branch"] == "trunk"
    assert unknown == {"repositories": []}


@pytest.mark.parametrize(
    ("search", "expected"),
    [
        ("octo docs", ["octo/docs"]),
        ("octo-docs", ["octo/docs"]),
        ("the app", ["octo/app"]),
        ("app docs", []),
        ("---", []),
        ("אתר אישי", []),
    ],
)
@pytest.mark.usefixtures("vault_key", "generic_oauth_off")
def test_github_picker_search_matches_words_in_name_and_description(search: str, expected: list[str]) -> None:
    """Each search word must be in the name or the description; separators only split words."""
    client, _ = _make_client()
    with patch("core.connectors.transport.CLIENT.request", side_effect=_github_picker_api):
        client.put("/connectors/github/credentials", json={"fields": {"token": "ghp_secret"}})
        found = client.get("/connectors/github/repos", params={"search": search}).json()["repositories"]
    assert [r["full_name"] for r in found] == expected


@pytest.mark.usefixtures("vault_key", "generic_oauth_off")
def test_github_picker_branches_are_paginated_and_capped() -> None:
    """Branches page through GitHub up to the cap, with the default branch kept in the list."""
    client, _ = _make_client()
    with patch("core.connectors.transport.CLIENT.request", side_effect=_github_picker_api):
        client.put("/connectors/github/credentials", json={"fields": {"token": "ghp_secret"}})
        response = client.get("/connectors/github/branches", params={"repo": "octo/app"})
        invalid = client.get("/connectors/github/branches", params={"repo": "octo/app/extra"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["default_branch"] == "main"
    assert body["branches"][0] == "main"
    assert len(body["branches"]) == github.BRANCH_LIMIT + 1
    assert invalid.status_code == 400


@pytest.mark.usefixtures("vault_key", "generic_oauth_off")
def test_github_picker_commits_list_recent_commits() -> None:
    """Recent commits of a branch come back with a one-line title."""
    client, _ = _make_client()
    with patch("core.connectors.transport.CLIENT.request", side_effect=_github_picker_api):
        client.put("/connectors/github/credentials", json={"fields": {"token": "ghp_secret"}})
        response = client.get("/connectors/github/commits", params={"repo": "octo/app", "branch": "dev"})
    assert response.status_code == 200, response.text
    assert response.json() == {"commits": [{"sha": "d" * 40, "title": "Tune", "date": "2026-11-02T00:00:00Z"}]}


@pytest.mark.usefixtures("vault_key", "generic_oauth_off")
def test_github_picker_tree_lists_files_and_folders() -> None:
    """The tree keeps files and folders, skips submodules, and reports truncation."""
    client, _ = _make_client()
    with patch("core.connectors.transport.CLIENT.request", side_effect=_github_picker_api):
        client.put("/connectors/github/credentials", json={"fields": {"token": "ghp_secret"}})
        tree = client.get("/connectors/github/tree", params={"repo": "octo/app", "branch": "feature/x"})
        default = client.get("/connectors/github/tree", params={"repo": "octo/app"}).json()
    assert tree.status_code == 200, tree.text
    assert tree.json() == {
        "entries": [
            {"path": "src", "type": "dir"},
            {"path": "src/app.py", "type": "file"},
            {"path": "README.md", "type": "file"},
        ],
        "truncated": False,
    }
    assert default == {"entries": [{"path": "a.txt", "type": "file"}], "truncated": True}


@pytest.mark.usefixtures("vault_key", "generic_oauth_off")
def test_github_picker_file_reads_text_and_flags_the_rest() -> None:
    """One file reads as text at a ref, and binary, oversized, missing and bad paths are flagged or refused."""
    client, _ = _make_client()
    with patch("core.connectors.transport.CLIENT.request", side_effect=_github_picker_api) as api:
        client.put("/connectors/github/credentials", json={"fields": {"token": "ghp_secret"}})
        text = client.get("/connectors/github/file", params={"repo": "octo/app", "ref": "abc123", "path": "src/app.py"})
        binary = client.get("/connectors/github/file", params={"repo": "octo/app", "path": "logo.png"}).json()
        large = client.get("/connectors/github/file", params={"repo": "octo/app", "path": "data.bin"}).json()
        missing = client.get("/connectors/github/file", params={"repo": "octo/app", "path": "gone.py"}).json()
        calls = api.call_count
        refused = [
            client.get("/connectors/github/file", params={"repo": "octo/app", "path": bad})
            for bad in ("../etc/passwd", "/src/app.py", ".git/config")
        ]
        assert api.call_count == calls
    assert text.status_code == 200, text.text
    assert text.json() == {
        "path": "src/app.py",
        "text": "print('hi')\n",
        "binary": False,
        "too_large": False,
        "missing": False,
    }
    assert binary == {"path": "logo.png", "text": None, "binary": True, "too_large": False, "missing": False}
    assert large == {"path": "data.bin", "text": None, "binary": False, "too_large": True, "missing": False}
    assert missing == {"path": "gone.py", "text": None, "binary": False, "too_large": False, "missing": True}
    for response in refused:
        assert response.status_code == 400
        assert response.json()["code"] == "connectors.invalid_ref"


_GITHUB_READS: tuple[tuple[str, dict[str, str]], ...] = (
    ("/connectors/github/branches", {"repo": "octo/app"}),
    ("/connectors/github/tree", {"repo": "octo/app"}),
    ("/connectors/github/commits", {"repo": "octo/app"}),
    ("/connectors/github/file", {"repo": "octo/app", "ref": "abc123", "path": "src/app.py"}),
)


@pytest.mark.usefixtures("vault_key", "generic_oauth_off")
def test_github_picker_repository_list_needs_a_linked_account() -> None:
    """The repository list answers 409 before GitHub is linked: it lists the account's own repositories."""
    client, _ = _make_client()
    response = client.get("/connectors/github/repos")
    assert response.status_code == 409
    assert response.json()["code"] == "connectors.not_connected"


@pytest.mark.usefixtures("vault_key", "generic_oauth_off")
def test_github_picker_reads_a_public_repository_without_a_link() -> None:
    """Without a GitHub link, branches, commits, tree and file read anonymously (SKY-568)."""
    client, _ = _make_client()
    with patch("core.connectors.transport.CLIENT.request", side_effect=_github_picker_api) as api:
        responses = [client.get(path, params=params) for path, params in _GITHUB_READS]
    for response in responses:
        assert response.status_code == 200, response.text
    assert api.call_count > 0
    for call in api.call_args_list:
        assert "Authorization" not in call.kwargs["headers"]


@pytest.mark.usefixtures("vault_key", "generic_oauth_off")
def test_github_picker_reads_with_the_token_when_linked() -> None:
    """A linked caller's reads still carry its token."""
    client, _ = _make_client()
    with patch("core.connectors.transport.CLIENT.request", side_effect=_github_picker_api) as api:
        client.put("/connectors/github/credentials", json={"fields": {"token": "ghp_secret"}})
        api.reset_mock()
        responses = [client.get(path, params=params) for path, params in _GITHUB_READS]
    for response in responses:
        assert response.status_code == 200, response.text
    assert api.call_count > 0
    for call in api.call_args_list:
        assert call.kwargs["headers"]["Authorization"] == "Bearer ghp_secret"


@pytest.mark.usefixtures("vault_key", "generic_oauth_off")
def test_github_picker_anonymous_read_of_a_missing_repository_is_not_found() -> None:
    """An anonymous read of a private or missing repository answers GitHub's 404 as not found."""
    client, _ = _make_client()
    with patch("core.connectors.transport.CLIENT.request", side_effect=_github_picker_api):
        response = client.get("/connectors/github/branches", params={"repo": "nobody/missing"})
    assert response.status_code == 404
    assert response.json()["code"] == "connectors.not_found"


@pytest.mark.usefixtures("vault_key", "generic_oauth_off")
def test_github_picker_expired_link_asks_for_a_reconnect(monkeypatch: pytest.MonkeyPatch) -> None:
    """An expired GitHub link answers 409 expired instead of reading anonymously."""
    monkeypatch.setattr(settings, "github_oauth_client_id", "gh-client")
    client, store = _make_client()
    ConnectorVault(store.engine).save(
        "alice",
        "github",
        access_token="old",
        auth_method="oauth",
        account_label="octo",
        refresh_token="rt",
        expires_at=datetime.now(UTC) - timedelta(minutes=1),
    )
    with (
        patch("core.connectors.oauth.httpx.post", return_value=_response(400, {"error": "bad_refresh_token"})),
        patch("core.connectors.transport.CLIENT.request", side_effect=_github_picker_api) as api,
    ):
        response = client.get("/connectors/github/tree", params={"repo": "octo/app"})
    assert response.status_code == 409
    assert response.json()["code"] == "connectors.expired"
    api.assert_not_called()


@pytest.mark.usefixtures("vault_key", "generic_oauth_off")
def test_github_app_install_return_is_not_a_failed_sign_in(monkeypatch: pytest.MonkeyPatch) -> None:
    """GitHub's post-install redirect has no state, so it returns to Connectors without an error or a code trade."""
    monkeypatch.setattr(settings, "app_public_url", "https://app.example")
    client, store = _make_client()

    with patch("core.connectors.oauth.httpx.post") as never:
        install = client.get(
            "/connectors/github/oauth/callback",
            params={"code": "c-1", "installation_id": "42", "setup_action": "install"},
            follow_redirects=False,
        )
        stateless = client.get("/connectors/github/oauth/callback", params={"code": "c-1"}, follow_redirects=False)
    never.assert_not_called()
    assert install.status_code == 303
    assert install.headers["location"] == "https://app.example/?settings=connectors"
    assert "connector_error=connectors.oauth_failed" in stateless.headers["location"]
    assert ConnectorVault(store.engine).resolve("alice", "github") is None


@pytest.mark.usefixtures("vault_key", "generic_oauth_off")
def test_github_oauth_start_and_callback(monkeypatch: pytest.MonkeyPatch) -> None:
    """The generic OAuth pair mints PKCE state and stores the exchanged token."""
    monkeypatch.setattr(settings, "github_oauth_client_id", "gh-client")
    monkeypatch.setattr(settings, "github_oauth_client_secret", SecretStr("gh-secret"))
    monkeypatch.setattr(settings, "app_public_url", "https://app.example")
    client, store = _make_client()
    statuses = {c["provider"]: c["oauth_available"] for c in client.get("/connectors").json()["connectors"]}
    assert statuses["github"] is True
    assert statuses["notion"] is False

    assert client.post("/connectors/langfuse/oauth/start").status_code == 404
    start = client.post("/connectors/github/oauth/start")
    assert start.status_code == 200, start.text
    url = urlparse(start.json()["authorize_url"])
    assert url.netloc == "github.com"
    query = parse_qs(url.query)
    assert query["client_id"] == ["gh-client"]
    assert query["redirect_uri"] == ["http://testserver/connectors/github/oauth/callback"]
    state = query["state"][0]

    with patch("core.connectors.oauth.httpx.post") as never:
        callback = client.get(
            "/connectors/github/oauth/callback", params={"code": "c-1", "state": state}, follow_redirects=False
        )
    never.assert_not_called()
    assert callback.headers["location"].startswith("https://app.example/?settings=connectors#")
    assert oauth_fragment(callback) == {"oauth_flow": "connector:github", "oauth_state": state, "oauth_code": "c-1"}
    assert ConnectorVault(store.engine).resolve("alice", "github") is None

    finish, post = _github_finish(client, "github", state)
    assert finish.status_code == 200, finish.text
    assert next(c for c in finish.json()["connectors"] if c["provider"] == "github")["connected"] is True
    assert post.call_args.kwargs["data"]["client_secret"] == "gh-secret"
    secret = ConnectorVault(store.engine).resolve("alice", "github")
    assert secret.access_token == "gho_1"
    assert secret.auth_method == "oauth"

    forged, post = _github_finish(client, "notion", state)
    assert forged.status_code == 400
    assert forged.json()["code"] == "connectors.oauth_state_invalid"
    post.assert_not_called()


def _github_finish(client: Any, provider: str, state: str, code: str = "c-1") -> tuple[Any, Any]:
    """Call a provider's finish route with GitHub's token and API calls mocked.

    Args:
        client: The test client.
        provider: Provider slug in the finish path.
        state: The state from the callback.
        code: The code from the callback.

    Returns:
        The finish response and the mock of the token call.
    """
    token_body = {"access_token": "gho_1", "token_type": "bearer", "scope": "repo,read:user"}
    with (
        patch("core.connectors.oauth.httpx.post", return_value=_response(200, token_body)) as post,
        patch("core.connectors.transport.CLIENT.request", side_effect=_github_api),
    ):
        response = client.post(f"/connectors/{provider}/oauth/finish", json={"state": state, "code": code})
    return response, post


@pytest.fixture
def github_oauth_on(monkeypatch: pytest.MonkeyPatch, vault_key: str, generic_oauth_off: None) -> None:  # noqa: F811
    """Register a GitHub OAuth client."""
    monkeypatch.setattr(settings, "github_oauth_client_id", "gh-client")
    monkeypatch.setattr(settings, "github_oauth_client_secret", SecretStr("gh-secret"))


def _github_state(client: Any) -> str:
    """Start the GitHub sign-in and return the state.

    Args:
        client: The test client.

    Returns:
        The encrypted state from the authorize URL.
    """
    start = client.post("/connectors/github/oauth/start")
    assert start.status_code == 200, start.text
    return parse_qs(urlparse(start.json()["authorize_url"]).query)["state"][0]


_OAUTH_APP_SETTINGS = {
    "github": "github",
    "gitlab": "gitlab",
    "notion": "notion",
}


def test_oauth_provider_table_covers_every_oauth_provider() -> None:
    """The per-provider finish test below runs for every OAuth provider."""
    assert set(_OAUTH_APP_SETTINGS) == OAUTH_PROVIDERS


@pytest.mark.parametrize("provider", sorted(_OAUTH_APP_SETTINGS))
def test_oauth_finish_by_another_user_is_refused(
    provider: str,
    monkeypatch: pytest.MonkeyPatch,
    vault_key: str,  # noqa: F811
    generic_oauth_off: None,
) -> None:
    """A state that Alice started cannot link the account to Bob or to a caller with no sign-in.

    Args:
        provider: OAuth provider slug.
        monkeypatch: Pytest monkeypatch fixture.
        vault_key: Vault key fixture.
        generic_oauth_off: Fixture that clears every OAuth client first.
    """
    app = _OAUTH_APP_SETTINGS[provider]
    monkeypatch.setattr(settings, f"{app}_oauth_client_id", f"{app}-client")
    monkeypatch.setattr(settings, f"{app}_oauth_client_secret", SecretStr(f"{app}-secret"))
    client, store = _make_client()
    state = _start_oauth(client, provider)["state"][0]
    body = {"state": state, "code": "c-1"}
    with patch("core.connectors.oauth.httpx.post") as post:
        client.app.dependency_overrides[get_authenticated_user] = lambda: _BOB
        refused = client.post(f"/connectors/{provider}/oauth/finish", json=body)
        client.app.dependency_overrides.pop(get_authenticated_user)
        unsigned = client.post(f"/connectors/{provider}/oauth/finish", json=body)
    assert refused.status_code == 403, refused.text
    assert refused.json()["code"] == "connectors.oauth_state_invalid"
    assert unsigned.status_code == 401
    post.assert_not_called()
    vault = ConnectorVault(store.engine)
    assert vault.resolve("bob", provider) is None
    assert vault.resolve("alice", provider) is None


def test_oauth_finish_needs_a_signed_in_caller(github_oauth_on: None) -> None:
    """Without a bearer token the finish route answers 401 and trades nothing."""
    client, store = _make_client()
    state = _github_state(client)
    client.app.dependency_overrides.pop(get_authenticated_user)
    finish, post = _github_finish(client, "github", state)
    assert finish.status_code == 401
    post.assert_not_called()
    assert ConnectorVault(store.engine).resolve("alice", "github") is None


def test_oauth_finish_refuses_an_expired_or_used_state(github_oauth_on: None) -> None:
    """An expired state never reaches the provider; a used code is refused there."""
    client, store = _make_client()
    state = _github_state(client)
    with patch("cryptography.fernet.time.time", return_value=time.time() + 3600):
        expired, post = _github_finish(client, "github", state)
    assert expired.status_code == 400
    assert expired.json()["code"] == "connectors.oauth_state_invalid"
    post.assert_not_called()

    assert _github_finish(client, "github", state)[0].status_code == 200
    with patch("core.connectors.oauth.httpx.post", return_value=_response(400, {"error": "bad_verification_code"})):
        reused = client.post("/connectors/github/oauth/finish", json={"state": state, "code": "c-1"})
    assert reused.status_code == 400
    assert reused.json()["code"] == "connectors.oauth_failed"
    assert ConnectorVault(store.engine).resolve("alice", "github").access_token == "gho_1"
    assert client.post("/connectors/postgres/oauth/finish", json={"state": state, "code": "c"}).status_code == 404


@pytest.mark.usefixtures("vault_key", "generic_oauth_off")
def test_generic_oauth_token_refresh_marks_expired_grants(monkeypatch: pytest.MonkeyPatch) -> None:
    """A stale OAuth grant is refreshed before use, and a refused refresh surfaces as expired."""
    monkeypatch.setattr(settings, "github_oauth_client_id", "gh-client")
    client, store = _make_client()
    vault = ConnectorVault(store.engine)
    vault.save(
        "alice",
        "github",
        access_token="old",
        auth_method="oauth",
        account_label="octo",
        refresh_token="rt",
        expires_at=datetime.now(UTC) - timedelta(minutes=1),
    )
    with patch(
        "core.connectors.oauth.httpx.post", return_value=_response(200, {"access_token": "new", "expires_in": 3600})
    ):
        assert oauth.current_oauth_token(github.oauth_app(), vault, "alice") == "new"
    assert vault.resolve("alice", "github").access_token == "new"
    vault.save(
        "alice",
        "github",
        access_token="old",
        auth_method="oauth",
        account_label="octo",
        refresh_token="rt",
        expires_at=datetime.now(UTC) - timedelta(minutes=1),
    )
    with patch("core.connectors.oauth.httpx.post", return_value=_response(400, {"error": "bad_refresh_token"})):
        response = client.get("/connectors/github/browse")
    assert response.status_code == 409
    assert response.json()["code"] == "connectors.expired"
    assert vault.get("alice", "github").status == "invalid"


def _basic(header: str) -> str:
    """Decode a Basic auth header.

    Args:
        header: The ``Authorization`` value.

    Returns:
        ``user:secret``.
    """
    assert header.startswith("Basic ")
    return base64.b64decode(header.removeprefix("Basic ")).decode()


def test_notion_database_flattens_properties(vault_key: str, generic_oauth_off: None) -> None:  # noqa: F811
    """A Notion database's pages become rows, title column first, cursor paging honoured."""
    client, store = _make_client()
    page = {
        "properties": {
            "Score": {"type": "number", "number": 3},
            "Tags": {"type": "multi_select", "multi_select": [{"name": "a"}, {"name": "b"}]},
            "Name": {"type": "title", "title": [{"plain_text": "First "}, {"plain_text": "row"}]},
        }
    }

    def fake_request(method: str, url: str, **kwargs: Any) -> httpx.Response:
        """Serve the Notion API."""
        assert kwargs["headers"]["Authorization"] == "Bearer ntn_1"
        assert kwargs["headers"]["Notion-Version"]
        path = urlparse(url).path
        if path == "/v1/users/me":
            return _response(200, {"bot": {"workspace_name": "Acme"}})
        if path == "/v1/search":
            assert kwargs["json"]["filter"] == {"property": "object", "value": "database"}
            return _response(200, {"results": [{"id": "db1", "title": [{"plain_text": "Evals"}]}]})
        if path == "/v1/databases/db1":
            return _response(200, {"title": [{"plain_text": "Evals"}], "properties": page["properties"]})
        if path == "/v1/databases/db1/query":
            if kwargs["json"].get("start_cursor") == "c2":
                return _response(200, {"results": [page], "has_more": False, "next_cursor": None})
            return _response(200, {"results": [page], "has_more": True, "next_cursor": "c2"})
        raise AssertionError(f"unexpected call {method} {url}")

    with patch("core.connectors.transport.CLIENT.request", side_effect=fake_request):
        saved = client.put("/connectors/notion/credentials", json={"fields": {"token": "ntn_1"}})
        assert saved.status_code == 200, saved.text
        assert next(c for c in saved.json()["connectors"] if c["provider"] == "notion")["account_label"] == "Acme"
        root = client.get("/connectors/notion/browse").json()["entries"]
        assert [(e["ref"], e["name"], e["kind"]) for e in root] == [("db1", "Evals", "file")]
        preview = client.get("/connectors/notion/preview", params={"ref": "db1"}).json()
        assert [c["name"] for c in preview["columns"]] == ["Name", "Score", "Tags"]
        assert preview["rows"][0] == {"Name": "First row", "Score": 3, "Tags": "a, b"}
        imported = client.post("/connectors/notion/import", json={"ref": "db1"})
    assert imported.status_code == 200, imported.text
    assert imported.json()["dataset"]["name"] == "Evals"
    library = DatasetLibraryStore(store.engine, PostgresDatasetBlobStore(store.engine))
    assert len(library.get_rows(imported.json()["dataset"]["id"])) == 2


def test_langfuse_traces_flatten_input_and_output(vault_key: str, generic_oauth_off: None) -> None:  # noqa: F811
    """Traces page through ``meta.totalPages`` and nested input/output spread into columns."""
    client, store = _make_client()
    trace = {"id": "t1", "name": "chat", "input": {"q": "hi"}, "output": "hello", "tags": ["a"], "latency": 1.5}

    def fake_request(method: str, url: str, **kwargs: Any) -> httpx.Response:
        """Serve the Langfuse public API."""
        assert _basic(kwargs["headers"]["Authorization"]) == "pk:sk"
        parsed = urlparse(url)
        assert parsed.netloc == "langfuse.example.com"
        if parsed.path == "/api/public/projects":
            return _response(200, {"data": [{"name": "demo"}]})
        if parsed.path == "/api/public/v2/datasets":
            return _response(200, {"data": [{"name": "golden", "updatedAt": "2026-01-01"}]})
        if parsed.path == "/api/public/traces":
            page = kwargs["params"]["page"]
            return _response(200, {"data": [trace], "meta": {"page": page, "totalPages": 2}})
        raise AssertionError(f"unexpected call {method} {url}")

    with patch("core.connectors.transport.CLIENT.request", side_effect=fake_request):
        saved = client.put(
            "/connectors/langfuse/credentials",
            json={"fields": {"public_key": "pk", "secret_key": "sk", "host": "langfuse.example.com/"}},
        )
        assert saved.status_code == 200, saved.text
        assert next(c for c in saved.json()["connectors"] if c["provider"] == "langfuse")["account_label"] == "demo"
        root = client.get("/connectors/langfuse/browse").json()["entries"]
        assert [e["ref"] for e in root] == ["traces", "generations", "dataset/golden"]
        preview = client.get("/connectors/langfuse/preview", params={"ref": "traces"}).json()
        assert preview["rows"][0] == {
            "id": "t1",
            "name": "chat",
            "input.q": "hi",
            "output": "hello",
            "tags": '["a"]',
            "latency": 1.5,
        }
        imported = client.post("/connectors/langfuse/import", json={"ref": "traces"})
    assert imported.status_code == 200, imported.text
    assert imported.json()["dataset"]["name"] == "langfuse-traces"
    library = DatasetLibraryStore(store.engine, PostgresDatasetBlobStore(store.engine))
    assert len(library.get_rows(imported.json()["dataset"]["id"])) == 2


_PUBLIC_ADDRINFO = [(2, 1, 6, "", ("52.1.2.3", 443))]


def _start_oauth(client: Any, provider: str) -> dict[str, list[str]]:
    """Start a provider's OAuth flow and return the authorize URL's query.

    Args:
        client: The test client.
        provider: Provider slug.

    Returns:
        The parsed query string, plus ``_host`` and ``_path`` of the URL.
    """
    start = client.post(f"/connectors/{provider}/oauth/start")
    assert start.status_code == 200, start.text
    url = urlparse(start.json()["authorize_url"])
    return {**parse_qs(url.query), "_host": [url.netloc], "_path": [url.path]}


def _finish_oauth(client: Any, provider: str, state: str, token_body: dict[str, Any], api: Any) -> Any:
    """Run the callback, then the finish step, with a mocked token endpoint and provider API.

    Args:
        client: The test client.
        provider: Provider slug.
        state: The state minted at start.
        token_body: What the token endpoint returns.
        api: Side effect serving ``transport.httpx.request``.

    Returns:
        The mock of ``oauth.httpx.post`` for asserting the exchange.
    """
    callback = client.get(
        f"/connectors/{provider}/oauth/callback", params={"code": "c-1", "state": state}, follow_redirects=False
    )
    values = oauth_fragment(callback)
    assert values["oauth_flow"] == f"connector:{provider}"
    with (
        patch("core.connectors.oauth.httpx.post", return_value=_response(200, token_body)) as post,
        patch("core.connectors.transport.CLIENT.request", side_effect=api),
    ):
        finish = client.post(
            f"/connectors/{provider}/oauth/finish",
            json={"state": values["oauth_state"], "code": values["oauth_code"]},
        )
    assert finish.status_code == 200, finish.text
    return post


def test_notion_oauth_exchanges_with_basic_auth_json(
    monkeypatch: pytest.MonkeyPatch,
    vault_key: str,  # noqa: F811
    generic_oauth_off: None,
) -> None:
    """Notion's token call is JSON with the client in HTTP Basic auth and no PKCE verifier."""
    monkeypatch.setattr(settings, "notion_oauth_client_id", "n-client")
    monkeypatch.setattr(settings, "notion_oauth_client_secret", SecretStr("n-secret"))
    client, store = _make_client()
    statuses = {c["provider"]: c["oauth_available"] for c in client.get("/connectors").json()["connectors"]}
    assert statuses["notion"] is True
    query = _start_oauth(client, "notion")
    assert (query["_host"], query["_path"]) == (["api.notion.com"], ["/v1/oauth/authorize"])
    assert query["owner"] == ["user"]
    assert query["client_id"] == ["n-client"]
    assert query["redirect_uri"] == ["http://testserver/connectors/notion/oauth/callback"]
    assert "scope" not in query

    def api(method: str, url: str, **kwargs: Any) -> httpx.Response:
        """Serve ``/users/me`` for the workspace label."""
        assert kwargs["headers"]["Authorization"] == "Bearer ntn_oauth"
        assert urlparse(url).path == "/v1/users/me"
        return _response(200, {"bot": {"workspace_name": "Acme"}})

    token = {"access_token": "ntn_oauth", "token_type": "bearer", "workspace_name": "Acme", "bot_id": "b"}
    post = _finish_oauth(client, "notion", query["state"][0], token, api)
    assert post.call_args.args[0] == "https://api.notion.com/v1/oauth/token"
    assert post.call_args.kwargs["auth"] == ("n-client", "n-secret")
    body = post.call_args.kwargs["json"]
    assert body["grant_type"] == "authorization_code"
    assert body["code"] == "c-1"
    assert body["redirect_uri"] == "http://testserver/connectors/notion/oauth/callback"
    assert "code_verifier" not in body
    assert "client_secret" not in body
    assert "data" not in post.call_args.kwargs
    secret = ConnectorVault(store.engine).resolve("alice", "notion")
    assert (secret.access_token, secret.auth_method, secret.expires_at) == ("ntn_oauth", "oauth", None)
    entry = next(c for c in client.get("/connectors").json()["connectors"] if c["provider"] == "notion")
    assert entry["account_label"] == "Acme"


def test_oauth_config_problems_names_half_configured_providers(
    generic_oauth_off: None,
    vault_key: str,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A client id without its secret, or the reverse, is reported per provider."""
    assert oauth_config_problems() == []
    monkeypatch.setattr(settings, "notion_oauth_client_id", "notion-client")
    monkeypatch.setattr(settings, "gitlab_oauth_client_secret", SecretStr("gitlab-secret"))
    problems = oauth_config_problems()
    assert "notion: client id is set but the client secret is missing" in problems
    assert "gitlab: client secret is set but the client id is missing" in problems
    monkeypatch.setattr(settings, "notion_oauth_client_secret", SecretStr("notion-secret"))
    assert not any(p.startswith("notion:") for p in oauth_config_problems())


def test_connector_scopes_column_is_unbounded() -> None:
    """Google's accumulated scope list outgrows 255 characters, so the column has no width cap."""
    column_type = UserConnectorModel.__table__.c.scopes.type
    assert getattr(column_type, "length", None) is None


def _stored(config: dict[str, str] | str) -> ConnectorSecret:
    """Wrap a credential as the vault would hand it to a provider.

    Args:
        config: The decoded credential, or a raw token.

    Returns:
        The secret.
    """
    token = config if isinstance(config, str) else json.dumps(config)
    return ConnectorSecret(access_token=token, refresh_token=None, expires_at=None, auth_method="credentials")


def test_github_subtree_check_reads_the_tree_once_per_repository() -> None:
    """Sibling directories are settled from one cached recursive tree call."""
    tree = {
        "truncated": False,
        "tree": [
            {"type": "blob", "path": "raw/deep/train.csv"},
            {"type": "blob", "path": "docs/README.md"},
            {"type": "tree", "path": "empty"},
        ],
    }
    with patch("core.connectors.transport.CLIENT.request", return_value=_response(200, tree)) as call:
        secret = _stored("ghp")
        assert github.has_importable(secret, "octo/data/raw") is True
        assert github.has_importable(secret, "octo/data/docs") is False
        assert github.has_importable(secret, "octo/data/empty") is False
        assert github.has_importable(secret, "octo/data") is True
    assert call.call_count == 1
    with patch("core.connectors.transport.CLIENT.request", return_value=_response(200, {**tree, "truncated": True})):
        assert github.has_importable(secret, "octo/big") is None


@pytest.fixture
def local_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Make a folder with kept, ignored, secret and linked files, in desktop local mode.

    Args:
        tmp_path: Pytest's temporary directory.
        monkeypatch: Pytest's patcher, for ``settings.local_mode`` and ``settings.local_state_dir``.

    Returns:
        The folder the routes read, which the user picked in the app.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    state = tmp_path / "state"
    state.mkdir()
    monkeypatch.setattr(settings, "local_state_dir", str(state))
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("outside secret\n")
    root = tmp_path / "project"
    (root / "src").mkdir(parents=True)
    (root / "src" / "app.py").write_text("print('hi')\n")
    (root / "README.md").write_text("# Project\n")
    (root / "logo.png").write_bytes(b"\x89PNG\x00\x01")
    (root / "latin1.txt").write_bytes(b"caf\xe9\n")
    (root / ".gitignore").write_text("ignored.txt\n")
    (root / "ignored.txt").write_text("ignored\n")
    (root / ".env").write_text("API_KEY=env-secret\n")
    (root / ".env.local").write_text("API_KEY=env-local-secret\n")
    (root / "linked.txt").symlink_to(outside / "secret.txt")
    (root / "linked_dir").symlink_to(outside)
    (state / PICKED_FOLDERS_FILE).write_text(json.dumps([str(root)]))
    return root


def test_local_folder_tree_lists_the_runs_files(local_folder: Path) -> None:
    """The local tree keeps what the run copies: no ``.env*``, ignored file or link (SKY-1001)."""
    client, _ = _make_client()
    response = client.get("/connectors/local/tree", params={"path": str(local_folder)})
    assert response.status_code == 200, response.text
    assert response.json() == {
        "entries": [
            {"path": ".gitignore", "type": "file"},
            {"path": "README.md", "type": "file"},
            {"path": "latin1.txt", "type": "file"},
            {"path": "logo.png", "type": "file"},
            {"path": "src", "type": "dir"},
            {"path": "src/app.py", "type": "file"},
        ],
        "truncated": False,
    }


def test_local_folder_search_finds_text_in_listed_files_only(
    local_folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The search ignores letter case and never shows ``.env*``, ignored or linked files; it stops at its limit."""
    client, _ = _make_client()

    def search(q: str) -> dict[str, Any]:
        """Search the folder.

        Args:
            q: The text to find.

        Returns:
            The answer.
        """
        response = client.get("/connectors/local/search", params={"path": str(local_folder), "q": q})
        assert response.status_code == 200, response.text
        return response.json()

    assert search("PRINT(") == {
        "matches": [{"path": "src/app.py", "line": 1, "text": "print('hi')"}],
        "truncated": False,
    }
    assert search("secret")["matches"] == []
    assert [m["path"] for m in search("ignored")["matches"]] == [".gitignore"]
    (local_folder / "many.txt").write_text("needle\n" * 5)
    monkeypatch.setattr("core.api.routers.connectors.FOLDER_SEARCH_MATCHES", 3)
    found = search("needle")
    assert ([m["line"] for m in found["matches"]], found["truncated"]) == ([1, 2, 3], True)
    refused = client.get(
        "/connectors/local/search", params={"path": str(local_folder.parent / "outside"), "q": "secret"}
    )
    assert refused.status_code == 400


def test_local_folder_file_reads_text_and_flags_the_rest(local_folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """One file reads as text; binary, oversized, missing and unlisted files are flagged like a host's file."""
    client, _ = _make_client()
    (local_folder / "big.txt").write_text("x" * 20)
    monkeypatch.setattr("core.api.routers.connectors.GITHUB_FILE_MAX_BYTES", 16)

    def read(file: str) -> dict[str, Any]:
        """Read one file of the folder through the route."""
        response = client.get("/connectors/local/file", params={"path": str(local_folder), "file": file})
        assert response.status_code == 200, response.text
        return response.json()

    flags = {"text": None, "binary": False, "too_large": False, "missing": False}
    assert read("src/app.py") == {**flags, "path": "src/app.py", "text": "print('hi')\n"}
    assert read("logo.png") == {**flags, "path": "logo.png", "binary": True}
    assert read("latin1.txt") == {**flags, "path": "latin1.txt", "binary": True}
    assert read("big.txt") == {**flags, "path": "big.txt", "too_large": True}
    assert read("gone.py") == {**flags, "path": "gone.py", "missing": True}
    assert read("ignored.txt") == {**flags, "path": "ignored.txt", "missing": True}
    assert read(".git/config") == {**flags, "path": ".git/config", "missing": True}


def test_local_folder_raw_file_sends_bytes_under_the_same_path_rules(
    local_folder: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A raw read sends the exact bytes, and refuses links, folders, secrets and paths out of the folder."""
    client, _ = _make_client()
    outside = tmp_path / "outside.txt"
    outside.write_text("secret")
    (local_folder / "escape.txt").symlink_to(outside)
    (local_folder / "big.bin").write_bytes(b"x" * 65)
    monkeypatch.setattr("core.api.routers.connectors.RAW_FILE_MAX_BYTES", 64)

    def read(file: str) -> Any:
        """Read one file of the folder through the raw route."""
        return client.get("/connectors/local/raw", params={"path": str(local_folder), "file": file})

    image = read("logo.png")
    assert image.status_code == 200, image.text
    assert image.content == (local_folder / "logo.png").read_bytes()
    assert image.headers["content-type"] == "application/octet-stream"
    assert image.headers["content-disposition"] == "attachment; filename*=UTF-8''logo.png"
    assert image.headers["x-content-type-options"] == "nosniff"
    assert "sandbox" in image.headers["content-security-policy"]
    assert read("big.bin").status_code == 413
    assert read("gone.py").status_code == 404
    assert read("ignored.txt").status_code == 404
    for bad in ("escape.txt", "../outside.txt", str(outside), ".env", "src"):
        refused = read(bad)
        assert refused.status_code in (400, 404), bad
        assert b"secret" not in refused.content


@pytest.mark.usefixtures("vault_key", "generic_oauth_off")
def test_github_raw_file_reads_a_file_above_one_megabyte() -> None:
    """GitHub leaves a large file out of its JSON reply, so the route streams the raw file up to the limit."""
    client, _ = _make_client()
    data = b"\x00" * (5 * 1024 * 1024)
    with (
        patch("core.connectors.transport.CLIENT.request", side_effect=_github_picker_api),
        patch("core.connectors.github.download", return_value=(data, False)) as download,
    ):
        client.put("/connectors/github/credentials", json={"fields": {"token": "ghp_secret"}})
        small = client.get("/connectors/github/raw", params={"repo": "octo/app", "path": "logo.png"})
        large = client.get("/connectors/github/raw", params={"repo": "octo/app", "path": "data.bin"})
        download.return_value = (data, True)
        cut = client.get("/connectors/github/raw", params={"repo": "octo/app", "path": "data.bin"})
        missing = client.get("/connectors/github/raw", params={"repo": "octo/app", "path": "gone.py"})
        bad = client.get("/connectors/github/raw", params={"repo": "octo/app", "path": "../etc/passwd"})
    assert small.content == b"\x89PNG\x00"
    assert large.status_code == 200
    assert large.content == data
    assert download.call_args.kwargs["headers"]["Accept"] == "application/vnd.github.raw+json"
    assert cut.status_code == 413
    assert missing.status_code == 404
    assert bad.status_code == 400


def test_local_folder_file_keeps_a_real_replacement_char_as_text(local_folder: Path) -> None:
    """Valid UTF-8 that holds a real U+FFFD reads as text, as the GitHub route decodes strictly (SKY-1001)."""
    client, _ = _make_client()
    (local_folder / "fffd.txt").write_text("bad \ufffd char\n", encoding="utf-8")
    response = client.get("/connectors/local/file", params={"path": str(local_folder), "file": "fffd.txt"})
    assert response.status_code == 200, response.text
    assert response.json()["binary"] is False
    assert response.json()["text"] == "bad \ufffd char\n"


def test_local_folder_file_reads_without_a_full_walk(local_folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Two file reads walk the folder zero times: each read checks only its own path (SKY-1001)."""
    client, _ = _make_client()
    walks: list[str] = []
    visit = folder_tree._visit

    def counted_visit(folder: Path, rel: str, *args: Any) -> bool:
        """Count each top-level walk, then walk as before."""
        if not rel:
            walks.append(str(folder))
        return visit(folder, rel, *args)

    monkeypatch.setattr(folder_tree, "_visit", counted_visit)
    for file in ("src/app.py", "README.md"):
        response = client.get("/connectors/local/file", params={"path": str(local_folder), "file": file})
        assert response.status_code == 200, response.text
        assert response.json()["text"] is not None
    assert walks == []


def test_local_folder_file_serves_only_what_the_full_listing_keeps(local_folder: Path) -> None:
    """The one-path check agrees with the full walk for kept, ignored, skipped and case-changed paths."""
    (local_folder / "node_modules").mkdir()
    (local_folder / "node_modules" / "dep.js").write_text("dep\n")
    (local_folder / "venv").mkdir()
    (local_folder / "venv" / "pyvenv.cfg").write_text("home = /usr\n")
    (local_folder / "venv" / "lib.py").write_text("lib\n")
    (local_folder / "src" / ".gitignore").write_text("*.log\n")
    (local_folder / "src" / "debug.log").write_text("log\n")
    (local_folder / "src" / "nested").mkdir()
    (local_folder / "src" / "nested" / "run.log").write_text("log\n")
    (local_folder / "src" / "nested" / "keep.py").write_text("keep\n")
    (local_folder / ".DS_Store").write_bytes(b"os")
    listed, _ = folder_tree.folder_entries(local_folder, None)
    files = {str(entry["path"]) for entry in listed if entry["type"] == "file"}
    candidates = [
        *files,
        "ignored.txt",
        "IGNORED.TXT",
        "Src/App.py",
        "node_modules/dep.js",
        "venv/lib.py",
        "src/debug.log",
        "src/nested/run.log",
        ".DS_Store",
        ".env",
        "linked.txt",
        "src",
        "src/",
        "src//app.py",
        "./README.md",
    ]
    for candidate in candidates:
        assert folder_tree.is_listed_file(local_folder, candidate) is (candidate in files), candidate
    client, _ = _make_client()
    for candidate in ("IGNORED.TXT", "Src/App.py", "src/nested/run.log", "node_modules/dep.js"):
        response = client.get("/connectors/local/file", params={"path": str(local_folder), "file": candidate})
        assert response.status_code == 200, response.text
        assert response.json()["missing"] is True, candidate


@pytest.mark.parametrize(
    "file",
    [
        "../outside/secret.txt",
        "src/../../outside/secret.txt",
        "/etc/passwd",
        "C:/Windows/win.ini",
        "linked.txt",
        "linked_dir/secret.txt",
        ".env",
        ".env.local",
    ],
)
def test_local_folder_file_refuses_paths_out_of_the_folder_and_env_files(local_folder: Path, file: str) -> None:
    """``..``, absolute paths, links out of the folder and ``.env*`` files are refused, and no content leaks."""
    client, _ = _make_client()
    response = client.get("/connectors/local/file", params={"path": str(local_folder), "file": file})
    assert response.status_code == 400, response.text
    assert response.json()["code"] == "connectors.invalid_ref"
    assert "secret" not in response.text


@pytest.mark.parametrize("route", ["tree", "file"])
def test_local_folder_routes_refuse_a_bad_folder(local_folder: Path, route: str) -> None:
    """A relative, linked or missing folder is refused before any read."""
    client, _ = _make_client()
    for folder in ("project", str(local_folder.parent / "linked_root"), str(local_folder / "nowhere")):
        (local_folder.parent / "linked_root").unlink(missing_ok=True)
        (local_folder.parent / "linked_root").symlink_to(local_folder)
        response = client.get(f"/connectors/local/{route}", params={"path": folder, "file": "README.md"})
        assert response.status_code == 400, (folder, response.text)
        assert response.json()["code"] == "connectors.invalid_ref"


def test_the_not_picked_message_tells_the_user_to_pick_the_folder_again() -> None:
    """The refusal code reads as an instruction to pick the folder again (SKY-1007)."""
    assert "Pick the folder again." in t_locale("en", "local.folder_not_picked")
    assert "בחרו את התיקייה שוב" in t_locale("he", "local.folder_not_picked")


@pytest.mark.parametrize("route", ["tree", "file"])
def test_local_folder_routes_refuse_a_folder_the_user_did_not_pick(local_folder: Path, route: str) -> None:
    """A real folder that is not on the picked list, or is reached through a link out of it, is refused (SKY-1007)."""
    client, _ = _make_client()
    outside = local_folder.parent / "outside"
    (outside / "README.md").write_text("outside readme\n")
    (local_folder / "src" / "up").symlink_to(local_folder.parent)
    for folder in (str(outside), str(local_folder.parent), str(local_folder / "src" / "up" / "outside")):
        response = client.get(f"/connectors/local/{route}", params={"path": folder, "file": "README.md"})
        assert response.status_code == 400, (folder, response.text)
        assert response.json()["code"] == "local.folder_not_picked"
        assert "outside readme" not in response.text


def test_local_folder_routes_check_private_parts_from_the_picked_folder(local_folder: Path) -> None:
    """A folder named inside a private folder cannot hide that part from the checks (FL-S1, FL-S3)."""
    client, _ = _make_client()
    for parts in (
        (".git", "config"),
        (".git", "hooks", "run"),
        ("sub", ".Env.d", "keys.txt"),
        (".Trashes", "501", "old.txt"),
    ):
        private = local_folder.joinpath(*parts)
        private.parent.mkdir(parents=True, exist_ok=True)
        private.write_text("private text\n")
        for route in ("raw", "file", "tree"):
            response = client.get(
                f"/connectors/local/{route}", params={"path": str(private.parent), "file": private.name}
            )
            assert response.status_code == 400, (route, parts, response.text)
            assert response.json()["code"] == "connectors.invalid_ref"
            assert "private text" not in response.text


def test_local_folder_routes_keep_an_ignored_folder_as_the_chat_folder(local_folder: Path) -> None:
    """A gitignored folder reads only when it is the chat's folder; its private files never do (FL-S3)."""
    client, _ = _make_client()
    (local_folder / ".gitignore").write_text("build/\n")
    build = local_folder / "build"
    build.mkdir()
    (build / "report.md").write_text("output\n")
    (build / ".env").write_text("private text\n")
    for route in ("raw", "file"):
        url = f"/connectors/local/{route}"
        own = client.get(url, params={"path": str(build), "file": "report.md"})
        assert own.status_code == 200, own.text
        assert "output" in own.text
        above = client.get(url, params={"path": str(local_folder), "file": "build/report.md"})
        assert "output" not in above.text
        secret = client.get(url, params={"path": str(build), "file": ".env"})
        assert secret.status_code == 400, secret.text
    tree = client.get("/connectors/local/tree", params={"path": str(build)})
    assert tree.json()["entries"] == [{"path": "report.md", "type": "file"}]


def test_local_folder_routes_read_a_folder_below_a_picked_one(local_folder: Path) -> None:
    """A folder below the picked one keeps today's behavior (SKY-1007)."""
    client, _ = _make_client()
    tree = client.get("/connectors/local/tree", params={"path": str(local_folder / "src")})
    assert tree.status_code == 200, tree.text
    assert tree.json()["entries"] == [{"path": "app.py", "type": "file"}]
    file = client.get("/connectors/local/file", params={"path": str(local_folder / "src"), "file": "app.py"})
    assert file.status_code == 200, file.text
    assert "print('hi')" in file.text


@pytest.mark.parametrize("route", ["tree", "file"])
def test_local_folder_routes_work_only_in_local_mode(
    local_folder: Path, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    """Outside the desktop app the local routes answer ``local.not_available`` and read nothing."""
    monkeypatch.setattr(settings, "local_mode", False)
    client, _ = _make_client()
    response = client.get(f"/connectors/local/{route}", params={"path": str(local_folder), "file": "README.md"})
    assert response.status_code == 404, response.text
    assert response.json()["code"] == "local.not_available"


def test_a_generic_link_adds_and_removes_the_dataset_connection(vault_key: str, generic_oauth_off: None) -> None:  # noqa: F811
    """Add a dataset connection when the user saves Notion credentials, and delete it on disconnect."""
    client, store = _make_client()

    def api(method: str, url: str, **kwargs: Any) -> httpx.Response:
        """Serve ``/users/me`` for the workspace label."""
        return _response(200, {"bot": {"workspace_name": "Acme"}})

    with patch("core.connectors.transport.CLIENT.request", side_effect=api):
        saved = client.put("/connectors/notion/credentials", json={"fields": {"token": "ntn_secret"}})
    assert saved.status_code == 200, saved.text
    with Session(store.engine) as session:
        linked = [(row.name, row.kind) for row in session.query(McpServerConnectionModel).filter_by(username="alice")]
    client.delete("/connectors/notion")
    with Session(store.engine) as session:
        left = session.query(McpServerConnectionModel).filter_by(username="alice").count()

    assert linked == [("notion", "dataset")]
    assert left == 0


def test_a_repository_host_link_adds_no_dataset_connection(vault_key: str, generic_oauth_off: None) -> None:  # noqa: F811
    """A GitHub token serves repositories only: its data comes through the GitHub MCP preset (SKY-1321)."""
    client, store = _make_client()
    with patch("core.connectors.transport.CLIENT.request", side_effect=_github_api):
        saved = client.put("/connectors/github/credentials", json={"fields": {"token": "ghp_secret"}})
    assert saved.status_code == 200, saved.text
    with Session(store.engine) as session:
        assert session.query(McpServerConnectionModel).filter_by(username="alice").count() == 0
