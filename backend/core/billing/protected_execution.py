"""Configure trusted spending and sandbox boundaries for setup and optimization."""

from __future__ import annotations

import math
import re
from datetime import UTC, datetime, timedelta
from typing import Any

from ..config import LOCAL_SANDBOX_IMAGE_PATTERNS, VERCEL_SANDBOX_LIFETIME_CEILING_SECONDS, Settings
from ..sandbox.bridge import protected_runtime, protected_unavailable_reason, provider_offered
from ..sandbox.errors import SandboxFatalError
from ..sandbox.factory import load_provider
from ..sandbox.local_image import ensure_bundled_image
from ..sandbox.providers.docker import in_repository
from ..sandbox.snapshots import SnapshotCache
from ..service_gateway.optimization.blackbox.sandbox_broker import SandboxBroker
from ..service_gateway.optimization.blackbox.sandbox_contract import JOB_TAG
from ..storage.run_call_store import PostgresRunCallStore
from ..worker.scoped_relay import CallRecorder
from .model_gateway import ModelGateway
from .model_mailbox import ModelMailbox
from .operation_pricing import UnpricedOperationError
from .vercel_usage import vercel_sandbox_cost_range

_IMMUTABLE_IMAGE = re.compile(r"^\S+@sha256:[0-9a-f]{64}$")
# A locally built Docker image has no registry digest, only its content-addressed
# id. The Mac app's Apple container image keeps its local name with a tag or a
# digest (SKY-877). A tag can change, but a local box costs nothing and the app
# owns that image, so no price depends on its content. Each local provider
# accepts only its own form.
_LOCAL_IMAGES = {name: re.compile(pattern) for name, pattern in LOCAL_SANDBOX_IMAGE_PATTERNS.items()}


def _immutable(settings: Settings, image: str) -> bool:
    """Check that ``image`` is an immutable reference this deployment may boot.

    Args:
        settings: Trusted backend configuration.
        image: Image reference to check.

    Returns:
        Whether the image is a local image reference of the local provider
        in local mode, or a registry digest reference on any other deployment.
    """
    pattern = _LOCAL_IMAGES.get(settings.local_sandbox_provider) if settings.local_mode else _IMMUTABLE_IMAGE
    return bool(pattern and pattern.fullmatch(image))


def trusted_user_image(image: str, repository: str) -> bool:
    """Check that ``image`` is a user image of the owner, pinned by its registry digest.

    Args:
        image: Image reference to check.
        repository: The owner's own image repository in the registry
            (SKY-888), for example ``registry.example.com/users/alice``.

    Returns:
        Whether the reference is a strict ``[host/]path@sha256:<64 hex>``
        whose name is ``repository`` or lies under it. A mutable tag fails,
        because its content can change after the run is priced. A reference
        on another host or under another owner's repository fails too.
    """
    return in_repository(image, repository)


def protected_image(settings: Settings) -> str | None:
    """Return the deployment-owned immutable sandbox image.

    With the desktop app's image folder and no image id, the first call loads
    the image into Docker, which can take minutes (SKY-1472).

    Args:
        settings: Trusted backend configuration.

    Returns:
        The pinned image reference when configured, otherwise None. Local
        mode uses the local image.

    Raises:
        UnpricedOperationError: When Docker cannot get the desktop app's image.
    """
    if (
        settings.local_mode
        and settings.local_sandbox_provider == "docker"
        and settings.local_sandbox_image_dir
        and not settings.local_sandbox_image
    ):
        try:
            return ensure_bundled_image(settings)
        except SandboxFatalError as error:
            raise UnpricedOperationError(str(error)) from error
    image = settings.local_sandbox_image if settings.local_mode else settings.vercel_sandbox_image
    return image if image and _immutable(settings, image) else None


def protected_vercel_unavailable_reason(settings: Settings) -> str | None:
    """Check required provider access and an immutable offline workload image.

    Args:
        settings: Trusted deployment configuration.

    Returns:
        A configuration reason, or None when real setup verification may proceed.
        Local mode reports the local Docker daemon and image instead of Vercel.
    """
    reason = protected_unavailable_reason(settings)
    if reason or settings.local_mode:
        return reason
    if protected_image(settings) is None:
        return "This deployment needs a pinned sandbox image with the optimizer dependencies installed."
    return None


def runtime_cost_profile(settings: Settings, runtime: str) -> dict[str, Any]:
    """Describe the selected sandbox's incremental user-funded cost category.

    Args:
        settings: Trusted deployment configuration.
        runtime: Managed sandbox identity.

    Returns:
        Machine-readable session bounds, including the usage markup. A local
        Docker or Apple container box costs nothing, so its bounds are zero.
    """
    if runtime in ("docker", "apple_container"):
        return {
            "billing_basis": "at_cost",
            "minimum_session_cents": "0",
            "maximum_session_cents": "0",
            "maximum_lifetime_seconds": None,
            "vcpus": 2,
        }
    image = protected_image(settings)
    if runtime != "vercel" or image is None:
        return {
            "billing_basis": "at_cost",
            "minimum_session_cents": None,
            "maximum_session_cents": None,
            "maximum_lifetime_seconds": None,
            "vcpus": 2,
        }
    lifetime = min(settings.vercel_sandbox_max_lifetime_seconds, VERCEL_SANDBOX_LIFETIME_CEILING_SECONDS)
    request = {
        "image": image,
        "lifetime_ms": max(1, math.ceil(lifetime * 1000)),
        "vcpus": 2,
        "network_disabled": True,
        "ports": [],
        "persistent": False,
    }
    minimum, maximum = vercel_sandbox_cost_range(request)
    return {
        "billing_basis": "at_cost",
        "minimum_session_cents": str(minimum),
        "maximum_session_cents": str(maximum),
        "maximum_lifetime_seconds": lifetime,
        "vcpus": 2,
    }


def run_call_recorder(gateway: ModelGateway, owner_id: str) -> CallRecorder | None:
    """Return the recorder that stores each relay call of one optimization run.

    Args:
        gateway: Generation-fenced model and spend authority of the run.
        owner_id: The job id; only the run phase uses the job id as owner.

    Returns:
        A recorder for the run with no candidate or role yet, or None for
        setup phases, which have no run record.
    """
    if gateway.runtime.phase != "run":
        return None
    # The worker builds the gateway from the job store's engine, and engine.py
    # passes no store here, so the run-call store reuses the ledger's engine.
    return CallRecorder(PostgresRunCallStore(gateway.runtime.service.engine), owner_id, "", "")


def bind_protected_sandbox(
    gateway: ModelGateway,
    settings: Settings,
    *,
    owner_id: str,
    lifetime_seconds: int | None = None,
    parent_hosts: tuple[str, ...] = (),
    image: str | None = None,
    provider: str | None = None,
    source_image: str | None = None,
    user_image_repository: str | None = None,
) -> dict[str, Any]:
    """Keep provider credentials, fixed resource profiles, and metering in the parent.

    Args:
        gateway: Existing generation-fenced model and spend authority.
        settings: Trusted Vercel account and deployment image configuration,
            or the local Docker image in local mode.
        owner_id: Stable job or setup identity used for cleanup after interruption.
        lifetime_seconds: Optional shorter ceiling for one bounded setup check.
        parent_hosts: Package registries the parent's own repository scoring
            box may reach during setup; empty when the run opens no such box.
        image: The deployment's own immutable image the run is pinned to;
            the deployment's current image when None.
        provider: The sandbox provider the run chose; the deployment
            default when None.
        source_image: The user's image the run starts from (SKY-889), pinned
            by registry digest, instead of a deployment image. Never set
            together with ``image``.
        user_image_repository: The owner's image repository (SKY-888). A
            ``source_image`` needs it and must lie under it.

    Returns:
        Non-secret deployment identity usable in setup evidence.

    Raises:
        UnpricedOperationError: When the protected runtime cannot be configured.
    """
    reason = protected_vercel_unavailable_reason(settings)
    if reason:
        raise UnpricedOperationError(reason)
    # The deployment may drop a provider between the run's submission and its start.
    if not provider_offered(settings, provider):
        raise UnpricedOperationError(f"The sandbox provider {provider!r} is not offered on this deployment.")
    if source_image is not None:
        # Fail closed: a user image with no owner repository could name
        # another owner's image, or reuse another owner's copy.
        if user_image_repository is None:
            raise UnpricedOperationError("The run's user image needs the owner's image repository.")
        if image is not None:
            raise UnpricedOperationError("The run names both a deployment image and a user image.")
        if not trusted_user_image(source_image, user_image_repository):
            raise UnpricedOperationError("The run's user image is not pinned by digest in the owner's repository.")
        image = source_image
    elif image is None:
        image = protected_image(settings)
    elif not _immutable(settings, image):
        raise UnpricedOperationError("The run's pinned sandbox image is not an immutable reference.")
    assert image is not None
    configured_lifetime = settings.vercel_sandbox_max_lifetime_seconds
    lifetime = min(
        lifetime_seconds or configured_lifetime, configured_lifetime, VERCEL_SANDBOX_LIFETIME_CEILING_SECONDS
    )
    recorder = run_call_recorder(gateway, owner_id)
    gateway.recorder = recorder
    runtime = protected_runtime(settings, image=image, budget=gateway.runtime, recorder=recorder, provider=provider)
    mailbox = ModelMailbox(gateway.dispatch_guest)
    snapshots = None
    if getattr(runtime, "supports_snapshots", False):
        # The snapshots expire at the session ceiling. A box that opens from
        # an expired snapshot fails, and the workspace then sets up a normal
        # box again.
        snapshots = SnapshotCache(
            owner_id,
            datetime.now(UTC) + timedelta(seconds=lifetime),
            delete=load_provider(runtime.provider).delete_snapshot,
        )
    broker = SandboxBroker(
        runtime,
        image=image,
        max_lifetime_seconds=lifetime,
        tags={JOB_TAG: owner_id},
        command_runner=mailbox.run,
        parent_command_runner=ModelMailbox(gateway.dispatch_route).run,
        snapshots=snapshots,
    )
    gateway.bind_sandbox(broker, image=image, lifetime_seconds=lifetime)
    if parent_hosts:
        gateway.fund_parent_sandbox(parent_hosts)
    return {"image": image, "lifetime_seconds": lifetime}
