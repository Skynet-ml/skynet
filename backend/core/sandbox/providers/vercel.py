"""The async Vercel Sandbox provider, funded in lifetime slices.

Adapted from Harbor (harbor-framework/harbor), Apache-2.0: the create,
exec and stop flow comes from ``harbor/environments/vercel.py``. Changes:

- A protected box reserves its budget after the capacity wait and before
  the create call, and funds each lifetime slice before it asks Vercel for
  the extension. An unconfirmed extension stops the box.
- ``exec`` never polls the process status. It waits on the long-poll
  ``wait()`` call, survives transport cuts, and reads a sentinel exit file
  when the cuts do not stop.
- The box name comes from the operation key, so a replayed create finds the
  same box instead of a second one.
- A network policy change is read back and fails closed.
- Each box records its phase timings.
- A setup box can become one run-scoped snapshot (see ``..snapshots``), and
  a trial box can start from it. A box that holds env values or injected
  headers is refused, and the snapshot storage is metered as sandbox cost.
- Compose services (see ``..services``) run as processes in the box. The
  box grows by their size, so the reservation prices them. They start only
  when the caller calls ``start_services``, once the repository is in the
  box, and stop before a snapshot.
- ``exec`` streams new command output to the output sink while the command
  runs, so a model mailbox frame reaches the parent before the exit.
- Harbor's directory transfer feature is left out.
- In a run, the box starts the egress proxy in record-only mode and points
  ``HTTPS_PROXY`` at it, so each request goes into the run record (SKY-634).
  The Vercel edge still enforces the allowlist; the proxy only records. The
  record is cooperative: code that ignores ``HTTPS_PROXY`` goes out
  unrecorded, and code in the box can write to the log. Rows carry
  ``egress_record.VERCEL_SOURCE``. Plain HTTP is not routed, so it goes out
  unrecorded too.
- A box can start from a user image in a neutral OCI registry (SKY-889).
  Vercel Sandbox starts only from its own registry, so the box first copies
  the image there through an injected copier, and then starts from the
  digest that the copier returns.
"""

from __future__ import annotations

import asyncio
import base64
import codecs
import contextlib
import dataclasses
import functools
import ipaddress
import logging
import math
import posixpath
import shlex
import subprocess
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Mapping, Sequence
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, NoReturn

import httpx

from core.billing.budgets import BudgetError
from core.billing.model_mailbox import root_empty_command
from core.billing.operation_pricing import json_fingerprint
from core.billing.runtime import UsagePendingError
from core.billing.signals import TRAFFIC_UNMEASURED, TRAFFIC_USED, BudgetReached
from core.billing.vercel_reconciliation import SessionNotFoundError, VercelSessionUsageClient, VercelUsageReconciler
from core.billing.vercel_usage import (
    SANDBOX_NETWORK_BYTES_CAP,
    SessionNotStoppedError,
    VercelSnapshotReservation,
    VercelUsageReservation,
    session_receipt,
    transferred_bytes,
)
from core.config import settings

from ..capabilities import VERCEL_CAPABILITIES, SandboxSpecError, resolve_resources, validate_spec
from ..egress_record import LOG_BYTES, LOG_LINES, PROXY_SOURCE, READY_MARKER, VERCEL_SOURCE, box_secrets, record_calls
from ..environment import JOB_TAG, ExecResult, NetworkPolicy, NetworkUse, OutputSink, SandboxEnvironment
from ..errors import KillUnconfirmedError, SandboxFatalError, SandboxInfraError, SandboxRejectedError, StartTimeoutError
from ..image_registry import COPY_TIMEOUT_SECONDS, ImageCopier
from ..pacing import SYSTEM_CLOCK, Clock, ProviderAtCapacityError, ProviderPacing, create_with_capacity
from ..resources import ResourceMode, SandboxSpec
from ..services import ComposeService, box_resources, start_services, stop_services
from ..snapshots import (
    SNAPSHOT_TIMEOUT,
    BuiltSnapshot,
    SnapshotRefusedError,
    refuse_secrets,
    snapshot_expiration,
    snapshot_hold_retention,
)
from ..telemetry import BoxTimings, current_output_sink
from .docker import digest_image, in_repository

try:
    import httpx2
    from vercel.sandbox import (
        NetworkPolicy as SdkNetworkPolicy,
    )
    from vercel.sandbox import (
        NetworkPolicyMatcher,
        NetworkPolicyRequestMatcher,
        NetworkPolicyRule,
        NetworkPolicySubnets,
        NetworkPolicyTransform,
        SandboxApiError,
        SandboxClient,
        SandboxCredentials,
        SandboxPathNotFoundError,
        SandboxQueryByCreatedAt,
        SandboxResources,
        SandboxResponseError,
        SandboxServiceOptions,
        SandboxStreamError,
        SnapshotSource,
        TagFilter,
    )
except ImportError:
    httpx2 = None
    SdkNetworkPolicy = None
    NetworkPolicyMatcher = None
    NetworkPolicyRequestMatcher = None
    NetworkPolicyRule = None
    NetworkPolicySubnets = None
    NetworkPolicyTransform = None
    SandboxApiError = None
    SandboxClient = None
    SandboxCredentials = None
    SandboxPathNotFoundError = None
    SandboxQueryByCreatedAt = None
    SandboxResources = None
    SandboxResponseError = None
    SandboxServiceOptions = None
    SandboxStreamError = None
    SnapshotSource = None
    TagFilter = None

if TYPE_CHECKING:
    # The worker relay imports the blackbox runtimes, which import this package.
    from ...worker.scoped_relay import CallRecorder

logger = logging.getLogger(__name__)

# The box file that names a limited command's process group; a root command
# writes it into its own output folder.
GROUP_PREFIX = "/tmp/.app-group-"
# ``timeout`` moves itself and its command into a new process group that has its
# own pid as id, so a signal to the wrapper never reaches the command. This
# shell writes that pid and then becomes ``timeout``. It does not start a
# command that KILL_GROUP_SCRIPT cancelled: the second look closes the race.
GROUP_SCRIPT = '[ -e "$0.cancel" ] && exit 1; echo $$ > "$0"; [ -e "$0.cancel" ] && exit 1; exec "$@"'
# Kill the group that GROUP_SCRIPT wrote to ``$0``; exit 0 only when it is gone.
# No file means no start, and the cancel mark or the root folder then prevents a
# late one. An empty file is a write in progress. A box whose pid 1 does not
# reap keeps dead processes as zombies, which still take signals, so ``/proc``
# tells them from live ones. A kill needs a moment only, so the loop does not
# sleep: ``sleep`` is one more box program that a version could replace.
KILL_GROUP_SCRIPT = r"""
folder=${0%/*}
[ -d "$folder" ] || /bin/mkdir -m 0755 "$folder" 2>/dev/null
: > "$0.cancel" || exit 1
only_zombies() {
  local stat line dead=1
  for stat in /proc/[0-9]*/stat; do
    line=
    { read -r -d '' line < "$stat"; } 2>/dev/null
    [ -n "$line" ] || continue
    line=${line##*) }
    set -- $line
    [ "$3" = "$group" ] || [ "$stat" = "/proc/$group/stat" ] || continue
    case $1 in Z|X) dead=0 ;; *) return 1 ;; esac
  done
  return $dead
}
while [ $SECONDS -lt 5 ]; do
  [ -e "$0" ] || exit 0
  group=
  read -r group < "$0"
  case $group in
    '') ;;
    *[!0-9]*|0|1) exit 1 ;;
    *)
      sent=
      kill -KILL -- "-$group" 2>/dev/null && sent=1
      kill -KILL "$group" 2>/dev/null && sent=1
      [ -n "$sent" ] || exit 0
      only_zombies && exit 0
      ;;
  esac
done
exit 1
"""

CREATE_TIMEOUT = 120.0
# The run reserves the copy for this same limit (SKY-891).
COPY_TIMEOUT = COPY_TIMEOUT_SECONDS
KILL_GRACE = 30.0
KILL_AFTER_MAX = 18_000.0
CANCEL_GRACE = 10.0
WAIT_ERROR_LIMIT = 20
WAIT_BACKOFF = 0.5
WAIT_BACKOFF_MAX = 5.0
STOP_TIMEOUT = 60.0
STOP_RETRY_DELAY = 1.0
STOP_RETRY_MAX = 30.0
# A teardown takes over an unconfirmed stop only this long, so a close never waits for the box's whole lifetime.
TEARDOWN_STOP_WAIT = 60.0
# Vercel's receipt of a snapshot builder can show the session running for a
# while after the snapshot stopped it; the delete waits this long for it.
BUILDER_RECEIPT_WAIT = 10.0
BUILDER_RECEIPT_POLL = 1.0
EXEC_ATTEMPTS = 3
# Vercel cannot cap a box's transfer, so what a box moves in this time can pass its reserve; Skynet pays that.
TRANSFER_POLL = 30.0
# Vercel counts the transfer only after the stop, so a running box is measured at its outer interface.
COUNTER_SCRIPT = "/bin/cat /proc/net/route /proc/net/dev"
COUNTER_TIMEOUT = 10.0
COUNTER_RETRY_DELAY = 2.0
# A receipt this far above the box's own count needs a look: the box was very fast at its end, or its count was false.
RECEIPT_GAP_BYTES = 500_000_000
# The kernel's flag of a route that refuses its traffic.
_ROUTE_REJECT = 0x0200
TRANSFER_STOP = (
    f"The sandbox used its {SANDBOX_NETWORK_BYTES_CAP // 10**9} GB of reserved network traffic, so the run stopped."
    " The finished steps are saved."
)
UNMEASURED_STOP = (
    "Skynet could not measure the network traffic of the sandbox, so the run stopped. The finished steps are saved."
)
SLICE_MS = 600_000
RENEW_LEAD = 180.0
FUND_MARGIN = 30.0
POLL_SLACK = 60.0
IMAGE_RETRY_DELAY = 2.0
EXIT_PREFIX = "/tmp/.app-exit-"
OUTPUT_PREFIX = "/tmp/.app-output-"
# A root command's output files go into a folder that root makes first. A box
# process can read the token from root's command line and plant a FIFO, file
# or link at a /tmp name before root's redirect opens it. In sticky /tmp it
# cannot plant into, rename or remove root's own 0755 folder (TU-1).
ROOT_OUTPUT_PREFIX = "/tmp/.app-root-output-"
# Only root makes a folder with one of these prefixes: the caller makes each
# folder of the path with a root ``mkdir`` that fails on anything already at the
# name, before it uploads there. The box user cannot plant into, rename or
# remove such a folder in sticky /tmp, so the file API can write there. The
# file API replaces a link, FIFO or empty folder at the last part of the path
# with its own file; it follows only a link in an earlier part (SKY-902).
ROOT_MODEL_PREFIX = "/tmp/.app-root-model-"
ROOT_UPLOAD_PREFIX = "/tmp/.app-root-upload-"
DIRECT_WRITE_PREFIXES = (ROOT_MODEL_PREFIX,)
# The file API writes with all capabilities and follows a link that the box
# user plants, so it reached /usr/local/lib (SKY-902). So it writes every other
# upload into a root-made folder under ``ROOT_UPLOAD_PREFIX``, and this script
# copies each file to its path as the box user with no capability: the kernel
# then refuses any write that the box user could not make itself, through a
# link too. Not stdin: a 1000-byte stdin upload took 341 s in a real box. A
# planted FIFO blocks the open of a path, so each copy runs under the box's own
# ``timeout``: in a real box the SDK's ``kill_after`` did not end such a step.
# A copy is a small local file, so a short deadline is enough, and a FIFO
# costs one short wait. ``UPLOAD_KILL_AFTER`` is only the backstop of a step.
# The uutils ``timeout`` (Ubuntu 26.04) kills only its direct child, and bash
# 5.3 forks the last command, so ``exec`` keeps the FIFO open in that child.
# ``--preserve-status`` gives 137 there too; GNU ``timeout`` kills itself and
# gives 137 anyway (SKY-969).
# Each copy first removes the target, as the file API did, so a read-only file
# that the box user owns (for example a runner that a version made 0444) is
# still replaced, and a link, FIFO or empty folder at the name goes away when
# it can. ``rmdir`` refuses a link, so it removes only a real empty folder.
UPLOAD_COPY_DEADLINE = 10
UPLOAD_SCRIPT = (
    'stage="$1"; shift; index=0; for path in "$@"; do '
    'case "$path" in */*) folder="${path%/*}"; [ -z "$folder" ] || /bin/mkdir -p -- "$folder" || exit 1;; esac; '
    f"/usr/bin/timeout --preserve-status --signal=KILL {UPLOAD_COPY_DEADLINE}s /bin/bash --noprofile --norc -c "
    '\'/bin/rmdir -- "$2" 2>/dev/null; /bin/rm -f -- "$2" 2>/dev/null; exec /bin/cat -- "$1" > "$2"\' copy "$stage/$index" "$path" || exit; index=$((index + 1)); done'
)
UPLOAD_KILL_AFTER = 120.0
# A model mailbox empties its folder only after every answer write ends, so a
# file API write that never answers must not hold the command open (SKY-902).
WRITE_BATCH_TIMEOUT = 60.0
# ``timeout --signal=KILL`` gives only 137. A command's own 124 is its real code.
TIMEOUT_CODE = 137
SHELL_FLAGS = ("--noprofile", "--norc", "-c")
# The sandbox image ships a NOPASSWD sudo for the parent's own `sudo: true`
# commands. Every other command starts under no_new_privs: its descendants
# inherit the flag and cannot drop it, and the kernel then ignores sudo's
# setuid bit, so Codex and the [run] entry never reach root (SKY-389, SKY-398).
# The absolute path keeps a planted `setpriv` earlier on PATH from skipping it.
# Vercel starts every command with all capabilities in its ambient set, so a
# non-root box user could still write root-owned files (SKY-901). Clearing the
# inheritable and ambient sets leaves the next exec with none: no_new_privs
# also ignores file capabilities. The bounding set stays, because dropping it
# needs CAP_SETPCAP, and a box without it would then fail every command.
UNPRIVILEGED = ("/usr/bin/setpriv", "--no-new-privs", "--inh-caps=-all", "--ambient-caps=-all")
# A root command must find programs only in root-owned folders, and no program
# file in them may be writable by the box user. /app/.venv/bin is writable by
# the box user. The box's sudo may pass the box PATH through, so every root
# script sets this PATH first. Keep it equal to the image's sudoers secure_path.
ROOT_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
OUTPUT_POLL = 0.5
OUTPUT_POLL_WARN_AFTER = 3
# The SDK streams a run with no read timeout, so a stalled tail read would stop
# every later poll and starve a model mailbox until the guest proxy gives up.
OUTPUT_POLL_TIMEOUT = 10.0
# One poll reads at most this many bytes of each file. Without a cap, a large
# backlog can outlast OUTPUT_POLL_TIMEOUT on every poll, and the poller never
# catches up. With it, the offset moves forward in bounded steps.
OUTPUT_POLL_MAX_BYTES = 1 << 20
# Prints the bytes after each 1-based offset as one base64 line per file. The
# SDK has no ranged read, and a full re-read on every poll is O(n^2).
# Its output becomes the trusted frames of a command, so it runs as that
# command's user. A non-root read starts with the box PATH, and ROOT_PATH keeps
# a tool planted in /app/.venv/bin from forging the frames.
TAIL_SCRIPT = (
    f"export PATH={ROOT_PATH}; "
    'while [ $# -gt 0 ]; do tail -c +"$1" "$2" 2>/dev/null'
    f' | head -c {OUTPUT_POLL_MAX_BYTES} | base64 | tr -d "\\n"; echo; shift 2; done'
)
# One poll answers with base64 of at most two files; more text means that the box replaced a tool of the script.
HELPER_OUTPUT_CHARS = 4 * OUTPUT_POLL_MAX_BYTES
# The wrapper writes one number.
EXIT_CODE_BYTES = 64
# Holds the largest legitimate read, 16 MiB, on a slow link.
LIMITED_READ_TIMEOUT = 300.0
CUT_NOTE = "\n[Skynet read only the start of this output, because it is too large.]\n"
_LIVE_STATUSES = frozenset({"pending", "running"})
EGRESS_PREFIX = "/tmp/.app-egress-"
EGRESS_PROXY_PORT = 18443
# The proxy start waits at most this long for the ready line, inside OUTPUT_POLL_TIMEOUT.
EGRESS_READY_POLLS = 50
# Starts the proxy file only after prctl(PR_SET_DUMPABLE=4, 0) succeeds. The proxy runs for the box's life as the
# box user, so candidate code with the same uid could ptrace it or write its /proc/<pid>/mem, and keep its pid and
# start time, which the warm box process scan compares (SKY-732). The kernel refuses both to a same-uid process
# when the target is not dumpable. A failed prctl ends the launch before the ready line, so the box runs without
# the proxy. This covers only the proxy: other long-lived box-user processes stay open to such a takeover.
PROXY_LAUNCHER = (
    "import ctypes, runpy, sys\n"
    "if ctypes.CDLL(None, use_errno=True).prctl(4, 0, 0, 0, 0) != 0:\n"
    "    sys.exit('The egress proxy could not become non-dumpable.')\n"
    "sys.argv = sys.argv[1:]\n"
    "runpy.run_path(sys.argv[0], run_name='__main__')\n"
)
# A box env that names its own proxy keeps it; the record then misses its requests.
_PROXY_KEYS = ("HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy")

ResponseCapture = Callable[[httpx.Response], Awaitable[None]]
ClientFactory = Callable[[ResponseCapture | None], Any]
UsageFactory = Callable[..., Any]


class ImageCopyError(SandboxInfraError):
    """Report that a user image did not reach Vercel's registry."""


@dataclasses.dataclass
class _Copy:
    """One running image copy and the number of boxes that wait for it."""

    task: asyncio.Task[str]
    waiters: int = 0


# The digest pins the content, so each process copies one source image into
# one Vercel project once for each owner, and later boxes reuse that copy. The
# key holds the owner's repository, and the box refuses a source image outside
# it, so another owner never reuses a private copy. The key holds no pull
# credentials: the run's token renews about every 45 minutes, and a renewed
# token must not copy the same image again. A failed or cancelled copy is not
# kept. Tasks are kept for each event loop, because a task cannot be awaited
# from another loop.
_CopyKey = tuple[str, str, str, str]
_COPIED: dict[_CopyKey, str] = {}
_COPYING: dict[tuple[_CopyKey, asyncio.AbstractEventLoop], _Copy] = {}


async def _copy_image_once(copy_image: ImageCopier, source_image: str, pull_credentials: tuple[str, str] | None) -> str:
    """Copy one user image into Vercel's registry.

    Args:
        copy_image: The image copier.
        source_image: The user image, pinned by digest.
        pull_credentials: The (username, password) that read the source image.

    Returns:
        The copy's reference, pinned by digest.

    Raises:
        ImageCopyError: The copy failed, ran past ``COPY_TIMEOUT``, or
            returned no digest reference.
        BudgetError: A metered copier found no funds for the copy.
    """
    try:
        async with asyncio.timeout(COPY_TIMEOUT):
            copied = await copy_image(source_image, pull_credentials)
    except BudgetError:
        # A metered copier refused the copy before it started (SKY-891); the
        # budget stop must reach the run as it is, not as a failed copy.
        raise
    except Exception as error:
        # Only the type: a copier's message can echo the pull credentials.
        raise ImageCopyError(
            f"Could not copy the image {source_image} into Vercel's registry: {type(error).__name__}."
        ) from None
    if not digest_image(copied):
        raise ImageCopyError(f"The copy of {source_image} in Vercel's registry is not pinned by digest.")
    return copied


def _finish_copy(key: _CopyKey, loop: asyncio.AbstractEventLoop, copy: _Copy, task: asyncio.Task[str]) -> None:
    """Keep a successful copy, and drop this copy from the running copies.

    Args:
        key: The copy's cache key.
        loop: The event loop of the copy task.
        copy: The running copy that ended.
        task: The copy task, which is done.
    """
    if _COPYING.get((key, loop)) is copy:
        del _COPYING[(key, loop)]
    if not task.cancelled() and task.exception() is None:
        _COPIED[key] = task.result()


def _error_types(*names: str) -> tuple[type[BaseException], ...]:
    """Collect transport error classes from both httpx packages.

    Args:
        names: Error class names that exist in httpx and httpx2.

    Returns:
        The classes that the installed packages define.
    """
    found: list[type[BaseException]] = []
    for module in (httpx, httpx2):
        for name in names:
            error = getattr(module, name, None) if module is not None else None
            if isinstance(error, type):
                found.append(error)
    return tuple(found)


# Only errors where the request never reached the box are safe to resend:
# a resent create_process after a read error could start the command twice.
# httpx raises these three before it sends a byte: no connection opened, or
# none came free in the pool. A failure after the send is a read or write error.
_CONNECT_ERRORS = _error_types("ConnectError", "ConnectTimeout", "PoolTimeout")
_TRANSPORT_ERRORS = _error_types("TransportError")
_WAIT_ERRORS = _TRANSPORT_ERRORS + tuple(error for error in (SandboxStreamError, SandboxResponseError) if error)


def _is_retryable_wait_error(error: BaseException) -> bool:
    """Tell whether a failed ``wait()`` call can be repeated.

    Args:
        error: The error of the wait call.

    Returns:
        True for transport, stream and missing-code errors and 5xx answers.
    """
    if isinstance(error, _WAIT_ERRORS):
        return True
    return SandboxApiError is not None and isinstance(error, SandboxApiError) and error.status_code >= 500


def _is_session_stopped(error: BaseException) -> bool:
    """Tell whether an SDK error says that the runtime session ended.

    Args:
        error: The SDK error.

    Returns:
        True for a 410 answer or a ``sandbox_stopped`` error code.
    """
    if SandboxApiError is None or not isinstance(error, SandboxApiError):
        return False
    return error.status_code == 410 or error.code == "sandbox_stopped"


def _is_not_found(error: BaseException) -> bool:
    """Tell whether an SDK error says that the resource does not exist.

    Args:
        error: The SDK error.

    Returns:
        True for a 404 answer.
    """
    return SandboxApiError is not None and isinstance(error, SandboxApiError) and error.status_code == 404


def _settle_failure(error: Exception) -> Exception:
    """Return the usage error that a failed settle raises from ``stop()``.

    Args:
        error: The settle failure.

    Returns:
        A usage error unchanged. Any other failure becomes a
        ``UsagePendingError``, because the reservation stays pending and its
        own text can hold database details.
    """
    if isinstance(error, UsagePendingError | BudgetError):
        return error
    pending = UsagePendingError("Sandbox usage is not yet settled; the reservation remains active.")
    pending.__cause__ = error
    return pending


async def _close_client(client: Any) -> None:
    """Close a snapshot SDK client, bounded so a hung close cannot hold the caller.

    Args:
        client: The SDK client.
    """
    try:
        await asyncio.wait_for(client.aclose(), STOP_TIMEOUT)
    except Exception as error:
        logger.warning("Sandbox snapshot client did not close: %s", type(error).__name__)


@dataclasses.dataclass
class _Command:
    """One started command and what a stop needs to reach it.

    Attributes:
        session: The SDK runtime session.
        sudo: The command runs as root.
        group: The box file with its process group, or ``None`` for a command with no limit.
        process: The SDK process handle, or ``None`` until the start request answers.
    """

    session: Any
    sudo: bool
    group: str | None
    process: Any = None


def _outer_interfaces(routes: str) -> set[str]:
    """Find the interfaces that lead out of a box.

    Not only a default route leads out: two routes to half of all addresses each win over it, and so does a route to
    any smaller public network. The bridges of Docker have private networks.

    Args:
        routes: The text of ``/proc/net/route``.

    Returns:
        The names of the interfaces with a route to public addresses.
    """
    names: set[str] = set()
    for line in routes.splitlines():
        row = line.split()
        try:
            # The kernel writes the address and the mask as numbers in the byte order of the CPU, which is little here.
            address, mask = (ipaddress.IPv4Address(bytes.fromhex(row[at])[::-1]) for at in (1, 7))
            network = ipaddress.IPv4Network((int(address), int(mask).bit_count()))
            refused = int(row[3], 16) & _ROUTE_REJECT
        except (IndexError, ValueError):
            continue
        if not refused and network.is_global and not network.is_multicast:
            names.add(row[0])
    return names


def _interface_bytes(text: str) -> dict[str, tuple[int, int]]:
    """Read the counters of ``/proc/net/dev``.

    Args:
        text: Its text; a line with no counters does not count.

    Returns:
        The received and the sent bytes of each interface, since the box started.
    """
    counts: dict[str, tuple[int, int]] = {}
    for line in text.splitlines():
        name, colon, rest = line.partition(":")
        values = rest.split()
        if colon and len(values) > 8 and values[0].isdecimal() and values[8].isdecimal():
            counts[name.strip()] = (int(values[0]), int(values[8]))
    return counts


def _bash(args: Sequence[str], *, sudo: bool = False) -> tuple[str, list[str]]:
    """Make the program and arguments that start one box bash.

    Args:
        args: The arguments after the shell flags: the script, then its ``$0`` and parameters.
        sudo: The command runs as root, so it keeps the right to raise
            privileges, and its script starts with ``PATH`` set to ``ROOT_PATH``.

    Returns:
        The program and its arguments for the SDK.
    """
    if sudo:
        script, *rest = args
        return "/bin/bash", [*SHELL_FLAGS, f"export PATH={ROOT_PATH}; {script}", *rest]
    # setpriv looks up a bare name on the box PATH, which the box user can write.
    return UNPRIVILEGED[0], [*UNPRIVILEGED[1:], "/bin/bash", *SHELL_FLAGS, *args]


def _wrapper(inner: str, token: str, *, sudo: bool) -> tuple[str, str, str, str]:
    """Make the exec wrapper script and the paths of its output and exit code files.

    Args:
        inner: The command line that the wrapper runs.
        token: The command's unique token.
        sudo: The wrapper runs as root.

    Returns:
        The script, the stdout path, the stderr path and the exit code path.
    """
    if not sudo:
        out_path, err_path, sentinel = (
            f"{OUTPUT_PREFIX}{token}.out",
            f"{OUTPUT_PREFIX}{token}.err",
            f"{EXIT_PREFIX}{token}",
        )
        return f"{inner} > {out_path} 2> {err_path}; {_exit_with_code(sentinel)}", out_path, err_path, sentinel
    folder = f"{ROOT_OUTPUT_PREFIX}{token}"
    out_path, err_path, sentinel = f"{folder}/output.out", f"{folder}/output.err", f"{folder}/exit"
    # No ``-p``: mkdir fails on anything already at the name, a dangling link
    # too, and the command then never runs.
    script = f"/bin/mkdir -m 0755 {folder} || exit 1; {inner} > {out_path} 2> {err_path}; {_exit_with_code(sentinel)}"
    return script, out_path, err_path, sentinel


def _exit_with_code(sentinel: str) -> str:
    """Make the wrapper's end: write the command's exit code, then exit with it.

    ``process.wait()`` gives the wrapper shell's own status. A wrapper that
    ends with its ``echo`` exits 0, so every failed command looked successful.

    Args:
        sentinel: The path of the exit code file.

    Returns:
        The shell text that follows the command.
    """
    return f"code=$?; echo $code > {sentinel}; exit $code"


def box_name(operation_key: str | None, budget: Any | None = None) -> str:
    """Make the provider name of one box.

    Args:
        operation_key: The stable key of the logical create, or ``None``.
        budget: The budget runtime of a protected box, or ``None``.

    Returns:
        A name that is the same for the same key and budget, or a random name
        when there is no key.
    """
    if operation_key is None:
        return f"skynet-{uuid.uuid4().hex}"
    parts = [budget.budget_id, budget.generation, operation_key] if budget is not None else [operation_key]
    return "skynet-" + json_fingerprint(parts)[:48]


# One path segment below a credential prefix: no '%' and no ';', and after any leading dots a character that is
# not ',' or '='. So a '.', '..', empty ('//'), percent-encoded ('%2e', '%2f') or backslash segment never
# matches, and neither does a path parameter such as '..;' or '..=x', which Tomcat and Jetty read as '..'.
# The regex uses only character classes, plain groups, '*', '?' and anchors, because the edge's regex dialect is
# not known to support escapes, non-capturing groups or lookarounds.
_CLEAN_SEGMENT = r"/[.]*[A-Za-z0-9_~!$&'()+:@-][A-Za-z0-9._~!$&'()+,=:@-]*"


def _path_regex(path: str) -> str:
    """Build the edge regex that matches a path prefix and only the clean paths below it.

    Args:
        path: The normalized, non-root path prefix, such as ``/team``.

    Returns:
        An anchored regex that matches ``path``, ``path/`` and clean segments below it.
    """
    literal = "".join(char if char.isalnum() or char == "/" else f"[{char}]" for char in path.rstrip("/"))
    return f"^{literal}({_CLEAN_SEGMENT})*/?$"


def _header_rules(path: str, headers: Mapping[str, str]) -> tuple[Any, ...]:
    """Build the SDK rules that add headers to a host's requests under one path prefix.

    Args:
        path: The normalized path prefix; ``/`` covers the whole host.
        headers: The headers to add.

    Returns:
        One rule for the root, else one rule for the prefix and the clean paths below it.
    """
    transform = (NetworkPolicyTransform(headers=dict(headers)),)
    if path == "/":
        return (NetworkPolicyRule(transform=transform),)
    # A bare starts_with("/mcp") also matches "/mcp-admin", another server's path on the same host (SKY-833).
    # The edge matches the raw path, so starts_with("/team/") also gives the headers to '/team/../admin',
    # which a server that normalizes the path serves as '/admin'. Such a request goes out with no headers.
    match = NetworkPolicyRequestMatcher(path=NetworkPolicyMatcher.regex(_path_regex(path)))
    return (NetworkPolicyRule(transform=transform, match=match),)


def policy_confirmed(policy: NetworkPolicy, readback: Any | None, denied_subnets: Sequence[str] = ()) -> bool:
    """Check a policy readback against the policy that was sent.

    Any readback that does not prove the policy is rejected.

    Args:
        policy: The policy that the provider must apply.
        readback: The ``NetworkPolicyReadback`` of the session, or ``None``.
        denied_subnets: The address ranges that a policy with a network must also deny.

    Returns:
        True only when the readback proves the policy.
    """
    if readback is None:
        return False
    domains = tuple(readback.allowed_domains or ())
    subnets = readback.subnets
    subnet_allow = subnets is not None and bool(subnets.allow)
    if policy.disabled:
        return readback.mode == "deny-all" or (readback.mode == "custom" and not domains and not subnet_allow)
    if not set(denied_subnets) <= set((subnets.deny if subnets is not None else None) or ()):
        return False
    if policy.allowed_hosts:
        return (
            readback.mode == "custom"
            and "*" not in domains
            and set(domains) <= set(policy.allowed_hosts)
            and not subnet_allow
        )
    return readback.mode == "allow-all" or (readback.mode == "custom" and "*" in domains)


@dataclasses.dataclass
class _OutputTail:
    """The read state of one command output file."""

    stream: str
    path: str
    offset: int = 0
    emitted: int = 0
    decoder: codecs.IncrementalDecoder = dataclasses.field(
        default_factory=lambda: codecs.getincrementaldecoder("utf-8")(errors="replace")
    )


class _LimitedOutput:
    """Take the log of a box command and keep only its start.

    The SDK keeps a captured log whole. It writes to a stream event by event.
    """

    def __init__(self, limit: int) -> None:
        """Start empty.

        Args:
            limit: The most characters to keep.
        """
        self._left = limit
        self._parts: list[str] = []
        self.cut = False

    def write(self, text: str) -> int:
        """Keep what still fits.

        Args:
            text: The next part of the log.

        Returns:
            The length of the part, as a text stream does.
        """
        if self._left and text:
            self._parts.append(text[: self._left])
        self.cut |= len(text) > self._left
        self._left = max(0, self._left - len(text))
        return len(text)

    def flush(self) -> None:
        """Do nothing: the SDK asks for this method."""

    def text(self) -> str:
        """Return the kept start of the log."""
        return "".join(self._parts)


async def _stop_poller(poller: asyncio.Future[None] | None) -> BaseException | None:
    """Cancel the output poller and wait until it ends.

    Args:
        poller: The poller task, or ``None`` when no sink exists.

    Returns:
        The sink error that ended the poller, or ``None``.
    """
    if poller is None:
        return None
    poller.cancel()
    await asyncio.wait({poller})
    return None if poller.cancelled() else poller.exception()


class VercelEnvironment(SandboxEnvironment):
    """Run commands in one Vercel sandbox.

    With a budget the box is protected: it reserves the first lifetime slice
    before the create call and funds each later slice before the extension.
    """

    capabilities = VERCEL_CAPABILITIES
    # The file API writes with root rights, so a guest model mailbox can keep
    # its folders in sticky /tmp, where the box user cannot swap them (SKY-902).
    root_file_writes = True

    def __init__(
        self,
        spec: SandboxSpec,
        *,
        budget: Any | None = None,
        client_factory: ClientFactory | None = None,
        usage_factory: UsageFactory = VercelUsageReservation,
        pacing: ProviderPacing | None = None,
        at_capacity: Callable[[], Awaitable[bool]] | None = None,
        clock: Clock | None = None,
        snapshot_id: str | None = None,
        snapshot_usage_factory: UsageFactory = VercelSnapshotReservation,
        services: Sequence[ComposeService] = (),
        recorder: CallRecorder | None = None,
        source_image: str | None = None,
        pull_credentials: tuple[str, str] | None = None,
        copy_image: ImageCopier | None = None,
        user_image_repository: str | None = None,
        count_network: bool = False,
        denied_subnets: Sequence[str] = (),
        headers_in_snapshot: bool = False,
        read_limit_bytes: int | None = None,
    ) -> None:
        """Check the spec and prepare the box without a network call.

        Args:
            spec: The sandbox to open.
            budget: The ``BudgetRuntime`` that funds the box, or ``None``.
            client_factory: Makes the async SDK client from a response
                capture hook. The default reads the Vercel settings.
            usage_factory: Makes the usage reservation of a protected box.
            pacing: The read and create buckets of the provider.
            at_capacity: Returns True while the provider has no capacity.
            clock: The clock for waits and timings.
            snapshot_id: Start the box from this run snapshot instead of the image.
            snapshot_usage_factory: Makes the storage reservation of a snapshot.
            services: The compose services in start order. The box grows by
                their size; ``start_services`` starts them.
            recorder: Writes each request of the in-box egress proxy into the
                run record, or ``None`` for no proxy.
            source_image: A user image in a neutral OCI registry, pinned by
                digest. The box copies it into Vercel's registry before it
                starts. ``None`` starts the box from the spec or default image.
            pull_credentials: The (username, password) that read the source
                image, or ``None`` for a public image.
            copy_image: Copies the source image into Vercel's registry.
            user_image_repository: The owner's image repository (SKY-888).
                A source image needs it and must lie under it.
            count_network: Keep the provider's count of the transfer for
                ``network_use``. A protected box settles its transfer itself.
            denied_subnets: Address ranges that no policy of this box reaches,
                also through an allowed host name that resolves into them.
            headers_in_snapshot: Let a box with injected headers become a
                snapshot. A host can echo a header value into the box's disk,
                so set it only when the owner of the headers is the only one
                who ever starts a box from that snapshot.
            read_limit_bytes: The most bytes that the backend takes from one
                file or output stream. A box whose user has root needs it,
                because no limit inside that box holds. ``None`` reads all.

        Raises:
            SandboxSpecError: The spec is invalid, a protected box has no
                operation key, the services do not fit the largest box, or
                the user image is not pinned by digest, has no owner
                repository, lies outside it, or differs from the spec image.
            SandboxFatalError: A user image comes with no image copier.
        """
        if source_image is not None:
            if not digest_image(source_image):
                raise SandboxSpecError("A user image must be pinned by digest: name@sha256:<64 hex>.")
            # Fail closed: the copy cache is keyed by owner, so a user image
            # with no owner could reuse another owner's copy.
            if user_image_repository is None:
                raise SandboxSpecError("A user image needs the owner's image repository.")
            if not in_repository(source_image, user_image_repository):
                raise SandboxSpecError("The user image is not in the owner's image repository.")
            if spec.image not in (None, source_image):
                raise SandboxSpecError("The spec names an image other than the user image.")
            if copy_image is None:
                raise SandboxFatalError("The Vercel sandbox needs an image copier to start from a user image.")
        if budget is not None:
            if spec.operation_key is None:
                raise SandboxSpecError("A protected Vercel sandbox needs an operation key.")
            # A protected box injects no headers: credentials stay in the
            # control plane, outside the guest.
            self.capabilities = dataclasses.replace(VERCEL_CAPABILITIES, protected=True, injects_headers=False)
        if services:
            # Check the workload size alone first, so an invalid request is not
            # hidden by the larger size that the services add.
            validate_spec(spec, self.capabilities)
            spec = dataclasses.replace(spec, resources=box_resources(spec.resources, services, self.capabilities))
        super().__init__(spec)
        self._services = tuple(services)
        self._services_up: list[ComposeService] = []
        self._budget = budget
        self._client_factory = client_factory or self._make_client
        self._usage_factory = usage_factory
        self._pacing = pacing
        self._at_capacity = at_capacity
        self._clock = clock or SYSTEM_CLOCK
        self.name = spec.name or box_name(spec.operation_key, budget)
        self.timings = BoxTimings(self.name, clock=self._clock.monotonic)
        self._client: Any | None = None
        self._usage: Any | None = None
        self._box: Any | None = None
        self._session: Any | None = None
        self._create_dispatched = False
        self._renewer: asyncio.Task[None] | None = None
        self._transfer_watch: asyncio.Task[None] | None = None
        self._billing_call: asyncio.Future[Any] | None = None
        self._starting: asyncio.Future[None] | None = None
        self._stop_task: asyncio.Future[None] | None = None
        self._settle_error: Exception | None = None
        self._halted = False
        self._funded_until: float | None = None
        # The latest time at which Vercel itself ends the session, also after an extension that nothing confirmed.
        self._ends_by = 0.0
        self._stop_unconfirmed = False
        self._budget_stop: BudgetReached | None = None
        self.snapshot_id = snapshot_id
        self._snapshot_usage_factory = snapshot_usage_factory
        self._secret_exposed = False
        self._headers_injected = False
        self._headers_in_snapshot = headers_in_snapshot
        self._snapshotted = False
        self._snapshot_orphaned = False
        self._recorder = recorder
        self._egress_log: str | None = None
        self._egress_rows = 0
        self._proxy_env: dict[str, str] = {}
        self._source_image = source_image
        self._pull_credentials = pull_credentials
        self._copy_image = copy_image
        self._user_image_repository = user_image_repository
        self._copied_image: str | None = None
        self._count_network = count_network
        # Only a box that had a network can owe transfer, so the stop of any other box waits for no receipt.
        self._had_network = not self.spec.network_disabled
        self._denied_subnets = tuple(denied_subnets)
        self._read_limit = read_limit_bytes
        self._transferred = 0
        self._receipt_final = False
        # The bytes in and out of each outer interface of the running box, and whether they stopped being a proof.
        self._interfaces: dict[str, tuple[int, int]] = {}
        self._unmeasured = False
        self._count_checked = False

    @property
    def usage(self) -> Any | None:
        """Return the usage reservation of a protected box, once it exists."""
        return self._usage

    @classmethod
    def preflight(cls) -> None:
        """Check that the SDK and the credentials exist.

        Raises:
            SandboxFatalError: The SDK or a credential setting is missing.
        """
        if SandboxClient is None:
            raise SandboxFatalError("The vercel-sandbox package is not installed.")
        if not (settings.vercel_token and settings.vercel_team_id and settings.vercel_project_id):
            raise SandboxFatalError("The Vercel sandbox credentials are not configured.")

    @staticmethod
    def _make_client(capture: ResponseCapture | None) -> Any:
        """Make the async SDK client that reads the Vercel settings.

        Args:
            capture: Receives every response after its body is read, or ``None``.

        Returns:
            A ``SandboxClient`` that opens its transport on first use.
        """
        VercelEnvironment.preflight()
        token = settings.vercel_token.get_secret_value()
        team_id = settings.vercel_team_id
        project_id = settings.vercel_project_id

        async def credentials() -> Any:
            """Return the credentials of the Vercel project.

            Returns:
                The SDK credentials.
            """
            return SandboxCredentials(token=token, team_id=team_id, project_id=project_id)

        async def on_response(response: httpx.Response) -> None:
            """Hand a response to the usage capture.

            Args:
                response: The SDK response.
            """
            if capture is None:
                return
            # The SDK drops provider fields that billing needs, so read the raw body first.
            await response.aread()
            await capture(response)

        read_timeout = max(settings.vercel_sandbox_max_lifetime_seconds, 60.0)
        return SandboxClient.create(
            options=SandboxServiceOptions(credentials_factory=credentials),
            httpx_client_factory=lambda: httpx.AsyncClient(
                timeout=httpx.Timeout(60.0, read=read_timeout), event_hooks={"response": [on_response]}
            ),
        )

    async def _capture(self, response: httpx.Response) -> None:
        """Pass one provider response to the usage reservation.

        Args:
            response: A response whose body is already read.
        """
        if self._usage is not None:
            await asyncio.to_thread(self._usage.capture_response, response)
        if (self._count_network or self._interfaces) and (receipt := session_receipt(response)) is not None:
            self._check_count(receipt)
            if self._count_network:
                self._keep_receipt(receipt)

    def _check_count(self, receipt: Mapping[str, Any]) -> None:
        """Log a box whose final receipt is far above its own count. The receipt settles the cost in each case.

        Args:
            receipt: The usage fields of the box's session.
        """
        transferred = transferred_bytes(receipt)
        if self._count_checked or receipt.get("status") != "stopped" or transferred is None:
            return
        self._count_checked = True
        measured = self._measured_bytes()
        if transferred - measured > RECEIPT_GAP_BYTES:
            logger.warning(
                "The final receipt of sandbox %s is far above its own count: %d and %d bytes.",
                self.name,
                transferred,
                measured,
            )

    def _keep_receipt(self, receipt: Mapping[str, Any]) -> None:
        """Keep the transfer of a session receipt; the count never goes down.

        Args:
            receipt: The usage fields of the box's session.
        """
        transferred = transferred_bytes(receipt)
        if transferred is not None:
            self._transferred = max(self._transferred, transferred)
        self._receipt_final = receipt.get("status") == "stopped" and transferred is not None

    def network_use(self) -> NetworkUse:
        """Return the transfer that Vercel reported last, and what the box's own counters show.

        Returns:
            The transfer; final with the receipt of a stopped session, or after the box stopped without one. Then
            the box's own count stands for the receipt that never came.
        """
        stopped = self._stop_task is not None and self._stop_task.done()
        measured = self._measured_bytes()
        transferred = self._transferred
        if stopped and not self._receipt_final:
            transferred = max(transferred, measured)
        return NetworkUse(
            transferred, final=self._receipt_final or stopped, measured=None if self._unmeasured else measured
        )

    def _measured_bytes(self) -> int:
        """Return the bytes that the box's counters showed last, in both directions."""
        return sum(received + sent for received, sent in self._interfaces.values())

    async def read_network_use(self) -> None:
        """Measure the transfer of the running box. Never raises an Exception."""
        if self._count_network and self._session is not None and self._stop_task is None and not self._halted:
            await self._measure(self._session)

    async def _measure(self, session: Any) -> None:
        """Read the kernel's traffic counters of the box as root. Never raises an Exception.

        They count both directions from the start of the box, like the transfer that the user pays. Root in the box
        can still falsify them; the agent's user becomes root through Docker.

        Args:
            session: The SDK runtime session.
        """
        if self._unmeasured:
            return
        problem = ""
        for attempt in range(1, EXEC_ATTEMPTS + 1):
            try:
                if self._pacing is not None:
                    await self._pacing.reads.acquire()
                async with asyncio.timeout(COUNTER_TIMEOUT):
                    done = await self._run_helper(
                        session, *_bash([COUNTER_SCRIPT], sudo=True), sudo=True, kill_after=COUNTER_TIMEOUT
                    )
                if done.returncode == 0:
                    problem = self._keep_counters(done.stdout)
                    break
                problem = f"exit {done.returncode}"
            except Exception as error:
                if _is_session_stopped(error) or _is_not_found(error):
                    # A box that is gone moves nothing more, so its last count stays.
                    return
                problem = type(error).__name__
            if attempt < EXEC_ATTEMPTS:
                await self._clock.sleep(COUNTER_RETRY_DELAY)
        if problem:
            self._unmeasured = True
            logger.warning("The network counters of sandbox %s cannot be used: %s", self.name, problem)

    def _keep_counters(self, text: str) -> str:
        """Take one read of the box's counters.

        Args:
            text: The routes and the counters.

        Returns:
            Why the read proves nothing, or an empty string.
        """
        counts = _interface_bytes(text)
        # The read of the start decides which interfaces count: no command ran before it. A later way out through
        # another interface moves bytes that nobody counts.
        names = _outer_interfaces(text)
        if not names or not names <= counts.keys():
            return "no outer interface"
        if self._interfaces and names != self._interfaces.keys():
            return "the outer interfaces changed"
        now = {name: counts[name] for name in names}
        if any(new < old for name, last in self._interfaces.items() for new, old in zip(now[name], last, strict=True)):
            return "a counter fell"
        self._interfaces = now
        return ""

    async def _read_transfer(self) -> None:
        """Read Vercel's count of a stopped session. Never raises an Exception."""
        token = settings.vercel_token
        if self._session is None or token is None:
            return
        try:
            reader = VercelSessionUsageClient(token.get_secret_value(), str(settings.vercel_team_id))
            receipt = await asyncio.to_thread(reader, self._session.id)
            self._check_count(receipt)
            self._keep_receipt(receipt)
        except Exception as error:
            logger.warning("Sandbox %s transfer was not read: %s", self.name, type(error).__name__)

    async def _read_final_network_use(self) -> None:
        """Wait a short time for the final receipt; call it before the destroy, which removes the receipt."""
        if not self._count_network or not self._had_network or self._session is None:
            return
        deadline = self._clock.monotonic() + BUILDER_RECEIPT_WAIT
        while not self._receipt_final and self._clock.monotonic() < deadline:
            await self._read_transfer()
            if not self._receipt_final:
                await self._clock.sleep(BUILDER_RECEIPT_POLL)
        if not self._receipt_final:
            logger.warning("Sandbox %s has no final transfer receipt, so its last count is used.", self.name)

    def _first_ms(self) -> int:
        """Return the lifetime of the first create, in milliseconds.

        Returns:
            One slice for a protected box, or the whole lifetime.
        """
        whole = math.ceil(self.spec.lifetime_seconds * 1000)
        return min(whole, SLICE_MS) if self._budget is not None else whole

    def _usage_request(self) -> dict[str, Any]:
        """Build the usage request that the reservation prices.

        Returns:
            The immutable resource and network parameters of the create.
        """
        hosts = sorted(set(self.spec.allowed_hosts))
        return {
            "name": self.name,
            "image": self._image(),
            "lifetime_ms": self._first_ms(),
            "vcpus": self.spec.resources.cpus,
            "network_disabled": self.spec.network_disabled,
            **({"allowed_hosts": hosts, "network_bytes_cap": SANDBOX_NETWORK_BYTES_CAP} if hosts else {}),
            "ports": [],
            "persistent": False,
            "environment_fingerprint": json_fingerprint(dict(self.spec.env)),
            **({"snapshot_id": self.snapshot_id} if self.snapshot_id else {}),
        }

    def _resources(self) -> Any | None:
        """Build the SDK size of the box.

        Returns:
            The vCPU and memory size, or ``None`` when the spec sends no size.
        """
        request = resolve_resources(self.spec.resources, self.capabilities)
        if request.mode is ResourceMode.IGNORE:
            return None
        return SandboxResources(vcpus=request.cpus, memory=request.memory_mb)

    def _image(self) -> str:
        """Return the image of the box.

        Returns:
            The copy of the user image, else the spec image, else the
            configured default.
        """
        return self._copied_image or self.spec.image or settings.vercel_sandbox_image

    async def _copy_source_image(self) -> str:
        """Return the copy of the user image in Vercel's registry, and copy it once.

        Boxes of the same owner that start at the same time wait for one copy,
        also when their pull credentials differ. Each waiter is shielded: a cancel of one waiter
        does not stop the copy while another box still waits for it. The copy
        is cancelled only when its last waiter leaves.

        Returns:
            The copy's reference, pinned by digest.

        Raises:
            ImageCopyError: The copy failed, ran past ``COPY_TIMEOUT``, or
                returned no digest reference.
        """
        assert self._source_image is not None
        assert self._copy_image is not None
        assert self._user_image_repository is not None
        key = (
            self._source_image,
            self._user_image_repository,
            str(settings.vercel_team_id),
            str(settings.vercel_project_id),
        )
        copied = _COPIED.get(key)
        if copied is not None:
            return copied
        loop = asyncio.get_running_loop()
        copy = _COPYING.get((key, loop))
        if copy is None:
            task = loop.create_task(_copy_image_once(self._copy_image, self._source_image, self._pull_credentials))
            copy = _Copy(task)
            _COPYING[(key, loop)] = copy
            task.add_done_callback(functools.partial(_finish_copy, key, loop, copy))
        copy.waiters += 1
        try:
            return await asyncio.shield(copy.task)
        finally:
            copy.waiters -= 1
            if copy.waiters == 0 and not copy.task.done():
                # A later box starts a new copy instead of joining this one.
                if _COPYING.get((key, loop)) is copy:
                    del _COPYING[(key, loop)]
                copy.task.cancel()

    def _sdk_policy(self, policy: NetworkPolicy, *, update: bool) -> Any | None:
        """Build the SDK network policy of one Skynet policy.

        Args:
            policy: The Skynet policy.
            update: True for a policy change, where open egress must be explicit.

        Returns:
            The SDK policy, or ``None`` for the create default of open egress.
        """
        rules = {
            host: tuple(rule for path, headers in prefixes.items() for rule in _header_rules(path, headers))
            for host, prefixes in {**self.spec.inject_headers, **policy.inject_headers}.items()
        }
        if policy.disabled:
            return SdkNetworkPolicy.deny_all()
        subnets = None
        if self._denied_subnets:
            subnets = NetworkPolicySubnets(deny=self._denied_subnets)  # ty: ignore[not-callable]
        if policy.allowed_hosts:
            allow = {host: rules.get(host, ()) for host in policy.allowed_hosts}
            return SdkNetworkPolicy.custom(allow=allow, subnets=subnets)
        # allow_all() cannot carry denied subnets.
        if rules or subnets:
            return SdkNetworkPolicy.custom(allow={"*": (), **rules}, subnets=subnets)
        return SdkNetworkPolicy.allow_all() if update else None

    @contextlib.asynccontextmanager
    async def _reserve(self) -> AsyncIterator[Any | None]:
        """Reserve the first slice of a protected box.

        Yields:
            The usage reservation, or ``None`` for an unprotected box.
        """
        if self._budget is not None and self._usage is None:
            reserving = asyncio.ensure_future(
                asyncio.to_thread(
                    self._usage_factory, self._budget, self._usage_request(), operation_key=self.spec.operation_key
                )
            )
            try:
                self._usage = await asyncio.shield(reserving)
            except asyncio.CancelledError:
                # The thread cannot be cancelled and may still reserve; keep
                # its result so the teardown releases it instead of leaking it.
                while not reserving.done():
                    with contextlib.suppress(asyncio.CancelledError):
                        await asyncio.shield(reserving)
                if not reserving.cancelled() and reserving.exception() is None:
                    self._usage = reserving.result()
                raise
        yield self._usage

    async def start(self) -> None:
        """Wait for capacity, reserve the budget, then create the box.

        A failed create is not retried, because the create may have reached
        Vercel. Any failure or cancel stops the box and keeps or releases the
        reservation before the error goes on. The work runs in its own task,
        so a ``stop()`` during the start can cancel it and then stop the box.

        Raises:
            StartTimeoutError: The create did not finish in time.
            SandboxInfraError: The box came back without a usable session, or
                a ``stop()`` ended the start.
        """
        if self._stop_task is not None:
            raise SandboxInfraError("The Vercel sandbox is stopped; it cannot start again.")
        self._starting = asyncio.ensure_future(self._start())
        try:
            await self._starting
        except BaseException as error:
            if self._stop_task is None:
                self._stop_task = asyncio.ensure_future(self._teardown(error))
            await asyncio.shield(self._stop_task)
            current = asyncio.current_task()
            if isinstance(error, asyncio.CancelledError) and current is not None and not current.cancelling():
                # Only stop() cancelled the start task; the caller was not
                # cancelled, so it must not see a CancelledError.
                raise SandboxInfraError("The Vercel sandbox stopped during start.") from None
            raise
        await self._start_egress_proxy()

    async def _run_box_script(self, session: Any, script: str) -> Any:
        """Run one short Skynet script in the box and capture its output.

        Args:
            session: The SDK runtime session.
            script: The shell script.

        Returns:
            The completed process.

        Raises:
            TimeoutError: The script did not end in ``OUTPUT_POLL_TIMEOUT``.
        """
        if self._pacing is not None:
            await self._pacing.reads.acquire()
        async with asyncio.timeout(OUTPUT_POLL_TIMEOUT):
            return await session.run_process(*_bash([script]), capture_output=True, kill_after=OUTPUT_POLL_TIMEOUT)

    async def _start_egress_proxy(self) -> None:
        """Start the record-only egress proxy in the box. Never raises an Exception.

        The proxy tunnels any ``CONNECT`` target and checks nothing: the
        Vercel edge enforces the allowlist on every connection the box makes,
        so the proxy reaches only what the box can reach. A box whose proxy
        does not start runs without it, and its requests go unrecorded.
        """
        if self._recorder is None or any(key in self.spec.env for key in _PROXY_KEYS):
            return
        token = uuid.uuid4().hex
        script = f"{EGRESS_PREFIX}{token}.py"
        log = f"{EGRESS_PREFIX}{token}.log"
        lifetime = math.ceil(self.spec.lifetime_seconds)
        # A box with no python3, setsid or nohup, or a proxy that exits, ends the wait at once.
        # One `command -v` with several names succeeds when any one exists, so check each name.
        launch = (
            "for tool in python3 setsid nohup; do command -v $tool > /dev/null || exit 1; done; "
            f"setsid nohup python3 -I -c {shlex.quote(PROXY_LAUNCHER)} "
            f"{script} {EGRESS_PROXY_PORT} {lifetime} '*' > {log} 2>&1 < /dev/null & "
            "proxy=$!; "
            f"for _ in $(seq {EGRESS_READY_POLLS}); do grep -qx {READY_MARKER} {log} 2>/dev/null && exit 0; "
            "kill -0 $proxy 2>/dev/null || exit 1; sleep 0.1; done; exit 1"
        )
        try:
            await self.upload_files({script: PROXY_SOURCE})
            started = await self._run_box_script(self._require_session(), launch)
        except Exception as error:
            logger.warning("Sandbox %s runs with no egress record: %s", self.name, type(error).__name__)
            return
        if started.returncode != 0:
            logger.warning("Sandbox %s runs with no egress record: the proxy did not start.", self.name)
            return
        self._egress_log = log
        url = f"http://127.0.0.1:{EGRESS_PROXY_PORT}"
        local = "localhost,127.0.0.1,::1"
        self._proxy_env = {"HTTPS_PROXY": url, "https_proxy": url, "NO_PROXY": local, "no_proxy": local}

    def _with_proxy(self, env: Mapping[str, str] | None) -> Mapping[str, str] | None:
        """Add the in-box proxy address to a command env.

        Args:
            env: The command's own env, or ``None``.

        Returns:
            The env with the proxy keys that neither the box env nor the
            command env sets; the command env unchanged when it names a proxy.
        """
        if not self._proxy_env or (env and any(key in env for key in _PROXY_KEYS)):
            return env
        added = {key: value for key, value in self._proxy_env.items() if key not in self.spec.env}
        return {**added, **(env or {})}

    async def _record_egress(self) -> None:
        """Write the requests the in-box proxy logged into the run record. Never raises an Exception.

        The read takes only the end of the log, and a log is read once. The
        rows count against the box and run caps of ``egress_record``.
        """
        log, self._egress_log = self._egress_log, None
        session = self._session
        if log is None or session is None or self._halted:
            return
        try:
            read = await self._run_box_script(session, f"tail -n {LOG_LINES} {log} 2>/dev/null | head -c {LOG_BYTES}")
            # Each record is a synchronous database write, so it runs off the event loop.
            self._egress_rows += await asyncio.to_thread(
                record_calls,
                self._recorder,
                read.stdout.encode(errors="replace"),
                box_secrets(self.spec.env),
                box_rows=self._egress_rows,
                source=VERCEL_SOURCE,
            )
        except Exception as error:
            logger.warning("Could not record the egress requests of %s: %s", self.name, type(error).__name__)

    async def prepare(self) -> None:
        """Copy the user image, when the box needs a copy and has none yet."""
        # A snapshot already holds the image's files, so its box needs no copy.
        if self._source_image is not None and self.snapshot_id is None and self._copied_image is None:
            with self.timings.phase("copy"):
                self._copied_image = await self._copy_source_image()

    async def _start(self) -> None:
        """Copy a user image, make the client, then wait for capacity, reserve and create the box."""
        await self.prepare()
        with self.timings.phase("create"):
            if self._client is None:
                self._client = self._client_factory(self._capture)
            await create_with_capacity(
                self._create,
                self._reserve,
                at_capacity=self._at_capacity,
                bucket=self._pacing.creates if self._pacing else None,
                clock=self._clock,
            )

    async def start_services(self, base_dir: str) -> None:
        """Start the compose services in the running box, in start order.

        Args:
            base_dir: The absolute folder of the repository in the box. A
                relative service ``working_dir``, and a missing one, resolve in it.

        Raises:
            SandboxInfraError: A service did not start.
            HealthcheckError: A service did not become healthy.
        """
        services = [
            dataclasses.replace(
                service,
                working_dir=posixpath.join(base_dir, service.working_dir) if service.working_dir else base_dir,
            )
            for service in self._services
        ]
        with self.timings.phase("services"):
            await start_services(self, services, self._services_up)

    async def _create(self, usage: Any | None) -> None:
        """Send the create call and confirm the session.

        Args:
            usage: The usage reservation, or ``None``.

        Raises:
            ProviderAtCapacityError: Vercel answered 429 for an unprotected box.
        """
        initial = NetworkPolicy(disabled=self.spec.network_disabled, allowed_hosts=tuple(self.spec.allowed_hosts))
        first_ms = self._first_ms()
        deadline = self._clock.monotonic() + CREATE_TIMEOUT
        try:
            async with asyncio.timeout(CREATE_TIMEOUT):
                while True:
                    operation = self._client.create_sandbox(
                        name=self.name,
                        image=None if self.snapshot_id else self._image(),
                        source=SnapshotSource(snapshot_id=self.snapshot_id) if self.snapshot_id else None,
                        ports=[],
                        execution_time_limit=timedelta(milliseconds=first_ms),
                        resources=self._resources(),
                        persistent=False,
                        network_policy=self._sdk_policy(initial, update=False),
                        env=dict(self.spec.env),
                        tags=dict(self.spec.tags),
                    )
                    self._create_dispatched = True
                    try:
                        self._box = await operation
                        break
                    except Exception as error:
                        if SandboxApiError is None or not isinstance(error, SandboxApiError):
                            raise
                        if error.status_code == 429 and usage is None:
                            raise ProviderAtCapacityError("Vercel has no sandbox capacity.") from error
                        # The image or snapshot is still being prepared; Vercel
                        # made no box, so this is a provider state, not a failed attempt.
                        if error.code != "image_not_ready" or self._clock.monotonic() >= deadline:
                            raise
                    await self._clock.sleep(IMAGE_RETRY_DELAY)
        except TimeoutError as error:
            raise StartTimeoutError(CREATE_TIMEOUT) from error
        session = self._box.current_session
        if session is None:
            raise SandboxInfraError("The Vercel sandbox has no running session.")
        self._session = session
        self._ends_by = self._clock.monotonic() + first_ms / 1000
        if usage is not None:
            self._funded_until = self._clock.monotonic() + first_ms / 1000
            await self._billing(usage.confirm_created, session)
        must_confirm = initial.disabled or initial.allowed_hosts or self._denied_subnets
        if must_confirm and not policy_confirmed(initial, session.network_policy, self._denied_subnets):
            raise SandboxInfraError("Vercel did not confirm the sandbox network policy.")
        watched = usage is not None and bool(self.spec.allowed_hosts)
        if watched or self._count_network:
            # Before any command, which could change the routes. Also with no network, because one can open later.
            await self._measure(session)
        whole_ms = math.ceil(self.spec.lifetime_seconds * 1000)
        if usage is not None and first_ms < whole_ms:
            self._renewer = asyncio.ensure_future(self._renew(usage, session, first_ms, whole_ms))
        if watched:
            self._transfer_watch = asyncio.ensure_future(self._watch_transfer(session))

    async def _watch_transfer(self, session: Any) -> None:
        """Stop the box when its transfer reaches the reserve, as a normal budget stop.

        Args:
            session: The runtime session to stop.
        """
        while not self._unmeasured and self._measured_bytes() < SANDBOX_NETWORK_BYTES_CAP:
            await self._clock.sleep(TRANSFER_POLL)
            # Also with a closed network: a connection from before the close stays open.
            await self._measure(session)
        logger.warning("Sandbox %s stopped at its reserved transfer: %d bytes.", self.name, self._measured_bytes())
        self._budget_stop = (
            BudgetReached(UNMEASURED_STOP, TRAFFIC_UNMEASURED)
            if self._unmeasured
            else BudgetReached(TRANSFER_STOP, TRAFFIC_USED)
        )
        self._halted = True
        if self._renewer is not None:
            # A billing call that runs is shielded, so it ends by itself and the teardown waits for it.
            self._renewer.cancel()
            await asyncio.wait([self._renewer])
        await self._end_session(session, self._ends_by)

    async def halt(self) -> None:
        """End the session of a box that must not run on, and ask again until Vercel confirms or its lifetime ends."""
        self._halted = True
        if self._session is not None and self._stop_task is None:
            await self._end_session(self._session, self._ends_by)

    async def _end_session(self, session: Any, until: float) -> None:
        """Stop a session, with its network closed while the stop fails. Never raises an Exception.

        Args:
            session: The runtime session to stop.
            until: The clock time of the last try.
        """
        self._stop_unconfirmed = True
        delay = STOP_RETRY_DELAY
        while True:
            try:
                await asyncio.wait_for(session.stop(), min(STOP_TIMEOUT, max(1.0, until - self._clock.monotonic())))
                break
            except Exception as error:
                if _is_session_stopped(error) or _is_not_found(error):
                    break
                logger.warning("Sandbox %s did not stop, trying again: %s", self.name, type(error).__name__)
            policy = self.network_policy
            if policy is None or not policy.disabled:
                await self._close_halted_network(session)
            left = until - self._clock.monotonic()
            if left <= 0:
                logger.error("Sandbox %s gave no confirmed stop before the last try.", self.name)
                return
            await self._clock.sleep(min(delay, left))
            delay = min(delay * 2, STOP_RETRY_MAX)
        self._stop_unconfirmed = False

    async def _close_halted_network(self, session: Any) -> None:
        """Block all egress of a session that does not stop. Never raises an Exception.

        ``disable_network`` refuses a halted box, so this asks the session itself.

        Args:
            session: The runtime session.
        """
        closed = NetworkPolicy(disabled=True)
        try:
            async with asyncio.timeout(STOP_TIMEOUT), self._policy_lock:
                self._network_policy = None
                updated = await session.update_network_policy(self._sdk_policy(closed, update=True))
                if policy_confirmed(closed, updated.network_policy, self._denied_subnets):
                    self._network_policy = closed
                    return
            logger.warning("Sandbox %s did not confirm that its network is off.", self.name)
        except Exception as error:
            logger.warning("Sandbox %s keeps its network: %s", self.name, type(error).__name__)

    async def _end_session_tasks(self) -> None:
        """Cancel the renewer and the transfer watch, and wait until both ended."""
        for task in (self._renewer, self._transfer_watch):
            if task is not None:
                task.cancel()
                with contextlib.suppress(BaseException):
                    await task

    async def _renew(self, usage: Any, session: Any, funded_ms: int, ceiling_ms: int) -> None:
        """Fund and extend the session one slice at a time.

        Args:
            usage: The usage reservation.
            session: The runtime session to extend.
            funded_ms: The lifetime that is already funded and granted.
            ceiling_ms: The lifetime that the spec asks for.
        """
        started = self._clock.monotonic()
        while funded_ms < ceiling_ms:
            ends = started + funded_ms / 1000
            await self._clock.sleep(max(0.0, ends - RENEW_LEAD - self._clock.monotonic()))
            if self._halted:
                return
            target = min(funded_ms + SLICE_MS, ceiling_ms)
            deadline = time.monotonic() + max(0.0, ends - FUND_MARGIN - self._clock.monotonic())
            try:
                await self._billing(usage.extend, target, deadline=deadline)
            except (Exception, BudgetReached) as error:
                # Without funding the box keeps its funded limit and Vercel ends
                # it there; _funded_until stays put, so later work is refused.
                logger.warning("Sandbox %s slice was not funded: %s", self.name, type(error).__name__)
                if isinstance(error, BudgetReached):
                    self._budget_stop = error
                return
            if self._halted:
                return
            self._ends_by = started + target / 1000
            try:
                updated = await session.extend_execution_time_limit(timedelta(milliseconds=target - funded_ms))
                await self._billing(usage.confirm_extended, updated)
            except Exception as error:
                logger.warning("Sandbox %s extension was not confirmed: %s", self.name, type(error).__name__)
                self._halted = True
                await self._end_session(session, self._ends_by)
                return
            funded_ms = target
            self._funded_until = started + funded_ms / 1000

    async def _billing(self, call: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        """Run one reservation call in a thread that a cancel cannot cut short.

        The teardown awaits the same call before it settles, so a settle never
        races an extend that is still running.

        Args:
            call: The reservation method.
            *args: Its positional arguments.
            **kwargs: Its keyword arguments.

        Returns:
            The result of the call.
        """
        self._billing_call = asyncio.ensure_future(asyncio.to_thread(call, *args, **kwargs))
        return await asyncio.shield(self._billing_call)

    async def stop(self) -> None:
        """Stop the box once and settle its reservation. Safe to call again.

        Raises:
            UsagePendingError: The settle failed, so the reservation stays pending.
            BudgetError: Trusted usage violates the reserved bounds.
        """
        if self._stop_task is None:
            self._stop_task = asyncio.ensure_future(self._timed_teardown())
        await asyncio.shield(self._stop_task)
        # Like the legacy close, only one stop caller gets a settle failure,
        # so a second close returns quietly. A stop that timed out before this
        # line leaves the error for the close retry.
        settle_error, self._settle_error = self._settle_error, None
        if settle_error is not None:
            raise settle_error

    async def _timed_teardown(self) -> None:
        """Record the egress requests, then run the teardown inside the stop phase."""
        with self.timings.phase("stop"):
            await self._record_egress()
            await self._teardown(None)

    async def _teardown(self, error: BaseException | None) -> None:
        """Stop the session tasks and the box, settle the reservation and close the client.

        Args:
            error: The start failure, or ``None`` for a normal stop.
        """
        if self._starting is not None and not self._starting.done():
            # A stop during the start: end the start first, so no box or
            # reservation appears after this teardown has looked for it.
            self._starting.cancel()
            with contextlib.suppress(BaseException):
                await self._starting
        await self._end_session_tasks()
        if self._billing_call is not None:
            with contextlib.suppress(BaseException):
                await asyncio.shield(self._billing_call)
        if self._stop_unconfirmed:
            await self._end_session(self._session, min(self._ends_by, self._clock.monotonic() + TEARDOWN_STOP_WAIT))
        box = self._box
        if box is None and self._create_dispatched and self._client is not None:
            # The create may have reached Vercel before the error or cancel.
            try:
                box = await asyncio.wait_for(self._client.get_sandbox(name=self.name), STOP_TIMEOUT)
            except Exception as lookup_error:
                logger.warning("Sandbox %s lookup failed: %s", self.name, type(lookup_error).__name__)
        # The snapshot already stopped the session, so do not stop or destroy
        # the builder here. Other pods look the snapshot up by its source
        # sandbox name. The builder record of a persistent=False box stays,
        # stopped, after its snapshot. An orphaned snapshot's delete removes
        # the builder only after its hold settles, and keeps it so the
        # reconciler can still read its session.
        if box is not None and not (self._snapshotted or self._snapshot_orphaned):
            try:
                await asyncio.wait_for(box.stop(), STOP_TIMEOUT)
            except Exception as stop_error:
                logger.warning("Sandbox %s did not stop: %s", self.name, type(stop_error).__name__)
            await self._read_final_network_use()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(box.destroy(), STOP_TIMEOUT)
        else:
            await self._read_final_network_use()
        usage = self._usage
        if usage is not None:
            try:
                if box is not None:
                    await asyncio.to_thread(usage.settle)
                else:
                    await asyncio.to_thread(usage.fail, error or SandboxInfraError("The sandbox was never created."))
            except SessionNotStoppedError as billing_error:
                # The snapshot call stops the builder's session, but Vercel's
                # receipt can still show it running for a short time after the
                # stop. The snapshot delete settles the hold before it removes
                # the builder, and the reconciler can settle it later.
                if not (self._snapshotted and box is not None):
                    logger.warning("Sandbox %s usage stays pending: %s", self.name, type(billing_error).__name__)
                    if box is not None:
                        self._settle_error = billing_error
                else:
                    logger.info("Snapshot builder %s usage settles after its receipt is final.", self.name)
            except Exception as billing_error:
                logger.warning("Sandbox %s usage stays pending: %s", self.name, type(billing_error).__name__)
                if box is not None:
                    self._settle_error = _settle_failure(billing_error)
        if self._client is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._client.aclose(), STOP_TIMEOUT)

    def _require_session(self) -> Any:
        """Return the funded runtime session of the running box.

        Work goes to the session handle, never to the SDK ``Sandbox``: the
        sandbox resumes a stopped session on its own, and Skynet never funds
        or captures that new session.

        Returns:
            The SDK runtime session.

        Raises:
            SandboxInfraError: The box is not running, its session stopped, or
                its funded lifetime is over.
            BudgetReached: The budget refused the next slice and the funded
                lifetime is over, or the box used its reserved transfer.
        """
        if self._box is None or self._session is None or self._stop_task is not None or self._halted:
            if self._halted and self._budget_stop is not None and self._stop_task is None:
                raise BudgetReached(str(self._budget_stop), self._budget_stop.stop_cause)
            raise SandboxInfraError("The Vercel sandbox is not running.")
        if self._funded_until is not None and self._clock.monotonic() >= self._funded_until:
            if self._budget_stop is not None:
                raise BudgetReached(str(self._budget_stop), self._budget_stop.stop_cause)
            raise SandboxInfraError("The Vercel sandbox has no funded lifetime left.")
        return self._session

    def _session_stopped(self, error: BaseException) -> SandboxInfraError | BudgetReached:
        """Mark the box halted after its session ended under a call.

        Args:
            error: The SDK error that reported the stop.

        Returns:
            The error to raise: a budget stop when the budget refused the next
            slice, so Vercel ended the box at its funded limit (SKY-587), or
            when the box used its reserved transfer, else an infra error.
        """
        self._halted = True
        if self._budget_stop is not None:
            return BudgetReached(str(self._budget_stop), self._budget_stop.stop_cause)
        return SandboxInfraError(f"The Vercel sandbox session stopped: {type(error).__name__}")

    @contextlib.contextmanager
    def _stop_guard(self) -> Iterator[None]:
        """Turn a session-stopped SDK error under a file or policy call into an infra error.

        Yields:
            Control to the guarded session calls.

        Raises:
            SandboxInfraError: The session stopped.
        """
        try:
            yield
        except Exception as error:
            if _is_session_stopped(error):
                raise self._session_stopped(error) from error
            raise

    def _cwd(self, session: Any) -> str | None:
        """Return the default working directory of the box.

        Args:
            session: The SDK runtime session.

        Returns:
            The session directory, or the box directory when the session has none.
        """
        return session.cwd or self._box.cwd

    async def exec(
        self,
        command: str,
        *,
        cwd: str | None = None,
        env: Mapping[str, str] | None = None,
        timeout_sec: float | None = None,
        on_output: OutputSink | None = None,
        sudo: bool = False,
    ) -> ExecResult:
        """Run one shell command and wait for its exit code without polling its status.

        Args:
            command: The shell command.
            cwd: The working directory, or the box default.
            env: Extra environment variables for this command.
            timeout_sec: The time limit; ``None`` means no limit.
            on_output: Receives each new ``(stream, text)`` chunk while the
                command runs, and the rest after it ends. The chunks of one
                stream join to its full text.
            sudo: Run the command as root. Any other command runs under
                ``UNPRIVILEGED``, so nothing it starts can reach root or hold a capability.

        Returns:
            The exit code and the captured output.

        Raises:
            SandboxInfraError: The exit code could not be read, or the
                command outlived its kill deadline.
            asyncio.CancelledError: The caller cancelled the command. Its cause
                is a ``KillUnconfirmedError`` when the command can still run.
            Exception: The output sink failed; this error wins over the deadline.
        """
        session = self._require_session()
        if env:
            self._secret_exposed = True
        with self.timings.phase("run"):
            token = uuid.uuid4().hex
            # A non-root wrapper starts with the box PATH, which holds the
            # box-writable /app/.venv/bin. Absolute paths keep a planted `bash`
            # or `timeout` from replacing a trusted helper's command.
            inner = f"/bin/bash {' '.join(SHELL_FLAGS)} {shlex.quote(command)}"
            kill_after = None
            command_run = _Command(session, sudo, None)
            if timeout_sec is not None:
                group = f"{ROOT_OUTPUT_PREFIX}{token}/group" if sudo else f"{GROUP_PREFIX}{token}"
                command_run.group = group
                inner = (
                    f"/bin/bash {' '.join(SHELL_FLAGS)} {shlex.quote(GROUP_SCRIPT)} {group}"
                    f" /usr/bin/timeout --signal=KILL {math.ceil(timeout_sec)}s {inner}"
                )
                kill_after = min(timeout_sec + KILL_GRACE, KILL_AFTER_MAX)
            script, out_path, err_path, sentinel = _wrapper(inner, token, sudo=sudo)
            started = self._clock.monotonic()
            try:
                command_run.process = await self._create_process(
                    session, script, cwd=cwd, env=env, sudo=sudo, kill_after=kill_after
                )
            except asyncio.CancelledError as cancelled:
                # The box can start the command although nobody reads the answer.
                await self._stop_cancelled(command_run, cancelled)
            sink = on_output or current_output_sink()
            tails = (_OutputTail("stdout", out_path), _OutputTail("stderr", err_path))
            # A model mailbox answers frames only while the command runs, so
            # output that arrives after the exit would hang the guest (SKY-529).
            poller = (
                asyncio.ensure_future(self._stream_output(session, tails, sink, sudo=sudo))
                if sink is not None
                else None
            )
            try:
                try:
                    if kill_after is None:
                        code = await self._wait_unless_sink_fails(command_run, sentinel, poller)
                    else:
                        async with asyncio.timeout(kill_after + POLL_SLACK):
                            code = await self._wait_unless_sink_fails(command_run, sentinel, poller)
                    elapsed = self._clock.monotonic() - started
                except TimeoutError as error:
                    try:
                        await self._kill(command_run)
                    except asyncio.CancelledError as cancelled:
                        raise cancelled from KillUnconfirmedError("The kill of the sandbox command was cut off.")
                    # A sink error can start an abort that outlives the deadline;
                    # the sink error is the cause, so the caller must see it.
                    if poller is not None and poller.done() and not poller.cancelled() and poller.exception():
                        raise poller.exception() from error
                    raise SandboxInfraError("The sandbox command outlived its kill deadline.") from error
                except asyncio.CancelledError as cancelled:
                    await self._stop_cancelled(command_run, cancelled)
            finally:
                sink_error = await _stop_poller(poller)
            if sink_error is not None:
                raise sink_error
            # Decode like the streaming decoder, so ``tail.emitted`` counts the same text.
            stdout = await self._read_output(session, out_path)
            stderr = await self._read_output(session, err_path)
            if sink is not None:
                for tail, text in zip(tails, (stdout, stderr), strict=True):
                    if text[tail.emitted :]:
                        sink(tail.stream, text[tail.emitted :])
            # An OOM kill also gives 137, but before the limit. The host clock
            # starts before the box one, so a real timeout always passes this test.
            timed_out = timeout_sec is not None and code == TIMEOUT_CODE and elapsed >= math.ceil(timeout_sec)
            if timed_out:
                # The uutils ``timeout`` kills only its direct child (SKY-969).
                await self._kill_group(command_run)
            return ExecResult(exit_code=code, stdout=stdout, stderr=stderr, timed_out=timed_out)

    async def _create_process(
        self,
        session: Any,
        script: str,
        *,
        cwd: str | None,
        env: Mapping[str, str] | None,
        sudo: bool,
        kill_after: float | None,
    ) -> Any:
        """Start the wrapped command, resending only when the request never arrived.

        Args:
            session: The SDK runtime session.
            script: The wrapped shell script.
            cwd: The working directory.
            env: Extra environment variables.
            sudo: Run as root.
            kill_after: The server-side kill deadline, in seconds.

        Returns:
            The SDK process handle.

        Raises:
            SandboxInfraError: The session stopped.
        """
        env = self._with_proxy(env)
        for attempt in range(1, EXEC_ATTEMPTS + 1):
            try:
                return await session.create_process(
                    *_bash([script], sudo=sudo),
                    cwd=cwd,
                    env=dict(env) if env else None,
                    sudo=sudo,
                    kill_after=kill_after,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            except _CONNECT_ERRORS:
                if attempt == EXEC_ATTEMPTS:
                    raise
                if self._pacing is not None:
                    await self._pacing.reads.acquire()
            except Exception as error:
                if _is_session_stopped(error):
                    raise self._session_stopped(error) from error
                raise
        raise AssertionError("unreachable")

    async def _stream_output(self, session: Any, tails: Sequence[_OutputTail], sink: OutputSink, *, sudo: bool) -> None:
        """Send new command output to the sink until the caller cancels this task.

        Args:
            session: The SDK runtime session.
            tails: The read state of each output file.
            sink: Receives each new ``(stream, text)`` chunk.
            sudo: The command runs as root, so its output files are root's
                own and the reads run as root too. A box-user read could be
                traced by the version's code and forge a frame. A non-root
                command's files belong to the box user, so a root read there
                could follow a planted link into a root-only file.
        """
        failures = 0
        while True:
            await self._clock.sleep(OUTPUT_POLL)
            if self._pacing is not None:
                await self._pacing.reads.acquire()
            pairs = [value for tail in tails for value in (str(tail.offset + 1), tail.path)]
            try:
                # Not ``wait_for``: on 3.11 it swallows a cancel that lands as the
                # read ends, and then ``_stop_poller`` waits forever.
                async with asyncio.timeout(OUTPUT_POLL_TIMEOUT):
                    completed = await self._run_helper(
                        session,
                        *_bash([TAIL_SCRIPT, "tail", *pairs], sudo=sudo),
                        sudo=sudo,
                        kill_after=OUTPUT_POLL_TIMEOUT,
                    )
                if completed.returncode != 0:
                    raise RuntimeError(f"The tail script exited with {completed.returncode}: {completed.stderr}")
                chunks = [base64.b64decode(line) for line in completed.stdout.split("\n")[: len(tails)]]
            except Exception:
                failures += 1
                # A missed poll only delays output: the next poll or the final read sends it.
                # A poll that keeps failing starves a model mailbox, so it must be visible.
                level = logging.WARNING if failures == OUTPUT_POLL_WARN_AFTER else logging.DEBUG
                logger.log(level, "A sandbox output poll failed (%d in a row).", failures, exc_info=True)
                continue
            failures = 0
            for tail, chunk in zip(tails, chunks, strict=False):
                # A stale, shorter read gives no bytes, so the offset never moves back.
                tail.offset += len(chunk)
                text = tail.decoder.decode(chunk)
                if text:
                    tail.emitted += len(text)
                    sink(tail.stream, text)

    async def _wait_unless_sink_fails(
        self, command: _Command, sentinel: str, poller: asyncio.Future[None] | None
    ) -> int:
        """Wait for the command, but abort it as soon as the output sink fails.

        Args:
            command: The started command.
            sentinel: The path of the exit code file.
            poller: The output poller task, or ``None`` when no sink exists.

        Returns:
            The exit code.

        Raises:
            Exception: The sink error that ended the poller. A command whose
                output nobody reads would only burn paid sandbox time.
        """
        if poller is None:
            return await self._wait(command, sentinel)
        waiter = asyncio.ensure_future(self._wait(command, sentinel))
        try:
            await asyncio.wait({waiter, poller}, return_when=asyncio.FIRST_COMPLETED)
        except BaseException:
            waiter.cancel()
            raise
        if waiter.done():
            return waiter.result()
        waiter.cancel()
        await asyncio.wait({waiter})
        await asyncio.shield(asyncio.ensure_future(self._abort(command)))
        raise poller.exception()

    async def _wait(self, command: _Command, sentinel: str) -> int:
        """Wait on the long poll; fall back to the sentinel file after many cuts.

        Args:
            command: The started command.
            sentinel: The path of the exit code file.

        Returns:
            The exit code.

        Raises:
            SandboxInfraError: The session stopped, or every wait failed and
                the sentinel has no code.
            BudgetReached: The session stopped because the budget refused the
                next slice.
        """
        errors = 0
        last_error: Exception | None = None
        while True:
            try:
                return await command.process.wait()
            except Exception as error:
                if _is_session_stopped(error):
                    raise self._session_stopped(error) from error
                if not _is_retryable_wait_error(error):
                    raise
                errors += 1
                last_error = error
            # Read the sentinel outside the except block: a budget stop on this
            # read must not carry the wait error as its context, or the broker
            # sees a transport error and requeues the run (SKY-587).
            if errors >= WAIT_ERROR_LIMIT:
                code = await self._read_exit(command.session, sentinel)
                if code is None:
                    # The command may still run and use the funded lifetime.
                    await self._kill(command)
                    raise SandboxInfraError("The sandbox command exit code could not be read.") from last_error
                return code
            if self._pacing is not None:
                await self._pacing.reads.acquire()
            await self._clock.sleep(min(errors * WAIT_BACKOFF, WAIT_BACKOFF_MAX))

    async def _read_exit(self, session: Any, sentinel: str) -> int | None:
        """Read the exit code that the wrapper wrote.

        Args:
            session: The SDK runtime session.
            sentinel: The path of the exit code file.

        Returns:
            The code, or ``None`` when the file is missing or unreadable.
        """
        try:
            text = await self._read_optional(session, sentinel, most=EXIT_CODE_BYTES)
        except Exception:
            return None
        try:
            return int(text.strip()) if text else None
        except ValueError:
            return None

    async def _stop_cancelled(self, command: _Command, cancelled: asyncio.CancelledError) -> NoReturn:
        """Abort a cancelled command, then raise its cancel.

        Args:
            command: The command.
            cancelled: The cancel.

        Raises:
            asyncio.CancelledError: Always; its cause is a
                ``KillUnconfirmedError`` when nothing proved the command's end.
        """
        if not await asyncio.shield(asyncio.ensure_future(self._abort(command))):
            raise cancelled from KillUnconfirmedError("The box did not confirm the end of the cancelled command.")
        raise cancelled

    async def _abort(self, command: _Command) -> bool:
        """Stop a cancelled command: kill its group, and terminate, wait for, then kill its wrapper.

        Args:
            command: The command.

        Returns:
            Whether the box confirmed the end of the command's process group.
        """
        # The caller shields this abort, so every call needs its own limit;
        # otherwise a stalled HTTP call keeps the box alive past the cancel.
        _, gone = await asyncio.gather(self._stop_wrapper(command.process), self._kill_group(command))
        return gone

    async def _stop_wrapper(self, process: Any) -> None:
        """Terminate the wrapper, wait a short grace, then kill it.

        Args:
            process: The SDK process handle, or ``None`` when the start never answered.
        """
        if process is None:
            return
        with contextlib.suppress(Exception):
            await asyncio.wait_for(process.terminate(), CANCEL_GRACE)
        try:
            await asyncio.wait_for(process.wait(), CANCEL_GRACE)
        except Exception:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(process.kill(), CANCEL_GRACE)

    async def _kill(self, command: _Command) -> None:
        """Kill a command's wrapper and process group at once.

        Args:
            command: The command.
        """
        await asyncio.gather(
            asyncio.wait_for(command.process.kill(), CANCEL_GRACE), self._kill_group(command), return_exceptions=True
        )

    async def _kill_group(self, command: _Command) -> bool:
        """Kill a command's process group in the box.

        Args:
            command: The command.

        Returns:
            Whether the box confirmed that no process of the group runs.
        """
        if command.group is None:
            return False
        try:
            async with asyncio.timeout(CANCEL_GRACE):
                killed = await self._run_helper(
                    command.session,
                    *_bash([KILL_GROUP_SCRIPT, command.group], sudo=command.sudo),
                    sudo=command.sudo,
                    kill_after=CANCEL_GRACE,
                )
        except Exception as error:
            # A stopped box runs nothing.
            if _is_session_stopped(error):
                return True
            logger.warning("Sandbox command group kill failed: %s", type(error).__name__)
            return False
        if killed.returncode != 0:
            logger.warning("Sandbox command group kill exited with %s.", killed.returncode)
        return killed.returncode == 0

    async def _run_helper(self, session: Any, *command: Any, **options: Any) -> Any:
        """Run one short command of the provider itself, and take a limited log from a limited box.

        Args:
            session: The SDK runtime session.
            command: The program and its arguments.
            options: Other SDK arguments.

        Returns:
            The completed process with its ``returncode``, ``stdout`` and ``stderr``.

        Raises:
            SandboxRejectedError: The box answered with more than such a command can print.
        """
        if self._read_limit is None:
            return await session.run_process(*command, capture_output=True, **options)
        out, err = _LimitedOutput(HELPER_OUTPUT_CHARS), _LimitedOutput(HELPER_OUTPUT_CHARS)
        done = await session.run_process(*command, stdout=out, stderr=err, **options)
        if out.cut or err.cut:
            raise SandboxRejectedError("A helper command in the sandbox gave too much output.")
        return SimpleNamespace(returncode=done.returncode, stdout=out.text(), stderr=err.text())

    async def _read_start(self, session: Any, path: str, most: int) -> tuple[bytes, bool] | None:
        """Read the start of a file as a stream and leave the rest in the box.

        Args:
            session: The SDK runtime session.
            path: The sandbox path.
            most: The most bytes to take.

        Returns:
            The bytes and whether the file has more, or ``None`` when the file does not exist.

        Raises:
            SandboxInfraError: The session stopped, or the file gave no end in time.
        """
        with self._stop_guard():
            try:
                async with (
                    asyncio.timeout(LIMITED_READ_TIMEOUT),
                    session.fs.open(path, "rb", cwd=self._cwd(session)) as reader,
                ):
                    # One more byte tells a cut file from a full one.
                    data = await reader.read(most + 1)
            except SandboxPathNotFoundError:  # ty: ignore[invalid-exception-caught]
                return None
            except TimeoutError as error:
                raise SandboxInfraError("A file read from the sandbox did not end in time.") from error
        return data[:most], len(data) > most

    async def _read_output(self, session: Any, path: str) -> str:
        """Read one output file of a command, and mark an output that the limit cut.

        Args:
            session: The SDK runtime session.
            path: The sandbox path.

        Returns:
            The text, empty when the file does not exist.
        """
        if self._read_limit is None:
            return await self._read_optional(session, path, errors="replace") or ""
        data, cut = await self._read_start(session, path, self._read_limit) or (b"", False)
        return data.decode(errors="replace") + (CUT_NOTE if cut else "")

    async def _read_optional(
        self, session: Any, path: str, *, errors: str = "strict", most: int | None = None
    ) -> str | None:
        """Read one text file when it exists.

        Args:
            session: The SDK runtime session.
            path: The sandbox path.
            errors: The UTF-8 decoding error policy.
            most: A smaller limit than the box's, for a box that has one.

        Returns:
            The content, or ``None`` when the file does not exist.

        Raises:
            SandboxInfraError: The session stopped.
            SandboxRejectedError: The file is larger than the limit of this box.
        """
        if self._read_limit is not None:
            limit = min(most or self._read_limit, self._read_limit)
            read = await self._read_start(session, path, limit)
            if read is None:
                return None
            if read[1]:
                raise SandboxRejectedError(f"The sandbox file is larger than {limit} bytes.")
            return read[0].decode(errors=errors)
        cwd = self._cwd(session)
        # The SDK runs ``fs.exists`` as a bare ``sh`` box command, found by a PATH
        # the version can control; ``read_text`` is an HTTP read with no box command.
        with self._stop_guard():
            try:
                return await session.fs.read_text(path, cwd=cwd, errors=errors)
            except SandboxPathNotFoundError:
                return None

    async def upload_files(self, files: Mapping[str, str]) -> None:
        """Write text files into the box.

        Args:
            files: Maps each sandbox path to its text content.

        Raises:
            SandboxInfraError: The session stopped.
            SandboxRejectedError: The box user could not write a file, or a
                copy did not end by its deadline, for example at a planted FIFO.
            TimeoutError: The SDK did not answer an upload command in time, or
                a direct write did not end in ``WRITE_BATCH_TIMEOUT``.
        """
        session = self._require_session()
        cwd = self._cwd(session)
        with self._stop_guard():
            direct = {}
            copies = {}
            for path, text in files.items():
                normal = posixpath.normpath(path)
                if normal.startswith(DIRECT_WRITE_PREFIXES):
                    direct[normal] = text
                else:
                    copies[path] = text
            if direct:
                async with asyncio.timeout(WRITE_BATCH_TIMEOUT):
                    await self._write_batch(session, cwd, direct)
            if copies:
                await self._upload_as_box_user(session, cwd, copies)

    async def _write_batch(self, session: Any, cwd: str, files: Mapping[str, str]) -> None:
        """Write files with the file API in one request.

        Args:
            session: The SDK runtime session.
            cwd: The working directory.
            files: Maps each sandbox path to its text content.
        """
        async with session.fs.batch(cwd=cwd) as batch:
            for path, text in files.items():
                batch.write_text(path, text)

    async def _upload_as_box_user(self, session: Any, cwd: str, files: Mapping[str, str]) -> None:
        """Write files through a root-made stage folder, then copy each one to its path as the box user.

        No ``fs.mkdir``: it gives the folder to uid 1000, an image user with
        another uid cannot write there (SKY-901). The copy makes missing
        folders as the box user.

        Args:
            session: The SDK runtime session.
            cwd: The working directory.
            files: Maps each sandbox path to its text content.
        """
        stage = f"{ROOT_UPLOAD_PREFIX}{uuid.uuid4().hex}"
        # Root empties the stage and keeps it: the kept root folder holds the
        # name, so a write that ends late cannot land in a folder that the box
        # user made there (SKY-902).
        remove = [root_empty_command(stage)]
        try:
            # Inside the try: the cleanup must empty a stage that the box made,
            # also when the mkdir answer timed out.
            await self._run_upload_step(session, cwd, [f"/bin/mkdir -m 0755 -- {stage}"], sudo=True)
            await self._write_batch(
                session, cwd, {f"{stage}/{index}": text for index, text in enumerate(files.values())}
            )
            await self._run_upload_step(session, cwd, [UPLOAD_SCRIPT, "upload", stage, *files], sudo=False)
        except BaseException:
            try:
                # One attempt's limit, not three: a cancelled upload must not keep
                # a box that does not answer busy for minutes.
                async with asyncio.timeout(UPLOAD_KILL_AFTER + POLL_SLACK):
                    await self._run_upload_step(session, cwd, remove, sudo=True)
            except Exception:
                # The upload already failed, and its own error matters more.
                logger.warning("Sandbox %s could not empty the upload stage %s.", self.name, stage, exc_info=True)
            raise
        # The box user can read a left stage, which can hold a model key, so a
        # failed cleanup fails the upload before any later command runs.
        await self._run_upload_step(session, cwd, remove, sudo=True)

    async def _run_upload_step(self, session: Any, cwd: str, args: Sequence[str], *, sudo: bool) -> None:
        """Run one upload command in the box, and send it again when it never reached the box.

        Args:
            session: The SDK runtime session.
            cwd: The working directory.
            args: The script, then its ``$0`` and parameters.
            sudo: The command runs as root.

        Raises:
            SandboxRejectedError: The box user's copy failed or the box killed
                it at its deadline, for example because the box user could not
                write a path. The same upload fails the same way in a fresh
                box, so the bridge does not retry it in one.
            SandboxInfraError: A root step failed: a box problem, which a
                fresh box can fix.
            TimeoutError: The SDK did not answer in time.
        """
        for attempt in range(1, EXEC_ATTEMPTS + 1):
            if self._pacing is not None:
                await self._pacing.reads.acquire()
            try:
                async with asyncio.timeout(UPLOAD_KILL_AFTER + POLL_SLACK):
                    done = await self._run_helper(
                        session, *_bash(args, sudo=sudo), cwd=cwd, sudo=sudo, kill_after=UPLOAD_KILL_AFTER
                    )
            except _CONNECT_ERRORS:
                if attempt == EXEC_ATTEMPTS:
                    raise
                continue
            if done.returncode != 0:
                error = SandboxInfraError if sudo else SandboxRejectedError
                # 127: the image lacks one of the fixed tool paths the upload runs.
                missing = (
                    [
                        "The image must have /usr/bin/timeout, /usr/bin/setpriv, /bin/bash, /bin/cat, /bin/rm and /bin/mkdir."
                    ]
                    if done.returncode == 127
                    else []
                )
                detail = " ".join([done.stderr.strip(), *missing]).strip()
                raise error(f"A sandbox upload step exited with {done.returncode}: {detail}")
            return

    async def download_file(self, path: str) -> str | None:
        """Read one text file from the box.

        Args:
            path: The sandbox path.

        Returns:
            The content, or ``None`` when the file does not exist.
        """
        return await self._read_optional(self._require_session(), path)

    async def _apply_network_policy(self, policy: NetworkPolicy) -> None:
        """Send a policy to the session and read it back.

        Args:
            policy: The checked policy.

        Raises:
            SandboxInfraError: The session stopped, or the readback does not
                prove the policy.
        """
        session = self._require_session()
        # A host can send the header back and the box can write it to its disk. That stays true after the
        # header is gone, and also when this call fails after the provider applied it.
        if policy.inject_headers:
            self._headers_injected = True
        self._had_network = self._had_network or not policy.disabled
        with self._stop_guard():
            updated = await session.update_network_policy(self._sdk_policy(policy, update=True))
        if not policy_confirmed(policy, updated.network_policy, self._denied_subnets):
            raise SandboxInfraError("Vercel did not confirm the sandbox network policy.")

    async def snapshot(self, *, run_deadline: datetime, now: datetime | None = None) -> BuiltSnapshot:
        """Turn the set-up box into the run snapshot. The box stops here.

        Call it after setup and before any secret enters the box. A failed
        snapshot is not retried: the call may have reached Vercel.

        Args:
            run_deadline: The latest time the run can end.
            now: The current time, or ``None`` for the wall clock.

        Returns:
            The snapshot that trial boxes start from.

        Raises:
            SnapshotRefusedError: The box has or had env values, or injected headers without
                ``headers_in_snapshot``.
            SandboxInfraError: The box is not running or the snapshot did not finish.
        """
        refuse_secrets(dataclasses.replace(self.spec, inject_headers={}) if self._headers_in_snapshot else self.spec)
        if self._secret_exposed:
            raise SnapshotRefusedError("A box that ran a command with env values cannot become a snapshot.")
        if self._headers_injected and not self._headers_in_snapshot:
            raise SnapshotRefusedError("A box that had injected headers cannot become a snapshot.")
        session = self._require_session()
        now = now or datetime.now(run_deadline.tzinfo)
        expiration = snapshot_expiration(run_deadline, now)
        # D5: a snapshot never holds a running service; each box from the
        # snapshot starts its own services. The stop runs before the hold, so
        # a cancel here leaves no reserved hold without its pending call.
        await stop_services(self, self._services_up)
        await self._record_egress()
        reservation = None
        if self._budget is not None:
            # The expiry slides from the last use, so the hold covers a last use
            # at the deadline plus the expiry, not only the expiry.
            retention = snapshot_hold_retention(run_deadline, now)
            request = {"session_id": session.id, "retention_ms": math.ceil(retention.total_seconds() * 1000)}
            reservation = await asyncio.to_thread(
                self._snapshot_usage_factory,
                self._budget,
                request,
                operation_key=f"{self.spec.operation_key}:snapshot",
            )
        self._halted = True
        # The snapshot stops the session, so a renewer would fund time nobody uses.
        await self._end_session_tasks()
        try:
            with self.timings.phase("snapshot"), self._stop_guard():
                async with asyncio.timeout(SNAPSHOT_TIMEOUT):
                    created = await session.snapshot(expiration=expiration)
            if created.status != "created":
                raise SandboxInfraError(f"The Vercel snapshot ended as {created.status}.")
            if reservation is not None:
                try:
                    await asyncio.to_thread(reservation.bind, created.id)
                except BaseException:
                    # No pod owns an unbound snapshot, so delete it now. The
                    # delete settles both holds and removes the builder only
                    # after the builder hold settles; teardown never removes it.
                    self._snapshot_orphaned = True
                    orphan = BuiltSnapshot(created.id, self.name, created.expires_at, reservation, self._usage)
                    with contextlib.suppress(Exception):
                        await self.delete_snapshot(orphan, client=self._client)
                    raise
            self._snapshotted = True
        except BaseException as error:
            if reservation is not None:
                with contextlib.suppress(Exception):
                    await asyncio.to_thread(reservation.pending)
            if isinstance(error, TimeoutError):
                raise SandboxInfraError("The Vercel snapshot did not finish in time.") from error
            raise
        return BuiltSnapshot(
            snapshot_id=created.id,
            builder_name=self.name,
            expires_at_ms=created.expires_at,
            reservation=reservation,
            builder_usage=self._usage,
            size_bytes=created.size_bytes,
        )

    @classmethod
    async def find_snapshot(cls, builder_name: str) -> BuiltSnapshot | None:
        """Find a live snapshot that another pod built from a builder box.

        Args:
            builder_name: The stable name of the builder box.

        Returns:
            The newest live snapshot, or ``None``. Its hold belongs to the pod
            that built it.
        """
        client = cls._make_client(None)
        try:
            now_ms = int(time.time() * 1000)
            async for found in client.query_snapshots(name=builder_name, sort_order="desc"):
                if found.status == "created" and (found.expires_at is None or found.expires_at > now_ms):
                    return BuiltSnapshot(
                        snapshot_id=found.id, builder_name=builder_name, expires_at_ms=found.expires_at
                    )
            return None
        finally:
            await _close_client(client)

    @staticmethod
    async def _settle_builder(built: BuiltSnapshot) -> bool:
        """Read the builder session by its id until its receipt is final, then settle its hold.

        Args:
            built: The snapshot whose builder hold to settle.

        Returns:
            True when the builder box may be destroyed.
        """
        usage = built.builder_usage
        if usage is None:
            return True
        try:
            operation_id = usage.operation.id
            reader = VercelSessionUsageClient(settings.vercel_token.get_secret_value(), str(settings.vercel_team_id))
            reconciler = VercelUsageReconciler(usage.runtime.service, reader)
            async with asyncio.timeout(BUILDER_RECEIPT_WAIT):
                while True:
                    try:
                        operation = await asyncio.to_thread(reconciler.reconcile, operation_id, usage.runtime.username)
                        break
                    except SessionNotStoppedError:
                        await asyncio.sleep(BUILDER_RECEIPT_POLL)
        except SessionNotFoundError:
            # Vercel has no record of the session, so no later read can settle it.
            logger.info("Snapshot builder %s has no session to read.", built.builder_name)
            return True
        except Exception as error:
            # A kept builder costs nothing once stopped, and the reconciler can
            # still read its receipt. A destroyed builder loses that receipt
            # forever, so keep it on every doubt.
            logger.warning(
                "Snapshot builder %s is kept: its usage did not settle (%s).",
                built.builder_name,
                type(error).__name__,
            )
            return False
        if operation.state != "settled":
            logger.warning("Snapshot builder %s is kept: its usage is %s.", built.builder_name, operation.state)
            return False
        usage.runtime.unpin(operation_id)
        return True

    @classmethod
    async def end_snapshot(cls, snapshot_id: str, *, client: Any | None = None) -> dict[str, Any]:
        """Delete a snapshot, and leave its hold and its builder box alone.

        Args:
            snapshot_id: The Vercel snapshot id.
            client: The SDK client, or ``None`` for one from the settings.

        Returns:
            The provider state after the delete, with ``deleted_at`` (epoch ms) for its price, unless an earlier
            delete's own time is known.

        Raises:
            Exception: The provider delete failed.
        """
        owned = client is None
        client = client or cls._make_client(None)
        try:
            handle = await asyncio.wait_for(client.get_snapshot(snapshot_id=snapshot_id), STOP_TIMEOUT)
            was_deleted = handle.status == "deleted"
            if not was_deleted:
                await asyncio.wait_for(handle.delete(), STOP_TIMEOUT)
            state = {
                name: getattr(handle, name, None)
                for name in ("id", "status", "size_bytes", "created_at", "updated_at", "expires_at")
            }
            # Vercel moves ``updated_at`` to the delete time, but the docs do
            # not promise it, so our own time is sent too. When an earlier
            # delete reached Vercel, this call can come days later, so a moved
            # ``updated_at`` is the end. The expiry caps the stored time.
            if not was_deleted or (state["updated_at"] or 0) <= (state["created_at"] or 0):
                state["deleted_at"] = int(time.time() * 1000)
            return state
        finally:
            if owned:
                await _close_client(client)

    @classmethod
    async def delete_snapshot(cls, built: BuiltSnapshot, *, client: Any | None = None) -> None:
        """Delete a run snapshot, settle its storage, then remove the builder box.

        The builder box goes only after its session hold settles: once the
        box is destroyed, Vercel no longer answers for its session receipt.

        Args:
            built: The snapshot to delete.
            client: The SDK client, or ``None`` for one from the settings.

        Raises:
            Exception: The provider delete failed; the hold stays pending.
        """
        owned = client is None
        client = client or cls._make_client(None)
        try:
            try:
                state = await cls.end_snapshot(built.snapshot_id, client=client)
            except BaseException:
                if built.reservation is not None:
                    with contextlib.suppress(Exception):
                        await asyncio.to_thread(built.reservation.pending)
                raise
            if built.reservation is not None:
                await asyncio.to_thread(built.reservation.settle, state)
            if not await cls._settle_builder(built):
                return
            try:
                box = await asyncio.wait_for(client.get_sandbox(name=built.builder_name), STOP_TIMEOUT)
                await asyncio.wait_for(box.destroy(), STOP_TIMEOUT)
            except Exception as error:
                # The snapshot is already deleted and settled, and a
                # persistent=False builder may have no record after the snapshot.
                if _is_not_found(error):
                    logger.info("Snapshot builder %s has no record to remove.", built.builder_name)
                else:
                    logger.warning("Snapshot builder %s was not removed: %s", built.builder_name, type(error).__name__)
        finally:
            if owned:
                await _close_client(client)

    @classmethod
    async def stop_job_sandboxes(cls, job_id: str) -> int:
        """Stop every live Vercel sandbox that carries the job tag.

        Args:
            job_id: The value of the ``JOB_TAG`` tag.

        Returns:
            The number of sandboxes that the sweep stopped.
        """
        client = cls._make_client(None)
        stopped = 0
        try:
            query = SandboxQueryByCreatedAt(tag=TagFilter(key=JOB_TAG, value=job_id))
            async for box in client.query_sandboxes(query=query):
                if str(box.status) not in _LIVE_STATUSES:
                    continue
                try:
                    await asyncio.wait_for(box.stop(), STOP_TIMEOUT)
                    stopped += 1
                except Exception as error:
                    logger.warning("Job sandbox %s did not stop: %s", box.name, type(error).__name__)
        finally:
            try:
                await asyncio.wait_for(client.aclose(), STOP_TIMEOUT)
            except Exception as error:
                logger.warning("Job sandbox client for %s did not close: %s", job_id, type(error).__name__)
        return stopped
