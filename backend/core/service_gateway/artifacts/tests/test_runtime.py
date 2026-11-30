"""Tests for the app artifact runtime (SKY-1055).

A fake box stands in for the sandbox and answers each command from a script,
and the background work runs in the calling thread. The artifacts and the
budgets are real rows on in-memory SQLite, so the budget states are the real
ones. No test opens a network connection or starts a container.
"""

from __future__ import annotations

import base64
import json
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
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
from ....sandbox.image_build import BuildResult, ImageBuildError
from ....storage.artifacts import ArtifactRecord, ArtifactStore, find_runtime_job, save_runtime_job
from ....storage.models import AgentConversationModel, ArtifactJobModel, Base, BillingCustomerModel, ImageBuildModel
from ....storage.remote import RemoteDBJobStore
from ...optimization.blackbox.sandbox_contract import CommandResult, SandboxSpec, UserImage
from .. import runtime
from ..runtime import (
    IDLE_SECONDS,
    ArtifactRuntime,
    ManifestError,
    RuntimeLimitError,
    check_ticket,
    make_ticket,
    parse_app,
)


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


SERVER = {"mode": "server", "start": "python3 -m http.server 8080", "port": 8080}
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
        self.requests: list[dict[str, Any]] = []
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
    """Answer as a box whose build, start and server all work.

    Args:
        box: The box.
        command: The command.

    Returns:
        The answer.
    """
    if " pack " in command:
        page = base64.b64encode(b"<h1>built</h1>").decode()
        return CommandResult(0, json.dumps({"index.html": page, "js/app.js": base64.b64encode(b"1").decode()}))
    if " fetch " in command:
        words = command.split()
        name = words[words.index("fetch") + 2]
        box.requests.append(json.loads(box.files.pop(name)))
        answer = {
            "status": 302,
            "headers": [
                ["Content-Type", "text/html"],
                ["Set-Cookie", "session=1"],
                ["Content-Security-Policy", "default-src *"],
                ["Location", "/next"],
            ],
            "body": base64.b64encode(b"proxied").decode(),
            "truncated": False,
        }
        return CommandResult(0, json.dumps(answer))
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
        self.stopped_tags: list[str] = []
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
            stop_tag=self._stop_tag,
        )
        self.runtime.start_sweeper = lambda: None  # type: ignore[method-assign]

    def _stop_tag(self, tag: str) -> int:
        """Record a tag sweep.

        Args:
            tag: The tag.

        Returns:
            One box.
        """
        self.stopped_tags.append(tag)
        return 1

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


@pytest.fixture
def world() -> Iterator[World]:
    """Build a world.

    Yields:
        The world.
    """
    return World()


def test_parse_app_reads_both_modes_with_their_defaults() -> None:
    """A bundle with a build serves ``dist``; with no build it serves the tree; the network is off."""
    bundle = parse_app(app_content(BUNDLE)).manifest
    assert (bundle.mode, bundle.output_dir, bundle.network, bundle.dockerfile) == ("bundle", "dist", False, None)
    assert parse_app(app_content({"mode": "bundle"})).manifest.output_dir == "."
    server = parse_app(app_content({**SERVER, "network": True})).manifest
    assert (server.mode, server.port, server.network) == ("server", 8080, True)
    image = {"dockerfile": "Dockerfile"}
    files = {"Dockerfile": "FROM python:3.12", "index.html": "x"}
    assert parse_app(app_content({**SERVER, "image": image}, files)).manifest.dockerfile == "Dockerfile"


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        ("not json", "JSON"),
        (json.dumps({"manifest": {}, "files": {}, "extra": 1}), "only"),
        (app_content({**SERVER, "env": {}}), "unknown keys: env"),
        (app_content(SERVER, {"../up.txt": "x"}), "relative path"),
        (app_content(SERVER, {"/abs.txt": "x"}), "relative path"),
        (app_content(SERVER, {"a.txt": 1}), "text"),  # type: ignore[dict-item]
        (app_content(SERVER, {"src": "x", "src/lib/a.js": "y"}), "the file src is also a folder"),
        (app_content({"mode": "lambda"}), "bundle or server"),
        (app_content({"mode": "server", "port": 8080}), "start command"),
        (app_content({**SERVER, "port": 80}), "1024 to 65535"),
        (app_content({**SERVER, "port": True}), "1024 to 65535"),
        (app_content({**SERVER, "network": "yes"}), "true or false"),
        (app_content({**SERVER, "image": {"dockerfile": "Dockerfile"}}), "not in the tree"),
        (app_content({**SERVER, "image": "huge"}), "image must be"),
        (app_content({**BUNDLE, "port": 8080}), "no start command"),
        (app_content({**BUNDLE, "output_dir": "../out"}), "relative path"),
        (app_content({**SERVER, "output_dir": "dist"}), "no output_dir"),
        (app_content({**SERVER, "build": ""}), "non-empty command"),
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
        parse_app(app_content(SERVER, {"a.txt": "x" * 30}))
    assert "50 MB" in error.value.reason


def test_a_bundle_with_no_build_serves_the_tree_with_no_box_and_no_budget(world: World) -> None:
    """A static bundle needs no sandbox, so it opens with no budget."""
    record = world.app({"mode": "bundle"}, {"index.html": "<p>static</p>", "app.js": "1"}, budget=False)
    assert world.open(record).state == "built"
    page = world.runtime.serve(record, 1, record.content, "GET", "", {}, b"", "/f/")
    assert (page.status, page.body, page.headers["content-type"]) == (200, b"<p>static</p>", "text/html; charset=utf-8")
    assert world.runtime.serve(record, 1, record.content, "GET", "missing.js", {}, b"", "/f/").status == 404
    assert world.runtime.serve(record, 1, record.content, "POST", "", {}, b"", "/f/").status == 405
    assert world.opener.boxes == []


def test_a_bundle_build_runs_once_and_serves_its_output(world: World) -> None:
    """The build runs in a box with no network on the artifact's budget, then its output serves."""
    record = world.app(BUNDLE)
    assert world.open(record).state == "building"
    assert world.runtime.state(record, 1, record.content).state == "built"
    [box] = world.opener.boxes
    assert box.closed
    assert box.files["app/index.html"] == "<h1>hi</h1>"
    assert box.commands[0].startswith("( cd app && npm run build\n)")
    [spec] = world.opener.specs
    assert spec.network_disabled is True
    assert spec.tags[runtime.JOB_TAG].startswith("artifact-build-")
    assert world.opener.budgets[0].budget_id == record.budget_id
    page = world.runtime.serve(record, 1, record.content, "GET", "/", {}, b"", "/f/")
    assert (page.status, page.body) == (200, b"<h1>built</h1>")
    assert world.runtime.serve(record, 1, record.content, "GET", "js/app.js?v=1", {}, b"", "/f/").body == b"1"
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
    assert world.runtime.serve(record, 1, record.content, "GET", "", {}, b"", "/f/").status == 409


def test_a_build_row_that_no_worker_runs_builds_again(world: World) -> None:
    """A building row that a restart left behind does not block the version forever."""
    record = world.app(BUNDLE)
    request = {"runtime": "build", "version": 1}
    save_runtime_job(world.engine, artifact_id=record.id, username="alice", request=request, status="building")
    assert world.open(record).state == "building"
    assert world.runtime.state(record, 1, record.content).state == "built"


def test_a_server_starts_live_and_the_proxy_keeps_credentials_out(world: World) -> None:
    """The server starts in its box; a request reaches it with no credential, and no cookie comes back."""
    record = world.app(SERVER)
    assert world.open(record).state == "live"
    [box] = world.opener.boxes
    assert box.files["app/index.html"] == "<h1>hi</h1>"
    assert any("nohup sh -c" in command and "http.server 8080" in command for command in box.commands)
    assert any(" probe 8080 " in command for command in box.commands)
    headers = {
        "Authorization": "Bearer secret",
        "Cookie": "a=b",
        "Accept": "text/html",
        "X-Forwarded-For": "1.2.3.4",
        "Range": "bytes=0-",
    }
    answer = world.runtime.serve(record, 1, record.content, "POST", "api?q=1", headers, b"x=1", "/frame/t/")
    assert (answer.status, answer.body) == (302, b"proxied")
    assert answer.headers == {"content-type": "text/html", "location": "/frame/t/next"}
    [sent] = box.requests
    assert sent["headers"] == {"Accept": "text/html"}
    assert (sent["method"], sent["path"], base64.b64decode(sent["body"])) == ("POST", "/api?q=1", b"x=1")
    row = find_runtime_job(world.engine, record.id, "server", 1)
    assert row is not None
    assert row.status == "live"


def test_a_server_that_does_not_answer_fails_with_its_log(world: World) -> None:
    """A server that never answers stops its box and shows the end of its log."""

    def answer(box: FakeBox, command: str) -> CommandResult:
        """Fail the probe and leave a server log."""
        if " probe " in command:
            box.files[runtime._SERVER_LOG] = "Traceback: port in use"
            return CommandResult(1)
        return CommandResult(0)

    world.opener.answer = answer
    record = world.app(SERVER)
    state = world.open(record)
    assert (state.state, state.error_code) == ("failed", "artifacts.runtime.start_failed")
    assert state.log_tail == "Traceback: port in use"
    assert world.opener.boxes[0].closed
    row = find_runtime_job(world.engine, record.id, "server", 1)
    assert row is not None
    assert row.status == "stopped"
    assert world.runtime.state(record, 1, record.content).error_code == "artifacts.runtime.start_failed"


def test_an_idle_server_stops_and_the_next_open_starts_it_again(world: World) -> None:
    """After ten minutes with no request the server stops; the next open starts a new box."""
    record = world.app(SERVER)
    world.open(record)
    assert world.runtime.sweep(now=time.monotonic() + IDLE_SECONDS - 30) == 0
    assert world.runtime.sweep(now=time.monotonic() + IDLE_SECONDS + 1) == 1
    assert world.opener.boxes[0].closed
    state = world.runtime.state(record, 1, record.content)
    assert (state.state, state.error_code) == ("stopped", None)
    assert world.runtime.serve(record, 1, record.content, "GET", "", {}, b"", "/f/").status == 409
    assert world.open(record).state == "live"
    assert len(world.opener.boxes) == 2
    assert not world.opener.boxes[1].closed


def test_a_request_keeps_the_server_from_the_idle_stop(world: World) -> None:
    """Each request moves the idle clock."""
    record = world.app(SERVER)
    world.open(record)
    world.runtime._live[record.id].last_used -= IDLE_SECONDS
    world.runtime.serve(record, 1, record.content, "GET", "", {}, b"", "/f/")
    assert world.runtime.sweep() == 0


def test_a_new_version_stops_the_old_server(world: World) -> None:
    """One artifact runs one server: opening another version stops the old box."""
    record = world.app(SERVER)
    world.open(record)
    newer = world.artifacts.rewrite("alice", record.id, content=app_content({**SERVER, "port": 9090}))
    assert world.runtime.open(newer, 2, newer.content).state == "live"
    assert world.opener.boxes[0].closed
    assert not world.opener.boxes[1].closed
    assert world.runtime.state(record, 1, record.content).state == "stopped"


def test_a_user_runs_at_most_three_servers(world: World) -> None:
    """A fourth live server is refused; a running one opens again with no new box."""
    records = [world.app(SERVER) for _ in range(4)]
    for record in records[:3]:
        world.open(record)
    with pytest.raises(RuntimeLimitError):
        world.open(records[3])
    assert world.open(records[0]).state == "live"
    assert len(world.opener.boxes) == 3
    world.runtime.stop(records[0].id)
    assert world.open(records[3]).state == "live"


def test_an_artifact_with_no_budget_asks_for_one(world: World) -> None:
    """A funded account gets the budget question; an empty wallet gets the no-funds error."""
    record = world.app(SERVER, budget=False)
    with pytest.raises(BudgetNeededError):
        world.open(record)
    with Session(world.engine) as session:
        session.get(BillingCustomerModel, "alice").balance_cents = 0  # type: ignore[union-attr]
        session.commit()
    with pytest.raises(AccountFundsError):
        world.open(record)
    assert world.opener.boxes == []


def test_a_spent_budget_refuses_the_start_and_stops_the_live_server(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """At the cap a start is refused, and a box that ends at its funded limit shows the cap stop."""
    record = world.app(SERVER)
    world.open(record)
    monkeypatch.setattr(runtime, "budget_state", lambda _snapshot: BudgetState(cap_cents=500, spent_cents=500))

    def broken(_box: FakeBox, _command: str) -> CommandResult:
        """Fail as a box that the provider stopped."""
        raise RuntimeError("the sandbox stopped")

    world.opener.boxes[0].answer = broken
    assert world.runtime.serve(record, 1, record.content, "GET", "", {}, b"", "/f/").status == 409
    state = world.runtime.state(record, 1, record.content)
    assert (state.state, state.error_code) == ("stopped", "artifacts.runtime.cap_reached")
    with pytest.raises(CapReachedError):
        world.open(record)
    assert len(world.opener.boxes) == 1


def test_the_network_is_off_unless_the_manifest_asks(world: World) -> None:
    """A manifest with the network on opens a box with the network on; a refusal is typed."""
    world.open(world.app(SERVER))
    world.open(world.app({**SERVER, "network": True}))
    assert [spec.network_disabled for spec in world.opener.specs] == [True, False]
    world.opener.error = ValueError("open network egress is not supported")
    state = world.open(world.app({**SERVER, "network": True}))
    assert (state.state, state.error_code) == ("failed", "artifacts.runtime.network_unsupported")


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


def test_a_bespoke_image_builds_once_and_runs_the_box(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The manifest's Dockerfile builds on the runs' build path, and a second start reuses it."""
    monkeypatch.setattr(runtime, "image_registry", lambda _settings: None)
    monkeypatch.setattr(runtime, "_still_held", lambda *_args: True)
    world.builder = FakeBuilder()
    manifest = {**SERVER, "image": {"dockerfile": "Dockerfile"}}
    record = world.app(manifest, _IMAGE_FILES)
    assert world.open(record).state == "live"
    assert world.opener.specs[0].user_image == UserImage("registry/app@sha256:abc")
    world.runtime.stop(record.id)
    world.open(record)
    assert world.builder.builds == 1
    assert world.opener.specs[1].user_image == UserImage("registry/app@sha256:abc")


def test_an_image_that_is_gone_builds_again(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """A reused image that the builder no longer holds builds again, and each build keeps its started row."""
    monkeypatch.setattr(runtime, "image_registry", lambda _settings: None)
    held: list[tuple[Any, ...]] = []
    monkeypatch.setattr(runtime, "_still_held", lambda *args: held.append(args) and False)
    world.builder = FakeBuilder()
    record = world.app({**SERVER, "image": {"dockerfile": "Dockerfile"}}, _IMAGE_FILES)
    world.open(record)
    world.runtime.stop(record.id)
    world.open(record)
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
    manifest = {**SERVER, "image": {"dockerfile": "Dockerfile"}}
    state = world.open(world.app(manifest, _IMAGE_FILES))
    assert (state.state, state.error_code, state.log_tail) == (
        "failed",
        "artifacts.runtime.image_build_failed",
        "RUN apt-get: exit 100",
    )
    world.builder = None
    state = world.open(world.app(manifest, _IMAGE_FILES))
    assert (state.state, state.error_code) == ("failed", "artifacts.runtime.image_unsupported")
    assert world.opener.boxes == []


def test_the_sweep_stops_a_server_whose_artifact_is_gone(world: World) -> None:
    """A deleted artifact's server stops at the next sweep."""
    record = world.app(SERVER)
    world.open(record)
    world.artifacts.delete("alice", record.id)
    assert world.runtime.sweep() == 1
    assert world.opener.boxes[0].closed
    assert world.runtime._live == {}


def test_the_sweep_stops_idle_servers_that_a_restart_left_behind(world: World) -> None:
    """A live row with no session in this process stops by its tag once it is idle."""
    record = world.app(SERVER)
    old = {"runtime": "server", "version": 1, "tag": "artifact-server-old"}
    fresh = {"runtime": "server", "version": 1, "tag": "artifact-server-fresh"}
    stale = save_runtime_job(world.engine, artifact_id=record.id, username="alice", request=old, status="live")
    save_runtime_job(world.engine, artifact_id=record.id, username="alice", request=fresh, status="live")
    with Session(world.engine) as session:
        row = session.get(ArtifactJobModel, stale)
        row.updated_at = row.updated_at.replace(year=row.updated_at.year - 1)  # type: ignore[union-attr]
        session.commit()
    assert world.runtime.sweep() == 1
    assert world.stopped_tags == ["artifact-server-old"]
    with Session(world.engine) as session:
        assert session.get(ArtifactJobModel, stale).status == "stopped"  # type: ignore[union-attr]


def test_opening_stops_the_boxes_a_restart_left_for_the_same_artifact(world: World) -> None:
    """A live row of the artifact from an earlier process is stopped before a new box starts."""
    record = world.app(SERVER)
    old = {"runtime": "server", "version": 1, "tag": "artifact-server-old"}
    save_runtime_job(world.engine, artifact_id=record.id, username="alice", request=old, status="live")
    assert world.open(record).state == "live"
    assert world.stopped_tags == ["artifact-server-old"]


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


def test_a_build_row_that_a_restart_left_reads_as_stopped(world: World) -> None:
    """The status of a build that no thread here runs is ``stopped``, so the pane opens it again."""
    record = world.app(BUNDLE)
    request = {"runtime": "build", "version": 1}
    save_runtime_job(world.engine, artifact_id=record.id, username="alice", request=request, status="building")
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

    def counted(*args: Any) -> Any:
        """Count the store reads."""
        reads.append(args[2])
        return real(*args)

    monkeypatch.setattr(runtime, "find_runtime_job", counted)
    for path in ("", "js/app.js", "js/app.js"):
        assert world.runtime.serve(record, 1, record.content, "GET", path, {}, b"", "/f/").status == 200
    assert reads == ["build"]


def test_a_bundle_file_name_with_escapes_serves(world: World) -> None:
    """A percent-encoded file name finds its file."""
    record = world.app({"mode": "bundle"}, {"index.html": "i", "a b.txt": "spaced"})
    answer = world.runtime.serve(record, 1, record.content, "GET", "a%20b.txt", {}, b"", "/f/")
    assert (answer.status, answer.body) == (200, b"spaced")


def test_the_idle_sweep_does_not_stop_a_server_that_starts(world: World) -> None:
    """A start can take longer than the idle time; its own timeouts end it."""
    record = world.app(SERVER)
    pending: list[Callable[[], None]] = []
    world.runtime._spawn = pending.append  # type: ignore[method-assign]
    assert world.open(record).state == "starting"
    assert world.runtime.sweep(now=time.monotonic() + IDLE_SECONDS + 60) == 0
    pending[0]()
    assert world.runtime.state(record, 1, record.content).state == "live"


def test_rows_that_a_restart_left_do_not_count_toward_the_limit(world: World) -> None:
    """After a restart the user's old live rows stop and do not block a new server."""
    records = [world.app(SERVER) for _ in range(4)]
    for index, record in enumerate(records[:3]):
        request = {"runtime": "server", "version": 1, "tag": f"artifact-server-old-{index}"}
        save_runtime_job(world.engine, artifact_id=record.id, username="alice", request=request, status="live")
    started: list[bool] = []
    world.runtime.start_sweeper = lambda: started.append(True)  # type: ignore[method-assign]
    assert world.open(records[3]).state == "live"
    assert started == [True]


def test_a_server_that_a_newer_open_replaced_closes_its_box(world: World) -> None:
    """A start that a newer version replaced while its box opened closes that box and starts nothing."""
    record = world.app(SERVER)
    pending: list[Callable[[], None]] = []
    world.runtime._spawn = pending.append  # type: ignore[method-assign]
    world.open(record)
    newer = world.artifacts.rewrite("alice", record.id, content=app_content({**SERVER, "port": 9090}))
    world.runtime.open(newer, 2, newer.content)
    pending[0]()
    assert world.opener.boxes[0].closed
    assert not any(" probe " in command for command in world.opener.boxes[0].commands)
    pending[1]()
    assert world.runtime.state(newer, 2, newer.content).state == "live"
    old = [row for row in runtime.live_runtime_jobs(world.engine) if row.request.get("version") == 1]
    assert old == []


def test_stopping_a_failed_server_keeps_its_failure(world: World) -> None:
    """A retry after a failed start does not erase the failure code of the old row."""
    world.opener.answer = lambda _box, command: CommandResult(1) if " probe " in command else CommandResult(0)
    record = world.app(SERVER)
    failed = world.open(record)
    assert failed.error_code == "artifacts.runtime.start_failed"
    first = find_runtime_job(world.engine, record.id, "server", 1)
    world.runtime.stop(record.id)
    with Session(world.engine) as session:
        row = session.get(ArtifactJobModel, first.id)  # type: ignore[union-attr]
        assert row is not None
        assert row.error_code == "artifacts.runtime.start_failed"


def test_an_open_keeps_the_live_rows_of_the_users_other_artifacts(world: World) -> None:
    """A row that another open or process just saved for another artifact keeps its box."""
    other, record = world.app(SERVER), world.app(SERVER)
    request = {"runtime": "server", "version": 1, "tag": "artifact-server-other"}
    row = save_runtime_job(world.engine, artifact_id=other.id, username="alice", request=request, status="starting")
    assert world.open(record).state == "live"
    assert world.stopped_tags == []
    with Session(world.engine) as session:
        assert session.get(ArtifactJobModel, row).status == "starting"  # type: ignore[union-attr]


def test_a_lost_old_server_does_not_stop_its_replacement(world: World) -> None:
    """A failed call into a replaced server stops only that server, not the newer one."""
    record = world.app(SERVER)
    world.open(record)
    old = world.runtime._live[record.id]
    pending: list[Callable[[], None]] = []
    world.runtime._spawn = pending.append  # type: ignore[method-assign]
    newer = world.artifacts.rewrite("alice", record.id, content=app_content({**SERVER, "port": 9090}))
    world.runtime.open(newer, 2, newer.content)
    world.runtime._lost(old, RuntimeError("closed"))
    pending[0]()
    assert world.runtime.state(newer, 2, newer.content).state == "live"


def test_the_idle_sweep_does_not_stop_a_newer_server(world: World) -> None:
    """An idle server that a newer version replaces during the sweep leaves the newer one running."""
    record = world.app(SERVER)
    world.open(record)
    newer = world.artifacts.rewrite("alice", record.id, content=app_content({**SERVER, "port": 9090}))
    stop = world.runtime.stop

    def replace_then_stop(artifact_id: str, code: str | None = None, **values: Any) -> None:
        """Open the newer version between the sweep's check and its stop."""
        world.runtime.open(newer, 2, newer.content)
        stop(artifact_id, code, **values)

    world.runtime.stop = replace_then_stop  # type: ignore[method-assign]
    world.runtime.sweep(now=time.monotonic() + IDLE_SECONDS + 1)
    assert world.runtime.state(newer, 2, newer.content).state == "live"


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


def test_local_mode_opens_and_sweeps_boxes_on_the_local_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    """With local mode on, the default box opener and tag sweep use the local Docker provider."""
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

    def fake_sweep(tags: list[str], **values: Any) -> int:
        """Record the sweep's provider options."""
        seen["sweep"] = (tags, values)
        return 1

    monkeypatch.setattr(runtime, "protected_image", lambda _config: "image")
    monkeypatch.setattr(runtime, "protected_runtime", fake_runtime)
    monkeypatch.setattr(runtime.sweep, "stop_sandboxes_by_tag", fake_sweep)
    apps = ArtifactRuntime(MemStore(), local)
    assert apps._open_box(None, None) == "box"  # type: ignore[arg-type]
    assert apps._stop_tag("artifact-server-x") == 1
    assert seen == {"local": True, "sweep": (["artifact-server-x"], {"local_mode": True, "docker_bin": "docker-test"})}


def test_an_open_does_not_stop_a_newer_open_of_another_version(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """A v2 open that runs while a v1 open reads the rows keeps its box and its live row."""
    record = world.app(SERVER)
    newer = world.artifacts.rewrite("alice", record.id, content=app_content({**SERVER, "port": 9090}))
    real = runtime.live_runtime_jobs
    calls: list[bool] = []

    def racing(engine: Any, **values: Any) -> Any:
        """Run the whole v2 open between the v1 reservation and its row read."""
        calls.append(True)
        if len(calls) == 1:
            assert world.runtime.open(newer, 2, newer.content).state == "live"
        return real(engine, **values)

    monkeypatch.setattr(runtime, "live_runtime_jobs", racing)
    world.open(record)
    current = world.runtime._live[record.id]
    assert current.tag not in world.stopped_tags
    row = find_runtime_job(world.engine, record.id, "server", current.version)
    assert row is not None
    assert row.status == "live"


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


def test_a_non_utf8_server_log_still_fails_as_start_failed(world: World, tmp_path: Path) -> None:
    """A server log with non-UTF-8 bytes gives start_failed with a readable tail."""

    def answer(_box: FakeBox, command: str) -> CommandResult:
        """Fail the probe and leave a binary server log on disk."""
        if " probe " in command:
            (tmp_path / runtime._SERVER_LOG).write_bytes(b"\xff\xfe" * 5000 + b"\nTraceback: port in use")
            return CommandResult(1)
        return CommandResult(0)

    world.opener.answer = answer
    record = world.app(SERVER)
    real_run = FakeBox.run

    def run(box: FakeBox, command: str, **options: Any) -> CommandResult:
        """Read the server log tail with a real shell."""
        if command.startswith("tail -c "):
            return _shell(tmp_path, command)
        return real_run(box, command, **options)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(FakeBox, "run", run)
        state = world.open(record)
    assert (state.state, state.error_code) == ("failed", "artifacts.runtime.start_failed")
    assert state.log_tail is not None
    assert state.log_tail.endswith("Traceback: port in use")
    assert len(state.log_tail) <= runtime._LOG_TAIL_CHARS


def test_a_huge_proxy_answer_is_cut_in_the_box_and_gives_502(world: World, tmp_path: Path) -> None:
    """A replaced helper that prints a huge answer sends back at most the limit, and the proxy answers 502."""
    sent: list[CommandResult] = []

    def answer(box: FakeBox, command: str) -> CommandResult:
        """Print an answer past the limit in a real shell."""
        if " fetch " not in command:
            return CommandResult(0)
        start, end = command.index("python3"), command.index("\n)")
        hostile = command[:start] + f"head -c {3 * runtime.MAX_RESPONSE_BYTES} /dev/zero" + command[end:]
        sent.append(_shell(tmp_path, hostile))
        return sent[-1]

    world.opener.answer = answer
    record = world.app(SERVER)
    assert world.open(record).state == "live"
    assert world.runtime.serve(record, 1, record.content, "GET", "", {}, b"", "/f/").status == 502
    assert len(sent[0].stdout) <= 2 * runtime.MAX_RESPONSE_BYTES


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
    assert (empty.returncode, "app/dist is empty" in empty.stderr) == (3, True)
    (tmp_path / "app" / "dist" / "index.html").write_text("x")
    assert _helper(tmp_path, "pack", "app/dist", runtime._OUTPUT, "100").returncode == 0


def test_the_helper_says_when_nothing_listens_on_the_port(tmp_path: Path) -> None:
    """A fetch to a port with no server exits with the refused code."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    request = {"method": "GET", "path": "/", "headers": {}, "body": "", "timeout": 5}
    (tmp_path / "req.json").write_text(json.dumps(request))
    assert _helper(tmp_path, "fetch", str(port), "req.json", "100").returncode == runtime._REFUSED


def test_a_server_that_ended_after_its_start_fails_and_starts_again(world: World) -> None:
    """A refused request marks the server failed with its log, and the next open starts a new box."""
    record = world.app(SERVER)
    assert world.open(record).state == "live"

    def ended(box: FakeBox, command: str) -> CommandResult:
        """Refuse every request, as a box whose server process exited."""
        if " fetch " in command:
            box.files[runtime._SERVER_LOG] = "TypeError: boom"
            return CommandResult(runtime._REFUSED)
        return CommandResult(0)

    world.opener.boxes[0].answer = ended
    assert world.runtime.serve(record, 1, record.content, "GET", "", {}, b"", "/f/").status == 409
    state = world.runtime.state(record, 1, record.content)
    assert (state.state, state.error_code, state.log_tail) == (
        "failed",
        "artifacts.runtime.start_failed",
        "TypeError: boom",
    )
    assert world.opener.boxes[0].closed
    assert world.open(record).state == "live"
    assert len(world.opener.boxes) == 2


@pytest.mark.parametrize(
    "stdout",
    [
        json.dumps({"status": 200, "body": "", "headers": 5}),
        json.dumps({"status": 0, "body": ""}),
        json.dumps({"status": 1000, "body": ""}),
        json.dumps([1, 2]),
    ],
)
def test_a_malformed_proxy_answer_is_502(world: World, stdout: str) -> None:
    """An answer of the wrong shape from a replaced helper gives 502, not a server error."""
    record = world.app(SERVER)
    world.open(record)
    world.opener.boxes[0].answer = lambda _box, command: CommandResult(0, stdout if " fetch " in command else "")
    assert world.runtime.serve(record, 1, record.content, "GET", "", {}, b"", "/f/").status == 502


@pytest.mark.parametrize(
    ("location", "kept"),
    [
        ("/next", "/frame/t/next"),
        ("/a/b?c=1#d", "/frame/t/a/b?c=1#d"),
        ("next", "next"),
        ("../up?x=1", "../up?x=1"),
        ("?page=2", "?page=2"),
        ("//evil.com", None),
        ("/\\evil.com", None),
        ("https://evil.com", None),
        ("https:\\\\evil.com", None),
        ("http:evil.com", None),
        ("javascript:alert(1)", None),
        ("\\\\evil.com", None),
        (" //evil.com", None),
        ("/\t/evil.com", None),
    ],
)
def test_a_redirect_stays_inside_the_frame(location: str, kept: str | None) -> None:
    """A Location header keeps a path in the frame and drops every value that can reach another host."""
    assert runtime._app_location(location, "/frame/t/") == kept
