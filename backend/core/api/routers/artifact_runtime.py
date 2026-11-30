"""Routes that build, start and serve the app kind of artifact (SKY-1055). [INTERNAL]

``open`` starts the build of a bundle or the server of an app, on the
artifact's budget. ``status`` reads the state. The frame path serves the built
bundle, or proxies one request to the live server inside its box.

The frame's requests carry no session: an iframe cannot send the bearer. The
open route returns a frame path with a short signed ticket for the owner, one
artifact and one version. A frame request with no valid ticket needs the
session: 401 without one, 404 for another user's artifact. The browser never
gets the sandbox address, and the proxy sends no user credential to the app.
"""

from __future__ import annotations

import hashlib
import re
from functools import partial
from typing import Annotated, Any, Literal
from urllib.parse import quote

from anyio import CapacityLimiter, to_thread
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
    MAX_REQUEST_BYTES,
    MAX_SERVERS_PER_USER,
    ArtifactRuntime,
    ManifestError,
    RuntimeFailedError,
    RuntimeLimitError,
    RuntimeState,
    check_ticket,
    make_ticket,
)
from ...storage.artifacts import ArtifactNotFoundError, ArtifactRecord, ArtifactStore, artifact_owner
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from .execution_budgets import budget_http_error

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]

_FRAME_METHODS = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"]
_FRAME_PATH = re.compile(r"/artifacts/[^/]+/runtime/frame/[^/]+/")
# The raw path keeps its escapes; these characters pass to the app as they are.
_PATH_SAFE = "/%:@!$&'()*+,;=-._~"
# A proxied call can hold a thread for a minute, so frame calls get their own threads
# and each user gets a few of them; the API's shared threadpool stays free.
FRAME_THREADS = 16
FRAME_CALLS_PER_USER = 6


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
    state: Literal["starting", "live", "building", "built", "build_failed", "stopped", "failed"]
    version: int
    mode: Literal["bundle", "server"]
    network: bool = Field(description="Whether the app's box has network access.")
    error_code: str | None = None
    log_tail: str | None = Field(default=None, description="The end of the build or server log after a failure.")
    frame_path: str | None = Field(
        default=None, description="The API path the frame loads, once the version is built or live."
    )


def _frame_headers() -> dict[str, str]:
    """Return the headers of every frame response.

    The sandbox keeps the page off the API origin, so its scripts cannot
    read the API's storage, and only the frontend may frame it.

    Returns:
        The headers.
    """
    ancestors = " ".join(settings.cors_origins_list) or "'none'"
    return {
        "Content-Security-Policy": f"sandbox allow-scripts allow-forms; frame-ancestors {ancestors}",
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "Cache-Control": "no-store",
        # The sandboxed page has an opaque origin; this lets its own fetch calls read the answer.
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
    # A restart leaves live rows and boxes behind; the sweep stops them even when no app opens.
    apps.start_sweeper()
    frame_threads = CapacityLimiter(FRAME_THREADS)
    user_calls: dict[str, CapacityLimiter] = {}

    def _app(username: str, artifact_id: str) -> ArtifactRecord:
        """Load the user's app artifact.

        Args:
            username: The user.
            artifact_id: The artifact.

        Returns:
            The artifact.

        Raises:
            DomainError: 404 when it does not exist for the user; 422 when it is not an app.
        """
        try:
            record = artifacts.get(username, artifact_id)
        except ArtifactNotFoundError:
            raise DomainError("artifacts.not_found", status=404) from None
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
        """
        if sha256 is None or hashlib.sha256(record.content.encode("utf-8")).hexdigest() == sha256:
            return record.latest_version, record.content
        for version in artifacts.list_versions(record.username, record.id):
            if hashlib.sha256(version.content.encode("utf-8")).hexdigest() == sha256:
                return version.number, version.content
        raise DomainError("artifacts.not_found", status=404)

    def _response(record: ArtifactRecord, state: RuntimeState) -> RuntimeStateResponse:
        """Add the frame path to a state that the frame can load.

        Args:
            record: The artifact.
            state: The state.

        Returns:
            The response.
        """
        frame_path = None
        if state.state in ("live", "built"):
            try:
                ticket = make_ticket(settings, record.username, record.id, state.version)
            except RuntimeFailedError:
                raise DomainError("artifacts.runtime.unavailable", status=503) from None
            frame_path = f"/artifacts/{record.id}/runtime/frame/{ticket}/"
        return RuntimeStateResponse(
            state=state.state,  # type: ignore[arg-type]
            version=state.version,
            mode=state.mode,
            network=state.network,
            error_code=state.error_code,
            log_tail=state.log_tail,
            frame_path=frame_path,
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
        summary="Build or start one version of an app artifact",
    )
    def open_runtime(
        artifact_id: str, user: AuthenticatedUserDep, body: RuntimeOpenRequest | None = None
    ) -> RuntimeStateResponse:
        """Start the build or the server of the version the pane shows.

        Args:
            artifact_id: The artifact.
            user: The caller; must own the artifact.
            body: The version the pane shows.

        Returns:
            The state, with the frame path once the frame can load it.

        Raises:
            DomainError: 404 for a missing or foreign artifact; 422 for a
                kind other than app or an invalid manifest; 409
                ``artifacts.runtime.budget_needed`` with no budget; 402 with
                no funds or at the cap; 429 at the server limit.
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
        except RuntimeLimitError:
            raise DomainError("artifacts.runtime.limit_reached", status=429, limit=MAX_SERVERS_PER_USER) from None
        except BudgetError as error:
            raise budget_http_error(error) from error
        return _response(record, state)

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
            The state, with the frame path once the frame can load it.

        Raises:
            DomainError: 404 for a missing or foreign artifact; 422 for a kind other than app.
        """
        record = _app(user.username, artifact_id)
        number, content = _version(record, sha256)
        try:
            state = apps.state(record, number, content)
        except ManifestError as error:
            raise _invalid(error) from None
        return _response(record, state)

    @router.api_route(
        "/artifacts/{artifact_id}/runtime/frame/{ticket}/{path:path}",
        methods=_FRAME_METHODS,
        operation_id="artifact_runtime_frame",
        summary="Serve one request of the app frame",
        include_in_schema=False,
    )
    async def frame(artifact_id: str, ticket: str, path: str, request: Request, user: FrameUserDep) -> Response:
        """Serve the built bundle, or proxy the request to the live server.

        Args:
            artifact_id: The artifact.
            ticket: The frame ticket from the open route.
            path: The path in the app.
            request: The request.
            user: The session user, or None for a frame request.

        Returns:
            The app's answer, with the frame's security headers.

        Raises:
            DomainError: 401 with no valid ticket and no session; 404 for
                another user's artifact; 413 for a body above the limit.
        """
        # The frame opens only in the pane: a top-level page load would serve the user's
        # HTML as a page on the API's domain.
        if request.headers.get("sec-fetch-dest") == "document":
            raise DomainError("artifacts.not_found", status=404)
        owner = await run_in_threadpool(artifact_owner, job_store.engine, artifact_id)
        version = check_ticket(settings, ticket, owner, artifact_id) if owner is not None else None
        if version is None:
            if user is None:
                raise DomainError("artifacts.runtime.ticket", status=401)
            if user.username != owner:
                raise DomainError("artifacts.not_found", status=404)
        username = owner or ""
        record = await run_in_threadpool(_app, username, artifact_id)
        if version is None:
            version = record.latest_version
        try:
            content = (
                record.content
                if version == record.latest_version
                else ((await run_in_threadpool(artifacts.get_version, username, artifact_id, version)).content)
            )
        except ArtifactNotFoundError:
            raise DomainError("artifacts.not_found", status=404) from None
        # Check the size before and during the read, so an oversized or chunked body never sits whole in memory.
        length = request.headers.get("content-length", "")
        if length and (
            not (length.isascii() and length.isdigit()) or len(length) > 20 or int(length) > MAX_REQUEST_BYTES
        ):
            raise DomainError("artifacts.runtime.too_large", status=413)
        received = bytearray()
        async for chunk in request.stream():
            received += chunk
            if len(received) > MAX_REQUEST_BYTES:
                raise DomainError("artifacts.runtime.too_large", status=413)
        body = bytes(received)
        # ``request.url`` rebuilds the URL from the decoded path, so an escaped "?" would move into the query.
        query = request.scope.get("query_string", b"").decode("latin-1")
        base = f"/artifacts/{artifact_id}/runtime/frame/{ticket}/"
        serve = partial(
            apps.serve,
            record,
            version,
            content,
            request.method,
            _app_path(request, path) + (f"?{query}" if query else ""),
            dict(request.headers),
            body,
            base,
        )
        calls = user_calls.setdefault(username, CapacityLimiter(FRAME_CALLS_PER_USER))
        try:
            async with calls:
                answer = await to_thread.run_sync(serve, limiter=frame_threads)
        except ManifestError as error:
            raise _invalid(error) from None
        finally:
            if calls.borrowed_tokens == 0 and calls.statistics().tasks_waiting == 0:
                user_calls.pop(username, None)
        return Response(content=answer.body, status_code=answer.status, headers={**answer.headers, **_frame_headers()})

    return router
