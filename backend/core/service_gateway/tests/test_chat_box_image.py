"""Prove which machine image a chat's sandbox starts from, who may use it and who pays it (SKY-1406)."""

from __future__ import annotations

import asyncio
import io
import tarfile
import threading
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any, cast

import pytest
from sqlalchemy import Engine, delete, select, update
from sqlalchemy.orm import Session

from core.api.account_data_service import AccountImageActiveError, delete_account
from core.billing.budgets import CHAT_IMAGE_KEY_PREFIX, BudgetInsufficientError, BudgetService
from core.sandbox.errors import SandboxTransientError
from core.sandbox.image_build import BuildResult, ImageBuildCancelledError, ImageBuildError
from core.sandbox.image_registry import RegistryCredentials, image_owner
from core.sandbox.providers.vercel import ImageCopyError
from core.service_gateway.agents.chat_box_environment import ChatBoxEnvironment
from core.service_gateway.agents.chat_box_hold import BoxHold, BoxHoldError, BoxUnpaidError, settle_lost_holds
from core.service_gateway.agents.chat_box_image import FAILURE_KEPT_SECONDS, BoxImage, ChatBoxImages, image_start_errors
from core.service_gateway.agents.chat_environment import ChatEnvironment, loaded_environment, new_default
from core.service_gateway.agents.chat_environment_setup import EnvironmentSetup
from core.service_gateway.agents.chat_storage_hold import PaidSnapshots
from core.service_gateway.agents.chat_workspace import WorkspaceError
from core.service_gateway.optimization.blackbox.sandbox_contract import UserImage
from core.service_gateway.tests.chat_repo_rig import RepoChat
from core.service_gateway.tests.chat_shell_box import chat_database, fund, open_holds, wallet_charges
from core.storage.models import (
    ExecutionBudgetModel,
    ExecutionOperationModel,
    ImageBuildModel,
    UserModel,
    WalletLedgerModel,
)

DOCKERFILE = "FROM python:3.12-slim\nRUN pip install rich\n"
REPOSITORY_FILES = {
    "ascent.toml": 'version = 1\n[run]\nentry = ["pytest", "-q"]\ndockerfile = "box/Dockerfile"\n',
    "box/Dockerfile": DOCKERFILE,
}
DIGEST = "sha256:" + "b" * 64


class Registry:
    """One image repository for each user."""

    def repository_uri(self, owner: str) -> str:
        """Return the repository of an owner.

        Args:
            owner: The owner's registry name.

        Returns:
            Its address.
        """
        return f"registry.example/{owner}"

    def pull_credentials(self, owner: str) -> RegistryCredentials:
        """Return access to one repository.

        Args:
            owner: The owner's registry name.

        Returns:
            Fake credentials that name the owner.
        """
        return RegistryCredentials(server="registry.example", username="AWS", password=f"pull-{owner}")

    def check_digest(self, owner: str, digest: str) -> None:
        """Hold every digest.

        Args:
            owner: The owner's registry name.
            digest: The digest.
        """


class Builder:
    """Build with no Docker, and keep what the builder read."""

    kind = "codebuild"

    def __init__(self) -> None:
        """Start with no builds."""
        self.texts: list[str] = []
        self.files: list[set[str]] = []
        self.fail = False
        self.wait: threading.Event | None = None

    def build(self, request: Any, *, cancelled: Any = None, on_start: Any = None) -> BuildResult:
        """Return an image in the owner's repository.

        Args:
            request: The build request.
            cancelled: Tells whether nobody waits.
            on_start: Not used.

        Returns:
            The image.

        Raises:
            ImageBuildError: When the test wants a failure.
            ImageBuildCancelledError: When nobody waits.
        """
        self.texts.append((request.context_dir / request.dockerfile).read_text())
        self.files.append({path.name for path in request.context_dir.rglob("*") if path.is_file()})
        if self.wait is not None:
            self.wait.wait(5)
        if cancelled is not None and cancelled():
            raise ImageBuildCancelledError("stopped")
        if self.fail:
            raise ImageBuildError("The build failed.", log="step 2 broke\n", log_tail="step 2 broke")
        return BuildResult(
            image=f"registry.example/{request.owner}@{DIGEST}",
            digest=DIGEST,
            size_bytes=10,
            input_hash="unused",
            log="built\n",
            log_tail="built",
        )


async def copy_image(source: str, _credentials: Any) -> str:
    """Copy nothing.

    Args:
        source: The image.

    Returns:
        A name for the copy.
    """
    return f"copy-of-{source}"


def packed(files: dict[str, str]) -> bytes:
    """Pack a repository as GitHub's checkout is packed.

    Args:
        files: The text of each path.

    Returns:
        The archive.
    """
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for path, text in files.items():
            info = tarfile.TarInfo(path)
            info.size = len(text.encode())
            tar.addfile(info, io.BytesIO(text.encode()))
    return buffer.getvalue()


class Rig:
    """A wallet, a builder and the images of its users."""

    def __init__(self, tmp_path: Path, *, cents: int = 10_000) -> None:
        """Fund alice.

        Args:
            tmp_path: The test's folder.
            cents: The balance.
        """
        self.engine = chat_database(tmp_path)
        fund(self.engine, cents)
        self.builder = Builder()
        self.seconds = 1000.0
        self.stopped = threading.Event()

    def images(self, username: str = "alice", **changes: Any) -> ChatBoxImages:
        """Open the images of a user as a new backend process does.

        Args:
            username: The user.
            **changes: Replaced services.

        Returns:
            The images.
        """
        services: dict[str, Any] = {
            "builder": lambda: self.builder,
            "registry": Registry,
            "copier": lambda: copy_image,
            "clock": lambda: self.seconds,
        }
        return ChatBoxImages(self.engine, username, "default", **{**services, **changes})

    def ledger(self) -> list[str]:
        """List the texts of the user's charges.

        Returns:
            The descriptions.
        """
        with Session(self.engine) as session:
            return list(session.scalars(select(WalletLedgerModel.description).where(WalletLedgerModel.delta_cents < 0)))


def environment(**changes: Any) -> ChatEnvironment:
    """Make an environment of alice.

    Args:
        **changes: The columns.

    Returns:
        The environment.
    """
    row = new_default("alice")
    for name, value in changes.items():
        setattr(row, name, value)
    return loaded_environment(row)


def test_the_environment_wins_over_the_repository_and_the_default_is_last(tmp_path: Path) -> None:
    """The order is the environment, then ascent.toml, then Skynet's own machine."""
    rig = Rig(tmp_path)
    images = rig.images()
    own = f"registry.example/{image_owner('alice')}@{DIGEST}"
    archive = packed(REPOSITORY_FILES)

    assert images.resolve(environment(image=own), archive, rig.stopped).reference == own
    assert rig.builder.texts == []
    images.resolve(environment(dockerfile="FROM scratch\n"), archive, rig.stopped)
    assert (rig.builder.texts, rig.builder.files) == (["FROM scratch\n"], [{"Dockerfile"}])
    built = images.resolve(environment(), archive, rig.stopped)
    assert rig.builder.texts[1] == DOCKERFILE
    assert (built.reference, built.note) == (own, "")
    for other in (
        None,
        packed({"a.txt": "a"}),
        packed({"ascent.toml": 'version = 1\n[run]\nentry = ["pytest", "-q"]\n'}),
    ):
        image = images.resolve(environment(), other, rig.stopped)
        assert (image.reference, image.user, image.note) == ("default", None, "")
        assert images.options(image) == {}


def test_one_build_serves_every_chat_and_the_user_pays_it_once(tmp_path: Path) -> None:
    """The second chat reuses the build of the same inputs, and new inputs build again."""
    rig = Rig(tmp_path)
    first = rig.images()
    archive = packed(REPOSITORY_FILES)

    first.resolve(environment(), archive, rig.stopped)
    charged = sum(wallet_charges(rig.engine))
    assert charged > 0
    assert first.take_cents() == charged
    assert first.take_cents() == 0
    second = rig.images()
    second.resolve(environment(), archive, rig.stopped)
    assert (len(rig.builder.texts), second.take_cents(), sum(wallet_charges(rig.engine))) == (1, 0, charged)

    changed = packed({**REPOSITORY_FILES, "box/Dockerfile": DOCKERFILE + "RUN true\n"})
    second.resolve(environment(), changed, rig.stopped)
    assert len(rig.builder.texts) == 2
    assert set(rig.ledger()) == {"Agent chat sandbox image"}
    assert open_holds(rig.engine) == 0


def delete_alice(engine: Engine) -> None:
    """Delete alice's account as its route does.

    Args:
        engine: The database.
    """
    with Session(engine) as session:
        delete_account(session, "alice", registry_for=lambda: None)
        session.commit()


def test_an_account_is_not_deleted_while_its_image_is_built_or_saved(tmp_path: Path) -> None:
    """The image would outlive the account, so the deletion waits until its record is stored."""
    rig = Rig(tmp_path)
    refused: list[str] = []
    images = rig.images()
    build, save = rig.builder.build, images._store.save_image_build

    def try_to_delete(place: str) -> None:
        """Ask for the deletion in the middle of the work.

        Args:
            place: Where the work is.
        """
        with pytest.raises(AccountImageActiveError):
            delete_alice(rig.engine)
        refused.append(place)

    def building(*args: Any, **options: Any) -> BuildResult:
        """Delete while the builder runs.

        Args:
            *args: The request.
            **options: The builder's options.

        Returns:
            The image.
        """
        try_to_delete("build")
        return build(*args, **options)

    def saving(*args: Any, **options: Any) -> str:
        """Delete after the build is paid and before its record exists.

        Args:
            *args: The record.
            **options: The record's other fields.

        Returns:
            The id of the record.
        """
        try_to_delete("save")
        return save(*args, **options)

    rig.builder.build = building  # type: ignore[method-assign]
    images._store.save_image_build = saving  # type: ignore[method-assign]
    images.resolve(environment(dockerfile=DOCKERFILE), None, rig.stopped)
    assert refused == ["build", "save"]
    delete_alice(rig.engine)
    with Session(rig.engine) as session:
        assert session.scalars(select(ImageBuildModel)).all() == []


def test_an_account_is_not_deleted_while_its_image_is_copied(tmp_path: Path) -> None:
    """The provider's registry would get the image after the deletion emptied it."""
    rig = Rig(tmp_path)
    refused: list[bool] = []

    async def copying(source: str, credentials: Any) -> str:
        """Delete while the copy runs.

        Args:
            source: The image.
            credentials: The access to it.

        Returns:
            The copy.
        """
        with pytest.raises(AccountImageActiveError):
            delete_alice(rig.engine)
        refused.append(True)
        return await copy_image(source, credentials)

    images = rig.images(copier=lambda: copying)
    options = images.options(images.resolve(environment(dockerfile=DOCKERFILE), None, rig.stopped))
    asyncio.run(options["copy_image"](options["source_image"], None))
    assert refused == [True]
    delete_alice(rig.engine)


@pytest.mark.parametrize("moment", ["before", "reserved"])
@pytest.mark.parametrize("work", ["build", "copy"])
def test_no_image_work_starts_for_a_deleted_account(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, work: str, moment: str
) -> None:
    """The last look at the account comes after the reservation, right before the provider call."""
    rig = Rig(tmp_path)
    images = rig.images()
    copied: list[str] = []

    async def copying(source: str, _credentials: Any) -> str:
        """Note the copy.

        Args:
            source: The image.
            _credentials: The access to it.

        Returns:
            The copy.
        """
        copied.append(source)
        return source

    images._copier = lambda: copying
    copy_options = images.options(BoxImage("r", UserImage(reference="r", repository="alice")))

    def remove() -> None:
        """Remove the account's row, as a deletion that committed first."""
        with Session(rig.engine) as session:
            session.execute(delete(UserModel).where(UserModel.email == "alice"))
            session.commit()

    if moment == "before":
        remove()
    else:
        mark = BudgetService.mark_dispatched

        def marked(self: BudgetService, *args: Any, **options: Any) -> Any:
            """Delete the account after the reservation.

            Args:
                self: The service.
                *args: The operation.
                **options: Its other fields.

            Returns:
                The operation.
            """
            done = mark(self, *args, **options)
            remove()
            return done

        monkeypatch.setattr(BudgetService, "mark_dispatched", marked)
    with pytest.raises(WorkspaceError, match="account"):
        if work == "build":
            images.resolve(environment(dockerfile=DOCKERFILE), None, rig.stopped)
        else:
            asyncio.run(copy_options["copy_image"]("r", None))
    assert (rig.builder.texts, copied) == ([], [])
    assert (open_holds(rig.engine), wallet_charges(rig.engine)) == (0, [])


def test_a_crashed_build_stops_the_deletion_only_for_its_longest_time(tmp_path: Path) -> None:
    """Nobody clears the record of a process that died, so its age ends it."""
    rig = Rig(tmp_path)
    service = BudgetService(engine=rig.engine)
    service.create("alice", 1, idempotency_key=f"{CHAT_IMAGE_KEY_PREFIX}dead", uncapped=True)
    with pytest.raises(AccountImageActiveError):
        delete_alice(rig.engine)
    with Session(rig.engine) as session:
        old = datetime.now(UTC) - timedelta(hours=2, minutes=1)
        session.execute(update(ExecutionBudgetModel).values(created_at=old))
        session.commit()
    delete_alice(rig.engine)


def test_two_chats_that_open_together_build_once(tmp_path: Path) -> None:
    """The second chat waits for the build of the first."""
    rig = Rig(tmp_path)
    rig.builder.wait = threading.Event()
    archive = packed(REPOSITORY_FILES)
    found: list[str] = []

    def resolve() -> None:
        """Resolve as one chat."""
        found.append(rig.images().resolve(environment(), archive, rig.stopped).reference)

    chats = [threading.Thread(target=resolve) for _ in range(2)]
    for chat in chats:
        chat.start()
    rig.builder.wait.set()
    for chat in chats:
        chat.join(20)
    assert (len(rig.builder.texts), len(found), len(set(found))) == (1, 2, 1)


def test_a_wallet_with_no_funds_builds_nothing(tmp_path: Path) -> None:
    """No build starts, and no other machine hides the reason."""
    rig = Rig(tmp_path, cents=0)
    for env, archive in ((environment(), packed(REPOSITORY_FILES)), (environment(dockerfile=DOCKERFILE), None)):
        with pytest.raises(BoxUnpaidError):
            rig.images().resolve(env, archive, rig.stopped)
    assert (rig.builder.texts, wallet_charges(rig.engine), open_holds(rig.engine)) == ([], [], 0)


def test_a_failed_repository_image_gives_the_default_machine_with_the_reason(tmp_path: Path) -> None:
    """The agent can correct the file, and the failed build is not paid again for each command."""
    rig = Rig(tmp_path)
    rig.builder.fail = True
    images = rig.images()
    archive = packed(REPOSITORY_FILES)

    for _ in range(3):
        image = images.resolve(environment(), archive, rig.stopped)
        assert image.reference == "default"
        assert "step 2 broke" in image.note
    assert len(rig.builder.texts) == 1
    assert open_holds(rig.engine) == 0
    rig.seconds += FAILURE_KEPT_SECONDS
    rig.builder.fail = False
    assert images.resolve(environment(), archive, rig.stopped).note == ""

    broken = images.resolve(environment(), packed({"ascent.toml": "version = ["}), rig.stopped)
    assert (broken.reference, "ascent.toml is not valid" in broken.note) == ("default", True)


@pytest.mark.parametrize("target", ["/etc/passwd", "../../outside"])
def test_a_repository_link_that_leaves_the_build_folder_gives_the_default_machine(tmp_path: Path, target: str) -> None:
    """A chat's archive keeps its links, and one that points outside must not stop the chat or reach the server."""
    rig = Rig(tmp_path)
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for path, text in REPOSITORY_FILES.items():
            info = tarfile.TarInfo(path)
            info.size = len(text)
            tar.addfile(info, io.BytesIO(text.encode()))
        link = tarfile.TarInfo("box/link")
        link.type, link.linkname = tarfile.SYMTYPE, target
        tar.addfile(link)
    image = rig.images().resolve(environment(), buffer.getvalue(), rig.stopped)
    assert (image.reference, "link" in image.note, rig.builder.texts) == ("default", True, [])


def test_a_failed_image_of_the_environment_opens_no_sandbox(tmp_path: Path) -> None:
    """The user chose this image, so the chat says that it does not work."""
    rig = Rig(tmp_path)
    rig.builder.fail = True
    with pytest.raises(WorkspaceError, match="step 2 broke"):
        rig.images().resolve(environment(dockerfile=DOCKERFILE), None, rig.stopped)


@pytest.mark.parametrize("place", ["environment", "repository"])
@pytest.mark.parametrize("reference", ["other", "public"])
def test_nobody_starts_from_the_image_of_another_user(tmp_path: Path, place: str, reference: str) -> None:
    """Only an image in the owner's repository starts a sandbox, from both places."""
    rig = Rig(tmp_path)
    image = {"other": f"registry.example/{image_owner('bob')}", "public": "docker.io/library/python"}[reference]
    image = f"{image}@{DIGEST}"
    if place == "environment":
        with pytest.raises(WorkspaceError):
            rig.images().resolve(environment(image=image), None, rig.stopped)
        return
    archive = packed({"ascent.toml": f'version = 1\n[run]\nentry = ["pytest", "-q"]\nimage = "{image}"\n'})
    found = rig.images().resolve(environment(), archive, rig.stopped)
    assert (found.reference, found.user) == ("default", None)


def test_the_build_of_one_user_is_not_the_build_of_another(tmp_path: Path) -> None:
    """The same Dockerfile builds again for bob, who pays it and gets access only to bob's repository."""
    rig = Rig(tmp_path)
    fund(rig.engine, 10_000, "bob")
    archive = packed(REPOSITORY_FILES)
    rig.images().resolve(environment(), archive, rig.stopped)
    images = rig.images("bob")
    image = images.resolve(environment(), archive, rig.stopped)

    assert len(rig.builder.texts) == 2
    assert len(wallet_charges(rig.engine, "bob")) == 1
    options = images.options(image)
    assert options["user_image_repository"] == f"registry.example/{image_owner('bob')}"
    assert options["pull_credentials"] == ("AWS", f"pull-{image_owner('bob')}")
    assert options["source_image"] == image.reference


def test_a_chat_that_closed_stops_its_build(tmp_path: Path) -> None:
    """The build stops and leaves no hold."""
    rig = Rig(tmp_path)
    rig.stopped.set()
    with pytest.raises(WorkspaceError, match="closed"):
        rig.images().resolve(environment(), packed(REPOSITORY_FILES), rig.stopped)
    assert open_holds(rig.engine) == 0


def test_a_server_that_cannot_build_or_copy_says_so(tmp_path: Path) -> None:
    """A missing builder gives the default machine to a repository, and a missing copier opens nothing."""
    rig = Rig(tmp_path)
    archive = packed(REPOSITORY_FILES)
    assert (
        "cannot build a Dockerfile"
        in rig.images(builder=lambda: None).resolve(environment(), archive, rig.stopped).note
    )
    images = rig.images(copier=lambda: None)
    with pytest.raises(WorkspaceError, match="cannot start a sandbox"):
        images.options(images.resolve(environment(), archive, rig.stopped))


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (BudgetInsufficientError("no funds"), BoxUnpaidError),
        (ImageCopyError("The copy failed."), WorkspaceError),
    ],
)
def test_a_failed_copy_at_the_start_reads_as_a_reason(error: Exception, expected: type[Exception]) -> None:
    """The agent reads the reason, and a wallet failure keeps its own type."""
    with pytest.raises(expected) as caught, image_start_errors():
        raise error
    assert isinstance(caught.value, BoxHoldError) == (expected is BoxUnpaidError)


def test_a_lost_build_frees_the_funds_only_after_its_longest_time(tmp_path: Path) -> None:
    """A build that still runs keeps its hold; one of a dead process ends after two hours."""
    rig = Rig(tmp_path)
    service = BudgetService(engine=rig.engine)
    now = datetime.now(UTC)
    budget = service.create("alice", 100, idempotency_key=f"{CHAT_IMAGE_KEY_PREFIX}lost", uncapped=True)
    service.reserve(
        budget.id,
        "alice",
        operation_key="build",
        generation=budget.generation,
        phase="setup",
        cost_kind="sandbox",
        request_fingerprint="build",
        price_snapshot={"version": "test"},
        max_cents=50,
    )
    for age, ended in ((timedelta(minutes=70), 0), (timedelta(hours=3), 1)):
        with Session(rig.engine) as session:
            session.execute(update(ExecutionOperationModel).values(updated_at=now - age))
            session.commit()
        assert settle_lost_holds(rig.engine, now) == ended
    assert open_holds(rig.engine) == 0


def repository_chat(chat: RepoChat, rig_images: ChatBoxImages) -> None:
    """Give a chat with a repository an environment.

    Args:
        chat: The chat.
        rig_images: The images of its user.
    """
    setup = EnvironmentSetup(
        engine=chat.engine,
        username="alice",
        load=environment,
        factory=cast(Any, None),
        images=rig_images,
        snapshots=PaidSnapshots(chat.engine, "alice", chat.snapshots),
        hold=partial(BoxHold, chat.engine, "alice", 2),
        lifetime=3600,
    )
    chat.runner = chat.open_runner(environment=ChatBoxEnvironment(setup))


def test_a_chat_starts_from_the_image_of_its_repository_and_shows_its_cost(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The build reads the chat's commit, and its cost is part of the cost of the chat's turn."""
    chat = RepoChat(tmp_path, monkeypatch, extra={path: text.encode() for path, text in REPOSITORY_FILES.items()})
    builder = Builder()
    images = ChatBoxImages(
        chat.engine,
        "alice",
        "default",
        builder=lambda: builder,
        registry=lambda: cast(Any, Registry()),
        copier=lambda: copy_image,
    )
    repository_chat(chat, images)
    chat.select("dev")

    answer = chat.run("true")

    assert "does not use the image" not in answer
    options = chat.box_options[-1]["image_options"]
    assert options["source_image"] == f"registry.example/{image_owner('alice')}@{DIGEST}"
    assert builder.texts == [DOCKERFILE]
    assert chat.runner.take_charge_cents() >= sum(wallet_charges(chat.engine)) > 0
    with Session(chat.engine) as session:
        assert [row.username for row in session.scalars(select(ImageBuildModel))] == ["alice"]


def test_an_image_that_starts_no_box_is_replaced_at_the_next_command(tmp_path: Path) -> None:
    """The start failure of a repository's image turns into a note, but a wallet failure and an outage do not."""
    rig = Rig(tmp_path)
    images = rig.images()
    archive = packed(REPOSITORY_FILES)
    image = images.resolve(environment(), archive, rig.stopped)
    images.start_failed(image, BoxUnpaidError("no funds"))
    images.start_failed(image, SandboxTransientError("busy"))
    assert images.resolve(environment(), archive, rig.stopped).user is not None
    images.start_failed(image, WorkspaceError("The copy failed."))
    replaced = images.resolve(environment(), archive, rig.stopped)
    assert (replaced.user, "The copy failed." in replaced.note) == (None, True)
