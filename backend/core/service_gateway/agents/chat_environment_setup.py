"""Run an environment's setup script once, and keep the file system for later chats (SKY-1406).

The setup runs as root in a sandbox of its own, before any chat file, variable
or repository is there. Its file system becomes the saved copy that the
environment's chats start from. The row of the environment is the only shared
state: it holds the claim of the setup that runs now, so two backends or two
chats never pay for the same setup twice.
"""

from __future__ import annotations

import logging
import posixpath
import shlex
import threading
import time
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any
from uuid import uuid4

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from ...sandbox import sync_bridge
from ...sandbox.environment import ExecResult, SandboxEnvironment
from ...storage.models import ChatEnvironmentModel
from .chat_box_hold import BoxHold
from .chat_box_image import BoxImage, ChatBoxImages, image_start_errors
from .chat_environment import ChatEnvironment, loaded_environment
from .chat_storage_hold import PaidSnapshots
from .chat_workspace import SnapshotKeeper, WorkspaceError, drop_snapshots

logger = logging.getLogger(__name__)

# A saved copy gets old packages, so it is made again after this time.
COPY_LIFE = timedelta(days=2)
SETUP_TIMEOUT_SECONDS = 1800
# A failed setup is not paid for again by each new command; a changed script or a test run starts it at once.
FAILURE_KEPT = timedelta(minutes=10)
OUTPUT_KEPT_CHARS = 20_000
_TICK_SECONDS = 2.0
# A claim with no sign of life for this time belongs to a backend that is gone.
_CLAIM_LOST_AFTER = timedelta(minutes=3)
_CLAIM_SIGN_SECONDS = 30.0
_SHUTDOWN_MARGIN_SECONDS = 60
_SHORT_SECONDS = 60
_SCRIPT_PATH = ".skynet-setup.sh"
# The output stays in this file of the sandbox: a noisy script must not fill the memory of the backend.
_LOG_PATH = ".skynet-setup.log"


class SetupFailedError(WorkspaceError):
    """The setup script failed, so no sandbox of the environment opened."""


class SetupStoppedError(WorkspaceError):
    """The chat closed while its environment was prepared."""


@dataclass
class _Output:
    """The end of the script's output, as far as Skynet read it."""

    tail: str = ""


@dataclass
class Prepared:
    """What the next sandbox starts from."""

    environment: ChatEnvironment
    # The machine that a sandbox starts from when there is no snapshot.
    image: BoxImage
    # The snapshot of the file system after the setup, or None for an environment with no script.
    snapshot_id: str | None = None
    # Whether this call ran the script.
    ran: bool = False


def _parse(value: Any) -> datetime:
    """Read a stored time.

    Args:
        value: An ISO text.

    Returns:
        The time, or the oldest one for a value that is no time.
    """
    try:
        return datetime.fromisoformat(str(value))
    except ValueError:
        return datetime.min.replace(tzinfo=UTC)


def copy_is_fresh(copy: Mapping[str, Any] | None, key: str, now: datetime) -> bool:
    """Tell whether a saved copy still stands for an environment.

    Args:
        copy: The stored copy.
        key: The key of the environment's inputs now.
        now: The time now.

    Returns:
        True for a copy of the same inputs that did not end and is younger than two days.
    """
    return copy is not None and copy.get("key") == key and "ended" not in copy and not _is_old(copy, now)


def ended_copy(copy: Mapping[str, Any], now: datetime) -> dict[str, Any]:
    """Mark a copy that no chat starts from any more, because its owner pays only until then.

    Args:
        copy: The stored copy.
        now: The time now.

    Returns:
        The copy with the first time at which it was useless.
    """
    times = [now, _parse(copy.get("created_at")) + COPY_LIFE]
    if "ended" in copy:
        times.append(_parse(copy["ended"]))
    return {**copy, "ended": min(times).isoformat()}


def _is_old(copy: Mapping[str, Any], now: datetime) -> bool:
    """Tell whether a copy is too old for a new chat.

    Args:
        copy: The stored copy.
        now: The time now.

    Returns:
        True after two days.
    """
    return now - _parse(copy.get("created_at")) >= COPY_LIFE


def setup_is_running(setup: Mapping[str, Any] | None, now: datetime) -> bool:
    """Tell whether a live backend runs the environment's setup now.

    Args:
        setup: The stored state of the last setup.
        now: The time now.

    Returns:
        False also for a claim whose backend is gone.
    """
    return setup is not None and setup.get("state") == "running" and now - _parse(setup.get("at")) < _CLAIM_LOST_AFTER


def failure_text(setup: Mapping[str, Any]) -> str:
    """Tell the agent that the setup failed, with the script's output.

    Args:
        setup: The stored state of the failed setup.

    Returns:
        The text.
    """
    return (
        f"The setup script of this chat's environment failed ({setup.get('reason', 'unknown reason')}), so no sandbox "
        "opened. Tell the user to correct the script in the environment's settings. The end of its output:\n"
        f"{str(setup.get('output', ''))[-4000:]}\n"
    )


@dataclass
class EnvironmentSetup:
    """Give the saved copy of one environment, and make it when there is none."""

    engine: Engine
    username: str
    # Reads which environment to prepare, so a changed choice counts at the next sandbox.
    load: Callable[[], ChatEnvironment]
    # Opens a stopped sandbox for the script, from the environment's own options and those of its image.
    factory: Callable[[ChatEnvironment, dict[str, Any]], SandboxEnvironment]
    images: ChatBoxImages
    snapshots: SnapshotKeeper
    hold: Callable[[float], BoxHold]
    lifetime: float
    clock: Callable[[], float] = time.monotonic
    now: Callable[[], datetime] = lambda: datetime.now(UTC)
    tick: float = _TICK_SECONDS
    _signed: float = field(default=0.0, init=False)
    _cents: int = field(default=0, init=False)

    def prepare(
        self,
        *,
        archive: bytes | None = None,
        again: bool = False,
        stopped: threading.Event | None = None,
        on_run: Callable[[], None] | None = None,
    ) -> Prepared:
        """Return what a sandbox of the environment starts from; run the setup only when no fresh copy exists.

        Args:
            archive: The packed repository of the chat, which can name the machine image.
            again: Run the script also when a fresh copy exists, for the user's test.
            stopped: Set when nobody waits for the sandbox any more.
            on_run: Called when the script is about to run.

        Returns:
            The environment and its copy.

        Raises:
            SetupFailedError: When the script failed.
            SetupStoppedError: When ``stopped`` was set.
            BoxHoldError: When the wallet cannot pay.
        """
        stopped = stopped or threading.Event()
        asked: tuple[str | None, str | None] | None = None
        image = BoxImage("")
        while True:
            environment = self.load()
            if stopped.is_set():
                raise SetupStoppedError("This chat closed while its environment was prepared.")
            if asked != (environment.image, environment.dockerfile):
                image = self.images.resolve(environment, archive, stopped)
                asked = (environment.image, environment.dockerfile)
            if not environment.setup_script.strip():
                return Prepared(environment, image)
            key = environment.copy_key(image.reference)
            state = self._claim(environment, image, key, again=again)
            if isinstance(state, Prepared):
                return state
            if state is None:
                # Another chat runs the same setup; its copy serves this chat too.
                stopped.wait(self.tick)
                again = False
                continue
            if on_run is not None:
                on_run()
            copy = self._run(environment, image, key, state, stopped)
            if copy is not None:
                return Prepared(environment, image, str(copy["id"]), ran=True)
            # The user changed the environment while its old script ran, so the new one runs now.

    def _claim(self, environment: ChatEnvironment, image: BoxImage, key: str, *, again: bool) -> Prepared | str | None:
        """Read the row, and take the setup when it must run and nobody runs it.

        Args:
            environment: The environment as it was read.
            image: Its machine image.
            key: The key of its inputs.
            again: Whether a fresh copy or a kept failure must not stop the run.

        Returns:
            The prepared start, the token of this caller's claim, or None while another caller runs the setup.

        Raises:
            SetupFailedError: When the same script failed a short time ago.
        """
        now = self.now()
        with Session(self.engine) as session:
            row = session.scalars(
                select(ChatEnvironmentModel)
                .where(ChatEnvironmentModel.id == environment.id, ChatEnvironmentModel.username == self.username)
                .with_for_update()
            ).one_or_none()
            if row is None:
                raise WorkspaceError("The environment of this chat was deleted.")
            setup = row.setup or {}
            if not again and copy_is_fresh(row.saved_copy, key, now):
                return Prepared(environment, image, str((row.saved_copy or {})["id"]))
            if setup_is_running(setup, now):
                return None
            if (
                not again
                and setup.get("state") == "failed"
                and setup.get("key") == key
                and now - _parse(setup.get("at")) < FAILURE_KEPT
            ):
                raise SetupFailedError(failure_text(setup))
            token = uuid4().hex
            row.setup = {"state": "running", "output": "", "key": key, "token": token, "at": now.isoformat()}
            session.commit()
            return token

    def take_cents(self) -> int:
        """Take the whole cents that left the wallet since the last call, also for a setup that failed.

        Returns:
            The cents for the image, the setup's sandbox and the storage of its copy.
        """
        cents, self._cents = self._cents, 0
        return cents + self.images.take_cents() + self.snapshots.take_cents()

    def forget_copy(self, snapshot_id: str) -> None:
        """Remove a copy that no sandbox could start from, so the next start makes a new one.

        Args:
            snapshot_id: The copy's snapshot.
        """
        environment = self.load()
        with Session(self.engine) as session:
            row = session.scalars(
                select(ChatEnvironmentModel).where(
                    ChatEnvironmentModel.id == environment.id, ChatEnvironmentModel.username == self.username
                )
            ).one_or_none()
            copy = row.saved_copy if row is not None else None
        if copy is None or copy.get("id") != snapshot_id:
            return
        if (ended := _end_named(self.engine, environment.id, copy, self.now())) is not None:
            drop_snapshots([ended], self.snapshots, partial(_forget_named, self.engine, environment.id))

    def _run(
        self, environment: ChatEnvironment, image: BoxImage, key: str, token: str, stopped: threading.Event
    ) -> dict[str, Any] | None:
        """Run the script in its own sandbox and store the copy.

        Args:
            environment: The environment.
            image: Its machine image.
            key: The key of its inputs.
            token: This caller's claim.
            stopped: Set when nobody waits any more.

        Returns:
            The stored copy, or None when the environment changed while the script ran.

        Raises:
            SetupFailedError: When the script failed.
            WorkspaceError: When the sandbox, the wallet or the provider failed.
        """
        output = _Output()
        try:
            snapshot = self._snapshot_after_script(environment, image, token, stopped, output)
        except SetupFailedError as error:
            setup = self._finish(environment, token, state="failed", reason=str(error), output=output, key=key)
            raise SetupFailedError(failure_text(setup)) from error
        except Exception as error:
            # Not the script's fault: the next command tries again.
            reason = str(error) if isinstance(error, WorkspaceError) else f"the sandbox failed: {type(error).__name__}"
            self._finish(environment, token, state="stopped", reason=reason, output=output, key="")
            if isinstance(error, WorkspaceError):
                raise
            logger.warning("A chat environment setup failed: %s", type(error).__name__)
            raise WorkspaceError(
                f"The setup of this chat's environment did not run ({type(error).__name__})."
            ) from error
        copy = {
            "id": snapshot["id"],
            "builder": snapshot["builder"],
            "key": key,
            "created_at": self.now().isoformat(),
        }
        try:
            old = self._store(environment, image, token, copy, output)
        except Exception as error:
            drop_snapshots([ended_copy(copy, self.now())], self.snapshots)
            self._finish(environment, token, state="stopped", reason="the setup was not saved", output=output, key="")
            logger.warning("A saved copy was not recorded: %s", type(error).__name__)
            raise WorkspaceError("The setup of this chat's environment could not be saved. Try again later.") from error
        if old is copy:
            drop_snapshots([ended_copy(copy, self.now())], self.snapshots)
            return None
        if old:
            # No row names it now, so the usage job finds it when this delete never ends.
            drop_snapshots([ended_copy(old, self.now())], self.snapshots)
        return copy

    def _snapshot_after_script(
        self,
        environment: ChatEnvironment,
        image: BoxImage,
        token: str,
        stopped: threading.Event,
        output: _Output,
    ) -> dict[str, Any]:
        """Open the sandbox, run the script as root, and keep the file system.

        Args:
            environment: The environment.
            image: Its machine image.
            token: This caller's claim.
            stopped: Set when nobody waits any more.
            output: Takes the script's output.

        Returns:
            The snapshot, whose storage the wallet holds.

        Raises:
            SetupFailedError: When the script did not end with 0 in time.
            WorkspaceError: When the wallet cannot pay or nobody waits.
        """
        hold = self.hold(self.lifetime)
        env: SandboxEnvironment | None = None
        started: float | None = None
        try:
            env = self.factory(environment, self.images.options(image))
            try:
                with image_start_errors():
                    # The image copy can take long, and it is no box time, so the hold opens after it.
                    self._copy_image(env, environment, token, stopped, output)
                    hold.open(network=bool(environment.allowed_hosts))
                    sync_bridge.run(env.start)
                hold.confirm()
            except SetupStoppedError:
                raise
            except Exception as error:
                self.images.start_failed(image, error)
                raise
            started = self.clock()
            result = self._follow(env, environment, token, stopped, hold, started, output)
            if not result.ok:
                raise SetupFailedError(
                    f"it ran longer than {SETUP_TIMEOUT_SECONDS // 60} minutes"
                    if result.timed_out
                    else f"exit code {result.exit_code}"
                )
            return self.snapshots.take(env)
        finally:
            if env is not None:
                # After a snapshot the sandbox is stopped already, and a stop of it does nothing.
                with suppress(Exception):
                    sync_bridge.run(env.stop)
                if hold.network_covered:
                    hold.count(env.network_use().transferred)
            try:
                hold.end(0.0 if started is None else min(self.clock() - started, self.lifetime))
            except Exception as error:
                logger.warning("A setup sandbox was not settled: %s", type(error).__name__)
            self._cents += hold.take_cents()

    def _copy_image(
        self,
        env: SandboxEnvironment,
        environment: ChatEnvironment,
        token: str,
        stopped: threading.Event,
        output: _Output,
    ) -> None:
        """Copy the sandbox's image, and sign the claim while the copy runs.

        Args:
            env: The sandbox, which did not start yet.
            environment: The environment.
            token: This caller's claim.
            stopped: Set when nobody waits any more.
            output: The script's output, which is still empty.

        Raises:
            SetupStoppedError: When nobody waits any more.
        """
        self._signed = self.clock()
        future = sync_bridge.submit(env.prepare)
        try:
            while not future.done():
                with suppress(TimeoutError):
                    future.result(self.tick)
                if stopped.is_set():
                    raise SetupStoppedError("This chat closed while its environment was prepared.")
                if not future.done() and self.clock() - self._signed >= _CLAIM_SIGN_SECONDS:
                    self._signed = self.clock()
                    try:
                        self._sign(environment, token, output)
                    except Exception as error:
                        # The claim holds for some minutes, so the next sign can still come in time.
                        logger.warning("A running setup was not signed: %s", type(error).__name__)
            future.result()
        finally:
            future.cancel()

    def _follow(
        self,
        env: SandboxEnvironment,
        environment: ChatEnvironment,
        token: str,
        stopped: threading.Event,
        hold: BoxHold,
        started: float,
        output: _Output,
    ) -> ExecResult:
        """Run the script, and pay and sign the claim while it runs.

        Args:
            env: The running sandbox.
            environment: The environment.
            token: This caller's claim.
            stopped: Set when nobody waits any more.
            hold: The wallet hold of the sandbox.
            started: When the sandbox started.
            output: Takes the script's output.

        Returns:
            The script's result.

        Raises:
            SetupStoppedError: When nobody waits any more.
            BoxUnpaidError: When the balance ran out.
        """
        # A file, because one argument of a command holds less than a quoted script of the largest size.
        sync_bridge.run(env.upload_files, {_SCRIPT_PATH: environment.setup_script})
        who = sync_bridge.run(partial(env.exec, 'id -u; id -g; printf "%s\\n" "$HOME"', timeout_sec=_SHORT_SECONDS))
        self._signed = self.clock()
        future = sync_bridge.submit(
            partial(
                env.exec,
                _as_root(who.stdout.split("\n")),
                timeout_sec=min(SETUP_TIMEOUT_SECONDS, self.lifetime - _SHUTDOWN_MARGIN_SECONDS),
                sudo=True,
            )
        )
        try:
            while True:
                with suppress(TimeoutError):
                    future.result(self.tick)
                if future.done():
                    # A TimeoutError here is the command's own, not the wait's.
                    result = future.result()
                    self._read_output(env, output, last=True)
                    return result
                if stopped.is_set():
                    raise SetupStoppedError("This chat closed while its environment was prepared.")
                live = self.clock() - started
                sign = self.clock() - self._signed >= _CLAIM_SIGN_SECONDS
                if sign and hold.network_covered:
                    sync_bridge.run(env.read_network_use)
                    hold.count(env.network_use().transferred)
                if hold.due(live):
                    hold.cover(live)
                if sign:
                    self._signed = self.clock()
                    try:
                        self._read_output(env, output)
                    except Exception as error:
                        logger.warning("The output of a running setup was not read: %s", type(error).__name__)
                    try:
                        self._sign(environment, token, output)
                    except Exception as error:
                        # The claim holds for some minutes, so the next sign can still come in time.
                        logger.warning("A running setup was not signed: %s", type(error).__name__)
        finally:
            future.cancel()

    def _read_output(self, env: SandboxEnvironment, output: _Output, *, last: bool = False) -> None:
        """Read the end of the script's output from the sandbox.

        Args:
            env: The running sandbox.
            output: Takes the text.
            last: Whether the script ended, so its log must not stay in the copy.
        """
        # A character has 4 bytes at most.
        command = f"/usr/bin/tail -c {4 * OUTPUT_KEPT_CHARS} {_LOG_PATH}"
        if last:
            command += f"; /bin/rm -f {_LOG_PATH}"
        read = sync_bridge.run(partial(env.exec, command, timeout_sec=_SHORT_SECONDS, sudo=True))
        output.tail = read.stdout[-OUTPUT_KEPT_CHARS:].replace("\0", "")

    def _row(self, session: Session, environment: ChatEnvironment, token: str) -> ChatEnvironmentModel | None:
        """Lock the row while this caller still holds the claim.

        Args:
            session: An open session.
            environment: The environment.
            token: This caller's claim.

        Returns:
            The row, or None when it is gone or another caller took the claim.
        """
        row = session.scalars(
            select(ChatEnvironmentModel)
            .where(ChatEnvironmentModel.id == environment.id, ChatEnvironmentModel.username == self.username)
            .with_for_update()
        ).one_or_none()
        return row if row is not None and (row.setup or {}).get("token") == token else None

    def _sign(self, environment: ChatEnvironment, token: str, output: _Output) -> None:
        """Show that the setup still runs, with its output so far.

        Args:
            environment: The environment.
            token: This caller's claim.
            output: The output so far.
        """
        with Session(self.engine) as session:
            if (row := self._row(session, environment, token)) is not None:
                row.setup = {**(row.setup or {}), "output": output.tail, "at": self.now().isoformat()}
                session.commit()

    def _finish(
        self, environment: ChatEnvironment, token: str, *, state: str, reason: str, output: _Output, key: str
    ) -> dict[str, Any]:
        """Record a setup that made no copy.

        Args:
            environment: The environment.
            token: This caller's claim.
            state: ``failed`` or ``stopped``.
            reason: Why, for the user.
            output: The script's output.
            key: The key of the inputs that failed.

        Returns:
            The stored state.
        """
        setup = {
            "state": state,
            "reason": reason,
            "output": output.tail,
            "key": key,
            "at": self.now().isoformat(),
        }
        try:
            with Session(self.engine) as session:
                if (row := self._row(session, environment, token)) is not None:
                    row.setup = setup
                    session.commit()
        except Exception as error:
            # The claim ends by itself when nobody signs it.
            logger.warning("The end of a chat setup was not recorded: %s", type(error).__name__)
        return setup

    def _store(
        self, environment: ChatEnvironment, image: BoxImage, token: str, copy: dict[str, Any], output: _Output
    ) -> dict[str, Any] | None:
        """Put the copy on the row when it still stands for the environment.

        Args:
            environment: The environment as the script saw it.
            image: The machine image that the script ran on.
            token: This caller's claim.
            copy: The new copy.
            output: The script's output.

        Returns:
            The copy that this one replaced, None for none, or ``copy`` itself when it was not stored.
        """
        with Session(self.engine) as session:
            row = self._row(session, environment, token)
            if row is None:
                return copy
            current = loaded_environment(row)
            same_image = (current.image, current.dockerfile) == (environment.image, environment.dockerfile)
            if not same_image or current.copy_key(image.reference) != copy["key"]:
                row.setup = None
                session.commit()
                return copy
            old, row.saved_copy = row.saved_copy, copy
            row.setup = {"state": "done", "output": output.tail, "at": self.now().isoformat()}
            session.commit()
            return old


def _as_root(who: list[str]) -> str:
    """Build the root command that runs the uploaded script.

    The agent's user gets the home folder and the workspace afterwards, so a
    tool that the script installed there also works for the agent.

    Args:
        who: The agent's user id, group id and home folder.

    Returns:
        The command. It ends with the script's exit code.
    """
    uid, gid, home = (*who, "", "", "")[:3]
    known = uid.isdigit() and gid.isdigit() and home.startswith("/") and posixpath.normpath(home) != "/"
    before = f"export HOME={shlex.quote(home)}\n" if known else ""
    after = f'chown -hR {uid}:{gid} {shlex.quote(home)} "$PWD"\n' if known else ""
    return f"{before}/bin/bash {_SCRIPT_PATH} > {_LOG_PATH} 2>&1\ncode=$?\nrm -f {_SCRIPT_PATH}\n{after}exit $code"


def drop_old_copies(engine: Engine, keeper: SnapshotKeeper | None = None, now: datetime | None = None) -> int:
    """Delete the copies that ended or are too old for a new chat, so nobody pays to store them.

    Args:
        engine: The database.
        keeper: Deletes a copy; Vercel by default.
        now: The time now.

    Returns:
        How many copies were deleted.
    """
    now = now or datetime.now(UTC)
    with Session(engine) as session:
        stored = session.execute(
            select(ChatEnvironmentModel.id, ChatEnvironmentModel.username, ChatEnvironmentModel.saved_copy).where(
                ChatEnvironmentModel.saved_copy.is_not(None)
            )
        ).all()
        old = [
            (row_id, owner, copy) for row_id, owner, copy in stored if copy and ("ended" in copy or _is_old(copy, now))
        ]
    return sum(
        _drop_named(engine, PaidSnapshots(engine, owner, keeper), row_id, copy, now) for row_id, owner, copy in old
    )


def _drop_named(
    engine: Engine, snapshots: SnapshotKeeper, environment_id: str, copy: Mapping[str, Any], now: datetime
) -> bool:
    """End a copy that an environment names, delete it, and then remove its name.

    The name stays until the charge ended, so the next sweep repeats what a stopped backend or a failed wallet left.

    Args:
        engine: The database.
        snapshots: Deletes the copy and ends its charge.
        environment_id: The environment.
        copy: The copy as the caller read it.
        now: The time now.

    Returns:
        Whether the copy is gone.
    """
    ended = _end_named(engine, environment_id, copy, now)
    if ended is None or not snapshots.drop(ended):
        return False
    _forget_named(engine, environment_id, copy["id"])
    return True


def _end_named(engine: Engine, environment_id: str, copy: Mapping[str, Any], now: datetime) -> dict[str, Any] | None:
    """Record the end of a copy that an environment names, so no sandbox starts from it.

    Args:
        engine: The database.
        environment_id: The environment.
        copy: The copy as the caller read it.
        now: The time now.

    Returns:
        The copy with its end time, or None when the environment names another one.
    """
    with Session(engine) as session:
        row = session.get(ChatEnvironmentModel, environment_id, with_for_update=True)
        if row is None or (row.saved_copy or {}).get("id") != copy["id"]:
            return None
        ended = row.saved_copy = ended_copy(row.saved_copy or copy, now)
        session.commit()
        return ended


def _forget_named(engine: Engine, environment_id: str, snapshot_id: str) -> None:
    """Remove the name of a deleted copy, unless a new copy took its place.

    Args:
        engine: The database.
        environment_id: The environment.
        snapshot_id: The deleted copy.
    """
    with Session(engine) as session:
        row = session.get(ChatEnvironmentModel, environment_id, with_for_update=True)
        if row is not None and (row.saved_copy or {}).get("id") == snapshot_id:
            row.saved_copy = None
            session.commit()
