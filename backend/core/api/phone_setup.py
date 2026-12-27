"""What a phone may read and write in a chat's setup draft (SKY-1718).

A draft is text that a browser or the server wrote. The person can later run
it in the web app or in the Mac app, which have more rights than a phone. So a
phone gets the draft without credentials, and a save from a phone cannot add a
part that only those apps may use. A part that is already there can stay.

A leaf module: :mod:`core.api.routers.setup_draft` imports it.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from ..billing.byok_vault import safe_connection_params
from ..models.blackbox import BLACKBOX_HARNESS_ANTIGRAVITY_CLI, BLACKBOX_LOCAL_HARNESSES
from .errors import DomainError

# The setup draft keys of ``frontend/src/features/submit/lib/session-state.ts``.
WIZARD_SESSION_KEY = "skynet.wizard.session.v1"
WIZARD_SCREEN_KEY = "skynet.wizard.screen.v1"

_ENDPOINT_FIELDS = frozenset({"api_key", "api_base", "base_url"})
_CLI_FIELDS = ("subscription_cli", "subscription_model", "subscription_effort", "cli_setup")
_MAC_HARNESSES = (*BLACKBOX_LOCAL_HARNESSES, BLACKBOX_HARNESS_ANTIGRAVITY_CLI)


def _record(value: Any) -> dict[str, Any]:
    """Return a JSON object, or an empty one for any other value.

    Args:
        value: A JSON value.

    Returns:
        The object.
    """
    return value if isinstance(value, dict) else {}


def _safe_model(value: Any) -> Any:
    """Remove the credentials and endpoints of one model config.

    Args:
        value: A config, or anything else.

    Returns:
        A copy of a config without them; any other value unchanged.
    """
    if not isinstance(value, dict):
        return value
    safe = {name: item for name, item in value.items() if name not in _ENDPOINT_FIELDS or item is None}
    if isinstance(value.get("extra"), dict):
        safe["extra"] = safe_connection_params(value["extra"])
    return safe


def _session(values: Mapping[str, str]) -> dict[str, Any] | None:
    """Parse the wizard session of a draft.

    Args:
        values: The draft's raw values.

    Returns:
        The session with its state, or ``None`` when it has no readable one.
    """
    try:
        session = json.loads(values.get(WIZARD_SESSION_KEY) or "")
    except (ValueError, RecursionError):
        return None
    return session if isinstance(session, dict) and isinstance(session.get("state"), dict) else None


def _safe_session(session: dict[str, Any]) -> dict[str, Any]:
    """Copy a session without typed secret values and model credentials.

    Args:
        session: The parsed session.

    Returns:
        The copy.
    """
    state = dict(session["state"])
    if isinstance(state.get("optimizer"), dict):
        optimizer = {
            name: _safe_model(item) if name in ("taskModel", "reflectionModel") else item
            for name, item in state["optimizer"].items()
        }
        if isinstance(optimizer.get("extraReflectionModels"), list):
            optimizer["extraReflectionModels"] = [_safe_model(item) for item in optimizer["extraReflectionModels"]]
        state["optimizer"] = optimizer
    if isinstance(state.get("workspace"), dict):
        workspace = state["workspace"]
        state["workspace"] = {
            name: _safe_model(item) if name == "metricModel" else item for name, item in workspace.items()
        }
    task = _record(state.get("task"))
    secrets = _record(task.get("repo")).get("secrets")
    if secrets:
        names = [entry for entry in secrets if isinstance(entry, dict)] if isinstance(secrets, list) else []
        blank = [{**entry, "value": ""} for entry in names]
        state["task"] = {**task, "repo": {**task["repo"], "secrets": blank}}
    return {**session, "state": state}


def phone_draft_values(values: Mapping[str, str]) -> dict[str, str]:
    """Return the values of a draft that a phone may read.

    Args:
        values: The stored values.

    Returns:
        The session without credentials and the screen. A session that cannot
        be read and any other key are left out.
    """
    safe = {WIZARD_SCREEN_KEY: values[WIZARD_SCREEN_KEY]} if WIZARD_SCREEN_KEY in values else {}
    session = _session(values)
    if session is not None:
        safe[WIZARD_SESSION_KEY] = json.dumps(_safe_session(session), separators=(",", ":"))
    return safe


def _guarded_parts(values: Mapping[str, str]) -> dict[str, Any]:
    """Read the parts of a draft that only the web app or the Mac app may add.

    Args:
        values: The draft's values.

    Returns:
        Each part that the draft uses, by name.
    """
    session = _session(values)
    state = _safe_session(session)["state"] if session is not None else {}
    repo = _record(_record(state.get("task")).get("repo"))
    proposer = _record(_record(state.get("optimizer")).get("proposer"))
    workspace = _record(state.get("workspace"))
    parts: dict[str, Any] = {
        # A folder, its deleted files and its .env picks act on the person's computer.
        "folder": [repo["localPath"], repo.get("envClashes"), repo.get("envChoices")]
        if repo.get("localPath") is not None
        else None,
        "deleted": workspace.get("deleted"),
        "metric_cli": workspace.get("metricCli"),
        "harness": proposer.get("harness") if proposer.get("harness") in _MAC_HARNESSES else None,
        # A run pushes its versions straight to a repository that Skynet created.
        "created": [repo.get("provider"), repo.get("repository")] if repo.get("createdBySkynet") else None,
        # The person types the value in the web app, and it goes to the hosts that this list names.
        "secrets": repo.get("secrets"),
        **{name: proposer.get(name) for name in _CLI_FIELDS},
    }
    return {name: part for name, part in parts.items() if part}


def check_phone_patch(patch: Mapping[str, Any]) -> None:
    """Refuse a wizard patch from a phone turn that holds a credential or an endpoint.

    The other parts that a phone may not add have no field in a patch.

    Args:
        patch: The ``wizard_state`` patch of ``POST /wizard/update``.

    Raises:
        DomainError: 403 ``auth.phone_route_not_allowed`` for such a model config.
    """
    for name in ("model_config", "reflection_model_config"):
        if _safe_model(patch.get(name)) != patch.get(name):
            raise DomainError("auth.phone_route_not_allowed", status=403)


def check_phone_draft(values: Mapping[str, str], stored: Mapping[str, str]) -> None:
    """Refuse a save from a phone that adds a credential or a part that a phone may not use.

    Args:
        values: The values that the phone sends.
        stored: The values of the draft now; empty when there is none.

    Raises:
        DomainError: 403 ``auth.phone_route_not_allowed`` for a session that
            cannot be read, another key, a credential, or a guarded part that
            differs from the stored one.
    """
    session = _session(values)
    known = session is not None and set(values) <= {WIZARD_SESSION_KEY, WIZARD_SCREEN_KEY}
    if session is not None and known and _safe_session(session) == session:
        before = _guarded_parts(stored)
        if all(part == before.get(name) for name, part in _guarded_parts(values).items()):
            return
    raise DomainError("auth.phone_route_not_allowed", status=403)
