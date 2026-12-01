"""Tests for the app artifact runtime (SKY-1055).

An app is a static bundle: a build runs in a box, and its output serves as
files with no server. A fake box stands in for the sandbox and answers each
command from a script, and the background work runs in the calling thread. The artifacts and the
budgets are real rows on in-memory SQLite, so the budget states are the real
ones. No test opens a network connection or starts a container.
"""

from __future__ import annotations

import base64
import json
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from ....billing.artifact_budget import BudgetNeededError, BudgetState, CapReachedError, set_cap
from ....billing.budgets import AccountFundsError, BudgetService
from ....config import settings
from ....sandbox.capabilities import SandboxSpecError
from ....sandbox.image_build import BuildResult, ImageBuildError
from ....storage.artifacts import ArtifactRecord, ArtifactStore, find_runtime_job, save_runtime_job
from ....storage.models import AgentConversationModel, ArtifactJobModel, Base, BillingCustomerModel, ImageBuildModel
from ....storage.remote import RemoteDBJobStore
from ...optimization.blackbox.sandbox_contract import CommandResult, SandboxSpec, UserImage
from .. import runtime
from ..runtime import ArtifactRuntime, ManifestError, check_ticket, make_ticket, parse_app


class MemStore(RemoteDBJobStore):
    """In-memory SQLite job store (no pgvector)."""

    def __init__(self) -> None:
        """Build an in-memory SQLite engine and create the ORM tables."""
        self._engine = create_engine(
            "sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool
        )
        Base.metadata.create_all(self._engine)
        self._session_factory = sessionmaker(bind=self._engine)


def app_content(manifest: dict[str, Any], files: dict[str, str] | None = None) -> str:
    """Build the content of an app artifact.

    Args:
        manifest: The manifest.
        files: The tree; one index page when None.

    Returns:
        The JSON content.
    """
    return json.dumps({"manifest": manifest, "files": files or {"index.html": "<h1>hi</h1>"}})


BUNDLE = {"mode": "bundle", "build": "npm run build"}


class FakeBox:
    """One fake sandbox that answers commands from a script."""

    def __init__(self, answer: Callable[[FakeBox, str], CommandResult]) -> None:
        """Keep the script.

        Args:
            answer: Answers one command.
        """
        self.files: dict[str, str] = {}
        self.commands: list[str] = []
        self.closed = False
        self.answer = answer

    def write_files(self, files: dict[str, str]) -> None:
        """Keep the written files.

        Args:
            files: The files by path.
        """
        self.files.update(files)

    def run(self, command: str, **_options: Any) -> CommandResult:
        """Record and answer one command.

        Args:
            command: The command.
            **_options: The run options (unused).

        Returns:
            The scripted answer.
        """
        self.commands.append(command)
        if command.startswith("tail -c "):
            size, path = command.split()[2:4]
            return CommandResult(0, self.files.get(path, "")[-int(size) :])
        return self.answer(self, command)

    def read_file(self, path: str) -> str | None:
        """Read a written file.

        Args:
            path: The path.

        Returns:
            The text, or None.
        """
        return self.files.get(path)

    def close(self) -> None:
        """Mark the box closed."""
        self.closed = True


def default_answer(box: FakeBox, command: str) -> CommandResult:
    """Answer as a box whose build and pack work.

    Args:
        box: The box.
        command: The command.

    Returns:
        The answer.
    """
    if " pack " in command:
        page = base64.b64encode(b"<h1>built</h1>").decode()
        return CommandResult(0, json.dumps({"index.html": page, "js/app.js": base64.b64encode(b"1").decode()}))
    return CommandResult(0)


class Opener:
    """Open fake boxes and record each spec and budget."""

    def __init__(self) -> None:
        """Start with the default script and no boxes."""
        self.answer: Callable[[FakeBox, str], CommandResult] = default_answer
        self.boxes: list[FakeBox] = []
        self.specs: list[SandboxSpec] = []
        self.budgets: list[Any] = []
        self.error: Exception | None = None

    def __call__(self, spec: SandboxSpec, budget: Any) -> FakeBox:
        """Open one box.

        Args:
            spec: The box spec.
            budget: The budget runtime.

        Returns:
            The box.

        Raises:
            Exception: The error the test set.
        """
        if self.error is not None:
            raise self.error
        self.specs.append(spec)
        self.budgets.append(budget)
        box = FakeBox(self.answer)
        self.boxes.append(box)
        return box


class World:
    """A store, a funded user, an opener and a runtime."""

    def __init__(self) -> None:
        """Seed two chats and fund Alice."""
        self.store = MemStore()
        self.engine = self.store.engine
        self.artifacts = ArtifactStore(self.engine)
        self.opener = Opener()
        self.builder: Any = None
        with Session(self.engine) as session:
            session.add(AgentConversationModel(id="chat-a", username="alice", title="a"))
            session.add(
                BillingCustomerModel(
                    username="alice", stripe_customer_id="fixture", balance_cents=10_000, grant_remaining=0
                )
            )
            session.commit()
        self.runtime = ArtifactRuntime(
            self.store,
            settings,
            open_box=self.opener,
            builder=lambda: self.builder,
            spawn=lambda work: work(),
        )

    def app(
        self, manifest: dict[str, Any], files: dict[str, str] | None = None, *, budget: bool = True
    ) -> ArtifactRecord:
        """Create Alice's app artifact, with a budget unless asked.

        Args:
            manifest: The manifest.
            files: The tree.
            budget: Set a 500-cent cap.

        Returns:
            The artifact.
        """
        record = self.artifacts.create(
            "alice", conversation_id="chat-a", kind="app", title="App", content=app_content(manifest, files)
        )
        if budget:
            set_cap(BudgetService(engine=self.engine), self.artifacts, "alice", record.id, 500)
        return self.artifacts.get("alice", record.id)

    def open(self, record: ArtifactRecord) -> runtime.RuntimeState:
        """Open the latest version.

        Args:
            record: The artifact.

        Returns:
            The state.
        """
        return self.runtime.open(record, record.latest_version, record.content)

    def age(self, job_id: str) -> None:
        """Move a runtime row past the stale cutoff, as a row a stopped process left.

        Args:
            job_id: The row.
        """
        with Session(self.engine) as session:
            row = session.get(ArtifactJobModel, job_id)
            assert row is not None
            row.updated_at = row.created_at = row.updated_at.replace(year=row.updated_at.year - 1)
            session.commit()


@pytest.fixture
def world() -> Iterator[World]:
    """Build a world.

    Yields:
        The world.
    """
    return World()


def test_parse_app_reads_a_bundle_with_its_defaults() -> None:
    """A bundle with a build serves ``dist``; with no build it serves the tree; the network is off."""
    bundle = parse_app(app_content(BUNDLE)).manifest
    assert (bundle.build, bundle.output_dir, bundle.network, bundle.dockerfile) == (
        "npm run build",
        "dist",
        False,
        None,
    )
    assert parse_app(app_content({})).manifest.output_dir == "."
    assert parse_app(app_content({**BUNDLE, "network": True})).manifest.network is True
    image = {"dockerfile": "Dockerfile"}
    files = {"Dockerfile": "FROM python:3.12", "index.html": "x"}
    assert parse_app(app_content({**BUNDLE, "image": image}, files)).manifest.dockerfile == "Dockerfile"
    static = {"output_dir": "site"}
    assert parse_app(app_content(static, {"site/index.html": "x"})).manifest.output_dir == "site"


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        ("not json", "JSON"),
        (json.dumps({"manifest": {}, "files": {}, "extra": 1}), "only"),
        (app_content({**BUNDLE, "env": {}}), "unknown keys: env"),
        (app_content({**BUNDLE, "start": "node server.js"}), "unknown keys: start"),
        (app_content({**BUNDLE, "port": 8080}), "unknown keys: port"),
        (app_content(BUNDLE, {"../up.txt": "x"}), "relative path"),
        (app_content(BUNDLE, {"/abs.txt": "x"}), "relative path"),
        (app_content(BUNDLE, {"a.txt": 1}), "text"),  # type: ignore[dict-item]
        (app_content(BUNDLE, {"src": "x", "src/lib/a.js": "y"}), "the file src is also a folder"),
        (app_content({"mode": "server"}), "mode must be bundle"),
        (app_content({"mode": "lambda"}), "mode must be bundle"),
        (app_content({**BUNDLE, "network": "yes"}), "true or false"),
        (app_content({**BUNDLE, "image": {"dockerfile": "Dockerfile"}}), "not in the tree"),
        (app_content({**BUNDLE, "image": "huge"}), "image must be"),
        (app_content({**BUNDLE, "output_dir": "../out"}), "relative path"),
        (app_content({**BUNDLE, "build": ""}), "non-empty command"),
        (app_content({}, {"app.js": "1"}), "needs index.html in output_dir"),
        (app_content({"output_dir": "site"}, {"index.html": "x"}), "needs index.html in output_dir"),
        (app_content({"image": {"dockerfile": "Dockerfile"}}, {"Dockerfile": "FROM x", "index.html": "x"}), "build"),
    ],
)
def test_parse_app_refuses_an_invalid_manifest(content: str, reason: str) -> None:
    """Each invalid manifest or tree gets a reason the agent can act on."""
    with pytest.raises(ManifestError) as error:
        parse_app(content)
    assert reason in error.value.reason


def test_parse_app_refuses_a_tree_above_the_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """The file tree may not pass the size limit."""
    monkeypatch.setattr(runtime, "MAX_TREE_BYTES", 20)
    with pytest.raises(ManifestError) as error:
        parse_app(app_content(BUNDLE, {"a.txt": "x" * 30}))
    assert "50 MB" in error.value.reason


def test_a_bundle_with_no_build_serves_the_tree_with_no_box_and_no_budget(world: World) -> None:
    """A static bundle needs no sandbox, so it opens with no budget."""
    record = world.app({"mode": "bundle"}, {"index.html": "<p>static</p>", "app.js": "1"}, budget=False)
    assert world.runtime.entry(record, 1, record.content) == "<p>static</p>"
    assert world.open(record).state == "built"
    page = world.runtime.serve(record.id, 1, lambda: record.content, "GET", "")
    assert (page.status, page.body, page.headers["content-type"]) == (200, b"<p>static</p>", "text/html; charset=utf-8")
    assert world.runtime.serve(record.id, 1, lambda: record.content, "GET", "missing.js").status == 404
    assert world.runtime.serve(record.id, 1, lambda: record.content, "POST", "").status == 405
    assert world.runtime.serve(record.id, 1, lambda: record.content, "HEAD", "app.js").status == 405
    assert world.opener.boxes == []


def test_a_bundle_build_runs_once_and_serves_its_output(world: World) -> None:
    """The build runs in a box with no network on the artifact's budget, then its output serves."""
    record = world.app(BUNDLE)
    assert world.runtime.entry(record, 1, record.content) is None
    assert world.open(record).state == "building"
    assert world.runtime.state(record, 1, record.content).state == "built"
    assert world.runtime.entry(record, 1, record.content) == "<h1>built</h1>"
    [box] = world.opener.boxes
    assert box.closed
    assert box.files["app/index.html"] == "<h1>hi</h1>"
    assert box.commands[0].startswith("( cd app && npm run build\n)")
    [spec] = world.opener.specs
    assert spec.network_disabled is True
    assert spec.tags[runtime.JOB_TAG].startswith("artifact-build-")
    assert world.opener.budgets[0].budget_id == record.budget_id
    page = world.runtime.serve(record.id, 1, lambda: record.content, "GET", "/")
    assert (page.status, page.body) == (200, b"<h1>built</h1>")
    assert world.runtime.serve(record.id, 1, lambda: record.content, "GET", "js/app.js?v=1").body == b"1"
    assert world.open(record).state == "built"
    assert len(world.opener.boxes) == 1


def test_a_failed_bundle_build_keeps_the_log_tail_and_does_not_rerun(world: World) -> None:
    """A failed build shows its log tail and code; opening again does not build again."""
    world.opener.answer = lambda _box, command: (
        CommandResult(2, "step 1\n", "error: missing module") if "npm" in command else CommandResult(0)
    )
    record = world.app(BUNDLE)
    world.open(record)
    state = world.open(record)
    assert (state.state, state.error_code) == ("build_failed", "artifacts.runtime.build_failed")
    assert state.log_tail is not None
    assert "error: missing module" in state.log_tail
    assert len(world.opener.boxes) == 1
    assert world.runtime.serve(record.id, 1, lambda: record.content, "GET", "").status == 409
    assert world.runtime.entry(record, 1, record.content) is None


def test_a_fresh_build_row_of_another_process_blocks_a_second_build(world: World) -> None:
    """A build that another process runs now reads as building, and the open starts no box."""
    record = world.app(BUNDLE)
    request = {"runtime": "build", "version": 1}
    save_runtime_job(world.engine, artifact_id=record.id, username="alice", request=request, status="building")
    assert world.open(record).state == "building"
    assert world.runtime.state(record, 1, record.content).state == "building"
    assert world.opener.boxes == []


def test_a_build_row_that_a_stopped_process_left_builds_again(world: World) -> None:
    """A stale building row does not block the version forever: the next open builds it."""
    record = world.app(BUNDLE)
    request = {"runtime": "build", "version": 1}
    world.age(
        save_runtime_job(world.engine, artifact_id=record.id, username="alice", request=request, status="building")
    )
    assert world.open(record).state == "building"
    assert world.runtime.state(record, 1, record.content).state == "built"
    assert len(world.opener.boxes) == 1


def test_an_artifact_with_no_budget_asks_for_one(world: World) -> None:
    """A funded account gets the budget question; an empty wallet gets the no-funds error."""
    record = world.app(BUNDLE, budget=False)
    with pytest.raises(BudgetNeededError):
        world.open(record)
    with Session(world.engine) as session:
        session.get(BillingCustomerModel, "alice").balance_cents = 0  # type: ignore[union-attr]
        session.commit()
    with pytest.raises(AccountFundsError):
        world.open(record)
    assert world.opener.boxes == []


def test_a_spent_budget_refuses_a_new_build_and_keeps_the_built_version(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """At the cap a new build is refused, and a built version still opens, because its files cost nothing."""
    record = world.app(BUNDLE)
    world.open(record)
    monkeypatch.setattr(runtime, "budget_state", lambda _snapshot: BudgetState(cap_cents=500, spent_cents=500))
    assert world.open(record).state == "built"
    assert world.runtime.serve(record.id, 1, lambda: record.content, "GET", "").status == 200
    newer = world.artifacts.rewrite("alice", record.id, content=app_content({**BUNDLE, "build": "npm run b2"}))
    with pytest.raises(CapReachedError):
        world.runtime.open(newer, 2, newer.content)
    assert len(world.opener.boxes) == 1


def test_the_build_network_is_off_unless_the_manifest_asks(world: World) -> None:
    """A manifest with the network on opens its build box with the network on; a refusal is typed."""
    world.open(world.app(BUNDLE))
    world.open(world.app({**BUNDLE, "network": True}))
    assert [spec.network_disabled for spec in world.opener.specs] == [True, False]
    world.opener.error = SandboxSpecError("open network egress is not supported")
    record = world.app({**BUNDLE, "network": True})
    world.open(record)
    state = world.runtime.state(record, 1, record.content)
    assert (state.state, state.error_code) == ("build_failed", "artifacts.runtime.network_unsupported")


def test_a_shared_app_builds_offline_until_its_receiver_turns_the_network_on(world: World) -> None:
    """A received app's manifest cannot turn the network on; the receiver's setup choice does (SKY-1057)."""
    record = world.app({**BUNDLE, "network": True})
    received = replace(record, setup_state="confirmed", network_enabled=False)
    assert world.open(received).network is False
    allowed = world.app({**BUNDLE, "network": True})
    world.open(replace(allowed, setup_state="confirmed", network_enabled=True))
    assert [spec.network_disabled for spec in world.opener.specs] == [True, False]


def test_a_build_that_failed_offline_builds_again_once_the_receiver_turns_the_network_on(world: World) -> None:
    """A kept offline failure is not the result after the receiver turns the network on (SKY-1057)."""
    works = world.opener.answer
    world.opener.answer = lambda _box, command: (
        CommandResult(2, "", "fetch failed") if "npm" in command else CommandResult(0)
    )
    record = world.app({**BUNDLE, "network": True})
    offline = replace(record, setup_state="confirmed", network_enabled=False)
    world.open(offline)
    assert world.open(offline).state == "build_failed"
    assert len(world.opener.boxes) == 1
    online = replace(record, setup_state="confirmed", network_enabled=True)
    assert world.runtime.state(online, 1, online.content).state == "stopped"
    world.opener.answer = works
    assert world.open(online).state == "building"
    assert world.runtime.state(online, 1, online.content).state == "built"
    assert [spec.network_disabled for spec in world.opener.specs] == [True, False]


def test_a_failed_build_from_before_the_network_key_stays_kept(world: World) -> None:
    """A failed row with no network key stays the result of a network app and starts no box (SKY-1057)."""
    record = world.app({**BUNDLE, "network": True})
    request = {"runtime": "build", "version": 1}
    save_runtime_job(
        world.engine,
        artifact_id=record.id,
        username="alice",
        request=request,
        status="build_failed",
        error_code="artifacts.runtime.build_failed",
    )
    assert world.runtime.state(record, 1, record.content).state == "build_failed"
    assert world.open(record).state == "build_failed"
    assert world.opener.boxes == []


def test_an_untyped_network_error_stays_transient(world: World) -> None:
    """A box error that only names the network is transient, so the next open builds the version again."""
    world.opener.error = RuntimeError("Network is unreachable")
    record = world.app({**BUNDLE, "network": True})
    world.open(record)
    state = world.runtime.state(record, 1, record.content)
    assert (state.state, state.error_code) == ("build_failed", "artifacts.runtime.unavailable")
    world.opener.error = None
    world.open(record)
    assert world.runtime.state(record, 1, record.content).state == "built"
    assert len(world.opener.boxes) == 1


class FakeBuilder:
    """An image builder that records builds."""

    kind = "local-docker"

    def __init__(self, error: ImageBuildError | None = None) -> None:
        """Keep the error to raise, if any.

        Args:
            error: The build error.
        """
        self.error = error
        self.builds = 0

    def build(self, request: Any, *, on_start: Callable[[str], None], **_options: Any) -> BuildResult:
        """Build one image.

        Args:
            request: The build request.
            on_start: Gets the started build's id.
            **_options: The other build options (unused).

        Returns:
            The result.

        Raises:
            ImageBuildError: The error the test set.
        """
        self.builds += 1
        on_start(f"codebuild:{self.builds}")
        assert (request.context_dir / "Dockerfile").read_text() == "FROM python:3.12-slim"
        if self.error is not None:
            raise self.error
        return BuildResult("registry/app@sha256:abc", "sha256:abc", 10, "sha256:in", "built", "built")


_IMAGE_FILES = {"Dockerfile": "FROM python:3.12-slim", "index.html": "x"}


def _image_version(world: World, record: ArtifactRecord) -> ArtifactRecord:
    """Save a second version with the same tree and another build command.

    Args:
        world: The world.
        record: The artifact.

    Returns:
        The artifact at version 2.
    """
    manifest = {**BUNDLE, "build": "npm run b2", "image": {"dockerfile": "Dockerfile"}}
    newer = world.artifacts.rewrite("alice", record.id, content=app_content(manifest, _IMAGE_FILES))
    world.runtime.open(newer, 2, newer.content)
    return newer


def test_a_bespoke_image_builds_once_and_runs_the_box(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The manifest's Dockerfile builds on the runs' build path, and the next version's build reuses it."""
    monkeypatch.setattr(runtime, "image_registry", lambda _settings: None)
    monkeypatch.setattr(runtime, "still_held", lambda *_args: True)
    world.builder = FakeBuilder()
    record = world.app({**BUNDLE, "image": {"dockerfile": "Dockerfile"}}, _IMAGE_FILES)
    world.open(record)
    assert world.runtime.state(record, 1, record.content).state == "built"
    assert world.opener.specs[0].user_image == UserImage("registry/app@sha256:abc")
    _image_version(world, record)
    assert world.builder.builds == 1
    assert world.opener.specs[1].user_image == UserImage("registry/app@sha256:abc")


def test_an_image_that_is_gone_builds_again(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """A reused image that the builder no longer holds builds again, and each build keeps its started row."""
    monkeypatch.setattr(runtime, "image_registry", lambda _settings: None)
    held: list[tuple[Any, ...]] = []
    monkeypatch.setattr(runtime, "still_held", lambda *args: held.append(args) and False)
    world.builder = FakeBuilder()
    record = world.app({**BUNDLE, "image": {"dockerfile": "Dockerfile"}}, _IMAGE_FILES)
    world.open(record)
    _image_version(world, record)
    assert world.builder.builds == 2
    assert held == [(None, "local-docker", runtime.image_owner("alice"), "registry/app@sha256:abc")]
    with Session(world.engine) as session:
        rows = session.query(ImageBuildModel).all()
    # Each build completes its started row; with no row id, each build would leave two rows.
    assert [(row.codebuild_id, row.image) for row in rows] == [(None, "registry/app@sha256:abc")] * 2


def test_a_failed_image_build_is_typed_and_opens_no_box(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """A failed image build shows its log tail; with no builder the image is unsupported."""
    monkeypatch.setattr(runtime, "image_registry", lambda _settings: None)
    world.builder = FakeBuilder(ImageBuildError("failed", log="all", log_tail="RUN apt-get: exit 100"))
    manifest = {**BUNDLE, "image": {"dockerfile": "Dockerfile"}}
    record = world.app(manifest, _IMAGE_FILES)
    world.open(record)
    state = world.open(record)
    assert (state.state, state.error_code, state.log_tail) == (
        "build_failed",
        "artifacts.runtime.image_build_failed",
        "RUN apt-get: exit 100",
    )
    world.builder = None
    record = world.app(manifest, _IMAGE_FILES)
    world.open(record)
    state = world.runtime.state(record, 1, record.content)
    assert (state.state, state.error_code) == ("build_failed", "artifacts.runtime.image_unsupported")
    assert world.opener.boxes == []


def test_a_ticket_opens_one_version_of_one_artifact_for_its_owner(monkeypatch: pytest.MonkeyPatch) -> None:
    """A ticket checks only for its owner, artifact and version, and ends."""
    monkeypatch.setattr(settings, "backend_auth_secret", SecretStr("synthetic-test-secret"))
    ticket = make_ticket(settings, "alice", "art-1", 3)
    assert check_ticket(settings, ticket, "alice", "art-1") == 3
    assert check_ticket(settings, ticket, "bob", "art-1") is None
    assert check_ticket(settings, ticket, "alice", "art-2") is None
    assert check_ticket(settings, "4" + ticket[1:], "alice", "art-1") is None
    assert check_ticket(settings, "garbage", "alice", "art-1") is None
    old = make_ticket(settings, "alice", "art-1", 3, now=time.time() - runtime.TICKET_SECONDS - 1)
    assert check_ticket(settings, old, "alice", "art-1") is None


def test_a_build_row_that_a_stopped_process_left_reads_as_stopped(world: World) -> None:
    """The status of a stale build is ``stopped``, so the pane opens it again."""
    record = world.app(BUNDLE)
    request = {"runtime": "build", "version": 1}
    world.age(
        save_runtime_job(world.engine, artifact_id=record.id, username="alice", request=request, status="building")
    )
    assert world.runtime.state(record, 1, record.content).state == "stopped"


def test_a_transient_build_failure_builds_again_on_the_next_open(world: World) -> None:
    """A box that did not open is not the app's fault: the next open builds the version again."""
    record = world.app(BUNDLE)
    world.opener.error = RuntimeError("the provider is down")
    state = world.open(record)
    assert state.state == "building"
    failed = world.runtime.state(record, 1, record.content)
    assert (failed.state, failed.error_code) == ("build_failed", "artifacts.runtime.unavailable")
    world.opener.error = None
    world.open(record)
    assert world.runtime.state(record, 1, record.content).state == "built"
    assert len(world.opener.boxes) == 1


def test_a_second_open_during_a_build_starts_no_second_build(world: World) -> None:
    """Two opens of one version share one paid build."""
    record = world.app(BUNDLE)
    pending: list[Callable[[], None]] = []
    world.runtime._spawn = pending.append  # type: ignore[method-assign]
    assert world.open(record).state == "building"
    assert world.open(record).state == "building"
    assert len(pending) == 1
    pending[0]()
    assert world.open(record).state == "built"
    assert len(world.opener.boxes) == 1


def test_a_built_bundle_reads_its_output_once(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The frame's file requests decode the kept output once, not once per file."""
    record = world.app(BUNDLE)
    world.open(record)
    reads: list[str] = []
    real = runtime.find_runtime_job

    def counted(*args: Any, **kwargs: Any) -> Any:
        """Count the store reads."""
        reads.append(args[2])
        return real(*args, **kwargs)

    monkeypatch.setattr(runtime, "find_runtime_job", counted)
    for path in ("", "js/app.js", "js/app.js"):
        assert world.runtime.serve(record.id, 1, lambda: record.content, "GET", path).status == 200
    assert reads == ["build"]


@pytest.mark.parametrize("packed", [{"index.html": "not base64!"}, {"index.html": 5}])
def test_a_packed_output_that_is_not_base64_fails_the_build(world: World, packed: dict[str, Any]) -> None:
    """A build command can replace the helper; a packed file that is not base64 text fails the build."""
    world.opener.answer = lambda _box, command: (
        CommandResult(0, json.dumps(packed)) if " pack " in command else CommandResult(0)
    )
    record = world.app(BUNDLE)
    world.open(record)
    state = world.runtime.state(record, 1, record.content)
    assert (state.state, state.error_code) == ("build_failed", "artifacts.runtime.build_failed")
    assert state.log_tail is not None
    assert "not base64" in state.log_tail


def test_a_build_output_without_an_entry_page_fails_the_build(world: World) -> None:
    """A build output with no index.html can never open in the frame, so the build fails with a log line."""
    script = base64.b64encode(b"1").decode()
    world.opener.answer = lambda _box, command: (
        CommandResult(0, json.dumps({"main.js": script})) if " pack " in command else CommandResult(0)
    )
    record = world.app(BUNDLE)
    world.open(record)
    state = world.runtime.state(record, 1, record.content)
    assert (state.state, state.error_code) == ("build_failed", "artifacts.runtime.build_failed")
    assert state.log_tail is not None
    assert "no index.html" in state.log_tail


def test_a_deployment_refusal_tries_again_on_the_next_open(world: World) -> None:
    """A network or image refusal opens no box, so the next open tries again after the deployment changes."""
    world.opener.error = SandboxSpecError("open network egress is not supported")
    record = world.app({**BUNDLE, "network": True})
    world.open(record)
    assert world.runtime.state(record, 1, record.content).error_code == "artifacts.runtime.network_unsupported"
    world.opener.error = None
    world.open(record)
    assert world.runtime.state(record, 1, record.content).state == "built"
    image = world.app({**BUNDLE, "image": {"dockerfile": "Dockerfile"}}, _IMAGE_FILES)
    world.open(image)
    assert world.runtime.state(image, 1, image.content).error_code == "artifacts.runtime.image_unsupported"
    world.builder = FakeBuilder(ImageBuildError("failed", log="all", log_tail="RUN apt-get: exit 100"))
    world.open(image)
    assert world.builder.builds == 1
    assert world.runtime.state(image, 1, image.content).error_code == "artifacts.runtime.image_build_failed"


def test_the_file_cache_counts_bytes_and_keeps_the_newest_bundle(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The cache drops older bundles to fit its byte cap, and always keeps the newest one, also above the cap."""
    monkeypatch.setattr(runtime, "_KEPT_BUNDLE_BYTES", 100)
    loads: list[str] = []

    def loader(record: ArtifactRecord) -> Callable[[], str]:
        """Return a content reader that counts its reads.

        Args:
            record: The artifact.

        Returns:
            The reader.
        """

        def load() -> str:
            """Count one read and return the content."""
            loads.append(record.id)
            return record.content

        return load

    first = world.app({"mode": "bundle"}, {"index.html": "a" * 60})
    second = world.app({"mode": "bundle"}, {"index.html": "b" * 60})
    for record in (first, second, second, first):
        assert world.runtime.serve(record.id, 1, loader(record), "GET", "").status == 200
    assert (loads.count(first.id), loads.count(second.id)) == (2, 1)
    large = world.app({"mode": "bundle"}, {"index.html": "x" * 150})
    for _ in range(3):
        assert world.runtime.serve(large.id, 1, loader(large), "GET", "").status == 200
    assert loads.count(large.id) == 1
    assert world.runtime.serve(first.id, 1, loader(first), "GET", "").status == 200
    assert loads.count(first.id) == 3


def test_concurrent_requests_load_a_bundle_over_the_cap_once(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """Many file requests at once for a bundle above the byte cap load it once; the waiters read the cache."""
    monkeypatch.setattr(runtime, "_KEPT_BUNDLE_BYTES", 10)
    record = world.app({"mode": "bundle"}, {"index.html": "x" * 150, "app.js": "1"})
    loads: list[int] = []
    statuses: list[int] = []
    start = threading.Barrier(8)

    def load() -> str:
        """Count the content reads, and stay slow so every other request misses the cache."""
        loads.append(1)
        time.sleep(0.2)
        return record.content

    def request() -> None:
        """Ask for the entry page when every request is ready."""
        start.wait()
        statuses.append(world.runtime.serve(record.id, 1, load, "GET", "").status)

    threads = [threading.Thread(target=request) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert (len(loads), statuses) == (1, [200] * 8)


def test_parallel_loads_of_one_bundle_count_its_bytes_once(world: World) -> None:
    """A load that fails drops its gate; the waiter and a new request then both load the bundle, and its bytes count once."""
    record = world.app({"mode": "bundle"}, {"index.html": "x" * 150})
    first_loading, second_loading, third_done = threading.Event(), threading.Event(), threading.Event()
    calls: list[int] = []

    def load() -> str:
        """Fail the first read, hold the second until the third is kept, and return the content.

        Returns:
            The content.

        Raises:
            RuntimeError: On the first read.
        """
        calls.append(1)
        if len(calls) == 1:
            first_loading.set()
            time.sleep(0.2)
            raise RuntimeError("the store is not reachable")
        if len(calls) == 2:
            second_loading.set()
            assert third_done.wait(5)
        return record.content

    def failing_request() -> None:
        """Ask for the entry page; its load fails."""
        with pytest.raises(RuntimeError):
            world.runtime.serve(record.id, 1, load, "GET", "")

    def waiting_request() -> None:
        """Ask for the entry page while the first load holds the gate."""
        assert world.runtime.serve(record.id, 1, load, "GET", "").status == 200

    first = threading.Thread(target=failing_request)
    first.start()
    assert first_loading.wait(5)
    second = threading.Thread(target=waiting_request)
    second.start()
    assert second_loading.wait(5)
    assert world.runtime.serve(record.id, 1, load, "GET", "").status == 200
    third_done.set()
    first.join()
    second.join()
    kept = sum(len(data) for files in world.runtime._bundles.values() for data in files.values())
    assert (len(calls), len(world.runtime._bundles), world.runtime._bundle_bytes) == (3, 1, kept)


def test_a_kept_file_that_is_not_base64_is_404(world: World) -> None:
    """A kept output from before the check serves its good files, and a bad file is 404, not 500."""
    record = world.app(BUNDLE)
    good = base64.b64encode(b"<p>ok</p>").decode()
    save_runtime_job(
        world.engine,
        artifact_id=record.id,
        username="alice",
        request={"runtime": "build", "version": 1},
        status="built",
        result={"files": {"index.html": good, "bad.js": "%%%", "odd.js": 7}},
    )
    assert world.runtime.serve(record.id, 1, lambda: record.content, "GET", "").body == b"<p>ok</p>"
    assert world.runtime.serve(record.id, 1, lambda: record.content, "GET", "bad.js").status == 404
    assert world.runtime.serve(record.id, 1, lambda: record.content, "GET", "odd.js").status == 404


@pytest.mark.parametrize("manifest", [BUNDLE, {"mode": "bundle"}])
def test_a_second_file_request_does_not_load_or_parse_the_content(
    world: World, monkeypatch: pytest.MonkeyPatch, manifest: dict[str, Any]
) -> None:
    """The first file request of a version loads and parses its content; the next ones use the cache."""
    record = world.app(manifest, {"index.html": "<p>s</p>", "app.js": "1"})
    world.open(record)
    loads: list[int] = []
    parses: list[int] = []
    real = runtime.parse_app

    def load() -> str:
        """Count the content reads."""
        loads.append(1)
        return record.content

    def counted(content: str) -> runtime.AppSource:
        """Count the parses."""
        parses.append(1)
        return real(content)

    monkeypatch.setattr(runtime, "parse_app", counted)
    for path in ("", "app.js", "index.html"):
        assert world.runtime.serve(record.id, 1, load, "GET", path).status in (200, 404)
    assert (len(loads), len(parses)) == (1, 1)


@pytest.mark.parametrize("manifest", [BUNDLE, {"mode": "bundle"}])
def test_concurrent_first_requests_load_the_content_once(world: World, manifest: dict[str, Any]) -> None:
    """Many file requests that miss the cache at once load the version once; the rest wait for it."""
    record = world.app(manifest, {"index.html": "<p>s</p>", "app.js": "1"})
    world.open(record)
    loads: list[int] = []
    statuses: list[int] = []
    start = threading.Barrier(8)

    def load() -> str:
        """Count the content reads, and stay slow so every other request misses the cache."""
        loads.append(1)
        time.sleep(0.2)
        return record.content

    def request() -> None:
        """Ask for the entry page when every request is ready."""
        start.wait()
        statuses.append(world.runtime.serve(record.id, 1, load, "GET", "").status)

    threads = [threading.Thread(target=request) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert (len(loads), statuses) == (1, [200] * 8)


def test_a_bundle_file_name_with_escapes_serves(world: World) -> None:
    """A percent-encoded file name finds its file."""
    record = world.app({"mode": "bundle"}, {"index.html": "i", "a b.txt": "spaced"})
    answer = world.runtime.serve(record.id, 1, lambda: record.content, "GET", "a%20b.txt")
    assert (answer.status, answer.body) == (200, b"spaced")


def test_a_build_holds_its_key_until_its_row_is_final(world: World) -> None:
    """While the final build row saves, the version still reads as building, so no second build starts."""
    world.opener.answer = default_answer
    record = world.app(BUNDLE)
    seen: list[str] = []
    save = runtime.save_runtime_job

    def watch(engine: Any, **values: Any) -> str:
        """Read the state while the final row saves."""
        if values.get("status") == "built":
            seen.append(world.runtime.state(record, 1, record.content).state)
        return save(engine, **values)

    runtime.save_runtime_job = watch  # type: ignore[assignment]
    try:
        assert world.open(record).state == "building"
    finally:
        runtime.save_runtime_job = save  # type: ignore[assignment]
    assert seen == ["building"]
    assert len(world.opener.boxes) == 1


def test_a_build_runs_with_the_15_minute_limit(world: World) -> None:
    """The build command gets the 15-minute timeout, and a timeout says so and keeps the log tail."""
    timeouts: list[Any] = []
    run = FakeBox.run

    def timed(box: FakeBox, command: str, **options: Any) -> CommandResult:
        """Keep the timeout of the build command, and time it out."""
        if "npm run build" in command:
            timeouts.append(options.get("timeout_seconds"))
            box.files[runtime._BUILD_LOG] = "npm install hung at step 3"
            return CommandResult(1, timed_out=True)
        return run(box, command, **options)

    record = world.app(BUNDLE)
    FakeBox.run = timed  # type: ignore[method-assign]
    try:
        world.open(record)
    finally:
        FakeBox.run = run  # type: ignore[method-assign]
    assert timeouts == [15 * 60]
    row = find_runtime_job(world.engine, record.id, "build", 1)
    assert row is not None
    assert row.status == "build_failed"
    assert "15 minutes" in row.result["log_tail"]
    assert "npm install hung at step 3" in row.result["log_tail"]


def test_local_mode_opens_boxes_on_the_local_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    """With local mode on, the default box opener uses the local Docker provider, and no box opens a port."""
    local = settings.model_copy(update={"local_mode": True, "docker_bin": "docker-test"})
    seen: dict[str, Any] = {}

    class Runtime:
        """Record the box the runtime opens."""

        def open(self, spec: SandboxSpec) -> str:
            """Return a marker for the box."""
            return "box"

    def fake_runtime(config: Any, **_values: Any) -> Runtime:
        """Record the provider the settings pick."""
        seen["local"] = config.local_mode
        return Runtime()

    monkeypatch.setattr(runtime, "protected_image", lambda _config: "image")
    monkeypatch.setattr(runtime, "protected_runtime", fake_runtime)
    apps = ArtifactRuntime(MemStore(), local)
    assert apps._open_box(None, None) == "box"  # type: ignore[arg-type]
    assert seen == {"local": True}


def test_a_ticket_with_a_non_ascii_digit_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """A ticket with a digit that int() refuses is not valid, and raises nothing."""
    monkeypatch.setattr(settings, "backend_auth_secret", SecretStr("x" * 32))
    assert check_ticket(settings, "\u00b2.9999999999.sig", "alice", "a1") is None


def _shell(folder: Path, command: str) -> CommandResult:
    """Run a box command in a real shell and decode its output as strictly as a box does.

    Args:
        folder: The box's working folder.
        command: The command.

    Returns:
        The result.
    """
    (folder / "app").mkdir(exist_ok=True)
    done = subprocess.run(["sh", "-c", command], cwd=folder, capture_output=True, check=False)
    return CommandResult(done.returncode, done.stdout.decode(), done.stderr.decode())


def test_a_build_with_huge_binary_output_sends_back_a_short_ascii_tail(world: World, tmp_path: Path) -> None:
    """A build that prints megabytes of non-text bytes fails with a short tail, cut inside the box."""
    sent: list[CommandResult] = []

    def answer(_box: FakeBox, command: str) -> CommandResult:
        """Run the build as a hostile command in a real shell."""
        if "npm run build" not in command:
            return CommandResult(0)
        hostile = "head -c 3000000 /dev/zero | tr '\\0' '\\377'; echo; echo build broke; exit 2"
        sent.append(_shell(tmp_path, command.replace("npm run build", hostile)))
        return sent[-1]

    world.opener.answer = answer
    record = world.app(BUNDLE)
    world.open(record)
    state = world.open(record)
    assert (state.state, state.error_code) == ("build_failed", "artifacts.runtime.build_failed")
    assert len(sent[0].stdout) <= runtime._LOG_TAIL_CHARS
    assert state.log_tail is not None
    assert state.log_tail.endswith("build broke")


def test_a_packed_output_over_the_limit_is_cut_in_the_box_and_fails(world: World, tmp_path: Path) -> None:
    """A replaced helper that writes a huge output file sends back at most the limit, and the build fails."""
    sent: list[CommandResult] = []

    def answer(_box: FakeBox, command: str) -> CommandResult:
        """Write an output file past the limit in a real shell."""
        if " pack " not in command:
            return CommandResult(0)
        start = command.index("python3")
        hostile = command[:start] + f"head -c {3 * runtime.MAX_OUTPUT_BYTES} /dev/zero > {runtime._OUTPUT} "
        sent.append(_shell(tmp_path, hostile + command[command.index("&& cat") :]))
        return sent[-1]

    world.opener.answer = answer
    record = world.app(BUNDLE)
    world.open(record)
    state = world.open(record)
    assert (state.state, state.error_code) == ("build_failed", "artifacts.runtime.build_failed")
    assert len(sent[0].stdout) <= 2 * runtime.MAX_OUTPUT_BYTES


def _helper(folder: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """Run the box helper for real.

    Args:
        folder: The working folder.
        *args: The helper's arguments.

    Returns:
        The finished process.
    """
    (folder / runtime._HELPER).write_text(runtime._HELPER_SOURCE)
    return subprocess.run(
        [sys.executable, runtime._HELPER, *args], cwd=folder, capture_output=True, text=True, check=False
    )


def test_the_helper_packs_no_missing_or_empty_output(tmp_path: Path) -> None:
    """A build that leaves no output folder, or an empty one, fails with a reason instead of an empty app."""
    missing = _helper(tmp_path, "pack", "app/dist", runtime._OUTPUT, "100")
    assert (missing.returncode, "app/dist does not exist" in missing.stderr) == (3, True)
    (tmp_path / "app" / "dist").mkdir(parents=True)
    empty = _helper(tmp_path, "pack", "app/dist", runtime._OUTPUT, "100")
    assert (empty.returncode, "has no index.html" in empty.stderr) == (3, True)
    (tmp_path / "app" / "dist" / "app.js").write_text("1")
    no_page = _helper(tmp_path, "pack", "app/dist", runtime._OUTPUT, "100")
    assert (no_page.returncode, "has no index.html" in no_page.stderr) == (3, True)
    (tmp_path / "app" / "dist" / "index.html").write_text("x")
    assert _helper(tmp_path, "pack", "app/dist", runtime._OUTPUT, "100").returncode == 0
