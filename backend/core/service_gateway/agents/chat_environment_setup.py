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
import random
import shlex
import threading
import time
from collections.abc import Callable, Mapping
from concurrent.futures import Future
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any
from uuid import uuid4

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from ...billing.vercel_usage import SANDBOX_NETWORK_BYTES_CAP
from ...sandbox import sync_bridge
from ...sandbox.environment import ExecResult, NetworkPolicy, SandboxEnvironment
from ...sandbox.errors import program_refused, sandbox_api_error
from ...storage.models import ChatEnvironmentModel
from .chat_box_hold import BoxHold, BoxUnpaidError, change_network, in_thread
from .chat_box_image import BoxImage, ChatBoxImages, image_start_errors
from .chat_environment import ChatEnvironment, loaded_environment
from .chat_network import removes_access
from .chat_storage_hold import CLEANUP_SECONDS, PaidSnapshots
from .chat_workspace import SnapshotKeeper, WorkspaceError, drop_snapshots

logger = logging.getLogger(__name__)

# A saved copy gets old packages, so it is made again after this time.
COPY_LIFE = timedelta(days=2)
SETUP_TIMEOUT_SECONDS = 1800
# A failed setup is not paid for again by each new command; a changed script or a test run starts it at once.
FAILURE_KEPT = timedelta(minutes=10)
OUTPUT_KEPT_CHARS = 20_000
_NO_ROOT = "the machine image has no `sudo`, so the script could not run as root"
_TICK_SECONDS = 2.0
# A claim with no sign of life for this time belongs to a backend that is gone.
_CLAIM_LOST_AFTER = timedelta(minutes=3)
_CLAIM_SIGN_SECONDS = 30.0
_SHUTDOWN_MARGIN_SECONDS = 60
_SHORT_SECONDS = 60
_SCRIPT_PATH = ".skynet-setup.sh"
# The output stays in this file of the sandbox: a noisy script must not fill the memory of the backend.
_LOG_PATH = ".skynet-setup.log"
_CLOSED = "This chat closed while its environment was prepared."
_STRICTER = (
    "The network of this environment got stricter while its setup script ran, so Skynet stopped the script. The next "
    "command runs it again with the new network."
)
_UNMEASURED = (
    "Skynet could not measure the network traffic of the sandbox that ran the setup script, so Skynet stopped it. The "
    "script is not the cause. The next command runs it again."
)


class SetupFailedError(WorkspaceError):
    """The setup script failed, so no sandbox of the environment opened."""


class NoRootError(SetupFailedError):
    """The machine image cannot run any script as root, so the sandbox opens without the setup."""


class SetupStoppedError(WorkspaceError):
    """The chat closed while its environment was prepared."""


@dataclass
class _Output:
    """The end of the script's output, as far as Skynet read it."""

    tail: str = ""


@dataclass
class _Claim:
    """The right to run an environment's setup and to write its result."""

    environment: ChatEnvironment
    token: str
    # Set when nobody waits for the sandbox any more.
    stopped: threading.Event
    # When the claim was signed last, on the setup's clock.
    signed: float
    output: _Output = field(default_factory=_Output)


@dataclass
class _LiveBox:
    """The setup's box while it costs money."""

    env: SandboxEnvironment
    hold: BoxHold
    started: float
    # The network rules that the box has.
    policy: NetworkPolicy
    # Whether the box had access that the user removed, so only its confirmed end is enough.
    stale: bool = False
    # Whether the script still runs, so the box can be read and an unpaid one must end.
    runs_script: bool = True
    # Whether the wallet refused to pay for the save, so nobody asks it again.
    refused: bool = False
    # The seconds that the box lived, once it is stopped; the count of its last traffic can take longer.
    lived: float | None = None

    def live(self, now: float) -> float:
        """Return the seconds that the user pays.

        Args:
            now: The time on the setup's clock.

        Returns:
            The seconds.
        """
        return now - self.started if self.lived is None else self.lived

    def end(self, now: float) -> None:
        """Stop the paid time, unless it stopped before.

        Args:
            now: The time on the setup's clock.
        """
        self.lived = self.live(now)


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
    # Why the sandbox has no result of the setup script, for the agent, or an empty string.
    note: str = ""


def _without_setup(environment: ChatEnvironment, image: BoxImage) -> Prepared:
    """Let the sandbox open without the setup, because its image can never run the script.

    Args:
        environment: The environment.
        image: Its machine image.

    Returns:
        The start, with a note that names the cause.
    """
    return Prepared(
        environment,
        image,
        note=f"Note: the setup script of the environment {environment.name!r} did not run: {_NO_ROOT}. Tell the user "
        "to use an image with `sudo`. This sandbox works, but it has nothing that the script installs.\n",
    )


def _reason(error: Exception) -> str:
    """Tell the user why a setup stopped, when the script is not the cause.

    Args:
        error: The failure.

    Returns:
        The text, with no detail of an unknown error.
    """
    return str(error) if isinstance(error, WorkspaceError) else f"the sandbox failed: {type(error).__name__}"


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
        "opened. Tell the user to correct the script in the environment's settings, or to pick another environment "
        "when this one is archived. The end of its output:\n"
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
            on_run: Called when the row shows this caller's run, before the machine image is ready.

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
        claim: _Claim | None = None

        def claimed(environment: ChatEnvironment, key: str) -> Prepared | _Claim | None:
            """Claim the setup, or keep the claim that this call holds, and tell the caller about a new one."""
            state = self._claim(environment, image, key, again=again, held=claim.token if claim else "")
            if not isinstance(state, str):
                return state
            if claim is not None and claim.token == state:
                return claim
            if on_run is not None:
                on_run()
            return _Claim(environment, state, stopped, signed=self.clock())

        try:
            while True:
                environment = self.load()
                if stopped.is_set():
                    raise SetupStoppedError(_CLOSED)
                if again and claim is None and environment.setup_script.strip():
                    # The image build can take long and can fail, so the row shows the user's test before it.
                    state = claimed(environment, "")
                    if not isinstance(state, _Claim):
                        stopped.wait(self.tick)
                        again = False
                        continue
                    claim = state
                if asked != (environment.image, environment.dockerfile):
                    image = self._resolve(environment, archive, stopped, claim)
                    asked = (environment.image, environment.dockerfile)
                if not environment.setup_script.strip():
                    if claim is not None:
                        self._finish(claim, state="stopped", reason="the setup script is empty now", key="")
                    return Prepared(environment, image)
                key = environment.copy_key(image.reference)
                state = claimed(environment, key)
                if isinstance(state, Prepared):
                    return state
                if state is None:
                    # Another chat runs the same setup; its copy serves this chat too.
                    stopped.wait(self.tick)
                    again, claim = False, None
                    continue
                claim = state
                claim.environment = environment
                try:
                    copy = self._run(image, key, claim)
                except NoRootError:
                    return _without_setup(environment, image)
                if copy is not None:
                    return Prepared(environment, image, str(copy["id"]), ran=True)
                # The user changed the environment, or another chat took a claim that nobody signed. The new
                # environment has no copy yet, so its script runs now; a copy of the other chat serves this one.
                again, claim = False, None
        except Exception as error:
            if claim is not None:
                # A setup that already recorded its end gave the claim back, and then this changes nothing.
                self._finish(claim, state="stopped", reason=_reason(error), key="")
            raise

    def _resolve(
        self, environment: ChatEnvironment, archive: bytes | None, stopped: threading.Event, claim: _Claim | None
    ) -> BoxImage:
        """Get the machine image, and keep the claim while the image is built.

        Args:
            environment: The environment.
            archive: The packed repository of the chat.
            stopped: Set when nobody waits any more; it also ends the build.
            claim: This caller's claim, or None before there is one.

        Returns:
            The image.
        """
        work = partial(self.images.resolve, environment, archive, stopped)
        return work() if claim is None else self._wait_for(in_thread(work), claim, can_stop=False)

    def _wait_for(
        self, future: Future[Any], claim: _Claim, *, box: _LiveBox | None = None, can_stop: bool = True
    ) -> Any:
        """Wait for one step of the setup. Every step that can take long goes through here.

        Meanwhile the claim is signed, so no other chat pays for the same setup, and a live box stays paid.

        Args:
            future: The step.
            claim: This caller's claim.
            box: The live box, or None while no box runs.
            can_stop: Whether the step ends when nobody waits any more.

        Returns:
            What the step returned.

        Raises:
            SetupStoppedError: When nobody waits any more.
            BoxUnpaidError: When the balance ran out while the script ran.
            SetupFailedError: When the script used the traffic that is reserved for it.
            WorkspaceError: When nobody can count its traffic, or the user removed network access.
            Exception: What the step raised.
        """
        try:
            while True:
                with suppress(TimeoutError):
                    future.result(self.tick)
                if future.done():
                    # A TimeoutError here is the step's own, not the wait's.
                    return future.result()
                if can_stop and claim.stopped.is_set():
                    raise SetupStoppedError(_CLOSED)
                sign = self.clock() - claim.signed >= _CLAIM_SIGN_SECONDS
                if box is not None:
                    self._pay(box, sign)
                    if sign and box.runs_script:
                        self._follow_network(box, claim)
                if sign:
                    claim.signed = self.clock()
                    try:
                        if box is not None and box.runs_script:
                            self._read_output(box.env, claim.output)
                    except Exception as error:
                        logger.warning("The output of a running setup was not read: %s", type(error).__name__)
                    try:
                        self._sign(claim)
                    except Exception as error:
                        # The claim holds for some minutes, so the next sign can still come in time.
                        logger.warning("A running setup was not signed: %s", type(error).__name__)
        finally:
            future.cancel()

    def _follow_network(self, box: _LiveBox, claim: _Claim) -> None:
        """Give the setup's box the network settings that the user saved while the script runs.

        Args:
            box: The box.
            claim: This caller's claim.

        Raises:
            BoxUnpaidError: When the balance cannot pay for a network that opens.
            WorkspaceError: When the user removed access, which open connections of the script would keep.
            Exception: When the provider did not confirm the rules, so the setup must not go on.
        """
        try:
            current = self.load()
        except Exception as error:
            logger.warning("The network settings of a running setup were not read: %s", type(error).__name__)
            return
        # The chat can use another environment now, and this box is still the setup of the first one.
        if current.id != claim.environment.id:
            return
        policy = current.network()
        if removes_access(box.policy, policy):
            box.stale = True
            raise WorkspaceError(_STRICTER)
        change_network(box.env, box.hold, box.live(self.clock()), policy)
        box.policy = policy

    def _pay(self, box: _LiveBox, sign: bool) -> None:
        """Hold the next minutes of the setup's box when the last ones end soon.

        Args:
            box: The box.
            sign: Whether the regular look at the slower facts is due.

        Raises:
            BoxUnpaidError: When the balance ran out while the script ran.
            SetupFailedError: When the script used the traffic that is reserved for it.
            WorkspaceError: When nobody can count its traffic; the script is not the cause.
        """
        live = box.live(self.clock())
        if box.runs_script:
            if sign and box.hold.network_covered:
                sync_bridge.run(box.env.read_network_use)
                use = box.env.network_use()
                box.hold.count(use.transferred)
                box.hold.watch(use.measured)
                if box.hold.unmeasured():
                    raise WorkspaceError(_UNMEASURED)
                if box.hold.transfer_spent():
                    raise SetupFailedError(
                        f"it used the {SANDBOX_NETWORK_BYTES_CAP // 10**9} GB of network traffic that Skynet reserves "
                        "for a setup, so Skynet stopped it"
                    )
            if box.hold.due(live):
                box.hold.cover(live)
        elif sign and not box.refused and box.hold.due(live):
            try:
                box.hold.cover(live)
            except Exception as error:
                box.refused = isinstance(error, BoxUnpaidError)
                # The script is done, so its copy is still made; the end takes what the balance can pay.
                logger.warning("The save of a setup was not covered: %s", type(error).__name__)

    def _claim(
        self, environment: ChatEnvironment, image: BoxImage, key: str, *, again: bool, held: str
    ) -> Prepared | str | None:
        """Read the row, and take the setup when it must run and nobody runs it.

        Args:
            environment: The environment as it was read.
            image: Its machine image.
            key: The key of its inputs.
            again: Whether a fresh copy or a kept failure must not stop the run.
            held: The token of the claim that this caller already holds, or an empty string.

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
            if held and setup.get("token") == held:
                row.setup = {**setup, "key": key, "at": now.isoformat()}
                session.commit()
                return held
            # A caller that lost its claim takes what the next one made, so the user does not pay twice.
            again = again and not held
            if not again and copy_is_fresh(row.saved_copy, key, now):
                return Prepared(environment, image, str((row.saved_copy or {})["id"]))
            if setup_is_running(setup, now):
                return None
            if not again and setup.get("state") == "failed" and setup.get("key") == key:
                age = now - _parse(setup.get("at"))
                # The key names the image, so only another image can end this failure.
                if setup.get("reason") == _NO_ROOT and age < COPY_LIFE:
                    return _without_setup(environment, image)
                if age < FAILURE_KEPT:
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

    def _run(self, image: BoxImage, key: str, claim: _Claim) -> dict[str, Any] | None:
        """Run the script in its own sandbox and store the copy.

        Args:
            image: The environment's machine image.
            key: The key of its inputs.
            claim: This caller's claim.

        Returns:
            The stored copy, or None when the environment changed while the script ran.

        Raises:
            NoRootError: When the image has no ``sudo``.
            SetupFailedError: When the script failed.
            WorkspaceError: When the sandbox, the wallet or the provider failed.
        """
        try:
            snapshot = self._snapshot_after_script(image, claim)
        except SetupFailedError as error:
            setup = self._finish(claim, state="failed", reason=str(error), key=key)
            if isinstance(error, NoRootError):
                raise
            raise SetupFailedError(failure_text(setup)) from error
        except Exception as error:
            # Not the script's fault: the next command tries again.
            self._finish(claim, state="stopped", reason=_reason(error), key="")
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
            old = self._store(image, claim, copy)
        except Exception as error:
            drop_snapshots([ended_copy(copy, self.now())], self.snapshots)
            self._finish(claim, state="stopped", reason="the setup was not saved", key="")
            logger.warning("A saved copy was not recorded: %s", type(error).__name__)
            raise WorkspaceError("The setup of this chat's environment could not be saved. Try again later.") from error
        if old is copy:
            drop_snapshots([ended_copy(copy, self.now())], self.snapshots)
            return None
        if old:
            # No row names it now, so the usage job finds it when this delete never ends.
            drop_snapshots([ended_copy(old, self.now())], self.snapshots)
        return copy

    def _snapshot_after_script(self, image: BoxImage, claim: _Claim) -> dict[str, Any]:
        """Open the sandbox, run the script as root, and keep the file system.

        Args:
            image: The environment's machine image.
            claim: This caller's claim; its output gets the script's output.

        Returns:
            The snapshot, whose storage the wallet holds.

        Raises:
            NoRootError: When the image has no ``sudo``.
            SetupFailedError: When the script did not end with 0 in time.
            WorkspaceError: When the wallet cannot pay or nobody waits.
        """
        hold = self.hold(self.lifetime)
        env: SandboxEnvironment | None = None
        box: _LiveBox | None = None
        try:
            env = self.factory(claim.environment, self.images.options(image))
            try:
                with image_start_errors():
                    # The image copy can take long, and it is no box time, so the hold opens after it.
                    self._wait_for(sync_bridge.submit(env.prepare), claim)
                    if claim.stopped.is_set():
                        raise SetupStoppedError(_CLOSED)
                    policy = claim.environment.network()
                    hold.open(network=not policy.disabled, builder=getattr(env, "name", ""))
                    self._wait_for(sync_bridge.submit(env.start), claim, can_stop=False)
                hold.confirm()
            except SetupStoppedError:
                raise
            except Exception as error:
                self.images.start_failed(image, error)
                raise
            box = _LiveBox(env, hold, self.clock(), policy)
            try:
                result = self._follow(box, claim)
            except Exception as error:
                # The upload of the script needs root too, so this holds for each step. The provider gives the same
                # code for every missing program, and only its text names the one.
                if program_refused(error) and "sudo" in str(sandbox_api_error(error)):
                    raise NoRootError(_NO_ROOT) from error
                raise
            if not result.ok:
                raise SetupFailedError(
                    f"it ran longer than {SETUP_TIMEOUT_SECONDS // 60} minutes"
                    if result.timed_out
                    else f"exit code {result.exit_code}"
                )
            box.runs_script = False
            # The provider can still make the copy when nobody waits, and an unknown copy would stay there.
            save = partial(self.snapshots.take, env, lambda: box.end(self.clock()))
            return self._wait_for(in_thread(save), claim, box=box, can_stop=False)
        finally:
            if env is not None:
                if box is not None:
                    box.runs_script = False
                # After a snapshot the sandbox is stopped already, and a stop of it does nothing.
                if box is not None and box.stale:
                    # Its connections keep the access that the user removed, so one failed stop is not enough.
                    with suppress(Exception):
                        self._wait_for(sync_bridge.submit(env.halt), claim, box=box, can_stop=False)
                with suppress(Exception):
                    self._wait_for(sync_bridge.submit(env.stop), claim, box=box, can_stop=False)
                if hold.network_covered:
                    hold.count(env.network_use().transferred)
            try:
                hold.end(0.0 if box is None else box.live(self.clock()))
            except Exception as error:
                logger.warning("A setup sandbox was not settled: %s", type(error).__name__)
            self._cents += hold.take_cents()

    def _follow(self, box: _LiveBox, claim: _Claim) -> ExecResult:
        """Run the script, and pay and sign the claim while it runs.

        Args:
            box: The running sandbox.
            claim: This caller's claim; its output gets the script's output.

        Returns:
            The script's result.

        Raises:
            SetupStoppedError: When nobody waits any more.
            BoxUnpaidError: When the balance ran out.
        """
        env = box.env
        # A file, because one argument of a command holds less than a quoted script of the largest size.
        sync_bridge.run(env.upload_files, {_SCRIPT_PATH: claim.environment.setup_script})
        who = sync_bridge.run(partial(env.exec, 'id -u; id -g; printf "%s\\n" "$HOME"', timeout_sec=_SHORT_SECONDS))
        script = partial(
            env.exec,
            _as_root(who.stdout.split("\n")),
            timeout_sec=min(SETUP_TIMEOUT_SECONDS, self.lifetime - _SHUTDOWN_MARGIN_SECONDS),
            sudo=True,
        )
        result = self._wait_for(sync_bridge.submit(script), claim, box=box)
        self._read_output(env, claim.output, last=True)
        return result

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

    def _row(self, session: Session, claim: _Claim) -> ChatEnvironmentModel | None:
        """Lock the row while this caller still holds the claim.

        Args:
            session: An open session.
            claim: This caller's claim.

        Returns:
            The row, or None when it is gone or another caller took the claim.
        """
        row = session.scalars(
            select(ChatEnvironmentModel)
            .where(ChatEnvironmentModel.id == claim.environment.id, ChatEnvironmentModel.username == self.username)
            .with_for_update()
        ).one_or_none()
        return row if row is not None and (row.setup or {}).get("token") == claim.token else None

    def _sign(self, claim: _Claim) -> None:
        """Show that the setup still runs, with its output so far.

        Args:
            claim: This caller's claim.
        """
        with Session(self.engine) as session:
            if (row := self._row(session, claim)) is not None:
                row.setup = {**(row.setup or {}), "output": claim.output.tail, "at": self.now().isoformat()}
                session.commit()

    def _finish(self, claim: _Claim, *, state: str, reason: str, key: str) -> dict[str, Any]:
        """Record a setup that made no copy.

        Args:
            claim: This caller's claim.
            state: ``failed`` or ``stopped``.
            reason: Why, for the user.
            key: The key of the inputs that failed.

        Returns:
            The stored state.
        """
        setup = {
            "state": state,
            "reason": reason,
            "output": claim.output.tail,
            "key": key,
            "at": self.now().isoformat(),
        }
        try:
            with Session(self.engine) as session:
                if (row := self._row(session, claim)) is not None:
                    row.setup = setup
                    session.commit()
        except Exception as error:
            # The claim ends by itself when nobody signs it.
            logger.warning("The end of a chat setup was not recorded: %s", type(error).__name__)
        return setup

    def _store(self, image: BoxImage, claim: _Claim, copy: dict[str, Any]) -> dict[str, Any] | None:
        """Put the copy on the row when it still stands for the environment.

        Args:
            image: The machine image that the script ran on.
            claim: This caller's claim, with the environment as the script saw it.
            copy: The new copy.

        Returns:
            The copy that this one replaced, None for none, or ``copy`` itself when it was not stored.
        """
        with Session(self.engine) as session:
            row = self._row(session, claim)
            if row is None:
                return copy
            current, environment = loaded_environment(row), claim.environment
            same_image = (current.image, current.dockerfile) == (environment.image, environment.dockerfile)
            if not same_image or current.copy_key(image.reference) != copy["key"]:
                row.setup = None
                session.commit()
                return copy
            old, row.saved_copy = row.saved_copy, copy
            row.setup = {"state": "done", "output": claim.output.tail, "at": self.now().isoformat()}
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

    A pass has a time limit, so the copies that no pass ended come first, and the others come in a random order.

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
    random.shuffle(old)
    old.sort(key=lambda row: "ended" in row[2])
    dropped = 0
    stop = time.monotonic() + CLEANUP_SECONDS
    for row_id, owner, copy in old:
        if time.monotonic() >= stop:
            break
        dropped += _drop_named(engine, PaidSnapshots(engine, owner, keeper), row_id, copy, now)
    return dropped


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
