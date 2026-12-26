"""Protected sandbox runtimes for the trusted parent.

``core.billing.protected_execution`` builds its sandbox here, so it imports no
runtime itself. This module returns the run's chosen provider, or the
deployment default (Docker in local mode, Vercel everywhere else), through the
SBX-11 sync bridge. It also lists the providers a run may choose (SKY-606).
The Vercel provider reserves and settles each usage slice against the run's
budget, and the copy of a user image into its registry is reserved before the
copy and settled on the run too (SKY-891). ``VcrCopier`` makes that copy (SKY-898).

``core.sandbox.__init__`` never imports this module, because this module
imports the blackbox runtimes, which import ``core.sandbox``.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import threading
import time
import uuid
from typing import Any

from ..billing.operation_pricing import ChargePolicy, image_copy_usd, operation_quote
from ..billing.runtime import PaidResult
from ..config import Settings
from ..local.cli_probe import docker_status
from ..platform_compat import IS_WINDOWS
from ..service_gateway.optimization.blackbox.sandbox import local_sandbox_unavailable_reason
from ..service_gateway.optimization.blackbox.sandbox_contract import SandboxRuntime
from ..service_gateway.optimization.blackbox.sandbox_runtime import AsyncBridgeRuntime, current_sandbox_runtime
from .errors import SandboxFatalError
from .factory import PROVIDERS, preflight
from .image_registry import COPY_TIMEOUT_SECONDS, ImageCopier
from .metering import usage_adapter
from .vcr_copy import VcrCopier

# A fallback English label; the UI shows its own translated name when it has one.
_LABELS = {"vercel": "Vercel Sandbox", "docker": "Local Docker", "apple_container": "Local container"}


# These providers run an egress proxy whose request log each box writes into
# the run record. Vercel enforces the allowlist at its edge; its box runs the
# proxy in record-only mode, so its record is cooperative (SKY-634). An Apple
# container allowlist box runs it on the Mac (SKY-878).
_EGRESS_RECORDING_PROVIDERS = frozenset({"docker", "podman", "vercel", "apple_container"})
# The longest copy the reservation covers. The Vercel provider ends a longer
# copy with the same limit.
COPY_RESERVE_SECONDS = COPY_TIMEOUT_SECONDS


def metered_copier(copy_image: ImageCopier, budget: Any) -> ImageCopier:
    """Wrap an image copier so each copy is reserved first and settled on the run (SKY-891).

    The provider calls the copier once for each new copy, never for a copy
    it reuses, so only a real copy is charged. A failed copy is charged for
    its started minutes too, and its error goes on after the settlement.

    Args:
        copy_image: Copies a user image into the provider's registry.
        budget: The run's budget runtime.

    Returns:
        A copier with the same contract that runs the copy under the budget.
    """
    policy = ChargePolicy("sandbox")

    async def copy(source_image: str, pull_credentials: tuple[str, str] | None) -> str:
        """Reserve the copy's time limit, copy once, then settle the started minutes.

        Args:
            source_image: The user image, pinned by digest.
            pull_credentials: The (username, password) that read the source image.

        Returns:
            The copy's reference.

        Raises:
            BudgetError: The run cannot fund the copy, so no copy starts.
        """
        loop = asyncio.get_running_loop()
        stop = threading.Event()
        # The stop check and the store of the future happen under one lock, so a
        # cancel between them cannot miss the copy.
        guard = threading.Lock()
        running: dict[str, Any] = {}
        quote = operation_quote(
            {"image_copy": source_image},
            image_copy_usd(COPY_RESERVE_SECONDS),
            policy,
            {"provider": "image-copy", "timeout_seconds": COPY_RESERVE_SECONDS},
        )

        def dispatch() -> PaidResult[str | BaseException]:
            """Run the copy on the provider's event loop and charge its started minutes.

            Returns:
                The copy's reference, or the error that ended it, with the
                cost of its started minutes. A copy that a cancel stopped
                before it started costs nothing.
            """
            started = time.monotonic()
            value: str | BaseException
            with guard:
                future = None
                if not stop.is_set():
                    future = asyncio.run_coroutine_threadsafe(copy_image(source_image, pull_credentials), loop)
                    running["future"] = future
            if future is None:
                value = asyncio.CancelledError()
                seconds = 0.0
            else:
                try:
                    value = future.result()
                except BaseException as error:
                    value = error
                seconds = time.monotonic() - started
            # The copy timeout starts before the reservation, and a cancel takes
            # time too, so the measured time can pass the reserved limit. The
            # settlement must stay inside the reservation.
            return PaidResult(
                value=value,
                provider_usd=image_copy_usd(min(seconds, COPY_RESERVE_SECONDS)),
                evidence={"provider": "image-copy", "seconds": round(seconds, 3)},
            )

        settling = loop.create_future()

        def resolve(outcome: Any, error: BaseException | None) -> None:
            """Pass the settlement's outcome to the waiting copy, on the event loop.

            Args:
                outcome: What ``budget.execute`` returned.
                error: What ``budget.execute`` raised, or ``None``.
            """
            if settling.done():
                return
            if isinstance(error, asyncio.CancelledError):
                settling.cancel()
            elif error is not None:
                settling.set_exception(error)
            else:
                settling.set_result(outcome)

        def settle() -> None:
            """Reserve, copy and settle in this thread, then hand the outcome to the loop."""
            outcome: Any = None
            error: BaseException | None = None
            try:
                # Each copy is a new cost, so each one has its own operation key.
                outcome = budget.execute(
                    quote,
                    policy,
                    dispatch,
                    operation_key=f"image-copy:{uuid.uuid4().hex}",
                    cost_kind="sandbox",
                )
            except BaseException as caught:
                error = caught
            # A closed loop has no copy left to wait for the outcome.
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(resolve, outcome, error)

        # A copy can block for up to an hour, so it gets its own thread: in the
        # default pool it would hold a worker that the usage settlements need.
        threading.Thread(
            target=contextvars.copy_context().run, args=(settle,), name="image-copy-settle", daemon=True
        ).start()
        try:
            outcome = await asyncio.shield(settling)
        except asyncio.CancelledError:
            # The thread cannot be cancelled: stop the copy and wait for the
            # settlement, so the reservation never stays open.
            with guard:
                stop.set()
                if "future" in running:
                    running["future"].cancel()
            while not settling.done():
                with contextlib.suppress(asyncio.CancelledError):
                    await asyncio.shield(settling)
            raise
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    return copy


class ProtectedBridgeRuntime(AsyncBridgeRuntime):
    """Open protected boxes of one async provider through the sync bridge."""

    def __init__(
        self,
        provider: str,
        *,
        budget: Any,
        image: str | None = None,
        docker_bin: str | None = None,
        container_bin: str | None = None,
        recorder: Any = None,
        copy_image: ImageCopier | None = None,
    ) -> None:
        """Bind the runtime to a provider and the run's budget.

        Args:
            provider: A provider name from ``core.sandbox.factory.PROVIDERS``.
            budget: The run's budget runtime. A billable provider reserves and
                settles each box against it.
            image: The default image of a provider that takes one (Docker, Apple container).
            docker_bin: The Docker CLI path of the Docker provider.
            container_bin: The ``container`` CLI path of the Apple container provider.
            recorder: The run's call recorder. A provider with an egress proxy
                writes each proxy request into it; other providers ignore it.
            copy_image: Copies a user image into the registry of a provider
                that starts only from its own (Vercel). A billable provider
                runs each copy under ``budget``. ``None`` makes that provider
                refuse user images.

        Raises:
            SandboxFatalError: The provider is unknown, missing from this
                build, or not allowed in production.
        """
        super().__init__(
            provider, image=image, docker_bin=docker_bin, container_bin=container_bin, copy_image=copy_image
        )
        self.protected = True
        # Credentials stay in the control plane, so no box gets injected headers.
        self.injects_headers = False
        # The broker prices a billable box before it opens one; a local box is free.
        self.billable = self._capabilities.billable
        if self.billable:
            self._options["budget"] = budget
            if copy_image is not None:
                self._copy_image = metered_copier(copy_image, budget)
        if recorder is not None and provider in _EGRESS_RECORDING_PROVIDERS:
            self._options["recorder"] = recorder


def default_provider(settings: Settings) -> str:
    """Return the async provider a run uses when it names none.

    Args:
        settings: Trusted deployment configuration.

    Returns:
        The configured local provider (``"docker"`` or ``"apple_container"``)
        in local mode, otherwise ``"vercel"``.
    """
    return settings.local_sandbox_provider if settings.local_mode else "vercel"


def offered_providers(settings: Settings) -> list[dict[str, str]]:
    """List the providers a user may pick for a run on this deployment.

    Local mode offers only its configured local provider. A hosted deployment offers every
    provider that production allows, that protected execution meters through
    a usage adapter, and whose own preflight passes here. A new provider
    joins the list once it meets all three, with no other change.

    Args:
        settings: Trusted deployment configuration.

    Returns:
        One ``{"id", "label"}`` entry per offered provider, in registry order.
    """
    if settings.local_mode:
        names = [settings.local_sandbox_provider]
    else:
        names = []
        for name, entry in PROVIDERS.items():
            if not entry.production_allowed or usage_adapter(name) is None:
                continue
            try:
                preflight(name)
            except SandboxFatalError:
                continue
            names.append(name)
    return [{"id": name, "label": _LABELS.get(name, name)} for name in names]


def provider_offered(settings: Settings, provider: object) -> bool:
    """Check a run's requested provider against the offered list.

    The default provider always passes: a stored run names it, and the
    deployment's own availability check reports a missing default instead.

    Args:
        settings: Trusted deployment configuration.
        provider: The requested provider id, or ``None`` for the default.

    Returns:
        True when the run names no provider, the default or an offered one.
        False for any other value, including a non-string one.
    """
    if provider is None or provider == default_provider(settings):
        return True
    # The setup check passes the raw payload, so an unhashable value must refuse, not raise.
    if not isinstance(provider, str):
        return False
    return provider in {entry["id"] for entry in offered_providers(settings)}


def protected_unavailable_reason(settings: Settings) -> str | None:
    """Explain why this deployment cannot open protected boxes, or return ``None``.

    Args:
        settings: Trusted deployment configuration.

    Returns:
        A user-facing reason, or ``None`` when protected boxes can open.
    """
    if current_sandbox_runtime() is not None:
        return None
    name = default_provider(settings)
    # The local probe is cached. The provider preflight below is an uncached
    # CLI call with a 10-second timeout, so it must not run when the probe
    # already refuses.
    if settings.local_mode and name == "apple_container":
        reason = local_sandbox_unavailable_reason(settings)
        if reason is not None:
            return reason
    options = {"container_bin": settings.container_bin} if name == "apple_container" else {}
    try:
        preflight(name, **options)
    except SandboxFatalError as error:
        return str(error)
    # The async Docker provider has no preflight, and the Apple container
    # preflight does not check the image; the local probe checks the CLI, the
    # runtime and the image.
    reason = local_sandbox_unavailable_reason(settings) if settings.local_mode else None
    if reason is not None and IS_WINDOWS and name == "docker":
        # The local probe has one text for every Docker problem. On Windows the user
        # installs the engine, so name the one step that is missing (SKY-1472).
        return docker_status(settings)[1] or reason
    return reason


def protected_runtime(
    settings: Settings, *, image: str, budget: Any, recorder: Any = None, provider: str | None = None
) -> SandboxRuntime:
    """Build the protected runtime of this deployment.

    Args:
        settings: Trusted deployment configuration.
        image: The immutable image of every box.
        budget: The run's budget runtime.
        recorder: The run's call recorder. Docker, Podman, Vercel and Apple
            container boxes write each egress proxy request into it (SKY-634).
        provider: The run's chosen provider; the deployment default when None.

    Returns:
        The chosen async provider through the sync bridge.

    Raises:
        SandboxFatalError: The provider is not offered here, or cannot load.
    """
    if not provider_offered(settings, provider):
        raise SandboxFatalError(f"Sandbox provider {provider!r} is not offered on this deployment.")
    name = provider or default_provider(settings)
    if name == "docker":
        return ProtectedBridgeRuntime(
            "docker", budget=budget, image=image, docker_bin=settings.docker_bin, recorder=recorder
        )
    if name == "apple_container":
        # ``open`` refuses open egress on this provider: it has only the
        # deny-all and allowlist modes (SKY-878).
        return ProtectedBridgeRuntime(
            name, budget=budget, image=image, container_bin=settings.container_bin, recorder=recorder
        )
    if name == "vercel" and settings.vercel_token and settings.vercel_team_id and settings.vercel_project_id:
        copier = VcrCopier(
            settings.vercel_token.get_secret_value(), settings.vercel_team_id, settings.vercel_project_id
        )
        return ProtectedBridgeRuntime(name, budget=budget, recorder=recorder, copy_image=copier)
    return ProtectedBridgeRuntime(name, budget=budget, recorder=recorder)
