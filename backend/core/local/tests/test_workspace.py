"""Tests for the local clone of a repository (SKY-873): clone once, never sync, never overwrite."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from ...connectors.github_repo import RepoFetchError
from ...tests.windows_paths import make_server_link
from .. import clones, git_access, workspace
from ..clones import WorkspaceError, clone_folder


@pytest.fixture(autouse=True)
def _no_user_git_config(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the developer's own git config out of the git commands.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


def _git(cwd: Path, *argv: str) -> str:
    """Run git in a folder and return its output.

    Args:
        cwd: The folder.
        *argv: The git arguments.

    Returns:
        The standard output, stripped.
    """
    environment = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com"}
    environment |= {"GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}
    return subprocess.run(
        ["git", *argv], cwd=cwd, env=environment, check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def origin(tmp_path: Path) -> Path:
    """Build a bare fixture repository with a ``main`` and a ``feature`` branch.

    Args:
        tmp_path: Temp folder.

    Returns:
        The bare repository.
    """
    work = tmp_path / "work"
    work.mkdir()
    _git(work, "init", "--quiet", "--initial-branch=main")
    (work / "app.py").write_text("print('main')\n")
    _git(work, "add", ".")
    _git(work, "commit", "--quiet", "-m", "main")
    _git(work, "checkout", "--quiet", "-b", "feature")
    (work / "app.py").write_text("print('feature')\n")
    _git(work, "commit", "--quiet", "-am", "feature")
    _git(work, "checkout", "--quiet", "main")
    bare = tmp_path / "origin.git"
    _git(tmp_path, "clone", "--quiet", "--bare", str(work), str(bare))
    return bare


@pytest.fixture
def mac_git(origin: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Clone with the real credential-helper settings, with github.com moved to the fixture repository.

    Args:
        origin: The fixture repository.
        monkeypatch: Pytest monkeypatch.

    Returns:
        The repositories each ``host_remote_and_env`` call named, so a test can see that git ran.
    """
    calls: list[str] = []
    real = git_access.host_remote_and_env

    def _remote(method: git_access.GitMethod, repository: str) -> tuple[str, dict[str, str]]:
        """Give the real remote and environment, with one rule that sends the remote to the fixture.

        Args:
            method: The method.
            repository: ``owner/name``.

        Returns:
            The real remote and the environment with the extra rule.
        """
        calls.append(repository)
        remote, environment = real(method, repository)
        count = int(environment["GIT_CONFIG_COUNT"])
        environment[f"GIT_CONFIG_KEY_{count}"] = f"url.{origin}.insteadOf"
        environment[f"GIT_CONFIG_VALUE_{count}"] = remote
        environment["GIT_CONFIG_COUNT"] = str(count + 1)
        return remote, environment

    monkeypatch.setattr(git_access, "method_for", lambda provider: "credential_helper")
    monkeypatch.setattr(git_access, "host_remote_and_env", _remote)
    return calls


def test_the_first_call_clones_the_picked_branch_under_the_state_folder(
    tmp_path: Path, origin: Path, mac_git: list[str]
) -> None:
    """The clone is at ``clones/<owner>/<name>`` and its HEAD is the picked branch's head."""
    folder, created = workspace.ensure_clone(str(tmp_path / "state"), "Acme/App", "feature")

    assert (folder, created) == (tmp_path / "state" / "clones" / "acme" / "app", True)
    assert _git(folder, "rev-parse", "HEAD") == _git(origin, "rev-parse", "feature")
    assert _git(folder, "branch", "--show-current") == "feature"
    assert workspace.existing_clone(str(tmp_path / "state"), "acme/app") == folder
    assert [entry.name for entry in folder.parent.iterdir()] == ["app"]


def test_no_branch_clones_the_default_branch(tmp_path: Path, origin: Path, mac_git: list[str]) -> None:
    """Without a branch, the clone checks out the repository's default branch."""
    folder, _ = workspace.ensure_clone(str(tmp_path), "acme/app")

    assert _git(folder, "branch", "--show-current") == "main"


def test_a_second_call_keeps_the_users_edits_and_commits_and_runs_no_git(
    tmp_path: Path, origin: Path, mac_git: list[str]
) -> None:
    """The second call returns the same folder; edits, local commits and the branch stay, and nothing syncs."""
    folder, _ = workspace.ensure_clone(str(tmp_path), "acme/app", "main")
    (folder / "app.py").write_text("print('mine')\n")
    _git(folder, "commit", "--quiet", "-am", "local only")
    local_head = _git(folder, "rev-parse", "HEAD")
    (folder / "app.py").write_text("print('not committed')\n")
    # The remote moves on; the clone must not take it.
    work = tmp_path / "other"
    _git(tmp_path, "clone", "--quiet", str(origin), str(work))
    (work / "new.txt").write_text("new\n")
    _git(work, "add", ".")
    _git(work, "commit", "--quiet", "-m", "remote")
    _git(work, "push", "--quiet", "origin", "main")

    again, created = workspace.ensure_clone(str(tmp_path), "ACME/app", "feature")

    assert (again, created) == (folder, False)
    assert mac_git == ["acme/app"]
    assert _git(folder, "rev-parse", "HEAD") == local_head
    assert _git(folder, "branch", "--show-current") == "main"
    assert (folder / "app.py").read_text() == "print('not committed')\n"
    assert not (folder / "new.txt").exists()


def test_skynet_never_pushes_but_the_user_can(tmp_path: Path, origin: Path, mac_git: list[str]) -> None:
    """A clone and a second call leave the remote as it was; a push the user runs reaches it."""
    before = _git(origin, "for-each-ref")
    folder, _ = workspace.ensure_clone(str(tmp_path), "acme/app", "main")
    (folder / "app.py").write_text("print('mine')\n")
    _git(folder, "commit", "--quiet", "-am", "mine")
    workspace.ensure_clone(str(tmp_path), "acme/app")
    assert _git(origin, "for-each-ref") == before

    # The fixture's url rule is not in the folder, so the user's push names the fixture itself.
    _git(folder, "push", "--quiet", str(origin), "main")

    assert _git(origin, "rev-parse", "main") == _git(folder, "rev-parse", "HEAD")


def test_the_folder_holds_no_credential_and_no_skynet_setting(tmp_path: Path, mac_git: list[str]) -> None:
    """The folder's git config has the plain github.com remote and none of the clone's environment settings."""
    folder, _ = workspace.ensure_clone(str(tmp_path), "acme/app")
    config = (folder / ".git" / "config").read_text()

    assert _git(folder, "remote", "get-url", "origin") == "https://github.com/acme/app.git"
    for setting in ("insteadOf", "hooksPath", "pushurl", "lfs", "protocol", "credential", "@github.com"):
        assert setting not in config


def test_the_gh_method_names_the_gh_helper_and_no_token(
    tmp_path: Path, origin: Path, mac_git: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the gh method, the folder's helper is ``gh auth git-credential``, so the user's push uses that login."""
    monkeypatch.setattr(git_access, "method_for", lambda provider: "gh")
    monkeypatch.setattr(git_access, "_gh_path", lambda: "/opt/homebrew/bin/gh")

    folder, _ = workspace.ensure_clone(str(tmp_path), "acme/app")

    helpers = _git(folder, "config", "--null", "--get-all", "credential.https://github.com.helper").split("\0")
    assert helpers == ["", "!/opt/homebrew/bin/gh auth git-credential", ""]
    assert "@github.com" not in (folder / ".git" / "config").read_text()


def test_a_folder_with_other_files_is_never_changed(tmp_path: Path, mac_git: list[str]) -> None:
    """A non-empty folder at the clone's place stops the clone, and its files stay."""
    folder = workspace.clone_folder(str(tmp_path), "acme/app")
    folder.mkdir(parents=True)
    (folder / "notes.txt").write_text("keep me\n")

    with pytest.raises(workspace.WorkspaceError, match="not a clone"):
        workspace.ensure_clone(str(tmp_path), "acme/app")

    assert [entry.name for entry in folder.iterdir()] == ["notes.txt"]
    assert (folder / "notes.txt").read_text() == "keep me\n"
    assert mac_git == []


def test_a_link_at_the_clone_place_is_never_followed(tmp_path: Path, mac_git: list[str]) -> None:
    """A symbolic link at the clone's place stops the clone, also when it points at an empty folder."""
    target = tmp_path / "elsewhere"
    target.mkdir()
    folder = workspace.clone_folder(str(tmp_path / "state"), "acme/app")
    folder.parent.mkdir(parents=True)
    folder.symlink_to(target)

    with pytest.raises(workspace.WorkspaceError):
        workspace.ensure_clone(str(tmp_path / "state"), "acme/app")

    assert list(target.iterdir()) == []


def test_an_empty_folder_takes_the_clone(tmp_path: Path, mac_git: list[str]) -> None:
    """An empty folder at the clone's place holds nothing to lose, so the clone goes there."""
    folder = workspace.clone_folder(str(tmp_path), "acme/app")
    folder.mkdir(parents=True)

    assert workspace.ensure_clone(str(tmp_path), "acme/app") == (folder, True)
    assert (folder / "app.py").exists()


def test_a_failed_clone_leaves_nothing(tmp_path: Path, mac_git: list[str]) -> None:
    """A branch the remote does not have fails the clone and leaves no folder and no scratch copy."""
    with pytest.raises(RepoFetchError, match="git clone failed"):
        workspace.ensure_clone(str(tmp_path), "acme/app", "missing")

    assert workspace.existing_clone(str(tmp_path), "acme/app") is None
    assert list((tmp_path / "clones" / "acme").iterdir()) == []


def test_a_half_clone_of_a_stopped_app_goes_away(tmp_path: Path, mac_git: list[str]) -> None:
    """The app can end in the middle of a clone. The next try removes the rest, and no other folder."""
    owner = tmp_path / "clones" / "acme"
    half, other = owner / ".app.clone-a1b2_c3d" / "app", owner / ".app2.clone-a1b2_c3d" / "app2"
    # A repository can have such a name, and its clone has a ".git" of its own.
    named = owner / ".app.clone-backup00"
    for folder in (half, other, named):
        (folder / ".git").mkdir(parents=True)

    folder, created = workspace.ensure_clone(str(tmp_path), "acme/app")

    assert (created, (folder / "app.py").exists()) == (True, True)
    assert sorted(entry.name for entry in owner.iterdir()) == [".app.clone-backup00", ".app2.clone-a1b2_c3d", "app"]


@pytest.mark.parametrize("repository", ["acme/..", "../app", "./app", "acme", "acme/app/x", "acme/a b"])
def test_names_outside_owner_name_are_refused(tmp_path: Path, mac_git: list[str], repository: str) -> None:
    """A name that is not ``owner/name`` never makes a folder."""
    with pytest.raises(workspace.WorkspaceError):
        workspace.ensure_clone(str(tmp_path), repository)

    assert not (tmp_path / "clones").exists()


def test_a_branch_that_looks_like_an_option_is_refused(tmp_path: Path, mac_git: list[str]) -> None:
    """A branch that starts with ``-`` never reaches git."""
    with pytest.raises(workspace.WorkspaceError):
        workspace.ensure_clone(str(tmp_path), "acme/app", "--upload-pack=touch /tmp/x")

    assert mac_git == []


def test_outside_local_mode_nothing_clones(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Without the Mac's git access, the clone stops before git runs."""
    monkeypatch.setattr(git_access, "method_for", lambda provider: None)

    with pytest.raises(RepoFetchError, match="desktop app"):
        workspace.ensure_clone(str(tmp_path), "acme/app")


def test_an_empty_state_folder_is_refused() -> None:
    """With no state folder, there is no place for clones."""
    with pytest.raises(workspace.WorkspaceError):
        workspace.clone_folder("", "acme/app")


@pytest.fixture
def lfs_origin(tmp_path: Path, origin: Path, monkeypatch: pytest.MonkeyPatch) -> bytes:
    """Add a Git LFS file to the fixture repository, with the fixture as the only LFS endpoint.

    Args:
        tmp_path: Temp folder.
        origin: The fixture repository; it also stores the LFS objects.
        monkeypatch: Pytest monkeypatch.

    Returns:
        The LFS file's content.
    """
    endpoint = origin.as_uri()
    work = tmp_path / "lfs-work"
    _git(tmp_path, "clone", "--quiet", str(origin), str(work))
    _git(work, "lfs", "install", "--local")
    _git(work, "lfs", "track", "*.bin")
    content = b"\x00lfs content\n" * 64
    (work / "model.bin").write_bytes(content)
    _git(work, "add", ".")
    _git(work, "commit", "--quiet", "-m", "lfs")
    _git(work, "-c", f"lfs.url={endpoint}", "push", "--quiet", "origin", "main")
    monkeypatch.setattr(git_access, "lfs_url", lambda method, repository: endpoint)
    return content


def test_a_clone_downloads_the_git_lfs_content(tmp_path: Path, lfs_origin: bytes, mac_git: list[str]) -> None:
    """The clone holds the LFS files' content, not their pointer files."""
    folder, _ = workspace.ensure_clone(str(tmp_path / "state"), "acme/app")

    assert (folder / "model.bin").read_bytes() == lfs_origin


def test_an_lfs_clone_is_clean_without_a_global_lfs_filter(
    tmp_path: Path, lfs_origin: bytes, mac_git: list[str]
) -> None:
    """With no LFS filter in the user's git config (the autouse fixture), no LFS file shows as changed."""
    folder, _ = workspace.ensure_clone(str(tmp_path / "state"), "acme/app")

    assert _git(folder, "status", "--porcelain") == ""
    assert (folder / ".git" / "hooks" / "pre-push").is_file()


@pytest.mark.parametrize("existing_hook", [False, True])
def test_an_lfs_clone_keeps_its_hooks_out_of_a_global_hooks_folder(
    tmp_path: Path,
    lfs_origin: bytes,
    mac_git: list[str],
    monkeypatch: pytest.MonkeyPatch,
    existing_hook: bool,
) -> None:
    """With a global core.hooksPath, the LFS hooks go into the clone, and the shared folder does not change.

    Args:
        tmp_path: Temp folder.
        lfs_origin: The LFS fixture repository's file content.
        mac_git: The recorded Mac git calls.
        monkeypatch: Pytest monkeypatch.
        existing_hook: Whether the shared hooks folder already has a pre-push hook.
    """
    shared = tmp_path / "shared-hooks"
    shared.mkdir()
    if existing_hook:
        (shared / "pre-push").write_text("#!/bin/sh\nexit 0\n")
    config = tmp_path / "global.gitconfig"
    config.write_text(f"[core]\n\thooksPath = {shared}\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    before = {path.name: path.read_bytes() for path in shared.iterdir()}

    folder, _ = workspace.ensure_clone(str(tmp_path / "state"), "acme/app")

    assert (folder / "model.bin").read_bytes() == lfs_origin
    assert (folder / ".git" / "hooks" / "pre-push").is_file()
    assert {path.name: path.read_bytes() for path in shared.iterdir()} == before


def test_a_hostile_lfsconfig_cannot_move_the_clones_lfs_endpoint(
    tmp_path: Path, lfs_origin: bytes, mac_git: list[str]
) -> None:
    """The clone's own config pins the LFS endpoint, so a checked-out `.lfsconfig` cannot pick a host."""
    folder, _ = workspace.ensure_clone(str(tmp_path / "state"), "acme/app")
    evil = "https://evil.example/lfs"
    (folder / ".lfsconfig").write_text(
        f'[lfs]\n\turl = {evil}\n\tpushurl = {evil}\n[remote "origin"]\n\tlfsurl = {evil}\n'
    )

    environment = _git(folder, "lfs", "env")

    assert "evil.example" not in environment
    endpoint = git_access.lfs_url("credential_helper", "acme/app")
    assert f"Endpoint={endpoint}" in environment


def test_an_lfs_clone_without_git_lfs_leaves_no_folder(
    tmp_path: Path, lfs_origin: bytes, mac_git: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no Git LFS on the Mac, the clone fails and leaves no folder of pointer files."""
    monkeypatch.setattr(workspace.shutil, "which", lambda name: None)

    with pytest.raises(RepoFetchError, match="Git LFS"):
        workspace.ensure_clone(str(tmp_path / "state"), "acme/app")
    assert not workspace.clone_folder(str(tmp_path / "state"), "acme/app").exists()


@pytest.mark.windows
@pytest.mark.parametrize("name", ["", ".."])
def test_a_clone_folder_behind_a_link_to_a_server_is_refused_before_a_look(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """Refuse the place, because a look would send the user's login to the server.

    Args:
        tmp_path: Temp folder.
        monkeypatch: Pytest monkeypatch.
        name: The part that is the link: the clone's folder or the one above it.
    """
    link = Path(os.path.normpath(clone_folder(str(tmp_path), "acme/app") / name))
    link.parent.mkdir(parents=True)
    make_server_link(monkeypatch, link, workspace, clones)
    with pytest.raises(WorkspaceError, match="leads to another place"):
        workspace.ensure_clone(str(tmp_path), "acme/app")
