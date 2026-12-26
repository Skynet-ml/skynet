"""Prove that every long step of a paid setup keeps its claim and its hold, and leaves nothing behind (SKY-1406)."""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from core.sandbox.environment import ExecResult
from core.sandbox.providers.vercel import VercelEnvironment
from core.service_gateway.agents import attachment_sandbox, chat_environment_setup
from core.service_gateway.agents.chat_box_hold import BoxHold, BoxUnpaidError, settle_lost_holds
from core.service_gateway.agents.chat_environment_setup import Prepared
from core.service_gateway.agents.chat_storage_hold import PaidSnapshots
from core.service_gateway.agents.chat_workspace import IDLE_CLOSE_SECONDS, VercelSnapshots, WorkspaceError
from core.service_gateway.tests.chat_repo_rig import RepoChat
from core.service_gateway.tests.chat_shell_box import box_cents, fund, open_holds, wait_for_deletes, wallet_charges
from core.service_gateway.tests.test_chat_environment_setup import Rig, run
from core.storage.models import ChatWorkspaceModel, ExecutionOperationModel

# Each long step of a setup, and whether the box costs money during it.
STEPS = {"build": False, "copy": False, "start": False, "script": True, "save": True, "stop": True}
GB = 1_000_000_000


class LongStep:
    """Run other work inside one step of the first setup only."""

    def __init__(self, rig: Rig, step: str, monkeypatch: pytest.MonkeyPatch) -> None:
        """Hook the step.

        Args:
            rig: The environment.
            step: A key of ``STEPS``.
            monkeypatch: Replaces the provider's calls.
        """
        self.inside: Callable[[], None] | None = None
        self.holds: list[BoxHold] = []
        self.rig = rig
        if step == "stop":
            # Only a failed script leaves the stop to the setup; a save stops the box itself.
            rig.edit(setup_script="exit 3")
        if step == "build":
            resolve = chat_environment_setup.ChatBoxImages.resolve
            monkeypatch.setattr(
                chat_environment_setup.ChatBoxImages, "resolve", lambda *args: (self.pass_by(), resolve(*args))[1]
            )
        if step == "save":
            take = rig.snapshots.take
            monkeypatch.setattr(rig.snapshots, "take", lambda *args: (self.pass_by(), take(*args))[1])
        open_box = rig.open_box

        def hooked(name: str, snapshot_id: str | None = None, **options: Any) -> Any:
            """Make a box whose step runs the work."""
            box = open_box(name, snapshot_id, **options)
            command, stop = box.exec, box.stop

            async def execute(text: str, *, sudo: bool = False, **rest: Any) -> ExecResult:
                """Run the work inside the script."""
                if sudo:
                    await asyncio.to_thread(self.pass_by)
                return await command(text, sudo=sudo, **rest)

            async def end() -> None:
                """Run the work inside the stop."""
                await asyncio.to_thread(self.pass_by)
                await stop()

            hooks: dict[str, tuple[str, Any]] = {
                "copy": ("on_prepare", self.pass_by),
                "start": ("on_start", self.pass_by),
            }
            hooks |= {"script": ("exec", execute), "stop": ("stop", end)}
            if step in hooks:
                setattr(box, *hooks[step])
            return box

        monkeypatch.setattr(rig, "open_box", hooked)

    def pass_by(self) -> None:
        """Run the work once."""
        inside, self.inside = self.inside, None
        if inside is not None:
            inside()

    def hold(self, lifetime: float) -> BoxHold:
        """Make a hold that the test can read.

        Args:
            lifetime: The box's longest life.

        Returns:
            The hold.
        """
        self.holds.append(BoxHold(self.rig.engine, "alice", 8, lifetime))
        return self.holds[-1]


def _minutes_pass(rig: Rig, seconds: int = 600) -> bool:
    """Let time pass in small parts, and wait each time for the claim's sign of life.

    Args:
        rig: The environment.
        seconds: The time.

    Returns:
        Whether each part got its sign.
    """
    for _ in range(seconds // 100):
        rig.today += timedelta(seconds=100)
        rig.seconds += 100
        until = time.monotonic() + 5
        while (rig.row().setup or {}).get("at") != rig.today.isoformat():
            if time.monotonic() > until:
                return False
            time.sleep(0.01)
    # The hold is covered just before the sign, and the last cover can still be on its way.
    time.sleep(0.05)
    return True


def _in_thread(work: Callable[[], Any]) -> tuple[threading.Thread, list[Any]]:
    """Run work beside the test.

    Args:
        work: The work.

    Returns:
        The thread, and the list that gets the result or the error.
    """
    got: list[Any] = []

    def keep() -> None:
        """Keep what the work gave."""
        try:
            got.append(work())
        except Exception as error:
            got.append(error)

    thread = threading.Thread(target=keep, daemon=True)
    thread.start()
    return thread, got


@pytest.mark.parametrize("fails", [False, True])
@pytest.mark.parametrize("step", STEPS)
def test_a_long_step_keeps_its_claim_and_its_hold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, step: str, fails: bool
) -> None:
    """Ten minutes in any step: no second chat runs the setup, and the user pays the real time once."""
    rig = Rig(tmp_path)
    long = LongStep(rig, step, monkeypatch)
    seen: list[Any] = []
    others: list[tuple[threading.Thread, list[Any]]] = []

    def inside() -> None:
        """Let another chat ask, let ten minutes pass, and look at the hold."""
        if not fails:
            others.append(_in_thread(rig.setup().prepare))
        seen.append(_minutes_pass(rig))
        seen.append(not STEPS[step] or long.holds[0].covered >= 600)
        seen.append(len(rig.boxes) <= 1)
        if fails:
            raise ConnectionError("provider down")

    long.inside = inside
    thread, got = _in_thread(partial(rig.setup(hold=long.hold).prepare, again=True))
    thread.join(60)
    for other, _ in others:
        other.join(60)
    wait_for_deletes()

    assert seen == [True, True, True]
    assert len(got) == 1
    assert isinstance(got[0], Prepared) is (not fails and step != "stop")
    assert len(rig.boxes) == (0 if fails and step == "build" else 1)
    assert sum(wallet_charges(rig.engine)) == (box_cents(600, vcpus=8) if STEPS[step] else 0)
    assert open_holds(rig.engine) == 0
    assert (rig.row().setup or {}).get("state") != "running"
    if not fails and step != "stop":
        assert others[0][1][0].snapshot_id == got[0].snapshot_id


def test_a_refused_hold_is_not_asked_again_while_a_setup_is_saved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The balance ends during a long save: the wallet refuses once, and the setup keeps its copy."""
    rig = Rig(tmp_path)
    long = LongStep(rig, "save", monkeypatch)
    cover = BoxHold.cover
    refused: list[float] = []

    def watched(hold: BoxHold, live: float) -> None:
        """Count the refusals."""
        try:
            cover(hold, live)
        except BoxUnpaidError:
            refused.append(live)
            raise

    monkeypatch.setattr(BoxHold, "cover", watched)
    signed: list[bool] = []

    def inside() -> None:
        """Take the balance away, and let ten minutes pass."""
        fund(rig.engine, 0)
        signed.append(_minutes_pass(rig))

    long.inside = inside
    prepared = rig.setup(hold=long.hold).prepare(again=True)
    wait_for_deletes()

    assert signed == [True]
    assert len(refused) == 1
    assert isinstance(prepared, Prepared)
    assert prepared.snapshot_id
    assert open_holds(rig.engine) == 0


@pytest.mark.parametrize("step", STEPS)
def test_a_process_that_stops_in_a_step_leaves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    """Another chat takes the setup over, the sweep ends the hold, and a late return changes no result."""
    rig = Rig(tmp_path)
    long = LongStep(rig, step, monkeypatch)
    reached, returned = threading.Event(), threading.Event()

    def stand_still() -> None:
        """Stay in the step until the test lets the process go on."""
        reached.set()
        returned.wait(60)

    long.inside = stand_still
    # The clock of the stopped process does not move, so it signs nothing and pays nothing.
    frozen = rig.setup(clock=lambda: 0.0)
    thread, got = _in_thread(partial(frozen.prepare, again=True))
    assert reached.wait(30)

    rig.today += timedelta(minutes=4)
    if step == "stop":
        rig.edit(setup_script="echo second > tool.txt")
    second = rig.setup().prepare()
    assert second.ran
    settle_lost_holds(rig.engine, datetime.now(UTC) + timedelta(days=2))
    assert open_holds(rig.engine) == 0

    returned.set()
    thread.join(60)
    wait_for_deletes()

    assert len(got) == 1
    assert (rig.row().saved_copy or {})["id"] == second.snapshot_id
    assert rig.row().setup == {**(rig.row().setup or {}), "state": "done"}
    events = rig.snapshots.events
    assert events.count("take") - sum(event.startswith("drop") for event in events) == 1
    assert open_holds(rig.engine) == 0


def test_a_test_run_shows_before_its_image_is_ready(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The user sees the running test during the image build, and its failure after it."""
    rig = Rig(tmp_path)
    states: list[Any] = []

    def refuse(*_: Any) -> None:
        """Look at the row, and fail like a build."""
        states.append((rig.row().setup or {}).get("state"))
        raise WorkspaceError("The image was not built: no such base.")

    monkeypatch.setattr(chat_environment_setup.ChatBoxImages, "resolve", refuse)
    with pytest.raises(WorkspaceError):
        rig.setup().prepare(again=True, on_run=lambda: states.append("told"))

    stored = rig.row().setup or {}
    assert states == ["told", "running"]
    assert (stored["state"], stored["reason"]) == ("stopped", "The image was not built: no such base.")


@pytest.mark.parametrize("fails", [False, True])
def test_the_hold_of_a_chat_box_grows_while_its_files_are_saved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fails: bool
) -> None:
    """The provider needs ten minutes for the image of an idle chat's box, and the user pays them."""
    monkeypatch.setattr(attachment_sandbox, "_SAVE_LOOK_SECONDS", 0.01)
    chat = RepoChat(tmp_path, monkeypatch)
    holds: list[BoxHold] = []
    make = chat.runner._make_hold
    assert make is not None

    def keep(lifetime: float) -> BoxHold:
        """Keep the hold for the test."""
        holds.append(make(lifetime))
        return holds[-1]

    monkeypatch.setattr(chat.runner, "_make_hold", keep)
    chat.run("echo x > repo/n.txt")
    take = chat.snapshots.take
    during: list[tuple[int, bool]] = []

    def slow(*args: Any) -> dict[str, Any]:
        """Let ten minutes pass in parts."""
        for _ in range(6):
            chat.now += 100
            until = time.monotonic() + 5
            while holds[0].due(chat.now - 1000) and time.monotonic() < until:
                time.sleep(0.01)
        during.append((open_holds(chat.engine), holds[0].covered >= IDLE_CLOSE_SECONDS + 600))
        if fails:
            raise ConnectionError("provider down")
        return take(*args)

    monkeypatch.setattr(chat.snapshots, "take", slow)
    chat.advance(IDLE_CLOSE_SECONDS)

    assert during == [(1, True)]
    assert sum(chat.charges) == box_cents(IDLE_CLOSE_SECONDS + 600)
    assert open_holds(chat.engine) == 0


class Provider:
    """The images that boxes left at the provider."""

    def __init__(self, **images: str) -> None:
        """Keep the images.

        Args:
            **images: The image of each box's name.
        """
        self.images = dict(images)
        self.down = False

    def find(self, builder: str) -> dict[str, Any] | None:
        """Find an image.

        Args:
            builder: The box's name.

        Returns:
            The image, or None.

        Raises:
            ConnectionError: While the provider is down.
        """
        if self.down:
            raise ConnectionError("provider down")
        return {"id": self.images[builder], "builder": builder} if builder in self.images else None

    def drop(self, snapshot: Mapping[str, Any]) -> bool:
        """Delete an image.

        Args:
            snapshot: The image.

        Returns:
            True.
        """
        self.images.pop(str(snapshot["builder"]))
        return True


@pytest.mark.parametrize("owner", ["none", "environment", "chat", "storage"])
def test_the_sweep_deletes_an_image_that_a_stopped_process_did_not_record(tmp_path: Path, owner: str) -> None:
    """The process stopped after the save and before the storage hold; only an image with no owner goes."""
    rig = Rig(tmp_path)
    BoxHold(rig.engine, "alice", 8, 3600).open(builder="box-a")
    provider = Provider(**{"box-a": "snap-a", "box-b": "snap-b"})
    if owner == "environment":
        rig.edit(saved_copy={"id": "snap-a"})
    if owner == "chat":
        with Session(rig.engine) as session:
            session.add(
                ChatWorkspaceModel(
                    id="copy-1",
                    conversation_id="chat-1",
                    repository="",
                    ref="",
                    commit="",
                    snapshot={"id": "snap-a"},
                )
            )
            session.commit()
    if owner == "storage":
        PaidSnapshots(rig.engine, "alice", rig.snapshots)._hold({"id": "snap-a", "builder": "box-a"}, 200 * GB)

    settle_lost_holds(rig.engine, datetime.now(UTC) + timedelta(minutes=20), provider)

    assert set(provider.images) == ({"box-b"} if owner == "none" else {"box-a", "box-b"})
    assert open_holds(rig.engine) == (1 if owner == "storage" else 0)


def test_the_sweep_asks_again_while_the_provider_is_down(tmp_path: Path) -> None:
    """The hold is the only record of the image, so it waits, but not longer than a day."""
    rig = Rig(tmp_path)
    provider = Provider(**{"box-a": "snap-a"})
    provider.down = True
    for minutes, provider_down, left in ((20, True, 1), (40, False, 0)):
        if minutes == 20:
            BoxHold(rig.engine, "alice", 8, 3600).open(builder="box-a")
        provider.down = provider_down
        settle_lost_holds(rig.engine, datetime.now(UTC) + timedelta(minutes=minutes), provider)
        assert open_holds(rig.engine) == left
    assert provider.images == {}

    BoxHold(rig.engine, "alice", 8, 3600).open(builder="box-a")
    provider.down = True
    settle_lost_holds(rig.engine, datetime.now(UTC) + timedelta(hours=25), provider)
    assert open_holds(rig.engine) == 0


@pytest.mark.parametrize("place", ["chat", "setup"])
def test_a_hold_names_its_box(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, place: str) -> None:
    """The sweep can find the image of a chat's box and of a setup's box."""
    rig = Rig(tmp_path, script="" if place == "chat" else "true")
    open_box = rig.open_box

    def named(name: str, snapshot_id: str | None = None, **options: Any) -> Any:
        """Make a box with a provider name."""
        box = open_box(name, snapshot_id, **options)
        box.name = f"box-of-{place}"
        return box

    monkeypatch.setattr(rig, "open_box", named)
    if place == "chat":
        runner = rig.runner()
        run(runner, "true")
        runner.close()
    else:
        rig.setup().prepare()
    with Session(rig.engine) as session:
        prices = session.scalars(select(ExecutionOperationModel.price_snapshot)).all()
    assert [price["builder"] for price in prices] == [f"box-of-{place}"]


@pytest.mark.parametrize(
    ("made", "stop_fails", "done"),
    [
        (True, False, ["stopped", "stop", "drop snap-a"]),
        (True, True, ["stopped", "stop", "drop snap-a"]),
        (False, False, []),
    ],
)
def test_a_save_that_lost_its_answer_leaves_no_image(
    monkeypatch: pytest.MonkeyPatch, made: bool, stop_fails: bool, done: list[str]
) -> None:
    """An image without its answer goes after the last transfer count is read; without an image the caller stops."""
    steps: list[str] = []

    async def lose(**_: Any) -> None:
        """Lose the answer."""
        raise TimeoutError

    async def find(builder: str) -> Any:
        """Find the image that the provider made."""
        return SimpleNamespace(snapshot_id="snap-a", builder_name=builder, size_bytes=1) if made else None

    async def stop() -> None:
        """Read the last count of the box."""
        steps.append("stop")
        if stop_fails:
            raise ConnectionError("no answer")

    env = VercelEnvironment.__new__(VercelEnvironment)
    monkeypatch.setattr(env, "name", "box-a", raising=False)
    monkeypatch.setattr(env, "snapshot", lose, raising=False)
    monkeypatch.setattr(env, "stop", stop, raising=False)
    monkeypatch.setattr(VercelEnvironment, "find_snapshot", find)
    monkeypatch.setattr(VercelSnapshots, "drop", lambda _self, snapshot: steps.append(f"drop {snapshot['id']}"))
    with pytest.raises(TimeoutError):
        VercelSnapshots().take(env, lambda: steps.append("stopped"))
    assert steps == done
