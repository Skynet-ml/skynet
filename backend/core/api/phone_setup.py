"""What a phone may read and write in a chat's setup draft (SKY-1718).

A draft is text that a browser or the server wrote. The person can later run
it in the web app or in the Mac app, which have more rights than a phone. So a
phone gets the draft without credentials, and a save from a phone cannot add a
part that only those apps may use. A part that is already there can stay.

The server puts back what the phone did not see before it stores the phone's
draft (:func:`keep_hidden_parts`). A hidden part goes back only to its own
place: the same model with the same payment and target, or the same secret of
the same repository. Otherwise it leaves with the thing that it belonged to.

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
# The extra settings that a phone may change on a model that keeps its key: none can name another host.
_TUNING_EXTRAS = frozenset({"reasoning_effort", "top_p", "top_k", "seed", "economy_mode"})
_MODEL_SLOTS = (("optimizer", "taskModel"), ("optimizer", "reflectionModel"), ("workspace", "metricModel"))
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


def _blank_secrets(secrets: Any) -> list[dict[str, Any]]:
    """Return a repository's secrets with empty values.

    Args:
        secrets: The ``secrets`` value of a repository draft.

    Returns:
        A copy of each entry; none for a value that is no list.
    """
    entries = secrets if isinstance(secrets, list) else []
    return [{**entry, "value": ""} for entry in entries if isinstance(entry, dict)]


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
        state["task"] = {**task, "repo": {**task["repo"], "secrets": _blank_secrets(secrets)}}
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


def _stored_secrets(values: Mapping[str, str]) -> list[dict[str, Any]]:
    """Read the names and hosts of a draft's typed secrets.

    Args:
        values: The draft's values.

    Returns:
        The entries, with empty values.
    """
    session = _session(values)
    task = _record(session["state"].get("task")) if session is not None else {}
    return _blank_secrets(_record(task.get("repo")).get("secrets"))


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
        # A folder's run acts on the person's computer, with the draft's code, commands and .env picks.
        "folder": [
            *(repo.get(name) for name in ("localPath", "envClashes", "envChoices", "editablePaths", "setupCommand")),
            *(workspace.get(name) for name in ("runCode", "metricCode", "files", "filesBase", "deleted")),
        ]
        if "localPath" in repo
        else None,
        "deleted": workspace.get("deleted"),
        "metric_cli": workspace.get("metricCli"),
        "harness": proposer.get("harness") if proposer.get("harness") in _MAC_HARNESSES else None,
        # A run pushes its versions straight to a repository that Skynet created.
        "created": [repo.get("provider"), repo.get("repository")] if repo.get("createdBySkynet") else None,
        **{name: proposer.get(name) for name in _CLI_FIELDS},
    }
    return {name: part for name, part in parts.items() if part}


def _same_model(new: Mapping[str, Any], stored: Mapping[str, Any]) -> bool:
    """Tell whether two configs name one model with one payment.

    Args:
        new: The config that the phone sends.
        stored: The config of the draft now.

    Returns:
        False when the name, the payment source or the key's provider differs.
    """
    return all(
        (new.get(name) or fallback) == (stored.get(name) or fallback)
        for name, fallback in (("name", ""), ("token_source", "managed"), ("byok_provider", ""))
    )


def merged_model(stored: Any, patch: Mapping[str, Any]) -> dict[str, Any]:
    """Put an agent's model write on a model slot.

    Args:
        stored: The slot now.
        patch: The config that the agent wrote, with a name.

    Returns:
        The slot's own settings under the write when the write names the same
        model, so its payment does not change; else only the write.
    """
    old = _record(stored)
    if not old or not _same_model({**old, **patch}, old):
        return {"token_source": "managed", **patch}
    merged = {**old, **patch}
    if isinstance(old.get("extra"), dict):
        merged["extra"] = {**old["extra"], **_record(patch.get("extra"))}
    return merged


def _target(extra: Mapping[str, Any]) -> dict[str, Any]:
    """Return the visible extra settings that can change where a model's calls go.

    Args:
        extra: The config's extra settings.

    Returns:
        Each setting that is not known as pure tuning.
    """
    return {name: item for name, item in safe_connection_params(dict(extra)).items() if name not in _TUNING_EXTRAS}


def _with_hidden_parts(new: Any, stored: Any) -> Any:
    """Put a model's own credentials and endpoints back.

    Args:
        new: The config that the phone sends.
        stored: The config in the same place of the draft now.

    Returns:
        The config with the hidden parts, or ``new`` unchanged when it is
        another model or its calls can go to another target.
    """
    if not isinstance(new, dict) or not isinstance(stored, dict) or not _same_model(new, stored):
        return new
    old_extra, extra = _record(stored.get("extra")), _record(new.get("extra"))
    if _target(extra) != _target(old_extra):
        return new
    kept = {name: stored[name] for name in _ENDPOINT_FIELDS if stored.get(name) is not None}
    visible = safe_connection_params(old_extra)
    # A setting that hides a nested credential is equal in both views here, so the whole stored one goes back.
    hidden = {name: item for name, item in old_extra.items() if name not in visible or item != visible[name]}
    restored = {**new, **kept}
    if hidden or "extra" in new:
        restored["extra"] = {**extra, **hidden} if isinstance(new.get("extra", {}), dict) else new["extra"]
    return restored


def _list_with_hidden_parts(new: Any, stored: Any) -> Any:
    """Put the hidden parts of a model list back, also when a model before one was removed.

    Args:
        new: The list that the phone sends.
        stored: The list of the draft now.

    Returns:
        The list. When one model is there more than once and the list changed,
        its entries get no hidden part, because nothing tells them apart.
    """
    if not isinstance(new, list) or not isinstance(stored, list):
        return new
    if new == [_safe_model(item) for item in stored]:
        return stored
    old = [item for item in stored if isinstance(item, dict)]
    restored = []
    for item in new:
        twins = [other for other in old if isinstance(item, dict) and _same_model(item, other)]
        copies = [
            other for other in new if isinstance(item, dict) and isinstance(other, dict) and _same_model(item, other)
        ]
        restored.append(_with_hidden_parts(item, twins[0]) if len(twins) == len(copies) == 1 else item)
    return restored


def _secrets_with_values(repo: dict[str, Any], old_repo: dict[str, Any]) -> Any:
    """Put the typed values of a repository's secrets back.

    Args:
        repo: The repository that the phone sends.
        old_repo: The repository of the draft now.

    Returns:
        The secrets. Another repository or folder gets no value, because its
        code would read the values of the old one.
    """
    secrets, stored = repo.get("secrets"), old_repo.get("secrets")
    if not isinstance(secrets, list) or not isinstance(stored, list) or _place(repo) != _place(old_repo):
        return secrets
    if secrets == _blank_secrets(stored):
        return stored
    old = [entry for entry in stored if isinstance(entry, dict)]
    restored = []
    for entry in secrets:
        same = [other for other in old if {**other, "value": ""} == entry]
        restored.append(same[0] if len(same) == 1 else entry)
    return restored


def _place(repo: Mapping[str, Any]) -> tuple[Any, ...]:
    """Name the repository or folder of a draft.

    Args:
        repo: The repository draft.

    Returns:
        The host, the repository and the folder.
    """
    return repo.get("provider") or "github", str(repo.get("repository") or "").strip(), repo.get("localPath")


def keep_hidden_parts(values: Mapping[str, str], stored: Mapping[str, str]) -> dict[str, str]:
    """Put back each part of the stored draft that a phone does not read.

    Call it after :func:`check_phone_draft`, which refuses a draft that holds
    such a part itself.

    Args:
        values: The values that the phone sends.
        stored: The values of the draft now; empty when there is none.

    Returns:
        The values to store.
    """
    kept = {name: text for name, text in stored.items() if name not in (WIZARD_SESSION_KEY, WIZARD_SCREEN_KEY)}
    session, before = _session(values), _session(stored)
    if session is None or before is None:
        return {**kept, **values}
    state, old = session["state"], before["state"]
    for part, slot in _MODEL_SLOTS:
        if slot in _record(state.get(part)):
            state[part][slot] = _with_hidden_parts(state[part][slot], _record(old.get(part)).get(slot))
    extras = "extraReflectionModels"
    if extras in _record(state.get("optimizer")):
        stored_extras = _record(old.get("optimizer")).get(extras)
        state["optimizer"][extras] = _list_with_hidden_parts(state["optimizer"][extras], stored_extras)
    repo = _record(_record(state.get("task")).get("repo"))
    if repo.get("secrets"):
        repo["secrets"] = _secrets_with_values(repo, _record(_record(old.get("task")).get("repo")))
    return {**kept, **values, WIZARD_SESSION_KEY: json.dumps(session, separators=(",", ":"))}


def check_phone_patch(patch: Mapping[str, Any]) -> None:
    """Refuse a wizard patch from a phone turn that holds a credential, an endpoint or a staged dataset.

    The server cannot save a staged dataset, because the open page reads its
    rows and columns; the refusal tells the agent. The other parts that a phone may not add have no field in a patch.

    Args:
        patch: The ``wizard_state`` patch of ``POST /wizard/update``.

    Raises:
        DomainError: 403 ``auth.phone_route_not_allowed`` for such a patch.
    """
    if "staged_dataset_id" in patch:
        raise DomainError("auth.phone_route_not_allowed", status=403)
    for name in ("model_config", "reflection_model_config"):
        if _safe_model(patch.get(name)) != patch.get(name):
            raise DomainError("auth.phone_route_not_allowed", status=403)


def check_phone_draft(values: Mapping[str, str], stored: Mapping[str, str], *, agent_save: bool = False) -> None:
    """Refuse a save from a phone that adds a credential or a part that a phone may not use.

    Args:
        values: The values that the phone sends.
        stored: The values of the draft now; empty when there is none.
        agent_save: Whether the server saves the agent's patch. Its shell
            sets the list of deleted files, and a written file leaves it. The
            list of a folder on the person's computer stays guarded.

    Raises:
        DomainError: 403 ``auth.phone_route_not_allowed`` for a session that
            cannot be read, another key, a credential, or a guarded part that
            differs from the stored one.
    """
    session = _session(values)
    known = session is not None and set(values) <= {WIZARD_SESSION_KEY, WIZARD_SCREEN_KEY}
    if session is not None and known and _safe_session(session) == session:
        before = _guarded_parts(stored)
        parts = _guarded_parts(values)
        if agent_save:
            parts.pop("deleted", None)
        # The person types a secret's value in the web app, and it goes to the hosts that the entry names. So a
        # phone can remove an entry but not change one.
        known_secrets = _stored_secrets(stored)
        if all(part == before.get(name) for name, part in parts.items()) and all(
            entry in known_secrets for entry in _stored_secrets(values)
        ):
            return
    raise DomainError("auth.phone_route_not_allowed", status=403)
