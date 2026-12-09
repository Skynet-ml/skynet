"""Run the chat-agent eval: fixed setup-chat tasks on the real agent loop (SKY-1166).

Each task is one user message on one wizard screen. The real
``run_generalist_agent`` answers it on a coding CLI that the user is signed
in to, so no task makes a paid API call. The agent's API tools come from an
in-process MCP server over the real wizard, code-validation and model routes,
so no task needs a server, a Postgres database or an account. A task with a
folder also gets the desktop app's shell tools, which run in a copy of the
folder.

The script prints one JSON line per task and one summary line. See
``README.md`` in this folder for the command.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import AsyncGenerator
from contextlib import aclosing, asynccontextmanager
from pathlib import Path
from typing import Any, cast

from fastapi import FastAPI
from fastmcp import Client, FastMCP
from fastmcp.server.providers.openapi.routing import MCPType, RouteMap
from sqlalchemy import Engine, create_engine
from sqlalchemy.pool import StaticPool

from core.api.auth import AuthenticatedUser, get_authenticated_user
from core.api.mcp_mount import AGENT_TAG, _trim_tool_spec
from core.api.routers.code_validation import create_code_validation_router
from core.api.routers.models import create_models_router
from core.api.routers.wizard import create_wizard_router
from core.api.static_code_validation import StaticCodeError, inspect_metric
from core.config import settings
from core.local.cli_catalog import parse_subscription_model_id
from core.local.picked_folders import PICKED_FOLDERS_FILE
from core.models.common import ModelConfig
from core.service_gateway.agents import generalist
from core.service_gateway.agents.feedback import FeedbackTarget
from core.service_gateway.agents.folder_workspace import close_workspace
from core.service_gateway.agents.pi_react import ReactOnPi
from core.service_gateway.language_models import usage_by_model_from_history
from core.service_gateway.optimization.blackbox import runner as metric_runner
from core.storage.models import Base

TASKS_FILE = Path(__file__).with_name("tasks.json")
FOLDERS_DIR = "chat-agent-eval-folders"
DEFAULT_MODEL = "subscription/claude/anthropic/claude-opus-5.5"
TASK_TIMEOUT_SECONDS = 600
METRIC_TIMEOUT_SECONDS = 30
EVAL_USER = "chat-agent-eval"
# Runs in its own Python process. It loads the product's sandbox runner by path, so the eval finds the
# metric function and checks each answer by the same rules as a real run.
METRIC_RUNNER = """
import importlib.util, json, sys
job = json.load(sys.stdin)
spec = importlib.util.spec_from_file_location("app_runner", job["runner"])
runner = importlib.util.module_from_spec(spec)
sys.modules["app_runner"] = runner
spec.loader.exec_module(runner)
entry = runner.load_scorer_from_code(job["code"])
answers = []
for sample in job["samples"]:
    try:
        answers.append(runner.normalize_score(entry(job["repo_path"], sample["case"], sample["output"]))[0])
    except Exception as error:
        answers.append(type(error).__name__)
print("\\n" + json.dumps(answers))
"""
# One turn runs at a time, so one slot holds the turn's loop handlers and its tool state.
CAPTURED: dict[str, Any] = {"handlers": None, "turn": None}

_react_init = ReactOnPi.__init__
_turn_init = generalist._TurnAuthoringFlag.__init__


def _capture_handlers(self: ReactOnPi, *args: Any, **kwargs: Any) -> None:
    """Keep the turn's loop handlers, which count the model calls.

    Args:
        self: The new handlers.
        *args: Passed on.
        **kwargs: Passed on.
    """
    _react_init(self, *args, **kwargs)
    CAPTURED["handlers"] = self


def _capture_turn(self: Any) -> None:
    """Keep the turn's tool state, which holds every wizard write of the turn.

    Args:
        self: The new turn state.
    """
    _turn_init(self)
    CAPTURED["turn"] = self


def build_tool_server() -> FastMCP:
    """Build the MCP server that gives the agent its API tools.

    Returns:
        The server, with the product's wizard, code-validation and model
        tools. In local mode the model list holds the models of the coding
        CLIs that this machine is signed in to.
    """
    app = FastAPI()
    app.include_router(create_wizard_router())
    app.include_router(create_code_validation_router())
    app.include_router(create_models_router())
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(
        username=EVAL_USER, role="user", groups=()
    )
    return FastMCP.from_fastapi(
        app=app,
        name="chat-agent-eval",
        route_maps=[RouteMap(tags={AGENT_TAG}, mcp_type=MCPType.TOOL), RouteMap(mcp_type=MCPType.EXCLUDE)],
        mcp_component_fn=_trim_tool_spec,
        httpx_client_kwargs={"base_url": "http://127.0.0.1"},
    )


@asynccontextmanager
async def _in_process_session(mcp_url: str, *, auth_header: str | None = None) -> AsyncGenerator[Any, None]:
    """Stand in for the agent's HTTP MCP session with an in-process one.

    Args:
        mcp_url: Unused: no server listens.
        auth_header: Unused: the tool server has no sign-in.

    Yields:
        The MCP client session of a new tool server.
    """
    async with Client(build_tool_server()) as client:
        yield client.session


def install_patches() -> None:
    """Point the agent at the in-process tools and capture each turn's state."""
    generalist._mcp_session = _in_process_session
    ReactOnPi.__init__ = _capture_handlers  # type: ignore[method-assign]
    generalist._TurnAuthoringFlag.__init__ = _capture_turn  # type: ignore[method-assign]


def long_file_text(spec: dict[str, Any]) -> str:
    """Build a long file of filler lines that holds a few fact lines.

    Args:
        spec: ``lines`` (the line count), ``facts`` (1-based line number to
            the line's text) and ``filler`` (a template with ``{n}``).

    Returns:
        The file text.
    """
    lines = [str(spec["filler"]).format(n=number) for number in range(1, int(spec["lines"]) + 1)]
    for number, text in spec["facts"].items():
        lines[int(number) - 1] = str(text)
    return "\n".join(lines) + "\n"


def make_folder(task: dict[str, Any]) -> str | None:
    """Write the task's local folder and register it as a picked folder.

    Args:
        task: The task; ``folder`` holds ``files`` (path to text) and ``long_files`` (path to spec).

    Returns:
        The folder's absolute path, or ``None`` for a task with no folder.
    """
    spec = task.get("folder")
    if not spec:
        return None
    state_dir = Path(settings.local_state_dir)
    root = (state_dir / FOLDERS_DIR / str(task["id"])).resolve()
    texts = {
        **spec.get("files", {}),
        **{path: long_file_text(long) for path, long in spec.get("long_files", {}).items()},
    }
    for path, text in texts.items():
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    picked_file = state_dir / PICKED_FOLDERS_FILE
    picked = json.loads(picked_file.read_text(encoding="utf-8")) if picked_file.exists() else []
    if str(root) not in picked:
        picked_file.write_text(json.dumps([*picked, str(root)]), encoding="utf-8")
    return str(root)


def chat_database() -> Engine:
    """Make the empty database of one task's chat.

    Returns:
        An in-memory engine with the product's tables. One connection serves all threads, because
        each new connection to an in-memory database is a new database.
    """
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    return engine


def metric_scores(code: str, samples: list[dict[str, Any]]) -> list[Any]:
    """Run the agent's metric on sample cases in a separate Python process.

    Args:
        code: The metric source.
        samples: Each sample holds the ``case`` and the ``output`` to score.

    Returns:
        For each sample, the score of a valid metric answer, or the error
        name when the metric raises or its answer has an invalid form. Empty
        when the metric does not load or runs longer than the timeout.
    """
    with tempfile.TemporaryDirectory() as folder:
        try:
            done = subprocess.run(
                [sys.executable, "-I", "-c", METRIC_RUNNER],
                input=json.dumps(
                    {"code": code, "samples": samples, "repo_path": folder, "runner": metric_runner.__file__}
                ),
                capture_output=True,
                text=True,
                cwd=folder,
                timeout=METRIC_TIMEOUT_SECONDS,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return []
    try:
        answers = json.loads(done.stdout.strip().splitlines()[-1]) if done.returncode == 0 else []
    except (IndexError, ValueError):
        return []
    return answers if isinstance(answers, list) else []


def scores_match(answers: list[Any], samples: list[dict[str, Any]]) -> bool:
    """Compare the metric's answers with the scores that the task expects.

    Args:
        answers: The :func:`metric_scores` result.
        samples: The task's samples, each with its expected ``score``.

    Returns:
        True when every answer is the expected score.
    """
    if len(answers) != len(samples):
        return False
    return all(
        isinstance(answer, int | float) and not isinstance(answer, bool) and abs(answer - sample["score"]) <= 1e-6
        for answer, sample in zip(answers, samples, strict=True)
    )


def check_passes(check: dict[str, Any], state: dict[str, Any], start: dict[str, Any], reply: str) -> bool:
    """Judge one check of a task.

    Args:
        check: The check: ``type`` and its values.
        state: The wizard state after the turn's writes.
        start: The wizard state before the turn.
        reply: The agent's final reply.

    Returns:
        True when the check holds.
    """
    kind = check["type"]
    if kind == "field_equals":
        return str(state.get(check["field"]) or "").strip().lower() == str(check["value"]).lower()
    if kind == "field_contains":
        return str(check["value"]).lower() in str(state.get(check["field"]) or "").lower()
    if kind == "field_filled":
        return bool(str(state.get(check["field"]) or "").strip())
    if kind == "model_is":
        config = state.get(check["field"])
        return isinstance(config, dict) and config.get("name") == check["value"]
    if kind == "reply_contains":
        # A reply may group digits ("7,341").
        return str(check["value"]).lower() in reply.lower().replace(",", "")
    if kind == "metric_valid":
        code = str(state.get("metric_code") or "")
        if not code.strip() or code == str(start.get("metric_code") or ""):
            return False
        try:
            shape = inspect_metric(code)
        except StaticCodeError:
            return False
        # The metric contract is score(repo_path, case, output).
        if not (shape.accepts_varargs or len(shape.param_names) >= 3):
            return False
        samples = check["samples"]
        return scores_match(metric_scores(code, samples), samples)
    raise ValueError(f"Unknown check type: {kind}")


def token_counts(lms: list[Any]) -> dict[str, int]:
    """Sum the token usage that the turn's models reported.

    Args:
        lms: The turn's language models.

    Returns:
        Input and output token sums; 0 when a route reports no usage.
    """
    usage = usage_by_model_from_history(*lms) or {}
    return {
        "input_tokens": sum(pair[0] for pair in usage.values()),
        "output_tokens": sum(pair[1] for pair in usage.values()),
    }


async def run_turn(
    state: dict[str, Any], message: str, config: ModelConfig, lms: list[Any], chat: FeedbackTarget | None
) -> tuple[str, str, int]:
    """Run one agent turn and read its events.

    Args:
        state: The wizard state at the turn's start.
        message: The user's message.
        config: The model the agent runs on.
        lms: Receives the turn's language models.
        chat: The stored chat that the shell tools need, or ``None``.

    Returns:
        The final reply, the error text (empty for none) and the tool call count.
    """
    reply, error, tool_calls = "", "", 0
    events = generalist.run_generalist_agent(
        wizard_state=cast(generalist.WizardState, state),
        chat_history=[],
        user_message=message,
        # No user is there to approve a tool call.
        trust_mode="yolo",
        mcp_url="http://in-process.invalid/mcp",
        model_config=config,
        locale="en",
        usage_sink=lms,
        feedback_target=chat,
    )
    # A task timeout cancels this coroutine; the turn must stop with it.
    async with aclosing(events):
        async for event in events:
            name, data = event.get("event"), event.get("data") or {}
            # The reply check is the product's own step, not a call of the agent.
            if name == "tool_start" and data.get("tool") != generalist.TURN_CHECK_TOOL:
                tool_calls += 1
            elif name == "done":
                reply = str(data.get("assistant_message") or "")
            elif name == "error":
                error = str(data.get("error") or data)[:300]
    return reply, error, tool_calls


async def run_task(task: dict[str, Any], config: ModelConfig) -> dict[str, Any]:
    """Run one task and judge it.

    Args:
        task: The task from ``tasks.json``.
        config: The model the agent runs on.

    Returns:
        The task's result row.
    """
    folder = make_folder(task)
    state = dict(task["state"])
    if folder:
        state.update(repo_provider="local", repo_path=folder)
    CAPTURED.update(handlers=None, turn=None)
    # The desktop app gives the shell tools to a stored chat on a local folder. The chat id names the
    # folder copy. The empty database holds no saved secrets and no attached files.
    database = chat_database() if folder else None
    chat = FeedbackTarget(database, EVAL_USER, f"eval-{task['id']}-{uuid.uuid4().hex[:12]}", None) if database else None
    lms: list[Any] = []
    started = time.monotonic()
    reply, error = "", ""
    tool_calls = 0
    try:
        reply, error, tool_calls = await asyncio.wait_for(
            run_turn(state, task["message"], config, lms, chat), timeout=TASK_TIMEOUT_SECONDS
        )
    except TimeoutError:
        error = f"no reply in {TASK_TIMEOUT_SECONDS} seconds"
    finally:
        if chat and database:
            close_workspace(chat.conversation_id)
            database.dispose()
    handlers, turn = CAPTURED["handlers"], CAPTURED["turn"]
    final = {**state, **(turn.wizard_patch if turn else {})}
    model_calls = handlers._lm.usage_totals.calls if handlers else 0
    if error:
        end_reason = f"error: {error}"
    elif handlers and handlers._calls > handlers._react.max_iters:
        end_reason = "step_limit"
    elif handlers and handlers.outputs is None:
        end_reason = "text"
    else:
        end_reason = "submit"
    completed = not error and all(check_passes(check, final, state, reply) for check in task["checks"])
    return {
        "task": task["id"],
        "kind": task["kind"],
        "completed": completed,
        "model_calls": model_calls,
        "tool_calls": tool_calls,
        **token_counts(lms),
        "end_reason": end_reason,
        "seconds": round(time.monotonic() - started, 1),
    }


async def run_tasks(tasks: list[dict[str, Any]], config: ModelConfig) -> list[dict[str, Any]]:
    """Run the tasks one after the other and print one JSON line per task.

    Args:
        tasks: The tasks to run.
        config: The model that drives the agent.

    Returns:
        One result row per task.
    """
    install_patches()
    rows = []
    for task in tasks:
        row = await run_task(task, config)
        rows.append(row)
        print(json.dumps(row), flush=True)
    return rows


def main() -> int:
    """Run the chosen tasks and print the summary line.

    Returns:
        The process exit code: 0 when tasks ran, 1 when every task ended in an
        error, 2 for a setup problem.
    """
    parser = argparse.ArgumentParser(description=__doc__.split("\n", maxsplit=1)[0])
    parser.add_argument("--tasks", help="Comma-separated task ids; all tasks by default.")
    parser.add_argument("--model", default=DEFAULT_MODEL, help="A subscription/<cli>/<slug> model id.")
    args = parser.parse_args()
    subscription = parse_subscription_model_id(args.model)
    if subscription is None:
        print("The model must be a subscription/<cli>/<slug> id: the eval makes no paid call.", file=sys.stderr)
        return 2
    if not settings.local_mode or not settings.local_state_dir:
        print("Set APP_LOCAL_MODE=1 and APP_LOCAL_STATE_DIR to an eval folder. See README.md.", file=sys.stderr)
        return 2
    Path(settings.local_state_dir).mkdir(parents=True, exist_ok=True)
    tasks = json.loads(TASKS_FILE.read_text(encoding="utf-8"))
    if args.tasks:
        wanted = set(args.tasks.split(","))
        unknown = wanted - {task["id"] for task in tasks}
        if unknown:
            print(f"Unknown task ids: {', '.join(sorted(unknown))}", file=sys.stderr)
            return 2
        tasks = [task for task in tasks if task["id"] in wanted]
    cli, slug = subscription
    config = ModelConfig(name=slug, token_source="subscription", cli_provider=cli)
    rows = asyncio.run(run_tasks(tasks, config))
    summary = {
        "summary": True,
        "model": args.model,
        "tasks": len(rows),
        "completed": sum(row["completed"] for row in rows),
        "model_calls": sum(row["model_calls"] for row in rows),
        "step_limit": sum(row["end_reason"] == "step_limit" for row in rows),
        "errors": sum(row["end_reason"].startswith("error") for row in rows),
    }
    print(json.dumps(summary), flush=True)
    return 1 if rows and summary["errors"] == len(rows) else 0


if __name__ == "__main__":
    sys.exit(main())
