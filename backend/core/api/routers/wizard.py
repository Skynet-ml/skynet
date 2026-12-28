"""Routes for agent-driven wizard-state mutation. [INTERNAL]

``POST /wizard/update`` is the single endpoint the generalist agent uses
to edit any subset of wizard fields in one call. Each supplied field is
validated against a narrow whitelist and echoed back in a
``wizard_state`` patch that the frontend mirrors into the live submit
wizard. The keys follow the wizard's four steps: task and artifact,
inputs, optimizer (with models and budget), and the metric/code workspace.

``POST /wizard/ascent-toml/check`` runs the repository parser on the text
of an ``ascent.toml`` from the setup draft and returns each error with the
section and key that caused it, so the editor can show it there. It also
returns the command that ``[metric] entry`` names, so the wizard asks for no
``metric.py`` without a TOML parser of its own (SKY-770), and the command that
``[proposer] entry`` names, so the agent picker offers it first (SKY-771).

Hidden from the public Scalar reference (not in ``_SCALAR_PUBLIC_PATHS``).
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from typing import Annotated, Any, Literal, get_args

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field

from ...models import DataMode, ModelConfig, OptimizerChoice, optimizers_for
from ...models.blackbox import BlackboxCandidate
from ...service_gateway.optimization.blackbox.repo_constraints import ConstraintsError, Diagnostic, parse_constraints
from .. import model_catalog
from ..auth import caller_is_phone
from ..errors import DomainError
from ..phone_setup import check_phone_patch


class WizardUpdateRequest(BaseModel):
    """Partial update for any subset of editable wizard fields.

    Every field is optional. Only supplied fields are validated and
    echoed into the ``wizard_state`` patch returned in the response.
    Fields not supplied are left untouched on the frontend.
    """

    model_config = ConfigDict(populate_by_name=True, protected_namespaces=())

    job_name: str | None = Field(default=None, max_length=200)
    job_description: str | None = Field(default=None, max_length=500)
    is_private: bool | None = Field(
        default=None,
        description="When true (the default for new runs), the run is excluded from public Explore.",
    )

    task_objective: str | None = Field(
        default=None,
        max_length=8000,
        description="Task step: what a better version means, in the user's words.",
    )
    task_background: str | None = Field(
        default=None,
        max_length=20_000,
        description="Task step: context the optimizer should know about the task.",
    )
    starting_version: BlackboxCandidate | None = Field(
        default=None,
        description=(
            "Task step: the starting version, a string or a map of named parts to strings. A 'repo' run has none."
        ),
    )
    repository: str | None = Field(
        default=None,
        max_length=201,
        pattern=r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$",
        description="Task step: the GitHub repository a 'repo' run optimizes, as owner/name.",
    )
    repo_branch: str | None = Field(
        default=None,
        max_length=255,
        description=(
            "Task step: the branch of ``repository`` the run starts from. Send an empty string for the "
            "repository's default branch. A new branch clears a pinned commit."
        ),
    )

    data_mode: DataMode | None = Field(
        default=None,
        description="Inputs step: 'single' for one input, 'pairs' for input/output pairs with a held-out split.",
    )
    staged_dataset_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        description="Inputs step: id of a staged dataset that holds the input/output pairs.",
    )
    split_fractions: dict[str, float] | None = Field(
        default=None,
        description=(
            "Inputs step: train/val/test fractions. Must sum to 1.0 and be non-negative. "
            'A missing key counts as 0, so {"train": 1.0} is a train-only split.'
        ),
    )
    shuffle: bool | None = Field(default=None)
    seed: int | None = Field(default=None, description="Shuffle/split seed.")

    optimizer_choice: OptimizerChoice | None = Field(
        default=None,
        description=(
            "Optimizer step: 'auto' or one repository engine id (gepa, best_of_n, autoresearch, "
            "shinka_evolve). Other ids are rejected (see GET /optimizers)."
        ),
    )
    primary_model: dict[str, Any] | None = Field(
        default=None,
        alias="model_config",
        description=(
            "Optimizer step: task model config dict (name required, other fields optional). "
            "Put the reasoning level in extra.reasoning_effort. A level the model does not support returns a 422 that lists its levels."
        ),
    )
    reflection_model: dict[str, Any] | None = Field(
        default=None,
        alias="reflection_model_config",
        description=(
            "Optimizer step: reflection model config dict, the model that proposes new versions. "
            "Put the reasoning level in extra.reasoning_effort. A level the model does not support returns a 422 that lists its levels."
        ),
    )
    spending_limit_usd: float | None = Field(
        default=None,
        ge=0,
        le=100_000,
        description="Total spending limit for the run in US dollars. Send 0 to remove the limit.",
    )

    run_code: str | None = Field(
        default=None,
        description="Metric step: the whole run.py, which runs the repository checkout on one input. Replaces the file.",
    )
    metric_code: str | None = Field(
        default=None,
        description="Metric step: the whole metric.py, which scores one output. Replaces the file.",
    )


class WizardUpdateResponse(BaseModel):
    """Envelope returning the validated ``wizard_state`` patch."""

    wizard_state: dict[str, Any]


# The text of an ascent.toml to check. No class docstring: it would enter the OpenAPI contract.
class AscentTomlCheckRequest(BaseModel):
    text: str = Field(description="The whole ascent.toml file as text.")


# One parser diagnostic and the place in the file that caused it (SKY-763).
class AscentTomlError(BaseModel):
    level: Literal["error", "warning"] = Field(
        default="error", description="'error' blocks the run before it starts; 'warning' blocks nothing."
    )
    line: int | None = Field(
        default=None,
        description="The line of the key, else of its section header. Null when the section is absent too.",
    )
    section: str | None = Field(
        default=None,
        description="The table, such as 'paths' or 'target.planner'. Null for a top-level key or the whole file.",
    )
    key: str | None = Field(
        default=None, description="The setting in that table, such as 'editable'. Null when the whole table is wrong."
    )
    message: str = Field(description="The parser's reason, which names the setting.")


# ``errors`` holds every error and warning of one check, in the parser's order; ``ok`` is false only for an error.
class AscentTomlCheckResponse(BaseModel):
    ok: bool
    errors: list[AscentTomlError]
    hidden: int = Field(default=0, description="The errors past the parser's cap, which errors does not list.")
    metric_command: list[str] | None = Field(
        default=None,
        description="The command that [metric] entry names. Null for a Python entry, no entry, or a file with an error.",
    )
    proposer_command: list[str] | None = Field(
        default=None,
        description="The command that [proposer] entry names. Null for no entry or a file with an error.",
    )


def _diagnostics(items: Iterable[Diagnostic]) -> list[AscentTomlError]:
    """Turn the parser's diagnostics into the check route's items, in the same order.

    Args:
        items: The errors of a failed check, or the warnings of a passed one.

    Returns:
        One item for each diagnostic, with its level, line, section, key and message.
    """
    return [
        AscentTomlError(level=item.level, line=item.line, section=item.section, key=item.key, message=item.message)
        for item in items
    ]


def _check_reasoning_effort(extra: dict[str, Any], name: str | None, field_name: str) -> None:
    """Refuse an ``extra.reasoning_effort`` level that the model's catalog entry does not list.

    Args:
        extra: The validated ``extra`` dict.
        name: The model name in the same dict, or ``None`` when the patch sets no name.
        field_name: Field label used in error messages.

    Raises:
        DomainError: 422 when the catalog lists levels for ``name`` and the level is not one of them.
    """
    effort = extra.get("reasoning_effort")
    if effort is None or name is None:
        return
    try:
        models = model_catalog.get_catalog_cached().models
    except Exception:
        # An unavailable catalog keeps today's behavior: the level is saved unchecked.
        return
    entry = next((m for m in models if m.value == name), None)
    levels = entry.reasoning_efforts if entry is not None else None
    if levels and effort not in levels:
        raise DomainError(
            "wizard.model_reasoning_effort_unsupported",
            status=422,
            field=field_name,
            effort=effort,
            name=name,
            levels=", ".join(levels),
        )


def validate_model_config_dict(v: Any, field_name: str) -> dict[str, Any]:
    """Light-weight validation of a ``ModelConfig``-shaped dict.

    Allows partial dicts (``{"name": "openai/gpt-4o"}``) for progressive
    configuration.

    Args:
        v: Candidate model-config dict from the request.
        field_name: Field label used in error messages.

    Returns:
        A cleaned dict the frontend can merge into its local
        ``ModelConfig`` state via object spread.

    Raises:
        DomainError: 422 with a wizard-prefixed key when the input is not
            a JSON object, has a key that ``ModelConfig`` does not define,
            or any field fails type validation.
    """
    if not isinstance(v, dict):
        raise DomainError("wizard.model_not_json_object", status=422, field=field_name)
    # SKY-747: an unknown key (an agent's top-level reasoning_effort) was dropped
    # silently. Refuse it so the agent retries with the right key.
    unknown = sorted(set(v) - set(ModelConfig.model_fields))
    if unknown:
        raise DomainError(
            "wizard.model_unknown_key",
            status=422,
            field=field_name,
            key=", ".join(unknown),
            allowed=", ".join(ModelConfig.model_fields),
        )
    out: dict[str, Any] = {}
    name = v.get("name")
    if name is not None:
        if not isinstance(name, str) or not name.strip():
            raise DomainError("wizard.model_name_non_empty_string", status=422, field=field_name)
        cleaned = name.strip()
        # dspy.LM rejects un-prefixed ids; reject early with an actionable
        # error so the agent self-corrects by re-reading list_models_for_agent.
        if "/" not in cleaned:
            raise DomainError(
                "wizard.model_name_missing_prefix",
                status=422,
                field=field_name,
                name=cleaned,
            )
        out["name"] = cleaned
    for key in ("token_source", "byok_provider"):
        value = v.get(key)
        if value is not None:
            if not isinstance(value, str):
                raise DomainError("wizard.model_field_not_string", status=422, field=field_name, key=key)
            # A Literal field allows only its listed values; a plain ``str | None`` field yields none here.
            allowed = [a for arg in get_args(ModelConfig.model_fields[key].annotation) for a in get_args(arg)]
            if allowed and value not in allowed:
                raise DomainError(
                    "wizard.model_field_not_allowed",
                    status=422,
                    field=field_name,
                    key=key,
                    value=value,
                    allowed=", ".join(allowed),
                )
            out[key] = value
    base_url = v.get("base_url")
    if base_url is not None:
        if not isinstance(base_url, str):
            raise DomainError("wizard.model_base_url_not_string", status=422, field=field_name)
        out["base_url"] = base_url
    temperature = v.get("temperature")
    if temperature is not None:
        if not isinstance(temperature, (int, float)):
            raise DomainError(
                "wizard.model_number_required",
                status=422,
                field=field_name,
                key="temperature",
            )
        out["temperature"] = float(temperature)
    max_tokens = v.get("max_tokens")
    if max_tokens is not None:
        if not isinstance(max_tokens, int):
            raise DomainError("wizard.model_max_tokens_int", status=422, field=field_name)
        out["max_tokens"] = max_tokens
    extra = v.get("extra")
    if extra is not None:
        if not isinstance(extra, dict):
            raise DomainError("wizard.model_extra_not_object", status=422, field=field_name)
        _check_reasoning_effort(extra, out.get("name"), field_name)
        out["extra"] = extra
    return out


def create_wizard_router() -> APIRouter:
    """Build the wizard-state router.

    Returns:
        A FastAPI ``APIRouter`` exposing ``POST /wizard/update`` and ``POST /wizard/ascent-toml/check``.
    """
    router = APIRouter()

    @router.post(
        "/wizard/update",
        response_model=WizardUpdateResponse,
        status_code=200,
        operation_id="update_wizard_state",
        summary="Patch any subset of editable wizard fields",
        tags=["agent"],
    )
    def update_wizard_state(
        req: WizardUpdateRequest, from_phone: Annotated[bool, Depends(caller_is_phone)]
    ) -> WizardUpdateResponse:
        """Validate and echo any subset of wizard fields as a ``wizard_state`` patch.

        Covers every editable field in the submit wizard: job metadata, the
        task and artifact, the inputs and split, the optimizer with its
        models and spending limit, and the workspace code. Supply only the
        fields you want to change — the rest are left untouched on the
        frontend. Workspace code (``run_code``, ``metric_code``) replaces
        the whole file; the wizard's setup check runs it before Run.

        BATCHING — make ONE call per turn covering every field you intend
        to set together (``task_objective`` + ``repository`` + …), not
        one call per field. Sequential same-turn calls render as
        duplicate spinner pills in the UI and waste turns on identical
        round-trips.

        Args:
            req: The partial-update body (every field optional).
            from_phone: Whether a phone chat's turn calls the tool.

        Returns:
            A ``WizardUpdateResponse`` carrying the validated patch dict.

        Raises:
            DomainError: 422 if any supplied field fails validation
                (blank text, bad split sum, malformed model dict, an
                optimizer that does not fit the data mode,
                blank workspace code, etc.); 403 when a phone sends a model
                key, an endpoint or a staged dataset.
        """
        supplied = req.model_dump(by_alias=True, exclude_unset=True)
        patch: dict[str, Any] = {}

        # Code keeps its own whitespace: indentation is part of it.
        for code_field in ("run_code", "metric_code"):
            code = supplied.get(code_field)
            if code is not None:
                if not code.strip():
                    raise DomainError("wizard.field_non_empty_string", status=422, field=code_field)
                patch[code_field] = code

        for key in ("job_name", "job_description", "task_objective"):
            if key in supplied and supplied[key] is not None:
                val = supplied[key]
                # The description is optional, so an empty one clears it; agents
                # sent "" for it and lost the whole write to a 422.
                if key == "job_description" and isinstance(val, str) and not val.strip():
                    patch[key] = ""
                    continue
                if not isinstance(val, str) or not val.strip():
                    raise DomainError("wizard.field_non_empty_string", status=422, field=key)
                patch[key] = val.strip()

        if supplied.get("task_background") is not None:
            patch["task_background"] = supplied["task_background"].strip()

        for literal_key in ("data_mode", "optimizer_choice", "staged_dataset_id", "repository"):
            if supplied.get(literal_key) is not None:
                patch[literal_key] = supplied[literal_key]

        # After ``repository`` in the patch: the client applies keys in order, and a new repository resets the branch.
        if supplied.get("repo_branch") is not None:
            patch["repo_branch"] = supplied["repo_branch"].strip()

        if supplied.get("starting_version") is not None:
            patch["starting_version"] = supplied["starting_version"]

        # Skynet is repo-only (SKY-316), so a choice sent alone is checked
        # against the repository engines; the repo list ignores the data mode.
        if req.optimizer_choice is not None:
            allowed = optimizers_for(req.data_mode or "single")
            if req.optimizer_choice not in allowed:
                raise DomainError(
                    "submit.unified.optimizer_not_allowed",
                    status=422,
                    optimizer=req.optimizer_choice,
                    allowed=", ".join(allowed),
                )

        if "model_config" in supplied and supplied["model_config"] is not None:
            cleaned = validate_model_config_dict(supplied["model_config"], "model_config")
            patch["model_config"] = cleaned
            if cleaned.get("name"):
                patch["model_configured"] = True

        if "reflection_model_config" in supplied and supplied["reflection_model_config"] is not None:
            patch["reflection_model_config"] = validate_model_config_dict(
                supplied["reflection_model_config"], "reflection_model_config"
            )

        for bool_key in ("shuffle", "is_private"):
            if bool_key in supplied and supplied[bool_key] is not None:
                patch[bool_key] = bool(supplied[bool_key])

        if "split_fractions" in supplied and supplied["split_fractions"] is not None:
            sf = supplied["split_fractions"]
            if not isinstance(sf, dict):
                raise DomainError("wizard.split_fractions_not_object", status=422)
            try:
                train = float(sf.get("train", 0))
                val = float(sf.get("val", 0))
                test = float(sf.get("test", 0))
            except (TypeError, ValueError) as exc:
                raise DomainError("wizard.split_fractions_not_number", status=422, error=str(exc)) from exc
            # float() accepts "NaN" and "inf", and NaN passes every comparison below (SKY-1196).
            if not all(math.isfinite(v) for v in (train, val, test)):
                raise DomainError("wizard.split_fractions_not_number", status=422, error="not a finite number")
            if any(v < 0 for v in (train, val, test)):
                raise DomainError("wizard.split_fractions_negative", status=422)
            total = train + val + test
            if abs(total - 1.0) > 1e-6:
                raise DomainError("wizard.split_fractions_sum", status=422, total=f"{total:.4f}")
            patch["split_fractions"] = {"train": train, "val": val, "test": test}

        if "seed" in supplied and supplied["seed"] is not None:
            patch["seed"] = int(supplied["seed"])

        # 0 removes the limit: the agent's MCP client drops null arguments, so
        # a null never arrives. An explicit null still removes it for other
        # callers. The patch carries cents to match ``max_cost_cents``.
        if "spending_limit_usd" in supplied:
            dollars = supplied["spending_limit_usd"]
            patch["max_cost_cents"] = None if not dollars else max(1, round(dollars * 100))

        if from_phone:
            check_phone_patch(patch)
        return WizardUpdateResponse(wizard_state=patch)

    @router.post(
        "/wizard/ascent-toml/check",
        response_model=AscentTomlCheckResponse,
        status_code=200,
        operation_id="check_ascent_toml",
        summary="Check the text of an ascent.toml with the repository parser",
    )
    def check_ascent_toml(req: AscentTomlCheckRequest) -> AscentTomlCheckResponse:
        """Parse an ``ascent.toml`` text the way a run reads it, and return every error and warning.

        It checks only the text. It does not read the files the text names
        (rule, instructions, ``.mcp.json``, cases or compose files), and it
        does not compare the editable paths with the ones a run approves.

        Args:
            req: The file text.

        Returns:
            ``ok`` true with the warnings, if any, and the ``[metric] entry``
            and ``[proposer] entry`` commands, if any; or ``ok`` false with
            each error, each with its level, line, section and key, and the
            count of errors past the parser's cap.
        """
        try:
            # A lone surrogate from JSON cannot encode as UTF-8; let the parser refuse it instead of a 500.
            constraints = parse_constraints(req.text.encode("utf-8", "surrogatepass"))
        except ConstraintsError as error:
            # Past its cap the parser adds one summary item; the client counts the hidden errors itself.
            shown = error.errors[:-1] if error.hidden else error.errors
            return AscentTomlCheckResponse(ok=False, errors=_diagnostics(shown), hidden=error.hidden)
        # A command entry needs no metric.py; a Python entry still runs the wizard's metric code (SKY-770).
        entry = constraints.metric.entry
        proposer = constraints.proposer_entry
        return AscentTomlCheckResponse(
            ok=True,
            errors=_diagnostics(constraints.warnings),
            metric_command=list(entry) if isinstance(entry, tuple) else None,
            proposer_command=list(proposer) if proposer is not None else None,
        )

    return router
