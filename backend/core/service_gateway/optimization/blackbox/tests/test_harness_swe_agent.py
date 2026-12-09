"""Tests for the SWE-agent harness: registry entry, pinned install, gateway-only launch, protected env and output parsing."""

from __future__ import annotations

import os
import shlex
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from core.exceptions import ServiceError
from core.models.blackbox import BLACKBOX_HARNESS_SWE_AGENT, BLACKBOX_HARNESSES

from ..harness import harness_entry, reads_harness_dir
from ..harnesses import REGISTRY
from ..harnesses.swe_agent import (
    _PROBE,
    _REWRITE_ROOT,
    _SNAPSHOT_WORKSPACE,
    SPEC,
    SWE_AGENT_BASE_URL_FILE,
    SWE_AGENT_COMMIT,
    SWE_AGENT_EFFORTS,
    SWE_AGENT_VERSION,
)
from .test_harness_openhands import _BOX_KEY, _BOX_URL, _GATEWAY, _run_entry

_EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
_INSTALL_DIR = Path(".local/share/swe-agent")


def _host_env(path: str) -> dict[str, str]:
    """Return a minimal environment with ``path`` first on PATH.

    The macOS git shim needs ``DEVELOPER_DIR`` when it is set.

    Args:
        path: Folder to put first on PATH.

    Returns:
        The environment.
    """
    env = {"PATH": f"{path}{os.pathsep}{os.environ.get('PATH', os.defpath)}", "GIT_CONFIG_NOSYSTEM": "1"}
    if "DEVELOPER_DIR" in os.environ:
        env["DEVELOPER_DIR"] = os.environ["DEVELOPER_DIR"]
    return env


def test_swe_agent_is_registered_after_mini_swe_agent_with_its_pin() -> None:
    """List swe_agent in the registry and the request model, pinned to the probe and release."""
    spec = REGISTRY[BLACKBOX_HARNESS_SWE_AGENT]

    assert BLACKBOX_HARNESS_SWE_AGENT == "swe_agent"
    assert BLACKBOX_HARNESS_SWE_AGENT in BLACKBOX_HARNESSES
    ids = list(REGISTRY)
    assert ids.index("mini_swe_agent") + 1 == ids.index("swe_agent")
    assert (spec.binary, spec.version, spec.output_format) == (_PROBE, "1.1.0", "plain")
    assert SWE_AGENT_COMMIT == "0f3acafacabc0def8cc76b4e48acb4b6cf302cb9"


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")
def test_snapshot_commits_an_earlier_runs_edits_so_the_patch_holds_only_this_run(tmp_path: Path) -> None:
    """Commit a resumed workspace's earlier edits, so ``git diff`` starts empty."""
    env = _host_env(str(tmp_path))
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@localhost"]
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, env=env, check=True)
    (tmp_path / "a.txt").write_text("old\n")
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, env=env, check=True)
    subprocess.run([*git, "commit", "-qm", "base"], cwd=tmp_path, env=env, check=True)
    (tmp_path / "a.txt").write_text("run one\n")
    (tmp_path / "new.txt").write_text("run one\n")

    subprocess.run(
        [shutil.which("bash") or "/bin/sh", "-c", _SNAPSHOT_WORKSPACE], cwd=tmp_path, env=env, check=True, timeout=30
    )

    status = subprocess.run(
        ["git", "status", "--porcelain"], cwd=tmp_path, env=env, capture_output=True, text=True, check=True
    )
    assert status.stdout == ""


def _snapshot(cwd: Path, env: dict[str, str]) -> None:
    """Run the real snapshot shell string in ``cwd``.

    Args:
        cwd: Workspace folder.
        env: Environment for the shell.
    """
    subprocess.run(
        [shutil.which("bash") or "/bin/sh", "-c", _SNAPSHOT_WORKSPACE], cwd=cwd, env=env, check=True, timeout=30
    )


def _git_out(cwd: Path, env: dict[str, str], *args: str) -> str:
    """Return the stdout of one git command in ``cwd``.

    Args:
        cwd: Folder to run git in.
        env: Environment for git.
        *args: Git arguments.

    Returns:
        The command's stdout.
    """
    return subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True, check=True).stdout


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")
def test_snapshot_bounds_git_add_with_timeout_when_timeout_is_present(tmp_path: Path) -> None:
    """Run ``git add -A`` through ``timeout 120`` when the image has ``timeout``."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    record = tmp_path / "timeout-args"
    fake = bin_dir / "timeout"
    fake.write_text(f'#!/bin/sh\necho "$@" > {shlex.quote(str(record))}\nshift\nexec "$@"\n')
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "a.txt").write_text("old\n")
    env = _host_env(str(bin_dir))

    _snapshot(workspace, env)

    assert record.read_text().strip() == "120 git add -A"
    assert _git_out(workspace, env, "ls-files").split() == ["a.txt"]


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")
def test_snapshot_runs_git_add_unbounded_when_timeout_is_missing(tmp_path: Path) -> None:
    """Still snapshot the workspace on an image without ``timeout``."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "git").symlink_to(shutil.which("git") or "git")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "a.txt").write_text("old\n")
    env = {**_host_env(str(bin_dir)), "PATH": str(bin_dir)}
    probe = subprocess.run(
        [shutil.which("bash") or "/bin/sh", "-c", "command -v timeout"],
        env=env,
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert probe.returncode != 0

    _snapshot(workspace, env)

    assert _git_out(workspace, env, "ls-files").split() == ["a.txt"]
    assert _git_out(workspace, env, "status", "--porcelain") == ""


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")
def test_snapshot_ignores_a_failing_commit_hook_and_gpg_signing(tmp_path: Path) -> None:
    """Commit the snapshot when a ``prepare-commit-msg`` hook fails and signing has no gpg."""
    env = _host_env(str(tmp_path))
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, env=env, check=True)
    hook = tmp_path / ".git" / "hooks" / "prepare-commit-msg"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(hook.stat().st_mode | stat.S_IEXEC)
    subprocess.run(["git", "config", "commit.gpgsign", "true"], cwd=tmp_path, env=env, check=True)
    subprocess.run(["git", "config", "gpg.program", str(tmp_path / "no-gpg")], cwd=tmp_path, env=env, check=True)
    (tmp_path / "a.txt").write_text("old\n")

    _snapshot(tmp_path, env)

    assert _git_out(tmp_path, env, "log", "--format=%s") == "Task files before agent run\n"
    assert _git_out(tmp_path, env, "status", "--porcelain") == ""


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")
def test_snapshot_gives_a_workspace_inside_an_outer_repo_its_own_repo(tmp_path: Path) -> None:
    """Keep the outer repo's files out of the snapshot, so the patch paths start at the workspace."""
    env = _host_env(str(tmp_path))
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, env=env, check=True)
    (tmp_path / "outer.txt").write_text("outer\n")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "a.txt").write_text("old\n")

    _snapshot(workspace, env)

    assert Path(_git_out(workspace, env, "rev-parse", "--show-toplevel").strip()) == workspace.resolve()
    assert _git_out(workspace, env, "ls-files").split() == ["a.txt"]
    (workspace / "a.txt").write_text("fixed\n")
    assert "diff --git a/a.txt b/a.txt" in _git_out(workspace, env, "diff")


def test_probe_prints_the_release_only_for_the_pinned_litellm_and_swe_rex(tmp_path: Path) -> None:
    """Run the probe in a venv with fake package metadata for the pinned and drifted versions."""
    venv = tmp_path / _INSTALL_DIR / "venv"
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(venv)], check=True, timeout=60)
    site = next(venv.glob("lib/python*/site-packages"))

    def install(name: str, version: str) -> None:
        """Write a fake dist-info so the probe sees the package at this version."""
        dist = site / f"{name.replace('-', '_')}-{version}.dist-info"
        dist.mkdir(exist_ok=True)
        (dist / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n")

    def probe() -> str:
        """Run the version probe script in a clean env and return its output."""
        result = subprocess.run(
            [shutil.which("bash") or "/bin/sh", "-c", _PROBE],
            env={"PATH": os.defpath, "HOME": str(tmp_path)},
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        )
        return result.stdout.strip()

    install("sweagent", SWE_AGENT_VERSION)
    install("swe-rex", "1.4.0")
    install("litellm", "1.103.1")
    assert probe() == SWE_AGENT_VERSION
    for dist in site.glob("litellm-*.dist-info"):
        shutil.rmtree(dist)
    install("litellm", "1.0.0")
    assert probe() == "litellm 1.0.0 swe-rex 1.4.0"


def test_install_skips_only_a_pinned_install_that_has_its_home(tmp_path: Path) -> None:
    """A pinned venv from before the /root rewrite has no home, so the install starts over (SKY-1112).

    Args:
        tmp_path: Test directory; it is ``$HOME``, and the fake install lives under it.
    """
    install_dir = tmp_path / _INSTALL_DIR
    venv = install_dir / "venv"
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(venv)], check=True, timeout=60)
    site = next(venv.glob("lib/python*/site-packages"))
    for name, version in (("sweagent", SWE_AGENT_VERSION), ("swe-rex", "1.4.0"), ("litellm", "1.103.1")):
        dist = site / f"{name.replace('-', '_')}-{version}.dist-info"
        dist.mkdir()
        (dist / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n")
    # Only grep and rm: without its home the install starts over and fails at once, as no uv or curl is found.
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for tool in ("grep", "rm"):
        found = shutil.which(tool)
        assert found is not None
        (bin_dir / tool).symlink_to(found)
    install = SPEC.launch("m", _GATEWAY).install_command
    assert install is not None

    def run() -> subprocess.CompletedProcess[str]:
        """Run the install with only the fake tools on PATH."""
        return subprocess.run(
            [shutil.which("bash") or "/bin/sh", "-c", install],
            env={"PATH": str(bin_dir), "HOME": str(tmp_path)},
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

    (install_dir / "home").mkdir()
    (install_dir / "home" / ".bashrc").write_text("")
    kept = run()
    assert kept.returncode == 0, kept.stderr
    assert kept.stdout.strip() == SWE_AGENT_VERSION

    (install_dir / "home" / ".bashrc").unlink()
    redone = run()
    assert redone.returncode != 0
    assert not install_dir.exists()


def test_rewrite_moves_root_paths_into_the_home_only_in_code_and_tools(tmp_path: Path) -> None:
    """The install's rewrite sends SWE-agent's hard-coded /root paths to the install's home (SKY-1112).

    Args:
        tmp_path: Test directory that holds a fake SWE-agent clone.
    """
    src = tmp_path / "src"
    home = tmp_path / "install" / "home"
    files = {
        "sweagent/tools/tools.py": b'TOOLS = "/root/tools"\nSTATE = "/root/state.json"\n',
        "tools/submit/bin/submit": b"#!/bin/bash\ncat /root/model.patch\n",
        "tools/registry/lib/blob.bin": b"\xff\xfe/root/.swe-agent-env\x00",
        "config/default.yaml": b"path: /root/tools\n",
    }
    for name, data in files.items():
        (src / name).parent.mkdir(parents=True, exist_ok=True)
        (src / name).write_bytes(data)

    subprocess.run([sys.executable, "-I", "-c", _REWRITE_ROOT, str(src), str(home)], check=True, timeout=30)

    prefix = str(home).encode() + b"/"
    assert (src / "sweagent/tools/tools.py").read_bytes() == (
        b'TOOLS = "' + prefix + b'tools"\nSTATE = "' + prefix + b'state.json"\n'
    )
    assert (src / "tools/submit/bin/submit").read_bytes() == b"#!/bin/bash\ncat " + prefix + b"model.patch\n"
    assert (src / "tools/registry/lib/blob.bin").read_bytes() == b"\xff\xfe" + prefix + b".swe-agent-env\x00"
    assert (src / "config/default.yaml").read_bytes() == files["config/default.yaml"]


def test_run_stops_with_a_clear_error_without_the_home_and_never_uses_root(tmp_path: Path) -> None:
    """The run command needs no /root, and it stops before any model work when the home is missing (SKY-1112).

    Args:
        tmp_path: Test directory; it is ``$HOME`` with no SWE-agent install.
    """
    run_command = SPEC.launch("m", _GATEWAY).run_command

    assert "/root" not in run_command
    result = subprocess.run(
        [shutil.which("bash") or "/bin/sh", "-c", run_command],
        env={"PATH": os.defpath, "HOME": str(tmp_path)},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 1
    assert "SWE-agent needs a writable home" in result.stderr


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")
def test_a_second_run_in_a_reused_box_uploads_the_tools_again(tmp_path: Path) -> None:
    """A second run in the same box uploads the tool bundles with no error (SKY-1114).

    SWE-ReX 1.4.0 ``LocalRuntime.upload`` copies a bundle folder with
    ``shutil.copytree``, which refuses a target that exists. The fake
    ``sweagent`` makes the same copy into ``$h/home/tools``.

    Args:
        tmp_path: Test directory; it holds ``$HOME``, the workspace and the prompt.
    """
    install_dir = tmp_path / _INSTALL_DIR
    (install_dir / "home").mkdir(parents=True)
    bundle = tmp_path / "bundle" / "registry"
    (bundle / "bin").mkdir(parents=True)
    (bundle / "bin" / "tool").write_text("#!/bin/sh\n")
    sweagent = install_dir / "venv" / "bin" / "sweagent"
    sweagent.parent.mkdir(parents=True)
    sweagent.write_text(
        f"#!{sys.executable}\n"
        "import os, shutil\n"
        f"shutil.copytree({str(bundle)!r}, "
        "os.path.join(os.environ['HOME'], '.local/share/swe-agent/home/tools/registry'))\n"
    )
    sweagent.chmod(sweagent.stat().st_mode | stat.S_IXUSR)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (tmp_path / "prompt.md").write_text("task\n")
    (tmp_path / "harness" / "swe_agent").mkdir(parents=True)
    (tmp_path / "harness" / SWE_AGENT_BASE_URL_FILE).write_text(_BOX_URL)
    env = {
        **_host_env(os.defpath),
        "HOME": str(tmp_path),
        "ASCENT_TASK": str(tmp_path / "prompt.md"),
        "APP_HARNESS_DIR": str(tmp_path / "harness"),
        "ASCENT_MODEL": "m",
    }
    run_command = SPEC.launch("m", _GATEWAY).run_command

    for _ in range(2):
        result = subprocess.run(
            [shutil.which("bash") or "/bin/sh", "-c", run_command],
            cwd=workspace,
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        assert result.returncode == 0, result.stderr
    assert (install_dir / "home" / "tools" / "registry" / "bin" / "tool").is_file()


def test_registry_declares_the_litellm_effort_levels() -> None:
    """Declare the LiteLLM levels, so submit refuses any other level before paid work."""
    assert REGISTRY[BLACKBOX_HARNESS_SWE_AGENT].supported_efforts == SWE_AGENT_EFFORTS == _EFFORTS


def test_harness_entry_writes_the_base_url_under_the_harness_folder(tmp_path: Path) -> None:
    """The entry has the install line, puts the box URL in the harness folder and passes the effort and key by name.

    Args:
        tmp_path: Test directory; the repository root and the harness folder live under it.
    """
    script, env = _run_entry(SPEC, tmp_path, "high")

    assert _GATEWAY.api_key not in script
    assert _GATEWAY.url not in env.values()
    assert env["ASCENT_MODEL_URL"] == _BOX_URL
    assert env["ASCENT_MODEL_KEY"] == _BOX_KEY
    assert list((tmp_path / "repo").iterdir()) == []
    assert (tmp_path / "harness" / SWE_AGENT_BASE_URL_FILE).read_text() == _BOX_URL
    assert '--agent.model.api_base="$(cat "$APP_HARNESS_DIR/swe_agent/base_url")"' in script
    assert "--agent.model.api_key='$ASCENT_MODEL_KEY'" in script
    assert """--agent.model.completion_kwargs='{"extra_body": {"reasoning_effort": "high"}}'""" in script
    assert SWE_AGENT_COMMIT in script
    assert env["OPENAI_API_KEY"] == ""
    with pytest.raises(ServiceError, match="ultra"):
        harness_entry(SPEC, "m", _GATEWAY, "ultra")


def test_launch_reads_the_harness_folder_so_staging_and_the_step_accept_it() -> None:
    """The SWE-agent launch reads ``$APP_HARNESS_DIR``, so staging and the harness step accept the harness (SKY-1090)."""
    assert reads_harness_dir(SPEC)
