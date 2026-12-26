"""Provider capability flags and the spec checks that use them.

Adapted from Harbor (harbor-framework/harbor), Apache-2.0: the flag set comes
from ``harbor/environments/capabilities.py`` and the checks from
``harbor/environments/resource_policies.py``. Changes: a frozen dataclass
replaces the Pydantic models, the flags add Skynet's header injection,
protection, billing and Vercel size limits, the ``gpu_types`` flag, the Modal
GPU names (``MODAL_GPU_TYPES``, ``modal_gpu_name``) and the GPU type check
(SKY-804), the ``host_mounts`` flag and the mount check (SKY-1215), and
``validate_spec`` takes over the inline checks in the blackbox
``VercelSandboxRuntime.open``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from enum import StrEnum
from numbers import Real
from pathlib import PurePosixPath, PureWindowsPath

from ..platform_compat import IS_WINDOWS
from .resources import HostMount, ResourceMode, ResourceRequest, SandboxSpec


class NetworkMode(StrEnum):
    """Name an egress policy that a provider can apply."""

    OPEN = "open"
    DENY_ALL = "deny_all"
    ALLOWLIST = "allowlist"


class SandboxSpecError(ValueError):
    """Signal a sandbox spec that the provider cannot open."""


@dataclass(frozen=True)
class EnvironmentCapabilities:
    """Describe what one sandbox provider supports.

    ``None`` for a size limit means the provider sets no limit.
    ``even_vcpus`` allows 1 vCPU or an even count, as Vercel requires.
    """

    name: str
    injects_headers: bool = False
    protected: bool = False
    billable: bool = False
    network_modes: frozenset[NetworkMode] = frozenset({NetworkMode.OPEN})
    dynamic_network_policy: bool = False
    snapshots: bool = False
    gpus: bool = False
    gpu_types: bool = False
    host_mounts: bool = False
    max_vcpus: int | None = None
    even_vcpus: bool = False
    memory_mb_per_vcpu: int | None = None
    max_disk_mb: int | None = None


# Vercel Sandbox: 2048 MB of memory per vCPU, 32 vCPU and 32 GB of disk at most.
# A protected runtime (budget broker) copies this with protected=True and
# injects_headers=False.
VERCEL_CAPABILITIES = EnvironmentCapabilities(
    name="vercel",
    injects_headers=True,
    billable=True,
    network_modes=frozenset(NetworkMode),
    dynamic_network_policy=True,
    snapshots=True,
    max_vcpus=32,
    even_vcpus=True,
    memory_mb_per_vcpu=2048,
    max_disk_mb=32 * 1024,
)


# The GPU names that Modal's ``gpu`` argument accepts (https://modal.com/docs/guide/gpu), plus the legacy
# ``A10G`` name that Modal's own examples still use. The Modal client does not check names; its server does.
# They live here, not in the Modal provider, so the warm box lease checks a GPU grant without loading the SDK.
MODAL_GPU_TYPES = frozenset(
    {
        "T4",
        "L4",
        "A10",
        "A10G",
        "L40S",
        "A100",
        "A100-40GB",
        "A100-80GB",
        "RTX-PRO-6000",
        "H100",
        "H100!",
        "H200",
        "B200",
        "B200+",
        "B300",
    }
)


def modal_gpu_name(gpu_type: object) -> str | None:
    """Return a GPU type as the Modal name.

    Args:
        gpu_type: A GPU type such as ``a100``.

    Returns:
        The upper-case Modal name, or ``None`` when Modal has no GPU of that type.
    """
    # Modal reads the names without case.
    name = gpu_type.strip().upper() if isinstance(gpu_type, str) else ""
    return name if name in MODAL_GPU_TYPES else None


def validate_spec(spec: SandboxSpec, caps: EnvironmentCapabilities) -> None:
    """Reject a spec that the provider with these capabilities cannot open.

    Args:
        spec: The sandbox spec to check.
        caps: The capabilities of the target provider.

    Raises:
        SandboxSpecError: The spec breaks a lifetime, GPU type, size, mount or network rule.
    """
    lifetime = spec.lifetime_seconds
    # bool is an int subclass, and a string makes math.isfinite raise TypeError.
    if isinstance(lifetime, bool) or not isinstance(lifetime, Real) or not math.isfinite(lifetime) or lifetime <= 0:
        raise SandboxSpecError("The sandbox lifetime must be a finite, positive number of seconds.")
    _validate_gpu_type(spec.gpu_type, caps)
    _validate_mounts(spec.mounts, caps)
    _validate_resources(spec.resources, caps)
    _validate_network(spec, caps)


def _validate_gpu_type(gpu_type: object, caps: EnvironmentCapabilities) -> None:
    """Reject a GPU type that is empty, or that the provider cannot start.

    Args:
        gpu_type: The spec's GPU type; ``None`` asks for no GPU type.
        caps: The capabilities of the target provider.

    Raises:
        SandboxSpecError: The type is not a non-empty name, or the provider has no GPU types.
    """
    if gpu_type is None:
        return
    if not isinstance(gpu_type, str) or not gpu_type.strip():
        raise SandboxSpecError("The sandbox GPU type must be a non-empty name.")
    if not caps.gpu_types:
        # Refused, not ignored: a box without its GPU would run the step on the wrong hardware.
        raise SandboxSpecError(f"The {caps.name} sandbox cannot start a box with GPU type {gpu_type.strip()!r}.")


def _validate_mounts(mounts: tuple[HostMount, ...], caps: EnvironmentCapabilities) -> None:
    """Reject host mounts that the provider cannot apply, or that name a relative path.

    Args:
        mounts: The spec's host mounts.
        caps: The capabilities of the target provider.

    Raises:
        SandboxSpecError: The provider has no host mounts, or a path is not absolute.
    """
    if not mounts:
        return
    if not caps.host_mounts:
        # Refused, not ignored: a box without its mount would run without the folder it needs.
        raise SandboxSpecError(f"The {caps.name} sandbox cannot mount host folders.")
    # The host path follows the rules of this computer; the box is always Linux.
    host_path = PureWindowsPath if IS_WINDOWS else PurePosixPath
    for mount in mounts:
        if not host_path(mount.host_path).is_absolute() or not PurePosixPath(mount.guest_path).is_absolute():
            raise SandboxSpecError("A host mount needs an absolute host path and an absolute sandbox path.")


def resolve_resources(request: ResourceRequest, caps: EnvironmentCapabilities) -> ResourceRequest:
    """Set the memory size that the provider derives from the vCPU count.

    Args:
        request: A request that passed ``validate_spec``.
        caps: The capabilities of the target provider.

    Returns:
        The request with ``memory_mb`` set to the provider size when the
        provider ties memory to vCPUs.
    """
    # The provider gives every vCPU a fixed memory size and bills for it, so a
    # smaller requested size must not reach cost quotes.
    if request.mode is ResourceMode.IGNORE or caps.memory_mb_per_vcpu is None:
        return request
    return replace(request, memory_mb=request.cpus * caps.memory_mb_per_vcpu)


def _validate_resources(request: ResourceRequest, caps: EnvironmentCapabilities) -> None:
    """Check the requested sizes against the provider limits.

    Args:
        request: The requested sizes.
        caps: The capabilities of the target provider.

    Raises:
        SandboxSpecError: A size is invalid or above a provider limit.
    """
    if not _is_whole(request.gpu) or request.gpu < 0:
        raise SandboxSpecError("The sandbox must use a whole, non-negative number of GPUs.")
    if request.gpu and not caps.gpus:
        raise SandboxSpecError(f"The {caps.name} sandbox does not support GPUs.")
    if request.mode is ResourceMode.IGNORE:
        return
    cpus = request.cpus
    if not _is_whole(cpus) or cpus < 1:
        raise SandboxSpecError("The sandbox must use a whole, positive number of vCPUs.")
    if caps.max_vcpus is not None and cpus > caps.max_vcpus:
        raise SandboxSpecError(f"The {caps.name} sandbox allows at most {caps.max_vcpus} vCPUs.")
    if caps.even_vcpus and cpus > 1 and cpus % 2:
        raise SandboxSpecError("The sandbox must use 1 or an even number of vCPUs.")
    if request.memory_mb is not None:
        if not _is_whole(request.memory_mb) or request.memory_mb <= 0:
            raise SandboxSpecError("The sandbox memory must be a whole, positive number of MB.")
        if caps.memory_mb_per_vcpu is not None and request.memory_mb > cpus * caps.memory_mb_per_vcpu:
            raise SandboxSpecError(
                f"The {caps.name} sandbox allows at most {caps.memory_mb_per_vcpu} MB of memory per vCPU."
            )
    if request.disk_mb is not None:
        if not _is_whole(request.disk_mb) or request.disk_mb <= 0:
            raise SandboxSpecError("The sandbox disk must be a whole, positive number of MB.")
        if caps.max_disk_mb is not None and request.disk_mb > caps.max_disk_mb:
            raise SandboxSpecError(f"The {caps.name} sandbox allows at most {caps.max_disk_mb} MB of disk.")


def _is_whole(value: object) -> bool:
    """Return True when the value is an int and not a bool.

    Args:
        value: The requested size.

    Returns:
        True for a plain integer.
    """
    # bool is an int subclass; True must not pass as a size of 1.
    return isinstance(value, int) and not isinstance(value, bool)


def _validate_network(spec: SandboxSpec, caps: EnvironmentCapabilities) -> None:
    """Check the egress policy and header injection against the provider.

    Args:
        spec: The sandbox spec to check.
        caps: The capabilities of the target provider.

    Raises:
        SandboxSpecError: The policy is contradictory or not supported.
    """
    if spec.network_disabled and (spec.inject_headers or spec.allowed_hosts):
        raise SandboxSpecError("A sandbox with no network cannot allow hosts or inject headers.")
    # An empty allowlist means open egress, which reaches every injection host.
    if spec.allowed_hosts and not set(spec.inject_headers) <= set(spec.allowed_hosts):
        raise SandboxSpecError("Header injection is allowed only for hosts in allowed_hosts.")
    if spec.inject_headers and not caps.injects_headers:
        raise SandboxSpecError(f"The {caps.name} sandbox does not inject egress headers.")
    mode = network_mode(disabled=spec.network_disabled, allowed_hosts=spec.allowed_hosts)
    if mode not in caps.network_modes:
        raise SandboxSpecError(f"The {caps.name} sandbox does not support the {mode.value} network mode.")


def network_mode(*, disabled: bool, allowed_hosts: tuple[str, ...]) -> NetworkMode:
    """Return the network mode that a policy needs.

    Args:
        disabled: True when the sandbox has no egress.
        allowed_hosts: The hosts that egress may reach; empty means any host.

    Returns:
        The matching network mode.
    """
    if disabled:
        return NetworkMode.DENY_ALL
    return NetworkMode.ALLOWLIST if allowed_hosts else NetworkMode.OPEN
