"""Load the sandbox image that the desktop app brings into the Docker engine of this computer.

On Windows the user installs Docker, also after the app starts, so the app cannot name an image id at its start. It
names a folder instead (``APP_LOCAL_SANDBOX_IMAGE_DIR``), and the first work that needs a box loads the image from it
(SKY-1472). The folder has ``amd64`` and ``arm64``, each with ``image.tar`` and ``image.json``.
"""

from __future__ import annotations

import json
import re
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from ..config import Settings
from ..local.cli_probe import docker_status
from ..platform_compat import lock_file, new_group_kwargs
from .errors import SandboxFatalError

_REFERENCE = re.compile(r"skynet-local-sandbox:[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
_PROCESSORS = {"linux/amd64": "amd64", "linux/arm64": "arm64"}
_CLI_TIMEOUT_SECONDS = 60.0
# The archive holds gigabytes, and a slow disk needs many minutes to unpack them.
_LOAD_TIMEOUT_SECONDS = 3600.0


@dataclass(frozen=True)
class _BundledImage:
    """The app's image for one processor type."""

    archive: Path
    reference: str
    # Docker's older image store names an image by its config digest, and the
    # containerd store by its manifest digest.
    ids: frozenset[str]


def _docker(settings: Settings, args: list[str], timeout: float = _CLI_TIMEOUT_SECONDS) -> tuple[bool, str]:
    """Run one Docker command.

    Args:
        settings: The settings with the Docker program.
        args: The arguments after the program.
        timeout: The time limit in seconds.

    Returns:
        ``(True, output)``, or ``(False, last error line)`` when the command did not succeed.
    """
    try:
        result = subprocess.run(
            [settings.docker_bin, *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
            **new_group_kwargs(),
        )
    except subprocess.TimeoutExpired:
        return False, f"docker {args[0]} did not finish in {timeout:.0f} seconds"
    except OSError as error:
        return False, str(error)
    if result.returncode == 0:
        return True, result.stdout.strip()
    lines = (result.stderr or result.stdout).strip().splitlines()
    return False, lines[-1][:300] if lines else f"docker {args[0]} exited with {result.returncode}"


def bundled_image(settings: Settings) -> _BundledImage:
    """Find the app's image for the processor type of the Docker engine, and load nothing.

    The type comes from the engine, not from this process: an x64 app also runs on an Arm computer.

    Args:
        settings: The settings with the Docker program and the image folder.

    Returns:
        The image.

    Raises:
        SandboxFatalError: Docker does not answer, or the app has no valid image for its processor type.
    """
    answered, engine = _docker(settings, ["version", "--format", "{{.Server.Os}}/{{.Server.Arch}}"])
    if not answered:
        raise SandboxFatalError(docker_status(settings)[1] or f"Docker did not answer: {engine}")
    processor = _PROCESSORS.get(engine)
    if processor is None:
        raise SandboxFatalError(
            f"Skynet has no sandbox image for a {engine} Docker engine. It needs Linux containers on amd64 or arm64."
        )
    folder = Path(settings.local_sandbox_image_dir) / processor
    missing = f"This copy of Skynet has no valid sandbox image for {processor}. Install Skynet again."
    try:
        info = json.loads((folder / "image.json").read_text(encoding="utf-8"))
        reference, ids = info["reference"], frozenset({info["imageId"], info["digest"]})
        valid = bool(_REFERENCE.fullmatch(reference)) and all(_DIGEST.fullmatch(value) for value in ids)
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise SandboxFatalError(missing) from error
    archive = folder / "image.tar"
    if not valid or not archive.is_file():
        raise SandboxFatalError(missing)
    return _BundledImage(archive=archive, reference=reference, ids=ids)


def _loaded_id(settings: Settings, image: _BundledImage) -> str | None:
    """Return the engine's id of the image when the engine has exactly this image.

    Args:
        settings: The settings with the Docker program.
        image: The app's image.

    Returns:
        The id, or ``None`` when the image is absent or its name points to another image.
    """
    found, image_id = _docker(settings, ["image", "inspect", "--format", "{{.Id}}", image.reference])
    return image_id if found and image_id in image.ids else None


def ensure_bundled_image(settings: Settings) -> str:
    """Load the app's image when the engine does not have it, and return its id.

    A file lock covers the check and the load, so runs that start together load the image once, also from
    different processes.

    Args:
        settings: The settings with the Docker program, the image folder and the state folder.

    Returns:
        The engine's image id, ``sha256:<64 hex>``.

    Raises:
        SandboxFatalError: Docker does not answer, the app has no image for its processor type, the load fails,
            or the loaded image is not the app's image.
    """
    image = bundled_image(settings)
    image_id = _loaded_id(settings, image)
    if image_id is not None:
        return image_id
    state = Path(settings.local_state_dir or tempfile.gettempdir())
    state.mkdir(parents=True, exist_ok=True)
    with (state / "sandbox-image.lock").open("ab") as handle:
        lock_file(handle)
        image_id = _loaded_id(settings, image)
        if image_id is None:
            loaded, output = _docker(settings, ["load", "-i", str(image.archive)], _LOAD_TIMEOUT_SECONDS)
            if not loaded:
                raise SandboxFatalError(f"Docker could not load the sandbox image: {output}")
            image_id = _loaded_id(settings, image)
    if image_id is None:
        raise SandboxFatalError("Docker loaded a sandbox image that is not the image of this copy of Skynet.")
    return image_id
