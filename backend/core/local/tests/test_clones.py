"""Tests for runs from the Mac app's local clone (SKY-875): pick, read, pack and publish from the disk."""

from __future__ import annotations

import os
import subprocess
import tarfile
from pathlib import Path

import pytest

from ... import safe_paths
from ...config import settings
from ...connectors.github_publish import RepoPublishError, push_candidates
from ...connectors.github_repo import RepoFetchError, clone_snapshot
from ...tests.windows_paths import act_as_junction, make_junction, make_server_link, on_windows
from .. import clones, git_access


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
def mac(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path | str]:
    """Make a stand-in GitHub repository and the Mac app's clone of it with one commit that is not pushed.

    The clone also holds an edit that is not committed, which no run may see.

    Args:
        tmp_path: Temp folder; it is also the local state folder.
        monkeypatch: Pytest monkeypatch.

    Returns:
        The ``origin`` and ``clone`` folders and the ``local`` (not pushed) commit.
    """
    work = tmp_path / "work"
    work.mkdir()
    _git(work, "init", "--quiet", "--initial-branch=main")
    (work / "app.py").write_text("print('github')\n")
    _git(work, "add", ".")
    _git(work, "commit", "--quiet", "-m", "github")
    origin = tmp_path / "origin.git"
    _git(tmp_path, "clone", "--quiet", "--bare", str(work), str(origin))
    clone = clones.clone_folder(str(tmp_path), "Acme/App")
    clone.parent.mkdir(parents=True)
    _git(tmp_path, "clone", "--quiet", str(origin), str(clone))
    _git(clone, "checkout", "--quiet", "-b", "local-work")
    (clone / "app.py").write_text("print('local')\n")
    _git(clone, "commit", "--quiet", "-am", "not pushed")
    local = _git(clone, "rev-parse", "HEAD")
    (clone / "app.py").write_text("print('not committed')\n")
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    monkeypatch.setattr(git_access, "_COPIES", {})
    copies = tmp_path / "copies"
    copies.mkdir()
    monkeypatch.setattr(git_access, "_COPIES_ROOT", [copies])
    return {"origin": origin, "clone": clone, "local": local}


def test_git_reads_the_clone_once_it_exists(mac: dict[str, Path | str], monkeypatch: pytest.MonkeyPatch) -> None:
    """Every method reads the clone; without a clone, or outside local mode, the remote stays github.com."""
    for method in git_access.METHODS:
        monkeypatch.setattr(git_access, "_gh_path", lambda: "/opt/homebrew/bin/gh")
        assert git_access.remote_and_env(method, "acme/app")[0] == str(mac["clone"])
        assert git_access.host_remote_and_env(method, "acme/app")[0] == str(mac["clone"])
    assert git_access.remote_and_env("credential_helper", "acme/other")[0] == "https://github.com/acme/other.git"
    monkeypatch.setattr(settings, "local_mode", False)
    assert git_access.remote_and_env("credential_helper", "acme/app")[0] == "https://github.com/acme/app.git"


def test_the_clone_settings_use_only_remote_names_that_git_accepts(mac: dict[str, Path | str]) -> None:
    """Git rejects a remote name that is a path, with a warning; every setting names the push remote "origin"."""
    remote, environment = git_access.host_remote_and_env("credential_helper", "acme/app")
    keys = [environment[f"GIT_CONFIG_KEY_{index}"] for index in range(int(environment["GIT_CONFIG_COUNT"]))]

    read = subprocess.run(
        ["git", "ls-remote", remote, "refs/heads/local-work"],
        env={**os.environ, **environment},
        capture_output=True,
        text=True,
        check=True,
    )

    assert {key for key in keys if key.startswith("remote.")} == {
        "remote.origin.uploadpack",
        "remote.origin.receivepack",
        "remote.origin.pushurl",
    }
    assert read.stdout.split()[0] == mac["local"]
    assert read.stderr == ""


def test_the_picker_lists_and_pins_the_clones_branches(mac: dict[str, Path | str]) -> None:
    """The branch list and the pin come from the clone, so a branch that is not pushed counts."""
    listed = git_access.list_branches("credential_helper", "acme/app")

    assert listed == {"default_branch": "local-work", "branches": ["local-work", "main"]}
    assert git_access.resolve_commit("credential_helper", "acme/app", "local-work") == mac["local"]
    assert git_access.pin("credential_helper", "acme/app", None) == mac["local"]


def test_reads_see_the_commit_and_not_the_edit_that_is_not_committed(mac: dict[str, Path | str]) -> None:
    """The run's file view reads the picked commit from the clone; a working-tree edit stays out."""
    commit = str(mac["local"])

    read = git_access.file_at("credential_helper", "acme/app", commit, "app.py", 1000)

    assert read["content"] == b"print('local')\n"
    assert git_access.tree_entries("credential_helper", "acme/app", commit)["entries"] == [
        {"path": "app.py", "type": "file"}
    ]


def test_the_run_checkout_packs_the_picked_commit_from_the_clone(mac: dict[str, Path | str], tmp_path: Path) -> None:
    """``clone_snapshot`` with the Mac's settings packs the commit that is not pushed, with no ``.git``."""
    remote, environment = git_access.remote_and_env("credential_helper", "acme/app")
    workdir = tmp_path / "stage"
    workdir.mkdir()

    snapshot = clone_snapshot(
        str(mac["local"]),
        workdir,
        remote,
        environment,
        lfs_url=git_access.lfs_url("credential_helper", "acme/app"),
        allow_local_submodules=False,
        github_submodules_only=True,
    )

    with tarfile.open(snapshot.archive) as archive:
        names = archive.getnames()
        member = next(name for name in names if name.endswith("app.py"))
        extracted = archive.extractfile(member)
        assert extracted is not None
        assert extracted.read() == b"print('local')\n"
    assert snapshot.commit == mac["local"]
    assert not any(part == ".git" for name in names for part in Path(name).parts)


@pytest.mark.parametrize("url", ["https://github.com/Acme/lib.git", "../lib.git"])
def test_the_run_checkout_takes_the_owners_submodules_from_github(
    mac: dict[str, Path | str], tmp_path: Path, url: str
) -> None:
    """A submodule of the repository's owner passes the owner check, and a relative one resolves on github.com."""
    lib = tmp_path / "lib"
    lib.mkdir()
    _git(lib, "init", "--quiet", "--initial-branch=main")
    (lib / "lib.py").write_text("LIB = 1\n")
    _git(lib, "add", ".")
    _git(lib, "commit", "--quiet", "-m", "lib")
    clone = Path(mac["clone"])
    (clone / ".gitmodules").write_text(f'[submodule "lib"]\n\tpath = lib\n\turl = {url}\n')
    _git(clone, "add", ".gitmodules")
    _git(clone, "update-index", "--add", "--cacheinfo", f"160000,{_git(lib, 'rev-parse', 'HEAD')},lib")
    _git(clone, "commit", "--quiet", "-m", "submodule")
    commit = _git(clone, "rev-parse", "HEAD")
    remote, environment = git_access.remote_and_env("credential_helper", "Acme/App")
    # Stand in for github.com: the submodule URL that the checks allow goes to the local fixture.
    count = int(environment["GIT_CONFIG_COUNT"])
    environment |= {
        "GIT_CONFIG_COUNT": str(count + 1),
        f"GIT_CONFIG_KEY_{count}": f"url.{lib}.insteadOf",
        f"GIT_CONFIG_VALUE_{count}": "https://github.com/Acme/lib.git",
    }
    workdir = tmp_path / "stage"
    workdir.mkdir()

    snapshot = clone_snapshot(
        commit,
        workdir,
        remote,
        environment,
        lfs_url=None,
        allow_local_submodules=True,
        github_submodules_only=True,
        github_repository="Acme/App",
    )

    with tarfile.open(snapshot.archive) as archive:
        assert any(name.endswith("lib/lib.py") for name in archive.getnames())


def test_an_ssh_run_checkout_fetches_a_submodule_commit_with_githubs_own_upload_pack(
    mac: dict[str, Path | str], tmp_path: Path
) -> None:
    """The clone's upload-pack override stays out of the submodule step, which reads github.com over ssh."""
    lib = tmp_path / "github" / "Acme" / "lib.git"
    work = tmp_path / "lib-work"
    work.mkdir()
    _git(work, "init", "--quiet", "--initial-branch=main")
    (work / "lib.py").write_text("LIB = 1\n")
    _git(work, "add", ".")
    _git(work, "commit", "--quiet", "-m", "lib")
    (work / "lib.py").write_text("LIB = 2\n")
    _git(work, "commit", "--quiet", "-am", "on no branch")
    pinned = _git(work, "rev-parse", "HEAD")
    _git(work, "reset", "--quiet", "--hard", "HEAD~1")
    lib.parent.mkdir(parents=True)
    _git(tmp_path, "init", "--quiet", "--bare", str(lib))
    _git(lib, "config", "uploadpack.allowAnySHA1InWant", "true")
    _git(work, "push", "--quiet", str(lib), "main", f"{pinned}:refs/hidden/pinned")
    clone = Path(mac["clone"])
    (clone / ".gitmodules").write_text('[submodule "lib"]\n\tpath = lib\n\turl = https://github.com/Acme/lib.git\n')
    _git(clone, "add", ".gitmodules")
    _git(clone, "update-index", "--add", "--cacheinfo", f"160000,{pinned},lib")
    _git(clone, "commit", "--quiet", "-m", "submodule")
    commit = _git(clone, "rev-parse", "HEAD")
    # Stand in for github.com over ssh: like GitHub, it runs only a plain git-upload-pack.
    ssh = tmp_path / "fake-ssh"
    ssh.write_text(
        "#!/bin/sh\n"
        "for last; do :; done\n"
        'case "$last" in "git-upload-pack \'"*) ;; *) echo "refused: $last" >&2; exit 1;; esac\n'
        f'path=$(printf %s "$last" | sed "s/^git-upload-pack \'//; s/\'$//"); exec git-upload-pack "{tmp_path}/github/$path"\n'
    )
    ssh.chmod(0o755)
    remote, environment = git_access.remote_and_env("ssh", "Acme/App")
    environment["GIT_SSH_COMMAND"] = str(ssh)
    workdir = tmp_path / "stage"
    workdir.mkdir()

    snapshot = clone_snapshot(
        commit,
        workdir,
        remote,
        environment,
        lfs_url=None,
        allow_local_submodules=True,
        github_submodules_only=True,
        github_repository="Acme/App",
    )

    with tarfile.open(snapshot.archive) as archive:
        member = next(name for name in archive.getnames() if name.endswith("lib/lib.py"))
        extracted = archive.extractfile(member)
        assert extracted is not None
        assert extracted.read() == b"LIB = 2\n"


def test_a_commit_the_clone_does_not_have_fails_with_the_advice(mac: dict[str, Path | str], tmp_path: Path) -> None:
    """A pin that is in neither the clone nor its history fails; nothing reaches github.com."""
    remote, environment = git_access.remote_and_env("credential_helper", "acme/app")
    workdir = tmp_path / "stage"
    workdir.mkdir()

    with pytest.raises(RepoFetchError):
        clone_snapshot("d" * 40, workdir, remote, environment, lfs_url=None)


def test_result_branches_go_into_the_clone_and_github_does_not_change(mac: dict[str, Path | str]) -> None:
    """The run's branches appear in the clone; the user's branch, edit and the remote stay as they were."""
    before = _git(Path(mac["origin"]), "for-each-ref")
    remote, environment = git_access.host_remote_and_env("credential_helper", "acme/app")
    patch = "diff --git a/new.txt b/new.txt\nnew file mode 100644\n--- /dev/null\n+++ b/new.txt\n@@ -0,0 +1 @@\n+v1\n"

    pushed = push_candidates(
        "acme/app", str(mac["local"]), [("v1", patch)], "v1", None, remote=remote, git_env=environment
    )

    clone = Path(mac["clone"])
    assert set(pushed) == {"skynet/candidate-v1", "skynet/best"}
    assert _git(clone, "rev-parse", "skynet/best") == pushed["skynet/best"]
    assert _git(clone, "rev-parse", "skynet/best~1") == mac["local"]
    assert _git(clone, "branch", "--show-current") == "local-work"
    assert (clone / "app.py").read_text() == "print('not committed')\n"
    assert _git(Path(mac["origin"]), "for-each-ref") == before
    config = (clone / ".git" / "config").read_text()
    assert "pushurl" not in config
    assert "hooksPath" not in config


def test_candidate_branches_land_while_the_user_has_the_best_branch_checked_out(
    mac: dict[str, Path | str],
) -> None:
    """The clone refuses to move its checked-out ``skynet/best``; the candidate branches still go in."""
    clone = Path(mac["clone"])
    _git(clone, "checkout", "--quiet", "-b", "skynet/best")
    remote, environment = git_access.host_remote_and_env("credential_helper", "acme/app")
    patch = "diff --git a/new.txt b/new.txt\nnew file mode 100644\n--- /dev/null\n+++ b/new.txt\n@@ -0,0 +1 @@\n+v1\n"

    with pytest.raises(RepoPublishError, match="candidate branches are pushed, but skynet/best could not move"):
        push_candidates("acme/app", str(mac["local"]), [("v1", patch)], "v1", None, remote=remote, git_env=environment)

    assert _git(clone, "rev-parse", "skynet/candidate-v1~1") == mac["local"]
    assert _git(clone, "rev-parse", "skynet/best") == mac["local"]
    assert _git(clone, "branch", "--show-current") == "skynet/best"
    assert (clone / "app.py").read_text() == "print('not committed')\n"


def _hook(clone: Path, name: str, marker: Path) -> None:
    """Put an executable hook into the clone that writes a marker file when it runs.

    Args:
        clone: The clone folder.
        name: The hook name.
        marker: The file the hook writes.
    """
    hook = clone / ".git" / "hooks" / name
    hook.write_text(f"#!/bin/sh\necho {name} >> '{marker}'\n")
    hook.chmod(0o755)


def test_a_push_into_the_clone_starts_none_of_its_hooks(mac: dict[str, Path | str], tmp_path: Path) -> None:
    """The run's push into the clone runs no hook of the clone on the host, and leaves its files alone."""
    clone = Path(mac["clone"])
    marker = tmp_path / "hooks-ran"
    for name in ("pre-receive", "update", "post-receive", "post-update", "reference-transaction"):
        _hook(clone, name, marker)
    _git(clone, "config", "receive.denyCurrentBranch", "updateInstead")
    remote, environment = git_access.host_remote_and_env("credential_helper", "acme/app")
    patch = "diff --git a/new.txt b/new.txt\nnew file mode 100644\n--- /dev/null\n+++ b/new.txt\n@@ -0,0 +1 @@\n+v1\n"

    push_candidates("acme/app", str(mac["local"]), [("v1", patch)], "v1", None, remote=remote, git_env=environment)

    assert not marker.exists()
    assert _git(clone, "rev-parse", "--verify", "skynet/best")
    assert not (clone / "new.txt").exists()


def test_reads_from_the_clone_start_none_of_its_hooks(mac: dict[str, Path | str], tmp_path: Path) -> None:
    """The picker, the reads and the checkout archive run no hook of the clone."""
    clone = Path(mac["clone"])
    marker = tmp_path / "hooks-ran"
    for name in ("reference-transaction", "post-checkout", "pre-auto-gc"):
        _hook(clone, name, marker)

    git_access.list_branches("credential_helper", "acme/app")
    git_access.file_at("credential_helper", "acme/app", str(mac["local"]), "app.py", 1000)
    git_access.checkout_archive("credential_helper", "acme/app", str(mac["local"]), 10**7)

    assert not marker.exists()


@pytest.mark.parametrize("link", ["objects/info/alternates", "commondir"])
def test_a_clone_that_reads_another_repository_is_refused(
    mac: dict[str, Path | str], tmp_path: Path, link: str
) -> None:
    """A clone with an alternates file or a common-dir link could serve objects from any repository on disk."""
    other = tmp_path / "other.git"
    _git(tmp_path, "init", "--quiet", "--bare", str(other))
    (Path(mac["clone"]) / ".git" / link).write_text(f"{other / 'objects'}\n")

    with pytest.raises(RepoFetchError, match="another folder"):
        git_access.list_branches("credential_helper", "acme/app")
    with pytest.raises(RepoFetchError, match="another folder"):
        git_access.host_remote_and_env("credential_helper", "acme/app")


@pytest.mark.parametrize("linked", [".git", ".git/objects", ".git/objects/info"])
def test_a_clone_with_a_linked_git_folder_is_refused(mac: dict[str, Path | str], tmp_path: Path, linked: str) -> None:
    """A symlinked git folder would let an alternates file hide from the check in another folder."""
    clone = Path(mac["clone"])
    other = tmp_path / "other.git"
    _git(tmp_path, "init", "--quiet", "--bare", str(other))
    moved = tmp_path / "moved"
    (clone / linked).rename(moved)
    (clone / linked).symlink_to(moved)
    alternates = (
        moved / {".git": "objects/info", ".git/objects": "info", ".git/objects/info": ""}[linked] / "alternates"
    )
    alternates.write_text(f"{other / 'objects'}\n")

    with pytest.raises(RepoFetchError, match="link or not a folder"):
        git_access.list_branches("credential_helper", "acme/app")


def test_a_clone_with_a_git_file_is_not_read(mac: dict[str, Path | str], tmp_path: Path) -> None:
    """A ``.git`` file (a gitfile) can point at any git folder, so Skynet does not treat the folder as a clone."""
    clone = Path(mac["clone"])
    (clone / ".git").rename(tmp_path / "elsewhere.git")
    (clone / ".git").write_text(f"gitdir: {tmp_path / 'elsewhere.git'}\n")

    assert git_access.remote_and_env("credential_helper", "acme/app")[0] == "https://github.com/acme/app.git"


@pytest.mark.parametrize("repository", ["acme/nul", "acme/NUL", "con/app", "acme/com1.app", "acme/app."])
def test_a_repository_name_that_windows_cannot_keep_gets_no_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, repository: str
) -> None:
    """Refuse a device name and a dot at the end on Windows only.

    Args:
        tmp_path: The state folder.
        monkeypatch: Pytest's patcher.
        repository: The repository name.
    """
    monkeypatch.setattr(safe_paths, "IS_WINDOWS", True)
    with pytest.raises(clones.WorkspaceError, match="Windows cannot keep"):
        clones.clone_folder(str(tmp_path), repository)
    monkeypatch.setattr(safe_paths, "IS_WINDOWS", False)
    assert clones.clone_folder(str(tmp_path), repository).name == repository.lower().split("/")[1]


def test_a_clone_folder_that_is_a_simulated_junction_is_not_a_clone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Refuse a junction, which ``is_symlink`` does not see.

    Args:
        tmp_path: The state folder.
        monkeypatch: Pytest's patcher.
    """
    folder = clones.clone_folder(str(tmp_path), "acme/app")
    (folder / ".git").mkdir(parents=True)
    assert clones.existing_clone(str(tmp_path), "acme/app") == folder
    act_as_junction(monkeypatch, folder)
    assert not folder.is_symlink()
    assert clones.existing_clone(str(tmp_path), "acme/app") is None


@on_windows
def test_windows_takes_no_junction_as_a_clone(tmp_path: Path) -> None:
    """Refuse a real junction to a repository in another place.

    Args:
        tmp_path: The state folder.
    """
    other = tmp_path / "other"
    (other / ".git").mkdir(parents=True)
    folder = clones.clone_folder(str(tmp_path), "acme/app")
    folder.parent.mkdir(parents=True)
    make_junction(folder, other)
    assert clones.existing_clone(str(tmp_path), "acme/app") is None


@pytest.mark.windows
@pytest.mark.parametrize("name", ["", ".git"])
def test_a_clone_that_leads_to_a_server_is_not_followed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """Take no clone whose folder or ``.git`` is a link to a server.

    Args:
        tmp_path: The state folder.
        monkeypatch: Pytest's patcher.
        name: The link in the clone, or empty for the clone itself.
    """
    link = clones.clone_folder(str(tmp_path), "acme/app") / name
    link.parent.mkdir(parents=True)
    make_server_link(monkeypatch, link, clones)
    assert clones.existing_clone(str(tmp_path), "acme/app") is None


@pytest.mark.windows
@pytest.mark.parametrize("name", ["objects/info/alternates", "commondir"])
def test_a_git_link_to_a_server_is_refused_before_a_look(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """Read the link itself first, because a look at its target would send the user's login to the server.

    Args:
        tmp_path: The scratch folder.
        monkeypatch: Pytest's patcher.
        name: The file in the git folder that is the link.
    """
    link = tmp_path / ".git" / name
    link.parent.mkdir(parents=True)
    (tmp_path / ".git" / "objects" / "info").mkdir(parents=True, exist_ok=True)
    make_server_link(monkeypatch, link)
    with pytest.raises(RepoFetchError, match="another folder"):
        git_access._check_clone(tmp_path)
