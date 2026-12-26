"""Async Docker sandbox provider for local development, with an egress proxy for allowlists.

Ported from Skynet's sync ``blackbox/docker_sandbox.py``. Changes: every
Docker CLI call runs through ``asyncio.create_subprocess_exec`` instead of
``subprocess`` and pump threads, the box implements ``SandboxEnvironment``,
and the network policy can change after start (deny-all and allowlist). The
box writes each proxy request into the run record before the proxy goes away
(SKY-634).

Harbor runs a compose project with an egress sidecar. This provider keeps
Skynet's per-box proxy container instead: it is the same sidecar pattern
without compose, it runs on the box's own image (Docker pulls no other
image), and ``docker_egress_proxy.py`` is already hardened and tested.

Open egress is refused: Docker has no edge policy, and its default bridge
reaches services that listen only on the host's loopback. A box is offline,
or it reaches only its allowlisted hosts on port 443 through the proxy.

A box image is a local image, or a registry image pinned by digest
(SKY-889). Docker pulls only a digest image that this machine does not
have, before any box object exists; ``docker run`` itself never pulls.

The host can be Windows (SKY-1472): the boxes are Linux containers there too,
the limits are the same, and files cross only as tar streams over stdin and
stdout, never as a host mount.
"""

from __future__ import annotations

import asyncio
import base64
import codecs
import contextlib
import hashlib
import io
import json
import logging
import math
import os
import posixpath
import re
import tarfile
import tempfile
import time
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from ...config import settings
from ...platform_compat import IS_WINDOWS, kill_tree, new_group_kwargs
from ..capabilities import EnvironmentCapabilities, NetworkMode, SandboxSpecError
from ..egress_record import LOG_LINES, PROXY_SOURCE, READY_MARKER, box_secrets, record_calls
from ..environment import JOB_TAG, ExecResult, NetworkPolicy, OutputSink, SandboxEnvironment
from ..errors import SandboxInfraError
from ..resources import ResourceMode, SandboxSpec
from ..transfer import unpack

if TYPE_CHECKING:
    # The worker relay imports the blackbox runtimes, which import this package.
    from ...worker.scoped_relay import CallRecorder

logger = logging.getLogger(__name__)

DOCKER_CAPABILITIES = EnvironmentCapabilities(
    name="docker",
    network_modes=frozenset({NetworkMode.DENY_ALL, NetworkMode.ALLOWLIST}),
    dynamic_network_policy=True,
    max_vcpus=32,
    even_vcpus=True,
    memory_mb_per_vcpu=2048,
)

DEFAULT_DOCKER_BIN = "docker"
WORKSPACE_DIR = "/workspace"
EXEC_STATE_DIR = "/run/skynet-exec"
DOCKER_JOB_LABEL = "skynet.job"
# Names the backend that opened a box, only on Windows (SKY-1472).
OWNER_LABEL = "skynet.owner"
# The legacy runtime uses the same label, so one idle-network sweep and one
# job sweep cover the boxes of both runtimes while callers move over.
SANDBOX_LABELS: Mapping[str, str] = {"skynet": "blackbox"}
ROLE_LABEL = "skynet.role"
EGRESS_ROLE = "egress"

_EGRESS_PROXY_SOURCE = PROXY_SOURCE

_TMPFS_MOUNTS = (
    f"{WORKSPACE_DIR}:rw,exec,nosuid,mode=1777,size=4g",
    "/tmp:rw,exec,nosuid,mode=1777,size=1g",
    "/etc/codex:rw,noexec,nosuid,mode=0755,size=1m",
    # Exec state lives apart from /tmp, so a workload that fills /tmp cannot
    # stop the wrapper from recording its process group. Mode 1733 lets a
    # wrapper that runs as any user create its files, but no one else can
    # list the directory, and the sticky bit stops other users from removing
    # them. A workload that runs as the wrapper's own user can still find and
    # change them; no file mode can stop that.
    f"{EXEC_STATE_DIR}:rw,noexec,nosuid,mode=1733,size=1m",
)
_PIDS_LIMIT = 1024
_CLI_TIMEOUT_SECONDS = 60.0
# A first pull of a large user image can take many minutes.
_PULL_TIMEOUT_SECONDS = 1800.0
_HOST_PATTERN = r"[a-zA-Z0-9](?:[a-zA-Z0-9-]*[a-zA-Z0-9])?(?:\.[a-zA-Z0-9](?:[a-zA-Z0-9-]*[a-zA-Z0-9])?)*(?::[0-9]+)?"
_PATH_PATTERN = r"[a-z0-9]+(?:(?:[._]|__|-+)[a-z0-9]+)*"
# Only a reference pinned by digest is pulled: a mutable tag can change under a
# run. The strict grammar refuses a leading ``-`` (a CLI option) and any ``@``
# or user info before the digest.
_DIGEST_IMAGE = re.compile(rf"(?:{_HOST_PATTERN}/)?{_PATH_PATTERN}(?:/{_PATH_PATTERN})*@sha256:[0-9a-f]{{64}}")
# Docker's global options that take their value as the next argument.
_GLOBAL_VALUE_OPTIONS = frozenset(
    {"--config", "-c", "--context", "-H", "--host", "-l", "--log-level", "--tlscacert", "--tlscert", "--tlskey"}
)
_DOCKER_HUB_HOSTS = frozenset({"docker.io", "index.docker.io", "registry-1.docker.io"})
# Docker's own key for Docker Hub in a config file's ``auths``.
_DOCKER_HUB_AUTH = "https://index.docker.io/v1/"
_KILL_GRACE_SECONDS = 15
_GROUP_KILL_SECONDS = 10.0
_TIMEOUT_EXIT_CODE = 124
_NO_GROUP_EXIT_CODE = 125
_READ_CHUNK_BYTES = 65536
_SHELL = ("bash", "--noprofile", "--norc", "-c")
# Reads NUL-terminated NAME=value pairs from stdin, so secrets never appear
# on a command line that ``ps`` or ``docker inspect`` shows.
_ENV_LOADER = 'pairs=(); while IFS= read -r -d "" pair; do pairs+=("$pair"); done; exec env -- "${pairs[@]}" "$@"'
# A Windows command line holds at most 32,767 characters, and some commands carry a
# whole script. So on Windows the command is the first record on stdin. A cut
# record means that the client died, and part of a command must never run.
_WINDOWS_ENV_LOADER = (
    'IFS= read -r -d "" command || exit 137; pairs=(); while IFS= read -r -d "" pair; do pairs+=("$pair"); done; '
    'exec env -- "${pairs[@]}" "$@" "$command"'
)
# Runs the command as its own process group, so a timeout or a cancel can
# kill every process that the command started. Killing the ``docker exec``
# client does not stop the command in the box. Job control (``set -m``) gives
# the group without ``setsid``, which some images lack. Bash still prints a
# job notice ("Killed ...") on its own stderr when it reaps a killed job, so
# the wrapper keeps the real stderr on fd 3 for the command alone and sends
# its own stderr to /dev/null. The timer leaves a marker file, so a command
# that exits 124 or 137 by itself never reads as a timeout; the marker counts
# only when the command died of SIGKILL, so a command that ends at its limit
# is not a timeout either. A cancel can come before the env stream reaches
# the box, and the loader then starts the wrapper late with no env: the kill
# leaves a cancel marker, and the wrapper checks it before and after it
# writes the group id, so either the wrapper or the kill sees the other.
# When the group id cannot be written (a full state directory), no cancel or
# deadline could find the group, so the wrapper kills it at once and leaves
# an empty marker file, which needs no data blocks.
_EXEC_WRAPPER = (
    "state=$1 limit=$2; shift 2; timer=; "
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
# The cancel marker goes first; then the kill waits a short time for the
# group id, which a wrapper that already started writes at once.
_KILL_GROUP_SCRIPT = (
    ': > "$1.cancel"; '
    'for _ in 1 2 3 4 5 6 7 8 9 10; do [ -s "$1.pid" ] && break; sleep 0.1; done; '
    'pgid=$(cat -- "$1.pid" 2>/dev/null); rm -f -- "$1.pid" "$1.timeout"; '
    'case $pgid in ""|*[!0-9]*|0|1) exit 0;; esac; kill -KILL -- "-$pgid" 2>/dev/null; exit 0'
)
_MARKER_SCRIPT = 'test -e "$1" && rm -f -- "$1"'
_MISSING_FILE_EXIT = 3
_PACK_FILE_SCRIPT = (
    f'test -f "$1" || exit {_MISSING_FILE_EXIT}; '
    'cd -- "$(dirname -- "$1")" && exec tar -c -h -f - -- "$(basename -- "$1")"'
)
_UPLINK_NETWORK = "bridge"
_EGRESS_PORT = 3128
_EGRESS_READY_SECONDS = 30.0
_EGRESS_POLL_SECONDS = 0.2
_EGRESS_USER = "65534:65534"
_IDLE_NETWORK_MIN_AGE_SECONDS = 300
_NAME_UNSAFE = re.compile(r"[^a-z0-9-]+")
_NAME_STEM_CHARS = 40


@dataclass(frozen=True)
class _CliResult:
    """Hold the result of one Docker CLI call."""

    returncode: int
    stdout: bytes
    stderr: bytes

    @property
    def error_line(self) -> str:
        """Return the last non-empty stderr line, cut to 500 characters."""
        lines = [line for line in self.stderr.decode("utf-8", errors="replace").splitlines() if line.strip()]
        return lines[-1][:500] if lines else f"exit code {self.returncode}"


@dataclass(frozen=True)
class _Egress:
    """Name the internal network and the proxy container behind one box."""

    network: str
    proxy: str

    @property
    def env(self) -> dict[str, str]:
        """Return the proxy variables that pip, uv, npm, cargo, go and git read.

        Returns:
            The proxy URL under every common name, and a loopback bypass.
        """
        url = f"http://{self.proxy}:{_EGRESS_PORT}"
        names: tuple[str, ...] = (
            "HTTPS_PROXY",
            "HTTP_PROXY",
            "https_proxy",
            "http_proxy",
            "npm_config_https_proxy",
            "npm_config_proxy",
        )
        # The variables stay after the proxy goes away, and loopback must
        # never go through a removed proxy.
        loopback: dict[str, str] = dict.fromkeys(("NO_PROXY", "no_proxy"), "localhost,127.0.0.1,::1")
        return dict.fromkeys(names, url) | loopback


async def _kill(process: asyncio.subprocess.Process) -> None:
    """Kill a CLI process with the processes that it started, and wait for it to end.

    Args:
        process: The process to kill, started with ``new_group_kwargs``.
    """
    # Another process can have the id of an ended one.
    if process.returncode is None:
        if IS_WINDOWS:
            # ``taskkill`` blocks, and the event loop serves other boxes.
            await asyncio.to_thread(kill_tree, process)
        else:
            kill_tree(process)
    await process.wait()


async def _docker(
    docker_bin: str,
    args: Sequence[str],
    *,
    stdin: bytes | None = None,
    cli_seconds: float = _CLI_TIMEOUT_SECONDS,
    kill_on_cancel: bool = False,
) -> _CliResult:
    """Run one Docker CLI command and capture its output.

    Args:
        docker_bin: The Docker CLI path.
        args: The CLI arguments.
        stdin: Bytes for the command's stdin, or ``None`` for no input.
        cli_seconds: Kill the CLI after this many seconds.
        kill_on_cancel: Kill the CLI at once on a cancel, instead of waiting
            for it to end. Only for a call that creates no container.

    Returns:
        The exit code and the captured output.

    Raises:
        SandboxInfraError: The CLI is missing or did not finish in time.
    """
    try:
        process = await asyncio.create_subprocess_exec(
            docker_bin,
            *args,
            stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            **new_group_kwargs(),
        )
    except OSError as error:
        raise SandboxInfraError(f"The Docker CLI {docker_bin!r} could not start: {error}") from error
    # A cancel waits for the CLI to end. Killing the CLI does not stop the
    # daemon: a killed ``docker run`` can still create its container after
    # the removal by name ran, and that container would then stay behind.
    communication = asyncio.ensure_future(process.communicate(stdin))
    loop = asyncio.get_running_loop()
    deadline = loop.time() + cli_seconds
    cancelled: asyncio.CancelledError | None = None
    while not communication.done() and loop.time() < deadline:
        try:
            await asyncio.wait({communication}, timeout=deadline - loop.time())
        except asyncio.CancelledError as error:
            cancelled = error
            if kill_on_cancel:
                break
    if not communication.done():
        communication.cancel()
        await _kill(process)
        with contextlib.suppress(asyncio.CancelledError):
            await communication
        if cancelled is not None:
            raise cancelled
        raise SandboxInfraError(f"docker {_subcommand(args)} did not finish in {cli_seconds:.0f}s.")
    if cancelled is not None:
        raise cancelled
    stdout, stderr = communication.result()
    return _CliResult(process.returncode or 0, stdout, stderr)


def _subcommand(args: Sequence[str]) -> str:
    """Return the Docker subcommand of a CLI call, past its global options.

    Args:
        args: The CLI arguments.

    Returns:
        The first argument that is not a global option or its value, or an
        empty string when there is none.
    """
    rest = iter(args)
    for arg in rest:
        if arg in _GLOBAL_VALUE_OPTIONS:
            next(rest, None)
        elif not arg.startswith("-"):
            return arg
    return ""


async def _remove(docker_bin: str, args: Sequence[str], missing: bytes) -> None:
    """Remove one Docker object and log a failure. Never raises an Exception.

    Args:
        docker_bin: The Docker CLI path.
        args: The CLI arguments of the remove command.
        missing: Stderr text that means the object is already gone.
    """
    try:
        result = await _docker(docker_bin, args)
    except SandboxInfraError as error:
        logger.warning("Could not remove the Docker sandbox object %s: %s", args[-1], error)
        return
    if result.returncode != 0 and missing not in result.stderr:
        logger.warning("Could not remove the Docker sandbox object %s: %s", args[-1], result.error_line)


def digest_image(image: str) -> bool:
    """Tell whether an image reference is a registry image pinned by digest.

    Args:
        image: The image reference.

    Returns:
        True for ``[host/]path@sha256:<64 hex>`` in the strict reference grammar.
    """
    return _DIGEST_IMAGE.fullmatch(image) is not None


def in_repository(image: str, repository: str) -> bool:
    """Tell whether a digest image lies in an owner's image repository.

    Args:
        image: The image reference.
        repository: The owner's repository, for example
            ``registry.example.com/users/alice``.

    Returns:
        True when ``image`` is a strict digest reference whose name is
        ``repository`` or lies under it. An empty repository holds no image.
    """
    prefix = repository.rstrip("/")
    if not prefix or not digest_image(image):
        return False
    name = image.partition("@")[0]
    return name == prefix or name.startswith(prefix + "/")


def registry_host(image: str) -> str:
    """Return the registry host of an image reference.

    Args:
        image: The image reference.

    Returns:
        The lowercase host part, or ``docker.io`` for Docker Hub: a reference
        with no host, or one of Docker Hub's own host names.
    """
    first, _, rest = image.partition("/")
    if rest and ("." in first or ":" in first or first == "localhost"):
        host = first.lower()
        return "docker.io" if host in _DOCKER_HUB_HOSTS else host
    return "docker.io"


def _auth_key(image: str) -> str:
    """Return the key that Docker reads an image's credentials under.

    Args:
        image: The image reference.

    Returns:
        The registry host, or Docker's own key for Docker Hub.
    """
    host = registry_host(image)
    return _DOCKER_HUB_AUTH if host == "docker.io" else host


def _label_args(labels: Mapping[str, str]) -> list[str]:
    """Turn labels into Docker ``--label`` arguments.

    Args:
        labels: Maps each label name to its value.

    Returns:
        Alternating ``--label`` flags and ``name=value`` items.
    """
    return [item for key, value in labels.items() for item in ("--label", f"{key}={value}")]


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


def _sandbox_path(path: str) -> str:
    """Resolve a sandbox path; a relative path is relative to the workspace.

    Args:
        path: An absolute sandbox path, or a path relative to ``WORKSPACE_DIR``.

    Returns:
        The normalized absolute POSIX path.

    Raises:
        SandboxSpecError: The path is empty, holds a NUL or names the root.
    """
    if not path or "\0" in path:
        raise SandboxSpecError(f"Invalid sandbox path: {path!r}")
    resolved = posixpath.normpath(posixpath.join(WORKSPACE_DIR, path))
    if resolved in ("/", "//"):
        raise SandboxSpecError(f"Invalid sandbox path: {path!r}")
    return resolved


def _unique_name(stem: str | None) -> str:
    """Return a Docker-safe container name with a random suffix.

    Args:
        stem: The readable part of the name, or ``None`` for the default.

    Returns:
        ``<stem>-<8 hex chars>`` in ``[a-z0-9-]``.
    """
    safe = _NAME_UNSAFE.sub("-", (stem or "").lower()).strip("-")[:_NAME_STEM_CHARS].rstrip("-")
    return f"{safe or 'skynet-local'}-{uuid.uuid4().hex[:8]}"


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
    # A CLI that exits early (a removed container) closes the pipe; its exit
    # code and stderr then report why.
    with contextlib.suppress(BrokenPipeError, ConnectionResetError):
        writer.write(data)
        await writer.drain()
    with contextlib.suppress(BrokenPipeError, ConnectionResetError):
        writer.close()
        await writer.wait_closed()


class DockerEnvironment(SandboxEnvironment):
    """Run one sandbox as a hardened container on the local Docker daemon.

    The root filesystem is read-only, every capability is dropped, and only
    ``/workspace``, ``/tmp``, ``/etc/codex`` and the exec state directory
    are writable. Development only: the factory never allows it in production.
    """

    capabilities = DOCKER_CAPABILITIES
    # ``--cap-drop ALL`` leaves ``sudo`` a root with no capability: it cannot
    # read the box user's private files or switch to that user. So the
    # protected-file check runs as the box user here (TS-1).
    root_has_capabilities = False

    def __init__(
        self,
        spec: SandboxSpec,
        *,
        image: str | None = None,
        docker_bin: str = DEFAULT_DOCKER_BIN,
        recorder: CallRecorder | None = None,
        pull_credentials: tuple[str, str] | None = None,
    ) -> None:
        """Check the spec and choose the image.

        Args:
            spec: The sandbox to open.
            image: The image to boot when the spec names none. A local image
                must already be on this machine; Docker pulls only a registry
                image pinned by digest that is missing here.
            docker_bin: The Docker CLI path; OrbStack works through the same CLI.
            recorder: Writes each egress proxy request into the run record,
                or None outside a run.
            pull_credentials: The (username, password) that read a registry
                image, or None for a public image.

        Raises:
            SandboxSpecError: The spec breaks a provider rule or names no image.
        """
        super().__init__(spec)
        self._image = spec.image or image
        if not self._image:
            raise SandboxSpecError("The Docker sandbox needs an image in the spec or the provider.")
        self._docker_bin = docker_bin
        self._recorder = recorder
        self._pull_credentials = pull_credentials
        self._name: str | None = None
        self._egress: _Egress | None = None
        self._egress_up = False
        self._egress_rows = 0
        self._stopped = False
        self._started_at = 0.0
        owner = spec.tags.get(JOB_TAG)
        # A tag must not replace the labels that the sweeps select on, or
        # mark a box as a proxy that the job sweep does not count. The job
        # label comes only from ``JOB_TAG``, so a box without one is in no job.
        tags = {
            key: value for key, value in spec.tags.items() if key not in (ROLE_LABEL, DOCKER_JOB_LABEL, OWNER_LABEL)
        }
        self._labels = {**tags, **SANDBOX_LABELS, **({DOCKER_JOB_LABEL: owner} if owner else {})}
        backend = self.backend_owner()
        if backend is not None:
            self._labels[OWNER_LABEL] = backend

    @property
    def container_name(self) -> str | None:
        """Return the container name, or ``None`` before start."""
        return self._name

    async def start(self) -> None:
        """Start the box, and its proxy first when the policy allows hosts.

        Raises:
            RuntimeError: The sandbox was already started.
            SandboxInfraError: Docker cannot pull the image, or start the box or its proxy.
        """
        if self._name is not None:
            raise RuntimeError("The Docker sandbox was already started.")
        await self._pull_missing_image()
        self._name = _unique_name(self.spec.name)
        self._egress = _Egress(network=f"{self._name}-net", proxy=f"{self._name}-egress")
        self._started_at = time.monotonic()
        if self.spec.allowed_hosts:
            await self._open_egress(self.spec.allowed_hosts)
        await self._run_box()

    async def stop(self) -> None:
        """Remove the box, its proxy and its network.

        A cancel waits until the removal ends, then reaches the caller, so a
        cancelled stop never leaves a container or a network behind.

        Raises:
            asyncio.CancelledError: The task was cancelled during the removal.
        """
        if self._name is None or self._stopped:
            return
        self._stopped = True
        removal = asyncio.ensure_future(self._remove_all())
        cancelled: asyncio.CancelledError | None = None
        while not removal.done():
            try:
                await asyncio.wait({removal})
            except asyncio.CancelledError as error:
                cancelled = error
        if cancelled is not None:
            raise cancelled
        removal.result()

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
        """Run one shell command in the box and stream its output.

        Args:
            command: The shell command, run by ``bash --noprofile --norc -c``.
            cwd: The working directory; the default is ``/workspace``.
            env: Extra environment variables for this command.
            timeout_sec: After this long, kill the command's process group and
                return ``timed_out=True``; ``None`` sets no limit. A child that
                moves to its own process group or session is not killed; it
                ends when the box stops.
            on_output: Receives ``(stream, text)`` chunks while the command runs.
            sudo: Run the command as the container's root user.

        Returns:
            The exit code, the captured output and whether the timeout fired.

        Raises:
            SandboxSpecError: The environment, or on Windows the command, holds a NUL.
            SandboxInfraError: The command ran past its kill deadline, the box
                could not record the command's process group, or Docker is missing.
                A timeout, a cancel or an error kills the command's whole
                process group in the box first.
        """
        name = self._require_running()
        # The state path is unique, so concurrent commands never share it.
        state = f"{EXEC_STATE_DIR}/{uuid.uuid4().hex}"
        limit = ""
        deadline: float | None = None
        if timeout_sec is not None:
            seconds = max(1, math.ceil(timeout_sec))
            limit = str(seconds)
            deadline = seconds + _KILL_GRACE_SECONDS
        stream = _env_stream({**self.spec.env, **(env or {})})
        user = ["-u", "root"] if sudo else []
        workdir = _sandbox_path(cwd) if cwd else WORKSPACE_DIR
        loader = _ENV_LOADER
        wrapper = [*_SHELL, _EXEC_WRAPPER, "skynet-exec", state, limit, *_SHELL]
        if IS_WINDOWS:
            if "\0" in command:
                raise SandboxSpecError("A sandbox command cannot contain NUL characters.")
            loader = _WINDOWS_ENV_LOADER
            stream = command.encode("utf-8") + b"\0" + stream
        else:
            wrapper.append(command)
        argv = ["exec", "-i", *user, "-w", workdir, name, *_SHELL, loader, "skynet-env", *wrapper]
        try:
            process = await asyncio.create_subprocess_exec(
                self._docker_bin,
                *argv,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                **new_group_kwargs(),
            )
        except OSError as error:
            raise SandboxInfraError(f"The Docker CLI {self._docker_bin!r} could not start: {error}") from error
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
            await self._stop_command(process, name, user, state)
            raise SandboxInfraError(
                f"The command still ran {_KILL_GRACE_SECONDS}s past its {timeout_sec}s timeout: {command[:200]}"
            ) from error
        except BaseException:
            await self._stop_command(process, name, user, state)
            raise
        if exit_code == _NO_GROUP_EXIT_CODE and await self._take_marker(name, user, f"{state}.nogroup"):
            raise SandboxInfraError(
                f"The box could not record the command's process group, so the command was killed: {command[:200]}"
            )
        timed_out = (
            bool(limit) and exit_code == _TIMEOUT_EXIT_CODE and await self._take_marker(name, user, f"{state}.timeout")
        )
        return ExecResult(
            exit_code=exit_code,
            stdout="".join(captured["stdout"]),
            stderr="".join(captured["stderr"]),
            timed_out=timed_out,
        )

    async def _stop_command(self, process: asyncio.subprocess.Process, name: str, user: list[str], state: str) -> None:
        """Kill a command's process group in the box, then its ``docker exec`` client.

        The group kill is best effort and bounded; a failure is logged, so the
        error or cancel that stopped the command still reaches the caller.

        Args:
            process: The ``docker exec`` client.
            name: The box's container name.
            user: The ``-u`` arguments the command ran with; a box without
                capabilities can kill only processes of the same user.
            state: The command's state path in the box.
        """
        try:
            await _docker(
                self._docker_bin,
                ["exec", *user, name, *_SHELL, _KILL_GROUP_SCRIPT, "skynet-kill", state],
                cli_seconds=_GROUP_KILL_SECONDS,
            )
        except Exception as error:
            logger.warning("Could not kill a command in the Docker sandbox %s: %s", name, error)
        finally:
            await _kill(process)

    async def _take_marker(self, name: str, user: list[str], marker: str) -> bool:
        """Read and remove one marker file that the exec wrapper left.

        Args:
            name: The box's container name.
            user: The ``-u`` arguments the command ran with.
            marker: The marker's path in the box.

        Returns:
            True when the marker was there.
        """
        result = await _docker(
            self._docker_bin, ["exec", *user, name, *_SHELL, _MARKER_SCRIPT, "skynet-marker", marker]
        )
        return result.returncode == 0

    async def upload_files(self, files: Mapping[str, str]) -> None:
        """Write text files into the box in one tar stream, creating parents.

        Args:
            files: Maps each sandbox path to its text content. A relative
                path is relative to ``/workspace``.

        Raises:
            SandboxInfraError: The box refused the files.
        """
        name = self._require_running()
        if not files:
            return
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w") as archive:
            for path, text in files.items():
                data = text.encode("utf-8")
                info = tarfile.TarInfo(_sandbox_path(path).lstrip("/"))
                info.size = len(data)
                info.mode = 0o644
                info.mtime = int(time.time())
                archive.addfile(info, io.BytesIO(data))
        result = await _docker(
            self._docker_bin,
            ["exec", "-i", name, "tar", "-x", "-f", "-", "--no-same-owner", "-C", "/"],
            stdin=buffer.getvalue(),
        )
        if result.returncode != 0:
            raise SandboxInfraError(f"Could not write files into the Docker sandbox: {result.error_line}")

    async def download_file(self, path: str) -> str | None:
        """Read one text file from the box through a checked tar stream.

        Args:
            path: The sandbox path. A relative path is relative to ``/workspace``.

        Returns:
            The file content, or ``None`` when the file does not exist.

        Raises:
            SandboxInfraError: The box could not be read, or its archive is not
                readable or does not hold exactly one member under the
                expected name, a regular file.
            UnsafeArchiveError: The box sent an archive with an unsafe member.
        """
        name = self._require_running()
        target = _sandbox_path(path)
        result = await _docker(self._docker_bin, ["exec", name, "sh", "-c", _PACK_FILE_SCRIPT, "sh", target])
        if result.returncode == _MISSING_FILE_EXIT:
            return None
        if result.returncode != 0:
            raise SandboxInfraError(f"Could not read {path!r} from the Docker sandbox: {result.error_line}")
        file_name = posixpath.basename(target)
        with tempfile.TemporaryDirectory(prefix="skynet-docker-") as scratch:
            # The archive comes from the box, so the unpack checks every
            # member before it writes anything.
            try:
                with tarfile.open(fileobj=io.BytesIO(result.stdout), mode="r:") as archive:
                    named = [m for m in archive.getmembers() if posixpath.normpath(m.name) == file_name]
                # Where Windows permits no links, ``tarfile`` writes a copy of the
                # link's target, so the file on disk does not show the link.
                if len(named) != 1 or not named[0].isreg():
                    raise SandboxInfraError(f"The Docker sandbox sent no regular file for {path!r}")
                unpack(result.stdout, scratch)
            except tarfile.ReadError as error:
                raise SandboxInfraError(f"The Docker sandbox sent no readable archive for {path!r}: {error}") from error
            member = Path(scratch) / file_name
            if member.is_symlink() or not member.is_file():
                raise SandboxInfraError(f"The Docker sandbox sent no regular file for {path!r}")
            data = member.read_bytes()
        return data.decode("utf-8", errors="replace")

    @classmethod
    async def stop_job_sandboxes(cls, job_id: str, *, docker_bin: str = DEFAULT_DOCKER_BIN) -> int:
        """Remove every container of a job, then the job's networks.

        A failure on one container or network is logged and skipped.

        Args:
            job_id: The value of the ``JOB_TAG`` tag.
            docker_bin: The Docker CLI path.

        Returns:
            The number of sandbox boxes removed; egress proxies do not count.
        """
        return await _remove_labelled(docker_bin, [f"{DOCKER_JOB_LABEL}={job_id}"], f"of job {job_id}")

    @staticmethod
    def backend_owner() -> str | None:
        """Return the label value for the boxes of this backend, the same after a restart.

        The state folder names the backend. A process id would not do: Windows gives
        the id of an ended process to a new one soon.

        Returns:
            A hash of the state folder, or ``None`` with no state folder and on a host that is not Windows.
        """
        if not IS_WINDOWS or not settings.local_state_dir:
            return None
        folder = os.path.normcase(Path(settings.local_state_dir).resolve())
        return hashlib.sha256(folder.encode("utf-8")).hexdigest()[:32]

    @classmethod
    async def remove_orphan_job_sandboxes(cls, owner: str, *, docker_bin: str = DEFAULT_DOCKER_BIN) -> int:
        """Remove every job container of a backend that is gone, then the networks of those jobs.

        Call it only when that backend is gone and its successor opened no box yet.

        Args:
            owner: The value of the backend's ``OWNER_LABEL``.
            docker_bin: The Docker CLI path.

        Returns:
            The number of sandbox boxes removed; egress proxies do not count.
        """
        return await _remove_labelled(
            docker_bin, [f"{OWNER_LABEL}={owner}", DOCKER_JOB_LABEL], "left by an earlier backend"
        )

    @classmethod
    async def remove_idle_networks(cls, *, docker_bin: str = DEFAULT_DOCKER_BIN) -> int:
        """Remove every sandbox network that no container uses.

        The worker reaches the provider through the factory, so the cleanup
        is a classmethod next to the job sweep.

        Args:
            docker_bin: The Docker CLI path.

        Returns:
            The number of networks removed.
        """
        return await remove_idle_sandbox_networks(docker_bin)

    async def _apply_network_policy(self, policy: NetworkPolicy) -> None:
        """Switch the box to deny-all, or to a new allowlist behind the proxy.

        Args:
            policy: The checked policy; the base class refuses open egress.

        Raises:
            SandboxInfraError: Docker did not confirm the new networks.
        """
        name = self._require_running()
        egress = self._require_egress()
        if policy.disabled:
            for network in await self._networks():
                result = await _docker(self._docker_bin, ["network", "disconnect", "--force", network, name])
                if result.returncode != 0:
                    raise SandboxInfraError(f"Could not switch the Docker sandbox network off: {result.error_line}")
            if await self._networks():
                raise SandboxInfraError("Docker did not confirm that the sandbox network is off.")
            await self._drop_egress()
            return
        if self._egress_up:
            # The new proxy keeps the old name on the same network, so the
            # proxy variables in the box stay valid. The network and the box's
            # place on it stay when the proxy fails, so the box is offline
            # until a retry, which takes this path again.
            await self._record_egress()
            await _remove(self._docker_bin, ["rm", "-f", egress.proxy], b"No such container")
            try:
                await self._start_proxy(policy.allowed_hosts)
            except BaseException:
                # A proxy that started but did not report ready must not
                # serve the new hosts after the call failed.
                await _remove(self._docker_bin, ["rm", "-f", egress.proxy], b"No such container")
                raise
        else:
            await self._open_egress(policy.allowed_hosts)
        # A failed connect leaves the network up, so a retry takes the proxy
        # restart path and must connect the box there too.
        if egress.network not in await self._networks():
            # A box started with --network none must leave "none" before it
            # can join another network; a box that left every network has no
            # "none" to leave, so this result does not matter.
            await _docker(self._docker_bin, ["network", "disconnect", "none", name])
            result = await _docker(self._docker_bin, ["network", "connect", egress.network, name])
            if result.returncode != 0:
                raise SandboxInfraError(f"Could not connect the Docker sandbox to its proxy: {result.error_line}")
        if await self._networks() != [egress.network]:
            raise SandboxInfraError("Docker did not confirm that the sandbox reaches only its proxy.")

    def _require_running(self) -> str:
        """Return the container name of the running box.

        Returns:
            The container name.

        Raises:
            RuntimeError: The sandbox is not started or is stopped.
        """
        if self._name is None or self._stopped:
            raise RuntimeError("The Docker sandbox is not running.")
        return self._name

    def _require_egress(self) -> _Egress:
        """Return the names of the box's network and proxy.

        Returns:
            The egress names, which ``start`` sets.

        Raises:
            RuntimeError: The sandbox is not started.
        """
        if self._egress is None:
            raise RuntimeError("The Docker sandbox is not running.")
        return self._egress

    def _remaining_lifetime(self) -> int:
        """Return the whole seconds left in the box's lifetime, at least 1.

        Returns:
            The seconds left.
        """
        return max(1, math.ceil(self.spec.lifetime_seconds - (time.monotonic() - self._started_at)))

    async def _pull_missing_image(self) -> None:
        """Pull a registry image pinned by digest when this machine does not have it.

        The credentials go into a private Docker config folder for the pull
        alone, so they never reach a command line or the user's own config.

        Raises:
            SandboxInfraError: The pull failed.
        """
        image = str(self._image)
        if not digest_image(image):
            return
        # None of these calls creates a container, so a cancel kills them at once.
        present = await _docker(
            self._docker_bin, ["image", "inspect", "--format", "{{.Id}}", image], kill_on_cancel=True
        )
        if present.returncode == 0:
            return
        if self._pull_credentials is None:
            pulled = await _docker(
                self._docker_bin, ["pull", image], cli_seconds=_PULL_TIMEOUT_SECONDS, kill_on_cancel=True
            )
        else:
            # A config folder of its own drops the user's contexts too, so the
            # pull names the current daemon itself.
            context = await _docker(
                self._docker_bin, ["context", "inspect", "--format", "{{.Endpoints.docker.Host}}"], kill_on_cancel=True
            )
            host = context.stdout.decode(errors="replace").strip()
            if context.returncode != 0 or not host:
                raise SandboxInfraError(f"Could not find the Docker daemon to pull {image}: {context.error_line}")
            username, password = self._pull_credentials
            auth = base64.b64encode(f"{username}:{password}".encode()).decode()
            with tempfile.TemporaryDirectory() as config:
                config_file = Path(config) / "config.json"
                config_file.write_text(json.dumps({"auths": {_auth_key(image): {"auth": auth}}}))
                pulled = await _docker(
                    self._docker_bin,
                    ["--config", config, "-H", host, "pull", image],
                    cli_seconds=_PULL_TIMEOUT_SECONDS,
                    kill_on_cancel=True,
                )
        if pulled.returncode != 0:
            raise SandboxInfraError(f"Could not pull the image {image}: {pulled.error_line}")

    async def _run_box(self) -> None:
        """Start the box container.

        ``docker run`` never pulls the image; a missing image fails the start.

        Raises:
            SandboxInfraError: Docker cannot start the container.
        """
        name = self._require_running()
        egress = self._require_egress()
        resources = self.spec.resources
        limits: list[str] = []
        if resources.mode is not ResourceMode.IGNORE:
            memory_mb = resources.memory_mb or resources.cpus * 2048
            limits = ["--cpus", str(resources.cpus), "--memory", f"{memory_mb}m"]
        # spec.env can hold secrets, so each command gets it over stdin instead.
        # No TMPDIR, as on Vercel boxes: the [run] image check refuses it (SKY-975).
        fixed_env = {"HOME": WORKSPACE_DIR, **egress.env}
        argv = [
            "run",
            "-d",
            "--rm",
            "--init",
            "--name",
            name,
            # The default pulls a missing image inside the CLI timeout, and a
            # killed pull can still create the container after the timeout.
            "--pull",
            "never",
            "--network",
            egress.network if self._egress_up else "none",
            *limits,
            "--pids-limit",
            str(_PIDS_LIMIT),
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            *[item for mount in _TMPFS_MOUNTS for item in ("--tmpfs", mount)],
            "-w",
            WORKSPACE_DIR,
            *[item for key, value in fixed_env.items() for item in ("-e", f"{key}={value}")],
            *_label_args(self._labels),
            "--entrypoint",
            "sleep",
            str(self._image),
            # The box's only process is this timer, so the container and every
            # command in it end when the lifetime does.
            str(math.ceil(self.spec.lifetime_seconds)),
        ]
        result = await _docker(self._docker_bin, argv)
        if result.returncode != 0 or not result.stdout.strip():
            raise SandboxInfraError(f"Could not start the Docker sandbox: {result.error_line}")

    async def _open_egress(self, hosts: Sequence[str]) -> None:
        """Create the box's internal network and start its proxy on it.

        Args:
            hosts: The hosts that the proxy allows.

        Raises:
            SandboxInfraError: Docker cannot create the network or start the proxy.
        """
        egress = self._require_egress()
        created = await _docker(
            self._docker_bin,
            [
                "network",
                "create",
                "--internal",
                # Without an address on the bridge, the box cannot reach
                # services on the Docker host through the gateway; it still
                # reaches the proxy by name on the same network.
                "-o",
                "com.docker.network.bridge.inhibit_ipv4=true",
                *_label_args(self._labels),
                egress.network,
            ],
        )
        if created.returncode != 0:
            raise SandboxInfraError(f"Could not create the Docker sandbox network: {created.error_line}")
        try:
            await self._start_proxy(hosts)
        except BaseException:
            await self._drop_egress()
            raise
        self._egress_up = True

    async def _start_proxy(self, hosts: Sequence[str]) -> None:
        """Start the proxy, give it the uplink network and wait until it listens.

        The proxy runs on the box's own image, which is already on this
        machine, so Docker pulls no other image. It lives no longer than the box.

        Args:
            hosts: The hosts that the proxy allows.

        Raises:
            SandboxInfraError: The proxy did not start, connect or report ready in time.
        """
        egress = self._require_egress()
        argv = [
            "run",
            "-d",
            "--rm",
            "--init",
            "--name",
            egress.proxy,
            "--pull",
            "never",
            "--network",
            egress.network,
            "--cpus",
            "1",
            "--memory",
            "256m",
            "--pids-limit",
            "256",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--user",
            _EGRESS_USER,
            *_label_args({**self._labels, ROLE_LABEL: EGRESS_ROLE}),
            "--entrypoint",
            "python3",
            str(self._image),
            "-I",
            "-c",
            _EGRESS_PROXY_SOURCE,
            str(_EGRESS_PORT),
            str(self._remaining_lifetime()),
            *sorted(set(hosts)),
        ]
        started = await _docker(self._docker_bin, argv)
        if started.returncode != 0:
            raise SandboxInfraError(f"Could not start the Docker sandbox egress proxy: {started.error_line}")
        connected = await _docker(self._docker_bin, ["network", "connect", _UPLINK_NETWORK, egress.proxy])
        if connected.returncode != 0:
            raise SandboxInfraError(f"Could not connect the Docker sandbox egress proxy: {connected.error_line}")
        deadline = time.monotonic() + _EGRESS_READY_SECONDS
        marker = READY_MARKER.encode()
        while True:
            logs = await _docker(self._docker_bin, ["logs", egress.proxy])
            if marker in logs.stdout or marker in logs.stderr:
                return
            if logs.returncode != 0:
                # --rm removes a proxy that exited, so its logs are gone too.
                raise SandboxInfraError(f"The Docker sandbox egress proxy stopped: {logs.error_line}")
            if time.monotonic() >= deadline:
                raise SandboxInfraError(f"The Docker sandbox egress proxy did not start: {logs.error_line}")
            await asyncio.sleep(_EGRESS_POLL_SECONDS)

    async def _networks(self) -> list[str]:
        """List the networks of the box, other than ``none``.

        Returns:
            The network names.

        Raises:
            SandboxInfraError: Docker cannot inspect the box.
        """
        result = await _docker(
            self._docker_bin, ["inspect", "--format", "{{json .NetworkSettings.Networks}}", self._require_running()]
        )
        if result.returncode != 0:
            raise SandboxInfraError(f"Could not inspect the Docker sandbox: {result.error_line}")
        networks = json.loads(result.stdout.decode() or "null") or {}
        return [network for network in networks if network != "none"]

    async def _record_egress(self) -> None:
        """Write each request that the running proxy logged into the run record. Never raises an Exception.

        ``--rm`` deletes the proxy's log with the proxy, so this runs before
        each removal. A proxy that exited on its own leaves no log to read.
        The read takes only the end of the log, and the rows count against the
        box and run caps of ``egress_record``.
        """
        if self._recorder is None or not self._egress_up:
            return
        egress = self._require_egress()
        try:
            logs = await _docker(self._docker_bin, ["logs", "--tail", str(LOG_LINES), egress.proxy])
        except SandboxInfraError as error:
            logger.warning("Could not read the egress requests of %s: %s", egress.proxy, error)
            return
        if logs.returncode != 0:
            logger.warning("Could not read the egress requests of %s: %s", egress.proxy, logs.error_line)
            return
        # Each record is a synchronous database write, so it runs off the event loop.
        self._egress_rows += await asyncio.to_thread(
            record_calls, self._recorder, logs.stdout, box_secrets(self.spec.env), box_rows=self._egress_rows
        )

    async def _drop_egress(self) -> None:
        """Record the proxy's requests, then remove the proxy and the network. Never raises an Exception."""
        egress = self._require_egress()
        await self._record_egress()
        await _remove(self._docker_bin, ["rm", "-f", egress.proxy], b"No such container")
        await _remove(self._docker_bin, ["network", "rm", egress.network], b"not found")
        self._egress_up = False

    async def _remove_all(self) -> None:
        """Remove the box, then its proxy and network, by name. Never raises an Exception."""
        # Names, not ids: a cancelled start can leave a container whose id
        # never reached us.
        if self._name is not None:
            await _remove(self._docker_bin, ["rm", "-f", self._name], b"No such container")
        if self._egress is not None:
            await self._drop_egress()


async def _remove_labelled(docker_bin: str, labels: Sequence[str], subject: str) -> int:
    """Remove every container that has all the labels, then the networks that have them.

    A failure on one container or network is logged and skipped.

    Args:
        docker_bin: The Docker CLI path.
        labels: Docker label filters, each ``name`` or ``name=value``.
        subject: The words after "sandboxes" in a log line, for example ``"of job j"``.

    Returns:
        The number of sandbox boxes removed; egress proxies do not count.
    """
    filters = [arg for label in labels for arg in ("--filter", f"label={label}")]
    try:
        listed = await _docker(
            docker_bin,
            ["ps", "-a", *filters, "--format", f'{{{{.ID}}}} {{{{.Label "{ROLE_LABEL}"}}}}'],
        )
    except SandboxInfraError as error:
        logger.warning("Could not list the Docker sandboxes %s: %s", subject, error)
        return 0
    if listed.returncode != 0:
        logger.warning("Could not list the Docker sandboxes %s: %s", subject, listed.error_line)
        return 0
    stopped = 0
    for line in listed.stdout.decode().splitlines():
        container, _, role = line.strip().partition(" ")
        if not container:
            continue
        try:
            removed = await _docker(docker_bin, ["rm", "-f", container])
        except SandboxInfraError as error:
            logger.warning("Could not remove the Docker sandbox %s %s: %s", container, subject, error)
            continue
        if removed.returncode != 0:
            logger.warning("Could not remove the Docker sandbox %s %s: %s", container, subject, removed.error_line)
            continue
        if role != EGRESS_ROLE:
            stopped += 1
    # A network can go only when no container is attached, so it goes last.
    try:
        networks = await _docker(docker_bin, ["network", "ls", "-q", *filters])
    except SandboxInfraError as error:
        logger.warning("Could not list the Docker sandbox networks %s: %s", subject, error)
        return stopped
    if networks.returncode != 0:
        logger.warning("Could not list the Docker sandbox networks %s: %s", subject, networks.error_line)
        return stopped
    for network in networks.stdout.decode().split():
        await _remove(docker_bin, ["network", "rm", network], b"not found")
    return stopped


async def remove_idle_sandbox_networks(docker_bin: str = DEFAULT_DOCKER_BIN) -> int:
    """Remove every sandbox network that no container uses.

    A killed backend leaves a box's network behind after ``--rm`` removes the
    box and its proxy, and each network holds an address range from Docker's
    small pool. A network younger than ``_IDLE_NETWORK_MIN_AGE_SECONDS`` is
    skipped, because a box that is still starting has a network with no
    container yet. It never raises an Exception: a failure is logged and skipped.

    Args:
        docker_bin: The Docker CLI path.

    Returns:
        The number of networks removed.
    """
    filters = [arg for key, value in SANDBOX_LABELS.items() for arg in ("--filter", f"label={key}={value}")]
    try:
        listed = await _docker(docker_bin, ["network", "ls", "-q", *filters])
    except SandboxInfraError as error:
        logger.warning("Could not list idle Docker sandbox networks: %s", error)
        return 0
    if listed.returncode != 0:
        logger.warning("Could not list idle Docker sandbox networks: %s", listed.error_line)
        return 0
    removed = 0
    for network in listed.stdout.decode().split():
        try:
            inspected = await _docker(
                docker_bin, ["network", "inspect", "--format", "{{len .Containers}} {{.Created.Unix}}", network]
            )
            if inspected.returncode != 0:
                continue
            attached, _, created = inspected.stdout.decode().strip().partition(" ")
            if attached != "0" or not created.isdigit():
                continue
            if time.time() - int(created) < _IDLE_NETWORK_MIN_AGE_SECONDS:
                continue
            result = await _docker(docker_bin, ["network", "rm", network])
        except SandboxInfraError as error:
            logger.warning("Could not remove the idle Docker sandbox network %s: %s", network, error)
            continue
        if result.returncode != 0:
            logger.warning("Could not remove the idle Docker sandbox network %s: %s", network, result.error_line)
            continue
        removed += 1
    return removed
