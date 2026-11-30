"""Run the app kind of artifact in a sandbox (SKY-1055).

An ``app`` artifact's content is JSON: a ``manifest`` and a ``files`` tree of
text files. The manifest picks one of two modes:

- ``bundle``: a sandbox runs the build command once for each version, and
  Skynet keeps the output with the version and serves it to the frame. With
  no build command, Skynet serves the tree itself and opens no sandbox.
- ``server``: opening the artifact starts the start command in a sandbox,
  and Skynet proxies the frame's requests to it. The browser never gets the
  sandbox address. Skynet runs each request inside the box against
  ``127.0.0.1``, because the box exposes no port.

Boxes come from the protected runtime of the runs, so local mode uses the
local Docker provider and every other deployment uses Vercel. The network is
off unless the manifest asks for it. Each box runs on the artifact's budget
(SKY-1050), so its sandbox time is metered on the same path as a run's. A
bespoke image builds on the image build path of the runs.

A live server stops after ten minutes with no request; the next open starts
it again. Only the process that started a server holds its session, so the
sweep also stops, by tag, the servers that a restarted process left behind.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import mimetypes
import posixpath
import re
import shlex
import tempfile
import threading
import time
import uuid
from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal
from urllib.parse import unquote

from ...billing.artifact_budget import BudgetNeededError, CapReachedError, budget_state, has_funds
from ...billing.budgets import AccountFundsError, BudgetService
from ...billing.operation_pricing import ChargePolicy, image_build_usd, operation_quote
from ...billing.protected_execution import protected_image
from ...billing.runtime import BudgetRuntime, PaidResult
from ...config import Settings
from ...sandbox import sweep
from ...sandbox.bridge import protected_runtime
from ...sandbox.image_build import (
    CODEBUILD_PLATFORM,
    BuildLimits,
    BuildRequest,
    CodeBuildImageBuilder,
    ImageBuilder,
    ImageBuildError,
    compute_input_hash,
    log_tail,
)
from ...sandbox.image_registry import image_owner, image_registry
from ...storage.artifacts import (
    ArtifactRecord,
    artifact_owner,
    find_runtime_job,
    live_runtime_jobs,
    save_runtime_job,
    touch_runtime_job,
)
from ...worker.repo_staging import _still_held, image_builder
from ..optimization.blackbox.sandbox_contract import JOB_TAG, SandboxSession, SandboxSpec, UserImage

logger = logging.getLogger(__name__)

MAX_TREE_BYTES = 50 * 1024 * 1024
BUILD_TIMEOUT_SECONDS = 15 * 60
IDLE_SECONDS = 10 * 60
# A failure that is not the app's fault; the next open builds the version again.
_TRANSIENT = "artifacts.runtime.unavailable"
_KEPT_BUNDLES = 4
MAX_SERVERS_PER_USER = 3
# A box ends at this age; the next open after that starts a new one.
SERVER_LIFETIME_SECONDS = 60 * 60
START_TIMEOUT_SECONDS = 60
# The kept output of a build sits in one database row, as base64.
MAX_OUTPUT_BYTES = 10 * 1024 * 1024
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
MAX_REQUEST_BYTES = 2 * 1024 * 1024
REQUEST_TIMEOUT_SECONDS = 55
# The ticket is in every URL of the frame, so it must outlast a long session in one page.
TICKET_SECONDS = 4 * 60 * 60
SWEEP_SECONDS = 60
# A request writes its time to the row at most this often, so a page that loads many files writes once.
TOUCH_SECONDS = 30
_LOG_TAIL_CHARS = 4000
_APP_DIR = "app"
_HELPER = ".skynet_runtime.py"
_OUTPUT = ".skynet_output.json"
_SERVER_LOG = ".skynet_server.log"
_BUILD_LOG = ".skynet_build.log"
# The app's commands run as the same user as the helper and can replace it, so
# the box itself cuts every output the API reads to a size and to ASCII text.
_ASCII = "LC_ALL=C tr -c '\\11\\12\\15\\40-\\176' '?'"
_SERVER_LOG_TAIL = f"tail -c {_LOG_TAIL_CHARS} {_SERVER_LOG} | {_ASCII}"
# The helper's exit code when nothing listens on the port: the server process ended.
_REFUSED = 4
_MANIFEST_KEYS = frozenset({"mode", "build", "output_dir", "start", "port", "image", "network"})
# Only these request headers reach the app; credentials and cookies never do. Range stays out:
# a partial answer needs Content-Range, and the body cut at MAX_RESPONSE_BYTES would break it.
_FORWARD_HEADERS = ("accept", "accept-language", "content-type", "if-none-match", "if-modified-since")
_RETURN_HEADERS = frozenset({"content-type", "content-language", "etag", "last-modified", "location"})
# A URL scheme, as RFC 3986 defines it; a relative redirect has none.
_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")

Mode = Literal["bundle", "server"]

# The helper runs inside the box. It is the box's only way to the server, and
# it follows no redirect, so a request never leaves ``127.0.0.1``.
_HELPER_SOURCE = r"""
import base64, http.client, json, os, sys, time


def probe(port, seconds):
    deadline = time.time() + seconds
    while time.time() < deadline:
        try:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("GET", "/")
            conn.getresponse().read(1)
            return 0
        except Exception:
            time.sleep(0.5)
    return 1


def fetch(port, path, limit):
    with open(path) as handle:
        req = json.load(handle)
    os.remove(path)
    body = base64.b64decode(req["body"]) if req["body"] else None
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=req["timeout"])
    try:
        conn.connect()
    except ConnectionRefusedError:
        return 4
    conn.request(req["method"], req["path"], body=body, headers=req["headers"])
    res = conn.getresponse()
    data = res.read(limit + 1)
    print(json.dumps({
        "status": res.status,
        "headers": res.getheaders(),
        "body": base64.b64encode(data[:limit]).decode(),
        "truncated": len(data) > limit,
    }))
    return 0


def pack(root, out, limit):
    if not os.path.isdir(root):
        print(f"the output folder {root} does not exist after the build", file=sys.stderr)
        return 3
    files, total = {}, 0
    for base, _, names in os.walk(root):
        for name in names:
            full = os.path.join(base, name)
            if os.path.islink(full):
                continue
            with open(full, "rb") as handle:
                data = handle.read()
            total += len(data)
            if total > limit:
                print("output is larger than the limit", file=sys.stderr)
                return 3
            files[os.path.relpath(full, root).replace(os.sep, "/")] = base64.b64encode(data).decode()
    if not files:
        print(f"the output folder {root} is empty after the build", file=sys.stderr)
        return 3
    with open(out, "w") as handle:
        json.dump(files, handle)
    return 0


if __name__ == "__main__":
    mode = sys.argv[1]
    if mode == "probe":
        sys.exit(probe(int(sys.argv[2]), float(sys.argv[3])))
    if mode == "fetch":
        sys.exit(fetch(int(sys.argv[2]), sys.argv[3], int(sys.argv[4])))
    sys.exit(pack(sys.argv[2], sys.argv[3], int(sys.argv[4])))
"""


class ManifestError(ValueError):
    """An app artifact's content or manifest is not valid."""

    def __init__(self, reason: str) -> None:
        """Keep the reason, which the agent reads to fix the manifest.

        Args:
            reason: What is wrong, in English.
        """
        super().__init__(reason)
        self.reason = reason


class RuntimeLimitError(Exception):
    """The user already has the most live servers."""


class RuntimeFailedError(Exception):
    """A typed failure of a build or a start."""

    def __init__(self, code: str, tail: str = "") -> None:
        """Keep the error code and the log tail.

        Args:
            code: An ``artifacts.runtime.*`` error code.
            tail: The end of the build or server log.
        """
        super().__init__(code)
        self.code = code
        self.tail = tail


@dataclass(frozen=True)
class Manifest:
    """How an app artifact builds and runs."""

    mode: Mode
    build: str | None = None
    output_dir: str = "."
    start: str | None = None
    port: int | None = None
    dockerfile: str | None = None
    network: bool = False


@dataclass(frozen=True)
class AppSource:
    """An app artifact's manifest and file tree."""

    manifest: Manifest
    files: dict[str, str]


@dataclass(frozen=True)
class RuntimeState:
    """What the pane shows for one version of an app."""

    state: str
    version: int
    mode: Mode
    network: bool
    error_code: str | None = None
    log_tail: str | None = None


@dataclass(frozen=True)
class FrameResponse:
    """One response to the frame."""

    status: int
    body: bytes
    headers: dict[str, str] = field(default_factory=dict)


@dataclass
class _Live:
    """One server that this process started."""

    job_id: str
    username: str
    artifact_id: str
    version: int
    tag: str
    port: int
    network: bool
    budget_id: str | None
    state: str = "starting"
    session: SandboxSession | None = None
    error_code: str | None = None
    tail: str = ""
    last_used: float = field(default_factory=time.monotonic)
    last_touch: float = field(default_factory=time.monotonic)


def _safe_path(value: object, what: str, *, allow_dot: bool = False) -> str:
    """Check that a path stays inside the app tree.

    Args:
        value: The path from the manifest or the tree.
        what: The name of the field, for the error.
        allow_dot: Accept ``.``, the tree's root.

    Returns:
        The normalized relative path.

    Raises:
        ManifestError: The path is empty, absolute, has ``..`` or has a NUL.
    """
    if not isinstance(value, str) or not value or "\x00" in value or "\\" in value or value.startswith("/"):
        raise ManifestError(f"{what} must be a relative path in the tree")
    normal = posixpath.normpath(value)
    if normal == "." and allow_dot:
        return normal
    if normal == "." or normal == ".." or normal.startswith("../"):
        raise ManifestError(f"{what} must be a relative path in the tree")
    return normal


def _command(value: object, what: str) -> str | None:
    """Check an optional shell command.

    Args:
        value: The command from the manifest.
        what: The name of the field, for the error.

    Returns:
        The command, or None when the manifest has none.

    Raises:
        ManifestError: The command is not a non-empty string.
    """
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise ManifestError(f"{what} must be a non-empty command")
    return value


def parse_app(content: str) -> AppSource:
    """Read and check an app artifact's content.

    Args:
        content: The version's content: JSON with ``manifest`` and ``files``.

    Returns:
        The manifest and the tree.

    Raises:
        ManifestError: The content, the manifest or the tree is not valid.
    """
    try:
        data = json.loads(content)
    except ValueError as error:
        raise ManifestError("the content must be JSON with a manifest and files") from error
    if not isinstance(data, dict) or set(data) != {"manifest", "files"}:
        raise ManifestError("the content must be JSON with only a manifest and files")
    raw, tree = data["manifest"], data["files"]
    if not isinstance(raw, dict):
        raise ManifestError("the manifest must be an object")
    unknown = sorted(set(raw) - _MANIFEST_KEYS)
    if unknown:
        raise ManifestError(f"the manifest has unknown keys: {', '.join(unknown)}")
    if not isinstance(tree, dict) or not tree:
        raise ManifestError("files must be an object of paths to text")
    files: dict[str, str] = {}
    total = 0
    for path, text in tree.items():
        if not isinstance(text, str):
            raise ManifestError(f"the file {path} must be text")
        files[_safe_path(path, f"the file {path}")] = text
        total += len(path.encode("utf-8", "surrogatepass")) + len(text.encode("utf-8", "surrogatepass"))
    if total > MAX_TREE_BYTES:
        raise ManifestError("the file tree is larger than 50 MB")
    # No filesystem can hold a path that is a file and a folder, and the write would fail in a paid box.
    folders = {parent for path in files for parent in _parents(path)}
    both = sorted(folders & set(files))
    if both:
        raise ManifestError(f"the file {both[0]} is also a folder in the tree")
    mode = raw.get("mode")
    if mode not in ("bundle", "server"):
        raise ManifestError("mode must be bundle or server")
    build = _command(raw.get("build"), "build")
    network = raw.get("network", False)
    if not isinstance(network, bool):
        raise ManifestError("network must be true or false")
    image = raw.get("image", "basic")
    dockerfile = None
    if image != "basic":
        if not isinstance(image, dict) or set(image) != {"dockerfile"}:
            raise ManifestError('image must be "basic" or {"dockerfile": "<path>"}')
        dockerfile = _safe_path(image["dockerfile"], "image.dockerfile")
        if dockerfile not in files:
            raise ManifestError(f"the Dockerfile {dockerfile} is not in the tree")
    if mode == "bundle":
        if "start" in raw or "port" in raw:
            raise ManifestError("a bundle has no start command and no port")
        output = _safe_path(raw.get("output_dir", "dist" if build else "."), "output_dir", allow_dot=True)
        if build is None and dockerfile is not None:
            raise ManifestError("a bundle with a Dockerfile needs a build command")
        return AppSource(Manifest("bundle", build, output, dockerfile=dockerfile, network=network), files)
    if "output_dir" in raw:
        raise ManifestError("a server has no output_dir")
    start = _command(raw.get("start"), "start")
    if start is None:
        raise ManifestError("a server needs a start command")
    port = raw.get("port")
    if not isinstance(port, int) or isinstance(port, bool) or not 1024 <= port <= 65535:
        raise ManifestError("port must be a number from 1024 to 65535")
    return AppSource(Manifest("server", build, start=start, port=port, dockerfile=dockerfile, network=network), files)


def _ticket_key(settings: Settings) -> bytes:
    """Derive the frame ticket key from the session secret.

    Args:
        settings: The app settings.

    Returns:
        A key that signs only frame tickets.

    Raises:
        RuntimeFailedError: The deployment has no session secret.
    """
    secret = settings.backend_auth_secret
    if secret is None:
        raise RuntimeFailedError("artifacts.runtime.unavailable")
    return hashlib.sha256(b"skynet-artifact-frame|" + secret.get_secret_value().encode()).digest()


def _ticket_signature(key: bytes, username: str, artifact_id: str, version: int, expires: int) -> str:
    """Sign a frame ticket.

    Args:
        key: The ticket key.
        username: The artifact's owner.
        artifact_id: The artifact.
        version: The version the frame shows.
        expires: The Unix time the ticket ends.

    Returns:
        The URL-safe signature.
    """
    message = f"artifact-frame|{username}|{artifact_id}|{version}|{expires}".encode()
    digest = hmac.new(key, message, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).decode().rstrip("=")


def make_ticket(settings: Settings, username: str, artifact_id: str, version: int, *, now: float | None = None) -> str:
    """Make the ticket that lets the frame load one version of the app.

    The frame's requests carry no session, so the path carries this short
    ticket. It names no user; the route reads the owner from the artifact.

    Args:
        settings: The app settings.
        username: The artifact's owner.
        artifact_id: The artifact.
        version: The version the frame shows.
        now: The current Unix time; the clock when None.

    Returns:
        ``<version>.<expires>.<signature>``.
    """
    expires = int((time.time() if now is None else now) + TICKET_SECONDS)
    signature = _ticket_signature(_ticket_key(settings), username, artifact_id, version, expires)
    return f"{version}.{expires}.{signature}"


def check_ticket(settings: Settings, ticket: str, username: str, artifact_id: str) -> int | None:
    """Check a frame ticket for the artifact's owner.

    Args:
        settings: The app settings.
        ticket: The ticket from the path.
        username: The artifact's owner.
        artifact_id: The artifact.

    Returns:
        The version the ticket opens, or None when it is not valid or ended.
    """
    parts = ticket.split(".")
    # A ticket is short ASCII: isdigit() also takes digits such as "²" that int() refuses,
    # int() refuses very long numbers, and compare_digest() refuses non-ASCII text.
    if len(ticket) > 200 or not ticket.isascii() or len(parts) != 3 or not all(p.isdigit() for p in parts[:2]):
        return None
    version, expires = int(parts[0]), int(parts[1])
    if expires < time.time():
        return None
    try:
        expected = _ticket_signature(_ticket_key(settings), username, artifact_id, version, expires)
    except RuntimeFailedError:
        return None
    return version if hmac.compare_digest(expected, parts[2]) else None


def _parents(path: str) -> list[str]:
    """List the folders above a relative path.

    Args:
        path: The relative path.

    Returns:
        Each parent folder, nearest first.
    """
    parents = []
    while (path := posixpath.dirname(path)) not in ("", "/"):
        parents.append(path)
    return parents


def _bounded(command: str, limit: int, capture: str) -> str:
    """Wrap a box command so that the box sends back at most ``limit`` ASCII bytes.

    Args:
        command: The shell command.
        limit: The most bytes of output to send back, from the end.
        capture: A box file that holds the full output until the cut.

    Returns:
        A command that exits with the exit code of ``command``.
    """
    # The newline ends a trailing comment in the command before the ")".
    return (
        f"( {command}\n) > {capture} 2>&1; code=$?; tail -c {limit} {capture} | {_ASCII}; rm -f {capture}; exit $code"
    )


def _tail(*texts: str) -> str:
    """Return the end of a command's output.

    Args:
        texts: The output streams.

    Returns:
        The last lines, at most a few thousand characters.
    """
    return log_tail("\n".join(text for text in texts if text))[-_LOG_TAIL_CHARS:]


def _app_location(value: str, base: str) -> str | None:
    """Keep a redirect from the app only when it stays inside the frame.

    Browsers drop spaces and control characters from a URL and read a
    backslash as a slash, so either one can turn a path into another host.

    Args:
        value: The app's ``Location`` header.
        base: The frame's path prefix.

    Returns:
        The path under the frame's prefix, the relative value as it is, or
        None when the value can lead out of the frame.
    """
    if "\\" in value or any(ord(char) <= 0x20 or ord(char) == 0x7F for char in value):
        return None
    if value.startswith("/"):
        # An absolute path in the app is relative to the frame's prefix, not the API root.
        return None if value.startswith("//") else base.rstrip("/") + value
    return None if _SCHEME.match(value) else value


def _content_type(path: str) -> str:
    """Guess the content type of a served file.

    Args:
        path: The file path.

    Returns:
        The type, with UTF-8 for text.
    """
    kind = mimetypes.guess_type(path)[0] or "application/octet-stream"
    return f"{kind}; charset=utf-8" if kind.startswith("text/") or kind.endswith(("javascript", "json")) else kind


class ArtifactRuntime:
    """Builds, starts, proxies and stops the app artifacts of this process."""

    def __init__(
        self,
        job_store: Any,
        settings: Settings,
        *,
        open_box: Callable[[SandboxSpec, BudgetRuntime | None], SandboxSession] | None = None,
        builder: Callable[[], ImageBuilder | None] | None = None,
        spawn: Callable[[Callable[[], None]], None] | None = None,
        stop_tag: Callable[[str], int | None] | None = None,
    ) -> None:
        """Bind the runtime to the store and the deployment.

        Args:
            job_store: The job store; its engine holds the artifact tables, and
                it keeps the image builds.
            settings: The app settings.
            open_box: Opens a box for a spec on a budget; the protected runtime when None.
            builder: Returns the image builder; the runs' builder when None.
            spawn: Runs a start or a build in the background; a daemon thread when None.
            stop_tag: Stops the boxes with a tag; the sandbox sweep when None.
        """
        self._store = job_store
        self._engine = job_store.engine
        self._settings = settings
        self._open_box = open_box or self._protected_box
        self._builder = builder or (lambda: image_builder(settings))
        self._spawn = spawn or (lambda work: threading.Thread(target=work, daemon=True).start())
        self._stop_tag = stop_tag or self._sweep_tag
        self._lock = threading.Lock()
        self._live: dict[str, _Live] = {}
        self._builds: set[tuple[str, int]] = set()
        # Built bundles do not change, so a frame's many file requests decode the output once.
        self._bundles: OrderedDict[tuple[str, int], dict[str, Any]] = OrderedDict()
        self._sweeper: threading.Thread | None = None

    def _protected_box(self, spec: SandboxSpec, budget: BudgetRuntime | None) -> SandboxSession:
        """Open a box on the protected runtime of the runs.

        Args:
            spec: The box.
            budget: The artifact's budget runtime.

        Returns:
            The open box.

        Raises:
            RuntimeFailedError: The deployment has no pinned sandbox image.
        """
        image = protected_image(self._settings)
        if image is None:
            raise RuntimeFailedError("artifacts.runtime.unavailable")
        return protected_runtime(self._settings, image=image, budget=budget).open(spec)

    def _sweep_tag(self, tag: str) -> int | None:
        """Stop the boxes with one tag on this deployment's provider.

        Args:
            tag: The box tag.

        Returns:
            The number of boxes stopped.
        """
        return sweep.stop_sandboxes_by_tag(
            [tag], local_mode=self._settings.local_mode, docker_bin=self._settings.docker_bin
        )

    def _budget(self, artifact: ArtifactRecord) -> BudgetRuntime:
        """Return the artifact's budget runtime for sandbox time.

        Args:
            artifact: The artifact.

        Returns:
            A budget runtime bound to the artifact's budget.

        Raises:
            AccountFundsError: The account has no funds for a new budget.
            BudgetNeededError: The artifact has no budget yet.
            CapReachedError: The budget is spent to its cap.
        """
        if artifact.budget_id is None:
            if not has_funds(self._engine, artifact.username):
                raise AccountFundsError("the account has no funds")
            raise BudgetNeededError
        service = BudgetService(engine=self._engine)
        state = budget_state(service.get(artifact.budget_id, artifact.username))
        if state.spent_cents >= state.cap_cents:
            raise CapReachedError(state.spent_cents, state.cap_cents)
        return BudgetRuntime(
            service,
            username=artifact.username,
            budget_id=artifact.budget_id,
            generation=0,
            phase="setup",
            wait_timeout=10.0,
        )

    def _spec(self, tag: str, job_id: str, manifest: Manifest, lifetime: float, image: UserImage | None) -> SandboxSpec:
        """Describe one box.

        Args:
            tag: The box tag the sweep stops it by.
            job_id: The runtime row, which names the metered operation.
            manifest: The app's manifest.
            lifetime: The box's lifetime in seconds.
            image: The bespoke image, or None for the basic image.

        Returns:
            The box spec, with the network off unless the manifest asks for it.
        """
        return SandboxSpec(
            lifetime_seconds=lifetime,
            name=tag,
            tags={JOB_TAG: tag},
            network_disabled=not manifest.network,
            operation_key=f"artifact-runtime:{job_id}",
            user_image=image,
        )

    def _image(self, username: str, job_id: str, app: AppSource, budget: BudgetRuntime) -> UserImage | None:
        """Reuse or build the app's bespoke image on the image build path of the runs.

        Args:
            username: The artifact's owner.
            job_id: The runtime row, which names the metered build.
            app: The app.
            budget: The artifact's budget runtime.

        Returns:
            The image, or None for the basic image.

        Raises:
            RuntimeFailedError: ``image_unsupported`` with no builder here, or
                ``image_build_failed`` with the build log tail.
        """
        if app.manifest.dockerfile is None:
            return None
        builder = self._builder()
        if builder is None:
            raise RuntimeFailedError("artifacts.runtime.image_unsupported")
        owner = image_owner(username)
        with tempfile.TemporaryDirectory(prefix="artifact-image-") as context:
            root = Path(context)
            for path, text in app.files.items():
                target = root / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text, encoding="utf-8")
            request = BuildRequest(context_dir=root, owner=owner, dockerfile=app.manifest.dockerfile)
            kind = builder.kind
            platform = CODEBUILD_PLATFORM if kind == CodeBuildImageBuilder.kind else ""
            try:
                input_hash = compute_input_hash(request, builder=kind, platform=platform)
            except ImageBuildError as error:
                raise RuntimeFailedError("artifacts.runtime.image_build_failed", str(error)) from error
            registry = image_registry(self._settings)
            found = self._store.find_image_build(username, input_hash)
            # A pruned or deleted image would fail every box start, so it builds again, as a run's does.
            if found is not None and not _still_held(registry, kind, owner, found["image"]):
                found = None
            pending: list[str] = []

            def record_start(codebuild_id: str) -> None:
                """Store the started build's id, so account deletion can stop it (SKY-896).

                Args:
                    codebuild_id: The CodeBuild build id.
                """
                pending.append(
                    self._store.start_image_build(username, input_hash, builder=kind, codebuild_id=codebuild_id)
                )

            image = (
                found["image"]
                if found is not None
                else self._build_image(builder, request, budget, job_id, record_start)
            )
            row_id = pending[-1] if pending else None
            if found is None and isinstance(image, ImageBuildError):
                self._store.save_image_build(
                    username, input_hash, builder=kind, image=None, size_bytes=None, log=image.log, row_id=row_id
                )
                raise RuntimeFailedError("artifacts.runtime.image_build_failed", image.log_tail.strip())
            if found is None:
                self._store.save_image_build(
                    username,
                    input_hash,
                    builder=kind,
                    image=image.image,
                    size_bytes=image.size_bytes,
                    log=image.log,
                    row_id=row_id,
                )
                image = image.image
        if registry is None:
            return UserImage(image)

        def credentials() -> tuple[str, str]:
            """Return a token that pulls only from the owner's repository."""
            token = registry.pull_credentials(owner)
            return token.username, token.password

        return UserImage(image, repository=registry.repository_uri(owner), credentials=credentials)

    @staticmethod
    def _build_image(
        builder: ImageBuilder,
        request: BuildRequest,
        budget: BudgetRuntime,
        job_id: str,
        on_start: Callable[[str], None],
    ) -> Any:
        """Build an image once, metered on the artifact's budget as a run's build is.

        Args:
            builder: The image builder.
            request: The build.
            budget: The artifact's budget runtime.
            job_id: The runtime row, which names the metered build.
            on_start: Gets the CodeBuild id when a remote build starts.

        Returns:
            The build result, or the build's error.
        """
        limits = BuildLimits.from_settings()
        kind = builder.kind

        def build() -> PaidResult[Any]:
            """Run the build and charge its started minutes, also for a failed build."""
            started = time.monotonic()
            try:
                value: Any = builder.build(request, on_start=on_start)
            except ImageBuildError as error:
                value = error
            charged = min(time.monotonic() - started, limits.timeout_seconds)
            return PaidResult(value=value, provider_usd=image_build_usd(kind, charged), evidence={"builder": kind})

        policy = ChargePolicy("sandbox")
        quote = operation_quote(
            {"builder": kind, "job": job_id},
            image_build_usd(kind, limits.timeout_seconds),
            policy,
            {"provider": kind, "timeout_seconds": limits.timeout_seconds},
        )
        return budget.execute(quote, policy, build, operation_key=f"artifact-image:{job_id}", cost_kind="sandbox")

    def _open(self, tag: str, job_id: str, app: AppSource, budget: BudgetRuntime, lifetime: float) -> SandboxSession:
        """Open a box and write the app tree and the helper into it.

        Args:
            tag: The box tag.
            job_id: The runtime row.
            app: The app.
            budget: The artifact's budget runtime.
            lifetime: The box's lifetime in seconds.

        Returns:
            The open box.

        Raises:
            RuntimeFailedError: The image did not build, or the box did not open.
        """
        image = self._image(budget.username, job_id, app, budget)
        try:
            session = self._open_box(self._spec(tag, job_id, app.manifest, lifetime, image), budget)
        except RuntimeFailedError:
            raise
        except Exception as error:
            logger.warning("An artifact box did not open: %s", error)
            raise RuntimeFailedError(
                "artifacts.runtime.network_unsupported"
                if app.manifest.network and "network" in str(error).lower()
                else "artifacts.runtime.unavailable"
            ) from error
        try:
            session.write_files({_HELPER: _HELPER_SOURCE, **{f"{_APP_DIR}/{p}": t for p, t in app.files.items()}})
        except Exception as error:
            session.close()
            raise RuntimeFailedError("artifacts.runtime.unavailable") from error
        return session

    def _run_build(self, session: SandboxSession, command: str) -> None:
        """Run the build command in the app folder.

        Args:
            session: The open box.
            command: The build command.

        Raises:
            RuntimeFailedError: ``build_failed`` with the log tail.
        """
        result = session.run(
            _bounded(f"cd {_APP_DIR} && {command}", _LOG_TAIL_CHARS, _BUILD_LOG), timeout_seconds=BUILD_TIMEOUT_SECONDS
        )
        if result.timed_out:
            # The timeout kills the wrapper before it prints the log, but the log file stays.
            log = session.run(f"tail -c {_LOG_TAIL_CHARS} {_BUILD_LOG} | {_ASCII}", timeout_seconds=30)
            raise RuntimeFailedError(
                "artifacts.runtime.build_failed", "the build passed 15 minutes\n" + _tail(log.stdout)
            )
        if not result.ok:
            raise RuntimeFailedError("artifacts.runtime.build_failed", _tail(result.stdout, result.stderr))

    def state(self, artifact: ArtifactRecord, version: int, content: str) -> RuntimeState:
        """Read the state of one version with no side effect.

        Args:
            artifact: The artifact.
            version: The version number.
            content: The version's content.

        Returns:
            The state.

        Raises:
            ManifestError: The content is not a valid app.
        """
        app = parse_app(content)
        base = RuntimeState("stopped", version, app.manifest.mode, app.manifest.network)
        if app.manifest.mode == "bundle":
            if app.manifest.build is None:
                return replace(base, state="built")
            row = find_runtime_job(self._engine, artifact.id, "build", version)
            with self._lock:
                running = (artifact.id, version) in self._builds
            # A restart leaves its build "building"; "stopped" makes the pane open it again.
            if row is None or (row.status == "building" and not running):
                return replace(base, state="stopped")
            tail = (row.result or {}).get("log_tail")
            return replace(base, state=row.status, error_code=row.error_code, log_tail=tail)
        with self._lock:
            live = self._live.get(artifact.id)
            if live is not None and live.version == version:
                return replace(base, state=live.state, error_code=live.error_code, log_tail=live.tail or None)
        row = find_runtime_job(self._engine, artifact.id, "server", version)
        if row is None or row.status != "stopped":
            return base
        return replace(base, error_code=row.error_code, log_tail=(row.result or {}).get("log_tail"))

    def open(self, artifact: ArtifactRecord, version: int, content: str) -> RuntimeState:
        """Start the build or the server of one version, or return the one that runs.

        Args:
            artifact: The artifact.
            version: The version number.
            content: The version's content.

        Returns:
            The state after the call: ``building`` or ``starting`` while the
            background work runs.

        Raises:
            ManifestError: The content is not a valid app.
            BudgetNeededError: The artifact has no budget yet.
            AccountFundsError: The account has no funds for a budget.
            CapReachedError: The budget is spent to its cap.
            RuntimeLimitError: The user already has the most live servers.
        """
        app = parse_app(content)
        self.start_sweeper()
        if app.manifest.mode == "bundle":
            return self._open_bundle(artifact, version, app)
        return self._open_server(artifact, version, app)

    def _open_bundle(self, artifact: ArtifactRecord, version: int, app: AppSource) -> RuntimeState:
        """Start the build of a version once, or return its kept state.

        Args:
            artifact: The artifact.
            version: The version number.
            app: The app.

        Returns:
            The build state.
        """
        base = RuntimeState("built", version, "bundle", app.manifest.network)
        if app.manifest.build is None:
            return base
        key = (artifact.id, version)
        # The key is taken before the row is read, so two opens never start two paid builds.
        with self._lock:
            if key in self._builds:
                return replace(base, state="building")
            self._builds.add(key)
        try:
            row = find_runtime_job(self._engine, artifact.id, "build", version)
            # A "building" row is stale here: this process holds the key. A transient
            # failure is not the app's fault, so the next open builds again.
            if row is not None and row.status != "building" and row.error_code != _TRANSIENT:
                with self._lock:
                    self._builds.discard(key)
                return replace(
                    base, state=row.status, error_code=row.error_code, log_tail=(row.result or {}).get("log_tail")
                )
            budget = self._budget(artifact)
            request = {"runtime": "build", "version": version}
            job_id = save_runtime_job(
                self._engine, artifact_id=artifact.id, username=artifact.username, request=request, status="building"
            )
        except BaseException:
            with self._lock:
                self._builds.discard(key)
            raise

        def work() -> None:
            """Build the version and keep its output or its failure."""
            try:
                status, result, code = self._build(job_id, app, budget)
            except Exception:
                logger.exception("An artifact build failed to run")
                status, result, code = "build_failed", {"log_tail": ""}, _TRANSIENT
            # The key is held until the row is final: a free key with a "building" row reads
            # as a restart's stale build, and the next open would pay for a second build.
            try:
                save_runtime_job(
                    self._engine,
                    artifact_id=artifact.id,
                    username=artifact.username,
                    request=request,
                    status=status,
                    job_id=job_id,
                    result=result,
                    error_code=code,
                )
            finally:
                with self._lock:
                    self._builds.discard(key)

        self._spawn(work)
        return replace(base, state="building")

    def _build(self, job_id: str, app: AppSource, budget: BudgetRuntime) -> tuple[str, dict[str, Any], str | None]:
        """Build a bundle in a box and read its output.

        Args:
            job_id: The build's row.
            app: The app.
            budget: The artifact's budget runtime.

        Returns:
            The status, the result and the error code.
        """
        tag = f"artifact-build-{job_id}"
        try:
            session = self._open(tag, job_id, app, budget, BUILD_TIMEOUT_SECONDS + 300)
        except RuntimeFailedError as failure:
            return "build_failed", {"log_tail": failure.tail}, failure.code
        try:
            self._run_build(session, app.manifest.build or "true")
            root = posixpath.join(_APP_DIR, app.manifest.output_dir)
            pack = f"python3 {_HELPER} pack {shlex.quote(root)} {_OUTPUT} {MAX_OUTPUT_BYTES} && cat {_OUTPUT}"
            # Base64 makes the packed files a third larger than the files.
            packed = session.run(_bounded(pack, 2 * MAX_OUTPUT_BYTES, _BUILD_LOG), timeout_seconds=120)
            try:
                files = json.loads(packed.stdout) if packed.ok else None
            except ValueError:
                files = None
            if not isinstance(files, dict):
                raise RuntimeFailedError("artifacts.runtime.build_failed", _tail(packed.stdout, packed.stderr))
            return "built", {"files": files}, None
        except RuntimeFailedError as failure:
            return "build_failed", {"log_tail": failure.tail}, failure.code
        finally:
            session.close()

    def _open_server(self, artifact: ArtifactRecord, version: int, app: AppSource) -> RuntimeState:
        """Start the server of a version, or return the one that runs.

        Args:
            artifact: The artifact.
            version: The version number.
            app: The app.

        Returns:
            The server state.
        """
        base = RuntimeState("starting", version, "server", app.manifest.network)
        if (running := self._running(artifact.id, version)) is not None:
            return replace(base, state=running)
        budget = self._budget(artifact)
        tag = f"artifact-server-{uuid.uuid4().hex}"
        request = {"runtime": "server", "version": version, "tag": tag}
        port = app.manifest.port or 0
        entry = _Live("", artifact.username, artifact.id, version, tag, port, app.manifest.network, artifact.budget_id)
        # The check and the reservation share one lock hold, so two opens cannot pass the
        # limit together or start two servers for one artifact.
        with self._lock:
            live = self._live.get(artifact.id)
            if live is not None and live.version == version and live.state in ("starting", "live"):
                live.last_used = time.monotonic()
                return replace(base, state=live.state)
            mine = {
                held.artifact_id
                for held in self._live.values()
                if held.username == artifact.username
                and held.artifact_id != artifact.id
                and held.state in ("starting", "live")
            }
            if len(mine) >= MAX_SERVERS_PER_USER:
                raise RuntimeLimitError
            old = self._live.pop(artifact.id, None)
            self._live[artifact.id] = entry
        try:
            if old is not None:
                self._retire(old, None)
            # One server per artifact: any other live row of it is a restart's orphan. Rows of
            # the user's other artifacts stay; a concurrent open may have just saved one.
            for row in live_runtime_jobs(self._engine, username=artifact.username):
                if row.artifact_id != artifact.id:
                    continue
                # A newer open of another version may hold the slot and its row by now.
                with self._lock:
                    held = any(other.tag == (row.request or {}).get("tag") for other in self._live.values())
                if not held:
                    self._stop_row(row.id, row.request, row.artifact_id, row.username)
            job_id = save_runtime_job(
                self._engine, artifact_id=artifact.id, username=artifact.username, request=request, status="starting"
            )
        except BaseException:
            with self._lock:
                if self._live.get(artifact.id) is entry:
                    del self._live[artifact.id]
            raise
        with self._lock:
            entry.job_id = job_id

        def work() -> None:
            """Start the server and wait until it answers."""
            try:
                session = self._open(tag, job_id, app, budget, SERVER_LIFETIME_SECONDS)
            except RuntimeFailedError as failure:
                self._fail(entry, failure)
                return
            except Exception:
                logger.exception("An artifact server failed to start")
                self._fail(entry, RuntimeFailedError("artifacts.runtime.unavailable"))
                return
            with self._lock:
                entry.session = session
                current = self._live.get(artifact.id) is entry
            if not current:
                # A newer open replaced this server while its box opened.
                session.close()
                return
            try:
                if app.manifest.build:
                    self._run_build(session, app.manifest.build)
                start = shlex.quote(app.manifest.start or "")
                session.run(f"cd {_APP_DIR} && (nohup sh -c {start} > ../{_SERVER_LOG} 2>&1 &)", timeout_seconds=30)
                ready = session.run(
                    f"python3 {_HELPER} probe {port} {START_TIMEOUT_SECONDS} > /dev/null 2>&1",
                    timeout_seconds=START_TIMEOUT_SECONDS + 15,
                )
                if not ready.ok:
                    log = session.run(_SERVER_LOG_TAIL, timeout_seconds=30)
                    raise RuntimeFailedError("artifacts.runtime.start_failed", _tail(log.stdout))
            except RuntimeFailedError as failure:
                self._fail(entry, failure)
                return
            except Exception:
                logger.exception("An artifact server failed to start")
                self._fail(entry, RuntimeFailedError("artifacts.runtime.unavailable"))
                return
            with self._lock:
                current = self._live.get(artifact.id) is entry
                if current:
                    entry.state = "live"
                    entry.last_used = time.monotonic()
            if not current:
                session.close()
                return
            save_runtime_job(
                self._engine,
                artifact_id=artifact.id,
                username=artifact.username,
                request=request,
                status="live",
                job_id=job_id,
            )

        self._spawn(work)
        with self._lock:
            return replace(base, state=entry.state, error_code=entry.error_code, log_tail=entry.tail or None)

    def _running(self, artifact_id: str, version: int) -> str | None:
        """Mark a server of this version used, and return its state, when it starts or runs.

        Args:
            artifact_id: The artifact.
            version: The version number.

        Returns:
            ``starting`` or ``live``, or None when no such server runs here.
        """
        with self._lock:
            live = self._live.get(artifact_id)
            if live is None or live.version != version or live.state not in ("starting", "live"):
                return None
            live.last_used = time.monotonic()
            return live.state

    def _fail(self, entry: _Live, failure: RuntimeFailedError) -> None:
        """Stop a server whose start failed, and keep why.

        Args:
            entry: The server.
            failure: The typed failure.
        """
        with self._lock:
            entry.state = "failed"
            entry.error_code = failure.code
            entry.tail = failure.tail
            session, entry.session = entry.session, None
        if session is not None:
            session.close()
        self._save_stopped(entry, failure.code, failure.tail)

    def _save_stopped(self, entry: _Live, code: str | None, tail: str = "") -> None:
        """Mark a server's row stopped.

        Args:
            entry: The server.
            code: Why it stopped, or None for an idle stop.
            tail: The end of its log.
        """
        save_runtime_job(
            self._engine,
            artifact_id=entry.artifact_id,
            username=entry.username,
            request={"runtime": "server", "version": entry.version, "tag": entry.tag},
            status="stopped",
            job_id=entry.job_id,
            result={"log_tail": tail} if tail else None,
            error_code=code,
        )

    def _stop_row(self, job_id: str, request: Mapping[str, Any], artifact_id: str, username: str) -> None:
        """Stop the boxes of a server row that no session here holds, and mark it stopped.

        Args:
            job_id: The row.
            request: The row's request, which names the box tag.
            artifact_id: The artifact.
            username: The owner.
        """
        tag = request.get("tag")
        if isinstance(tag, str):
            try:
                self._stop_tag(tag)
            except Exception:
                logger.exception("The sweep of artifact server %s failed", job_id)
        save_runtime_job(
            self._engine,
            artifact_id=artifact_id,
            username=username,
            request=dict(request),
            status="stopped",
            job_id=job_id,
        )

    def stop(self, artifact_id: str, code: str | None = None, *, entry: _Live | None = None) -> None:
        """Stop the server of an artifact that this process started.

        Args:
            artifact_id: The artifact.
            code: Why it stopped, or None for an idle stop.
            entry: Stop only this server; a newer server of the artifact keeps running.
        """
        with self._lock:
            current = self._live.get(artifact_id)
            if current is None or (entry is not None and current is not entry):
                return
            del self._live[artifact_id]
        self._retire(current, code)

    def _retire(self, entry: _Live, code: str | None) -> None:
        """Close the box of a server that left the registry, and mark its row stopped.

        Args:
            entry: The server, already out of the registry.
            code: Why it stopped, or None for an idle stop.
        """
        with self._lock:
            session, entry.session = entry.session, None
            failed = entry.state == "failed"
            entry.state = "stopped"
        if session is not None:
            try:
                session.close()
            except Exception:
                logger.exception("An artifact server did not close")
        # A failed start already saved its row with the failure code and log tail.
        if not failed and entry.job_id:
            self._save_stopped(entry, code)

    def sweep(self, *, now: float | None = None) -> int:
        """Stop idle servers, servers whose artifact is gone and servers a restart left behind.

        Args:
            now: The monotonic time; the clock when None.

        Returns:
            The number of servers stopped.
        """
        clock = time.monotonic() if now is None else now
        with self._lock:
            entries = list(self._live.values())
        stopped = 0
        for entry in entries:
            gone = artifact_owner(self._engine, entry.artifact_id) is None
            # A start ends by its own build and probe timeouts, so only a live server goes idle.
            if gone or (entry.state == "live" and clock - entry.last_used > IDLE_SECONDS):
                if gone:
                    with self._lock:
                        if self._live.get(entry.artifact_id) is not entry:
                            continue
                        del self._live[entry.artifact_id]
                        session, entry.session = entry.session, None
                    if session is not None:
                        session.close()
                    else:
                        self._stop_tag(entry.tag)
                else:
                    with self._lock:
                        if self._live.get(entry.artifact_id) is not entry:
                            continue
                    self.stop(entry.artifact_id, entry=entry)
                stopped += 1
        with self._lock:
            held = {entry.tag for entry in self._live.values()}
        cutoff = datetime.now(UTC) - timedelta(seconds=IDLE_SECONDS)
        for row in live_runtime_jobs(self._engine):
            if (row.request or {}).get("tag") not in held and row.updated_at < cutoff:
                self._stop_row(row.id, row.request, row.artifact_id, row.username)
                stopped += 1
        return stopped

    def start_sweeper(self) -> None:
        """Start the background sweep of this process once; a second call does nothing."""
        with self._lock:
            if self._sweeper is not None and self._sweeper.is_alive():
                return

            def loop() -> None:
                """Sweep once a minute while the process runs."""
                while True:
                    time.sleep(SWEEP_SECONDS)
                    try:
                        self.sweep()
                    except Exception:
                        logger.exception("The artifact server sweep failed")

            self._sweeper = threading.Thread(target=loop, name="artifact-runtime-sweep", daemon=True)
            self._sweeper.start()

    def serve(
        self,
        artifact: ArtifactRecord,
        version: int,
        content: str,
        method: str,
        path: str,
        headers: Mapping[str, str],
        body: bytes,
        base: str,
    ) -> FrameResponse:
        """Answer one frame request from a built bundle or a live server.

        Args:
            artifact: The artifact.
            version: The version the ticket opens.
            content: The version's content.
            method: The HTTP method.
            path: The path in the app, with its query.
            headers: The request headers.
            body: The request body.
            base: The frame's path prefix, for a redirect inside the app.

        Returns:
            The response; 409 when the version is not built or not live.
        """
        app = parse_app(content)
        if app.manifest.mode == "bundle":
            return self._serve_bundle(artifact, version, app, method, path)
        return self._proxy(artifact, version, method, path, headers, body, base)

    def _serve_bundle(
        self, artifact: ArtifactRecord, version: int, app: AppSource, method: str, path: str
    ) -> FrameResponse:
        """Serve one file of a built bundle.

        Args:
            artifact: The artifact.
            version: The version.
            app: The app.
            method: The HTTP method.
            path: The path in the app.

        Returns:
            The file, 404 when it is missing, or 405 for a method other than GET and HEAD.
        """
        if method not in ("GET", "HEAD"):
            return FrameResponse(405, b"")
        name = unquote(path.split("?", 1)[0].split("#", 1)[0]).lstrip("/")
        if not name or name.endswith("/"):
            name += "index.html"
        name = posixpath.normpath(name)
        if app.manifest.build is None:
            root = app.manifest.output_dir
            full = name if root == "." else posixpath.join(root, name)
            text = app.files.get(full)
            data = text.encode("utf-8") if text is not None else None
        else:
            files = self._bundle_files(artifact.id, version)
            if files is None:
                return FrameResponse(409, b"")
            encoded = files.get(name)
            data = base64.b64decode(encoded) if isinstance(encoded, str) else None
        if data is None:
            return FrameResponse(404, b"", {"content-type": "text/plain; charset=utf-8"})
        return FrameResponse(200, b"" if method == "HEAD" else data, {"content-type": _content_type(name)})

    def _bundle_files(self, artifact_id: str, version: int) -> dict[str, Any] | None:
        """Return the output files of a built version, from the cache or the store.

        Args:
            artifact_id: The artifact.
            version: The version number.

        Returns:
            The files by path, as base64, or None when the version is not built.
        """
        key = (artifact_id, version)
        with self._lock:
            files = self._bundles.get(key)
            if files is not None:
                self._bundles.move_to_end(key)
                return files
        row = find_runtime_job(self._engine, artifact_id, "build", version)
        if row is None or row.status != "built":
            return None
        files = (row.result or {}).get("files", {})
        with self._lock:
            self._bundles[key] = files
            while len(self._bundles) > _KEPT_BUNDLES:
                self._bundles.popitem(last=False)
        return files

    def _proxy(
        self,
        artifact: ArtifactRecord,
        version: int,
        method: str,
        path: str,
        headers: Mapping[str, str],
        body: bytes,
        base: str,
    ) -> FrameResponse:
        """Run one request against the live server, inside its box.

        Args:
            artifact: The artifact.
            version: The version.
            method: The HTTP method.
            path: The path in the app, with its query.
            headers: The request headers.
            body: The request body.
            base: The frame's path prefix.

        Returns:
            The server's response, 409 when it is not live or its process ended, or 502 when the request failed.
        """
        with self._lock:
            entry = self._live.get(artifact.id)
            if entry is None or entry.version != version or entry.state != "live" or entry.session is None:
                return FrameResponse(409, b"")
            session = entry.session
            now = time.monotonic()
            entry.last_used = now
            touch = now - entry.last_touch > TOUCH_SECONDS
            if touch:
                entry.last_touch = now
        if touch:
            touch_runtime_job(self._engine, entry.job_id)
        if len(body) > MAX_REQUEST_BYTES:
            return FrameResponse(413, b"")
        forwarded = {name: value for name, value in headers.items() if name.lower() in _FORWARD_HEADERS}
        request = {
            "method": method,
            "path": "/" + path.lstrip("/"),
            "headers": forwarded,
            "body": base64.b64encode(body).decode() if body else "",
            "timeout": REQUEST_TIMEOUT_SECONDS,
        }
        name = f".skynet_req_{uuid.uuid4().hex}.json"
        try:
            session.write_files({name: json.dumps(request)})
            result = session.run(
                # Base64 makes the body a third larger; the headers fit in the rest.
                _bounded(
                    f"python3 {_HELPER} fetch {entry.port} {name} {MAX_RESPONSE_BYTES}",
                    2 * MAX_RESPONSE_BYTES,
                    f"{name}.out",
                ),
                timeout_seconds=REQUEST_TIMEOUT_SECONDS + 5,
            )
        except Exception as error:
            self._lost(entry, error)
            return FrameResponse(409, b"")
        if result.exit_code == _REFUSED:
            # A crashed server would stay "live" and answer 502 forever; failed lets the pane start it again.
            try:
                tail = _tail(session.run(_SERVER_LOG_TAIL, timeout_seconds=30).stdout)
            except Exception:
                tail = ""
            self._fail(entry, RuntimeFailedError("artifacts.runtime.start_failed", tail))
            return FrameResponse(409, b"")
        if not result.ok:
            return FrameResponse(502, b"")
        try:
            answer = json.loads(result.stdout.strip().splitlines()[-1])
            data = base64.b64decode(answer["body"])
            status = int(answer["status"])
            pairs = answer.get("headers", [])
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            return FrameResponse(502, b"")
        # The app can replace the helper, so the answer's shape is not trusted.
        if not 100 <= status <= 599 or not isinstance(pairs, list):
            return FrameResponse(502, b"")
        kept: dict[str, str] = {}
        for pair in pairs:
            if not isinstance(pair, list) or len(pair) != 2:
                continue
            key, value = str(pair[0]).lower(), str(pair[1])
            if key not in _RETURN_HEADERS or "\r" in value or "\n" in value:
                continue
            if key == "location":
                location = _app_location(value, base)
                if location is None:
                    continue
                value = location
            kept[key] = value
        return FrameResponse(status, data, kept)

    def _lost(self, entry: _Live, error: BaseException) -> None:
        """Stop a server whose box no longer answers, and keep why.

        A box at its budget cap ends at its funded limit, so a failed call
        with a spent budget is the cap stop.

        Args:
            entry: The server.
            error: The failure of the call into the box.
        """
        logger.info("An artifact server stopped answering: %s", error)
        code = "artifacts.runtime.unavailable"
        if entry.budget_id is not None:
            try:
                state = budget_state(BudgetService(engine=self._engine).get(entry.budget_id, entry.username))
                if state.spent_cents >= state.cap_cents:
                    code = "artifacts.runtime.cap_reached"
            except Exception:
                logger.exception("The budget of a stopped artifact server did not load")
        self.stop(entry.artifact_id, code, entry=entry)
