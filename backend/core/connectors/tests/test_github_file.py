"""Tests for reading one repository file for the read-only code view."""

from __future__ import annotations

from typing import Any

import pytest

from ...api.errors import DomainError
from .. import github


def _serve(monkeypatch: pytest.MonkeyPatch, fetched: dict[str, Any]) -> list[tuple[Any, ...]]:
    """Make :func:`github.file_at` return ``fetched`` and record its calls.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        fetched: What the fake read returns.

    Returns:
        The argument tuples of every call.
    """
    calls: list[tuple[Any, ...]] = []

    def fake_file_at(*args: Any) -> dict[str, Any]:
        """Record the call and return the canned read.

        Args:
            *args: The positional arguments of :func:`github.file_at`.

        Returns:
            ``fetched``.
        """
        calls.append(args)
        return fetched

    monkeypatch.setattr(github, "file_at", fake_file_at)
    return calls


def _content(data: bytes) -> dict[str, Any]:
    """Build a successful read of ``data``.

    Args:
        data: The file bytes.

    Returns:
        A :func:`github.file_at` result.
    """
    return {"content": data, "size": len(data), "missing": False, "too_large": False}


def test_text_file_is_decoded(monkeypatch: pytest.MonkeyPatch) -> None:
    """A UTF-8 file comes back as text, with the cleaned path and ref passed through."""
    calls = _serve(monkeypatch, _content("print('שלום')\n".encode()))
    result = github.read_repo_file("tok", "octo/app", " abc123 ", "src/app.py/", 100)
    assert result == {
        "path": "src/app.py",
        "text": "print('שלום')\n",
        "binary": False,
        "too_large": False,
        "missing": False,
    }
    assert calls == [("tok", "octo/app", "abc123", "src/app.py", 100)]


def test_nul_byte_marks_binary(monkeypatch: pytest.MonkeyPatch) -> None:
    """Content holding a NUL byte is binary even when it decodes."""
    _serve(monkeypatch, _content(b"PK\x00\x03"))
    result = github.read_repo_file(None, "octo/app", "", "a.zip", 100)
    assert result["binary"] is True
    assert result["text"] is None


def test_invalid_utf8_marks_binary(monkeypatch: pytest.MonkeyPatch) -> None:
    """Bytes that are not UTF-8 are binary."""
    _serve(monkeypatch, _content(b"\xff\xfe\xfa"))
    result = github.read_repo_file(None, "octo/app", "", "logo.bin", 100)
    assert result["binary"] is True
    assert result["text"] is None


def test_too_large_file_has_no_text(monkeypatch: pytest.MonkeyPatch) -> None:
    """An oversized file is flagged and carries no text."""
    _serve(monkeypatch, {"content": None, "size": 500, "missing": False, "too_large": True})
    result = github.read_repo_file(None, "octo/app", "main", "big.csv", 100)
    assert result == {"path": "big.csv", "text": None, "binary": False, "too_large": True, "missing": False}


def test_missing_file_is_flagged(monkeypatch: pytest.MonkeyPatch) -> None:
    """A path with no regular file is reported missing."""
    _serve(monkeypatch, {"content": None, "size": None, "missing": True, "too_large": False})
    result = github.read_repo_file(None, "octo/app", "main", "gone.py", 100)
    assert result == {"path": "gone.py", "text": None, "binary": False, "too_large": False, "missing": True}


@pytest.mark.parametrize(
    "body",
    [{"type": "symlink", "target": "../x"}, {"type": "submodule"}, [{"type": "file"}]],
    ids=["link", "sub", "dir"],
)
def test_a_path_that_is_not_a_file_differs_from_no_path(monkeypatch: pytest.MonkeyPatch, body: Any) -> None:
    """A link, submodule or folder stays missing for the code view, and a caller can tell it from an absent path."""
    monkeypatch.setattr(github, "get_json", lambda *_args, **_kwargs: body)
    found = github.file_at(None, "octo/app", "main", ".mcp.json", 100)
    assert found == {"content": None, "size": None, "missing": True, "too_large": False, "not_a_file": True}

    def absent(*_args: Any, **_kwargs: Any) -> Any:
        """Answer as GitHub does for an absent path.

        Raises:
            DomainError: Always.
        """
        raise DomainError("connectors.not_found", status=404)

    monkeypatch.setattr(github, "get_json", absent)
    assert "not_a_file" not in github.file_at(None, "octo/app", "main", ".mcp.json", 100)


_ABSENT = object()


def _tree(monkeypatch: pytest.MonkeyPatch, answers: dict[str, Any]) -> None:
    """Answer the contents API from a map of paths.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        answers: The reply of each path; an exception is raised, and a path that is not here is absent.
    """

    def get(url: str, **_more: Any) -> Any:
        """Answer one read.

        Args:
            url: The address.
            **_more: Unused.

        Returns:
            The reply.

        Raises:
            DomainError: As the map says.
        """
        answer = answers.get(url.partition("/contents/")[2], _ABSENT)
        if answer is _ABSENT:
            raise DomainError("connectors.not_found", status=404)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(github, "get_json", get)


@pytest.mark.parametrize(
    ("answers", "found"),
    [
        ({"": []}, False),
        ({"": [], "a": []}, False),
        ({"": [], "a": [], "a/b": []}, False),
        ({"": [], "a": {"type": "symlink"}}, True),
        ({"": [], "a": {"type": "submodule"}}, True),
        ({"": [], "a": {"type": "file"}}, True),
        ({"": [], "a": [], "a/b": {"type": "symlink"}}, True),
        ({"": [], "a": [], "a/b": [], "a/b/c.json": {"type": "symlink"}}, True),
        ({"": [], "a": [], "a/b": [], "a/b/c.json": None}, True),
    ],
    ids=["no a", "no b", "no file", "link", "submodule", "file", "inner link", "file link", "null"],
)
def test_a_path_behind_a_link_differs_from_no_path(
    monkeypatch: pytest.MonkeyPatch, answers: dict[str, Any], found: bool
) -> None:
    """GitHub says "not found" for both, so the entry of each folder above the file decides."""
    _tree(monkeypatch, answers)
    result = github.config_file_at(None, "octo/app", "c0", "a/b/c.json", 100)
    assert result["missing"] is True
    assert result.get("not_a_file", False) is found


@pytest.mark.parametrize(
    "answers",
    [
        {},
        {"": {"type": "dir"}},
        {"": []} | {"a": None},
        {"": []} | {"a": {"message": "try later"}},
        {"": []} | {"a": DomainError("connectors.provider_error", status=502)},
        {"": []} | {"a": DomainError("connectors.rate_limited", status=429)},
    ],
    ids=["no access", "odd root", "null", "odd folder", "outage", "limit"],
)
def test_an_answer_that_proves_nothing_is_no_missing_file(
    monkeypatch: pytest.MonkeyPatch, answers: dict[str, Any]
) -> None:
    """A lost access or a broken reply must not look like a repository without the file."""
    _tree(monkeypatch, answers)
    with pytest.raises(DomainError):
        github.config_file_at(None, "octo/app", "c0", "a/b/c.json", 100)


def test_a_file_that_is_there_needs_one_read(monkeypatch: pytest.MonkeyPatch) -> None:
    """The folders are read only for a missing file."""
    _tree(monkeypatch, {"a/c.json": {"type": "file", "size": 2, "encoding": "base64", "content": "e30="}})
    assert github.config_file_at(None, "octo/app", "c0", "a/c.json", 100)["content"] == b"{}"


@pytest.mark.parametrize(
    "path",
    [
        "",
        "   ",
        "/etc/passwd",
        "../secret",
        "src/../../x",
        "a//b",
        "./a",
        ".git/config",
        ".GIT/HEAD",
        "C:/x",
        "a" * 1025,
    ],
)
def test_bad_paths_are_refused_before_any_read(monkeypatch: pytest.MonkeyPatch, path: str) -> None:
    """Empty, absolute, escaping, ``.git`` and overlong paths raise ``invalid_ref`` without reading."""
    calls = _serve(monkeypatch, _content(b"x"))
    with pytest.raises(DomainError) as raised:
        github.read_repo_file(None, "octo/app", "main", path, 100)
    assert raised.value.code == "connectors.invalid_ref"
    assert raised.value.status_code == 400
    assert calls == []


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (
            [
                {"type": "dir", "name": "ship"},
                {"type": "file", "name": "README.md"},
                {"type": "symlink", "name": "linked"},
                {"type": "dir"},
            ],
            ["ship"],
        ),
        ({"type": "file", "name": "skills"}, []),
    ],
)
def test_folder_names_lists_only_real_folders(monkeypatch: pytest.MonkeyPatch, body: Any, expected: list[str]) -> None:
    """Files and links are left out, and a path that is a file has no folders."""
    calls: list[tuple[str, dict[str, Any]]] = []

    def get_json(url: str, **options: Any) -> Any:
        """Record the call and return the canned listing.

        Args:
            url: The endpoint.
            **options: The request's options.

        Returns:
            ``body``.
        """
        calls.append((url, options["params"]))
        return body

    monkeypatch.setattr(github, "get_json", get_json)
    assert github.folder_names("tok", "octo/app", "abc123", ".claude/skills") == expected
    [(url, params)] = calls
    assert url.endswith("/repos/octo/app/contents/.claude/skills")
    assert params == {"ref": "abc123"}
