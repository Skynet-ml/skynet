"""Tests of each route and step of a run that takes a folder of the Linux system in WSL, with a fake ``wsl.exe``."""

from __future__ import annotations

import json
import shutil
import tarfile
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from ...config import settings
from ...local import wsl_engine, wsl_folder
from ...local.folder_tree import folder_source_id
from ...local.picked_folders import PICKED_FOLDERS_FILE
from ...local.tests.fake_wsl import DISTRO, turn_on
from ...models.blackbox import STORED_PAYLOAD_KEY, BlackboxRepoSource
from ...service_gateway.agents.workspace_tools import open_repo
from ...worker import local_folder
from . import test_optimization_repository as optimizations
from . import test_saved_secrets_router as secrets
from .test_connectors_router import _make_client, _MemStore, vault_key  # noqa: F401 - fixture re-export
from .test_repo_submit import _local_body, client_and_store  # noqa: F401 - fixture re-export
from .test_submissions_router import _FakeJobStore

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="needs Node.js")


@pytest.fixture
def project(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Give a picked folder with a few files in the fake Linux system.

    Args:
        monkeypatch: Pytest's patcher.
        tmp_path: Test directory.

    Returns:
        The folder, at its real path.
    """
    linux, state = (tmp_path / "linux").resolve(), tmp_path / "state"
    linux.mkdir()
    state.mkdir()
    folder = turn_on(monkeypatch, linux) / "app"
    (folder / "src").mkdir(parents=True)
    (folder / "src" / "main.py").write_text("x = 1\n")
    (folder / "run.sh").write_text("#!/bin/sh\n")
    (folder / "run.sh").chmod(0o755)
    (folder / ".env").write_text("TOKEN=from-linux\n")
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "local_state_dir", str(state))
    monkeypatch.setattr(wsl_folder, "_homes", [])
    monkeypatch.setattr(wsl_folder, "_copies", {})
    monkeypatch.setattr(wsl_folder, "_retired", [])
    (state / PICKED_FOLDERS_FILE).write_text(json.dumps([wsl_engine.windows_name(str(folder))]))
    return folder


def _paths(folder: Path) -> list[str]:
    """Give both forms of a folder's path.

    Args:
        folder: The folder in Linux.

    Returns:
        The Linux path and the Windows name.
    """
    return [str(folder), wsl_engine.windows_name(str(folder))]


def test_a_run_takes_a_picked_folder_of_linux(
    client_and_store: tuple[Any, _FakeJobStore],  # noqa: F811 - the imported fixture
    project: Path,
) -> None:
    """Both forms pass the folder check, and another folder, another system and a silent Linux do not."""
    client, store = client_and_store
    for path in _paths(project):
        # The run stops at a later gate: this body names a managed model.
        answer = client.post("/blackbox/run", json=_local_body(Path(path)))
        assert answer.json()["code"] == "models.managed_unavailable_local", answer.text
    other = client.post("/blackbox/run", json=_local_body(project.parent))
    assert (other.status_code, other.json()["code"]) == (400, "local.folder_not_picked")
    wrong = client.post("/blackbox/run", json=_local_body(Path("\\\\wsl.localhost\\Debian\\home\\app")))
    assert wrong.status_code == 422
    (project.parents[1] / "broken").touch()
    silent = client.post("/blackbox/run", json=_local_body(project))
    assert silent.json()["code"] == "local.wsl_silent"
    assert store._jobs == {}


def test_the_source_keeps_one_windows_name(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A source stores the Windows name, and a stored run stays readable after the engine leaves WSL."""
    for path in _paths(project):
        source = BlackboxRepoSource.model_validate({"provider": "local", "path": path, "editable_paths": ["."]})
        assert source.path == wsl_engine.windows_name(str(project))
        assert source.repository == "local/app"
    name = wsl_engine.windows_name(str(project))
    monkeypatch.setattr(settings, "engine_wsl_distro", "")
    raw = {"provider": "local", "path": name, "editable_paths": ["."]}
    with pytest.raises(ValidationError, match="not in the Linux system"):
        BlackboxRepoSource.model_validate(raw)
    assert BlackboxRepoSource.model_validate(raw, context={STORED_PAYLOAD_KEY: True}).path == name


def test_a_run_packs_the_files_of_linux(project: Path, tmp_path: Path) -> None:
    """The pack has the files and the execute bits of the folder, no secrets, and the copy goes away."""
    workdir = tmp_path / "work"
    workdir.mkdir()
    snapshot = local_folder.snapshot_folder(wsl_engine.windows_name(str(project)), workdir)
    with tarfile.open(snapshot.archive) as packed:
        modes = {member.name: member.mode & 0o111 for member in packed.getmembers() if member.isfile()}
    assert modes == {"run.sh": 0o111, "src/main.py": 0}
    assert not (workdir / "wsl-folder").exists()
    direct = tmp_path / "direct"
    direct.mkdir()
    assert local_folder.snapshot_folder(project, direct).commit == snapshot.commit

    (project.parents[1] / "broken").touch()
    with pytest.raises(local_folder.LocalFolderError):
        local_folder.snapshot_folder(wsl_engine.windows_name(str(project)), workdir)


def test_the_file_pages_read_the_folder_of_linux(project: Path) -> None:
    """The tree, the search and a file come from Linux; another folder gives no file."""
    client, _ = _make_client()
    for path in _paths(project):
        tree = client.get("/connectors/local/tree", params={"path": path})
        assert "src/main.py" in tree.text, tree.text
        assert ".env" not in tree.text
        found = client.get("/connectors/local/search", params={"path": path, "q": "x = 1"})
        assert "src/main.py" in found.text
        text = client.get("/connectors/local/file", params={"path": path, "file": "src/main.py"})
        assert "x = 1" in text.text, text.text
        assert client.get("/connectors/local/raw", params={"path": path, "file": ".env"}).status_code == 400
    refused = client.get("/connectors/local/tree", params={"path": str(project.parent)})
    assert refused.json()["code"] == "local.folder_not_picked"


@pytest.mark.parametrize("reason", ["silent", "too_large", "name", "disk"])
def test_the_file_pages_tell_the_true_reason(project: Path, monkeypatch: pytest.MonkeyPatch, reason: str) -> None:
    """Each failure of the copy has its own code, and a name is a part of the text."""
    client, _ = _make_client()
    code = {"too_large": "local.wsl_folder_too_large", "disk": "local.wsl_copy_failed"}.get(reason, "local.wsl_silent")
    if reason == "silent":
        (project.parents[1] / "broken").touch()
    elif reason == "too_large":
        monkeypatch.setattr(wsl_folder, "_FETCH_BYTES", 3)
    elif reason == "name":
        (project / "a:b.txt").touch()
        code = "local.wsl_name_refused"
    else:
        monkeypatch.setattr(wsl_folder, "_home", lambda: project / "nowhere")
    answer = client.get("/connectors/local/tree", params={"path": str(project)})
    assert (answer.status_code, answer.json()["code"]) == (400, code)
    if reason == "name":
        assert "a:b.txt" in answer.json()["detail"]


def test_the_agent_opens_the_folder_of_linux(project: Path) -> None:
    """The agent reads the files and sees the folder's own name, not the copy's."""
    for path in _paths(project):
        browser, reason = open_repo({"repo_provider": "local", "repo_path": path}, lambda: None)
        assert browser is not None, reason
        assert browser.repository == path
        assert len(wsl_folder._copies[str(project)].owners) == 1
        assert browser.branch == folder_source_id(project)
        assert "x = 1" in browser.read_repo_file("src/main.py")
    browser, reason = open_repo({"repo_provider": "local", "repo_path": str(project.parent)}, lambda: None)
    assert browser is None
    assert reason


def test_the_env_preview_reads_the_file_of_linux(project: Path, tmp_path: Path) -> None:
    """Names come from the Linux file; a link and another folder give nothing."""
    client = secrets._client(_MemStore(), secrets._ALICE)

    def preview(path: str) -> dict[str, Any]:
        """Ask for the preview.

        Args:
            path: The folder.

        Returns:
            The answer.
        """
        return client.get("/secrets/local-env", params={"path": path}).json()

    for path in _paths(project):
        assert preview(path)["entries"] == [{"name": "TOKEN", "clash": False}]
    assert preview(str(project.parent))["status"] == "not_picked"
    (project / ".env").write_bytes(b"A=\xff\n")
    assert preview(str(project))["status"] == "unreadable"
    (project / ".env").write_bytes(b"#" * 2_000_000)
    assert preview(str(project))["status"] == "too_large"
    (project / ".env").unlink()
    assert preview(str(project))["status"] == "missing"
    (tmp_path / "stolen").write_text("STOLEN=1\n")
    (project / ".env").symlink_to(tmp_path / "stolen")
    assert preview(str(project)) == {"status": "unsafe", "entries": [], "skipped": []}
    (project.parents[1] / "broken").touch()
    assert preview(str(project))["status"] == "unreachable"


@pytest.mark.parametrize("action", ["apply", "undo"])
def test_a_version_is_not_written_into_linux(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, action: str) -> None:
    """Apply and Undo say why they cannot change a folder in WSL, and they write nothing."""
    jobs, folder = optimizations._local_apply_run(monkeypatch, tmp_path)
    jobs._jobs["local-run"]["payload"]["target"]["repo"]["path"] = f"\\\\wsl.localhost\\{DISTRO}\\home\\app"
    answer = optimizations._client(jobs).post(f"/optimizations/local-run/repository/{action}")
    assert answer.status_code == 409
    assert answer.json()["code"] == "local.wsl_folder_read_only"
    assert (folder / "src" / "main.py").read_text() == "x = 1\n"
