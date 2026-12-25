"""Run artifact background jobs in a sandbox: a script or a small agent loop (SKY-1053).

A job is a row in ``artifact_jobs``. A worker thread claims a queued row, opens
one box on the artifact's budget, runs the job and ends the row. The box
reaches only the Skynet API (and package registries when the job asks for
network), and it gets a scoped token that opens the bridge's Data, Storage and
Model blocks of its own artifact only. The token stops working when the row
ends.

A script prints ``SKYNET_PROGRESS {"text": ..., "done": ..., "total": ...}``
lines to report progress; every other line goes into the job's output. An
agent job runs its model loop here in the worker, on the same budget, and
uses the box through its tools.

A monitor thread writes a heartbeat about every five seconds with the cost so
far. The cost is the job's own usage records, which its budget runtime keeps on
the row, so other work on the same budget never counts. When the row is
stopped or deleted, the monitor closes the box, which ends the command that
runs in it. A worker that dies writes no heartbeat; the sweeper thread of a
live worker fails its job with ``worker_lost``, stops its box and never runs it
again. A worker that shuts down ends its own jobs and closes their boxes.
"""

from __future__ import annotations

import itertools
import json
import logging
import math
import re
import threading
import time
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx
from sqlalchemy import Engine

from ..api.errors import DomainError
from ..api.routers.artifact_jobs import model_route
from ..billing.artifact_budget import ModelRoute
from ..billing.budgets import AccountFundsError, BudgetInsufficientError, BudgetService, OperationSnapshot
from ..billing.model_dispatch import OpenRouterDispatcher
from ..billing.model_gateway import ModelGateway
from ..billing.operation_pricing import OperationQuote, UnpricedOperationError
from ..billing.protected_execution import bind_protected_sandbox
from ..billing.runtime import BudgetRuntime, ProviderFailedError, UsagePendingError
from ..billing.signals import BudgetReached
from ..billing.vercel_usage import PACKAGE_REGISTRY_HOSTS
from ..config import HOSTED_TARGET_URLS, Settings
from ..exceptions import ServiceError
from ..sandbox.sweep import stop_job_sandboxes
from ..service_gateway.optimization.blackbox.remote_sandbox import RemoteSandboxRuntime
from ..service_gateway.optimization.blackbox.sandbox_contract import SandboxSession, SandboxSpec
from ..storage.artifacts import JOB_TOKEN_PREFIX, ArtifactJobRecord, ArtifactJobStore, ArtifactStore

logger = logging.getLogger(__name__)

PROGRESS_PREFIX = "SKYNET_PROGRESS "
HEARTBEAT_SECONDS = 5.0
# The box outlives the job's own limit by this much, so the limit ends the
# command and not the box under it.
BOX_SLACK_SECONDS = 120
AGENT_MAX_STEPS = 50
AGENT_MAX_TOKENS = 4000
AGENT_COMMAND_SECONDS = 600.0
TOOL_RESULT_CHARS = 8000
PROBLEM_CHARS = 500
SUMMARY_TAIL_CHARS = 1000
# A progress bar redraws with "\r" and no "\n"; past this size the open line is written as output.
OPEN_LINE_CHARS = 4096
MODEL_TIMEOUT_SECONDS = 300.0
# The bridge's wait for budget headroom. The runtime's default of ten minutes would keep
# a stopped job waiting, because the wait does not see the stop.
BUDGET_WAIT_SECONDS = 10.0
# A refused reservation is the cap: the box's lifetime or the next model call
# does not fit in the rest of the artifact's budget.
CAP_ERRORS: tuple[type[BaseException], ...] = (BudgetReached, BudgetInsufficientError)
# The jobs that run in this process, so a worker shutdown can end them and close their boxes.
_RUNNING: dict[str, Monitor] = {}
_RUNNING_LOCK = threading.Lock()
# Counts the agents' problem reports in this process; each log line carries the count (SKY-1168).
_PROBLEM_REPORTS = itertools.count(1)

AGENT_SYSTEM = (
    "You run as a background job of a Skynet artifact, in a Linux sandbox. "
    "Use the tools to do the task. Call ``report_progress`` after each step that takes time. "
    "The sandbox has SKYNET_API_URL, SKYNET_JOB_TOKEN and SKYNET_ARTIFACT_ID set: send the token "
    "as a Bearer header to the artifact bridge routes to read or write the artifact's data and storage, "
    "or to call a model. When the task is done, call ``finish`` with a short summary. "
    "The last message of each turn gives your step number, the step limit and the seconds left: "
    "call ``finish`` before either runs out. When a missing tool, a path, a limit or the task's "
    "instructions keep you from the task, call ``report_problem`` once and go on."
)

TOOL_LINE_CHARS = 200
# The argument that names each tool call in the job's output. ``write_file`` shows only its path:
# the content can be long and can hold anything the model wrote.
_TOOL_LINE_ARGS = {"run_command": "command", "read_file": "path", "write_file": "path", "report_progress": "text"}
# The job's own token reaches the model through the sandbox, so a command can carry it; the
# output is shown in the pane and read by the chat agent.
_SECRET = re.compile(rf"{re.escape(JOB_TOKEN_PREFIX)}\S+|(?i:bearer)\s+\S+")

_TOOL_SCHEMAS: dict[str, dict[str, Any]] = {
    "run_command": {
        "description": (
            "Run a bash command in the sandbox and return its exit code and output. The command stops after "
            f"{AGENT_COMMAND_SECONDS:,.0f} seconds, or sooner when the job's time runs out. Only the last "
            f"{TOOL_RESULT_CHARS:,} characters of the output come back."
        ),
        "parameters": {
            "type": "object",
            "properties": {"command": {"type": "string"}},
            "required": ["command"],
        },
    },
    "read_file": {
        "description": (
            "Read a text file in the sandbox, by a path relative to the work folder. Only the first "
            f"{TOOL_RESULT_CHARS:,} characters come back."
        ),
        "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
    },
    "write_file": {
        "description": "Write a text file in the sandbox, by a path relative to the work folder.",
        "parameters": {
            "type": "object",
            "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
            "required": ["path", "content"],
        },
    },
    "report_progress": {
        "description": "Show one progress line on the job's chat card, with optional counts.",
        "parameters": {
            "type": "object",
            "properties": {
                "text": {"type": "string"},
                "done": {"type": "integer"},
                "total": {"type": "integer"},
            },
            "required": ["text"],
        },
    },
    "report_problem": {
        "description": (
            "Record a problem with this job's tools or setup in the job's log, such as a missing tool, "
            "a wrong path, a timeout that is too short or an unclear instruction. Use it once for each "
            f"problem, then go on with the task. The text is at most {PROBLEM_CHARS} characters; "
            "the rest is cut."
        ),
        "parameters": {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]},
    },
    "finish": {
        "description": "End the job with a short summary of the result.",
        "parameters": {"type": "object", "properties": {"summary": {"type": "string"}}, "required": ["summary"]},
    },
}


class ModelCallError(RuntimeError):
    """The provider answered an agent step with an error."""


@dataclass
class JobBox:
    """The open box of one job, with its cost so far and the agent's model call.

    Attributes:
        session: The sandbox.
        spent_cents: Returns the job's spend on the artifact's budget so far.
        close: Closes the box and settles its usage.
        chat: Sends one chat request and returns the assistant message; None
            for a script job.
        max_seconds: The longest run the box can hold. The broker can give a
            shorter box than the job asked for (the plan's sandbox limit).
    """

    session: SandboxSession
    spent_cents: Callable[[], int]
    close: Callable[[], None]
    chat: Callable[[dict[str, Any]], dict[str, Any]] | None = None
    max_seconds: float = math.inf


BoxOpener = Callable[[ArtifactJobRecord, str], JobBox]


def job_api_url(settings: Settings) -> str | None:
    """Return the public API origin that the box calls with its token.

    Only staging and production have a known public API of their own. The
    hosted API setting is not used: it defaults to production, so a preview,
    dev or local deployment would send its job token to the production API.

    Args:
        settings: The deployment settings.

    Returns:
        The staging or production API of this deployment, or None when the deployment has no known public API.
    """
    known = HOSTED_TARGET_URLS.get(settings.app_environment)
    return known[1] if known else None


def job_hosts(api_url: str, network: bool) -> tuple[str, ...]:
    """Return the hosts that a job's box may reach.

    The sandbox broker takes only named hosts, so "network on" means the
    package registries as well as the API, not the whole internet.

    Args:
        api_url: The API origin.
        network: Whether the job asked for network.

    Returns:
        The sorted host names.
    """
    hosts = {urlsplit(api_url).hostname or ""} - {""}
    if network:
        hosts |= set(PACKAGE_REGISTRY_HOSTS)
    return tuple(sorted(hosts))


def parse_progress(line: str) -> tuple[str, int | None, int | None] | None:
    """Read one ``SKYNET_PROGRESS`` line.

    Args:
        line: One output line, without its line end.

    Returns:
        The text and the optional done and total counts, or None when the
        line is not a valid progress line.
    """
    if not line.startswith(PROGRESS_PREFIX):
        return None
    try:
        value = json.loads(line[len(PROGRESS_PREFIX) :])
    except ValueError:
        return None
    if not isinstance(value, dict) or not isinstance(value.get("text"), str):
        return None
    counts = [value.get(key) for key in ("done", "total")]
    done, total = (item if isinstance(item, int) and not isinstance(item, bool) else None for item in counts)
    return value["text"], done, total


class OutputSink:
    """Split a command's streamed output into lines: progress lines update the card, the rest is output."""

    def __init__(self, jobs: ArtifactJobStore, job_id: str) -> None:
        """Bind the sink to one job.

        Args:
            jobs: The job store.
            job_id: The job.
        """
        self._jobs = jobs
        self._job_id = job_id
        self._partial = ""
        self._lock = threading.Lock()
        self.tail = ""

    def __call__(self, _stream: str, data: str) -> None:
        """Take one piece of output from stdout or stderr.

        Args:
            _stream: ``stdout`` or ``stderr``; both go to one output.
            data: The new text.
        """
        with self._lock:
            text = self._partial + data
            *lines, self._partial = text.split("\n")
            if len(self._partial) > OPEN_LINE_CHARS:
                lines.append(self._partial)
                self._partial = ""
            self._write(lines)

    def flush(self) -> None:
        """Write the last line that had no line end."""
        with self._lock:
            if self._partial:
                self._write([self._partial])
                self._partial = ""

    def _write(self, lines: list[str]) -> None:
        """Store the complete lines.

        Args:
            lines: Lines without their line ends.
        """
        plain: list[str] = []
        for line in lines:
            progress = parse_progress(line)
            if progress is None:
                plain.append(line)
            else:
                self._jobs.progress(self._job_id, *progress)
        if plain:
            text = "\n".join(plain) + "\n"
            self._jobs.append_output(self._job_id, text)
            self.tail = (self.tail + text)[-SUMMARY_TAIL_CHARS:]


class Monitor:
    """Write the job's heartbeat and close its box when the row is stopped or gone."""

    def __init__(self, jobs: ArtifactJobStore, job_id: str, interval: float) -> None:
        """Prepare the monitor thread.

        Args:
            jobs: The job store.
            job_id: The job.
            interval: Seconds between heartbeats.
        """
        self._jobs = jobs
        self._job_id = job_id
        self._box: JobBox | None = None
        self._lock = threading.Lock()
        self._interval = interval
        self._done = threading.Event()
        self.ended = threading.Event()
        self._thread = threading.Thread(target=self._loop, name=f"artifact-job-{job_id}", daemon=True)

    def start(self) -> None:
        """Start the heartbeat thread."""
        self._thread.start()

    def stop(self) -> None:
        """Stop the heartbeat thread and wait for it."""
        self._done.set()
        self._thread.join(timeout=self._interval + 5)

    def attach(self, box: JobBox) -> None:
        """Watch the job's box once it is open; close it at once when the row already ended.

        Args:
            box: The job's open box.
        """
        with self._lock:
            self._box = box
            ended = self.ended.is_set()
        if ended:
            with suppress(Exception):
                box.session.close()

    def end(self) -> None:
        """Mark the job ended and close its box; a box that opens later closes in ``attach``."""
        # The lock pairs with ``attach``: a box that opens after this check is closed there.
        with self._lock:
            self.ended.set()
            box = self._box
        if box is not None:
            with suppress(Exception):
                box.session.close()

    def _loop(self) -> None:
        """Beat until the job ends; close the box when the row is no longer running."""
        while not self._done.wait(self._interval):
            cost = None
            box = self._box
            if box is not None:
                # The cost read locks budget rows; its failure must not skip the stop check.
                try:
                    cost = box.spent_cents()
                except Exception:  # isolation boundary: the beat still runs without a cost
                    logger.warning("Artifact job %s cost read failed", self._job_id, exc_info=True)
            try:
                status = self._jobs.heartbeat(self._job_id, cost)
            except Exception:  # isolation boundary: one failed beat must not end the job; the sweep is the backstop
                logger.warning("Artifact job %s heartbeat failed", self._job_id, exc_info=True)
                continue
            if status != "running":
                self.end()
                return


def _run_script(jobs: ArtifactJobStore, record: ArtifactJobRecord, box: JobBox) -> tuple[str, str | None, str]:
    """Write the job's files and run its command.

    Args:
        jobs: The job store.
        record: The job.
        box: The job's box.

    Returns:
        The end status, the reason and the summary.
    """
    files = record.request.get("files") or {}
    if files:
        box.session.write_files(files)
    sink = OutputSink(jobs, record.id)
    seconds = min(float(record.max_seconds), box.max_seconds)
    result = box.session.run(str(record.request["command"]), timeout_seconds=seconds, on_output=sink)
    sink.flush()
    if result.timed_out:
        return "failed", "time_limit", sink.tail
    if result.exit_code != 0:
        return "failed", "exit_code", f"Exit code {result.exit_code}.\n{sink.tail}"
    return "completed", None, sink.tail


def tool_line(name: str, args: Mapping[str, Any]) -> str:
    """Build the output line of one agent tool call: the tool name and a short argument summary.

    Args:
        name: The tool name.
        args: The tool arguments.

    Returns:
        One line, with job tokens and bearer values masked, at most ``TOOL_LINE_CHARS`` long.
    """
    key = _TOOL_LINE_ARGS.get(name)
    detail = " ".join(str(args.get(key) or "").split()) if key else ""
    line = f"> {name[:60]}" + (f" {detail}" if detail else "")
    line = _SECRET.sub("[hidden]", line)
    if len(line) > TOOL_LINE_CHARS:
        line = line[: TOOL_LINE_CHARS - 1] + "…"
    return line + "\n"


def _tool_call(
    jobs: ArtifactJobStore,
    record: ArtifactJobRecord,
    box: JobBox,
    name: str,
    args: Mapping[str, Any],
    seconds_left: float,
) -> str:
    """Run one agent tool call.

    Args:
        jobs: The job store.
        record: The job.
        box: The job's box.
        name: The tool name.
        args: The tool arguments.
        seconds_left: The time left before the job's limit.

    Returns:
        The tool result for the model.
    """
    allowed = set(record.request.get("tools") or ()) | {"report_progress", "report_problem"}
    if name not in allowed:
        return f"The tool {name} is not available."
    if name == "report_problem":
        # The text is data from the model: one masked line in the owner's job output only.
        # The operator log gets the job and the count, never the text.
        text = _SECRET.sub("[hidden]", " ".join(str(args.get("text") or "").split()))[:PROBLEM_CHARS]
        if not text:
            return "The problem text is empty."
        jobs.append_output(record.id, f"> report_problem {text}\n")
        logger.warning("Artifact job %s problem report (%d in this worker)", record.id, next(_PROBLEM_REPORTS))
        return "The problem is recorded. Go on with the task."
    if name == "report_progress":
        done, total = (
            args.get(key) if isinstance(args.get(key), int) and not isinstance(args.get(key), bool) else None
            for key in ("done", "total")
        )
        jobs.progress(record.id, str(args.get("text") or ""), done, total)
        return "ok"
    try:
        if name == "read_file":
            text = box.session.read_file(str(args.get("path") or ""))
            return "The file does not exist." if text is None else text[:TOOL_RESULT_CHARS]
        if name == "write_file":
            box.session.write_files({str(args.get("path") or ""): str(args.get("content") or "")})
            return "ok"
        sink = OutputSink(jobs, record.id)
        result = box.session.run(
            str(args.get("command") or ""),
            timeout_seconds=max(1.0, min(AGENT_COMMAND_SECONDS, seconds_left)),
            on_output=sink,
        )
        sink.flush()
    except (ServiceError, UnicodeEncodeError) as error:
        # The broker refuses a bad call, such as an absolute path or one with ``..``.
        # The sandbox client cannot send half a character (UnicodeEncodeError).
        # The model can correct it; budget and transport errors are not ServiceError
        # and still end the job.
        return f"The tool failed: {error}"
    output = (result.stdout + result.stderr)[-TOOL_RESULT_CHARS:]
    return f"exit {result.exit_code}{' (timed out)' if result.timed_out else ''}\n{output}"


def _run_agent(
    jobs: ArtifactJobStore,
    record: ArtifactJobRecord,
    box: JobBox,
    monitor: Monitor,
    clock: Callable[[], float],
) -> tuple[str, str | None, str | None]:
    """Run the agent's model loop until it finishes, stops or meets a limit.

    Args:
        jobs: The job store.
        record: The job.
        box: The job's box and model call.
        monitor: Tells when the row was stopped.
        clock: Monotonic seconds.

    Returns:
        The end status, the reason and the summary.
    """
    assert box.chat is not None
    request = record.request
    names = [*(request.get("tools") or ()), "report_progress", "report_problem", "finish"]
    tools = [{"type": "function", "function": {"name": name, **_TOOL_SCHEMAS[name]}} for name in names]
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": AGENT_SYSTEM},
        {"role": "user", "content": str(request["prompt"])},
    ]
    deadline = clock() + min(float(record.max_seconds), box.max_seconds)
    for step in range(1, AGENT_MAX_STEPS + 1):
        if monitor.ended.is_set():
            return "stopped", "stopped_by_user", None
        if clock() >= deadline:
            return "failed", "time_limit", None
        messages.extend({"role": "user", "content": text} for text in jobs.take_messages(record.id))
        # The history does not keep the status line, so it does not grow by one line per step.
        status = f"Step {step} of {AGENT_MAX_STEPS}. About {int(deadline - clock())} seconds left."
        sent = list(messages)
        if sent[-1].get("role") == "tool":
            # Some providers reject a user message directly after a tool result.
            sent[-1] = {**sent[-1], "content": f"{sent[-1].get('content') or ''}\n\n{status}"}
        else:
            sent.append({"role": "user", "content": status})
        reply = box.chat(
            {
                "model": request["model"],
                "messages": sent,
                "tools": tools,
                "max_tokens": AGENT_MAX_TOKENS,
            }
        )
        messages.append(reply)
        content = reply.get("content") if isinstance(reply.get("content"), str) else ""
        if content:
            jobs.append_output(record.id, content + "\n")
        calls = reply.get("tool_calls") or []
        if not calls:
            return "completed", None, content
        for call in calls:
            function = call.get("function") or {}
            name = str(function.get("name") or "")
            raw = function.get("arguments")
            # Some providers send the arguments already parsed, not as a JSON string, and some send
            # no arguments or ``null`` for a call with no arguments. Every other non-object is an error.
            try:
                args = raw if raw is None or isinstance(raw, dict) else json.loads(raw)
            except (TypeError, ValueError):
                args = False
            if args is None:
                args = {}
            if not isinstance(args, dict):
                # A reply cut at the output limit can cut the arguments; the model can send the call again.
                # Some providers reject a request whose history has invalid JSON arguments.
                function["arguments"] = "{}"
                jobs.append_output(record.id, tool_line(name, {}).rstrip("\n") + " (invalid arguments)\n")
                result = "The tool arguments are not a valid JSON object. Send the call again with valid arguments."
                messages.append({"role": "tool", "tool_call_id": call.get("id"), "content": result})
                continue
            if name != "report_problem":
                # ``report_problem`` writes its own line, with more of its text than a tool line holds.
                jobs.append_output(record.id, tool_line(name, args))
            if name == "finish":
                return "completed", None, str(args.get("summary") or content)
            result = _tool_call(jobs, record, box, name, args, deadline - clock())
            messages.append({"role": "tool", "tool_call_id": call.get("id"), "content": result})
    return "failed", "step_limit", None


def run_claimed_job(
    jobs: ArtifactJobStore,
    record: ArtifactJobRecord,
    token: str,
    open_box: BoxOpener,
    *,
    heartbeat_seconds: float = HEARTBEAT_SECONDS,
    clock: Callable[[], float] = time.monotonic,
) -> ArtifactJobRecord | None:
    """Run one claimed job to its end and write the end state with its chat notice.

    Args:
        jobs: The job store.
        record: The claimed, running job.
        token: The job's scoped token.
        open_box: Opens the job's box on the artifact's budget.
        heartbeat_seconds: Seconds between heartbeats.
        clock: Monotonic seconds, for the agent's time limit.

    Returns:
        The ended job, or None when its artifact was deleted.
    """
    status, reason, summary = "failed", "internal_error", None
    box: JobBox | None = None
    monitor: Monitor | None = None
    try:
        # The heartbeat starts before the box opens, so a slow open does not look like a lost job.
        monitor = Monitor(jobs, record.id, heartbeat_seconds)
        with _RUNNING_LOCK:
            _RUNNING[record.id] = monitor
        monitor.start()
        # A stop right after the claim must not open, and bill, a box; ``finish`` keeps the stop.
        if jobs.heartbeat(record.id) == "running":
            box = open_box(record, token)
            monitor.attach(box)
            if record.kind == "script":
                status, reason, summary = _run_script(jobs, record, box)
            else:
                status, reason, summary = _run_agent(jobs, record, box, monitor, clock)
    except AccountFundsError:
        # A subclass of the cap error: the wallet is empty, not the artifact's cap.
        status, reason = "stopped", "no_funds"
    except CAP_ERRORS as error:
        # A higher cap does not prevent a stop that has its own cause, such as the box's network traffic.
        status, reason = "stopped", getattr(error, "stop_cause", None) or "cap_reached"
    except DomainError as error:
        # The reason is the last part of the code, such as ``budget_needed``.
        status, reason = "failed", error.code.rsplit(".", 1)[-1]
    except ModelCallError as error:
        # The summary names the cause, such as a reply cut at the output limit.
        status, reason, summary = "failed", "model_failed", str(error)
    except ProviderFailedError:
        status, reason = "failed", "model_failed"
    except UsagePendingError as error:
        # Other work, such as another job's box, holds the cap's headroom past the wait.
        logger.warning("Artifact job %s found no budget headroom: %s", record.id, error)
        status, reason = "failed", "unavailable"
    except (UnpricedOperationError, ServiceError) as error:
        # The deployment has no protected sandbox or no price, or the broker refused a step.
        logger.warning("Artifact job %s could not run: %s", record.id, error)
        status, reason = "failed", "unavailable"
    except Exception:  # isolation boundary: a broken job must end its row, not the worker thread
        if monitor is None or not monitor.ended.is_set():
            logger.exception("Artifact job %s failed", record.id)
    finally:
        if monitor is not None:
            monitor.stop()
    cost = None
    if box is not None:
        try:
            box.close()
        except UsagePendingError:
            pass
        except Exception:  # a failed stop must still end the row; the sweep would wait minutes
            logger.exception("Artifact job %s box failed to close", record.id)
        with suppress(Exception):
            cost = box.spent_cents()
    try:
        # A stop, a delete or a shutdown already ended the row; ``finish`` keeps that state.
        return jobs.finish(record.id, status, reason=reason, summary=summary, cost_cents=cost)  # type: ignore[arg-type]
    finally:
        with _RUNNING_LOCK:
            _RUNNING.pop(record.id, None)


class JobRuntime(BudgetRuntime):
    """A budget runtime that keeps each usage record it reserves on the job.

    The artifact's budget pays for other work too, such as a second job, so
    the job's cost is the sum of its own records and not the budget's spend.
    """

    def __init__(self, service: BudgetService, *, jobs: ArtifactJobStore, job_id: str, **kwargs: Any) -> None:
        """Bind the runtime to the job.

        Args:
            service: The budget ledger.
            jobs: The job store that keeps the job's usage records.
            job_id: The job.
            **kwargs: The arguments of :class:`BudgetRuntime`.
        """
        super().__init__(service, **kwargs)
        self._jobs = jobs
        self._job_id = job_id

    def reserve(self, quote: OperationQuote, **kwargs: Any) -> OperationSnapshot:
        """Reserve one operation and keep its record on the job.

        Args:
            quote: The operation's bound.
            **kwargs: The arguments of :meth:`BudgetRuntime.reserve`.

        Returns:
            The reserved operation.
        """
        operation = super().reserve(quote, **kwargs)
        try:
            self._jobs.record_operation(self._job_id, operation.id)
        except Exception:  # isolation boundary: a missed record only lowers the shown cost; the work is paid
            logger.warning("Artifact job %s could not keep usage record %s", self._job_id, operation.id, exc_info=True)
        return operation


def open_job_box(engine: Engine, settings: Settings, record: ArtifactJobRecord, token: str) -> JobBox:
    """Open a job's box, and its model call, on the artifact's budget.

    The box opens through the protected broker, which reserves its lifetime
    on the budget before the box starts and settles the usage when it closes.

    Args:
        engine: The database.
        settings: The deployment settings.
        record: The claimed job.
        token: The job's scoped token, which goes into the box's environment.

    Returns:
        The open box.

    Raises:
        DomainError: When the artifact has no budget, or the agent's model has no route.
        BudgetInsufficientError: When the box's lifetime does not fit in the cap.
        ServiceError: When this deployment has no known public API for the box to call.
    """
    api_url = job_api_url(settings)
    if api_url is None:
        raise ServiceError(f"Artifact jobs need a known public API; environment {settings.app_environment!r} has none.")
    artifact = ArtifactStore(engine).get(record.username, record.artifact_id)
    if artifact.budget_id is None:
        raise DomainError("artifacts.bridge.budget_needed", status=409)
    budget_id = artifact.budget_id
    jobs = ArtifactJobStore(engine)
    slug, route = (
        model_route(engine, record.username, str(record.request["model"])) if record.kind == "agent" else ("", None)
    )
    runtime = JobRuntime(
        BudgetService(engine=engine),
        jobs=jobs,
        job_id=record.id,
        username=record.username,
        budget_id=budget_id,
        generation=0,
        phase="setup",
        wait_timeout=BUDGET_WAIT_SECONDS,
    )
    gateway = ModelGateway(runtime)
    client = httpx.Client(timeout=MODEL_TIMEOUT_SECONDS, trust_env=False)

    def spent_cents() -> int:
        """Return the job's own spend so far, rounded up to a cent."""
        return jobs.cost(record.id)

    def close() -> None:
        """Close the box and the model transport, and settle their usage."""
        try:
            gateway.close()
        finally:
            client.close()

    try:
        hosts = job_hosts(api_url, record.network)
        lifetime = record.max_seconds + BOX_SLACK_SECONDS
        bind_protected_sandbox(gateway, settings, owner_id=f"artifact-job:{record.id}", lifetime_seconds=lifetime)
        gateway.allow_guest_hosts(hosts)
        descriptor = gateway.protect_payload({}, managed_key="", allow_batch=False)["_budget_gateway_descriptor"]
        box_lifetime = min(lifetime, float(descriptor["lifetime_seconds"]))
        session = RemoteSandboxRuntime(descriptor["url"], descriptor["control_token"]).open(
            SandboxSpec(
                lifetime_seconds=box_lifetime,
                env={
                    "SKYNET_API_URL": api_url,
                    "SKYNET_JOB_TOKEN": token,
                    "SKYNET_ARTIFACT_ID": record.artifact_id,
                },
                allowed_hosts=hosts,
                operation_key=f"artifact-job:{record.id}",
            )
        )
        chat = None if route is None else _job_chat(runtime, route, slug, client, record.id)
    except BaseException:
        close()
        raise
    return JobBox(
        session=session,
        spent_cents=spent_cents,
        close=close,
        chat=chat,
        max_seconds=max(1.0, box_lifetime - BOX_SLACK_SECONDS),
    )


def _job_chat(
    runtime: BudgetRuntime, route: ModelRoute, slug: str, client: httpx.Client, job_id: str
) -> Callable[[dict[str, Any]], dict[str, Any]]:
    """Make the agent's model call through the protected dispatch.

    Args:
        runtime: The budget runtime of the job's box.
        route: The caller's key and charge policy for the model.
        slug: The exact model slug, without the ``openrouter/`` prefix.
        client: The model transport, which the box's close closes.
        job_id: The job, for the log line of each reply cut at the output limit.

    Returns:
        A call that sends one agent step and returns the assistant message.
    """
    dispatcher = OpenRouterDispatcher(
        runtime,
        api_key=route.api_key,
        model=slug,
        role="agent",
        policy=route.policy,
        client=client,
        data_policy=route.data_policy,
    )
    cut_replies = 0

    def chat(body: dict[str, Any]) -> dict[str, Any]:
        """Send one agent step through the protected dispatch.

        Args:
            body: The chat request.

        Returns:
            The assistant message.

        Raises:
            ModelCallError: When the provider answers with an error or no
                message, its filter stops the reply, or the reply reaches the
                output limit before a tool call.
        """
        result = dispatcher.dispatch("/chat/completions", body)
        if result.status >= 400:
            raise ModelCallError(f"The model answered {result.status}.")
        try:
            choice = json.loads(result.body)["choices"][0]
            message = choice["message"]
        except (ValueError, KeyError, IndexError, TypeError) as error:
            raise ModelCallError("The model answer has no message.") from error
        if not isinstance(message, dict):
            raise ModelCallError("The model answer has no message.")
        finish_reason = choice.get("finish_reason")
        if finish_reason == "length":
            # The count measures how often AGENT_MAX_TOKENS is too small (SKY-1168).
            nonlocal cut_replies
            cut_replies += 1
            logger.warning(
                "Artifact job %s model reply stopped at max_tokens=%d (%d this job)",
                job_id,
                AGENT_MAX_TOKENS,
                cut_replies,
            )
        if finish_reason == "content_filter":
            raise ModelCallError("The provider's content filter stopped the model reply.")
        # A cut reply with no tool call would end the job as completed with a partial answer.
        # A cut reply with tool calls goes on: a cut argument goes back to the model as an error.
        if finish_reason == "length" and not message.get("tool_calls"):
            raise ModelCallError(
                f"The model reply reached the output limit of {AGENT_MAX_TOKENS} tokens before a tool call."
            )
        return message

    return chat


def sweep_lost_artifact_jobs(engine: Engine, settings: Settings) -> list[str]:
    """End the jobs whose worker died, stop their boxes, and write settled job costs.

    Args:
        engine: The database.
        settings: The deployment settings, which name the sandbox provider.

    Returns:
        The ids of the lost jobs.
    """
    jobs = ArtifactJobStore(engine)
    if not jobs.has_sweep_work():
        return []
    lost = jobs.sweep_stale()
    for job_id in lost:
        logger.warning("Artifact job %s lost its worker", job_id)
        # The dead worker cannot close the box, and the box would bill until its lifetime ends.
        try:
            stop_job_sandboxes(f"artifact-job:{job_id}", local_mode=settings.local_mode, docker_bin=settings.docker_bin)
        except Exception:  # isolation boundary: one failed stop must not skip the other lost jobs
            logger.warning("Artifact job %s box failed to stop", job_id, exc_info=True)
    jobs.settle_costs()
    return lost


def stop_artifact_jobs(engine: Engine) -> list[str]:
    """Fail the jobs that run in this process and close their boxes, for a worker shutdown.

    The job threads are daemon threads, so the process can exit before they
    end; without this, each box would run, and bill, until its lifetime ends.

    Args:
        engine: The database.

    Returns:
        The ids of the ended jobs.
    """
    with _RUNNING_LOCK:
        running = dict(_RUNNING)
    jobs = ArtifactJobStore(engine)
    for job_id, monitor in running.items():
        try:
            jobs.finish(job_id, "failed", reason="worker_lost")
        except Exception:  # isolation boundary: the box still closes when the row write fails
            logger.warning("Artifact job %s could not end at shutdown", job_id, exc_info=True)
        monitor.end()
    return list(running)


def run_next_artifact_job(
    engine: Engine,
    settings: Settings,
    *,
    open_box: BoxOpener | None = None,
    heartbeat_seconds: float = HEARTBEAT_SECONDS,
    on_claim: Callable[[], None] = lambda: None,
) -> bool:
    """Claim and run one queued job.

    Args:
        engine: The database.
        settings: The deployment settings.
        open_box: Opens a job's box; the protected sandbox when None.
        heartbeat_seconds: Seconds between heartbeats.
        on_claim: Called after a claim, before the job runs, so an idle slot
            can look for the next job at once.

    Returns:
        Whether a job was claimed.
    """
    jobs = ArtifactJobStore(engine)
    claimed = jobs.claim()
    if claimed is None:
        return False
    on_claim()
    record, token = claimed
    opener = open_box or (lambda job, secret: open_job_box(engine, settings, job, secret))
    run_claimed_job(jobs, record, token, opener, heartbeat_seconds=heartbeat_seconds)
    return True
