"""Exercise parent-owned sandbox capabilities and streaming child RPC without provider I/O."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import subprocess
import threading
from collections.abc import Mapping
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from core.billing.runtime import UsagePendingError
from core.billing.signals import BudgetReached
from core.billing.usage_tags import box_tag, current_tags, usage_scope
from core.billing.vercel_usage import PACKAGE_REGISTRY_HOSTS, PROPOSER_REGISTRY_HOSTS
from core.config import Settings
from core.exceptions import InfrastructureInterruptionError, ServiceError
from core.local.cli_login_folders import GUEST_HOME, VENDORS, RunLogin
from core.sandbox.resources import HostMount
from core.sandbox.snapshots import BuiltSnapshot, SnapshotCache

from .. import sandbox_broker
from ..harness import ENV_API_KEY
from ..remote_sandbox import RemoteSandboxRuntime, RemoteSandboxSession
from ..repo_scorer import _STAGE_LAYOUT_SECONDS
from ..sandbox import _CODEX_REQUIREMENTS_COMMAND, _CODEX_REQUIREMENTS_READBACK, CommandResult, SandboxSpec
from ..sandbox_broker import SandboxBroker
from ..sandbox_contract import UserImage

IMAGE = "vcr.example/skynet/optimizer@sha256:" + "a" * 64
LOGIN_MOUNT = sandbox_broker._LOGIN_MOUNT


class FakeSession:
    """Keep guest state separate from the parent filesystem."""

    def __init__(self, fail_close: bool = False) -> None:
        """Create an empty guest and optional uncertain settlement failure."""
        self.files: dict[str, str] = {}
        self.close_calls = 0
        self.fail_close = fail_close
        self.root_commands: list[str] = []
        self.readback = _CODEX_REQUIREMENTS_READBACK

    def write_files(self, files: Mapping[str, str]) -> None:
        """Store guest files without writing on the host."""
        self.files.update(files)

    def read_file(self, path: str) -> str | None:
        """Return guest text or absence."""
        return self.files.get(path)

    def run(self, command: str, **kwargs: Any) -> CommandResult:
        """Emit deterministic output through the broker's output sink, and answer a root command with a read-back."""
        if kwargs.get("sudo"):
            self.root_commands.append(command)
            return CommandResult(exit_code=0, stdout=self.readback)
        if command == "id -u && id -g":
            return CommandResult(exit_code=0, stdout="1001\n1002\n")
        if kwargs.get("on_output"):
            kwargs["on_output"]("stdout", command)
        return CommandResult(exit_code=0, stdout=command)

    def close(self) -> None:
        """Record shutdown and retain an uncertain settlement failure when configured."""
        self.close_calls += 1
        if self.fail_close:
            raise UsagePendingError("usage pending")


class FakeRuntime:
    """Record parent-fixed resource profiles without allocating compute."""

    injects_headers = False

    def __init__(self) -> None:
        """Start with no created guest sessions."""
        self.specs: list[SandboxSpec] = []
        self.sessions: list[FakeSession] = []

    def open(self, spec: SandboxSpec) -> FakeSession:
        """Return a distinct fake guest for each admitted creation."""
        self.specs.append(spec)
        session = FakeSession()
        self.sessions.append(session)
        return session


def _open_payload(**changes: Any) -> dict[str, Any]:
    """Create a stable request with optional guest-spec changes."""
    return {"request_id": "one", "spec": {"lifetime_seconds": 60, **changes}}


def test_broker_keeps_profile_and_ownership_in_parent() -> None:
    """Reject resource overrides and cross-broker handles while making open replay safe."""
    runtime = FakeRuntime()
    broker = SandboxBroker(runtime, image=IMAGE, max_lifetime_seconds=120, tags={"skynet_job": "parent-job"})
    payload = _open_payload(tags={"skynet_job": "forged"}, network_disabled=False)
    opened = broker.handle("open", payload)
    assert broker.handle("open", payload) == opened
    assert len(runtime.sessions) == 1
    assert runtime.specs[0].network_disabled is True
    assert runtime.specs[0].tags == {"skynet_job": "parent-job"}
    assert runtime.specs[0].image == IMAGE
    assert set(opened) == {"sandbox_id"}
    for changes in (
        {"image": "mutable:latest"},
        {"vcpus": 8},
        {"lifetime_seconds": 121},
        {"inject_headers": {"host": {"/": {"key": "secret"}}}},
    ):
        with pytest.raises(ServiceError):
            broker.handle("open", _open_payload(**changes))
    other = SandboxBroker(FakeRuntime(), image=IMAGE, max_lifetime_seconds=120)
    with pytest.raises(ServiceError, match="does not belong"):
        other.handle("read", {**opened, "path": "candidate.py"})
    with pytest.raises(ServiceError, match="different spec"):
        broker.handle("open", _open_payload(lifetime_seconds=90))


def test_guest_boxes_never_open_network_access() -> None:
    """Refuse every host a guest asks for, and open its boxes offline."""
    runtime = FakeRuntime()
    broker = SandboxBroker(runtime, image=IMAGE, max_lifetime_seconds=120)
    for hosts in (["evil.example"], ["api.anthropic.com"], "api.anthropic.com"):
        with pytest.raises(ServiceError, match="network access"):
            broker.handle("open", _open_payload(allowed_hosts=hosts))
    broker.handle("open", _open_payload())
    assert runtime.specs[0].network_disabled is True
    assert runtime.specs[0].inject_headers == {}


def test_the_guest_route_never_reaches_a_package_registry() -> None:
    """However the guest asks, its boxes stay offline, even while the parent's box is online."""
    runtime = FakeRuntime()
    broker = SandboxBroker(runtime, image=IMAGE, max_lifetime_seconds=120)
    parent = broker.parent_runtime(PACKAGE_REGISTRY_HOSTS).open(
        SandboxSpec(lifetime_seconds=60, allowed_hosts=PACKAGE_REGISTRY_HOSTS, operation_key="repo-scorer:job")
    )
    for hosts in (["pypi.org"], list(PACKAGE_REGISTRY_HOSTS), ["api.anthropic.com", "registry.npmjs.org"]):
        with pytest.raises(ServiceError, match="network access"):
            broker.handle("open", _open_payload(allowed_hosts=hosts))
    for action in ("parent_runtime", "_open_parent", "open_parent"):
        with pytest.raises(ServiceError):
            broker.handle(action, _open_payload(allowed_hosts=["pypi.org"]))
    assert len(runtime.specs) == 1
    assert runtime.specs[0].allowed_hosts == PACKAGE_REGISTRY_HOSTS
    assert runtime.specs[0].inject_headers == {}
    assert runtime.specs[0].env == {}
    with pytest.raises(ServiceError):
        broker.handle("run", {"sandbox_id": "0", "command": "true"})
    broker.close()
    assert runtime.sessions[0].close_calls == 1
    parent.close()


def test_a_guest_box_reaches_only_the_hosts_the_parent_granted() -> None:
    """Open a proposer box on granted registries, and refuse any host beyond them (E57)."""
    runtime = FakeRuntime()
    broker = SandboxBroker(runtime, image=IMAGE, max_lifetime_seconds=120)
    broker.allow_guest_hosts(PROPOSER_REGISTRY_HOSTS)
    payload = {"request_id": "proposer", "spec": {"lifetime_seconds": 60, "allowed_hosts": ["pypi.org", "pypi.org"]}}
    opened = broker.handle("open", payload)
    assert broker.handle("open", payload) == opened
    assert runtime.specs[0].allowed_hosts == ("pypi.org",)
    assert runtime.specs[0].network_disabled is False
    assert runtime.specs[0].inject_headers == {}
    for hosts in (["raw.githubusercontent.com"], ["pypi.org", "github.com"], "pypi.org", [1]):
        with pytest.raises(ServiceError, match="network access"):
            broker.handle("open", _open_payload(allowed_hosts=hosts))
    with pytest.raises(ServiceError, match="different spec"):
        broker.handle("open", {"request_id": "proposer", "spec": {"lifetime_seconds": 60}})
    broker.handle("open", {"request_id": "offline", "spec": {"lifetime_seconds": 60}})
    assert runtime.specs[1].network_disabled is True
    assert runtime.specs[1].allowed_hosts == ()


def test_an_empty_grant_keeps_every_guest_box_offline() -> None:
    """Treat ``network = []`` as no hosts at all, never as open egress."""
    runtime = FakeRuntime()
    broker = SandboxBroker(runtime, image=IMAGE, max_lifetime_seconds=120)
    broker.allow_guest_hosts(())
    with pytest.raises(ServiceError, match="network access"):
        broker.handle("open", _open_payload(allowed_hosts=["pypi.org"]))
    broker.handle("open", _open_payload(allowed_hosts=[]))
    assert runtime.specs[0].network_disabled is True
    for hosts in (("*",), ("",), ("*.example.com",)):
        with pytest.raises(ServiceError, match="named hosts"):
            broker.allow_guest_hosts(hosts)


def test_the_parent_box_reaches_only_funded_registries_and_carries_no_credentials() -> None:
    """Refuse non-registry hosts, hosts beyond the funded list, and credentials on the parent's box."""
    broker = SandboxBroker(FakeRuntime(), image=IMAGE, max_lifetime_seconds=120)
    with pytest.raises(ServiceError, match="package registries"):
        broker.parent_runtime(("api.anthropic.com",))
    with pytest.raises(ServiceError, match="package registries"):
        broker.parent_runtime(("pypi.org", "evil.example"))
    narrow = broker.parent_runtime(("pypi.org",))
    with pytest.raises(ServiceError, match="not funded"):
        narrow.open(SandboxSpec(lifetime_seconds=60, allowed_hosts=("registry.npmjs.org",), operation_key="k"))
    with pytest.raises(ServiceError, match="credentials"):
        narrow.open(SandboxSpec(lifetime_seconds=60, allowed_hosts=("pypi.org",), env={"A": "b"}, operation_key="k"))
    for bad in (0, -1, float("nan"), float("inf"), True, 600):
        with pytest.raises(ServiceError, match="duration"):
            narrow.open(SandboxSpec(lifetime_seconds=bad, allowed_hosts=("pypi.org",), operation_key="k"))


def test_guest_and_parent_boxes_share_the_profile_lifetime() -> None:
    """A run has no deadline (SKY-1034), so a guest box may live as long as the scorer and stage boxes."""
    runtime = FakeRuntime()
    broker = SandboxBroker(runtime, image=IMAGE, max_lifetime_seconds=3600)
    parent = broker.parent_runtime(())
    parent.open(SandboxSpec(lifetime_seconds=parent.max_lifetime_seconds, operation_key="repo-scorer:a"))
    parent.open(SandboxSpec(lifetime_seconds=30.0 + _STAGE_LAYOUT_SECONDS, operation_key="stage:a"))
    with pytest.raises(ServiceError, match="duration"):
        parent.open(SandboxSpec(lifetime_seconds=parent.max_lifetime_seconds + 1, operation_key="stage:b"))
    broker.handle("open", _open_payload(lifetime_seconds=3600))
    with pytest.raises(ServiceError, match="duration"):
        broker.handle("open", {"request_id": "two", "spec": {"lifetime_seconds": 3601}})
    scorer, stage, guest = (spec.lifetime_seconds for spec in runtime.specs)
    assert (scorer, stage, guest) == (3600.0, 630.0, 3600.0)


def test_a_parent_box_opens_with_the_vcpus_of_its_own_spec() -> None:
    """A contract's [run] vcpus sizes the candidate box; a guest box keeps the broker's size (SKY-980)."""
    runtime = FakeRuntime()
    broker = SandboxBroker(runtime, image=IMAGE, max_lifetime_seconds=120, vcpus=8)
    parent = broker.parent_runtime(())
    parent.open(SandboxSpec(lifetime_seconds=60, vcpus=4, operation_key="candidate"))
    parent.open(SandboxSpec(lifetime_seconds=60, operation_key="setup"))
    broker.handle("open", _open_payload())
    assert [spec.vcpus for spec in runtime.specs] == [4, 2, 8]


def test_a_parent_box_refuses_a_host_mount_and_opens_no_box() -> None:
    """The parent path builds its own spec, so a caller's mount would vanish; it fails instead (SKY-1217)."""
    runtime = FakeRuntime()
    parent = SandboxBroker(runtime, image=IMAGE, max_lifetime_seconds=120).parent_runtime(())
    mount = HostMount(host_path="/tmp/folder", guest_path=GUEST_HOME)
    with pytest.raises(ServiceError, match="cannot mount host folders"):
        parent.open(SandboxSpec(lifetime_seconds=60, operation_key="candidate", mounts=(mount,)))
    assert runtime.specs == []


def test_a_parent_box_without_a_network_switch_fails_closed() -> None:
    """A provider session that cannot change its policy cannot be taken offline, so the switch refuses."""
    parent = SandboxBroker(FakeRuntime(), image=IMAGE, max_lifetime_seconds=120).parent_runtime(("pypi.org",))
    session = parent.open(SandboxSpec(lifetime_seconds=60, allowed_hosts=("pypi.org",), operation_key="k"))
    with pytest.raises(ServiceError, match="cannot switch"):
        session.disable_network()


def test_a_closed_parent_box_leaves_the_broker_and_the_open_one_still_closes_with_it() -> None:
    """A run opens stage boxes for each evaluation, so the broker must not keep the closed ones until the job ends."""
    runtime = FakeRuntime()
    broker = SandboxBroker(runtime, image=IMAGE, max_lifetime_seconds=120)
    parent = broker.parent_runtime(())
    first, second, third = (parent.open(SandboxSpec(lifetime_seconds=60, operation_key=key)) for key in ("a", "b", "c"))
    runtime.sessions[1].fail_close = True
    first.close()
    with pytest.raises(UsagePendingError):
        second.close()
    assert broker._parent_sessions == [third]
    broker.close()
    assert [session.close_calls for session in runtime.sessions] == [1, 1, 1]


def test_broker_rejects_host_paths_and_closes_every_session_after_failure() -> None:
    """Do not let one uncertain settlement leave other owned compute running."""
    runtime = FakeRuntime()
    broker = SandboxBroker(runtime, image=IMAGE, max_lifetime_seconds=120)
    first = broker.handle("open", _open_payload())
    broker.handle("open", {**_open_payload(), "request_id": "two"})
    for path in ("/etc/passwd", "../private", "a/../../private"):
        with pytest.raises(ServiceError):
            broker.handle("read", {**first, "path": path})
    runtime.sessions[0].fail_close = True
    with pytest.raises(UsagePendingError):
        broker.close()
    assert [session.close_calls for session in runtime.sessions] == [1, 1]
    with pytest.raises(ServiceError, match="closed"):
        broker.handle("open", {**_open_payload(), "request_id": "three"})


def test_each_box_mailbox_tags_its_model_calls_with_its_own_box() -> None:
    """A box runs its mailbox under its own tag, and a parent box names the box it works for (SKY-647)."""
    seen: list[tuple[str | None, str | None]] = []

    def command_runner(session: FakeSession, command: str, **kwargs: Any) -> CommandResult:
        """Capture the tags that the mailbox would send over the box's own tags."""
        tags = current_tags()
        seen.append((tags.get("box"), tags.get("for_box")))
        return session.run(command, **kwargs)

    runtime = FakeRuntime()
    broker = SandboxBroker(
        runtime,
        image=IMAGE,
        max_lifetime_seconds=120,
        command_runner=command_runner,
        parent_command_runner=command_runner,
    )
    guest = broker.handle("open", _open_payload())["sandbox_id"]
    broker.run({"sandbox_id": guest, "command": "echo guest"})
    parent = broker.parent_runtime(("pypi.org",)).open(
        SandboxSpec(lifetime_seconds=60, allowed_hosts=("pypi.org",), operation_key="scorer:k")
    )
    parent.run("echo parent")
    # An evaluator request from the engine box runs the scorer box under the engine box's tag.
    with usage_scope(box=box_tag("sandbox:one")):
        parent.run("echo scorer")

    assert [spec.operation_key for spec in runtime.specs] == ["sandbox:one", "scorer:k"]
    assert seen == [
        (box_tag("sandbox:one"), None),
        (box_tag("scorer:k"), None),
        (box_tag("scorer:k"), box_tag("sandbox:one")),
    ]
    assert current_tags() == {}
    broker.close()


def test_remote_round_trip_streams_output_and_supports_callback_file_actions() -> None:
    """Retain native evaluator mailbox callbacks across the parent control stream."""
    runtime = FakeRuntime()
    wrapped = []

    def command_runner(session: FakeSession, command: str, **kwargs: Any) -> CommandResult:
        """Stand in for the parent's model mailbox command wrapper."""
        wrapped.append((session, command))
        return session.run(command, **kwargs)

    broker = SandboxBroker(runtime, image=IMAGE, max_lifetime_seconds=120, command_runner=command_runner)
    requests = []

    def parent(request: httpx.Request) -> httpx.Response:
        """Map authenticated RPC to broker actions with the production NDJSON protocol."""
        assert request.url.path == "/v1/_sandbox"
        assert request.headers["Authorization"] == "Bearer opaque-control"
        body = json.loads(request.content)
        requests.append(body)
        if body["action"] != "run":
            return httpx.Response(200, json=broker.handle(body["action"], body["payload"]))
        frames = []
        result = broker.run(
            body["payload"], lambda stream, data: frames.append({"type": "output", "stream": stream, "data": data})
        )
        frames.append({"type": "result", **asdict(result)})
        return httpx.Response(
            200,
            content="\n".join(json.dumps(frame) for frame in frames),
            headers={"content-type": "application/x-ndjson"},
        )

    with httpx.Client(transport=httpx.MockTransport(parent)) as client:
        remote = RemoteSandboxRuntime("http://127.0.0.1:9000/v1", "opaque-control", client=client)
        session = remote.open(SandboxSpec(lifetime_seconds=60))
        assert [owned.box for owned in broker._sessions.values()] == [session.box]
        session.write_files({"input.txt": "hello"})
        assert session.read_file("input.txt") == "hello"
        output = []

        def on_output(stream: str, data: str) -> None:
            """Perform a nested file response while the NDJSON command is being consumed."""
            output.append((stream, data))
            session.write_files({"mailbox/response.json": "done"})

        result = session.run("candidate", on_output=on_output)
        session.close()
        session.close()
    assert result.stdout == "candidate"
    assert output == [("stdout", "candidate")]
    assert len(wrapped) == 1
    assert runtime.sessions[0].files["mailbox/response.json"] == "done"
    assert runtime.sessions[0].close_calls == 1
    assert len([request for request in requests if request["action"] == "close"]) == 1


def test_remote_open_refuses_injected_headers_before_any_request() -> None:
    """Refuse a credential grant in the guest, so its headers never cross the relay to the parent (SKY-833)."""
    requests: list[httpx.Request] = []

    def parent(request: httpx.Request) -> httpx.Response:
        """Record a request that must not happen."""
        requests.append(request)
        return httpx.Response(500)

    spec = SandboxSpec(lifetime_seconds=60, inject_headers={"mcp.test": {"/mcp": {"Authorization": "Bearer fake"}}})
    with httpx.Client(transport=httpx.MockTransport(parent)) as client:
        remote = RemoteSandboxRuntime("http://127.0.0.1:9000", "opaque-control", client=client)
        with pytest.raises(ServiceError, match="cannot add egress headers"):
            remote.open(spec)
    assert requests == []


@pytest.mark.parametrize(
    ("cause", "kept"),
    [
        ({}, {}),
        ({"stop_cause": "sandbox_traffic"}, {"stop_cause": "sandbox_traffic"}),
        ({"stop_cause": "other"}, {}),
    ],
)
@pytest.mark.parametrize("stream", [True, False])
def test_remote_budget_stop_is_a_control_signal_not_a_command_failure(
    stream: bool, cause: dict[str, str], kept: dict[str, str]
) -> None:
    """Propagate the parent's normal budget stop through both JSON and NDJSON responses."""

    def parent(request: httpx.Request) -> httpx.Response:
        """Return the same typed stop in either response encoding."""
        error = {"type": "error", "error_type": "BudgetReached", "message": "allowance spent", **cause}
        return httpx.Response(200, content=json.dumps(error)) if stream else httpx.Response(409, json=error)

    with httpx.Client(transport=httpx.MockTransport(parent)) as client:
        remote = RemoteSandboxRuntime("http://127.0.0.1:9000", "opaque-control", client=client)
        with pytest.raises(BudgetReached, match="allowance spent") as stopped:
            if stream:
                RemoteSandboxSession(remote, "session", 60).run("candidate")
            else:
                remote.open(SandboxSpec(lifetime_seconds=60))
    assert stopped.value.evidence == kept


def test_remote_rejects_missing_terminal_result_without_replaying() -> None:
    """Treat a truncated command stream as uncertainty and send only one physical request."""
    requests = []

    def parent(request: httpx.Request) -> httpx.Response:
        """End after a progress frame without inventing a command result."""
        requests.append(request)
        return httpx.Response(200, content='{"type":"output","stream":"stdout","data":"started"}\n')

    with httpx.Client(transport=httpx.MockTransport(parent)) as client:
        remote = RemoteSandboxRuntime("http://127.0.0.1:9000", "opaque-control", client=client)
        with pytest.raises(InfrastructureInterruptionError, match="before its final result"):
            RemoteSandboxSession(remote, "session", 60).run("candidate")
    assert len(requests) == 1


def test_the_broker_refuses_a_root_command_from_the_child() -> None:
    """A child's run payload never reaches the box as root, whatever value it sends."""
    runtime = FakeRuntime()
    broker = SandboxBroker(runtime, image=IMAGE, max_lifetime_seconds=120)
    opened = broker.handle("open", _open_payload())
    for value in (True, 1, "yes"):
        with pytest.raises(ServiceError, match="cannot run as root"):
            broker.run({**opened, "command": "id -u", "sudo": value})
    assert runtime.sessions[0].root_commands == []
    assert broker.run({**opened, "command": "id -u", "sudo": False}).ok


def test_the_codex_requirements_action_uses_only_the_parent_command() -> None:
    """Ignore every field but the box handle, so a child cannot choose the path, content or command."""
    runtime = FakeRuntime()
    broker = SandboxBroker(runtime, image=IMAGE, max_lifetime_seconds=120)
    opened = broker.handle("open", _open_payload())
    forged = {"path": "/etc/sudoers", "content": "evil", "command": "rm -rf /", "sudo": True}
    assert broker.handle("codex_requirements", {**opened, **forged}) == {}
    assert runtime.sessions[0].root_commands == [_CODEX_REQUIREMENTS_COMMAND]
    other = SandboxBroker(FakeRuntime(), image=IMAGE, max_lifetime_seconds=120)
    with pytest.raises(ServiceError, match="does not belong"):
        other.handle("codex_requirements", opened)


def test_a_bad_codex_requirements_read_back_fails_the_action() -> None:
    """A missing or user-owned file reads back wrong, so the action raises and Codex never starts."""
    runtime = FakeRuntime()
    broker = SandboxBroker(runtime, image=IMAGE, max_lifetime_seconds=120)
    opened = broker.handle("open", _open_payload())
    for readback in ("", "user:user:644\nuser:user:644\n", _CODEX_REQUIREMENTS_READBACK.replace("false", "true")):
        runtime.sessions[0].readback = readback
        with pytest.raises(ServiceError, match="Codex cannot start"):
            broker.handle("codex_requirements", opened)


def test_the_remote_session_sends_only_the_action_and_its_box() -> None:
    """The child asks for the fixed action by name and never sends a root command over the generic route."""
    runtime = FakeRuntime()
    broker = SandboxBroker(runtime, image=IMAGE, max_lifetime_seconds=120)
    requests = []

    def parent(request: httpx.Request) -> httpx.Response:
        """Answer the JSON control actions with the real broker."""
        body = json.loads(request.content)
        requests.append(body)
        return httpx.Response(200, json=broker.handle(body["action"], body["payload"]))

    with httpx.Client(transport=httpx.MockTransport(parent)) as client:
        remote = RemoteSandboxRuntime("http://127.0.0.1:9000", "opaque-control", client=client)
        session = remote.open(SandboxSpec(lifetime_seconds=60))
        session.write_codex_requirements()
        with pytest.raises(ServiceError, match="cannot run sandbox commands as root"):
            session.run("id -u", sudo=True)
    [action] = [request for request in requests if request["action"] == "codex_requirements"]
    assert set(action["payload"]) == {"sandbox_id"}
    assert all(request["action"] != "run" for request in requests)
    assert runtime.sessions[0].root_commands == [_CODEX_REQUIREMENTS_COMMAND]


def test_a_parent_session_forwards_root_commands() -> None:
    """The parent's own root setup command reaches the box as root, and a plain command does not."""
    runtime = FakeRuntime()
    broker = SandboxBroker(runtime, image=IMAGE, max_lifetime_seconds=120)
    session = broker.parent_runtime(()).open(SandboxSpec(lifetime_seconds=60, operation_key="k"))
    assert session.run("id -u", sudo=True).stdout == _CODEX_REQUIREMENTS_READBACK
    assert session.run("true").stdout == "true"
    assert runtime.sessions[0].root_commands == ["id -u"]


def test_more_than_sixteen_engine_boxes_open_at_once_with_no_wait() -> None:
    """Skynet sets no platform box cap, so 24 engine opens over three job brokers all run together (SKY-540)."""
    count = 24
    # Every open waits here until all of them are inside the provider at once, so any
    # cap below the count breaks the barrier and fails the test instead of hanging it.
    together = threading.Barrier(count, timeout=10)

    class TogetherRuntime(FakeRuntime):
        """Hold each box creation until every other creation runs too."""

        def open(self, spec: SandboxSpec) -> FakeSession:
            """Wait for all creations, then create the box."""
            together.wait()
            with lock:
                return super().open(spec)

    lock = threading.Lock()
    runtimes = [TogetherRuntime() for _ in range(3)]
    brokers = [SandboxBroker(runtime, image=IMAGE, max_lifetime_seconds=120) for runtime in runtimes]
    opened: list[tuple[SandboxBroker, dict[str, Any]]] = []
    errors: list[BaseException] = []

    def one_open(index: int) -> None:
        """Open one engine box the way a job child asks for it."""
        broker = brokers[index % 3]
        try:
            # The old SKY-426 engine box identity, so this test fails if that cap comes back.
            request = {"request_id": f"native-engine:{index}", "spec": {"lifetime_seconds": 60}}
            result = broker.handle("open", request)
            with lock:
                opened.append((broker, result))
        except BaseException as error:
            errors.append(error)

    threads = [threading.Thread(target=one_open, args=(index,), daemon=True) for index in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=15)

    assert not any(thread.is_alive() for thread in threads)
    assert errors == []
    assert len(opened) == count
    assert sum(len(runtime.sessions) for runtime in runtimes) == count
    for broker, result in opened:
        broker.handle("close", result)
    assert all(session.close_calls == 1 for runtime in runtimes for session in runtime.sessions)


def test_a_cancelled_job_broker_closes_every_box_once_and_refuses_new_ones() -> None:
    """A cancel closes the job broker: each open box closes once, and later opens and closes fail."""
    runtime = FakeRuntime()
    broker = SandboxBroker(runtime, image=IMAGE, max_lifetime_seconds=120)
    first = broker.handle("open", {"request_id": "engine-a", "spec": {"lifetime_seconds": 60}})
    broker.handle("open", {"request_id": "engine-b", "spec": {"lifetime_seconds": 60}})
    broker.handle("close", first)

    broker.close()

    assert [session.close_calls for session in runtime.sessions] == [1, 1]
    with pytest.raises(ServiceError, match="closed"):
        broker.handle("open", {"request_id": "engine-c", "spec": {"lifetime_seconds": 60}})
    with pytest.raises(ServiceError):
        broker.handle("close", first)
    assert len(runtime.sessions) == 2


def test_after_the_run_deadline_boxes_use_no_snapshot_and_the_snapshots_are_deleted() -> None:
    """Stop snapshot use at the run deadline, so no use stretches storage past its hold."""
    deleted: list[str] = []

    async def delete(built: BuiltSnapshot) -> None:
        """Record a deleted snapshot."""
        deleted.append(built.snapshot_id)

    async def build(name: str) -> BuiltSnapshot:
        """Build one fake snapshot."""
        return BuiltSnapshot(snapshot_id="snap-1", builder_name=name)

    cache = SnapshotCache("run", datetime.now(UTC) + timedelta(hours=1), delete=delete)
    asyncio.run(cache.get_or_build("key", build))
    runtime = FakeRuntime()
    broker = SandboxBroker(runtime, image=IMAGE, max_lifetime_seconds=120, snapshots=cache)
    parent = broker.parent_runtime(("pypi.org",))
    spec = SandboxSpec(lifetime_seconds=60, allowed_hosts=("pypi.org",), operation_key="k", snapshot_id="snap-1")
    assert parent.supports_snapshots
    parent.open(spec)
    assert runtime.specs[-1].snapshot_id == "snap-1"

    cache.run_deadline = datetime.now(UTC) - timedelta(seconds=1)
    assert not parent.supports_snapshots
    assert deleted == ["snap-1"]
    parent.open(replace(spec, operation_key="k2"))
    assert runtime.specs[-1].snapshot_id is None
    assert parent.snapshot(runtime.sessions[-1], "key") is None
    broker.close()
    assert deleted == ["snap-1"]


def test_after_the_run_deadline_a_failed_snapshot_delete_runs_once_until_the_run_end() -> None:
    """Close the expired cache once, so a failing delete does not slow every later box."""
    calls: list[str] = []

    async def failing_delete(built: BuiltSnapshot) -> None:
        """Fail every delete before the run end.

        Args:
            built: The snapshot to delete.

        Raises:
            RuntimeError: Always.
        """
        calls.append(built.snapshot_id)
        raise RuntimeError("provider error")

    async def build(name: str) -> BuiltSnapshot:
        """Build one fake snapshot."""
        return BuiltSnapshot(snapshot_id="snap-1", builder_name=name)

    cache = SnapshotCache("run", datetime.now(UTC) - timedelta(seconds=1), delete=failing_delete)
    asyncio.run(cache.get_or_build("key", build))
    runtime = FakeRuntime()
    broker = SandboxBroker(runtime, image=IMAGE, max_lifetime_seconds=120, snapshots=cache)
    parent = broker.parent_runtime(("pypi.org",))
    spec = SandboxSpec(lifetime_seconds=60, allowed_hosts=("pypi.org",), operation_key="k", snapshot_id="snap-1")
    for number in range(4):
        parent.open(replace(spec, operation_key=f"k{number}"))
    assert not parent.supports_snapshots
    assert calls == ["snap-1"]
    assert all(opened.snapshot_id is None for opened in runtime.specs)
    with pytest.raises(RuntimeError):
        broker.close()
    assert calls == ["snap-1", "snap-1"]


class _FakeCopies:
    """Stand in for ``run_copy``: hand out one folder per box and record each delete.

    Like the real one, it gives a Claude login a token env and other CLIs none.
    """

    def __init__(self) -> None:
        """Start with no copies."""
        self.made: list[str] = []
        self.deleted: list[str] = []

    @contextlib.asynccontextmanager
    async def __call__(self, cli: str, settings: Settings, *, lifetime_seconds: float = 0.0) -> Any:
        """Yield the login of a new copy and record its delete.

        Args:
            cli: The vendor CLI.
            settings: Unused.
            lifetime_seconds: The box lifetime.

        Yields:
            The copy's mount at the guest home, and its login env.
        """
        folder = f"/copies/{cli}-{len(self.made)}-{int(lifetime_seconds)}"
        self.made.append(folder)
        env = {"CLAUDE_CODE_OAUTH_TOKEN": f"fake-token-{len(self.made)}"} if cli == "claude" else {}
        try:
            yield RunLogin(HostMount(folder, GUEST_HOME), env)
        finally:
            self.deleted.append(folder)


@pytest.fixture
def copies(monkeypatch: pytest.MonkeyPatch) -> _FakeCopies:
    """Replace the login copy with a fake that touches no folder.

    Args:
        monkeypatch: Pytest's patch fixture.

    Returns:
        The fake, with its copies and deletes.
    """
    fake = _FakeCopies()
    monkeypatch.setattr(sandbox_broker, "run_copy", fake)
    return fake


def test_a_login_box_gets_a_private_copy_the_login_hosts_and_home(copies: _FakeCopies) -> None:
    """Mount a new copy for each login box, open the vendor hosts, and delete the copy when the box closes."""
    runtime = FakeRuntime()
    broker = SandboxBroker(runtime, image=IMAGE, max_lifetime_seconds=120)
    broker.allow_guest_hosts(("pypi.org",))
    broker.allow_login("antigravity", Settings())
    first = broker.handle("open", _open_payload(login=True, allowed_hosts=["pypi.org"]))
    broker.handle("open", {"request_id": "two", "spec": {"lifetime_seconds": 60, "login": True}})
    spec = runtime.specs[0]
    assert spec.mounts == (HostMount("/copies/antigravity-0-60", LOGIN_MOUNT),)
    assert set(spec.allowed_hosts) == {"pypi.org", *VENDORS["antigravity"].login_hosts}
    assert spec.network_disabled is False
    assert spec.env["HOME"] == GUEST_HOME
    assert spec.env["PATH"].endswith(f":{GUEST_HOME}/.local/bin")
    assert spec.env["PATH"].startswith("/usr/local/libexec/skynet-path-guard:")
    assert runtime.specs[1].mounts == (HostMount("/copies/antigravity-1-60", LOGIN_MOUNT),)
    assert copies.deleted == []
    broker.handle("close", first)
    assert runtime.sessions[0].close_calls == 1
    assert copies.deleted == ["/copies/antigravity-0-60"]
    broker.close()
    assert copies.deleted == ["/copies/antigravity-0-60", "/copies/antigravity-1-60"]


def test_proposer_and_candidate_boxes_get_the_login_env_and_a_metric_box_gets_none(copies: _FakeCopies) -> None:
    """Pass the login env of each copy into its own box; the metric box gets no copy and no env."""
    runtime = FakeRuntime()
    broker = SandboxBroker(runtime, image=IMAGE, max_lifetime_seconds=120)
    broker.allow_login("claude", Settings())
    broker.handle("open", _open_payload(login=True, env={"CLAUDE_CODE_OAUTH_TOKEN": "from-guest"}))
    parent = broker.parent_runtime(())
    parent.open(SandboxSpec(lifetime_seconds=60, operation_key="candidate", login=True))
    parent.open(SandboxSpec(lifetime_seconds=60, operation_key="metric", private=True))
    proposer, candidate, metric = runtime.specs
    assert proposer.env["CLAUDE_CODE_OAUTH_TOKEN"] == "fake-token-1"
    assert proposer.mounts == (HostMount("/copies/claude-0-60", LOGIN_MOUNT),)
    assert candidate.env["CLAUDE_CODE_OAUTH_TOKEN"] == "fake-token-2"
    assert candidate.mounts == (HostMount("/copies/claude-1-60", LOGIN_MOUNT),)
    assert metric.mounts == ()
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in metric.env
    assert copies.made == ["/copies/claude-0-60", "/copies/claude-1-60"]
    broker.close()


def test_a_box_with_no_login_gets_no_mount_and_no_login_hosts(copies: _FakeCopies) -> None:
    """Keep a box that does not ask for the login as it was, also when the run allows one."""
    runtime = FakeRuntime()
    broker = SandboxBroker(runtime, image=IMAGE, max_lifetime_seconds=120)
    broker.allow_login("antigravity", Settings())
    broker.handle("open", _open_payload())
    broker.parent_runtime(()).open(SandboxSpec(lifetime_seconds=60, operation_key="metric", private=True))
    for spec in runtime.specs:
        assert spec.mounts == ()
        assert spec.allowed_hosts == ()
        assert spec.network_disabled is True
        assert "HOME" not in spec.env
    assert copies.made == []


def test_a_login_box_is_refused_when_the_run_allows_no_login(copies: _FakeCopies) -> None:
    """Refuse a guest's or the parent's login box before anything opens, and refuse a flag that is not a bool."""
    runtime = FakeRuntime()
    broker = SandboxBroker(runtime, image=IMAGE, max_lifetime_seconds=120)
    with pytest.raises(ServiceError, match="CLI login"):
        broker.handle("open", _open_payload(login=True))
    with pytest.raises(ServiceError, match="CLI login"):
        broker.parent_runtime(()).open(SandboxSpec(lifetime_seconds=60, operation_key="k", login=True))
    broker.allow_login("antigravity", Settings())
    with pytest.raises(ServiceError, match="true or false"):
        broker.handle("open", _open_payload(login="yes"))
    assert runtime.specs == []
    assert copies.made == []


def test_a_parent_candidate_box_mounts_the_login_and_a_failed_open_deletes_the_copy(copies: _FakeCopies) -> None:
    """Give a parent box that asks for the login its copy, and delete the copy when the box does not open."""
    runtime = FakeRuntime()
    broker = SandboxBroker(runtime, image=IMAGE, max_lifetime_seconds=120)
    broker.allow_login("antigravity", Settings())
    parent = broker.parent_runtime(())
    box = parent.open(SandboxSpec(lifetime_seconds=60, operation_key="candidate", login=True))
    assert runtime.specs[0].mounts == (HostMount("/copies/antigravity-0-60", LOGIN_MOUNT),)
    assert set(runtime.specs[0].allowed_hosts) == set(VENDORS["antigravity"].login_hosts)
    box.close()
    assert copies.deleted == ["/copies/antigravity-0-60"]

    def refuse(spec: SandboxSpec) -> FakeSession:
        """Refuse every box, as a provider with no capacity does.

        Args:
            spec: The box's spec.

        Raises:
            ServiceError: Always.
        """
        raise ServiceError("no box")

    runtime.open = refuse  # type: ignore[method-assign]
    with pytest.raises(ServiceError, match="no box"):
        parent.open(SandboxSpec(lifetime_seconds=60, operation_key="candidate-2", login=True))
    assert copies.deleted == ["/copies/antigravity-0-60", "/copies/antigravity-1-60"]


def test_the_remote_runtime_sends_the_login_flag() -> None:
    """Send the box's login flag to the broker, which alone resolves it."""
    sent: list[dict[str, Any]] = []
    runtime = RemoteSandboxRuntime.__new__(RemoteSandboxRuntime)

    def request(action: str, payload: Mapping[str, Any], **_: Any) -> dict[str, Any]:
        """Record what the runtime sends, and answer with one box.

        Args:
            action: The broker action.
            payload: What the runtime sends.
            **_: Unused request options.

        Returns:
            The opened box's handle.
        """
        sent.append(dict(payload))
        return {"sandbox_id": "box"}

    runtime._request = request  # type: ignore[method-assign]
    runtime.open(SandboxSpec(lifetime_seconds=60, login=True))
    runtime.open(SandboxSpec(lifetime_seconds=60))
    assert [payload["spec"]["login"] for payload in sent] == [True, False]


def test_a_login_box_refuses_the_gateway_key(copies: _FakeCopies) -> None:
    """Refuse the gateway key in a login box's env and in its commands; a box with no login keeps it (SKY-1217)."""
    runtime = FakeRuntime()
    broker = SandboxBroker(runtime, image=IMAGE, max_lifetime_seconds=120)
    broker.allow_login("antigravity", Settings())
    with pytest.raises(ServiceError, match="gateway key"):
        broker.handle("open", _open_payload(login=True, env={ENV_API_KEY: "route-key"}))
    assert runtime.specs == []
    login = broker.handle("open", _open_payload(login=True))
    with pytest.raises(ServiceError, match="gateway key"):
        broker.run({**login, "command": "echo hi", "env": {ENV_API_KEY: "route-key"}})
    assert broker.run({**login, "command": "echo hi", "env": {"A": "1"}}).exit_code == 0
    plain = broker.handle("open", {"request_id": "two", "spec": {"lifetime_seconds": 60, "env": {ENV_API_KEY: "k"}}})
    assert broker.run({**plain, "command": "echo hi", "env": {ENV_API_KEY: "k"}}).exit_code == 0
    broker.close()


def test_a_login_copy_that_fails_opens_no_box(copies: _FakeCopies, monkeypatch: pytest.MonkeyPatch) -> None:
    """Open no box when the login copy cannot be made.

    Args:
        copies: The fake login copies.
        monkeypatch: Replaces the copy with one that fails.
    """

    @contextlib.asynccontextmanager
    async def broken(cli: str, settings: Settings, *, lifetime_seconds: float = 0.0) -> Any:
        """Fail before the copy exists, as a full disk does.

        Args:
            cli: The vendor CLI.
            settings: Unused.
            lifetime_seconds: Unused.

        Raises:
            OSError: Always.

        Yields:
            Nothing.
        """
        raise OSError("no space")
        yield

    monkeypatch.setattr(sandbox_broker, "run_copy", broken)
    runtime = FakeRuntime()
    broker = SandboxBroker(runtime, image=IMAGE, max_lifetime_seconds=120)
    broker.allow_login("antigravity", Settings())
    with pytest.raises(OSError, match="no space"):
        broker.handle("open", _open_payload(login=True))
    assert runtime.specs == []


def test_a_login_box_whose_close_fails_still_deletes_its_copy(copies: _FakeCopies) -> None:
    """Delete the login copy also when the box's close raises, and keep the close error."""
    runtime = FakeRuntime()
    broker = SandboxBroker(runtime, image=IMAGE, max_lifetime_seconds=120)
    broker.allow_login("antigravity", Settings())
    box = broker.parent_runtime(()).open(SandboxSpec(lifetime_seconds=60, operation_key="candidate", login=True))
    runtime.sessions[0].fail_close = True
    with pytest.raises(UsagePendingError):
        box.close()
    assert copies.deleted == ["/copies/antigravity-0-60"]


def test_a_login_box_gives_its_user_an_own_copy_of_the_login_before_any_command(copies: _FakeCopies) -> None:
    """Copy the mounted login to the guest home as root, owned by the box user, who runs the CLI and the entry.

    The mount keeps the host's owner and mode 0700, so only a copy that the box user owns lets it read the
    login (SKY-1217). A metric box mounts and copies nothing.
    """
    runtime = FakeRuntime()
    broker = SandboxBroker(runtime, image=IMAGE, max_lifetime_seconds=120)
    broker.allow_login("antigravity", Settings())
    parent = broker.parent_runtime(())
    parent.open(SandboxSpec(lifetime_seconds=60, operation_key="candidate", login=True))
    parent.open(SandboxSpec(lifetime_seconds=60, operation_key="metric", private=True))

    assert runtime.specs[0].mounts == (HostMount("/copies/antigravity-0-60", LOGIN_MOUNT),)
    assert runtime.sessions[0].root_commands == [
        sandbox_broker._login_copy_command(GUEST_HOME, LOGIN_MOUNT, "1001", "1002")
    ]
    assert runtime.specs[1].mounts == ()
    assert runtime.sessions[1].root_commands == []
    broker.close()


@pytest.mark.parametrize(
    ("ids", "copy_exit", "error"),
    [
        ("root\n", 0, "did not name its user"),
        ("\u0661\u0660\n1002\n", 0, "did not name its user"),
        ("1001\n1002\n", 1, "could not copy the CLI login"),
        ("1001\n1002\n", 3, f"keeps files in {GUEST_HOME}. A CLI subscription needs that folder empty or missing"),
    ],
    ids=["no-user", "not-ascii", "copy-fails", "home-in-use"],
)
def test_a_login_box_that_cannot_own_its_login_closes_and_deletes_the_copy(
    copies: _FakeCopies, ids: str, copy_exit: int, error: str
) -> None:
    """Close the box and delete the copy when the box names no user, keeps files in its home, or the copy fails.

    Args:
        copies: The fake login copies.
        ids: What ``id -u && id -g`` prints.
        copy_exit: The root copy's exit code.
        error: The refusal's message.
    """

    class Session(FakeSession):
        """Answer the user ids and the root copy as the test asks."""

        def run(self, command: str, **kwargs: Any) -> CommandResult:
            """Answer the ids command and the root copy with the test's values.

            Args:
                command: The command.
                **kwargs: The run options.

            Returns:
                The test's result.
            """
            if kwargs.get("sudo"):
                return CommandResult(exit_code=copy_exit)
            return CommandResult(exit_code=0, stdout=ids)

    runtime = FakeRuntime()
    sessions: list[Session] = []

    def open_box(spec: SandboxSpec) -> Session:
        """Open one test box.

        Args:
            spec: The box's spec.

        Returns:
            The box.
        """
        sessions.append(Session())
        return sessions[-1]

    runtime.open = open_box  # type: ignore[method-assign]
    broker = SandboxBroker(runtime, image=IMAGE, max_lifetime_seconds=120)
    broker.allow_login("antigravity", Settings())
    with pytest.raises(ServiceError, match=re.escape(error)):
        broker.parent_runtime(()).open(SandboxSpec(lifetime_seconds=60, operation_key="candidate", login=True))
    assert sessions[0].close_calls == 1
    assert copies.deleted == ["/copies/antigravity-0-60"]


@pytest.mark.parametrize("home_state", ["missing", "empty", "not-empty", "symlink"])
def test_the_login_copy_command_refuses_a_home_with_files_and_fills_an_empty_one(
    tmp_path: Path, home_state: str
) -> None:
    """Run the real copy command: a home with files stays as it is, and an empty or missing one gets the login.

    A symlink at the home goes away and its target stays, so an image cannot point the root copy elsewhere.

    Args:
        tmp_path: Pytest's temporary folder.
        home_state: What the image has at the home.
    """
    mount, home, elsewhere = tmp_path / "mount", tmp_path / "home", tmp_path / "elsewhere"
    (mount / ".local" / "bin").mkdir(parents=True)
    (mount / ".local" / "bin" / "agy").write_text("cli")
    elsewhere.mkdir()
    (elsewhere / "tool").write_text("image")
    if home_state == "empty":
        home.mkdir()
    elif home_state == "not-empty":
        home.mkdir()
        (home / "tool").write_text("image")
    elif home_state == "symlink":
        home.symlink_to(elsewhere)
    command = sandbox_broker._login_copy_command(str(home), str(mount), str(os.getuid()), str(os.getgid()))

    result = subprocess.run(["sh", "-c", command], check=False)

    if home_state == "not-empty":
        assert result.returncode == sandbox_broker._HOME_IN_USE
        assert sorted(path.name for path in home.iterdir()) == ["tool"]
    else:
        assert result.returncode == 0
        assert not home.is_symlink()
        assert (home / ".local" / "bin" / "agy").read_text() == "cli"
        assert sorted(path.name for path in home.iterdir()) == [".local"]
    assert (elsewhere / "tool").read_text() == "image"


def test_a_user_image_login_box_keeps_the_image_path_first_and_adds_the_login_bin_last(copies: _FakeCopies) -> None:
    """Keep a user image's own PATH, add the copy's bin folder after it in each box user command, and not as root."""
    runtime = FakeRuntime()
    broker = SandboxBroker(runtime, image=IMAGE, max_lifetime_seconds=120)
    broker.allow_login("antigravity", Settings())
    box = broker.parent_runtime(()).open(
        SandboxSpec(lifetime_seconds=60, operation_key="candidate", login=True, user_image=UserImage("user@sha256:b"))
    )
    skynet_image = broker.parent_runtime(()).open(SandboxSpec(lifetime_seconds=60, operation_key="k", login=True))
    assert runtime.specs[0].env == {"HOME": GUEST_HOME}
    assert runtime.specs[1].env["HOME"] == GUEST_HOME
    login_bin = f'export PATH="${{PATH:+$PATH:}}{GUEST_HOME}/.local/bin"\n'
    assert box.run("agy --version").stdout == f"{login_bin}agy --version"
    box.run("supervise", sudo=True)
    assert len(runtime.sessions[0].root_commands) == 2
    assert runtime.sessions[0].root_commands[0] == sandbox_broker._login_copy_command(
        GUEST_HOME, LOGIN_MOUNT, "1001", "1002"
    )
    assert runtime.sessions[0].root_commands[1] == "supervise"
    assert skynet_image.run("agy --version").stdout == "agy --version"
    broker.close()


def test_the_login_path_starts_with_the_box_image_path() -> None:
    """Keep the login box PATH the same as the PATH that backend/Dockerfile sets on the box image."""
    dockerfile = (Path(__file__).resolve().parents[5] / "Dockerfile").read_text()
    assert f'ENV PATH="{sandbox_broker._IMAGE_PATH_PREFIX}:$PATH"' in dockerfile
    assert "\nFROM docker.io/python:3.12.15-slim\n" in dockerfile
    assert sandbox_broker._LOGIN_PATH.startswith(f"{sandbox_broker._IMAGE_PATH_PREFIX}:/usr/local/bin:")
