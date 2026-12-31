"""Checks of the arguments that the page sends to the scheduled tasks of the chat engine."""

import re
from typing import Annotated, Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, ValidationError
from pydantic.alias_generators import to_camel

from .client import T3EngineError

_LONGEST_ID = 200
_Text = Annotated[str, StringConstraints(strict=True, min_length=1, pattern=r"\S")]
_Name = Annotated[_Text, StringConstraints(max_length=500)]
_Id = Annotated[_Text, StringConstraints(max_length=_LONGEST_ID)]
_Path = Annotated[_Text, StringConstraints(max_length=4096)]
_Flag = Annotated[bool, Field(strict=True)]
# The engine's own rules for the place of a value in a request and for the name of a header.
_REQUEST_PATH = re.compile(r"(body|headers|query)(\.\s*[^.\s][^.]*)*")
_HEADER = re.compile(r"[A-Za-z0-9!#$%&'*+.^_`|~-]{1,200}")


# The parts of a saved task refuse a key that the engine does not know.
class _Part(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, extra="forbid")


class _Interval(_Part):
    type: Literal["interval"]
    every_ms: Annotated[int, Field(strict=True, ge=60_000, le=366 * 24 * 60 * 60 * 1000)]


class _FixedTime(_Part):
    type: Literal["fixed_time"]
    time: Annotated[str, StringConstraints(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")]
    weekdays: Annotated[list[Annotated[int, Field(strict=True, ge=0, le=6)]], Field(min_length=1, max_length=7)]


class _Once(_Part):
    type: Literal["once"]
    at: AwareDatetime


class _Signature(_Part):
    header: Annotated[str, StringConstraints(pattern=_HEADER)]
    encoding: Literal["hex", "base64"]
    prefix: Annotated[str, StringConstraints(max_length=200)]
    secret: Annotated[_Text, StringConstraints(max_length=4096)] | None = None


class _Dedupe(_Part):
    replay_key: _Name | None = None
    coalesce_key: _Name | None = None
    coalesce_window_seconds: Annotated[int, Field(strict=True, ge=10, le=3600)] | None = None


class _TextFilter(_Part):
    path: Annotated[str, StringConstraints(max_length=500, pattern=_REQUEST_PATH)]
    op: Literal["equals", "notEquals", "startsWith"]
    value: Annotated[str, StringConstraints(max_length=2000)]


class _ListFilter(_Part):
    path: Annotated[str, StringConstraints(max_length=500, pattern=_REQUEST_PATH)]
    op: Literal["in"]
    value: Annotated[list[_Name], Field(min_length=1, max_length=200)]


class _ExistsFilter(_Part):
    path: Annotated[str, StringConstraints(max_length=500, pattern=_REQUEST_PATH)]
    op: Literal["exists"]


class _Webhook(_Part):
    type: Literal["webhook"]
    signature: _Signature | None
    max_age_minutes: Annotated[int, Field(strict=True, ge=1, le=1440)] | None
    dedupe: _Dedupe | None = None
    filters: Annotated[list[_TextFilter | _ListFilter | _ExistsFilter], Field(max_length=16)] | None = None


class _Root(_Part):
    type: Literal["root"]
    branch: _Name | None = None


class _ExistingWorktree(_Part):
    type: Literal["existing_worktree"]
    worktree_path: _Path
    branch: _Name | None = None


class _Repository(_Part):
    path: _Path


class _NewWorktree(_Part):
    type: Literal["worktree"]
    base_ref: _Name
    branch: _Name | None = None
    start_from_origin: _Flag | None = None
    repositories: Annotated[list[_Repository], Field(max_length=100)] | None = None
    discovered_optional: _Flag | None = None


class _Model(_Part):
    account: _Id
    model: _Name
    options: dict[_Name, str | bool] | None = None


class _Task(_Part):
    id: _Id | None = None
    title: _Name
    prompt: Annotated[_Text, StringConstraints(max_length=100_000)]
    enabled: _Flag
    folder: _Path
    chat_id: _Id | None
    destination: Literal["new_thread", "continue", "fresh_session"]
    send_mode: Literal["queue", "auto"]
    workspace: Annotated[_Root | _ExistingWorktree | _NewWorktree, Field(discriminator="type")]
    model: _Model
    permission_mode: Literal["approval-required", "auto-accept-edits", "auto", "full-access"]
    interaction_mode: Literal["default", "plan"]
    gate_script: Annotated[_Text, StringConstraints(max_length=20_000)] | None
    rule: Annotated[_Interval | _FixedTime | _Once | _Webhook, Field(discriminator="type")]


def _is_id(value: Any) -> bool:
    """Tell whether a value can be an id of the engine.

    Args:
        value: The value from the request.

    Returns:
        ``True`` for a text of a normal length.
    """
    return isinstance(value, str) and bool(value.strip()) and len(value) <= _LONGEST_ID


def _is_task(value: Any) -> bool:
    """Tell whether a value is a task that the engine can save.

    Args:
        value: The value from the request.

    Returns:
        ``True`` when each part fits. The reason stays here, because it can hold a secret.
    """
    try:
        task = _Task.model_validate(value)
    except ValidationError:
        return False
    if not isinstance(task.rule, _Webhook):
        return True
    paths = [part.path for part in task.rule.filters or []]
    signature = task.rule.signature
    return all(map(_REQUEST_PATH.fullmatch, paths)) and (
        signature is None or _HEADER.fullmatch(signature.header) is not None
    )


def scheduled_worktree(task: Any) -> dict[str, str] | None:
    """Read the existing worktree that a task wants to run in, for the check of the project.

    Args:
        task: The task from the request.

    Returns:
        The worktree in the form of a chat's workspace, or ``None``.
    """
    workspace = task.get("workspace") if isinstance(task, dict) else None
    if not isinstance(workspace, dict) or workspace.get("type") != "existing_worktree":
        return None
    return {"type": "existing-worktree", "path": str(workspace.get("worktreePath"))}


def check_schedule(group: str, method: str, args: list[Any]) -> None:
    """Refuse wrong arguments of the scheduled tasks. Other groups pass.

    Args:
        group: The method's group.
        method: The method.
        args: The arguments from the request.

    Raises:
        T3EngineError: ``invalid`` when they do not fit.
    """
    match method, args:
        case _ if group != "schedules":
            return
        case "save", [task] if _is_task(task):
            return
        case "setEnabled", [task_id, bool()] if _is_id(task_id):
            return
        case "runNow" | "remove" | "rotateWebhook" | "deliveries", [task_id] if _is_id(task_id):
            return
        case "delivery", [task_id, delivery_id] if _is_id(task_id) and _is_id(delivery_id):
            return
    raise T3EngineError("invalid", "The arguments do not fit this method.")
