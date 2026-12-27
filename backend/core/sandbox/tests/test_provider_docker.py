"""Tests for the async Docker sandbox provider.

The unit tests replace the Docker CLI call. The integration tests run real
containers and skip when Docker or the local image is missing; they never
pull an image. Every container and network that they create carries a label
that is unique to this test process, and a module finalizer removes them.
"""

from __future__ import annotations

import asyncio
import base64
import importlib
import io
import json
import subprocess
import sys
import tarfile
import time
import uuid
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

from core.sandbox import egress_record
from core.sandbox.capabilities import SandboxSpecError
from core.sandbox.environment import JOB_TAG, NetworkPolicy
from core.sandbox.errors import SandboxInfraError
from core.sandbox.factory import PROVIDERS
from core.sandbox.providers import apple_container as apple_provider
from core.sandbox.providers import docker as docker_provider
from core.sandbox.providers.apple_container import AppleContainerEnvironment
from core.sandbox.providers.docker import (
    EXEC_STATE_DIR,
    DockerEnvironment,
    _CliResult,
    _env_stream,
    _sandbox_path,
    digest_image,
    registry_host,
)
from core.sandbox.resources import ResourceMode, ResourceRequest, SandboxSpec
from core.sandbox.tests.test_environment import SandboxEnvironmentContract
from core.sandbox.transfer import UnsafeArchiveError
from core.service_gateway.agents.command_groups import process_alive
from core.storage.models import Base
from core.storage.run_call_store import SECRET_MASK, PostgresRunCallStore
from core.worker.scoped_relay import CallRecorder

BASE_IMAGE = "ubuntu:24.04"
PROXY_IMAGE_REPOSITORY = "skynet-local-sandbox"
TEST_LABEL = "skynet.test.sky413"
TEST_RUN = uuid.uuid4().hex
TEST_TAGS = {TEST_LABEL: TEST_RUN}
PROXY_PROBE = (
    "import http.client, os, urllib.parse\n"
    "proxy = urllib.parse.urlparse(os.environ['HTTPS_PROXY'])\n"
    "connection = http.client.HTTPConnection(proxy.hostname, proxy.port, timeout=10)\n"
    "connection.request('CONNECT', 'example.org:443')\n"
    "print(connection.getresponse().status)\n"
)
DIRECT_PROBE = (
    "import socket\n"
    "try:\n"
    "    socket.create_connection(('1.1.1.1', 443), timeout=3).close()\n"
    "    print('open')\n"
    "except OSError:\n"
    "    print('blocked')\n"
)


def _cli(*args: str) -> subprocess.CompletedProcess[str]:
    """Run the Docker CLI synchronously for test setup and checks.

    Args:
        *args: The CLI arguments.

    Returns:
        The finished process; a missing CLI gives exit code 127.
    """
    try:
        return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=60, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return subprocess.CompletedProcess(args, 127, "", "")


def _local_image(repository: str) -> str | None:
    """Return the first local tag of an image repository, without a pull.

    Args:
        repository: The image repository, or ``repo:tag``.

    Returns:
        ``repo:tag``, or ``None`` when no such image is on this machine.
    """
    listed = _cli("images", repository, "--format", "{{.Repository}}:{{.Tag}}")
    tags = [line for line in listed.stdout.split() if not line.endswith(":<none>")]
    return tags[0] if listed.returncode == 0 and tags else None


DOCKER_UP = _cli("info", "--format", "{{.ServerVersion}}").returncode == 0
HAS_BASE_IMAGE = DOCKER_UP and _local_image(BASE_IMAGE) is not None
PROXY_IMAGE = _local_image(PROXY_IMAGE_REPOSITORY) if DOCKER_UP else None
needs_docker = pytest.mark.skipif(not HAS_BASE_IMAGE, reason=f"Docker or the local {BASE_IMAGE} image is missing.")
needs_proxy_image = pytest.mark.skipif(
    PROXY_IMAGE is None, reason=f"Docker or a local {PROXY_IMAGE_REPOSITORY} image with python3 is missing."
)


def _leftovers() -> tuple[list[str], list[str]]:
    """List the containers and networks that carry this run's label.

    Returns:
        The container ids and the network ids.
    """
    selector = f"label={TEST_LABEL}={TEST_RUN}"
    containers = _cli("ps", "-aq", "--filter", selector).stdout.split()
    networks = _cli("network", "ls", "-q", "--filter", selector).stdout.split()
    return containers, networks


def _wait_for_no_leftovers(seconds: float = 10) -> tuple[list[str], list[str]]:
    """Wait until no labelled container or network remains.

    ``docker rm -f`` returns before ``--rm`` cleanup of a container ends, so
    the check polls for a short time.

    Args:
        seconds: The time limit.

    Returns:
        The labelled containers and networks that remain at the end.
    """
    deadline = time.monotonic() + seconds
    while True:
        remaining = _leftovers()
        if remaining == ([], []) or time.monotonic() >= deadline:
            return remaining
        time.sleep(0.2)


@pytest.fixture(scope="module", autouse=True)
def _remove_test_resources() -> Iterator[None]:
    """Remove every labelled container and network after the module."""
    yield
    if not DOCKER_UP:
        return
    containers, networks = _leftovers()
    if containers:
        _cli("rm", "-f", *containers)
    for network in networks:
        _cli("network", "rm", network)


def _spec(**overrides: Any) -> SandboxSpec:
    """Return a small offline spec with the test label.

    Args:
        **overrides: Spec fields to replace.

    Returns:
        The spec.
    """
    fields: dict[str, Any] = {
        "lifetime_seconds": 300,
        "resources": ResourceRequest(cpus=1),
        "image": BASE_IMAGE,
        "network_disabled": True,
    }
    fields.update(overrides)
    tags: dict[str, str] = overrides.get("tags", {})
    fields["tags"] = {**TEST_TAGS, **tags}
    return SandboxSpec(**fields)


class _FakeDocker:
    """Record Docker CLI calls and answer them from a script."""

    def __init__(self, answers: dict[str, _CliResult] | None = None) -> None:
        """Keep the scripted answers.

        Args:
            answers: Maps a space-joined argument prefix to its answer.
        """
        self.calls: list[list[str]] = []
        self.answers = answers or {}

    async def __call__(
        self,
        docker_bin: str,
        args: Sequence[str],
        *,
        stdin: bytes | None = None,
        cli_seconds: float = 0,
        kill_on_cancel: bool = False,
    ) -> _CliResult:
        """Record one call and return the answer for the longest matching prefix.

        Args:
            docker_bin: The Docker CLI path.
            args: The CLI arguments.
            stdin: The stdin bytes.
            cli_seconds: The CLI time limit.
            kill_on_cancel: Whether a cancel kills the CLI at once.

        Returns:
            The scripted answer, or a success with no output.
        """
        del docker_bin, stdin, cli_seconds, kill_on_cancel
        self.calls.append(list(args))
        joined = " ".join(args)
        matches = [prefix for prefix in self.answers if joined.startswith(prefix)]
        if not matches:
            return _CliResult(0, b"", b"")
        return self.answers[max(matches, key=len)]


@pytest.fixture
def fake_docker(monkeypatch: pytest.MonkeyPatch) -> _FakeDocker:
    """Replace the Docker CLI call with a recorder.

    Args:
        monkeypatch: The pytest monkeypatch fixture.

    Returns:
        The recorder.
    """
    fake = _FakeDocker({"run": _CliResult(0, b"container-id\n", b"")})
    monkeypatch.setattr(docker_provider, "_docker", fake)
    return fake


def test_factory_keeps_docker_out_of_production() -> None:
    """Register the provider for development only."""
    entry = PROVIDERS["docker"]
    assert entry.production_allowed is False
    assert getattr(importlib.import_module(entry.module), entry.cls) is DockerEnvironment


def test_ready_marker_matches_the_proxy() -> None:
    """Wait for the same marker that the proxy prints."""
    proxy = importlib.import_module("core.service_gateway.optimization.blackbox.docker_egress_proxy")
    assert proxy.READY_MARKER == docker_provider.READY_MARKER


def test_rejects_open_egress() -> None:
    """Refuse a spec that neither disables the network nor lists hosts."""
    with pytest.raises(SandboxSpecError):
        DockerEnvironment(SandboxSpec(lifetime_seconds=60, image=BASE_IMAGE))


def test_rejects_a_spec_without_an_image() -> None:
    """Refuse a spec when neither the spec nor the provider names an image."""
    with pytest.raises(SandboxSpecError, match="image"):
        DockerEnvironment(SandboxSpec(lifetime_seconds=60, network_disabled=True))


def test_rejects_header_injection() -> None:
    """Refuse header injection, which the proxy cannot do."""
    with pytest.raises(SandboxSpecError):
        DockerEnvironment(
            SandboxSpec(
                lifetime_seconds=60,
                image=BASE_IMAGE,
                allowed_hosts=("api.example.com",),
                inject_headers={"api.example.com": {"/": {"X-Key": "value"}}},
            )
        )


def test_env_stream_rejects_nul() -> None:
    """Refuse an environment value that no process can receive."""
    assert _env_stream({"A": "1"}) == b"A=1\0"
    with pytest.raises(SandboxSpecError):
        _env_stream({"A": "x\0y"})


@pytest.mark.parametrize(
    ("path", "expected"),
    [("a.txt", "/workspace/a.txt"), ("sub/../b.txt", "/workspace/b.txt"), ("/tmp/x", "/tmp/x"), ("../etc", "/etc")],
)
def test_sandbox_path_resolves_relative_to_the_workspace(path: str, expected: str) -> None:
    """Resolve relative paths against the workspace and keep absolute ones.

    Args:
        path: The path to resolve.
        expected: The path in the box that the resolve must give.
    """
    assert _sandbox_path(path) == expected


@pytest.mark.parametrize("path", ["", "/", "..", "a\0b"])
def test_sandbox_path_rejects_empty_root_and_nul(path: str) -> None:
    """Refuse a path that names nothing or the root.

    Args:
        path: A path that names nothing, the root, or holds a NUL.
    """
    with pytest.raises(SandboxSpecError):
        _sandbox_path(path)


async def test_offline_start_runs_a_hardened_box(fake_docker: _FakeDocker) -> None:
    """Start an offline box with no network, the limits and the labels.

    Args:
        fake_docker: The Docker CLI recorder.
    """
    env = DockerEnvironment(_spec(name="My Box!", tags={JOB_TAG: "job-1"}))
    await env.start()
    (run,) = fake_docker.calls
    assert run[:2] == ["run", "-d"]
    assert run[run.index("--network") + 1] == "none"
    assert run[run.index("--cpus") + 1] == "1"
    assert run[run.index("--memory") + 1] == "2048m"
    for flag in ("--read-only", "--init", "--rm"):
        assert flag in run
    assert run[run.index("--cap-drop") + 1] == "ALL"
    env_names = [run[index + 1].split("=", 1)[0] for index, item in enumerate(run) if item == "-e"]
    assert "HOME" in env_names
    assert "TMPDIR" not in env_names
    labels = {run[index + 1] for index, item in enumerate(run) if item == "--label"}
    assert {"skynet=blackbox", "skynet.job=job-1", "skynet_job=job-1", f"{TEST_LABEL}={TEST_RUN}"} <= labels
    assert env.container_name is not None
    assert env.container_name.startswith("my-box-")
    assert run[-2:] == [BASE_IMAGE, "300"]


async def test_tags_cannot_replace_the_sweep_labels(fake_docker: _FakeDocker) -> None:
    """Keep the sandbox and job labels, and drop a role tag, whatever the tags say.

    Args:
        fake_docker: The Docker CLI recorder.
    """
    tags = {"skynet": "other", "skynet.job": "other", "skynet.role": "egress", JOB_TAG: "job-1"}
    await DockerEnvironment(_spec(tags=tags)).start()
    (run,) = fake_docker.calls
    labels = {run[index + 1] for index, item in enumerate(run) if item == "--label"}
    assert {"skynet=blackbox", "skynet.job=job-1"} <= labels
    assert not any(label.startswith("skynet.role=") for label in labels)


async def test_a_job_label_tag_without_a_job_is_dropped(fake_docker: _FakeDocker) -> None:
    """Put a box in no job when only a raw job label tag names one.

    Args:
        fake_docker: The Docker CLI recorder.
    """
    await DockerEnvironment(_spec(tags={"skynet.job": "other"})).start()
    (run,) = fake_docker.calls
    labels = {run[index + 1] for index, item in enumerate(run) if item == "--label"}
    assert not any(label.startswith("skynet.job=") for label in labels)


async def test_ignore_mode_sets_no_limits(fake_docker: _FakeDocker) -> None:
    """Pass no CPU or memory limit when the resource mode is IGNORE.

    Args:
        fake_docker: The Docker CLI recorder.
    """
    await DockerEnvironment(_spec(resources=ResourceRequest(cpus=3, mode=ResourceMode.IGNORE))).start()
    (run,) = fake_docker.calls
    assert "--cpus" not in run
    assert "--memory" not in run


async def test_allowlist_start_opens_the_proxy_first(fake_docker: _FakeDocker) -> None:
    """Create the internal network and the proxy before the box.

    Args:
        fake_docker: The Docker CLI recorder.
    """
    fake_docker.answers["logs"] = _CliResult(0, docker_provider.READY_MARKER.encode(), b"")
    env = DockerEnvironment(_spec(network_disabled=False, allowed_hosts=("b.example.com", "a.example.com")))
    await env.start()
    commands = [call[:2] for call in fake_docker.calls]
    assert commands == [
        ["network", "create"],
        ["run", "-d"],
        ["network", "connect"],
        ["logs", f"{env.container_name}-egress"],
        ["run", "-d"],
    ]
    assert "--internal" in fake_docker.calls[0]
    create = fake_docker.calls[0]
    assert create[create.index("-o") + 1] == "com.docker.network.bridge.inhibit_ipv4=true"
    proxy_run = fake_docker.calls[1]
    assert proxy_run[proxy_run.index("--user") + 1] == "65534:65534"
    assert proxy_run[-2:] == ["a.example.com", "b.example.com"]
    box_run = fake_docker.calls[-1]
    for run in (proxy_run, box_run):
        assert run[run.index("--pull") + 1] == "never"
    assert box_run[box_run.index("--network") + 1] == f"{env.container_name}-net"


def _proxy_line(host: str, started_at: str, **fields: Any) -> str:
    """Return one request line as the egress proxy prints it.

    Args:
        host: The requested host.
        started_at: The request's UTC start time.
        **fields: The other fields of the line.

    Returns:
        The JSON line.
    """
    return json.dumps({"event": "skynet-egress-call", "host": host, "started_at": started_at, **fields})


def _run_record() -> tuple[PostgresRunCallStore, CallRecorder]:
    """Return a run-call store on a fresh in-memory schema and a run recorder that writes to it.

    Returns:
        The store and the recorder of run ``job-1``.
    """
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    store = PostgresRunCallStore(engine)
    return store, CallRecorder(store, "job-1", "cand-1", "solver")


_BOX_VALUE = "route-value-for-tests"
_PROXY_LOG = "\n".join(
    [
        docker_provider.READY_MARKER,
        _proxy_line(
            "pypi.org",
            "2026-11-11T10:00:02.000+00:00",
            port=443,
            status="ok",
            code=200,
            reason=None,
            bytes_sent=10,
            bytes_received=20,
            duration_ms=5,
        ),
        "not a call line",
        _proxy_line(
            f"{_BOX_VALUE}.example.com",
            "2026-11-11T10:00:01.000+00:00",
            port=443,
            status="refused",
            code=403,
            reason="host or port is not allowed",
            bytes_sent=0,
            bytes_received=0,
            duration_ms=1,
        ),
    ]
).encode()


def test_call_event_matches_the_proxy() -> None:
    """Read the same event name that the proxy prints."""
    proxy = importlib.import_module("core.service_gateway.optimization.blackbox.docker_egress_proxy")
    assert proxy.CALL_EVENT == egress_record.CALL_EVENT


async def test_stop_records_each_proxy_request_in_start_order(fake_docker: _FakeDocker) -> None:
    """Write one masked egress row for each proxy request before the proxy goes away (SKY-634).

    Args:
        fake_docker: The Docker CLI recorder, which answers with the proxy log.
    """
    fake_docker.answers["logs"] = _CliResult(0, _PROXY_LOG, b"")
    store, recorder = _run_record()
    spec = _spec(network_disabled=False, allowed_hosts=("pypi.org",), env={"ASCENT_MODEL_KEY": _BOX_VALUE, "FLAG": "1"})
    env = DockerEnvironment(spec, recorder=recorder)
    await env.start()
    await env.stop()

    calls = store.list_calls("job-1", "cand-1")
    assert [(call["kind"], call["status"]) for call in calls] == [("egress", "refused"), ("egress", "ok")]
    refused, ok = calls
    assert refused["target"] == f"{SECRET_MASK}.example.com"
    assert refused["failure_reason"] == "host or port is not allowed"
    assert ok["target"] == "pypi.org"
    assert ok["started_at"].startswith("2026-11-11T10:00:02")
    assert ok["duration_ms"] == 5
    assert ok["failure_reason"] is None
    # A short env value such as "1" is not a secret, so the byte counts stay readable.
    assert json.loads(ok["request"]) == {"port": 443, "bytes_sent": 10}
    assert json.loads(ok["response"]) == {"code": 200, "bytes_received": 20}
    proxy = f"{env.container_name}-egress"
    # The read takes only the end of the log, so a flood of requests cannot flood the worker.
    read = ["logs", "--tail", str(egress_record.LOG_LINES), proxy]
    assert fake_docker.calls.index(read) < fake_docker.calls.index(["rm", "-f", proxy])


async def test_the_box_cap_spans_proxy_restarts(fake_docker: _FakeDocker, monkeypatch: pytest.MonkeyPatch) -> None:
    """Count the rows of every proxy of one box against the box cap, then write one summary row.

    Args:
        fake_docker: The Docker CLI recorder.
        monkeypatch: The pytest monkeypatch fixture.
    """
    monkeypatch.setattr(egress_record, "BOX_ROWS", 3)
    fake_docker.answers["logs"] = _CliResult(0, _PROXY_LOG, b"")
    store, recorder = _run_record()
    env = DockerEnvironment(_spec(network_disabled=False, allowed_hosts=("pypi.org",)), recorder=recorder)
    await env.start()
    fake_docker.answers["inspect"] = _CliResult(0, json.dumps({f"{env.container_name}-net": {}}).encode(), b"")
    await env.set_network_policy(NetworkPolicy(allowed_hosts=("b.example.com",)))
    await env.stop()
    calls = store.list_calls("job-1", "cand-1")
    assert [call["status"] for call in calls] == ["refused", "ok", "refused", egress_record.TRUNCATED_STATUS]
    assert calls[-1]["failure_reason"] == "1 further requests not recorded"


async def test_a_proxy_restart_records_the_old_proxy_requests(fake_docker: _FakeDocker) -> None:
    """Write the old proxy's requests before a new allowlist replaces it.

    Args:
        fake_docker: The Docker CLI recorder.
    """
    fake_docker.answers["logs"] = _CliResult(0, _PROXY_LOG, b"")
    store, recorder = _run_record()
    env = DockerEnvironment(_spec(network_disabled=False, allowed_hosts=("pypi.org",)), recorder=recorder)
    await env.start()
    fake_docker.answers["inspect"] = _CliResult(0, json.dumps({f"{env.container_name}-net": {}}).encode(), b"")
    await env.set_network_policy(NetworkPolicy(allowed_hosts=("b.example.com",)))
    assert [call["target"] for call in store.list_calls("job-1", "cand-1")] == [
        f"{_BOX_VALUE}.example.com",
        "pypi.org",
    ]


async def test_an_unreadable_proxy_log_records_nothing(fake_docker: _FakeDocker) -> None:
    """Skip the record, and still remove the proxy, when its log cannot be read.

    Args:
        fake_docker: The Docker CLI recorder.
    """
    fake_docker.answers["logs"] = _CliResult(0, docker_provider.READY_MARKER.encode(), b"")
    store, recorder = _run_record()
    env = DockerEnvironment(_spec(network_disabled=False, allowed_hosts=("pypi.org",)), recorder=recorder)
    await env.start()
    fake_docker.answers["logs"] = _CliResult(1, b"", b"No such container")
    await env.stop()
    assert store.list_calls("job-1", "cand-1") == []
    assert ["rm", "-f", f"{env.container_name}-egress"] in fake_docker.calls


async def test_an_offline_box_reads_no_proxy_log(fake_docker: _FakeDocker) -> None:
    """Read no log for a box that never had a proxy.

    Args:
        fake_docker: The Docker CLI recorder.
    """
    _, recorder = _run_record()
    env = DockerEnvironment(_spec(), recorder=recorder)
    await env.start()
    await env.stop()
    assert not any(call[0] == "logs" for call in fake_docker.calls)


async def test_offline_box_never_pulls_its_image(fake_docker: _FakeDocker) -> None:
    """Start the box only from a local image, so a pull cannot outlive the CLI timeout.

    Args:
        fake_docker: The Docker CLI recorder.
    """
    await DockerEnvironment(_spec()).start()
    (run,) = fake_docker.calls
    assert run[run.index("--pull") + 1] == "never"


USER_IMAGE = "ghcr.io/acme/repo@sha256:" + "e" * 64


def _missing_image(fake: _FakeDocker) -> None:
    """Make ``docker image inspect`` report that the user image is not on this machine.

    Args:
        fake: The Docker CLI recorder.
    """
    fake.answers["image inspect"] = _CliResult(1, b"", b"Error: No such image\n")


async def test_a_missing_digest_image_is_pulled_before_the_box_runs(fake_docker: _FakeDocker) -> None:
    """Check that a user image pinned by digest is pulled first, and ``docker run`` still never pulls.

    Args:
        fake_docker: The Docker CLI recorder.
    """
    _missing_image(fake_docker)
    await DockerEnvironment(_spec(image=USER_IMAGE)).start()
    inspect, pull, run = fake_docker.calls
    assert inspect[:2] == ["image", "inspect"]
    assert pull == ["pull", USER_IMAGE]
    assert run[run.index("--pull") + 1] == "never"
    assert run[-2] == USER_IMAGE


async def test_a_present_digest_image_is_not_pulled(fake_docker: _FakeDocker) -> None:
    """Check that a digest image already on this machine starts with no pull.

    Args:
        fake_docker: The Docker CLI recorder.
    """
    await DockerEnvironment(_spec(image=USER_IMAGE)).start()
    assert [call[0] for call in fake_docker.calls] == ["image", "run"]


@pytest.mark.parametrize("image", [BASE_IMAGE, "sha256:" + "e" * 64])
async def test_a_tagged_or_local_image_is_never_pulled(fake_docker: _FakeDocker, image: str) -> None:
    """Check that a mutable tag or a local image id never reaches ``docker pull``.

    Args:
        fake_docker: The Docker CLI recorder.
        image: The image of the box.
    """
    _missing_image(fake_docker)
    await DockerEnvironment(_spec(image=image)).start()
    assert [call[0] for call in fake_docker.calls] == ["run"]


async def test_pull_credentials_stay_in_a_private_config(
    fake_docker: _FakeDocker, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check that the credentials reach the pull only through its own config file, never the argv.

    Args:
        fake_docker: The Docker CLI recorder.
        monkeypatch: The pytest monkeypatch fixture.
    """
    _missing_image(fake_docker)
    fake_docker.answers["context inspect"] = _CliResult(0, b"unix:///var/run/docker.sock\n", b"")
    configs: list[dict[str, Any]] = []

    async def docker(docker_bin: str, args: Sequence[str], **kwargs: Any) -> _CliResult:
        """Read the pull's config while it exists, then answer as the recorder.

        Args:
            docker_bin: The Docker CLI path.
            args: The CLI arguments.
            **kwargs: The other call options.

        Returns:
            The recorder's answer.
        """
        if "pull" in args:
            folder = args[list(args).index("--config") + 1]
            configs.append(json.loads((Path(folder) / "config.json").read_text()))
        return await fake_docker(docker_bin, args, **kwargs)

    monkeypatch.setattr(docker_provider, "_docker", docker)
    await DockerEnvironment(_spec(image=USER_IMAGE), pull_credentials=("reader", "s3cret")).start()
    pull = fake_docker.calls[2]
    assert pull[:4] == ["--config", pull[1], "-H", "unix:///var/run/docker.sock"]
    assert pull[4:] == ["pull", USER_IMAGE]
    assert not await asyncio.to_thread(Path(pull[1]).exists)
    assert all("s3cret" not in " ".join(call) for call in fake_docker.calls)
    auth = base64.b64encode(b"reader:s3cret").decode()
    assert configs == [{"auths": {"ghcr.io": {"auth": auth}}}]


async def test_a_failed_pull_fails_the_start_before_any_box(fake_docker: _FakeDocker) -> None:
    """Check that a failed pull raises a clear error and starts no box.

    Args:
        fake_docker: The Docker CLI recorder.
    """
    _missing_image(fake_docker)
    fake_docker.answers["pull"] = _CliResult(1, b"", b"denied: requested access to the resource is denied\n")
    with pytest.raises(SandboxInfraError, match=r"Could not pull the image .*denied"):
        await DockerEnvironment(_spec(image=USER_IMAGE)).start()
    assert [call[0] for call in fake_docker.calls] == ["image", "pull"]


@pytest.mark.parametrize(
    ("image", "docker_key", "apple_host"),
    [
        (USER_IMAGE, "ghcr.io", "ghcr.io"),
        ("localhost:5000/repo@sha256:" + "e" * 64, "localhost:5000", "localhost:5000"),
        ("acme/repo@sha256:" + "e" * 64, "https://index.docker.io/v1/", "docker.io"),
        ("ubuntu@sha256:" + "e" * 64, "https://index.docker.io/v1/", "docker.io"),
        ("docker.io/acme/repo@sha256:" + "e" * 64, "https://index.docker.io/v1/", "docker.io"),
        ("index.docker.io/acme/repo@sha256:" + "e" * 64, "https://index.docker.io/v1/", "docker.io"),
        ("registry-1.docker.io/acme/repo@sha256:" + "e" * 64, "https://index.docker.io/v1/", "docker.io"),
    ],
)
def test_the_registry_host_of_an_image(image: str, docker_key: str, apple_host: str) -> None:
    """Check the registry each CLI reads the pull credentials for.

    Args:
        image: The image reference.
        docker_key: Docker's ``auths`` key.
        apple_host: The ``container registry login`` server.
    """
    assert docker_provider._auth_key(image) == docker_key
    assert registry_host(image) == apple_host


@pytest.mark.parametrize(
    "image",
    [
        "--config=/x@sha256:" + "e" * 64,
        "user:pass@ghcr.io/acme/img@sha256:" + "e" * 64,
        "ghcr.io/acme/img@sha256:" + "E" * 64,
        "ghcr.io/Acme/img@sha256:" + "e" * 64,
        "ghcr.io/acme/img:tag@sha256:" + "e" * 64,
        "ghcr.io/acme/img@sha256:" + "e" * 63,
        "ghcr.io/acme/img @sha256:" + "e" * 64,
    ],
)
def test_a_reference_outside_the_strict_digest_grammar_is_refused(image: str) -> None:
    """Check that a CLI option, user info, or a loose name is never a digest image.

    Args:
        image: The image reference.
    """
    assert not digest_image(image)


@pytest.mark.parametrize("image", [USER_IMAGE, "ubuntu@sha256:" + "e" * 64, "Host.io:5000/a_b/c-d@sha256:" + "e" * 64])
def test_a_strict_digest_reference_is_accepted(image: str) -> None:
    """Check that a normal digest reference, with or without a host, is a digest image.

    Args:
        image: The image reference.
    """
    assert digest_image(image)


async def test_a_pull_past_its_limit_names_the_subcommand() -> None:
    """Check that the time-out of a pull after a global option names ``pull``, not the option."""
    # ``-c`` is Docker's context option and Python's code option, so Python is a slow Docker CLI on each system.
    args = ["-c", "import time; time.sleep(60)", "pull", USER_IMAGE]
    with pytest.raises(SandboxInfraError, match=r"^docker pull did not finish"):
        await docker_provider._docker(sys.executable, args, cli_seconds=0.2, kill_on_cancel=True)


@pytest.mark.parametrize(
    ("args", "subcommand"),
    [
        (["pull", USER_IMAGE], "pull"),
        (["--config", "/tmp/x", "-H", "unix:///s", "pull", USER_IMAGE], "pull"),
        (["--config=/tmp/x", "image", "inspect"], "image"),
        (["--debug"], ""),
    ],
)
def test_the_subcommand_of_a_docker_call(args: list[str], subcommand: str) -> None:
    """Check that the subcommand skips global options and their values.

    Args:
        args: The CLI arguments.
        subcommand: The expected subcommand.
    """
    assert docker_provider._subcommand(args) == subcommand


async def test_a_cancel_kills_the_pull_at_once(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Check that a cancel during a slow pull kills the Docker CLI and starts no box.

    The program is Python itself. It gets the subcommand first and so runs the file of that name.

    Args:
        monkeypatch: Pytest patch helper.
        tmp_path: The folder for the fake subcommands, which becomes the current folder.
    """
    pid_file = tmp_path / "pull.pid"
    calls = tmp_path / "calls"
    log = "import os, sys, time\nwith open('calls', 'a') as calls:\n    print(sys.argv[0], file=calls)\n"
    (tmp_path / "image").write_text(f"{log}sys.exit(1)\n")
    (tmp_path / "pull").write_text(
        f"{log}with open('pid', 'w') as pid:\n    pid.write(str(os.getpid()))\n"
        "os.replace('pid', 'pull.pid')\ntime.sleep(60)\n"
    )
    for later in ("network", "run", "rm"):
        (tmp_path / later).write_text(log)
    monkeypatch.chdir(tmp_path)
    start = asyncio.ensure_future(DockerEnvironment(_spec(image=USER_IMAGE), docker_bin=sys.executable).start())
    for _ in range(200):
        if await asyncio.to_thread(pid_file.exists):
            break
        await asyncio.sleep(0.05)
    assert await asyncio.to_thread(pid_file.exists)
    began = time.monotonic()
    start.cancel()
    with pytest.raises(asyncio.CancelledError):
        await start
    assert time.monotonic() - began < 10
    pid = int(await asyncio.to_thread(pid_file.read_text))
    # A Windows venv starts Python through a launcher, so the recorded child can end just after the CLI.
    for _ in range(200):
        if not process_alive(pid):
            break
        await asyncio.sleep(0.05)
    assert not process_alive(pid)
    assert (await asyncio.to_thread(calls.read_text)).split() == ["image", "pull"]


def _box_with_fake_cli(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, script: str) -> DockerEnvironment:
    """Return a started box whose ``docker exec`` runs a Python script, on each system.

    The program is Python itself. It gets the argument ``exec`` and so runs the file of that name.

    Args:
        monkeypatch: Pytest patch helper.
        tmp_path: The folder for the script, which becomes the current folder.
        script: The Python code of the fake.

    Returns:
        The box.
    """
    (tmp_path / "exec").write_text(script, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    box = DockerEnvironment(_spec(), docker_bin=sys.executable)
    box._name = "box"
    return box


# Longer than the 32,767 characters of a Windows command line, with text that a wrong quote or encoding breaks.
_LONG_COMMAND = "printf '%s' \"$TOKEN\"; printf ' %s' 'שלום \"\\'; : '" + "x" * 40_000 + "'"


@pytest.mark.windows
async def test_windows_sends_a_long_command_over_stdin(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Send the command and the environment on stdin, and keep the box flags on the command line.

    Args:
        monkeypatch: Pytest patch helper.
        tmp_path: The folder for the fake CLI.
    """
    monkeypatch.setattr(docker_provider, "IS_WINDOWS", True)
    box = _box_with_fake_cli(
        monkeypatch,
        tmp_path,
        "import json, sys\n"
        "records = sys.stdin.buffer.read().decode('utf-8').split('\\0')\n"
        "print(json.dumps([sys.argv[1:], records]))\n",
    )
    result = await box.exec(_LONG_COMMAND, env={"TOKEN": "secret"})
    argv, records = json.loads(result.stdout)
    assert records == [_LONG_COMMAND, "TOKEN=secret", ""]
    assert argv[:4] == ["-i", "-w", "/workspace", "box"]
    assert argv[-5:] == ["", "bash", "--noprofile", "--norc", "-c"]
    assert len(subprocess.list2cmdline(argv)) < 8_000
    assert "secret" not in " ".join(argv)


@pytest.mark.skipif(sys.platform == "win32", reason="runs the box scripts in the bash of this computer")
@pytest.mark.parametrize("windows", [True, False])
async def test_the_box_scripts_run_the_command(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, windows: bool) -> None:
    """Run the real loader and wrapper in bash, with the stream of each host system.

    Args:
        monkeypatch: Pytest patch helper.
        tmp_path: The folder for the fake CLI and the state files.
        windows: Whether the host is Windows.
    """
    monkeypatch.setattr(docker_provider, "IS_WINDOWS", windows)
    monkeypatch.setattr(docker_provider, "EXEC_STATE_DIR", str(tmp_path))
    box = _box_with_fake_cli(
        monkeypatch,
        tmp_path,
        "import os, sys\nargv = sys.argv[sys.argv.index('bash'):]\nos.execvp('bash', argv)\n",
    )
    result = await box.exec(_LONG_COMMAND + "; exit 7", env={"TOKEN": "two words"})
    assert (result.stdout, result.exit_code) == ('two words שלום "\\', 7), result.stderr


@pytest.mark.skipif(sys.platform == "win32", reason="runs the box script in the bash of this computer")
def test_a_cut_command_never_runs(tmp_path: Path) -> None:
    """Run nothing when the client dies before it sent the whole command.

    Args:
        tmp_path: The folder that the cut command writes to.
    """
    loader = ["bash", "--noprofile", "--norc", "-c", docker_provider._WINDOWS_ENV_LOADER, "skynet-env"]
    cut = subprocess.run([*loader, "bash", "-c"], input=b"touch ran", cwd=tmp_path, check=False)
    assert cut.returncode == 137
    assert list(tmp_path.iterdir()) == []


async def test_windows_refuses_a_nul_in_a_command(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Refuse a command that would read as two records.

    Args:
        monkeypatch: Pytest patch helper.
        tmp_path: The folder for the fake CLI.
    """
    monkeypatch.setattr(docker_provider, "IS_WINDOWS", True)
    box = _box_with_fake_cli(monkeypatch, tmp_path, "")
    with pytest.raises(SandboxSpecError, match="NUL"):
        await box.exec("true\0PATH=/evil")


@pytest.mark.windows
async def test_a_cancel_ends_the_cli_and_what_it_started(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Kill the CLI with its child on a cancel, so no helper process stays behind.

    Args:
        monkeypatch: Pytest patch helper.
        tmp_path: The folder for the fake CLI and the file that the child extends.
    """
    beats = tmp_path / "beats"
    child = (
        "import time\n"
        "for _ in range(600):\n"
        f"    with open({str(beats)!r}, 'a') as file:\n"
        "        file.write('x')\n"
        "    time.sleep(0.05)\n"
    )
    # Only the call for the command has ``-i``; the group kill in the box ends at once.
    box = _box_with_fake_cli(
        monkeypatch,
        tmp_path,
        f"import subprocess, sys\nif '-i' in sys.argv:\n    subprocess.run([sys.executable, '-c', {child!r}])\n",
    )
    command = asyncio.ensure_future(box.exec("sleep 60"))
    for _ in range(400):
        if await asyncio.to_thread(beats.exists):
            break
        await asyncio.sleep(0.05)
    assert await asyncio.to_thread(beats.exists)
    began = time.monotonic()
    command.cancel()
    with pytest.raises(asyncio.CancelledError):
        await command
    # The child holds the output pipes, so a cancel that leaves it alive waits for its 30 seconds.
    assert time.monotonic() - began < 15
    await asyncio.sleep(0.3)
    size = (await asyncio.to_thread(beats.stat)).st_size
    await asyncio.sleep(0.5)
    assert (await asyncio.to_thread(beats.stat)).st_size == size


async def test_apple_container_logs_in_over_stdin_before_the_pull(monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that the Apple provider sends the password only on stdin, and a failed login stops the start.

    Args:
        monkeypatch: The pytest monkeypatch fixture.
    """
    calls: list[tuple[list[str], bytes | None]] = []

    async def cli(container_bin: str, args: Sequence[str], *, stdin: bytes | None = None, **_kwargs: Any) -> Any:
        """Record the call and refuse the login.

        Args:
            container_bin: The CLI path.
            args: The CLI arguments.
            stdin: The stdin bytes.
            **_kwargs: Unused.

        Returns:
            A failed CLI result.
        """
        del container_bin
        calls.append((list(args), stdin))
        return apple_provider._CliResult(1, b"", b"Error: unauthorized\n")

    monkeypatch.setattr(apple_provider, "_cli", cli)
    env = AppleContainerEnvironment(
        _spec(image=USER_IMAGE, network_disabled=True),
        container_bin="container",
        pull_credentials=("reader", "s3cret"),
    )
    with pytest.raises(SandboxInfraError, match="could not log in"):
        await env.start()
    ((args, stdin),) = calls
    assert args == ["registry", "login", "--username", "reader", "--password-stdin", "ghcr.io"]
    assert stdin == b"s3cret"


async def test_apple_container_pulls_after_a_successful_login(monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that a successful login comes before the pull, and both can be killed at once on a cancel.

    Args:
        monkeypatch: The pytest monkeypatch fixture.
    """
    calls: list[tuple[list[str], bytes | None, bool]] = []

    async def cli(
        container_bin: str,
        args: Sequence[str],
        *,
        stdin: bytes | None = None,
        kill_on_cancel: bool = False,
        **_kwargs: Any,
    ) -> Any:
        """Record the call, accept the login and refuse the pull, so the start stops there.

        Args:
            container_bin: The CLI path.
            args: The CLI arguments.
            stdin: The stdin bytes.
            kill_on_cancel: Whether a cancel kills the CLI at once.
            **_kwargs: Unused.

        Returns:
            A CLI result.
        """
        del container_bin
        calls.append((list(args), stdin, kill_on_cancel))
        if args[0] == "registry":
            return apple_provider._CliResult(0, b"", b"")
        return apple_provider._CliResult(1, b"", b"Error: not found\n")

    monkeypatch.setattr(apple_provider, "_cli", cli)
    env = AppleContainerEnvironment(
        _spec(image=USER_IMAGE, network_disabled=True),
        container_bin="container",
        pull_credentials=("reader", "s3cret"),
    )
    with pytest.raises(SandboxInfraError, match="could not pull"):
        await env.start()
    assert calls == [
        (["registry", "login", "--username", "reader", "--password-stdin", "ghcr.io"], b"s3cret", True),
        (["image", "pull", "--progress", "none", USER_IMAGE], None, True),
    ]


async def test_failed_proxy_start_removes_the_network(fake_docker: _FakeDocker) -> None:
    """Remove the proxy and the network when the proxy does not start.

    Args:
        fake_docker: The Docker CLI recorder.
    """
    fake_docker.answers["run -d --rm --init --name"] = _CliResult(125, b"", b"proxy failed")
    env = DockerEnvironment(_spec(network_disabled=False, allowed_hosts=("a.example.com",)))
    with pytest.raises(docker_provider.SandboxInfraError, match="proxy failed"):
        await env.start()
    assert [call[:2] for call in fake_docker.calls[-2:]] == [["rm", "-f"], ["network", "rm"]]


async def test_failed_proxy_restart_can_be_retried(fake_docker: _FakeDocker) -> None:
    """Keep the network and remove the failed proxy, so a retry of the allowlist works.

    Args:
        fake_docker: The Docker CLI recorder.
    """
    fake_docker.answers["logs"] = _CliResult(0, docker_provider.READY_MARKER.encode(), b"")
    env = DockerEnvironment(_spec(network_disabled=False, allowed_hosts=("a.example.com",)))
    await env.start()
    network = f"{env.container_name}-net"
    proxy = f"{env.container_name}-egress"
    fake_docker.answers["inspect"] = _CliResult(0, json.dumps({network: {}}).encode(), b"")
    fake_docker.answers["run -d --rm --init --name"] = _CliResult(125, b"", b"proxy failed")
    fake_docker.calls.clear()
    with pytest.raises(docker_provider.SandboxInfraError, match="proxy failed"):
        await env.set_network_policy(NetworkPolicy(allowed_hosts=("b.example.com",)))
    assert fake_docker.calls[-1] == ["rm", "-f", proxy]
    assert ["network", "rm", network] not in fake_docker.calls
    del fake_docker.answers["run -d --rm --init --name"]
    fake_docker.calls.clear()
    await env.set_network_policy(NetworkPolicy(allowed_hosts=("b.example.com",)))
    assert env.network_policy == NetworkPolicy(allowed_hosts=("b.example.com",))
    assert not [call for call in fake_docker.calls if call[:2] == ["network", "create"]]
    proxy_run = next(call for call in fake_docker.calls if call[:2] == ["run", "-d"])
    assert proxy_run[-1] == "b.example.com"


async def test_stop_before_start_calls_no_docker(fake_docker: _FakeDocker) -> None:
    """Make no CLI call when the box never started.

    Args:
        fake_docker: The Docker CLI recorder.
    """
    await DockerEnvironment(_spec()).stop()
    assert fake_docker.calls == []


async def test_calls_before_start_raise(fake_docker: _FakeDocker) -> None:
    """Refuse exec, upload and download before start.

    Args:
        fake_docker: The Docker CLI recorder.
    """
    env = DockerEnvironment(_spec())
    with pytest.raises(RuntimeError):
        await env.exec("true")
    with pytest.raises(RuntimeError):
        await env.upload_files({"a": "b"})
    with pytest.raises(RuntimeError):
        await env.download_file("a")
    assert fake_docker.calls == []


def _box_archive(kind: str) -> bytes:
    """Build the tar stream that a hostile box could send for ``out.txt``.

    Args:
        kind: ``directory`` sends ``out.txt`` as a directory, ``symlink`` and
            ``hardlink`` as a link to another member, ``symlink-then-file``
            as a link and then as a file, ``loop`` as a link to itself,
            ``two-loop`` as a link to a link back, and ``missing`` sends only
            another file. ``file-and-loop`` sends the file and a link to
            itself beside it. ``unsafe`` sends the file and a member outside the folder,
            and ``unsafe-link`` sends ``out.txt`` as a link to a path outside it.

    Returns:
        The uncompressed tar bytes.
    """
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        other = tarfile.TarInfo("other.txt")
        other.size = 1
        archive.addfile(other, io.BytesIO(b"x"))
        if kind == "directory":
            info = tarfile.TarInfo("out.txt")
            info.type = tarfile.DIRTYPE
            info.mode = 0o755
            archive.addfile(info)
        elif kind in ("symlink", "hardlink", "symlink-then-file"):
            info = tarfile.TarInfo("out.txt")
            info.type = tarfile.LNKTYPE if kind == "hardlink" else tarfile.SYMTYPE
            info.linkname = "other.txt"
            archive.addfile(info)
        elif kind in ("loop", "two-loop", "file-and-loop"):
            loop = {
                "loop": {"out.txt": "out.txt"},
                "two-loop": {"out.txt": "back", "back": "out.txt"},
                "file-and-loop": {"beside": "beside"},
            }
            for link, link_target in loop[kind].items():
                info = tarfile.TarInfo(link)
                info.type = tarfile.SYMTYPE
                info.linkname = link_target
                archive.addfile(info)
        elif kind == "unsafe-link":
            info = tarfile.TarInfo("out.txt")
            info.type = tarfile.SYMTYPE
            info.linkname = "/etc/passwd"
            archive.addfile(info)
        if kind in ("symlink-then-file", "file-and-loop", "unsafe"):
            archive.addfile(tarfile.TarInfo("out.txt"))
        if kind == "unsafe":
            archive.addfile(tarfile.TarInfo("../outside.txt"))
    return buffer.getvalue()


@pytest.fixture
def no_unpack(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail the test when code extracts an archive to the disk.

    Args:
        monkeypatch: Pytest patch helper.
    """

    def refuse(*args: Any, **kwargs: Any) -> None:
        """Fail in place of ``tarfile``.

        Args:
            *args: The extraction arguments.
            **kwargs: The extraction options.

        Raises:
            AssertionError: Always.
        """
        raise AssertionError("the box's archive went to the disk")

    monkeypatch.setattr(tarfile.TarFile, "extract", refuse)
    monkeypatch.setattr(tarfile.TarFile, "extractall", refuse)


@pytest.mark.usefixtures("no_unpack")
@pytest.mark.parametrize(
    "kind", ["directory", "symlink", "hardlink", "symlink-then-file", "loop", "two-loop", "missing"]
)
async def test_download_refuses_an_archive_without_the_regular_file(fake_docker: _FakeDocker, kind: str) -> None:
    """Raise SandboxInfraError when the box does not send one regular file under the asked name.

    Args:
        fake_docker: The Docker CLI recorder.
        kind: What the archive holds under the asked name instead of a regular file.
    """
    env = DockerEnvironment(_spec())
    await env.start()
    fake_docker.answers["exec"] = _CliResult(0, _box_archive(kind), b"")
    with pytest.raises(SandboxInfraError, match="no regular file"):
        await env.download_file("out.txt")


@pytest.mark.usefixtures("no_unpack")
async def test_download_reads_a_file_beside_a_link_loop(fake_docker: _FakeDocker) -> None:
    """Read the asked file when the box also sends a link to itself.

    Args:
        fake_docker: The Docker CLI recorder.
    """
    env = DockerEnvironment(_spec())
    await env.start()
    fake_docker.answers["exec"] = _CliResult(0, _box_archive("file-and-loop"), b"")
    assert await env.download_file("out.txt") == ""


@pytest.mark.parametrize("kind", ["unsafe", "unsafe-link"])
async def test_download_refuses_an_unsafe_member(fake_docker: _FakeDocker, kind: str) -> None:
    """Raise UnsafeArchiveError, which permits no paid retry, when a member leaves the folder.

    Args:
        fake_docker: The Docker CLI recorder.
        kind: Whether the asked file or a member beside it is unsafe.
    """
    env = DockerEnvironment(_spec())
    await env.start()
    fake_docker.answers["exec"] = _CliResult(0, _box_archive(kind), b"")
    with pytest.raises(UnsafeArchiveError):
        await env.download_file("out.txt")


async def test_download_refuses_a_stream_that_is_not_a_tar(fake_docker: _FakeDocker) -> None:
    """Raise SandboxInfraError when the box sends bytes that are not a tar archive.

    Args:
        fake_docker: The Docker CLI recorder.
    """
    env = DockerEnvironment(_spec())
    await env.start()
    fake_docker.answers["exec"] = _CliResult(0, b"not a tar archive", b"")
    with pytest.raises(SandboxInfraError, match="no readable archive"):
        await env.download_file("out.txt")


async def test_stop_job_sandboxes_counts_only_boxes(fake_docker: _FakeDocker) -> None:
    """Remove boxes and proxies, but count only the boxes.

    Args:
        fake_docker: The Docker CLI recorder.
    """
    fake_docker.answers["ps"] = _CliResult(0, b"box1 \nproxy1 egress\nbox2 \n", b"")
    fake_docker.answers["network ls"] = _CliResult(0, b"net1\n", b"")
    assert await DockerEnvironment.stop_job_sandboxes("job-1") == 2
    removed = [call[2] for call in fake_docker.calls if call[:2] == ["rm", "-f"]]
    assert removed == ["box1", "proxy1", "box2"]
    assert fake_docker.calls[-1] == ["network", "rm", "net1"]


async def test_stop_job_sandboxes_skips_networks_when_the_list_fails(fake_docker: _FakeDocker) -> None:
    """Remove no network when Docker cannot list them.

    Args:
        fake_docker: The Docker CLI recorder.
    """
    fake_docker.answers["network ls"] = _CliResult(1, b"net1\n", b"daemon error")
    assert await DockerEnvironment.stop_job_sandboxes("job-1") == 0
    assert not [call for call in fake_docker.calls if call[:2] == ["network", "rm"]]


async def test_proxy_that_exits_fails_the_start_at_once(fake_docker: _FakeDocker) -> None:
    """Stop the ready poll when the proxy container is gone.

    Args:
        fake_docker: The Docker CLI recorder.
    """
    fake_docker.answers["logs"] = _CliResult(1, b"", b"No such container")
    env = DockerEnvironment(_spec(network_disabled=False, allowed_hosts=("a.example.com",)))
    with pytest.raises(docker_provider.SandboxInfraError, match="stopped"):
        await env.start()
    assert [call[0] for call in fake_docker.calls].count("logs") == 1


async def test_idle_network_sweep_keeps_young_and_used_networks(fake_docker: _FakeDocker) -> None:
    """Remove only networks with no container that are old enough.

    Args:
        fake_docker: The Docker CLI recorder.
    """
    now = int(time.time())
    fake_docker.answers["network ls"] = _CliResult(0, b"old used young\n", b"")
    fake_docker.answers["network inspect --format {{len .Containers}} {{.Created.Unix}} old"] = _CliResult(
        0, f"0 {now - 3600}".encode(), b""
    )
    fake_docker.answers["network inspect --format {{len .Containers}} {{.Created.Unix}} used"] = _CliResult(
        0, f"1 {now - 3600}".encode(), b""
    )
    fake_docker.answers["network inspect --format {{len .Containers}} {{.Created.Unix}} young"] = _CliResult(
        0, f"0 {now}".encode(), b""
    )
    assert await docker_provider.remove_idle_sandbox_networks() == 1
    assert [call for call in fake_docker.calls if call[:2] == ["network", "rm"]] == [["network", "rm", "old"]]


@needs_docker
class TestDockerSandboxContract(SandboxEnvironmentContract):
    """Run the provider contract against real offline containers."""

    provider_cls = DockerEnvironment

    def make_spec(self, **overrides: object) -> SandboxSpec:
        """Return an offline spec on the local base image with the test label.

        Args:
            **overrides: Spec fields to replace.

        Returns:
            The spec.
        """
        return _spec(**overrides)


@needs_docker
async def test_exec_reports_a_timeout() -> None:
    """Mark a command that the timeout killed."""
    async with DockerEnvironment(_spec()) as env:
        result = await env.exec("sleep 30", timeout_sec=1)
    assert result.timed_out
    assert result.exit_code == 124


@needs_docker
@pytest.mark.parametrize("code", [124, 125, 137])
async def test_exit_codes_of_a_timeout_do_not_read_as_a_timeout(code: int) -> None:
    """Report a command that exits with a wrapper exit code by itself as a normal exit.

    Args:
        code: The wrapper exit code that the command itself returns.
    """
    async with DockerEnvironment(_spec()) as env:
        result = await env.exec(f"exit {code}", timeout_sec=30)
    assert result.exit_code == code
    assert not result.timed_out


@needs_docker
async def test_timed_exec_keeps_only_the_command_stderr() -> None:
    """Return only the command's own stderr when the timeout does not fire."""
    async with DockerEnvironment(_spec()) as env:
        result = await env.exec("echo out; echo err >&2", timeout_sec=30)
        quiet = await env.exec("true", timeout_sec=30)
    assert (result.exit_code, result.stdout, result.stderr) == (0, "out\n", "err\n")
    assert quiet.stderr == ""


@needs_docker
async def test_fired_timeout_adds_no_job_notice_to_stderr() -> None:
    """Return only the command's own stderr when the timeout kills it."""
    async with DockerEnvironment(_spec()) as env:
        result = await env.exec("echo err >&2; sleep 30", timeout_sec=1)
    assert result.timed_out
    assert result.stderr == "err\n"


@needs_docker
async def test_timeout_kills_the_whole_process_group() -> None:
    """Kill the children of a command that the timeout stops."""
    async with DockerEnvironment(_spec()) as env:
        result = await env.exec("sleep 301 & sleep 302; wait", timeout_sec=1)
        remaining = await env.exec("ps -eo args")
    assert result.timed_out
    assert "sleep 301" not in remaining.stdout
    assert "sleep 302" not in remaining.stdout


@needs_docker
async def test_relative_paths_land_in_the_workspace() -> None:
    """Write a relative path under /workspace and read it back."""
    async with DockerEnvironment(_spec()) as env:
        await env.upload_files({"deep/a.txt": "one", "b.txt": "two"})
        assert (await env.exec("cat /workspace/deep/a.txt /workspace/b.txt")).stdout == "onetwo"
        assert await env.download_file("deep/a.txt") == "one"


@needs_docker
async def test_offline_box_has_no_network() -> None:
    """Start an offline box with no route out."""
    async with DockerEnvironment(_spec()) as env:
        result = await env.exec("tail -n +2 /proc/net/route | wc -l")
    assert result.stdout.strip() == "0"


@needs_docker
async def test_stop_after_a_cancel_removes_everything() -> None:
    """Remove the box even when the task that stops it is cancelled."""
    env = DockerEnvironment(_spec())
    await env.start()
    stopping = asyncio.ensure_future(env.stop())
    await asyncio.sleep(0)
    stopping.cancel()
    with pytest.raises(asyncio.CancelledError):
        await stopping
    assert _wait_for_no_leftovers() == ([], [])


@needs_docker
async def test_cancelled_exec_leaves_the_box_running() -> None:
    """Cancel a running command and keep the box usable."""
    async with DockerEnvironment(_spec()) as env:
        command = asyncio.ensure_future(env.exec("sleep 30"))
        await asyncio.sleep(1)
        command.cancel()
        with pytest.raises(asyncio.CancelledError):
            await command
        assert (await env.exec("echo still")).stdout.strip() == "still"
    assert _wait_for_no_leftovers() == ([], [])


@needs_docker
@pytest.mark.parametrize("sudo", [False, True])
async def test_cancelled_exec_kills_the_command_in_the_box(sudo: bool) -> None:
    """Kill the command and its children in the box, not only the docker exec client.

    Args:
        sudo: Whether the command runs through sudo.
    """
    async with DockerEnvironment(_spec()) as env:
        command = asyncio.ensure_future(env.exec("sleep 411 & sleep 412; wait", sudo=sudo))
        await asyncio.sleep(1.5)
        command.cancel()
        with pytest.raises(asyncio.CancelledError):
            await command
        remaining = await env.exec("ps -eo args")
    assert "sleep 411" not in remaining.stdout
    assert "sleep 412" not in remaining.stdout


@needs_docker
async def test_cancel_kills_the_command_when_tmp_is_full() -> None:
    """Find and kill the command's process group after the workload fills /tmp."""
    async with DockerEnvironment(_spec()) as env:
        # The fill goes around the wrapper, which would free a page when it ends.
        script = "head -c 1100M /dev/zero > /tmp/fill; df --output=avail /tmp | tail -n 1"
        filled = _cli("exec", str(env.container_name), "sh", "-c", script)
        assert filled.stdout.strip() == "0", filled.stderr
        command = asyncio.ensure_future(env.exec("sleep 414"))
        await asyncio.sleep(1.5)
        command.cancel()
        with pytest.raises(asyncio.CancelledError):
            await command
        remaining = await env.exec("ps -eo args")
    assert "sleep 414" not in remaining.stdout


@needs_docker
async def test_unrecorded_process_group_kills_the_command() -> None:
    """Kill the command and raise when the box cannot record its process group."""
    async with DockerEnvironment(_spec()) as env:
        name = str(env.container_name)
        # The fill goes around the wrapper: a wrapped command frees the page
        # of its own group-id file when it ends, and the next one reuses it.
        _cli("exec", name, "sh", "-c", f"head -c 2M /dev/zero > {EXEC_STATE_DIR}/fill")
        with pytest.raises(SandboxInfraError, match="process group"):
            await env.exec("sleep 415 & sleep 416; wait", timeout_sec=60)
        remaining = _cli("exec", name, "ps", "-eo", "args")
    assert remaining.returncode == 0, remaining.stderr
    assert "sleep 415" not in remaining.stdout
    assert "sleep 416" not in remaining.stdout


@needs_docker
async def test_exec_state_directory_hides_and_keeps_root_files() -> None:
    """Let a non-root user write exec state, but not list it or remove root files."""
    async with DockerEnvironment(_spec()) as env:
        await env.exec(f": > {EXEC_STATE_DIR}/root-file")
        name = str(env.container_name)
        mode = _cli("exec", name, "stat", "-c", "%a %U", EXEC_STATE_DIR)
        listed = _cli("exec", "-u", "1000", name, "ls", EXEC_STATE_DIR)
        written = _cli("exec", "-u", "1000", name, "touch", f"{EXEC_STATE_DIR}/user-file")
        removed = _cli("exec", "-u", "1000", name, "rm", "-f", f"{EXEC_STATE_DIR}/root-file")
        kept = await env.exec(f"test -e {EXEC_STATE_DIR}/root-file")
    assert mode.stdout.strip() == "1733 root"
    assert listed.returncode != 0
    assert written.returncode == 0, written.stderr
    assert removed.returncode != 0
    assert kept.exit_code == 0


@needs_docker
async def test_cancel_before_the_env_reaches_the_box_runs_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Never start a command whose exec was cancelled before its env stream arrived.

    Args:
        monkeypatch: The pytest monkeypatch fixture.
    """
    feed = docker_provider._feed

    async def slow_feed(writer: asyncio.StreamWriter, data: bytes) -> None:
        """Hold the env stream back, as a slow ``docker exec`` attach does.

        Args:
            writer: The stdin pipe.
            data: The bytes to write.
        """
        await asyncio.sleep(3)
        await feed(writer, data)

    async with DockerEnvironment(_spec()) as env:
        monkeypatch.setattr(docker_provider, "_feed", slow_feed)
        command = asyncio.ensure_future(env.exec("touch /workspace/ran; sleep 413"))
        await asyncio.sleep(0.5)
        command.cancel()
        with pytest.raises(asyncio.CancelledError):
            await command
        monkeypatch.setattr(docker_provider, "_feed", feed)
        await asyncio.sleep(3)
        ran = await env.exec("test -e /workspace/ran && echo ran || echo none")
        remaining = await env.exec("ps -eo args")
    assert ran.stdout.strip() == "none"
    assert "sleep 413" not in remaining.stdout


@needs_proxy_image
async def test_proxy_refuses_a_host_that_is_not_listed() -> None:
    """Answer 403 for a host outside the allowlist and block direct egress."""
    spec = _spec(image=PROXY_IMAGE, network_disabled=False, allowed_hosts=("example.com",))
    async with DockerEnvironment(spec) as env:
        refused = await env.exec(f'python3 -c "{PROXY_PROBE}"')
        direct = await env.exec(f'python3 -c "{DIRECT_PROBE}"')
    assert refused.stdout.strip() == "403", refused.stderr
    assert direct.stdout.strip() == "blocked", direct.stderr
    assert _wait_for_no_leftovers() == ([], [])


@pytest.fixture
def host_listener() -> Iterator[int]:
    """Listen on every address of the Docker host in a labelled container.

    Yields:
        The TCP port of the listener.
    """
    port = 20000 + uuid.uuid4().int % 20000
    server = (
        "import socket, time\n"
        "s = socket.socket()\n"
        "s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)\n"
        f"s.bind(('0.0.0.0', {port}))\n"
        "s.listen()\n"
        "print('listening', flush=True)\n"
        "time.sleep(300)\n"
    )
    name = f"sky413-listener-{TEST_RUN[:8]}"
    assert PROXY_IMAGE is not None
    started = _cli(
        "run",
        "-d",
        "--rm",
        "--network",
        "host",
        "--name",
        name,
        "--label",
        f"{TEST_LABEL}={TEST_RUN}",
        "--entrypoint",
        "python3",
        PROXY_IMAGE,
        "-c",
        server,
    )
    assert started.returncode == 0, started.stderr
    try:
        deadline = time.monotonic() + 15
        while "listening" not in _cli("logs", name).stdout:
            assert time.monotonic() < deadline, "The host listener did not start."
            time.sleep(0.2)
        yield port
    finally:
        _cli("rm", "-f", name)


@needs_proxy_image
async def test_allowlisted_box_cannot_reach_the_docker_host(host_listener: int) -> None:
    """Give the box no route to a service that listens on the Docker host.

    Args:
        host_listener: The port of the service that listens on the Docker host.
    """
    spec = _spec(image=PROXY_IMAGE, network_disabled=False, allowed_hosts=("example.com",))
    async with DockerEnvironment(spec) as env:
        network = f"{env.container_name}-net"
        gateway = _cli("network", "inspect", "--format", "{{range .IPAM.Config}}{{.Gateway}} {{end}}", network)
        targets = [address for address in gateway.stdout.split() if ":" not in address]
        routes = await env.exec("cat /proc/net/route")
        assert targets, gateway.stderr
        for address in targets:
            probe = (
                "import socket\n"
                "try:\n"
                f"    socket.create_connection(('{address}', {host_listener}), timeout=3).close()\n"
                "    print('open')\n"
                "except OSError:\n"
                "    print('blocked')\n"
            )
            result = await env.exec(f'python3 -c "{probe}"')
            assert result.stdout.strip() == "blocked", (address, routes.stdout, result.stderr)
        refused = await env.exec(f'python3 -c "{PROXY_PROBE}"')
        assert refused.stdout.strip() == "403", refused.stderr


@needs_proxy_image
async def test_network_policy_switches_off_and_back_on() -> None:
    """Drop the proxy on disable, then bring back an allowlist through a new proxy."""
    spec = _spec(image=PROXY_IMAGE, network_disabled=False, allowed_hosts=("example.com",))
    async with DockerEnvironment(spec) as env:
        name = env.container_name
        await env.disable_network()
        assert _cli("inspect", f"{name}-egress").returncode != 0
        assert _cli("network", "inspect", f"{name}-net").returncode != 0
        offline = await env.exec(f'python3 -c "{PROXY_PROBE}"')
        assert offline.exit_code != 0
        await env.set_network_policy(NetworkPolicy(allowed_hosts=("example.net",)))
        assert (await env.exec(f'python3 -c "{PROXY_PROBE}"')).stdout.strip() == "403"
        await env.set_network_policy(NetworkPolicy(allowed_hosts=("example.com", "example.net")))
        assert (await env.exec(f'python3 -c "{PROXY_PROBE}"')).stdout.strip() == "403"
    assert _wait_for_no_leftovers() == ([], [])


@needs_proxy_image
async def test_cancelled_start_leaves_nothing_behind() -> None:
    """Remove the network, the proxy and the box when start is cancelled."""
    spec = _spec(image=PROXY_IMAGE, network_disabled=False, allowed_hosts=("example.com",))
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.5), DockerEnvironment(spec):
            await asyncio.sleep(60)
    assert _wait_for_no_leftovers() == ([], [])
