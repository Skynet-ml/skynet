"""Build the app kind of artifact in a sandbox (SKY-1055).

An ``app`` artifact's content is JSON: a ``manifest`` and a ``files`` tree of
text files. An app is a static bundle. A sandbox runs the build command once
for each version, and Skynet keeps the output with the version. With no build
command, the tree itself is the bundle and Skynet opens no sandbox. No box
runs a server and no box opens a port.

The pane shows the bundle's ``index.html`` in its sandboxed frame, as it shows
an html artifact, and the frame loads the other files of the bundle from the
frame route. The frame's data calls go through the artifact bridge.

Boxes come from the protected runtime of the runs, so local mode uses the
local Docker provider and every other deployment uses Vercel. The network is
off unless the manifest asks for it. Each box runs on the artifact's budget
(SKY-1050), so its sandbox time is metered on the same path as a run's. A
bespoke image builds on the image build path of the runs.

The build claim is a database row, so two opens in two API processes never
start two paid builds of one version.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import logging
import mimetypes
import posixpath
import shlex
import tempfile
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from ...billing.artifact_budget import BudgetNeededError, CapReachedError, budget_state, has_funds
from ...billing.budgets import AccountFundsError, BudgetService
from ...billing.operation_pricing import ChargePolicy, image_build_usd, operation_quote
from ...billing.protected_execution import protected_image
from ...billing.runtime import BudgetRuntime, PaidResult
from ...config import Settings
from ...sandbox.bridge import protected_runtime
from ...sandbox.capabilities import SandboxSpecError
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
    RuntimeJobRecord,
    claim_runtime_build,
    find_runtime_job,
    save_runtime_job,
)
from ...worker.repo_staging import image_builder, still_held
from ..optimization.blackbox.sandbox_contract import JOB_TAG, SandboxSession, SandboxSpec, UserImage

logger = logging.getLogger(__name__)

MAX_TREE_BYTES = 50 * 1024 * 1024
BUILD_TIMEOUT_SECONDS = 15 * 60
# A failure that is not the app's fault; the next open builds the version again.
_TRANSIENT = "artifacts.runtime.unavailable"
# A deployment refusal opens no paid box and is not the app's fault, so the
# next open tries again; a change of the deployment then clears it.
_RETRYABLE = frozenset({_TRANSIENT, "artifacts.runtime.image_unsupported", "artifacts.runtime.network_unsupported"})
# The served-file cache counts bytes, since one bundle can be as large as the 50 MB tree.
# It keeps the newest bundle even above the cap, and drops older ones to fit.
_KEPT_BUNDLE_BYTES = 32 * 1024 * 1024
# The kept output of a build sits in one database row, as base64.
MAX_OUTPUT_BYTES = 10 * 1024 * 1024
# The ticket is in every URL the frame loads, so it must outlast a long session in one page.
TICKET_SECONDS = 4 * 60 * 60
_ENTRY = "index.html"
_LOG_TAIL_CHARS = 4000
_APP_DIR = "app"
_HELPER = ".skynet_runtime.py"
_OUTPUT = ".skynet_output.json"
_BUILD_LOG = ".skynet_build.log"
# The app's commands run as the same user as the helper and can replace it, so
# the box itself cuts every output the API reads to a size and to ASCII text.
_ASCII = "LC_ALL=C tr -c '\\11\\12\\15\\40-\\176' '?'"
_MANIFEST_KEYS = frozenset({"mode", "build", "output_dir", "image", "network"})

# The helper runs inside the box and packs the build output for the API.
_HELPER_SOURCE = r"""
import base64, json, os, sys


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
    if "index.html" not in files:
        print(f"the output folder {root} has no index.html after the build", file=sys.stderr)
        return 3
    with open(out, "w") as handle:
        json.dump(files, handle)
    return 0


if __name__ == "__main__":
    # The build command passes the verb ``pack`` first.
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


class RuntimeFailedError(Exception):
    """A typed failure of a build."""

    def __init__(self, code: str, tail: str = "") -> None:
        """Keep the error code and the log tail.

        Args:
            code: An ``artifacts.runtime.*`` error code.
            tail: The end of the build log.
        """
        super().__init__(code)
        self.code = code
        self.tail = tail


@dataclass(frozen=True)
class Manifest:
    """How an app artifact builds."""

    build: str | None = None
    output_dir: str = "."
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
    network: bool
    error_code: str | None = None
    log_tail: str | None = None


@dataclass(frozen=True)
class FrameResponse:
    """One response to the frame."""

    status: int
    body: bytes
    headers: dict[str, str] = field(default_factory=dict)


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


def _decoded(files: Any) -> dict[str, bytes]:
    """Decode the packed output files of a build.

    Args:
        files: The packed files by path, as base64.

    Returns:
        The files by path; an entry that is not base64 text is left out.
    """
    decoded: dict[str, bytes] = {}
    if not isinstance(files, dict):
        return decoded
    for name, encoded in files.items():
        if isinstance(name, str) and isinstance(encoded, str):
            try:
                decoded[name] = base64.b64decode(encoded, validate=True)
            except (binascii.Error, ValueError):
                continue
    return decoded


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
    # A server would need an open port in the box, and no box opens one.
    if raw.get("mode", "bundle") != "bundle":
        raise ManifestError("an app is a static bundle; mode must be bundle")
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
    output = _safe_path(raw.get("output_dir", "dist" if build else "."), "output_dir", allow_dot=True)
    if build is None and dockerfile is not None:
        raise ManifestError("an app with a Dockerfile needs a build command")
    if build is None and (_ENTRY if output == "." else posixpath.join(output, _ENTRY)) not in files:
        raise ManifestError(f"an app with no build command needs {_ENTRY} in output_dir")
    return AppSource(Manifest(build, output, dockerfile=dockerfile, network=network), files)


def _for_artifact(artifact: ArtifactRecord, app: AppSource) -> AppSource:
    """Turn off a shared app's network until its receiver turns it on (SKY-1057).

    The sharer writes the manifest, so its ``network`` flag alone must not open
    the receiver's build box.

    Args:
        artifact: The artifact, with its setup stage.
        app: The parsed app.

    Returns:
        The app, with the manifest's network off when the receiver did not turn it on.
    """
    if artifact.setup_state is None or artifact.network_enabled or not app.manifest.network:
        return app
    return replace(app, manifest=replace(app.manifest, network=False))


def _other_network(row: RuntimeJobRecord, network: bool) -> bool:
    """Tell whether a failed build ran with the other network setting.

    A receiver can turn a shared app's network on after a build failed
    without it, so that failure must not stay the version's result (SKY-1057).
    A row from before SKY-1057 has no network key; it counts as a match, so
    a kept failure stays kept and no paid build starts again.

    Args:
        row: The version's newest build row.
        network: Whether the build now has the network.

    Returns:
        True for a failure kept under the other network setting.
    """
    return (
        row.status not in ("built", "building") and "network" in row.request and bool(row.request["network"]) != network
    )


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
    """Builds the app artifacts and serves their built files."""

    def __init__(
        self,
        job_store: Any,
        settings: Settings,
        *,
        open_box: Callable[[SandboxSpec, BudgetRuntime | None], SandboxSession] | None = None,
        builder: Callable[[], ImageBuilder | None] | None = None,
        spawn: Callable[[Callable[[], None]], None] | None = None,
    ) -> None:
        """Bind the runtime to the store and the deployment.

        Args:
            job_store: The job store; its engine holds the artifact tables, and
                it keeps the image builds.
            settings: The app settings.
            open_box: Opens a box for a spec on a budget; the protected runtime when None.
            builder: Returns the image builder; the runs' builder when None.
            spawn: Runs a build in the background; a daemon thread when None.
        """
        self._store = job_store
        self._engine = job_store.engine
        self._settings = settings
        self._open_box = open_box or self._protected_box
        self._builder = builder or (lambda: image_builder(settings))
        self._spawn = spawn or (lambda work: threading.Thread(target=work, daemon=True).start())
        self._lock = threading.Lock()
        # A version's bundle does not change, so a frame's many file requests load and parse it once.
        self._bundles: OrderedDict[tuple[str, int], dict[str, bytes]] = OrderedDict()
        self._loading: dict[tuple[str, int], threading.Lock] = {}
        self._bundle_bytes = 0

    def _protected_box(self, spec: SandboxSpec, budget: BudgetRuntime | None) -> SandboxSession:
        """Open a box on the protected runtime of the runs.

        Args:
            spec: The box.
            budget: The artifact's budget runtime.

        Returns:
            The open box.

        Raises:
            RuntimeFailedError: The deployment has no pinned sandbox image.
            UnpricedOperationError: Docker or the app's own sandbox image is not ready.
        """
        image = protected_image(self._settings)
        if image is None:
            raise RuntimeFailedError("artifacts.runtime.unavailable")
        return protected_runtime(self._settings, image=image, budget=budget).open(spec)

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
            if found is not None and not still_held(registry, kind, owner, found["image"]):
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
            # Only a typed spec refusal is kept; any other error, also one that names the
            # network, is transient, so the next open builds the version again.
            raise RuntimeFailedError(
                "artifacts.runtime.network_unsupported"
                if app.manifest.network and isinstance(error, SandboxSpecError)
                else _TRANSIENT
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

    @staticmethod
    def _stale_before() -> datetime:
        """Return the time before which a "building" row is a lost build.

        A build that runs ends by the image build timeout, the build timeout
        and the box's lifetime, so an older "building" row belongs to a
        process that stopped.

        Returns:
            The cutoff.
        """
        limit = BuildLimits.from_settings().timeout_seconds + BUILD_TIMEOUT_SECONDS + 600
        return datetime.now(UTC) - timedelta(seconds=limit)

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
        app = _for_artifact(artifact, parse_app(content))
        base = RuntimeState("built", version, app.manifest.network)
        if app.manifest.build is None:
            return base
        row = find_runtime_job(self._engine, artifact.id, "build", version)
        # A stopped process leaves its build "building"; "stopped" makes the pane open it again.
        # So does a failure under the other network setting, which the next open builds again.
        if (
            row is None
            or (row.status == "building" and row.updated_at < self._stale_before())
            or _other_network(row, app.manifest.network)
        ):
            return replace(base, state="stopped")
        tail = (row.result or {}).get("log_tail")
        return replace(base, state=row.status, error_code=row.error_code, log_tail=tail)

    def open(self, artifact: ArtifactRecord, version: int, content: str) -> RuntimeState:
        """Start the build of one version once, or return its kept state.

        Args:
            artifact: The artifact.
            version: The version number.
            content: The version's content.

        Returns:
            The state after the call: ``building`` while the build runs.

        Raises:
            ManifestError: The content is not a valid app.
            BudgetNeededError: The artifact has no budget yet.
            AccountFundsError: The account has no funds for a budget.
            CapReachedError: The budget is spent to its cap.
        """
        app = _for_artifact(artifact, parse_app(content))
        base = RuntimeState("built", version, app.manifest.network)
        if app.manifest.build is None:
            return base
        row = find_runtime_job(self._engine, artifact.id, "build", version)
        stale = self._stale_before()
        if row is not None and row.status == "building" and row.updated_at >= stale:
            return replace(base, state="building")
        # A transient failure or a deployment refusal is not the app's fault, so the next open builds again.
        if (
            row is not None
            and row.status != "building"
            and row.error_code not in _RETRYABLE
            and not _other_network(row, app.manifest.network)
        ):
            return replace(
                base, state=row.status, error_code=row.error_code, log_tail=(row.result or {}).get("log_tail")
            )
        budget = self._budget(artifact)
        request = {"runtime": "build", "version": version, "network": app.manifest.network}
        job_id = claim_runtime_build(
            self._engine,
            artifact_id=artifact.id,
            username=artifact.username,
            version=version,
            fresh_after=stale,
            retry_codes=_RETRYABLE,
            network=app.manifest.network,
        )
        if job_id is None:
            return replace(base, state="building")

        def work() -> None:
            """Build the version and keep its output or its failure."""
            try:
                status, result, code = self._build(job_id, app, budget)
            except Exception:
                logger.exception("An artifact build failed to run")
                status, result, code = "build_failed", {"log_tail": ""}, _TRANSIENT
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
            # The build command can replace the helper, so its output is not trusted to be base64.
            if len(_decoded(files)) != len(files):
                raise RuntimeFailedError(
                    "artifacts.runtime.build_failed", "the packed build output is not base64 text for each file"
                )
            # The frame shows the entry page, so a bundle without one can never open.
            if _ENTRY not in files:
                raise RuntimeFailedError(
                    "artifacts.runtime.build_failed", f"the build output has no {_ENTRY} in {app.manifest.output_dir}"
                )
            return "built", {"files": files}, None
        except RuntimeFailedError as failure:
            return "build_failed", {"log_tail": failure.tail}, failure.code
        finally:
            session.close()

    def entry(self, artifact: ArtifactRecord, version: int, content: str) -> str | None:
        """Return the bundle's ``index.html`` of a built version, which the pane shows in its frame.

        Args:
            artifact: The artifact.
            version: The version number.
            content: The version's content.

        Returns:
            The page's text, or None when the version is not built.

        Raises:
            ManifestError: The content is not a valid app.
        """
        answer = self.serve(artifact.id, version, lambda: content, "GET", _ENTRY)
        return answer.body.decode("utf-8", "replace") if answer.status == 200 else None

    def serve(self, artifact_id: str, version: int, load: Callable[[], str], method: str, path: str) -> FrameResponse:
        """Answer one request of the frame with a file of the built bundle.

        Args:
            artifact_id: The artifact.
            version: The version the ticket opens.
            load: Reads the version's content; called only when the bundle is not in the cache.
            method: The HTTP method.
            path: The path in the bundle, with its query.

        Returns:
            The file, 404 when it is missing, 405 for a method other than GET,
            or 409 when the version is not built.

        Raises:
            ManifestError: The content is not a valid app.
        """
        if method != "GET":
            return FrameResponse(405, b"")
        files = self._bundle_files(artifact_id, version, load)
        if files is None:
            return FrameResponse(409, b"")
        name = unquote(path.split("?", 1)[0].split("#", 1)[0]).lstrip("/")
        if not name or name.endswith("/"):
            name += "index.html"
        data = files.get(posixpath.normpath(name))
        if data is None:
            return FrameResponse(404, b"", {"content-type": "text/plain; charset=utf-8"})
        return FrameResponse(200, data, {"content-type": _content_type(name)})

    def _bundle_files(self, artifact_id: str, version: int, load: Callable[[], str]) -> dict[str, bytes] | None:
        """Return the files of a built version by path, from the cache or the store.

        Args:
            artifact_id: The artifact.
            version: The version number.
            load: Reads the version's content.

        Returns:
            The files by path in the bundle, or None when the version is not built.

        Raises:
            ManifestError: The content is not a valid app.
        """
        key = (artifact_id, version)
        with self._lock:
            files = self._cached(key)
            if files is not None:
                return files
            gate = self._loading.setdefault(key, threading.Lock())
        # A frame asks for many files at once; one request loads the version and the rest wait for it.
        with gate:
            with self._lock:
                files = self._cached(key)
                if files is not None:
                    return files
            try:
                app = parse_app(load())
                if app.manifest.build is None:
                    root = app.manifest.output_dir
                    prefix = "" if root == "." else f"{root}/"
                    files = {
                        name[len(prefix) :]: text.encode("utf-8")
                        for name, text in app.files.items()
                        if name.startswith(prefix)
                    }
                else:
                    row = find_runtime_job(self._engine, artifact_id, "build", version, with_result=True)
                    if row is None or row.status != "built":
                        return None
                    files = _decoded((row.result or {}).get("files"))
                with self._lock:
                    # A failed load drops its gate, so a later request can load the same
                    # key in parallel; count its bytes only once.
                    kept = self._cached(key)
                    if kept is not None:
                        return kept
                    self._bundles[key] = files
                    self._bundle_bytes += sum(len(data) for data in files.values())
                    # The newest bundle always stays, also above the cap, so a frame's
                    # many file requests never load a large bundle again.
                    while self._bundle_bytes > _KEPT_BUNDLE_BYTES and len(self._bundles) > 1:
                        _, dropped = self._bundles.popitem(last=False)
                        self._bundle_bytes -= sum(len(data) for data in dropped.values())
                return files
            finally:
                with self._lock:
                    if self._loading.get(key) is gate:
                        del self._loading[key]

    def _cached(self, key: tuple[str, int]) -> dict[str, bytes] | None:
        """Return a kept bundle and mark it as the newest; the caller holds the lock.

        Args:
            key: The artifact and the version.

        Returns:
            The files by path, or None when the bundle is not kept.
        """
        files = self._bundles.get(key)
        if files is not None:
            self._bundles.move_to_end(key)
        return files
