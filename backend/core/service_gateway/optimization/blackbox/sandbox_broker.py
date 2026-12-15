"""Keep Vercel credentials and usage authority in the trusted worker parent."""

from __future__ import annotations

import contextlib
import logging
import math
import shlex
import threading
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from pathlib import PurePosixPath
from typing import Any, Protocol

from ....billing.usage_tags import BOX_KEY, box_tag, current_tags, usage_scope
from ....billing.vercel_usage import PACKAGE_REGISTRY_HOSTS, quote_vercel_sandbox
from ....config import VERCEL_SANDBOX_LIFETIME_CEILING_SECONDS, Settings
from ....exceptions import ServiceError
from ....local.cli_catalog import CliProvider
from ....local.cli_login_folders import GUEST_HOME, VENDORS, run_copy
from ....sandbox.snapshots import SnapshotCache
from ....sandbox.sync_bridge import run as bridge_run
from . import runner
from .harnesses.base import ENV_API_KEY
from .sandbox_contract import (
    CommandResult,
    OutputSink,
    SandboxRuntime,
    SandboxSession,
    SandboxSpec,
)
from .sandbox_runtime import write_codex_requirements

logger = logging.getLogger(__name__)

_MAX_FILE_BYTES = 16 * 1024 * 1024
# What backend/Dockerfile puts before the base image's PATH; a test keeps the two the same.
_IMAGE_PATH_PREFIX = "/usr/local/libexec/skynet-path-guard:/app/.venv/bin"
# The PATH of Skynet's box image, with the login copy's bin folder last, so the CLI is on PATH and never
# shadows a box command or the path guard. A box env replaces the image PATH, so it must spell it out. The broker
# does not know a user image's PATH, so that box keeps it and each box user command adds _LOGIN_BIN last. The
# [run] entry gets neither PATH: the root supervisor reads runner.ENV_LOGIN_HOME instead (SKY-1217).
_LOGIN_PATH = (
    f"{_IMAGE_PATH_PREFIX}:/usr/local/bin:/usr/local/sbin:/usr/sbin:/usr/bin:/sbin:/bin:{GUEST_HOME}/.local/bin"
)
# An image with no PATH gets no empty entry, which would mean the current folder.
_LOGIN_BIN = f'export PATH="${{PATH:+$PATH:}}{GUEST_HOME}/.local/bin"\n'
# The login copy mounts here, and root copies it to GUEST_HOME for the box user. The mount shows the host's
# owner with mode 0700, so the box user, who runs the CLI and owns the candidate tree, may not read it (SKY-1217).
_LOGIN_MOUNT = "/mnt/skynet-login"
_LOGIN_OWN_SECONDS = 300
# The copy's exit code when a user image keeps its own files in GUEST_HOME.
_HOME_IN_USE = 3


def _login_copy_command(home: str, mount: str, uid: str, gid: str) -> str:
    """Build the root command that copies the mounted login to the guest home for the box user.

    A user image may keep its own tools and packages in ``home``; the command
    refuses such a folder rather than delete it or merge the login into it.
    A symlink at ``home`` is removed, not followed.

    Args:
        home: The guest home.
        mount: Where the login copy is mounted.
        uid: The box user's id.
        gid: The box user's group id.

    Returns:
        The shell command; it exits ``_HOME_IN_USE`` when ``home`` is a folder that is not empty.
    """
    home, mount = shlex.quote(home), shlex.quote(mount)
    return (
        f'if [ ! -L {home} ] && [ -d {home} ] && [ -n "$(ls -A {home})" ]; then exit {_HOME_IN_USE}; fi; '
        f"rm -rf {home} && mkdir -p -m 700 {home} && cp -a {mount}/. {home}/ && chown -R -h {uid}:{gid} {home}"
    )


class SandboxCommandRunner(Protocol):
    """Interpose the parent's model mailbox on one guest command."""

    def __call__(
        self,
        session: SandboxSession,
        command: str,
        *,
        env: Mapping[str, str] | None,
        timeout_seconds: float | None,
        on_output: OutputSink | None,
        sudo: bool = False,
    ) -> CommandResult:
        """Execute through the trusted parent's model transport.

        Args:
            session: One owned sandbox without guest access to provider credentials.
            command: Guest shell command.
            env: Requested guest environment.
            timeout_seconds: Command deadline within the sandbox lifetime.
            on_output: Consumer for non-protocol output after model interception.
            sudo: Run as root; only the parent's own commands ask for it.

        Returns:
            Guest command outcome.
        """
        ...


@dataclass(frozen=True)
class _OwnedSession:
    """Associate an opaque capability with one fixed resource envelope."""

    session: SandboxSession
    lifetime_seconds: float
    # The ``box`` usage tag of the box's own model calls (SKY-647).
    box: str


def _duration(value: Any, maximum: float) -> float:
    """Reject a client duration that exceeds the parent's funded profile.

    Args:
        value: Requested duration in seconds.
        maximum: Parent-controlled maximum in seconds.

    Returns:
        Finite positive duration within the authorized profile.
    """
    if (
        isinstance(value, bool)
        or not isinstance(value, int | float)
        or not math.isfinite(value)
        or not 0 < value <= maximum
    ):
        raise ServiceError("Sandbox duration exceeds the trusted runtime profile.")
    return float(value)


def _environment(value: Any) -> dict[str, str]:
    """Validate a guest environment without accepting provider control parameters.

    Args:
        value: Optional JSON string mapping.

    Returns:
        A detached mapping of guest environment values.
    """
    if value is None:
        return {}
    if not isinstance(value, dict) or any(
        not isinstance(key, str) or not isinstance(item, str) for key, item in value.items()
    ):
        raise ServiceError("Sandbox environment must contain string keys and values.")
    return dict(value)


def _refuse_gateway_key(env: Mapping[str, str]) -> None:
    """Keep the Skynet gateway key out of a box that mounts a CLI login (SKY-1217).

    The CLI in that box reaches its model through the login, so a gateway key
    there could only leak to code the run does not trust.

    Args:
        env: The box or command environment the child asked for.

    Raises:
        ServiceError: When the environment carries the gateway key.
    """
    if ENV_API_KEY in env:
        raise ServiceError("A box with a CLI login must not carry the gateway key.")


def login_cli(payload: dict[str, Any], *, local_mode: bool) -> CliProvider | None:
    """Name the CLI whose login the run's proposer boxes mount (SKY-1217).

    Args:
        payload: The run's payload.
        local_mode: Whether the worker runs in the Mac app.

    Returns:
        The proposer's CLI subscription, or ``None`` when the run has none or
        the worker is hosted.
    """
    # Submit accepts a subscription only in local mode; a hosted worker never mounts a login.
    if not local_mode:
        return None
    # A stored run's ``task_subscription_cli`` is ignored: no box that runs the user's code gets a login (SKY-1247).
    return (payload.get("proposer") or {}).get("subscription_cli")


def _relative_path(value: Any) -> str:
    """Keep file actions inside the guest work directory.

    Args:
        value: Client file path, never a parent filesystem path.

    Returns:
        A normalized relative POSIX path.
    """
    if not isinstance(value, str) or not value or "\x00" in value:
        raise ServiceError("Sandbox file path must be a nonempty relative path.")
    path = PurePosixPath(value)
    if path.is_absolute() or ".." in path.parts:
        raise ServiceError("Sandbox file path must stay inside its working directory.")
    return str(path)


def _own_login_copy(session: SandboxSession) -> None:
    """Copy the mounted login to ``GUEST_HOME``, owned by the user that runs the box's commands.

    Args:
        session: A box that mounts a login copy at ``_LOGIN_MOUNT``.

    Raises:
        ServiceError: When the box names no user, its image keeps files in
            ``GUEST_HOME``, or the copy fails.
    """
    owner = session.run("id -u && id -g", timeout_seconds=30)
    ids = owner.stdout.split()
    if not owner.ok or len(ids) != 2 or not all(part.isascii() and part.isdigit() for part in ids):
        raise ServiceError("The sandbox did not name its user, so it cannot own the CLI login.")
    copied = session.run(
        _login_copy_command(GUEST_HOME, _LOGIN_MOUNT, ids[0], ids[1]), sudo=True, timeout_seconds=_LOGIN_OWN_SECONDS
    )
    if copied.exit_code == _HOME_IN_USE:
        raise ServiceError(
            f"The sandbox image keeps files in {GUEST_HOME}. A CLI subscription needs that folder empty or missing."
        )
    if not copied.ok:
        raise ServiceError("The sandbox could not copy the CLI login for its user.")


class _LoginCopySession:
    """Delete a box's private login copy when the box closes (SKY-1217)."""

    def __init__(self, session: SandboxSession, release: Callable[[], None], *, add_login_bin: bool = False) -> None:
        """Wrap a box that mounts a login copy.

        Args:
            session: The box.
            release: Deletes the copy; a second call does nothing.
            add_login_bin: Whether each command adds the copy's bin folder
                last to the image's own PATH (a user image's box).
        """
        self._session = session
        self._release = release
        self._add_login_bin = add_login_bin

    def __getattr__(self, name: str) -> Any:
        """Pass every attribute the session protocol does not name to the box.

        Args:
            name: The attribute name.

        Returns:
            The box's attribute.
        """
        return getattr(self._session, name)

    def write_files(self, files: Mapping[str, str]) -> None:
        """Write files in the box.

        Args:
            files: Relative path to content.
        """
        self._session.write_files(files)

    def run(
        self,
        command: str,
        *,
        env: Mapping[str, str] | None = None,
        timeout_seconds: float | None = None,
        on_output: OutputSink | None = None,
        sudo: bool = False,
    ) -> CommandResult:
        """Run a command in the box.

        Args:
            command: Shell command line.
            env: Extra environment for this command.
            timeout_seconds: Kill the command after this long.
            on_output: Receives each new piece of output.
            sudo: Run as root.

        Returns:
            The box's command result.
        """
        # A user image's root commands do not get this folder, which the box user writes: the supervisor adds
        # it for the [run] entry alone. A Skynet image's env PATH still names it last, after every system folder.
        if self._add_login_bin and not sudo:
            command = _LOGIN_BIN + command
        return self._session.run(command, env=env, timeout_seconds=timeout_seconds, on_output=on_output, sudo=sudo)

    def read_file(self, path: str) -> str | None:
        """Read a file in the box.

        Args:
            path: Relative file path.

        Returns:
            The file's text, or ``None``.
        """
        return self._session.read_file(path)

    def close(self) -> None:
        """Close the box, then delete its login copy, also when the close fails."""
        try:
            self._session.close()
        finally:
            self._release()


class ParentSandboxSession:
    """One box the trusted parent opened for itself; no guest capability names it."""

    def __init__(
        self,
        session: SandboxSession,
        command_runner: SandboxCommandRunner | None,
        on_close: Callable[[ParentSandboxSession], None] | None = None,
        box: str | None = None,
    ) -> None:
        """Wrap a box with the run's model mailbox, as guest commands get.

        Args:
            session: The provider session.
            command_runner: Optional model mailbox command wrapper.
            on_close: Called once with this box after it closes.
            box: The ``box`` usage tag that the box's model calls carry.
        """
        self._session = session
        self.root_has_capabilities: bool = getattr(session, "root_has_capabilities", True)
        self.root_file_writes: bool = getattr(session, "root_file_writes", False)
        self._command_runner = command_runner
        self._box = box
        self._on_close = on_close
        self._closed = False

    def write_files(self, files: Mapping[str, str]) -> None:
        """Write text files at paths relative to the working directory.

        Args:
            files: Relative path to content.
        """
        self._session.write_files(files)

    def read_file(self, path: str) -> str | None:
        """Return a file's text, or ``None`` when absent.

        Args:
            path: Relative file path.

        Returns:
            The file's text, or ``None``.
        """
        return self._session.read_file(path)

    def run(
        self,
        command: str,
        *,
        env: Mapping[str, str] | None = None,
        timeout_seconds: float | None = None,
        on_output: OutputSink | None = None,
        sudo: bool = False,
    ) -> CommandResult:
        """Run a command through the model mailbox when the run has one.

        Args:
            command: Shell command line.
            env: Extra environment for this command.
            timeout_seconds: Kill the command after this long.
            on_output: Receives output as it streams.
            sudo: Run as root; only the parent's own commands ask for it.

        Returns:
            The command's outcome.
        """
        options = {"env": env, "timeout_seconds": timeout_seconds, "on_output": on_output}
        if sudo and runner.CANDIDATE_FLAG not in shlex.split(command):
            # A root setup command needs no model route, so no root proxy runs for it.
            return self._session.run(command, **options, sudo=True)
        # The scorer's root supervisor starts a candidate that calls models (SKY-398).
        root = {"sudo": True} if sudo else {}
        if self._command_runner is not None:
            # A parent box that runs inside another box's scope does that box's
            # work, such as a scorer box for a native engine box's evaluator
            # request. That box waits while this one does (SKY-647).
            outer = current_tags().get(BOX_KEY)
            with usage_scope(box=self._box, for_box=outer if outer != self._box else None):
                return self._command_runner(self._session, command, **options, **root)
        return self._session.run(command, **options, **root)

    def snapshot(self, cache: SnapshotCache, cache_key: str) -> str | None:
        """Save the box in a snapshot cache, when its runtime can save boxes.

        Args:
            cache: The run's snapshot cache.
            cache_key: Names the box's setup.

        Returns:
            The snapshot id, or ``None`` when the box cannot be saved.

        Raises:
            ServiceError: When the provider refuses the snapshot.
        """
        take = getattr(self._session, "snapshot", None)
        if take is None:
            return None
        return take(cache, cache_key)

    def start_services(self, base_dir: str) -> None:
        """Start the box's compose services, with the repository folder as their base.

        Args:
            base_dir: The absolute folder of the repository in the box.

        Raises:
            ServiceError: When the runtime cannot start compose services.
        """
        start = getattr(self._session, "start_services", None)
        if start is None:
            raise ServiceError("This sandbox runtime cannot start the repository's compose services.")
        start(base_dir)

    def disable_network(self) -> None:
        """Switch the box to deny-all networking and confirm the provider applied it.

        Raises:
            ServiceError: When the provider cannot switch or confirm it.
        """
        switch = getattr(self._session, "disable_network", None)
        if switch is None:
            raise ServiceError("This sandbox runtime cannot switch a box's network off.")
        switch()

    def close(self) -> None:
        """Destroy the box and settle its usage, once."""
        if self._closed:
            return
        self._closed = True
        try:
            self._session.close()
        finally:
            if self._on_close is not None:
                self._on_close(self)


class _ParentSandboxRuntime:
    """Open parent-only boxes limited to the hosts the run was funded for."""

    injects_headers = False

    def __init__(self, broker: SandboxBroker, allowed_hosts: tuple[str, ...]) -> None:
        """Bind the broker and the funded host list.

        Args:
            broker: The run's broker, which owns billing and cleanup.
            allowed_hosts: The most a box opened here may reach.
        """
        self._broker = broker
        self._allowed_hosts = allowed_hosts

    def open(self, spec: SandboxSpec) -> ParentSandboxSession:
        """Open one parent-only box.

        Args:
            spec: Lifetime, vcpus, operation identity and hosts for the box.

        Returns:
            The box.

        Raises:
            ServiceError: When the spec asks for a GPU, or for hosts the run was not funded for.
        """
        if spec.gpu is not None:
            # The parent's boxes run on the broker's CPU-only provider profile.
            raise ServiceError(f"The parent's box cannot start with GPU type {spec.gpu!r}.")
        if not set(spec.allowed_hosts) <= set(self._allowed_hosts):
            raise ServiceError("The parent's box cannot reach hosts this run was not funded for.")
        return self._broker._open_parent(spec)

    @property
    def accepts_user_images(self) -> bool:
        """Return whether a box opened here can start from the spec's user image (SKY-891)."""
        return bool(getattr(self._broker._runtime, "accepts_user_images", False))

    @property
    def copies_user_images(self) -> bool:
        """Return whether a box opened here starts from a copy of the user image (SKY-891)."""
        return bool(getattr(self._broker._runtime, "copies_user_images", False))

    @property
    def max_lifetime_seconds(self) -> float:
        """Return the longest lifetime a box opened here may ask for, the profile maximum."""
        return self._broker._maximum

    @property
    def supports_snapshots(self) -> bool:
        """Return whether the run has a snapshot cache before its deadline, so ``snapshot`` can save a box."""
        return self._broker._snapshots_live()

    def snapshot(self, session: SandboxSession, cache_key: str) -> str | None:
        """Save a box this runtime opened as an after-setup snapshot of the run.

        Args:
            session: A box from this runtime's ``open``, after its setup.
            cache_key: Names the box's setup, so one setup gets one snapshot.

        Returns:
            The snapshot id, or ``None`` when the run has no snapshots, so the
            caller keeps its box as it is.

        Raises:
            ServiceError: When the provider refuses the snapshot.
        """
        return self._broker._snapshot_parent(session, cache_key)

    def release_snapshot(self, cache_key: str) -> None:
        """Delete the run's snapshots for a key whose only user ended.

        Args:
            cache_key: The key that ``snapshot`` saved the box under.

        Raises:
            Exception: The provider's delete failed; the run end tries it again.
        """
        self._broker._release_snapshot(cache_key)


class SandboxBroker:
    """Expose only owned guest operations while retaining credentials and billing."""

    def __init__(
        self,
        runtime: SandboxRuntime,
        *,
        image: str,
        max_lifetime_seconds: float,
        vcpus: int = 2,
        tags: Mapping[str, str] | None = None,
        command_runner: SandboxCommandRunner | None = None,
        parent_command_runner: SandboxCommandRunner | None = None,
        snapshots: SnapshotCache | None = None,
    ) -> None:
        """Bind one parent-owned runtime and deployment-selected resource profile.

        Args:
            runtime: Metered Vercel runtime (or free local Docker runtime) held only in the trusted parent.
            image: Deployment-selected immutable prebuilt image digest.
            max_lifetime_seconds: Largest session the parent will authorize.
            vcpus: Fixed allocation for guest-opened boxes; parent boxes use their own spec.
            tags: Parent-owned job identity used by cleanup and reconciliation.
            command_runner: Optional model mailbox command wrapper.
            parent_command_runner: Mailbox wrapper for the parent's own boxes.
                Those boxes run untrusted repository code, so this one may
                serve only model routes; without it they get no model access.
            snapshots: The run's one snapshot cache for parent boxes; ``None``
                when the provider has no snapshots. ``close`` deletes its
                snapshots.
        """
        self._runtime = runtime
        self._image = image
        self._maximum = _duration(max_lifetime_seconds, VERCEL_SANDBOX_LIFETIME_CEILING_SECONDS)
        # A local Docker box is free and its image is a bare local id, which
        # the Vercel price check would refuse.
        if getattr(runtime, "billable", True):
            quote_vercel_sandbox(
                {
                    "image": image,
                    "lifetime_ms": math.ceil(self._maximum * 1000),
                    "vcpus": vcpus,
                    "network_disabled": True,
                    "ports": [],
                    "persistent": False,
                }
            )
        self._vcpus = vcpus
        self._tags = dict(tags or {})
        self._command_runner = command_runner
        self._parent_command_runner = parent_command_runner
        self._snapshots = snapshots
        self._snapshots_expired = False
        self._sessions: dict[str, _OwnedSession] = {}
        # Kept apart from ``_sessions`` so no guest handle can ever address them.
        self._parent_sessions: list[ParentSandboxSession] = []
        self._guest_hosts: frozenset[str] = frozenset()
        self._login: tuple[CliProvider, Settings] | None = None
        self._opened: dict[str, tuple[dict[str, Any], str]] = {}
        self._opening: set[str] = set()
        self._lock = threading.Lock()
        self._closed = False

    def _owned(self, payload: Mapping[str, Any]) -> _OwnedSession:
        """Resolve an opaque capability only within this authenticated broker.

        Args:
            payload: Action parameters containing a sandbox_id.

        Returns:
            The owned session and its funded lifetime.
        """
        identity = payload.get("sandbox_id")
        with self._lock:
            owned = self._sessions.get(identity) if isinstance(identity, str) else None
        if owned is None:
            raise ServiceError("Sandbox handle is closed or does not belong to this run.")
        return owned

    def _open(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """Create a sandbox using the parent's fixed image and resource profile.

        The box is offline unless the spec asks for hosts that
        :meth:`allow_guest_hosts` granted.

        Args:
            payload: Stable request_id and a requested guest spec.

        Returns:
            An opaque sandbox handle without provider identities or credentials.
        """
        request_id = payload.get("request_id")
        spec = payload.get("spec")
        if not isinstance(request_id, str) or not request_id or len(request_id) > 100 or not isinstance(spec, dict):
            raise ServiceError("Sandbox creation requires a stable request identity and spec.")
        lifetime = _duration(spec.get("lifetime_seconds"), self._maximum)
        if (spec.get("image") is not None and spec.get("image") != self._image) or spec.get(
            "vcpus", self._vcpus
        ) != self._vcpus:
            raise ServiceError("The child cannot override the trusted sandbox image or resource profile.")
        if spec.get("inject_headers"):
            raise ServiceError("Protected sandbox model calls use the parent mailbox.")
        hosts = spec.get("allowed_hosts") or []
        if not isinstance(hosts, list) or not all(isinstance(host, str) for host in hosts):
            raise ServiceError("This run cannot open network access from its sandbox.")
        hosts = sorted(set(hosts))
        login = spec.get("login", False)
        if not isinstance(login, bool):
            raise ServiceError("The sandbox login flag must be true or false.")
        with self._lock:
            allowed = self._guest_hosts
            login_allowed = self._login is not None
        if not set(hosts) <= allowed:
            raise ServiceError("This run cannot open network access from its sandbox.")
        if login and not login_allowed:
            raise ServiceError("This run cannot mount a CLI login in its sandbox.")
        env = _environment(spec.get("env"))
        if login:
            _refuse_gateway_key(env)
        requested = {
            "lifetime_seconds": lifetime,
            "env": env,
            "allowed_hosts": hosts,
            "login": login,
        }
        with self._lock:
            if self._closed:
                raise ServiceError("The sandbox broker is closed.")
            prior = self._opened.get(request_id)
            if prior is not None:
                if prior[0] != requested:
                    raise ServiceError("Sandbox request identity was reused with a different spec.")
                if prior[1] not in self._sessions:
                    raise ServiceError("The sandbox for this request was already closed.")
                return {"sandbox_id": prior[1]}
            if request_id in self._opening:
                raise ServiceError("This sandbox creation is already in progress.")
            self._opening.add(request_id)
        operation_key = f"sandbox:{request_id}"
        try:
            session = self._open_box(
                SandboxSpec(
                    lifetime_seconds=lifetime,
                    env=requested["env"],
                    image=self._image,
                    vcpus=self._vcpus,
                    tags=self._tags,
                    network_disabled=not hosts,
                    allowed_hosts=tuple(hosts),
                    operation_key=operation_key,
                    login=login,
                )
            )
            identity = uuid.uuid4().hex
            with self._lock:
                closing = self._closed
                if not closing:
                    self._sessions[identity] = _OwnedSession(session, lifetime, box_tag(operation_key))
                    self._opened[request_id] = (requested, identity)
            if closing:
                session.close()
                raise ServiceError("The sandbox broker closed during creation.")
            return {"sandbox_id": identity}
        finally:
            with self._lock:
                self._opening.discard(request_id)

    def allow_guest_hosts(self, allowed_hosts: tuple[str, ...]) -> None:
        """Set the most a guest-opened box may reach, such as a proposer's registries.

        Args:
            allowed_hosts: Hosts the parent funds for guest boxes; empty keeps
                every guest box offline.

        Raises:
            ServiceError: When a host is a wildcard or empty.
        """
        if any(not host or "*" in host for host in allowed_hosts):
            raise ServiceError("A guest box may reach only named hosts.")
        with self._lock:
            self._guest_hosts = frozenset(allowed_hosts)

    def allow_login(self, cli: CliProvider, settings: Settings) -> None:
        """Let proposer boxes mount a private copy of a CLI's login folder (SKY-1217, SKY-1247).

        A box that asks for it gets a fresh copy of the master folder at
        ``/home/user`` and the vendor's login hosts. The copy never goes back
        to the master, and it is deleted when the box closes.

        Args:
            cli: The vendor CLI whose login the boxes use.
            settings: Settings with the Mac app's state folder.
        """
        with self._lock:
            self._login = (cli, settings)

    def _open_box(self, spec: SandboxSpec) -> SandboxSession:
        """Open one box, with a private login copy and login env when the spec asks for one.

        The login env (Claude Code's token) goes on last, so the spec cannot
        replace it, and only into this box's env, never into a log.

        Args:
            spec: The runtime spec.

        Returns:
            The box; a login box deletes its copy when it closes.

        Raises:
            ServiceError: When the spec asks for a login and the run allows none, or the box cannot give its
                user a copy of the login (also when a user image keeps files in ``GUEST_HOME``).
        """
        if not spec.login:
            return self._runtime.open(spec)
        with self._lock:
            login = self._login
        if login is None:
            raise ServiceError("This run cannot mount a CLI login in its sandbox.")
        cli, settings = login
        copy = contextlib.AsyncExitStack()
        run_login = bridge_run(
            copy.enter_async_context, run_copy(cli, settings, lifetime_seconds=spec.lifetime_seconds)
        )
        env = {"HOME": GUEST_HOME, runner.ENV_LOGIN_HOME: GUEST_HOME}
        if spec.user_image is None:
            env["PATH"] = _LOGIN_PATH
        hosts = tuple(sorted({*spec.allowed_hosts, *VENDORS[cli].login_hosts}))
        try:
            session = self._runtime.open(
                replace(
                    spec,
                    env={**env, **spec.env, **run_login.env},
                    network_disabled=False,
                    allowed_hosts=hosts,
                    mounts=(*spec.mounts, replace(run_login.mount, guest_path=_LOGIN_MOUNT)),
                )
            )
        except BaseException:
            bridge_run(copy.aclose)
            raise
        try:
            _own_login_copy(session)
        except BaseException:
            try:
                session.close()
            finally:
                bridge_run(copy.aclose)
            raise
        return _LoginCopySession(session, lambda: bridge_run(copy.aclose), add_login_bin=spec.user_image is not None)

    def parent_runtime(self, allowed_hosts: tuple[str, ...]) -> _ParentSandboxRuntime:
        """Return a runtime only the trusted parent holds, for its own scoring box.

        Nothing reaches it through :meth:`handle`, so the guest's boxes stay
        limited to the hosts :meth:`allow_guest_hosts` granted however it asks.

        Args:
            allowed_hosts: Package registries the box may reach until the
                parent switches its network off.

        Returns:
            The parent-only runtime.

        Raises:
            ServiceError: When a host is not a known package registry.
        """
        if not set(allowed_hosts) <= set(PACKAGE_REGISTRY_HOSTS):
            raise ServiceError("A parent box may reach only package registries.")
        return _ParentSandboxRuntime(self, tuple(sorted(set(allowed_hosts))))

    def _open_parent(self, spec: SandboxSpec) -> ParentSandboxSession:
        """Open a parent-only box on the broker's billing, sized by its own spec.

        Args:
            spec: Lifetime, vcpus, operation identity and hosts for the box.

        Returns:
            The box, closed with the broker if the parent never closes it.

        Raises:
            ServiceError: When the spec carries credentials or mounts, or exceeds the profile.
        """
        if spec.inject_headers or spec.env:
            raise ServiceError("A parent box must not carry credentials in its environment or network.")
        if spec.mounts:
            # The broker adds the only mount a parent box may have, the CLI login
            # copy, from ``spec.login``; a caller's mount would otherwise vanish.
            raise ServiceError("A parent box cannot mount host folders; ask for a CLI login instead.")
        if not spec.operation_key:
            raise ServiceError("A parent box requires a stable operation identity.")
        hosts = tuple(sorted(set(spec.allowed_hosts)))
        with self._lock:
            if self._closed:
                raise ServiceError("The sandbox broker is closed.")
        session = ParentSandboxSession(
            self._open_box(
                SandboxSpec(
                    lifetime_seconds=_duration(spec.lifetime_seconds, self._maximum),
                    # A user image replaces the broker's image only through the
                    # runtime, which refuses it when it cannot pull or copy it.
                    image=spec.user_image.reference if spec.user_image is not None else self._image,
                    # The parent's own spec sizes its box: the contract's [run],
                    # [metric] and [target.*] vcpus reach the candidate, metric and
                    # stage boxes (SKY-980).
                    vcpus=spec.vcpus,
                    tags=self._tags,
                    network_disabled=not hosts,
                    allowed_hosts=hosts,
                    operation_key=spec.operation_key,
                    services=spec.services,
                    snapshot_id=spec.snapshot_id if self._snapshots_live() else None,
                    user_image=spec.user_image,
                    login=spec.login,
                )
            ),
            self._parent_command_runner,
            self._forget_parent,
            box_tag(spec.operation_key),
        )
        with self._lock:
            closing = self._closed
            if not closing:
                self._parent_sessions.append(session)
        if closing:
            session.close()
            raise ServiceError("The sandbox broker closed during creation.")
        return session

    def _snapshot_parent(self, session: SandboxSession, cache_key: str) -> str | None:
        """Save one parent box in the run's snapshot cache.

        Args:
            session: The parent box after its setup.
            cache_key: Names the box's setup.

        Returns:
            The snapshot id, or ``None`` when the run or the box has no snapshots.

        Raises:
            ServiceError: When the provider refuses the snapshot.
        """
        take = getattr(session, "snapshot", None)
        if take is None or not self._snapshots_live():
            return None
        return take(self._snapshots, cache_key)

    def _snapshots_live(self) -> bool:
        """Return whether boxes may still save or start from the run's snapshots.

        After the run deadline the cache closes and deletes its snapshots, so
        their storage holds settle. A box that asked for a snapshot then opens
        empty, and its caller's tree check sends it back to a normal setup.
        Only the first call after the deadline closes the cache, so a failed
        delete does not slow every later box; the run end tries it again.

        Returns:
            ``False`` when the run has no snapshot cache or its deadline passed.
        """
        if self._snapshots is None or self._snapshots_expired:
            return False
        if not self._snapshots.past_deadline():
            return True
        with self._lock:
            if self._snapshots_expired:
                return False
            self._snapshots_expired = True
        try:
            bridge_run(self._snapshots.close)
        except Exception as error:
            logger.warning(
                "The expired setup snapshots were not deleted (%s); the run end retries it", type(error).__name__
            )
        return False

    def _release_snapshot(self, cache_key: str) -> None:
        """Delete the run's snapshots for one key, when the run has a snapshot cache.

        Args:
            cache_key: Names the setup whose snapshots end.

        Raises:
            Exception: The provider's delete failed; the run end tries it again.
        """
        if self._snapshots is not None:
            bridge_run(self._snapshots.release, cache_key)

    def _forget_parent(self, session: ParentSandboxSession) -> None:
        """Drop a closed parent box so a long run does not keep one per stage and evaluation.

        Args:
            session: The box that just closed.
        """
        with self._lock:
            if session in self._parent_sessions:
                self._parent_sessions.remove(session)

    def handle(self, action: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        """Perform one non-streaming action inside an owned guest sandbox.

        Args:
            action: Open, write, read, close, or codex_requirements.
            payload: JSON action parameters from the separately authenticated control route.
                ``codex_requirements`` reads only the sandbox handle from it.

        Returns:
            JSON guest data, excluding credentials, provider metadata, and settlement state.
        """
        if action == "open":
            return self._open(payload)
        owned = self._owned(payload)
        if action == "write":
            raw = payload.get("files")
            if not isinstance(raw, dict) or any(not isinstance(content, str) for content in raw.values()):
                raise ServiceError("Sandbox writes require text files.")
            files = {_relative_path(path): content for path, content in raw.items()}
            if sum(len(content.encode()) for content in files.values()) > _MAX_FILE_BYTES:
                raise ServiceError("Sandbox file upload exceeds the per-request limit.")
            owned.session.write_files(files)
            return {}
        if action == "read":
            content = owned.session.read_file(_relative_path(payload.get("path")))
            if content is not None and len(content.encode()) > _MAX_FILE_BYTES:
                raise ServiceError("Sandbox file exceeds the per-response limit.")
            return {"content": content}
        if action == "codex_requirements":
            write_codex_requirements(owned.session)
            return {}
        if action == "close":
            with self._lock:
                self._sessions.pop(payload["sandbox_id"], None)
            owned.session.close()
            return {}
        raise ServiceError("Unsupported sandbox control action.")

    def run(self, payload: Mapping[str, Any], on_output: OutputSink | None = None) -> CommandResult:
        """Stream a guest command through the optional trusted model mailbox.

        Args:
            payload: Owned sandbox handle, command, environment, and optional timeout.
            on_output: Consumer for guest output after parent-side interception.

        Returns:
            The final command outcome for the NDJSON terminal frame.
        """
        owned = self._owned(payload)
        if payload.get("sudo", False) is not False:
            raise ServiceError("Sandbox commands from the child cannot run as root.")
        command = payload.get("command")
        if not isinstance(command, str) or not command:
            raise ServiceError("Sandbox commands must be nonempty strings.")
        timeout = payload.get("timeout_seconds")
        timeout = owned.lifetime_seconds if timeout is None else _duration(timeout, owned.lifetime_seconds)
        env = _environment(payload.get("env"))
        if isinstance(owned.session, _LoginCopySession):
            _refuse_gateway_key(env)
        options = {"env": env, "timeout_seconds": timeout, "on_output": on_output}
        if self._command_runner is not None:
            # The mailbox sends its caller's tags over the guest's, so a guest
            # cannot name another box for its calls.
            with usage_scope(box=owned.box):
                return self._command_runner(owned.session, command, **options)
        return owned.session.run(command, **options)

    def close(self) -> None:
        """Stop every owned sandbox, preserving any failed settlement for reconciliation.

        Raises:
            BaseException: The first cleanup failure, after every owned session is closed.
        """
        with self._lock:
            self._closed = True
            owned = tuple(item.session for item in self._sessions.values()) + tuple(self._parent_sessions)
            self._sessions.clear()
            self._parent_sessions.clear()
        failure: BaseException | None = None
        for session in owned:
            try:
                session.close()
            except BaseException as error:
                failure = failure or error
        # After the boxes: a snapshot's builder box must be stopped before
        # its delete destroys it.
        if self._snapshots is not None:
            try:
                bridge_run(self._snapshots.close)
            except BaseException as error:
                failure = failure or error
        if failure is not None:
            raise failure
