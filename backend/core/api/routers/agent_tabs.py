"""Agent tools that open chat tabs and start or launch an optimization (SKY-1149). [INTERNAL]

The generalist reaches the chat's side panel through three tools:
``open_tab``, ``start_optimization`` and ``launch_optimization``. None of
them acts in the browser itself. Each returns an action that the chat queues:
a tab to open, or the Setup tab's launch. The tool checks the action first, so
the chat never opens a tab the user cannot read or launches a draft that is
not complete.

``start_optimization`` writes the chat's setup draft, filled from a stored run
when ``clone_from`` names one, with the same mapping as the wizard's
``?clone=`` (``frontend/src/features/submit/lib/clone-payload.ts``).
``launch_optimization`` only reads the draft: the Setup tab's Run path does
the submit, so validation, billing and the run contract stay in one place.

Every route carries the ``agent`` tag, so the MCP mount projects it as a
tool. A refused call answers 200 with ``{"status": "error", "code": ...}``,
so the agent reads the reason as a result it can act on.
"""

from __future__ import annotations

import ast
import json
import time
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ...constants import PAYLOAD_OVERVIEW_NAME
from ...models.blackbox import BLACKBOX_ENGINE_SHINKA_EVOLVE, BlackboxProposer
from ...service_gateway.optimization.blackbox.repo_constraints import (
    CONSTRAINTS_FILE,
    ConstraintsError,
    parse_constraints,
)
from ...service_gateway.optimization.unified.metric_model import scan_metric_llm
from ...storage.artifacts import ArtifactNotFoundError, ArtifactStore, is_storable, owns_chat
from ...storage.models import SetupDraftModel
from ..auth import AuthenticatedUser, get_authenticated_user
from ..converters import parse_overview
from ..dataset_access import dataset_owner, resolve_effective_role
from ..errors import DomainError
from ..phone_setup import WIZARD_SCREEN_KEY, WIZARD_SESSION_KEY, check_phone_draft, phone_draft_values
from . import setup_draft
from ._helpers import load_job_for_user
from .optimizations_meta import _sanitize_payload

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]

TAB_KINDS = ("setup", "data", "tasks", "optimizations", "changes", "library", "artifact")
_REF_KINDS = ("data", "artifact")
_OPTIMIZER_CHOICES = ("auto", "gepa", "best_of_n", "autoresearch", "shinka_evolve")
# The clone drops these proposer knobs: no run reads them now (SKY-1034, SKY-1105).
_DROPPED_PROPOSER_KEYS = ("max_tool_calls", "max_no_eval_seconds", "max_candidates_per_iter")
_DEFAULT_METRIC_TIMEOUT_SECONDS = 60
# The setup draft write's refusals, by the code the agent reads.
_START_REFUSALS = {
    "agent.conversation.not_found": "chat_not_found",
    "user.storage.quota_exceeded": "storage_full",
    "wizard.setup_draft.too_large": "setup_too_large",
}


# The body of ``POST /agent/tabs/open``.
class OpenTabRequest(BaseModel):
    conversation_id: str = Field(min_length=1, max_length=36, description="The chat that opens the tab.")
    kind: str = Field(
        max_length=40, description="The tab: setup, data, tasks, optimizations, changes, library or artifact."
    )
    ref: str | None = Field(
        default=None,
        max_length=200,
        description="What the tab shows: a dataset id for data, an artifact id for artifact.",
    )
    preview: bool = Field(default=False, description="Open it as a preview tab that the next tab replaces.")


# The body of ``POST /agent/optimization/start``.
class StartOptimizationRequest(BaseModel):
    conversation_id: str = Field(min_length=1, max_length=36, description="The chat that owns the setup draft.")
    clone_from: str | None = Field(
        default=None, max_length=64, description="An optimization id whose settings fill the setup."
    )
    replace: bool = Field(
        default=False, description="Let clone_from replace the chat's setup in progress. Ask the user first."
    )


# The body of ``POST /agent/optimization/launch``.
class LaunchOptimizationRequest(BaseModel):
    conversation_id: str = Field(min_length=1, max_length=36, description="The chat whose setup draft launches.")


def _error(code: str, **extra: Any) -> dict[str, Any]:
    """Build a refused tool result.

    Args:
        code: Why the call was refused.
        **extra: More fields for the agent, such as the missing fields.

    Returns:
        ``{"status": "error", "code": code, **extra}``.
    """
    return {"status": "error", "code": code, **extra}


def _queued_tab(kind: str, ref: str | None = None, preview: bool = False) -> dict[str, Any]:
    """Build the tab action the chat queues.

    Args:
        kind: The tab kind.
        ref: What the tab shows, or ``None``.
        preview: Whether the tab opens as a preview.

    Returns:
        ``{"status": "queued", "tab": {"kind", "ref", "preview"}}``.
    """
    return {"status": "queued", "tab": {"kind": kind, "ref": ref, "preview": preview}}


def _record(value: Any) -> dict[str, Any] | None:
    """Return a value when it is a JSON object.

    Args:
        value: Any JSON value.

    Returns:
        The dict, or ``None`` for anything else.
    """
    return value if isinstance(value, dict) else None


def _text(value: Any) -> str | None:
    """Return a string that holds more than white space.

    Args:
        value: Any JSON value.

    Returns:
        The string as it is, or ``None``.
    """
    return value if isinstance(value, str) and value.strip() else None


def _model_config(value: Any) -> dict[str, Any] | None:
    """Read a stored model config, moving its economy choice out of ``extra``.

    Args:
        value: A stored ``ModelConfig`` dump.

    Returns:
        The config as the wizard keeps it, or ``None`` without a model name.
    """
    config = _record(value)
    if config is None or not _text(config.get("name")):
        return None
    extra = _record(config.get("extra"))
    if extra is None or "economy_mode" not in extra:
        return dict(config)
    rest = {key: item for key, item in extra.items() if key != "economy_mode"}
    mapped = {key: item for key, item in config.items() if key != "extra"}
    if rest:
        mapped["extra"] = rest
    if extra["economy_mode"] is True:
        mapped["economy_mode"] = True
    return mapped


def _model_configs(value: Any) -> list[dict[str, Any]]:
    """Read a stored list of model configs.

    Args:
        value: A stored list, or anything else.

    Returns:
        The configs with a model name, in order.
    """
    if not isinstance(value, list):
        return []
    return [config for config in map(_model_config, value) if config is not None]


def _declared_metric_models(code: str) -> set[str] | None:
    """Read the model names the metric code passes as ``model=``.

    Args:
        code: The metric code.

    Returns:
        The string names, or ``None`` when the code does not parse or a
        ``model=`` value is not a plain string, so the name cannot be read.
    """
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None
    names: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        for keyword in node.keywords:
            if keyword.arg != "model":
                continue
            if not isinstance(keyword.value, ast.Constant) or not isinstance(keyword.value.value, str):
                return None
            names.add(keyword.value.value)
    return names


def _retained_metric_model(
    metric: dict[str, Any] | None, code: str, run_models: list[dict[str, Any] | None], *, on_cli: bool
) -> Any:
    """Keep a stored metric model by the outcome of the wizard's ``retainedMetricModel``, in a simpler form.

    The model stays when the code cannot be read, or when its only ``model=``
    name is that model and no run model is the same. Otherwise the metric
    uses the reflection model or a run model, so the stored copy is dropped.
    On a CLI run the user can pick the model of a metric that names none, so
    that model stays too.

    Args:
        metric: The scorer's stored model.
        code: The metric code.
        run_models: The run's task, reflection and extra reflection models.
        on_cli: Whether the user's own CLI writes the run's versions.

    Returns:
        The metric model, or ``None``.
    """
    if metric is None:
        return None
    names = _declared_metric_models(code)
    if names is None:
        return metric
    if on_cli and (scan := scan_metric_llm(code)).uses_llm and not scan.names:
        return metric
    if names != {metric["name"]} or metric in run_models:
        return None
    return metric


def _engine_knobs(payload: dict[str, Any]) -> dict[str, Any]:
    """Read the engine knobs a stored run keeps at its top level.

    Args:
        payload: The stored submission payload.

    Returns:
        The optimizer fields ``budget``, ``proposer`` and ``shinka`` it stored.
    """
    knobs: dict[str, Any] = {}
    if (budget := _record(payload.get("budget"))) is not None:
        knobs["budget"] = budget
    if (proposer := _record(payload.get("proposer"))) is not None:
        # A run stored before SKY-1219 can hold proposer fields that a new request refuses.
        knobs["proposer"] = {
            key: item
            for key, item in proposer.items()
            if key in BlackboxProposer.model_fields and key not in _DROPPED_PROPOSER_KEYS
        }
    if (shinka := _record(payload.get("shinka"))) is not None:
        knobs["shinka"] = shinka
    return knobs


def _repo_draft(target: Any) -> dict[str, Any] | None:
    """Read a stored repository target as the wizard's repository draft.

    Args:
        target: The payload's ``target``.

    Returns:
        The draft, or ``None`` when the run had no repository.
    """
    target = _record(target)
    repo = _record(target.get("repo")) if target and target.get("kind") == "repo" else None
    repository = _text(repo.get("repository")) if repo else None
    if repo is None or target is None or repository is None:
        return None
    paths = [path for path in repo.get("editable_paths") or [] if _text(path)]
    return {
        "repository": repository,
        "branch": _text(repo.get("branch")) or "",
        "commit": _text(repo.get("commit")) or "",
        "editablePaths": paths or ["."],
        "setupCommand": _text(target.get("setup_command")) or "",
    }


def clone_slices(payload: dict[str, Any], job_name: str | None = None) -> dict[str, Any]:
    """Map a stored run to the wizard slices it fills, as ``cloneToSlices`` does.

    Args:
        payload: The stored, scrubbed submission payload.
        job_name: The run's display name; it wins over the payload's name.

    Returns:
        ``{"task", "inputs", "optimizer", "workspace", "meta"}`` with the
        fields to patch, plus ``"limit"`` when the run stored a limit.
    """
    task: dict[str, Any] = {
        "objective": _text(payload.get("objective")) or "",
        "background": _text(payload.get("background")) or "",
    }
    repo = _repo_draft(payload.get("target"))
    if repo is not None:
        task["repo"] = repo
    task_model = _model_config(payload.get("task_model_config") or payload.get("task_model_settings"))
    reflection = _model_config(payload.get("reflection_model_config") or payload.get("reflection_model_settings"))
    extras = _model_configs(
        payload.get("extra_reflection_model_configs") or payload.get("extra_reflection_model_settings")
    )
    scorer = _record(payload.get("scorer")) or {}
    code = scorer.get("metric_code")
    workspace: dict[str, Any] = {
        "metricModel": _retained_metric_model(
            _model_config(scorer.get("model")),
            code if isinstance(code, str) else "",
            [task_model, reflection, *extras],
            on_cli=bool((_record(payload.get("proposer")) or {}).get("subscription_cli")),
        )
    }
    picked = _record(payload.get("metric_model"))
    if picked is not None and (cli := _text(picked.get("cli"))):
        workspace["metricCli"] = {"cli": cli, "model": _text(picked.get("model"))}
    if isinstance(code, str):
        workspace["metricCode"] = code
    timeout = scorer.get("timeout_seconds")
    if isinstance(timeout, int | float) and not isinstance(timeout, bool):
        workspace["metricTimeoutSeconds"] = timeout
    target_repo = _record((_record(payload.get("target")) or {}).get("repo")) or {}
    files = _record(target_repo.get("draft_files")) if repo is not None else None
    files = {path: body for path, body in (files or {}).items() if isinstance(body, str)}
    if files:
        # Without them the clone would run on the bare commit, not the tree its source ran on.
        workspace["files"] = files
        if base := _text(target_repo.get("draft_base")):
            workspace["filesBase"] = base
    optimizer: dict[str, Any] = {
        "taskModel": task_model,
        "reflectionModel": reflection,
        "extraReflectionModels": extras,
        **_engine_knobs(payload),
    }
    strategy = _record(payload.get("strategy"))
    if strategy and strategy.get("mode") == "single" and strategy.get("engine") in _OPTIMIZER_CHOICES:
        optimizer["choice"] = strategy["engine"]
    limit = payload.get("max_cost_cents")
    if isinstance(limit, int | float) and not isinstance(limit, bool):
        optimizer["maxCostCents"] = limit
    if payload.get("economy_mode") is True:
        _run_economy_to_models(optimizer, workspace)
    meta: dict[str, Any] = {}
    if name := _text(job_name) or _text(payload.get("name")):
        meta["name"] = name
    if description := _text(payload.get("description")):
        meta["description"] = description
    if isinstance(payload.get("is_private"), bool):
        meta["isPrivate"] = payload["is_private"]
    slices: dict[str, Any] = {
        "task": task,
        "inputs": {"mode": "single"},
        "optimizer": optimizer,
        "workspace": workspace,
        "meta": meta,
    }
    if "max_cost_cents" in payload and (limit is None or "maxCostCents" in optimizer):
        slices["limit"] = limit
    return slices


def _run_economy_to_models(optimizer: dict[str, Any], workspace: dict[str, Any]) -> None:
    """Move an older run's one economy flag onto each managed model, in place.

    Args:
        optimizer: The optimizer slice patch.
        workspace: The workspace slice patch.
    """

    def economy(config: dict[str, Any] | None) -> dict[str, Any] | None:
        """Mark a managed model as economy.

        Args:
            config: A model config, or ``None``.

        Returns:
            The config with ``economy_mode`` set when its tokens are managed.
        """
        if config is None or (config.get("token_source") or "managed") != "managed":
            return config
        return {**config, "economy_mode": True}

    optimizer["taskModel"] = economy(optimizer["taskModel"])
    optimizer["reflectionModel"] = economy(optimizer["reflectionModel"])
    optimizer["extraReflectionModels"] = [economy(config) for config in optimizer["extraReflectionModels"]]
    workspace["metricModel"] = economy(workspace["metricModel"])


def initial_wizard_state() -> dict[str, Any]:
    """Build the empty setup, as the wizard's ``initialWizardV2State`` does.

    Returns:
        A new wizard state at the Task step.
    """
    return {
        "step": "task",
        "furthestStep": "task",
        "level": "expert",
        "task": {
            "objective": "",
            "background": "",
            "repo": {"repository": "", "branch": "", "commit": "", "editablePaths": ["."], "setupCommand": ""},
        },
        "inputs": {
            "mode": "single",
            "cases": [],
            "stagedDatasetId": None,
            "sourceDatasetId": None,
            "datasetLabel": None,
            "columns": [],
            "sampleRows": [],
            "rowCount": 0,
            "inputFields": [],
            "expectedField": None,
            "split": {"train": 0.7, "val": 0.15, "test": 0.15},
            "shuffle": True,
            "rationale": "",
        },
        "optimizer": {
            "choice": "auto",
            "taskModel": None,
            "reflectionModel": None,
            "followsDefaults": {"taskModel": True, "reflectionModel": True},
            "extraReflectionModels": [],
            "budget": {"max_scorer_runs": None, "max_iterations": None},
            "maxCostCents": None,
            "budgetUncapped": False,
            "proposer": {"max_candidates_per_iter": 3, "ralph": True},
            "shinka": None,
            "sandboxProvider": None,
        },
        "workspace": {
            "runCode": "",
            "metricCode": "",
            "metricModel": None,
            "files": {},
            "metricTimeoutSeconds": _DEFAULT_METRIC_TIMEOUT_SECONDS,
        },
        "meta": {"name": "", "description": "", "isPrivate": True, "tokenSource": "managed"},
    }


def _is_blank(state: dict[str, Any]) -> bool:
    """Tell whether a setup holds no user work.

    Older servers wrote the empty setup as not private, so that field does not count.

    Args:
        state: The draft's wizard state.

    Returns:
        Whether it is the empty setup.
    """
    empty = initial_wizard_state()
    return {**state, "meta": {**(state.get("meta") or {}), "isPrivate": empty["meta"]["isPrivate"]}} == empty


def cloned_wizard_state(payload: dict[str, Any], job_name: str | None = None) -> dict[str, Any]:
    """Build a new setup filled from a stored run, as the wizard's ``?clone=`` does.

    The model roles a clone writes stop following the account defaults, and
    a stored limit counts as the user's choice.

    Args:
        payload: The stored, scrubbed submission payload.
        job_name: The run's display name.

    Returns:
        A wizard state at the Task step.
    """
    state = initial_wizard_state()
    slices = clone_slices(payload, job_name)
    for slice_name in ("task", "inputs", "optimizer", "workspace", "meta"):
        state[slice_name] = {**state[slice_name], **slices[slice_name]}
    state["optimizer"]["followsDefaults"] = {"taskModel": False, "reflectionModel": False}
    if isinstance(slices.get("limit"), int | float):
        state["optimizer"]["budgetUncapped"] = False
        state["optimizer"]["budgetUncappedForced"] = False
    return state


def setup_draft_payload(username: str, state: dict[str, Any], previous: dict[str, Any] | None) -> dict[str, Any]:
    """Wrap a wizard state as the chat's setup draft.

    Args:
        username: The caller; the wizard reads only a setup of its own account.
        state: The wizard state.
        previous: The chat's draft before this write, whose chat it keeps.

    Returns:
        The draft in the ``SetupDraft`` shape.
    """
    session_value = json.dumps({"account": username.strip().lower(), "state": state}, separators=(",", ":"))
    return {
        "left_at": int(time.time() * 1000),
        "values": {WIZARD_SESSION_KEY: session_value, WIZARD_SCREEN_KEY: "task"},
        "chat": (previous or {}).get("chat"),
        "staged_dataset_id": None,
    }


def draft_wizard_state(draft: dict[str, Any] | None) -> dict[str, Any] | None:
    """Read the wizard state out of a setup draft.

    Args:
        draft: The chat's setup draft, or ``None``.

    Returns:
        The wizard state, or ``None`` when the draft holds none.
    """
    values = _record((draft or {}).get("values")) or {}
    raw = values.get(WIZARD_SESSION_KEY)
    if not isinstance(raw, str):
        return None
    try:
        session_value = _record(json.loads(raw))
    except ValueError:
        return None
    return _record(session_value.get("state")) if session_value is not None else None


def _names_metric_command(contract: str | None) -> bool:
    """Tell whether an ``ascent.toml`` text scores with a command, which needs no ``metric.py`` (SKY-770).

    Args:
        contract: The file text from the draft, if it has one.

    Returns:
        True when the text is valid and its ``[metric] entry`` is a command.
    """
    if contract is None:
        return False
    try:
        # A lone surrogate from JSON cannot encode as UTF-8; let the parser refuse it instead of a 500.
        constraints = parse_constraints(contract.encode("utf-8", "surrogatepass"))
    except ConstraintsError:
        return False
    return isinstance(constraints.metric.entry, tuple)


def missing_launch_fields(state: dict[str, Any], repo_contract: str | None = None) -> list[str]:
    """List what a setup still lacks before a launch, by the agent's field names.

    Mirrors the start slider's checks: an objective, a repository (or a local
    folder), a reflection model (not when the user's own CLI stands in for
    it, which ShinkaEvolve does not allow) and a metric, plus a dataset when the task
    needs data and runs on input and output pairs. A task that needs no data
    ignores its inputs. The name is optional there, so it is not listed. The
    draft holds only the ``ascent.toml`` it changes: a metric command in the
    repository's own file is seen only through ``repo_contract``.

    Args:
        state: The wizard state of the chat's draft.
        repo_contract: The repository's own ``ascent.toml`` text, when the
            caller read it. The draft's file replaces it.

    Returns:
        The missing fields; empty when the setup can launch.
    """
    task = _record(state.get("task")) or {}
    repo = _record(task.get("repo")) or {}
    inputs = _record(state.get("inputs")) or {}
    optimizer = _record(state.get("optimizer")) or {}
    workspace = _record(state.get("workspace")) or {}
    files = _record(workspace.get("files")) or {}
    missing: list[str] = []
    if not _text(task.get("objective")):
        missing.append("task_objective")
    if "localPath" in repo:
        if not _text(repo.get("localPath")):
            missing.append("repo_path")
    elif not _text(repo.get("repository")):
        missing.append("repository")
    if (
        task.get("needsData")
        and inputs.get("mode") == "pairs"
        and not (inputs.get("stagedDatasetId") or inputs.get("sourceDatasetId") or inputs.get("cases"))
    ):
        missing.append("dataset")
    cli = _text((_record(optimizer.get("proposer")) or {}).get("subscription_cli"))
    cli_reflects = cli and optimizer.get("choice") != BLACKBOX_ENGINE_SHINKA_EVOLVE
    if not cli_reflects and not _text((_record(optimizer.get("reflectionModel")) or {}).get("name")):
        missing.append("reflection_model_config")
    contract = _text(files.get(CONSTRAINTS_FILE)) or repo_contract
    if not _text(workspace.get("metricCode")) and not _names_metric_command(contract):
        missing.append("metric_code")
    return missing


def lock_setup_draft_row(session: Session, username: str, conversation_id: str) -> None:
    """Lock the chat's draft row until the session commits, so a page save waits for this write.

    The chat lock comes first, as in every setup draft write and in the chat
    delete: the other order can deadlock with a delete. The empty row insert
    gives a chat with no draft yet a row to lock, so a page's first save at
    the same moment waits too.

    Args:
        session: Open ORM session; its commit frees the lock.
        username: The chat's owner.
        conversation_id: The chat.

    Raises:
        DomainError: ``agent.conversation.not_found`` (404) when the chat is
            gone or belongs to another account.
    """
    setup_draft._own_chat(session, username, conversation_id)
    setup_draft._insert_empty_row(session, username, conversation_id)
    session.get(SetupDraftModel, (username, conversation_id), with_for_update=True, populate_existing=True)


def create_agent_tabs_router(*, job_store: Any) -> APIRouter:
    """Build the generalist's tab and optimization tools.

    Args:
        job_store: Storage backend whose ``engine`` holds the chats, drafts,
            datasets and artifacts, and whose rows hold the stored runs.

    Returns:
        A router whose routes carry the ``agent`` tag, so the MCP mount
        projects them as tools.
    """
    router = APIRouter()
    artifacts = ArtifactStore(job_store.engine)

    def _can_read_dataset(dataset_id: str, user: AuthenticatedUser) -> bool:
        """Tell whether the caller may read a dataset.

        Args:
            dataset_id: The dataset.
            user: The caller.

        Returns:
            True for the owner, an admin or an invited member.
        """
        if not is_storable(dataset_id):
            return False
        with Session(job_store.engine) as session:
            # resolve_effective_role answers owner for an admin even when the id is unknown.
            if dataset_owner(session, dataset_id) is None:
                return False
            return resolve_effective_role(session, dataset_id, user) is not None

    def _in_workspace(artifact_id: str, username: str) -> bool:
        """Tell whether an artifact is in the caller's workspace.

        Args:
            artifact_id: The artifact.
            username: The caller.

        Returns:
            True when the caller owns it.
        """
        if not is_storable(artifact_id):
            return False
        try:
            artifacts.get(username, artifact_id)
        except ArtifactNotFoundError:
            return False
        return True

    def _load_draft(username: str, conversation_id: str) -> dict[str, Any] | None:
        """Read the chat's setup draft.

        Args:
            username: The caller.
            conversation_id: The chat.

        Returns:
            The draft, or ``None`` when the chat has none.
        """
        with Session(job_store.engine) as session:
            return setup_draft.load_chat_setup_draft(session, username, conversation_id)

    def _cloned_state(optimization_id: str, user: AuthenticatedUser) -> dict[str, Any] | None:
        """Build a setup from a stored run the caller can read.

        Args:
            optimization_id: The run to clone.
            user: The caller.

        Returns:
            The wizard state, or ``None`` when the run is unknown, not the
            caller's to read, or has no stored payload.
        """
        if not is_storable(optimization_id):
            return None
        try:
            job_data = load_job_for_user(job_store, optimization_id, user)
        except DomainError:
            return None
        payload = job_data.get("payload")
        if not isinstance(payload, dict) or not payload:
            return None
        name = parse_overview(job_data).get(PAYLOAD_OVERVIEW_NAME)
        return cloned_wizard_state(_sanitize_payload(payload), name if isinstance(name, str) else None)

    @router.post(
        "/agent/tabs/open",
        operation_id="open_tab",
        summary="Open a tab beside the chat",
        tags=["agent"],
    )
    def open_tab(req: OpenTabRequest, user: AuthenticatedUserDep) -> dict[str, Any]:
        """Open a tab beside the chat: setup, data (ref: dataset id), tasks, optimizations, changes, library or artifact (ref: artifact id).

        Args:
            req: The chat, the tab kind, its optional ref and the preview flag.
            user: The caller.

        Returns:
            ``{"status": "queued", "tab": {...}}``, or ``{"status": "error",
            "code": ...}`` for an unknown kind, a ref on a kind that takes
            none, a dataset the caller cannot read, or an artifact outside the
            caller's workspace.
        """
        if not owns_chat(job_store.engine, user.username, req.conversation_id):
            return _error("chat_not_found")
        if req.kind not in TAB_KINDS:
            return _error("unknown_tab_kind", kinds=list(TAB_KINDS))
        ref = req.ref.strip() if req.ref and req.ref.strip() else None
        if ref is not None and req.kind not in _REF_KINDS:
            return _error("unexpected_ref")
        if req.kind == "data" and ref is not None and not _can_read_dataset(ref, user):
            return _error("dataset_not_found")
        if req.kind == "artifact" and ref is not None and not _in_workspace(ref, user.username):
            return _error("artifact_not_found")
        return _queued_tab(req.kind, ref, req.preview)

    @router.post(
        "/agent/optimization/start",
        operation_id="start_optimization",
        summary="Start an optimization setup in the chat's Setup tab",
        tags=["agent"],
    )
    def start_optimization(req: StartOptimizationRequest, user: AuthenticatedUserDep) -> dict[str, Any]:
        """Open the chat's Setup tab. With clone_from (an optimization id) the setup takes that run's settings. Nothing runs yet.

        Args:
            req: The chat, the optional run to clone and whether the clone
                may replace a setup in progress.
            user: The caller.

        Returns:
            ``{"status": "queued", "tab": {"kind": "setup", "preview": True, ...}}``, or
            ``{"status": "error", "code": ...}`` for a chat or a run the
            caller cannot read, a clone over a setup in progress without
            ``replace``, a full storage budget, or a setup too large to store.

        Raises:
            DomainError: 403 when a phone clones a run that uses a part of the
                Mac app; 409 when a phone would write over the setup of an open
                page, a web or Mac turn or a submit.
        """
        if not owns_chat(job_store.engine, user.username, req.conversation_id):
            return _error("chat_not_found")
        cloned = None
        if req.clone_from is not None:
            cloned = _cloned_state(req.clone_from, user)
            if cloned is None:
                return _error("clone_not_found")
        # One locked transaction reads and writes the draft, so a page save
        # in between cannot be lost under this write.
        with Session(job_store.engine) as session:
            try:
                lock_setup_draft_row(session, user.username, req.conversation_id)
                previous = setup_draft.load_chat_setup_draft(session, user.username, req.conversation_id)
                current = draft_wizard_state(previous)
                if cloned is not None:
                    # Start asks no approval, so a clone must not erase the user's work unasked (SKY-1164).
                    if not req.replace and current is not None and not _is_blank(current):
                        return _error("setup_in_progress")
                    state = cloned
                elif current is None:
                    state = initial_wizard_state()
                else:
                    # The chat's setup in progress stays as it is.
                    return _queued_tab("setup", preview=True)
                draft = setup_draft_payload(user.username, state, previous)
                if user.phone:
                    row = session.get(SetupDraftModel, (user.username, req.conversation_id))
                    if setup_draft.keeps_own_setup(setup_draft._holder(row, datetime.now(UTC))):
                        raise DomainError("wizard.setup_draft.locked", status=409)
                    # A run of the Mac app can hold parts that a phone may not add to a draft.
                    draft["values"] = phone_draft_values(draft["values"])
                    check_phone_draft(draft["values"], (previous or {}).get("values") or {})
                setup_draft.save_chat_setup_draft(
                    session, user.username, req.conversation_id, draft, job_store=job_store
                )
            except DomainError as exc:
                # A chat deleted after the ownership check, a full storage
                # budget or a setup too large to store.
                code = _START_REFUSALS.get(exc.code)
                if code is None:
                    raise
                return _error(code)
            session.commit()
        # The chat shows a card for the setup, so the tab opens as a preview, as an artifact's does (SKY-1164).
        return _queued_tab("setup", preview=True)

    @router.post(
        "/agent/optimization/launch",
        operation_id="launch_optimization",
        summary="Launch the chat's complete optimization setup",
        tags=["agent"],
    )
    def launch_optimization(req: LaunchOptimizationRequest, user: AuthenticatedUserDep) -> dict[str, Any]:
        """Launch the chat's setup, as the Setup tab's start slider does. It spends the user's balance.

        Args:
            req: The chat.
            user: The caller.

        Returns:
            ``{"status": "queued", "action": "launch"}``, or ``{"status":
            "error", "code": ...}``; ``setup_incomplete`` also lists the
            ``missing`` fields.
        """
        if not owns_chat(job_store.engine, user.username, req.conversation_id):
            return _error("chat_not_found")
        state = draft_wizard_state(_load_draft(user.username, req.conversation_id))
        if state is None:
            return _error("no_setup")
        missing = missing_launch_fields(state)
        if missing:
            return _error("setup_incomplete", missing=missing)
        return {"status": "queued", "action": "launch"}

    return router
