"""Routes that build and serve the app kind of artifact (SKY-1055). [INTERNAL]

``open`` starts the build of an app's static bundle, on the artifact's
budget. ``status`` reads the state. Once the version is built, both return
the bundle's ``index.html``, which the pane shows in its sandboxed frame. The
frame path serves the bundle's other files to that frame. No sandbox runs a
server, and no request reaches a sandbox.

The frame's requests carry no session: a sandboxed frame cannot send the
bearer. The open route returns a frame path with a short signed ticket for the
owner, one artifact and one version. A frame request with no valid ticket
needs the session: 401 without one, 404 for another user's artifact.
"""

from __future__ import annotations

import hashlib
import re
import threading
from collections import OrderedDict
from typing import Annotated, Any, Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send

from ...billing.artifact_budget import DEFAULT_CAP_CENTS, BudgetNeededError, CapReachedError
from ...billing.budgets import AccountFundsError, BudgetError
from ...config import settings
from ...service_gateway.artifacts.runtime import (
    ArtifactRuntime,
    ManifestError,
    RuntimeFailedError,
    RuntimeState,
    check_ticket,
    make_ticket,
)
from ...storage.artifacts import SETUP_PENDING, ArtifactNotFoundError, ArtifactRecord, ArtifactStore, artifact_head
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from .execution_budgets import budget_http_error

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]

_FRAME_METHODS = ["GET"]
_FRAME_PATH = re.compile(r"/artifacts/[^/]+/runtime/frame/[^/]+/")
# The raw path keeps its escapes; these characters stay as they are.
_PATH_SAFE = "/%:@!$&'()*+,;=-._~"
# The pane shows the bundle's page in its own frame, so the frame route serves only the
# files that page loads. A page load of the route would run the user's HTML on the API's domain.
_PAGE_DESTS = frozenset({"document", "iframe", "frame", "embed", "object"})
# Versions do not change, so the pane's status poll of an older version finds its number once.
_KEPT_SHAS = 256


def frame_user(request: Request, authorization: str | None = Header(default=None)) -> AuthenticatedUser | None:
    """Return the session user of a frame request, or None when it has no credential.

    Args:
        request: The request.
        authorization: The Authorization header.

    Returns:
        The user, or None without an Authorization header.
    """
    if not authorization:
        return None
    return get_authenticated_user(request, authorization)


FrameUserDep = Annotated[AuthenticatedUser | None, Depends(frame_user)]


# The body of ``POST /artifacts/{id}/runtime/open``.
class RuntimeOpenRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sha256: str | None = Field(
        default=None,
        pattern=r"^[0-9a-f]{64}$",
        description="The SHA-256 of the version content the pane shows; the latest version when absent.",
    )


# The state of one version of an app artifact.
class RuntimeStateResponse(BaseModel):
    state: Literal["building", "built", "build_failed", "stopped"]
    version: int
    network: bool = Field(description="Whether the app's build box has network access.")
    error_code: str | None = None
    log_tail: str | None = Field(default=None, description="The end of the build log after a failure.")
    frame_path: str | None = Field(
        default=None, description="The API path of the bundle's files, once the version is built."
    )
    entry_html: str | None = Field(
        default=None, description="The bundle's index.html, which the pane shows, once the version is built."
    )


def _frame_headers() -> dict[str, str]:
    """Return the headers of every frame response.

    The sandbox keeps a file that a browser shows as a page off the API
    origin, so its scripts cannot read the API's storage, and only the
    frontend may frame it.

    Returns:
        The headers.
    """
    ancestors = " ".join(settings.cors_origins_list) or "'none'"
    return {
        "Content-Security-Policy": f"sandbox allow-scripts allow-forms; frame-ancestors {ancestors}",
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "Cache-Control": "no-store",
        # The pane's frame has an opaque origin; this lets its module scripts and fetch calls load a file.
        "Access-Control-Allow-Origin": "null",
    }


class FramePreflightMiddleware:
    """Answer the CORS preflight of an app frame's own requests.

    The sandboxed frame has the origin ``null``, which the API's CORS list
    refuses. The frame route still checks its ticket on the real request.
    """

    def __init__(self, app: ASGIApp) -> None:
        """Wrap the app.

        Args:
            app: The next ASGI app.
        """
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Answer a frame preflight from the ``null`` origin, and pass every other request on.

        Args:
            scope: The ASGI scope.
            receive: The ASGI receive channel.
            send: The ASGI send channel.
        """
        if scope["type"] == "http" and scope["method"] == "OPTIONS" and _FRAME_PATH.search(scope["path"]):
            headers = Headers(scope=scope)
            if headers.get("origin") == "null" and "access-control-request-method" in headers:
                answer = Response(
                    status_code=204,
                    headers={
                        "Access-Control-Allow-Origin": "null",
                        "Access-Control-Allow-Methods": ", ".join(_FRAME_METHODS),
                        "Access-Control-Allow-Headers": headers.get("access-control-request-headers", ""),
                        "Access-Control-Max-Age": "600",
                    },
                )
                await answer(scope, receive, send)
                return
        await self.app(scope, receive, send)


def _app_path(request: Request, path: str) -> str:
    """Return the app path of a frame request with its escapes, so ``%2F`` stays one name.

    Args:
        request: The request.
        path: The decoded path parameter, for a scope with no raw path.

    Returns:
        The path after the ticket, percent-encoded.
    """
    raw = request.scope.get("raw_path")
    if isinstance(raw, bytes):
        # Some servers keep the query in the raw path; an escaped "?" stays "%3F".
        raw = raw.split(b"?", 1)[0]
    if isinstance(raw, bytes) and (match := _FRAME_PATH.search(raw.decode("latin-1"))):
        return quote(raw[match.end() :], safe=_PATH_SAFE)
    return quote(path, safe=_PATH_SAFE)


def create_artifact_runtime_router(*, job_store: Any, runtime: ArtifactRuntime | None = None) -> APIRouter:
    """Build the artifact runtime routes, or an empty router while ``artifacts_enabled`` is off.

    Args:
        job_store: Storage backend whose ``engine`` holds the artifact tables.
        runtime: The runtime; one bound to the job store when None.

    Returns:
        The router.
    """
    router = APIRouter()
    if not settings.artifacts_enabled:
        return router
    artifacts = ArtifactStore(job_store.engine)
    apps = runtime or ArtifactRuntime(job_store, settings)
    shas: OrderedDict[tuple[str, str], int] = OrderedDict()
    shas_lock = threading.Lock()

    def _app(username: str, artifact_id: str) -> ArtifactRecord:
        """Load the user's app artifact.

        Args:
            username: The user.
            artifact_id: The artifact.

        Returns:
            The artifact.

        Raises:
            DomainError: 404 when it does not exist for the user or a shared app
                waits for its setup stage (SKY-1057); 422 when it is not an app.
        """
        try:
            record = artifacts.get(username, artifact_id)
        except ArtifactNotFoundError:
            raise DomainError("artifacts.not_found", status=404) from None
        # The bridge answers the same way, so a pending share builds nothing and gets no frame ticket.
        if record.setup_state == SETUP_PENDING:
            raise DomainError("artifacts.not_found", status=404)
        if record.kind != "app":
            raise DomainError("artifacts.runtime.not_app", status=422)
        return record

    def _version(record: ArtifactRecord, sha256: str | None) -> tuple[int, str]:
        """Pick the version the pane shows.

        Args:
            record: The artifact.
            sha256: The SHA-256 of the content the pane shows, or None for the latest.

        Returns:
            The version number and its content.

        Raises:
            DomainError: 404 when no version has that content.
        """
        if sha256 is None or hashlib.sha256(record.content.encode("utf-8")).hexdigest() == sha256:
            return record.latest_version, record.content
        key = (record.id, sha256)
        with shas_lock:
            number = shas.get(key)
            if number is not None:
                shas.move_to_end(key)
        if number is not None:
            try:
                return number, artifacts.get_version(record.username, record.id, number).content
            except ArtifactNotFoundError:
                raise DomainError("artifacts.not_found", status=404) from None
        for version in artifacts.list_versions(record.username, record.id):
            if hashlib.sha256(version.content.encode("utf-8")).hexdigest() == sha256:
                with shas_lock:
                    shas[key] = version.number
                    while len(shas) > _KEPT_SHAS:
                        shas.popitem(last=False)
                return version.number, version.content
        raise DomainError("artifacts.not_found", status=404)

    def _response(record: ArtifactRecord, state: RuntimeState, content: str) -> RuntimeStateResponse:
        """Add the frame path and the bundle's page to a built state.

        Args:
            record: The artifact.
            state: The state.
            content: The version's content.

        Returns:
            The response.

        Raises:
            DomainError: 503 when the deployment cannot sign a ticket.
        """
        frame_path = entry = None
        if state.state == "built":
            entry = apps.entry(record, state.version, content)
            if entry is None:
                # The kept output can go between the state read and this read: the artifact's delete.
                raise DomainError("artifacts.not_found", status=404)
            try:
                ticket = make_ticket(settings, record.username, record.id, state.version)
            except RuntimeFailedError:
                raise DomainError("artifacts.runtime.unavailable", status=503) from None
            frame_path = f"/artifacts/{record.id}/runtime/frame/{ticket}/"
        return RuntimeStateResponse(
            state=state.state,  # type: ignore[arg-type]
            version=state.version,
            network=state.network,
            error_code=state.error_code,
            log_tail=state.log_tail,
            frame_path=frame_path,
            entry_html=entry,
        )

    def _invalid(error: ManifestError) -> DomainError:
        """Build the 422 for a manifest the runtime refuses.

        Args:
            error: The manifest error.

        Returns:
            The error, with the reason for the agent.
        """
        return DomainError("artifacts.runtime.invalid_manifest", status=422, reason=error.reason)

    @router.post(
        "/artifacts/{artifact_id}/runtime/open",
        response_model=RuntimeStateResponse,
        operation_id="artifact_runtime_open",
        summary="Build one version of an app artifact",
    )
    def open_runtime(
        artifact_id: str, user: AuthenticatedUserDep, body: RuntimeOpenRequest | None = None
    ) -> RuntimeStateResponse:
        """Start the build of the version the pane shows.

        Args:
            artifact_id: The artifact.
            user: The caller; must own the artifact.
            body: The version the pane shows.

        Returns:
            The state, with the frame path and the page once the version is built.

        Raises:
            DomainError: 404 for a missing or foreign artifact, or a shared app
                before its setup stage; 422 for a kind other than app or an invalid manifest; 409
                ``artifacts.runtime.budget_needed`` with no budget; 402 with
                no funds or at the cap.
        """
        record = _app(user.username, artifact_id)
        number, content = _version(record, body.sha256 if body else None)
        try:
            state = apps.open(record, number, content)
        except ManifestError as error:
            raise _invalid(error) from None
        except AccountFundsError:
            raise DomainError("billing.insufficient_funds", status=402) from None
        except BudgetNeededError:
            raise DomainError(
                "artifacts.runtime.budget_needed", status=409, default_cap_cents=DEFAULT_CAP_CENTS
            ) from None
        except CapReachedError as error:
            raise DomainError(
                "artifacts.runtime.cap_reached", status=402, spent_cents=error.spent_cents, cap_cents=error.cap_cents
            ) from None
        except BudgetError as error:
            raise budget_http_error(error) from error
        return _response(record, state, content)

    @router.get(
        "/artifacts/{artifact_id}/runtime/status",
        response_model=RuntimeStateResponse,
        operation_id="artifact_runtime_status",
        summary="Read the state of one version of an app artifact",
    )
    def runtime_status(
        artifact_id: str,
        user: AuthenticatedUserDep,
        sha256: Annotated[str | None, Query(pattern=r"^[0-9a-f]{64}$")] = None,
    ) -> RuntimeStateResponse:
        """Read the state of the version the pane shows, with no side effect.

        Args:
            artifact_id: The artifact.
            user: The caller; must own the artifact.
            sha256: The SHA-256 of the content the pane shows, or None for the latest.

        Returns:
            The state, with the frame path and the page once the version is built.

        Raises:
            DomainError: 404 for a missing or foreign artifact; 422 for a kind other than app.
        """
        record = _app(user.username, artifact_id)
        number, content = _version(record, sha256)
        try:
            state = apps.state(record, number, content)
        except ManifestError as error:
            raise _invalid(error) from None
        return _response(record, state, content)

    @router.api_route(
        "/artifacts/{artifact_id}/runtime/frame/{ticket}/{path:path}",
        methods=_FRAME_METHODS,
        operation_id="artifact_runtime_frame",
        summary="Serve one file of an app's built bundle",
        include_in_schema=False,
    )
    async def frame(artifact_id: str, ticket: str, path: str, request: Request, user: FrameUserDep) -> Response:
        """Serve one file of the built bundle to the pane's frame.

        Args:
            artifact_id: The artifact.
            ticket: The frame ticket from the open route.
            path: The path in the bundle.
            request: The request.
            user: The session user, or None for a frame request.

        Returns:
            The file, with the frame's security headers.

        Raises:
            DomainError: 401 with no valid ticket and no session; 404 for
                another user's artifact, a page load, or a pending setup stage.
        """
        if request.headers.get("sec-fetch-dest") in _PAGE_DESTS:
            raise DomainError("artifacts.not_found", status=404)
        head = await run_in_threadpool(artifact_head, job_store.engine, artifact_id)
        owner = head.username if head is not None else None
        version = check_ticket(settings, ticket, owner, artifact_id) if owner is not None else None
        if version is None:
            if user is None:
                raise DomainError("artifacts.runtime.ticket", status=401)
            if user.username != owner:
                raise DomainError("artifacts.not_found", status=404)
        # A shared app serves no file before its receiver confirms the setup stage, as open and status.
        if head is None or head.setup_state == SETUP_PENDING:
            raise DomainError("artifacts.not_found", status=404)
        if head.kind != "app":
            raise DomainError("artifacts.runtime.not_app", status=422)
        number = head.latest_version if version is None else version

        def load() -> str:
            """Read the version's content, which the runtime needs only when its bundle is not cached.

            Returns:
                The content.
            """
            return artifacts.get_version(head.username, artifact_id, number).content

        try:
            answer = await run_in_threadpool(
                apps.serve, artifact_id, number, load, request.method, _app_path(request, path)
            )
        except ArtifactNotFoundError:
            raise DomainError("artifacts.not_found", status=404) from None
        except ManifestError as error:
            raise _invalid(error) from None
        return Response(content=answer.body, status_code=answer.status, headers={**answer.headers, **_frame_headers()})

    return router
