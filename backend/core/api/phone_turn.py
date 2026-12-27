"""Save the setup fields that the agent writes in a phone chat (SKY-1718).

``update_wizard_state`` and the file tools only return a ``wizard_state``
patch. The open wizard page of a web or Mac turn applies it and saves the
draft. A phone chat can run with no page open, so the server applies the patch
to the chat's draft when the tool ends.

Each save is one locked read, change and write of the current draft. It leaves
the setup to an open page that holds the edit lease, to a web or Mac turn, whose
fields wait in its page, and to a running submit. With no lease, the turn takes
the lease under ``PHONE_TURN_CLIENT_ID`` from its first save, so a page that
opens during the turn waits and then loads the whole setup. A phone may save
beside it: its save names a revision, so a stale one changes nothing.

A draft on a folder of the person's computer keeps its code: the turn does not
see that folder, and a run of the Mac app acts on it.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.orm import Session

from ..service_gateway.optimization.blackbox.repo_constraints import CONSTRAINTS_FILE
from ..storage.models import SetupDraftModel
from .errors import DomainError
from .phone_setup import (
    WIZARD_SCREEN_KEY,
    WIZARD_SESSION_KEY,
    check_phone_draft,
    keep_hidden_parts,
    merged_model,
    phone_draft_values,
)
from .routers.agent_tabs import _OPTIMIZER_CHOICES, draft_wizard_state, initial_wizard_state, lock_setup_draft_row
from .routers.setup_draft import (
    AGENT_SETUP_LEASE_SECONDS,
    PHONE_TURN_CLIENT_ID,
    _holder,
    keeps_own_setup,
    load_chat_setup_draft,
    save_chat_setup_draft,
)

logger = logging.getLogger(__name__)


def _is_text(value: Any) -> bool:
    """Tell whether a patch value is text."""
    return isinstance(value, str)


def _is_flag(value: Any) -> bool:
    """Tell whether a patch value is true or false."""
    return isinstance(value, bool)


def _is_limit(value: Any) -> bool:
    """Tell whether a patch value is a spending limit in cents, or ``None`` for no limit."""
    return value is None or (isinstance(value, int) and not isinstance(value, bool) and value > 0)


def _is_split(value: Any) -> bool:
    """Tell whether a patch value holds the three shares of a split."""
    shares = [value.get(name) for name in ("train", "val", "test")] if isinstance(value, dict) else [None]
    return all(isinstance(share, int | float) and not isinstance(share, bool) for share in shares)


# Patch field -> (part of the wizard state, its field, the check of its value). The checks are those of
# ``extractWizardPatch`` in frontend/src/features/agent-panel/hooks/use-wizard-state.tsx.
_PLAIN_FIELDS: dict[str, tuple[str, str, Callable[[Any], bool]]] = {
    "job_name": ("meta", "name", _is_text),
    "job_description": ("meta", "description", _is_text),
    "is_private": ("meta", "isPrivate", _is_flag),
    "task_objective": ("task", "objective", _is_text),
    "task_background": ("task", "background", _is_text),
    "data_mode": ("inputs", "mode", lambda value: value in ("single", "pairs")),
    "split_fractions": ("inputs", "split", _is_split),
    "shuffle": ("inputs", "shuffle", _is_flag),
    "optimizer_choice": ("optimizer", "choice", lambda value: value in _OPTIMIZER_CHOICES),
    "max_cost_cents": ("optimizer", "maxCostCents", _is_limit),
    "run_code": ("workspace", "runCode", _is_text),
    "metric_code": ("workspace", "metricCode", _is_text),
    "workspace_base": ("workspace", "filesBase", lambda value: _is_text(value) and value != ""),
}
# What a run of the Mac app executes in, writes to or deletes from the person's folder.
_FOLDER_CODE = frozenset(
    {"run_code", "metric_code", "ascent_toml", "workspace_files", "workspace_deleted", "workspace_base"}
)
_MODEL_FIELDS = {"model_config": "taskModel", "reflection_model_config": "reflectionModel"}
# The two files that every workspace has, with their own field (``writeWorkspaceFile`` in wizard-v2.ts).
_FIXED_FILES = {"run.py": "runCode", "metric.py": "metricCode"}
# What a tool tells the agent's next step. No page writes it to the setup.
_NOT_SETUP = frozenset(
    {"dataset_ready", "columns_configured", "model_configured", "dataset_columns", "screen_notes", "optimizer_name"}
)


def _patch_source(state: dict[str, Any], *, repository: str | None = None, branch: str | None = None) -> bool:
    """Apply a repository or a branch, as the web form's ``withRepository``, ``withBranch`` and ``withTaskPatch`` do.

    Args:
        state: The state, changed in place. Its parts are own copies.
        repository: The repository, or ``None`` for no change.
        branch: The branch, or ``None`` for no change.

    Returns:
        False for a local folder, which the agent cannot swap for a repository.
    """
    repo = dict(state["task"].get("repo") or {})
    if "localPath" in repo:
        return False

    def source() -> list[str]:
        """Name the tree that the run starts from."""
        return [str(repo.get(name) or "").strip() for name in ("repository", "branch", "commit")]

    before = source()
    if repository is not None and repository != repo.get("repository"):
        repo |= {"repository": repository, "branch": "", "commit": ""}
        if repo.get("createdBySkynet"):
            repo["createdBySkynet"] = False
    if branch is not None and (branch != (repo.get("branch") or "") or repo.get("commit")):
        repo |= {"branch": branch, "commit": ""}
    state["task"]["repo"] = repo
    workspace = state["workspace"]
    if before != source() and (workspace.get("files") or workspace.get("deleted")):
        # Each draft file is a whole copy from the old tree, so on another tree it would undo changes.
        workspace["files"] = {}
        workspace.pop("filesBase", None)
        workspace.pop("deleted", None)
    return True


def _write_file(workspace: dict[str, Any], path: str, text: str) -> None:
    """Write one draft file, as the web form's ``writeWorkspaceFile`` does.

    Args:
        workspace: The workspace part, changed in place.
        path: The file's path.
        text: The whole text.
    """
    if path in _FIXED_FILES:
        workspace[_FIXED_FILES[path]] = text
        return
    workspace["files"] = {**(workspace.get("files") or {}), path: text}
    # A written file is no longer deleted.
    if path in (workspace.get("deleted") or []):
        workspace["deleted"] = [other for other in workspace["deleted"] if other != path]


def _delete_files(workspace: dict[str, Any], paths: list[str]) -> None:
    """Take the agent's whole list of deleted files, as the web page does.

    Args:
        workspace: The workspace part, changed in place.
        paths: Every path that the agent's shell deleted.
    """
    workspace["deleted"] = list(paths)
    files = workspace.get("files") or {}
    left = {path: text for path, text in files.items() if path not in paths or path in _FIXED_FILES}
    if len(left) != len(files):
        workspace["files"] = left


def _apply_key(state: dict[str, Any], patch: Mapping[str, Any], key: str) -> bool:
    """Apply one key of a patch.

    Args:
        state: The state, changed in place. Its parts are own copies.
        patch: The whole patch.
        key: The key.

    Returns:
        False when the server cannot save this key or its value.
    """
    value, optimizer, workspace = patch[key], state["optimizer"], state["workspace"]
    if key in _FOLDER_CODE and "localPath" in (state["task"].get("repo") or {}):
        return False
    if key == "repository":
        return _is_text(value) and value != "" and _patch_source(state, repository=value)
    if key == "repo_branch":
        return _is_text(value) and _patch_source(state, branch=value)
    if key in _MODEL_FIELDS:
        if not isinstance(value, dict) or not _is_text(value.get("name")) or not value["name"]:
            return False
        slot = _MODEL_FIELDS[key]
        optimizer[slot] = merged_model(optimizer.get(slot), value)
        follows = {"taskModel": False, "reflectionModel": False, **(optimizer.get("followsDefaults") or {})}
        optimizer["followsDefaults"] = {**follows, slot: False}
        return True
    if key == "ascent_toml" and _is_text(value):
        _write_file(workspace, CONSTRAINTS_FILE, value)
        return True
    if key == "workspace_files" and isinstance(value, dict):
        texts = {path: text for path, text in value.items() if _is_text(text)}
        for path, text in texts.items():
            _write_file(workspace, path, text)
        return len(texts) == len(value)
    if key == "workspace_deleted" and isinstance(value, list) and all(map(_is_text, value)):
        _delete_files(workspace, value)
        return True
    # A staged sample's metric belongs to the retired program runs.
    if key not in _PLAIN_FIELDS or (key == "metric_code" and "staged_dataset_id" in patch):
        return False
    part, field, fits = _PLAIN_FIELDS[key]
    if not fits(value):
        return False
    state[part][field] = value
    return True


def apply_wizard_patch(
    state: Mapping[str, Any], patch: Mapping[str, Any]
) -> tuple[dict[str, Any], list[str], list[str]]:
    """Apply an agent's patch to a wizard state, as the pulse handler of ``use-unified-wizard.tsx`` does.

    ``contracts/run-setup/agent-patch.json`` tests both. Two differences are on
    purpose: a model that keeps its name also keeps its payment and its other
    settings, where the page starts a new config on credit; and the code of a
    draft on a local folder does not change.

    The page needs the rows of a dataset to set its columns, and the server
    does not load them here. Such a key is named, not lost.

    Args:
        state: The draft's wizard state.
        patch: The ``wizard_state`` patch of a tool result.

    Returns:
        The new state, the patch keys that it now holds, and the setup keys that were not saved.
    """
    parts = ("task", "inputs", "optimizer", "workspace", "meta")
    new = {**state, **{part: dict(state.get(part) or {}) for part in parts}}
    fields: list[str] = []
    skipped: list[str] = []
    # A branch belongs to the repository of the same patch, so it goes last (``branchLast``).
    for key in sorted(patch, key=lambda name: name == "repo_branch"):
        if key not in _NOT_SETUP:
            (fields if _apply_key(new, patch, key) else skipped).append(key)
    return new, fields, skipped


def deleted_setup_revision(job_store: Any, username: str, conversation_id: str) -> int:
    """Read the revision of the last delete of a chat's draft, to see a later submit.

    Args:
        job_store: The store whose engine holds the drafts.
        username: The chat's owner.
        conversation_id: The chat.

    Returns:
        The revision, or 0 when no draft was deleted.
    """
    with Session(job_store.engine) as session:
        row = session.get(SetupDraftModel, (username, conversation_id))
        return row.deleted_revision or 0 if row is not None else 0


def save_turn_patch(
    job_store: Any, username: str, conversation_id: str, patch: Mapping[str, Any], *, deleted_before: int, lease: bool
) -> tuple[dict[str, Any] | None, bool]:
    """Apply one tool's patch to the chat's stored draft.

    Args:
        job_store: The store that holds the drafts and the storage budget.
        username: The person whose phone runs the turn.
        conversation_id: The chat.
        patch: The ``wizard_state`` patch of the tool's result.
        deleted_before: :func:`deleted_setup_revision` at the turn's start.
        lease: Whether the turn may take a free edit lease.

    Returns:
        ``{"revision", "fields"}`` of the draft, with ``skipped`` for the setup
        keys that the server did not save; or ``None`` when an open page, a
        web or Mac turn or a submit has the setup, the setup became a run in
        this turn, or the patch has no setup key. Then whether the turn holds
        the agent's lease.

    Raises:
        DomainError: 404 when the person does not own the chat. Any other
            refusal of the save names all setup keys in ``skipped``.
    """
    with Session(job_store.engine) as session:
        lock_setup_draft_row(session, username, conversation_id)
        row = session.get(SetupDraftModel, (username, conversation_id))
        assert row is not None
        now = datetime.now(UTC)
        holder = _holder(row, now)
        if keeps_own_setup(holder):
            return None, False
        if row.deleted and (row.deleted_revision or 0) > deleted_before:
            return None, False
        previous = load_chat_setup_draft(session, username, conversation_id)
        stored = (previous or {}).get("values") or {}
        state, fields, skipped = apply_wizard_patch(draft_wizard_state(previous) or initial_wizard_state(), patch)
        unsaved = {"skipped": skipped} if skipped else {}
        if not fields:
            return ({"revision": row.revision, "fields": [], **unsaved} if skipped else None), False
        kept = json.dumps({"account": username.strip().lower(), "state": state}, separators=(",", ":"))
        values = phone_draft_values({WIZARD_SCREEN_KEY: "task", **stored, WIZARD_SESSION_KEY: kept})
        draft = {
            "left_at": int(time.time() * 1000),
            "values": keep_hidden_parts(values, stored),
            "chat": (previous or {}).get("chat"),
            "staged_dataset_id": (previous or {}).get("staged_dataset_id"),
        }
        current = row.revision
        try:
            check_phone_draft(values, stored, agent_save=True)
            revision = save_chat_setup_draft(session, username, conversation_id, draft, job_store=job_store)
        except DomainError as error:
            if error.status_code == 404:
                raise
            logger.info("The setup patch of a phone turn was not saved: %s", error.code)
            session.rollback()
            return {"revision": current, "fields": [], "skipped": [*fields, *skipped]}, False
        held = lease and holder in (None, PHONE_TURN_CLIENT_ID)
        if held:
            row.lock_client_id = PHONE_TURN_CLIENT_ID
            row.lock_expires_at = now + timedelta(seconds=AGENT_SETUP_LEASE_SECONDS)
        session.commit()
    return {"revision": revision, "fields": fields, **unsaved}, held
