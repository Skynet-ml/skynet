"""Tests for the sandbox image that the desktop app brings and the backend loads into Docker."""

from __future__ import annotations

import json
import subprocess
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from core.billing.operation_pricing import UnpricedOperationError
from core.billing.protected_execution import protected_image
from core.config import Settings
from core.sandbox import local_image
from core.sandbox.errors import SandboxFatalError
from core.service_gateway.optimization.blackbox import sandbox as sandbox_mod

_REFERENCE = "skynet-local-sandbox:abc"
_IDS = {"amd64": "sha256:" + "a" * 64, "arm64": "sha256:" + "b" * 64}
_DIGESTS = {"amd64": "sha256:" + "c" * 64, "arm64": "sha256:" + "d" * 64}


class _Engine:
    """A stand-in Docker engine that answers the commands of the module."""

    def __init__(self) -> None:
        """Start an amd64 engine with no image."""
        self.platform = "linux/amd64"
        self.running = True
        self.image: str | None = None
        self.gives = _IDS["amd64"]
        self.load_error = ""
        self.loads: list[str] = []
        self._lock = threading.Lock()

    def run(self, command: list[str], **kwargs: Any) -> SimpleNamespace:
        """Answer one Docker command.

        Args:
            command: The program and its arguments.
            **kwargs: The options of ``subprocess.run``.

        Returns:
            The finished command.
        """
        args = command[1:]
        if not self.running:
            return SimpleNamespace(returncode=1, stdout="", stderr="cannot connect")
        if args[0] == "load":
            with self._lock:
                self.loads.append(args[2])
            # Long enough that a second run without the lock would also start a load.
            time.sleep(0.2)
            if self.load_error:
                return SimpleNamespace(returncode=1, stdout="", stderr=f"noise\n{self.load_error}\n")
            self.image = self.gives
            return SimpleNamespace(returncode=0, stdout="Loaded image", stderr="")
        if args[0] == "version":
            return SimpleNamespace(returncode=0, stdout=f"{self.platform}\n", stderr="")
        if args[:2] == ["image", "inspect"]:
            assert args[-1] == _REFERENCE
            if self.image is None:
                return SimpleNamespace(returncode=1, stdout="", stderr="No such image")
            return SimpleNamespace(returncode=0, stdout=f"{self.image}\n", stderr="")
        return SimpleNamespace(returncode=0, stdout="28.0", stderr="")


@pytest.fixture
def engine(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Engine]:
    """Put the stand-in engine in place of every Docker command.

    Args:
        monkeypatch: Pytest fixture.

    Yields:
        The engine.
    """
    fake = _Engine()
    monkeypatch.setattr(subprocess, "run", fake.run)
    monkeypatch.setattr(local_image, "docker_status", lambda settings: (False, "Start Docker."))
    monkeypatch.setattr(sandbox_mod.shutil, "which", lambda name: name)
    sandbox_mod._probe_cache.clear()
    yield fake
    sandbox_mod._probe_cache.clear()


@pytest.fixture
def settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Settings:
    """Build local Docker settings with an image folder for both processor types.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest fixture.

    Returns:
        The settings.
    """
    for processor, image_id in _IDS.items():
        folder = tmp_path / "images" / processor
        folder.mkdir(parents=True)
        (folder / "image.tar").write_bytes(b"tar")
        info = {"reference": _REFERENCE, "digest": _DIGESTS[processor], "imageId": image_id}
        (folder / "image.json").write_text(json.dumps(info), encoding="utf-8")
    for name in ("APP_LOCAL_SANDBOX_IMAGE", "SKYNET_LOCAL_SANDBOX_IMAGE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("API_HOST", "127.0.0.1")
    monkeypatch.setenv("APP_LOCAL_SANDBOX_IMAGE_DIR", str(tmp_path / "images"))
    return Settings(
        _env_file=None, local_mode=True, local_sandbox_provider="docker", local_state_dir=str(tmp_path / "state")
    )


@pytest.mark.parametrize("processor", ["amd64", "arm64"])
def test_the_engine_type_selects_the_archive(engine: _Engine, settings: Settings, processor: str) -> None:
    """Load the archive of the engine's processor type once, then use the loaded image."""
    engine.platform = f"linux/{processor}"
    engine.gives = _IDS[processor]
    assert protected_image(settings) == _IDS[processor]
    assert protected_image(settings) == _IDS[processor]
    assert engine.loads == [str(Path(settings.local_sandbox_image_dir) / processor / "image.tar")]


def test_the_containerd_store_names_the_image_by_its_manifest(engine: _Engine, settings: Settings) -> None:
    """Accept the manifest digest, which Docker's containerd store uses as the id."""
    engine.gives = _DIGESTS["amd64"]
    assert protected_image(settings) == _DIGESTS["amd64"]


@pytest.mark.windows
def test_runs_that_start_together_load_the_image_once(engine: _Engine, settings: Settings) -> None:
    """Make the later runs wait for the first load and then use its image."""
    with ThreadPoolExecutor(4) as pool:
        images = list(pool.map(lambda _: protected_image(settings), range(4)))
    assert images == [_IDS["amd64"]] * 4
    assert len(engine.loads) == 1


def test_an_image_with_the_same_name_is_replaced(engine: _Engine, settings: Settings) -> None:
    """Never use another image that took the name."""
    engine.image = "sha256:" + "e" * 64
    assert protected_image(settings) == _IDS["amd64"]
    assert len(engine.loads) == 1


def test_a_wrong_archive_is_refused(engine: _Engine, settings: Settings) -> None:
    """Refuse the image when the archive holds another image."""
    engine.gives = "sha256:" + "e" * 64
    with pytest.raises(UnpricedOperationError, match="not the image of this copy"):
        protected_image(settings)


def test_a_failed_load_gives_docker_s_reason_and_the_next_run_tries_again(engine: _Engine, settings: Settings) -> None:
    """Show why the load failed, and give the lock back."""
    engine.load_error = "no space left on device"
    with pytest.raises(UnpricedOperationError, match="could not load the sandbox image: no space left on device"):
        protected_image(settings)
    engine.load_error = ""
    assert protected_image(settings) == _IDS["amd64"]


def test_no_docker_gives_the_status_reason(engine: _Engine, settings: Settings) -> None:
    """Name the user's next step when no engine answers."""
    engine.running = False
    with pytest.raises(UnpricedOperationError, match=r"Start Docker\."):
        protected_image(settings)


@pytest.mark.parametrize("platform", ["windows/amd64", "linux/riscv64"])
def test_an_engine_with_no_image_is_refused(engine: _Engine, settings: Settings, platform: str) -> None:
    """Name the engine type that the app has no image for, in the check and at the start."""
    engine.platform = platform
    with pytest.raises(UnpricedOperationError, match=f"no sandbox image for a {platform}"):
        protected_image(settings)
    assert platform in str(sandbox_mod.docker_sandbox_unavailable_reason(settings))


@pytest.mark.parametrize(
    "info",
    [
        "not json",
        "[]",
        json.dumps({"reference": _REFERENCE, "digest": _DIGESTS["amd64"]}),
        json.dumps({"reference": "--help", "digest": _DIGESTS["amd64"], "imageId": _IDS["amd64"]}),
        json.dumps({"reference": _REFERENCE, "digest": _DIGESTS["amd64"], "imageId": "latest"}),
        json.dumps({"reference": _REFERENCE, "digest": _DIGESTS["amd64"], "imageId": ["x"]}),
    ],
)
def test_a_damaged_image_file_is_refused(engine: _Engine, settings: Settings, info: str) -> None:
    """Refuse a folder whose image file does not name one exact image."""
    (Path(settings.local_sandbox_image_dir) / "amd64" / "image.json").write_text(info, encoding="utf-8")
    with pytest.raises(SandboxFatalError, match="no valid sandbox image for amd64"):
        local_image.ensure_bundled_image(settings)
    assert engine.loads == []


def test_the_check_reports_ready_and_loads_nothing(engine: _Engine, settings: Settings) -> None:
    """Answer the availability check fast, and report a missing archive."""
    assert sandbox_mod.docker_sandbox_unavailable_reason(settings) is None
    assert engine.loads == []
    empty = settings.model_copy(update={"local_sandbox_image_dir": str(Path(settings.local_state_dir) / "none")})
    assert "no valid sandbox image" in str(sandbox_mod.docker_sandbox_unavailable_reason(empty))
    sandbox_mod._probe_cache.clear()
    (Path(settings.local_sandbox_image_dir) / "amd64" / "image.tar").unlink()
    assert "no valid sandbox image" in str(sandbox_mod.docker_sandbox_unavailable_reason(settings))


def test_the_settings_runtime_uses_the_image_from_the_folder(engine: _Engine, settings: Settings) -> None:
    """Load the app's image for a runtime that comes from the settings."""
    token = sandbox_mod._RUNTIME_OVERRIDE.set(None)
    try:
        runtime = sandbox_mod.sandbox_runtime_from_settings(settings)
    finally:
        sandbox_mod._RUNTIME_OVERRIDE.reset(token)
    assert isinstance(runtime, sandbox_mod.AsyncBridgeRuntime)
    assert runtime._options["image"] == _IDS["amd64"]
    assert len(engine.loads) == 1


def test_a_named_image_and_the_mac_provider_ignore_the_folder(engine: _Engine, settings: Settings) -> None:
    """Keep the current behavior when the app names the image, and for the Apple container provider."""
    named = settings.model_copy(update={"local_sandbox_image": "sha256:" + "f" * 64})
    assert protected_image(named) == "sha256:" + "f" * 64
    mac = settings.model_copy(update={"local_sandbox_provider": "apple_container"})
    assert protected_image(mac) is None
    assert engine.loads == []
