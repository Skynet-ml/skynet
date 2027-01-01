"""Async Apple container sandbox provider: one Linux VM container for each sandbox, driven by the ``container`` CLI.

Adapted from Harbor 0.25.0 (Apache-2.0), apple_container.py. Changes:

- The container implements ``SandboxEnvironment``: every ``container`` call
  runs through ``asyncio.create_subprocess_exec``, and a cancel never leaves
  a CLI behind.
- No retries. The Skynet error policy retries at the trial level, so a failed
  start raises once.
- No image build. Harbor builds the task image with ``container build``;
  this provider boots an image that the spec or the caller names. A user
  image from a neutral registry is pulled like any other (SKY-889). With
  pull credentials, the box first runs ``container registry login``, which
  keeps them in the macOS Keychain, as a manual login does.
- Host mounts only from ``spec.mounts``. Harbor mounts log directories into
  the container; here job files move only through ``upload_files`` and
  ``download_file``. A spec mount is a virtiofs bind (``-v host:guest``),
  which the Mac app uses for a CLI login folder (SKY-1215). The box gets the
  same tmpfs mounts, options and sizes as the Docker box: ``/workspace`` (the
  working directory), ``/tmp``, ``/etc/codex`` and the exec state directory
  ``/run/skynet-exec`` (SKY-877).
- The VM always gets an explicit memory size, as the Docker box does. The
  CLI default (1 GiB) is too small for the tmpfs mounts and the harness.
- The Mac app's own job image is loaded with ``container image load`` and is
  in no registry, so the box boots it with no pull (SKY-877).
- The container carries a job label for ``stop_job_sandboxes``, and its idle
  process exits when the spec lifetime ends, so a container that a crashed
  worker leaves behind stops by itself.
- Environment values reach the command on stdin, never on a command line,
  so ``ps`` on the Mac and in the container does not show them.
- Files move through ``container exec -i`` with the content on stdin, not
  ``tar``, so the image needs only ``bash`` and coreutils.
- A timeout or a cancel kills the command's process group in the container.
  Killing the ``container exec`` client alone does not stop the command.

Egress is locked, not open as in Harbor (SKY-878). The provider has the same
two network modes as the Docker box:

- ``deny_all``: ``container run --network none --no-dns``. The VM gets no
  network attachment, only loopback. ``none`` is the CLI's reserved name for
  no attachment (container 1.7.1 ``NetworkClient.noNetworkName``; the run
  parser sets no network for it, ``Utility.swift``). ``--no-dns`` writes no
  DNS configuration (``Flags.swift``).
- ``allowlist``: the box gets its own network from ``container network
  create --internal``, a vmnet host-only network
  (``NetworkCreate.swift``: "Restrict to host-only network";
  ``ReservedVmnetNetwork.swift`` maps it to ``VMNET_HOST_MODE``). It has no
  route to the internet. The Mac holds its gateway address, which ``container
  network inspect`` gives as ``status.ipv4Gateway``. The egress proxy of the
  Docker sidecar runs on the Mac on that address (``local_egress_proxy.py``),
  and the box gets ``HTTPS_PROXY`` and the like for every command. The proxy
  allows exact allowlisted hosts on port 443 with public addresses only, and
  writes each request into the run record. Networks other than the default
  need macOS 26; on an older Mac the network create fails, so an allowlist
  box does not start.

Open egress is not offered: the provider cannot restrict it. Code in an
allowlist box can still reach a Mac service that listens on every
interface, through the gateway address. A Docker Desktop box cannot: its
gateway is inside the Docker VM, not on the Mac.

The ``container`` CLI runs only on Apple silicon Macs. Not for production;
the factory refuses it there.
"""

from __future__ import annotations

import asyncio
import codecs
import contextlib
import hashlib
import ipaddress
import json
import logging
import math
import os
import platform
import posixpath
import re
import shlex
import shutil
import subprocess
import uuid
from collections.abc import Awaitable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar, TypeVar

from core.config import LOCAL_CONTAINER_IMAGE_PATTERN, settings

from ...service_gateway.agents.command_groups import process_alive
from ..capabilities import EnvironmentCapabilities, NetworkMode, SandboxSpecError
from ..egress_record import box_secrets, record_calls
from ..environment import JOB_TAG, ExecResult, OutputSink, SandboxEnvironment
from ..errors import SandboxFatalError, SandboxInfraError, StartTimeoutError
from ..local_egress_proxy import HostEgressProxy
from ..resources import ResourceMode, SandboxSpec
from .docker import registry_host

if TYPE_CHECKING:
    # The worker relay imports the blackbox runtimes, which import this package.
    from ...worker.scoped_relay import CallRecorder

logger = logging.getLogger(__name__)

APPLE_CONTAINER_CAPABILITIES = EnvironmentCapabilities(
    name="apple_container",
    network_modes=frozenset({NetworkMode.DENY_ALL, NetworkMode.ALLOWLIST}),
    host_mounts=True,
)

DEFAULT_CONTAINER_BIN = "container"
NO_NETWORK = "none"
NETWORK_SUFFIX = "-net"
JOB_LABEL = "skynet.job"
OWNER_LABEL = "skynet.owner"
# The same name as in desktop/src/main/container-runtime.ts, which removes the VMs of its own app only.
APP_LABEL = "skynet.app"
SANDBOX_LABELS: Mapping[str, str] = {"skynet": "sandbox"}
WORKSPACE_DIR = "/workspace"
EXEC_STATE_DIR = "/run/skynet-exec"
# The same paths, options, sizes and modes as the Docker box. container 1.7.1
# passes the options after the colon unchanged (``Parser.tmpfsMounts``), and
# the guest mount in containerization 0.54.0 turns ``rw``, ``exec``,
# ``noexec`` and ``nosuid`` into mount flags and the rest into tmpfs data
# (``Mount.parseMountOptions``). Exec state has its own small mount, so a
# workload that fills /tmp cannot stop the wrapper from recording its process
# group or its timeout marker.
TMPFS_MOUNTS = (
    f"{WORKSPACE_DIR}:rw,exec,nosuid,mode=1777,size=4g",
    "/tmp:rw,exec,nosuid,mode=1777,size=1g",
    "/etc/codex:rw,noexec,nosuid,mode=0755,size=1m",
    f"{EXEC_STATE_DIR}:rw,noexec,nosuid,mode=1733,size=1m",
)
# Docker gives a box 2 GiB for each CPU. A tmpfs uses VM memory, so the VM
# must hold the 5 GiB of tmpfs space as well as the harness processes.
MEMORY_MB_PER_CPU = 2048
DEFAULT_MEMORY_MB = 4096
_LOCAL_IMAGE = re.compile(LOCAL_CONTAINER_IMAGE_PATTERN)

# PID 1 must answer SIGTERM, or every stop waits the full grace period. It
# exits when the lifetime ($0) ends, so a leaked container stops by itself.
_IDLE_SCRIPT = "trap 'exit 0' TERM; sleep \"$0\" & wait $!"
_CLI_TIMEOUT_SECONDS = 60.0
# A first pull of a large image can take many minutes; ``run`` then only boots.
_PULL_TIMEOUT_SECONDS = 1800.0
_LATE_POLL_SECONDS = 0.5
_STATUS_TIMEOUT_SECONDS = 10.0
_STOP_GRACE_SECONDS = 10
_KILL_GRACE_SECONDS = 15
_GROUP_KILL_SECONDS = 10.0
_TIMEOUT_EXIT_CODE = 124
_NO_GROUP_EXIT_CODE = 125
_MISSING_FILE_EXIT = 3
_READ_CHUNK_BYTES = 65536
_SHELL = ("bash", "--noprofile", "--norc", "-c")
# Reads NUL-terminated NAME=value pairs from stdin, so secrets never appear
# on a command line that ``ps`` in the container or on the Mac shows.
_ENV_LOADER = 'pairs=(); while IFS= read -r -d "" pair; do pairs+=("$pair"); done; exec env -- "${pairs[@]}" "$@"'
# The state files live in the exec state mount, apart from the workload's
# /tmp. The path is fixed, so a command env cannot move them away from the
# kill and marker scripts. Job control (``set -m``) puts the
# command in its own process group, and keeps its stdin, which carries the
# env stream. Bash prints a job notice on its own stderr when it reaps a
# killed job, so the real stderr stays on fd 3 for the command alone. The
# timer leaves a marker, so a command that exits 124 by itself is not a
# timeout. A cancel can come before the wrapper writes the group id: the kill
# leaves a cancel marker, and the wrapper checks it before and after the write.
_STATE = f'state="{EXEC_STATE_DIR}/$1"'
_EXEC_WRAPPER = (
    f"{_STATE}; limit=$2; shift 2; timer=; "
    'if [ -e "$state.cancel" ]; then rm -f -- "$state.cancel"; exit 137; fi; '
    'exec 3>&2 2>/dev/null; set -m; "$@" 2>&3 3>&- & child=$!; '
    'if ! echo "$child" > "$state.pid"; then kill -KILL -- "-$child"; wait "$child"; '
    f'rm -f -- "$state.pid" "$state.cancel"; : > "$state.nogroup"; exit {_NO_GROUP_EXIT_CODE}; fi; '
    'if [ -e "$state.cancel" ]; then kill -KILL -- "-$child" 2>/dev/null; fi; '
    'if [ -n "$limit" ]; then '
    '(sleep "$limit"; : > "$state.timeout"; kill -KILL -- "-$child") >/dev/null 2>&1 3>&- & timer=$!; fi; '
    'set +m; wait "$child"; code=$?; '
    'if [ -n "$timer" ]; then kill -KILL -- "-$timer" 2>/dev/null; fi; rm -f -- "$state.pid" "$state.cancel"; '
    f'if [ -e "$state.timeout" ] && [ "$code" = 137 ]; then exit {_TIMEOUT_EXIT_CODE}; fi; '
    'rm -f -- "$state.timeout"; exit "$code"'
)
_KILL_GROUP_SCRIPT = (
    f'{_STATE}; : > "$state.cancel"; '
    'for _ in 1 2 3 4 5 6 7 8 9 10; do [ -s "$state.pid" ] && break; sleep 0.1; done; '
    'pgid=$(cat -- "$state.pid" 2>/dev/null); rm -f -- "$state.pid" "$state.timeout"; '
    'case $pgid in ""|*[!0-9]*|0|1) exit 0;; esac; kill -KILL -- "-$pgid" 2>/dev/null; exit 0'
)
_MARKER_SCRIPT = f'{_STATE}; test -e "$state.$2" && rm -f -- "$state.$2"'
_WRITE_FILE_SCRIPT = 'mkdir -p -- "$(dirname -- "$1")" && cat > "$1"'
# The model mailbox makes a folder with this prefix as root, so only root can
# write there. Keep it equal to ``ROOT_MAILBOX_PREFIX`` in
# ``core/billing/model_mailbox.py``. The script writes only into a real folder
# that root owns, so the box user cannot lead root's write elsewhere.
_ROOT_MODEL_PREFIX = "/tmp/.app-root-model-"
_ROOT_WRITE_FILE_SCRIPT = (
    'folder=$(dirname -- "$1"); if [ ! -d "$folder" ] || [ -L "$folder" ] || [ ! -O "$folder" ]; then '
    'echo "$folder is not a folder of root" >&2; exit 1; fi; cat > "$1"'
)
_READ_FILE_SCRIPT = f'test -f "$1" || exit {_MISSING_FILE_EXIT}; exec cat -- "$1"'
_NAME_UNSAFE = re.compile(r"[^a-z0-9-]+")
_NAME_DASHES = re.compile(r"-{2,}")
_NAME_STEM_CHARS = 50
_LABEL_VALUE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$")
# The CLI reaches its API server over XPC; these errors mean the container
# system service is not running, which no retry fixes.
_SERVICE_MARKERS = ("container system start", "xpc", "apiserver", "connection invalid")
_NOT_FOUND_MARKERS = ("not found", "notfound", "no such")

_T = TypeVar("_T")


class _CliDeadlineError(SandboxInfraError):
    """Signal that a ``container`` call ran past its deadline and was killed."""


@dataclass(frozen=True)
class _CliResult:
    """Hold the result of one ``container`` call."""

    returncode: int
    stdout: bytes
    stderr: bytes

    @property
    def error_line(self) -> str:
        """Return the last non-empty stderr line, cut to 500 characters."""
        lines = [line for line in self.stderr.decode("utf-8", errors="replace").splitlines() if line.strip()]
        return lines[-1][:500] if lines else f"exit code {self.returncode}"

    def says(self, markers: Sequence[str]) -> bool:
        """Say whether stderr holds one of the markers, ignoring case.

        Args:
            markers: Lowercase text fragments.

        Returns:
            True when one marker is in stderr.
        """
        text = self.stderr.decode("utf-8", errors="replace").lower()
        return any(marker in text for marker in markers)


async def _kill(process: asyncio.subprocess.Process) -> None:
    """Kill a CLI process and wait for it to end.

    Args:
        process: The process to kill.
    """
    with contextlib.suppress(ProcessLookupError):
        process.kill()
    await process.wait()


async def _run_to_end(awaitable: Awaitable[_T]) -> _T:
    """Run a cleanup to its end, even when the task is cancelled during it.

    Args:
        awaitable: The cleanup.

    Returns:
        The cleanup's result.

    Raises:
        asyncio.CancelledError: The task was cancelled during the cleanup.
            The cleanup ended first, and only the first cancel is raised. A
            cleanup error is logged, because the cancel replaces it.
    """
    work = asyncio.ensure_future(awaitable)
    cancelled: asyncio.CancelledError | None = None
    while not work.done():
        try:
            await asyncio.wait({work})
        except asyncio.CancelledError as error:
            cancelled = cancelled or error
    if cancelled is not None:
        if not work.cancelled() and (error := work.exception()) is not None:
            logger.warning("A container cleanup failed during a cancel: %s", type(error).__name__)
        raise cancelled
    return work.result()


async def _cli(
    container_bin: str,
    args: Sequence[str],
    *,
    stdin: bytes | None = None,
    cli_seconds: float = _CLI_TIMEOUT_SECONDS,
    kill_on_cancel: bool = False,
) -> _CliResult:
    """Run one ``container`` command and capture its output.

    Args:
        container_bin: The ``container`` CLI path.
        args: The CLI arguments.
        stdin: Bytes for the command's stdin, or ``None`` for no input.
        cli_seconds: Kill the CLI after this many seconds.
        kill_on_cancel: Kill the CLI at once on a cancel, instead of waiting
            for it to end. Only for a call that creates no container.

    Returns:
        The exit code and the captured output.

    Raises:
        SandboxInfraError: The CLI is missing.
        _CliDeadlineError: The CLI did not finish in time and was killed.
        asyncio.CancelledError: The task was cancelled. When the CLI then ran
            past its deadline, the error's ``__cause__`` is a ``_CliDeadlineError``.
    """
    try:
        process = await asyncio.create_subprocess_exec(
            container_bin,
            *args,
            stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except OSError as error:
        raise SandboxInfraError(f"The container CLI {container_bin!r} could not start: {error}") from error
    # A cancel waits for the CLI to end. A killed ``container run`` can still
    # create its container after a stop by name ran, and that container would
    # then stay.
    communication = asyncio.ensure_future(process.communicate(stdin))
    loop = asyncio.get_running_loop()
    deadline = loop.time() + cli_seconds
    cancelled: asyncio.CancelledError | None = None
    while not communication.done() and loop.time() < deadline:
        try:
            await asyncio.wait({communication}, timeout=deadline - loop.time())
        except asyncio.CancelledError as error:
            cancelled = cancelled or error
            if kill_on_cancel:
                break
    if not communication.done():
        communication.cancel()
        await _run_to_end(_kill(process))
        with contextlib.suppress(asyncio.CancelledError):
            await communication
        if cancelled is not None and kill_on_cancel:
            raise cancelled
        deadline_error = _CliDeadlineError(f"container {args[0] if args else ''} did not finish in {cli_seconds:.0f}s.")
        if cancelled is not None:
            # The caller still needs to know that the CLI was killed, so it
            # can look for a container that the API server creates late.
            raise cancelled from deadline_error
        raise deadline_error
    if cancelled is not None:
        raise cancelled
    stdout, stderr = communication.result()
    return _CliResult(process.returncode or 0, stdout, stderr)


def _container_name(stem: str | None) -> str:
    """Return a container name with a random suffix.

    Args:
        stem: The readable part of the name, or ``None`` for the default.

    Returns:
        ``<stem>-<8 hex chars>`` in ``[a-z0-9-]``, at most 59 characters.
    """
    safe = _NAME_DASHES.sub("-", _NAME_UNSAFE.sub("-", (stem or "").lower()))
    safe = safe.strip("-")[:_NAME_STEM_CHARS].rstrip("-")
    return f"{safe or 'skynet'}-{uuid.uuid4().hex[:8]}"


def _check_mounts(spec: SandboxSpec) -> None:
    """Refuse host mounts that the ``-v host:guest`` argument cannot carry safely.

    Args:
        spec: The sandbox to open.

    Raises:
        SandboxSpecError: A path holds a colon, a comma or a NUL, or a sandbox
            path is the root or overlaps one of the box's tmpfs mounts.
    """
    tmpfs_paths = [mount.split(":", 1)[0] for mount in TMPFS_MOUNTS]
    for mount in spec.mounts:
        for path in (mount.host_path, mount.guest_path):
            # The CLI splits the -v value on ":" and its options on ","; a path with them would change the mount.
            if any(char in path for char in ":,\x00"):
                raise SandboxSpecError(f"A host mount path cannot hold ':', ',' or NUL: {path!r}")
        # normpath folds "/tmp/../workspace" to the path the VM resolves. It keeps a leading "//" (POSIX leaves it
        # implementation-defined), but Linux reads "//workspace" as "/workspace", so fold it too.
        guest = posixpath.normpath("/" + mount.guest_path.lstrip("/")).rstrip("/")
        clashes = (
            guest == tmpfs or guest.startswith(f"{tmpfs}/") or tmpfs.startswith(f"{guest}/") for tmpfs in tmpfs_paths
        )
        if not guest or any(clashes):
            raise SandboxSpecError(
                f"A host mount cannot cover the root or a tmpfs mount of the box: {mount.guest_path!r}"
            )


def _job_label(job_id: str) -> str:
    """Return a label value for a job id that a CLI argument can carry.

    Args:
        job_id: The value of the ``JOB_TAG`` tag.

    Returns:
        The id itself when it is a plain token, else a stable digest, so two
        different ids never share a label.
    """
    if _LABEL_VALUE.match(job_id):
        return job_id
    return "sha256-" + hashlib.sha256(job_id.encode("utf-8")).hexdigest()[:56]


def _env_stream(env: Mapping[str, str]) -> bytes:
    """Encode a command's environment for ``_ENV_LOADER``.

    Args:
        env: The command's environment.

    Returns:
        NUL-terminated ``NAME=value`` pairs.

    Raises:
        SandboxSpecError: A name or value holds a NUL, which no environment can carry.
    """
    if any("\0" in name or "\0" in value for name, value in env.items()):
        raise SandboxSpecError("Sandbox environment names and values cannot contain NUL characters.")
    return "".join(f"{name}={value}\0" for name, value in env.items()).encode("utf-8")


def _check_path(path: str) -> str:
    """Refuse a sandbox path that no shell argument can carry.

    Args:
        path: An absolute path, or a path relative to the container's working directory.

    Returns:
        The path, unchanged.

    Raises:
        SandboxSpecError: The path is empty or holds a NUL.
    """
    if not path or "\0" in path:
        raise SandboxSpecError(f"Invalid sandbox path: {path!r}")
    return path


def _resource_args(spec: SandboxSpec) -> list[str]:
    """Map the spec's resource request onto ``container run`` options.

    The VM gets exactly the size it asks for, so every mode but ``IGNORE``
    sets it. With no memory request, the VM gets 2 GiB for each CPU, as a
    Docker box does. ``IGNORE`` keeps the CLI's CPU count but still sets
    ``DEFAULT_MEMORY_MB``, because the CLI default is too small. The CLI has
    no disk size option, so ``disk_mb`` has no effect.

    Args:
        spec: The sandbox spec.

    Returns:
        The ``--cpus`` and ``--memory`` options; only ``--memory`` for ``IGNORE``.
    """
    request = spec.resources
    if request.mode is ResourceMode.IGNORE:
        return ["--memory", f"{DEFAULT_MEMORY_MB}M"]
    memory_mb = request.memory_mb or request.cpus * MEMORY_MB_PER_CPU
    return ["--cpus", str(request.cpus), "--memory", f"{memory_mb}M"]


def _label_args(labels: Mapping[str, str]) -> list[str]:
    """Return one ``--label`` option for each label.

    Args:
        labels: The container labels.

    Returns:
        The CLI options.
    """
    args: list[str] = []
    for key, value in labels.items():
        args += ["--label", f"{key}={value}"]
    return args


def _service_error(action: str, result: _CliResult) -> SandboxFatalError | SandboxInfraError:
    """Return the error for a failed ``container`` call.

    Args:
        action: What the call did, for the message.
        result: The failed CLI result.

    Returns:
        A fatal error when the container system service is down, else an infra error.
    """
    if result.says(_SERVICE_MARKERS):
        return SandboxFatalError(f"{action}: {result.error_line}. Run container system start.")
    return SandboxInfraError(f"{action}: {result.error_line}")


async def _pump(name: str, reader: asyncio.StreamReader, captured: list[str], on_output: OutputSink | None) -> None:
    """Read one output pipe to its end and hand each chunk to the sink.

    Args:
        name: ``stdout`` or ``stderr``.
        reader: The pipe.
        captured: Receives each decoded chunk.
        on_output: Receives ``(name, text)`` for each chunk, or ``None``.
    """
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    while True:
        chunk = await reader.read(_READ_CHUNK_BYTES)
        text = decoder.decode(chunk, final=not chunk)
        if text:
            captured.append(text)
            if on_output is not None:
                on_output(name, text)
        if not chunk:
            return


async def _feed(writer: asyncio.StreamWriter, data: bytes) -> None:
    """Write bytes to a process's stdin, then close it.

    Args:
        writer: The stdin pipe.
        data: The bytes to write.
    """
    # A CLI that exits early (a stopped container) closes the pipe; its exit
    # code and stderr then report why.
    with contextlib.suppress(BrokenPipeError, ConnectionResetError):
        writer.write(data)
        await writer.drain()
    with contextlib.suppress(BrokenPipeError, ConnectionResetError):
        writer.close()
        await writer.wait_closed()


def _listed_containers(stdout: bytes) -> list[tuple[str, Mapping[str, Any]]]:
    """Read the names and labels from ``container list --format json``.

    Args:
        stdout: The CLI output: a JSON list of container snapshots.

    Returns:
        ``(name, labels)`` for each container.

    Raises:
        ValueError: The output is not JSON.
        TypeError: The JSON is not a list.
    """
    items = json.loads(stdout or b"[]")
    if not isinstance(items, list):
        raise TypeError("container list did not send a JSON list.")
    listed: list[tuple[str, Mapping[str, Any]]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        # A snapshot keeps its id and labels under "configuration".
        raw = item.get("configuration")
        config = raw if isinstance(raw, dict) else item
        name = config.get("id")
        labels = config.get("labels")
        if isinstance(name, str) and name and isinstance(labels, dict):
            listed.append((name, labels))
    return listed


class AppleContainerEnvironment(SandboxEnvironment):
    """Run one sandbox as a container in a lightweight VM on an Apple silicon Mac.

    The ``container`` CLI must be installed and its system service started
    (``container system start``). Development only: the factory never allows
    it in production.
    """

    capabilities = APPLE_CONTAINER_CAPABILITIES
    default_container_bin: ClassVar[str] = DEFAULT_CONTAINER_BIN
    ready_seconds: ClassVar[float] = 120.0
    poll_seconds: ClassVar[float] = 0.5
    late_run_seconds: ClassVar[float] = 15.0

    def __init__(
        self,
        spec: SandboxSpec,
        *,
        image: str | None = None,
        container_bin: str | None = None,
        pull_credentials: tuple[str, str] | None = None,
        recorder: CallRecorder | None = None,
    ) -> None:
        """Check the spec and choose the image.

        Args:
            spec: The sandbox to open.
            image: The image to boot when the spec names none. The CLI must
                be able to pull it; no image is built.
            container_bin: The ``container`` CLI path; the default is
                ``default_container_bin``.
            pull_credentials: The (username, password) that read the image's
                registry, or ``None`` for a public image or an earlier login.
            recorder: Writes each egress proxy request into the run record,
                or ``None`` outside a run.

        Raises:
            SandboxSpecError: The spec breaks a provider rule or names no image.
        """
        super().__init__(spec)
        _check_mounts(spec)
        self._image = spec.image or image
        if not self._image:
            raise SandboxSpecError("The Apple container sandbox needs an image in the spec or the provider.")
        self._bin = container_bin or self.default_container_bin
        self._pull_credentials = pull_credentials
        self._recorder = recorder
        self._name: str | None = None
        self._network: str | None = None
        self._proxy: HostEgressProxy | None = None
        self._egress_rows = 0
        self._stopped = False

    @property
    def container_name(self) -> str | None:
        """Return the container name, or ``None`` before start."""
        return self._name

    @classmethod
    def preflight(cls, container_bin: str | None = None) -> None:
        """Check for an Apple silicon Mac, the CLI on PATH and a running system service.

        Args:
            container_bin: The CLI name or path. ``None`` uses ``default_container_bin``.

        Raises:
            SandboxFatalError: The host is not an Apple silicon Mac, the CLI is
                missing, or ``container system status`` fails.
        """
        if platform.system() != "Darwin" or platform.machine() != "arm64":
            raise SandboxFatalError("The Apple container sandbox runs only on an Apple silicon Mac (macOS on arm64).")
        wanted = container_bin or cls.default_container_bin
        found = shutil.which(wanted)
        if found is None:
            raise SandboxFatalError(f"The Apple container sandbox needs the container CLI ({wanted!r}) on PATH.")
        try:
            result = subprocess.run(
                [found, "system", "status"], capture_output=True, timeout=_STATUS_TIMEOUT_SECONDS, check=False
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise SandboxFatalError(f"container system status did not answer: {error}") from error
        if result.returncode != 0:
            detail = _CliResult(result.returncode, result.stdout, result.stderr).error_line
            raise SandboxFatalError(
                f"The container system service is not running. Run container system start. ({detail})"
            )

    def _labels(self) -> dict[str, str]:
        """Return the labels of the box's container and network.

        Returns:
            The sandbox labels, the app label of a named desktop copy, and the
            job and owner process labels when the spec names a job.
        """
        labels = dict(SANDBOX_LABELS)
        if settings.sandbox_app_name:
            labels[APP_LABEL] = settings.sandbox_app_name
        job = self.spec.tags.get(JOB_TAG)
        if not job:
            return labels
        # All backends of one macOS user share one container service; the owner
        # pid lets the startup cleanup keep the VMs of another live backend.
        return {**labels, JOB_LABEL: _job_label(job), OWNER_LABEL: str(os.getpid())}

    def _lifetime(self) -> int:
        """Return the spec lifetime in whole seconds.

        Returns:
            At least 1.
        """
        return max(1, math.ceil(self.spec.lifetime_seconds))

    def _run_args(self, name: str) -> list[str]:
        """Build the ``container run`` arguments. They hold no environment value.

        Args:
            name: The container name.

        Returns:
            The CLI arguments.
        """
        network = self._network or NO_NETWORK
        return [
            "run",
            "--detach",
            "--name",
            name,
            *_label_args(self._labels()),
            "--network",
            network,
            "--no-dns",
            *_resource_args(self.spec),
            *[item for path in TMPFS_MOUNTS for item in ("--tmpfs", path)],
            *[item for mount in self.spec.mounts for item in ("-v", f"{mount.host_path}:{mount.guest_path}")],
            "--workdir",
            WORKSPACE_DIR,
            str(self._image),
            "sh",
            "-c",
            _IDLE_SCRIPT,
            str(self._lifetime()),
        ]

    async def start(self) -> None:
        """Create the container and wait until a command can run in it.

        An allowlist box first gets its own host-only network, and its egress
        proxy starts once the VM is up. When any step fails, the box removes
        the proxy, the container and the network before the error goes on.

        Raises:
            RuntimeError: The sandbox was already started.
            SandboxFatalError: The container system service is not running.
            SandboxInfraError: The CLI could not log in to the registry, could
                not pull the image, could not create the network, or refused
                the container; or the egress proxy did not start.
            StartTimeoutError: No command ran within ``ready_seconds``.
            asyncio.CancelledError: The task was cancelled. A cancel during the
                pull kills it at once. A cancel during ``run`` waits for the CLI
                to end, and for the late-container search when the CLI was killed.
        """
        if self._name is not None:
            raise RuntimeError("The Apple container sandbox was already started.")
        try:
            await self._start(_container_name(self.spec.name))
        except BaseException:
            if self._network is not None:
                await self.stop()
            raise

    async def _start(self, name: str) -> None:
        """Pull the image, create the network, boot the container and start its egress proxy.

        Args:
            name: The container name.

        Raises:
            SandboxFatalError: The container system service is not running.
            SandboxInfraError: A CLI step failed, or the egress proxy did not start.
            StartTimeoutError: No command ran within ``ready_seconds``.
        """
        if self._pull_credentials is not None:
            username, password = self._pull_credentials
            # The password goes over stdin, so ``ps`` never shows it. A login
            # creates no container, so a cancel can kill it at once.
            login = await _cli(
                self._bin,
                ["registry", "login", "--username", username, "--password-stdin", registry_host(str(self._image))],
                stdin=password.encode(),
                kill_on_cancel=True,
            )
            if login.returncode != 0:
                raise _service_error(f"The container CLI could not log in to pull the image {self._image}", login)
        if not _LOCAL_IMAGE.fullmatch(str(self._image)):
            # A pull creates no container, so a cancel can kill it at once.
            pulled = await _cli(
                self._bin,
                ["image", "pull", "--progress", "none", str(self._image)],
                cli_seconds=_PULL_TIMEOUT_SECONDS,
                kill_on_cancel=True,
            )
            if pulled.returncode != 0:
                raise _service_error(f"The container CLI could not pull the image {self._image}", pulled)
        self._name = name
        if self.spec.allowed_hosts:
            await self._create_network(f"{name}{NETWORK_SUFFIX}")
        try:
            result = await _cli(self._bin, self._run_args(name))
        except _CliDeadlineError:
            await _run_to_end(self._remove_late_container(name))
            raise
        except asyncio.CancelledError as error:
            if isinstance(error.__cause__, _CliDeadlineError):
                await _run_to_end(self._remove_late_container(name))
            raise
        if result.returncode != 0:
            raise _service_error(f"The container CLI refused the sandbox {name}", result)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.ready_seconds
        while True:
            probe = await _cli(self._bin, self._exec_args(name, "true"))
            if probe.returncode == 0:
                break
            if probe.says(_SERVICE_MARKERS):
                raise _service_error(f"The container CLI lost the sandbox {name}", probe)
            if loop.time() >= deadline:
                raise StartTimeoutError(self.ready_seconds)
            await asyncio.sleep(self.poll_seconds)
        if self._network is not None:
            # The Mac gets the gateway address once a VM is on the network, so
            # the proxy binds only now. No command runs before start returns.
            gateway, subnet = await self._gateway(self._network)
            self._proxy = HostEgressProxy(self.spec.allowed_hosts, self._lifetime())
            await self._proxy.start(gateway, subnet)

    async def _create_network(self, network: str) -> None:
        """Create the box's own host-only network.

        Args:
            network: The network name.

        Raises:
            SandboxInfraError: The CLI refused the network, for example on a Mac before macOS 26.
            SandboxFatalError: The container system service is not running.
        """
        # Set first, so a failed or killed create still ends in a delete: the
        # API server can finish the network after its client is gone.
        self._network = network
        args = ["network", "create", "--internal", *_label_args(self._labels()), network]
        try:
            created = await _cli(self._bin, args)
        except _CliDeadlineError:
            await _run_to_end(self._remove_late_network(network))
            raise
        except asyncio.CancelledError as error:
            if isinstance(error.__cause__, _CliDeadlineError):
                await _run_to_end(self._remove_late_network(network))
            raise
        if created.returncode != 0:
            raise _service_error(f"The container CLI could not create the network {network}", created)

    async def _gateway(self, network: str) -> tuple[str, str]:
        """Return the Mac's address on the box's network, and the network's subnet.

        Both come from one ``network inspect``, so the proxy serves only the
        network that it listens on.

        Args:
            network: The network name.

        Returns:
            The network's IPv4 gateway address and its IPv4 subnet in CIDR form.

        Raises:
            SandboxInfraError: The CLI gave no private IPv4 gateway and subnet for the network.
        """
        inspected = await _cli(self._bin, ["network", "inspect", network])
        if inspected.returncode != 0:
            raise _service_error(f"The container CLI could not inspect the network {network}", inspected)
        try:
            items = json.loads(inspected.stdout or b"[]")
            status = items[0]["status"]
            gateway = ipaddress.IPv4Address(status["ipv4Gateway"])
            subnet = ipaddress.IPv4Network(status["ipv4Subnet"], strict=False)
        except (ValueError, TypeError, KeyError, IndexError) as error:
            raise SandboxInfraError(f"The container CLI gave no gateway for the network {network}.") from error
        # 0.0.0.0 counts as private; binding it would open the proxy on every interface of the Mac.
        if not gateway.is_private or gateway.is_unspecified:
            raise SandboxInfraError(f"The network {network} has a public gateway address {gateway}.")
        if not subnet.is_private:
            raise SandboxInfraError(f"The network {network} has a public subnet {subnet}.")
        return str(gateway), str(subnet)

    async def _remove_late_network(self, network: str) -> None:
        """Wait a short time for a network that a killed ``network create`` client can still create, and delete it.

        The API server, not the client, creates the network, so it can appear
        after the delete in ``stop`` already ran. Nothing else deletes it. A
        failure is logged.

        Args:
            network: The network name.
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.late_run_seconds
        while True:
            try:
                inspected = await _cli(self._bin, ["network", "inspect", network], cli_seconds=_STATUS_TIMEOUT_SECONDS)
                found = inspected.returncode == 0
            except SandboxInfraError as error:
                logger.warning(
                    "Could not inspect the Apple container network %s after a killed create: %s", network, error
                )
                found = False
            if found:
                await _remove_network(self._bin, network)
                return
            if loop.time() >= deadline:
                return
            await asyncio.sleep(_LATE_POLL_SECONDS)

    async def _remove_late_container(self, name: str) -> None:
        """Wait a short time for a container that a killed ``run`` client can still create, and remove it.

        The API server, not the client, creates the container, so it can
        appear after the stop by name in ``stop`` already ran. A failure is
        logged; the idle process still exits when the lifetime ends.

        Args:
            name: The container name.
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.late_run_seconds
        while True:
            try:
                listed = await _cli(
                    self._bin, ["list", "--all", "--format", "json"], cli_seconds=_STATUS_TIMEOUT_SECONDS
                )
                names = {item for item, _ in _listed_containers(listed.stdout)} if listed.returncode == 0 else set()
            except (SandboxInfraError, ValueError, TypeError) as error:
                logger.warning("Could not list the Apple container sandboxes after a killed run of %s: %s", name, error)
                names = set()
            if name in names:
                await _remove_container(self._bin, name)
                return
            if loop.time() >= deadline:
                return
            await asyncio.sleep(_LATE_POLL_SECONDS)

    def _exec_args(self, name: str, *argv: str, stdin: bool = False, root: bool = False) -> list[str]:
        """Build the ``container exec`` arguments for one command in the container.

        Args:
            name: The container name.
            *argv: The command and its arguments.
            stdin: Pass the client's stdin to the command.
            root: Run the command as root instead of the image's user.

        Returns:
            The CLI arguments.
        """
        options = (["--interactive"] if stdin else []) + (["--user", "root"] if root else [])
        return ["exec", *options, name, *argv]

    async def stop(self) -> None:
        """Stop the egress proxy, then remove the container and its network.

        Do nothing before start or after a stop. A cancel waits until the
        removal ends, then reaches the caller, so a cancelled stop never skips
        it. A failure is logged; the idle process and the proxy still exit
        when the lifetime ends.

        Raises:
            asyncio.CancelledError: The task was cancelled during the removal.
        """
        if self._name is None or self._stopped:
            return
        self._stopped = True
        await _run_to_end(self._remove_all(self._name))

    async def _remove_all(self, name: str) -> None:
        """Stop and record the proxy, remove the container, then delete the network. Never raises an Exception.

        Args:
            name: The container name.
        """
        proxy, self._proxy = self._proxy, None
        if proxy is not None:
            await self._record_egress(await proxy.stop())
        await _remove_container(self._bin, name)
        network, self._network = self._network, None
        if network is not None:
            await _remove_network(self._bin, network)

    async def _record_egress(self, log: bytes) -> None:
        """Write each request that the proxy logged into the run record. Never raises an Exception.

        Args:
            log: The end of the proxy's output.
        """
        if self._recorder is None or not log:
            return
        try:
            # Each record is a synchronous database write, so it runs off the event loop.
            self._egress_rows += await asyncio.to_thread(
                record_calls, self._recorder, log, box_secrets(self.spec.env), box_rows=self._egress_rows
            )
        except Exception as error:
            logger.warning("Could not record the egress requests of %s: %s", self._name, error)

    def _require_running(self) -> str:
        """Return the container name of a started, not stopped sandbox.

        Returns:
            The container name.

        Raises:
            RuntimeError: The sandbox is not running.
        """
        if self._name is None or self._stopped:
            raise RuntimeError("The Apple container sandbox is not running.")
        return self._name

    async def exec(
        self,
        command: str,
        *,
        cwd: str | None = None,
        env: Mapping[str, str] | None = None,
        timeout_sec: float | None = None,
        on_output: OutputSink | None = None,
        sudo: bool = False,
    ) -> ExecResult:
        """Run one shell command in the container and stream its output.

        Args:
            command: The shell command, run by ``bash --noprofile --norc -c``.
            cwd: The working directory; the default is ``/workspace``.
            env: Extra environment variables for this command.
            timeout_sec: After this long, kill the command's process group and
                return ``timed_out=True``; ``None`` sets no limit.
            on_output: Receives ``(stream, text)`` chunks while the command runs.
            sudo: Run the command as root instead of the image's user.

        Returns:
            The exit code, the captured output and whether the timeout fired.

        Raises:
            SandboxInfraError: The command ran past its kill deadline, the
                container could not record the command's process group, or the
                CLI is missing. A timeout, a cancel or an error kills the
                command's process group in the container first.
        """
        name = self._require_running()
        state = uuid.uuid4().hex
        limit = ""
        deadline: float | None = None
        if timeout_sec is not None:
            seconds = max(1, math.ceil(timeout_sec))
            limit = str(seconds)
            deadline = seconds + _KILL_GRACE_SECONDS
        proxy_env = self._proxy.env() if self._proxy is not None else {}
        stream = _env_stream({**proxy_env, **self.spec.env, **(env or {})})
        script = f"cd -- {shlex.quote(cwd)} && {command}" if cwd else command
        argv = [*_SHELL, _EXEC_WRAPPER, "skynet-exec", state, limit, *_SHELL, _ENV_LOADER, "skynet-env"]
        args = self._exec_args(name, *argv, *_SHELL, script, stdin=True, root=sudo)
        try:
            process = await asyncio.create_subprocess_exec(
                self._bin,
                *args,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except OSError as error:
            raise SandboxInfraError(f"The container CLI {self._bin!r} could not start: {error}") from error
        assert process.stdin is not None
        assert process.stdout is not None
        assert process.stderr is not None
        captured: dict[str, list[str]] = {"stdout": [], "stderr": []}
        try:
            async with asyncio.timeout(deadline):
                await asyncio.gather(
                    _feed(process.stdin, stream),
                    _pump("stdout", process.stdout, captured["stdout"], on_output),
                    _pump("stderr", process.stderr, captured["stderr"], on_output),
                )
                exit_code = await process.wait()
        except TimeoutError as error:
            await self._stop_command(process, name, state)
            raise SandboxInfraError(
                f"The command still ran {_KILL_GRACE_SECONDS}s past its {timeout_sec}s timeout: {command[:200]}"
            ) from error
        except BaseException:
            await self._stop_command(process, name, state)
            raise
        if exit_code == _NO_GROUP_EXIT_CODE and await self._take_marker(name, state, "nogroup"):
            raise SandboxInfraError(
                f"The container could not record the command's process group, so the command was killed: "
                f"{command[:200]}"
            )
        timed_out = bool(limit) and exit_code == _TIMEOUT_EXIT_CODE and await self._take_marker(name, state, "timeout")
        return ExecResult(
            exit_code=exit_code,
            stdout="".join(captured["stdout"]),
            stderr="".join(captured["stderr"]),
            timed_out=timed_out,
        )

    async def _stop_command(self, process: asyncio.subprocess.Process, name: str, state: str) -> None:
        """Kill a command's process group in the container, then its ``container exec`` client.

        The group kill runs as root, because a ``sudo`` command's group
        belongs to root. It is best effort and bounded; a failure is logged,
        so the error or cancel that stopped the command still reaches the caller.

        Args:
            process: The ``container exec`` client.
            name: The container name.
            state: The command's state id.
        """
        try:
            await _cli(
                self._bin,
                self._exec_args(name, *_SHELL, _KILL_GROUP_SCRIPT, "skynet-kill", state, root=True),
                cli_seconds=_GROUP_KILL_SECONDS,
            )
        except Exception as error:
            logger.warning("Could not kill a command in the Apple container sandbox %s: %s", name, error)
        finally:
            await _kill(process)

    async def _take_marker(self, name: str, state: str, marker: str) -> bool:
        """Read and remove one marker file that the exec wrapper left.

        Args:
            name: The container name.
            state: The command's state id.
            marker: The marker suffix: ``timeout`` or ``nogroup``.

        Returns:
            True when the marker was there.
        """
        args = self._exec_args(name, *_SHELL, _MARKER_SCRIPT, "skynet-marker", state, marker, root=True)
        result = await _cli(self._bin, args)
        return result.returncode == 0

    async def upload_files(self, files: Mapping[str, str]) -> None:
        """Write text files into the container, creating parent directories.

        A file in a root model mailbox folder is written as root; every other
        file is written as the image's user.

        Args:
            files: Maps each sandbox path to its text content. A relative
                path is relative to the container's working directory.

        Raises:
            SandboxInfraError: The container refused a file.
            SandboxSpecError: A path is empty or holds a NUL.
        """
        name = self._require_running()
        for path, text in files.items():
            target = _check_path(path)
            script = _WRITE_FILE_SCRIPT
            normal = posixpath.normpath(target)
            root = normal.startswith(_ROOT_MODEL_PREFIX)
            if root:
                target, script = normal, _ROOT_WRITE_FILE_SCRIPT
            args = self._exec_args(name, *_SHELL, script, "skynet-write", target, stdin=True, root=root)
            result = await _cli(self._bin, args, stdin=text.encode("utf-8"))
            if result.returncode != 0:
                raise SandboxInfraError(
                    f"Could not write {path!r} into the Apple container sandbox: {result.error_line}"
                )

    async def download_file(self, path: str) -> str | None:
        """Read one text file from the container.

        Args:
            path: The sandbox path. A relative path is relative to the
                container's working directory.

        Returns:
            The file content, or ``None`` when no regular file is there.

        Raises:
            SandboxInfraError: The container could not be read.
            SandboxSpecError: The path is empty or holds a NUL.
        """
        name = self._require_running()
        args = self._exec_args(name, *_SHELL, _READ_FILE_SCRIPT, "skynet-read", _check_path(path))
        result = await _cli(self._bin, args)
        if result.returncode == _MISSING_FILE_EXIT:
            return None
        if result.returncode != 0:
            raise SandboxInfraError(f"Could not read {path!r} from the Apple container sandbox: {result.error_line}")
        return result.stdout.decode("utf-8", errors="replace")

    @classmethod
    async def stop_job_sandboxes(cls, job_id: str, *, container_bin: str | None = None) -> int:
        """Remove every container of a job and its network. A failure on one container is logged and skipped.

        Args:
            job_id: The value of the ``JOB_TAG`` tag.
            container_bin: The ``container`` CLI path; the default is ``default_container_bin``.

        Returns:
            The number of containers removed.
        """
        container_bin = container_bin or cls.default_container_bin
        label = _job_label(job_id)
        stopped = 0
        for name, job, _ in await _job_containers(container_bin, f"of job {job_id}"):
            if job == label and await _remove_job_box(container_bin, name):
                stopped += 1
        return stopped

    @classmethod
    async def remove_orphan_job_sandboxes(cls, *, container_bin: str | None = None) -> int:
        """Remove every job container whose owner process is gone, and its network.

        A failure on one container is logged and skipped. Call it only when no
        run of this backend owns a box, for example at worker start: a killed
        backend leaves its job VMs running until their lifetime ends, and each
        VM holds memory and CPU on the Mac (SKY-1128). Another live backend of
        the same macOS user shares the container service, so its VMs stay.

        Args:
            container_bin: The ``container`` CLI path; the default is ``default_container_bin``.

        Returns:
            The number of containers removed.
        """
        container_bin = container_bin or cls.default_container_bin
        stopped = 0
        for name, _, owner in await _job_containers(container_bin, "left by an earlier backend"):
            if not _process_alive(owner) and await _remove_job_box(container_bin, name):
                stopped += 1
        return stopped


async def _job_containers(container_bin: str, subject: str) -> list[tuple[str, str, str | None]]:
    """List the Skynet sandbox containers that carry a job label. Never raises an Exception.

    The CLI has no label filter, so the provider lists every container and
    matches the labels itself.

    Args:
        container_bin: The ``container`` CLI path.
        subject: The words after "sandboxes" in a log line, for example ``"of job j"``.

    Returns:
        ``(name, job label, owner label)`` for each job container, or an
        empty list when the list fails. The owner is ``None`` when the label is
        missing or not a string.
    """
    try:
        listed = await _cli(container_bin, ["list", "--all", "--format", "json"])
    except SandboxInfraError as error:
        logger.warning("Could not list the Apple container sandboxes %s: %s", subject, error)
        return []
    if listed.returncode != 0:
        logger.warning("Could not list the Apple container sandboxes %s: %s", subject, listed.error_line)
        return []
    try:
        containers = _listed_containers(listed.stdout)
    except (ValueError, TypeError) as error:
        logger.warning("Could not read the Apple container sandboxes %s: %s", subject, error)
        return []
    jobs: list[tuple[str, str, str | None]] = []
    for name, labels in containers:
        owned = all(labels.get(key) == value for key, value in SANDBOX_LABELS.items())
        job = labels.get(JOB_LABEL)
        owner = labels.get(OWNER_LABEL)
        if owned and isinstance(job, str) and job:
            jobs.append((name, job, owner if isinstance(owner, str) else None))
    return jobs


def _process_alive(owner: str | None) -> bool:
    """Return whether the process named by an owner label still runs.

    Args:
        owner: The owner label value, a process id.

    Returns:
        False when the label is missing or not a valid process id, as on a
        VM of an older build, or when no process has the id.
    """
    if owner is None or not (owner.isascii() and owner.isdigit()) or int(owner) <= 0:
        return False
    try:
        return process_alive(int(owner))
    except OverflowError:
        return False


async def _remove_job_box(container_bin: str, name: str) -> bool:
    """Remove one job container, then its allowlist network. Never raises an Exception.

    A deny-all box has no network; the delete then reports not found, which
    ``_remove_network`` does not log.

    Args:
        container_bin: The ``container`` CLI path.
        name: The container name.

    Returns:
        True when the container is gone.
    """
    if not await _remove_container(container_bin, name):
        return False
    await _remove_network(container_bin, f"{name}{NETWORK_SUFFIX}")
    return True


async def _remove_network(container_bin: str, network: str) -> None:
    """Delete one network and log a failure. Never raises an Exception.

    Args:
        container_bin: The ``container`` CLI path.
        network: The network name.
    """
    try:
        deleted = await _cli(container_bin, ["network", "delete", network])
    except SandboxInfraError as error:
        logger.warning("Could not delete the Apple container network %s: %s", network, error)
        return
    if deleted.returncode != 0 and not deleted.says(_NOT_FOUND_MARKERS):
        logger.warning("Could not delete the Apple container network %s: %s", network, deleted.error_line)


async def _remove_container(container_bin: str, name: str) -> bool:
    """Stop and delete one container and log a failure. Never raises an Exception.

    Args:
        container_bin: The ``container`` CLI path.
        name: The container name.

    Returns:
        True when the CLI confirmed the delete, or the container was already gone.
    """
    try:
        stopped = await _cli(container_bin, ["stop", "--time", str(_STOP_GRACE_SECONDS), name])
        if stopped.returncode != 0 and not stopped.says(_NOT_FOUND_MARKERS):
            # The delete below still runs: a container that already exited
            # can refuse a stop.
            logger.info("container stop %s failed: %s", name, stopped.error_line)
        deleted = await _cli(container_bin, ["delete", name])
    except SandboxInfraError as error:
        logger.warning("Could not remove the Apple container sandbox %s: %s", name, error)
        return False
    if deleted.returncode != 0 and not deleted.says(_NOT_FOUND_MARKERS):
        logger.warning("Could not remove the Apple container sandbox %s: %s", name, deleted.error_line)
        return False
    return True
