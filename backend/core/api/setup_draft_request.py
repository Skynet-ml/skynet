"""Review a chat's run setup and start its run on the server (SKY-1718). [INTERNAL]

The browser turns the wizard state into a run request with ``repoRunRequest``
(``frontend/src/features/submit/lib/repo-run.ts``). This module does the same
for a client that has no wizard, such as the phone. ``run_request_body`` is the
Python copy of that mapping. Both read the fixtures in ``contracts/run-setup/``,
so a change to one of them fails a test until the other one follows.

The mapping fails closed. It knows each field of a draft (``DRAFT_FIELDS``). A
draft with a field, a value or a feature that it does not support is refused
whole, and no run starts from a part of it.

A submit names the revision that the person reviewed. It takes the draft's
edit lease in the same statement that checks this revision, so one draft makes
one run. The run's dedup key holds the chat, the client's ``Idempotency-Key``
and the choices of the body, so a repeat finds the first run also after the
draft is deleted.
"""

from __future__ import annotations

import ast
import json
import logging
import math
import re
import threading
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from fastapi import APIRouter, Depends, Header
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, model_validator
from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from ..billing.budget_amounts import MAX_CENTS
from ..billing.byok_vault import ProviderKeyVault
from ..billing.operation_pricing import json_fingerprint
from ..billing.provider_routing import provider_body
from ..billing.service import StripeBillingService
from ..config import settings
from ..connectors import repo_hosts
from ..connectors.credentials import connector_secret
from ..connectors.saved_secrets import SavedSecretStore, SavedSecretView
from ..connectors.transport import SecondaryLimitError
from ..connectors.vault import ConnectorVault
from ..constants import TOKEN_SOURCE_BYOK, TOKEN_SOURCE_MANAGED
from ..models import BlackboxRunRequest, OptimizationSubmissionResponse
from ..models.blackbox import REPO_COMMIT_PATTERN, REPO_NAME_PATTERN, REPO_PATH_PATTERN, secret_host_matches
from ..models.common import ModelConfig
from ..sandbox.bridge import default_provider, offered_providers
from ..service_gateway.optimization.blackbox.repo_constraints import (
    CONSTRAINTS_FILE,
    ConstraintsError,
    parse_constraints,
)
from ..service_gateway.optimization.blackbox.service import engine_catalog
from ..service_gateway.optimization.unified.metric_model import (
    MetricLLMScan,
    metric_declaration_unsafe,
    scan_metric_llm,
)
from ..storage.models import JobModel
from .auth import AuthenticatedUser, get_authenticated_user
from .errors import DomainError
from .model_billing import routes_through_openrouter
from .phone_setup import WIZARD_SESSION_KEY
from .routers.agent_tabs import missing_launch_fields
from .routers.connectors import GITHUB_FILE_MAX_BYTES
from .routers.models import call_hold_cents
from .routers.setup_draft import (
    CLIENT_ID_MAX_LENGTH,
    CLIENT_ID_PATTERN,
    SUBMIT_CLIENT_PREFIX,
    SUBMIT_LEASE_SECONDS,
    ConversationQuery,
    _own_chat,
    _storable,
    claim_setup_submit,
    finish_setup_submit,
    load_chat_setup_draft,
    renew_setup_submit,
)
from .routers.submissions import _enforce_byok_connections, _existing_submission_response, submit_repo_payload
from .run_refusal import failure_reason, run_refused

logger = logging.getLogger(__name__)

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]
SetupModelRole = Literal["reflection_model", "metric_model"]

_METRIC_FILE = "metric.py"
_NUMBER = (int, float)
# Each field that a wizard draft can hold, with the types of its value.
# ``contracts/run-setup/draft-fields.json`` holds the same names, and a
# TypeScript test keeps that file equal to the wizard's own types.
DRAFT_FIELDS: dict[str, dict[str, type | tuple[type, ...]]] = {
    "state": {
        "step": str,
        "furthestStep": str,
        "level": str,
        "task": dict,
        "inputs": dict,
        "optimizer": dict,
        "workspace": dict,
        "meta": dict,
    },
    "task": {"objective": str, "background": str, "repo": dict, "repoQuery": str, "needsData": bool},
    "repo": {
        "provider": str,
        "repository": str,
        "branch": str,
        "commit": str,
        "editablePaths": list,
        "setupCommand": str,
        "createdBySkynet": bool,
        "secrets": list,
        "localPath": str,
        "envClashes": list,
        "envChoices": dict,
    },
    "inputs": {
        "mode": str,
        "cases": list,
        "stagedDatasetId": str,
        "sourceDatasetId": str,
        "datasetLabel": str,
        "columns": list,
        "sampleRows": list,
        "rowCount": _NUMBER,
        "inputFields": list,
        "expectedField": str,
        "split": dict,
        "shuffle": bool,
        "rationale": str,
    },
    "optimizer": {
        "choice": str,
        "taskModel": dict,
        "reflectionModel": dict,
        "followsDefaults": dict,
        "extraReflectionModels": list,
        "budget": dict,
        "maxCostCents": _NUMBER,
        "budgetUncapped": bool,
        "budgetUncappedForced": bool,
        "limitSet": bool,
        "proposer": dict,
        "shinka": dict,
        "sandboxProvider": str,
    },
    "workspace": {
        "runCode": str,
        "metricCode": str,
        "metricModel": dict,
        "metricCli": dict,
        "files": dict,
        "filesBase": str,
        "deleted": list,
        "metricTimeoutSeconds": _NUMBER,
    },
    "meta": {"name": str, "description": str, "isPrivate": bool, "tokenSource": str},
}
# The keys of the draft's ``budget``: the retired stop score is dropped, as in the browser (SKY-691).
_BUDGET_FIELDS = frozenset({"max_scorer_runs", "max_iterations", "stop_at_score"})
# ShinkaEvolve has settings that this mapping does not carry.
_ENGINES = ("auto", "gepa", "best_of_n", "autoresearch")
_REPO_PROVIDERS = ("github", "gitlab")
# ``REMOVED_PROPOSER_FIELDS`` in frontend/src/features/submit/lib/clone-payload.ts.
_REMOVED_PROPOSER_FIELDS = frozenset(
    {"max_tool_calls", "max_no_eval_seconds", "host_cli", "host_cli_auto", "host_permission"}
)
_CREDENTIAL_EXTRAS = frozenset({"api_key", "api_base", "base_url", "economy_mode"})

# JavaScript's ``trim`` set. Python's ``strip`` differs: it keeps U+FEFF and removes U+001C to U+001F and U+0085.
_JS_SPACE = "\t\n\v\f\r \u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
_LINE = r"[^\n\r\u2028\u2029]"
_TABLE_HEADER = re.compile(rf"\s*\[([^\[\]]+)\]\s*(?:#{_LINE}*)?\Z")
_QUOTED = re.compile(rf'"({_LINE}*)"\Z')
_SERVICE_URL = re.compile(r"""\s*url\s*=\s*["']([^"']+)["']""")
_PLACEHOLDER = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
_HOST = re.compile(r"[a-z0-9.-]+\Z")
_STRINGS_AND_COMMENTS = re.compile(
    r"'''[\s\S]*?'''"
    r'|"""[\s\S]*?"""'
    rf"|'(?:\\{_LINE}|[^'\\])*'"
    rf'|"(?:\\{_LINE}|[^"\\])*"'
    r"|#[^\n]*"
)
# The bound keeps many open parentheses in a repository's file from costing quadratic time.
_OPENASCENT_IMPORT = re.compile(r"from\s+openascent\s+import\s+(\([^)]{0,10000}\)|[^\n;]+)")
_MODULE_HEADER = re.compile(
    r"(?:(?:[ \t]*#[^\n]*|[ \t]*)\n)*"
    r"""(?:(?:\"\"\"[\s\S]*?\"\"\"|'''[\s\S]*?''')[ \t]*\n)?"""
    r"(?:(?:[ \t]*#[^\n]*|[ \t]*|from __future__ import (?:\([^)]*\)|[^\n]+))\n)*"
)


def _trim(value: Any) -> str:
    """Trim a string as JavaScript's ``trim`` does.

    Args:
        value: A draft value.

    Returns:
        The trimmed text, or "" for anything but a string.
    """
    return value.strip(_JS_SPACE) if isinstance(value, str) else ""


def read_wizard_state(draft: Mapping[str, Any] | None, username: str) -> dict[str, Any] | None:
    """Read the wizard state of a stored draft, as the browser's ``decodeWizardSession`` does.

    Args:
        draft: The draft as ``load_chat_setup_draft`` gives it, or ``None``.
        username: The caller; a setup kept for another account does not count.

    Returns:
        The state, or ``None`` when the draft holds no setup of this account.
    """
    raw = ((draft or {}).get("values") or {}).get(WIZARD_SESSION_KEY)
    if not isinstance(raw, str):
        return None
    try:
        kept = json.loads(raw)
        # The stored text can escape a NUL, a lone surrogate or a number with no finite value, which no run can hold.
        usable = _storable(kept)
    except (ValueError, RecursionError):
        return None
    if not usable or not isinstance(kept, dict) or not isinstance(kept.get("state"), dict):
        return None
    if _trim(kept.get("account")).lower() != username.strip().lower():
        return None
    return kept["state"]


def _known_part(value: Any, part: str, unsupported: list[str]) -> dict[str, Any]:
    """Keep the fields of one part of a draft that the mapping knows, and name the others.

    Args:
        value: The part as the draft holds it.
        part: The part's name in ``DRAFT_FIELDS``.
        unsupported: Gets the name of each unknown field and of each field with a wrong type.

    Returns:
        The known fields that hold a value of the right type. A null field is left out.
    """
    known: dict[str, Any] = {}
    prefix = "" if part == "state" else f"{part}."
    for name, item in (value or {}).items():
        if item is None:
            continue
        types = DRAFT_FIELDS[part].get(name)
        number = types is _NUMBER and isinstance(item, bool)
        if types is None or number or not isinstance(item, types):
            unsupported.append(f"{prefix}{name}"[:100])
        else:
            known[name] = item
    return known


def clean_state(raw: Mapping[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Check a wizard state against what the mapping supports.

    Args:
        raw: The state as the draft holds it.

    Returns:
        A copy with only known fields of the right type, and the parts that the
        server cannot submit. The copy is safe to show also when there are such parts.
    """
    unsupported: list[str] = []
    state = _known_part(raw, "state", unsupported)
    for part in ("task", "inputs", "optimizer", "workspace", "meta"):
        state[part] = _known_part(state.get(part), part, unsupported)
    repo = _known_part(state["task"].get("repo"), "repo", unsupported)
    state["task"]["repo"] = repo
    optimizer, workspace, inputs = state["optimizer"], state["workspace"], state["inputs"]

    def refuse(part: str, refused: Any) -> None:
        """Name one unsupported part.

        Args:
            part: The part's name.
            refused: Whether the draft uses it.
        """
        if refused:
            unsupported.append(part)

    for owner, name, kind in (
        (repo, "editablePaths", str),
        (inputs, "inputFields", str),
        (inputs, "cases", dict),
        (workspace, "deleted", str),
    ):
        if not all(isinstance(item, kind) for item in owner.get(name, [])):
            unsupported.append(name)
            owner[name] = []
    if not all(isinstance(text, str) for text in workspace.get("files", {}).values()):
        unsupported.append("workspace.files")
        workspace["files"] = {}
    split = inputs.get("split")
    if split is not None and not (
        set(split) == {"train", "val", "test"}
        and all(isinstance(share, _NUMBER) and not isinstance(share, bool) for share in split.values())
    ):
        unsupported.append("inputs.split")
        del inputs["split"]
    for owner, name in ((optimizer, "reflectionModel"), (optimizer, "taskModel"), (workspace, "metricModel")):
        config = owner.get(name)
        if config is not None and not (
            isinstance(config.get("name"), str) and isinstance(config.get("extra") or {}, dict)
        ):
            unsupported.append(name)
            del owner[name]
    # The setup runs on a computer that this server is not, or needs something that only the browser holds.
    refuse("local_mode", settings.local_mode)
    refuse("local_folder", "localPath" in repo)
    refuse("typed_secrets", repo.get("secrets"))
    refuse("repo_provider", repo.get("provider", "github") not in _REPO_PROVIDERS)
    refuse("subscription_cli", optimizer.get("proposer", {}).get("subscription_cli"))
    refuse("engine", optimizer.get("choice") not in _ENGINES)
    refuse("inputs.mode", inputs.get("mode", "single") not in ("single", "pairs"))
    refuse("optimizer.budget", set(optimizer.get("budget", {})) - _BUDGET_FIELDS)
    # The browser drops these for a hosted repository. Here a dropped part refuses the setup.
    refuse("deleted_files", set(workspace.get("deleted", [])) - set(workspace.get("files", {})))
    return state, list(dict.fromkeys(unsupported))


def _parses(code: str) -> bool:
    """Tell whether Python can read the metric.

    Args:
        code: The metric text.

    Returns:
        False for text that does not parse.
    """
    try:
        ast.parse(code)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return False
    return True


def _scan(code: str) -> MetricLLMScan | None:
    """Scan the metric's ``llm`` calls.

    Args:
        code: The metric text.

    Returns:
        The scan, or ``None`` when the text does not parse.
    """
    try:
        return scan_metric_llm(code) if _parses(code) else None
    except RecursionError:
        return None


def stored_metric_model(stored: dict[str, Any] | None, code: str) -> dict[str, Any] | None:
    """Keep a stored metric model by the rule of the browser's ``storedMetricModel``.

    Args:
        stored: The draft's ``metricModel``.
        code: The metric text.

    Returns:
        The model when the code names exactly it or cannot be read, else ``None``.
    """
    if not stored:
        return None
    scan = _scan(code)
    if scan is None:
        return stored
    return stored if scan.uses_llm and scan.names == {stored["name"]} else None


def declared_metric_model(code: str, reflection_name: str) -> str | None:
    """Name the model that the metric's calls use, as ``declaredMetricModel`` does.

    Args:
        code: The metric text.
        reflection_name: The reflection model, which a call with no ``model=`` uses.

    Returns:
        The one name that the calls declare, or ``None``.
    """
    scan = _scan(code)
    if scan is None or len(scan.names) != 1 or metric_declaration_unsafe(scan, reflection_name):
        return None
    return next(iter(scan.names))


def with_scorer_imports(code: str) -> str:
    """Add the import of the metric's helpers, as the browser's ``withScorerImports`` does.

    Args:
        code: The repository's ``metric.py``.

    Returns:
        The text, with ``from openascent import ...`` when it calls a helper that it does not import.
    """
    executable = _STRINGS_AND_COMMENTS.sub(" ", code)
    imports = ",".join(_OPENASCENT_IMPORT.findall(executable))
    missing = [
        name
        for name in ("llm", "Image")
        if re.search(rf"(?<![A-Za-z0-9_.]){name}\s*\(", executable)
        and not re.search(rf"(?a:\b){name}(?a:\b)(?!\s+as\s)", imports)
        and not re.search(rf"(?a:\b)(?:def|class)\s+{name}(?a:\b)|(?a:\b){name}\s*=", executable)
    ]
    if not missing or "*" in imports:
        return code
    match = _MODULE_HEADER.match(code)
    header = match.group() if match else ""
    return f"{header}from openascent import {', '.join(missing)}\n\n{code[len(header) :]}"


def _service_host(url: str) -> str:
    """Return the host of a service url, or "" for a url that readers can take for different hosts.

    Args:
        url: The ``url`` value of an ``ascent.toml`` service.

    Returns:
        The lower-case host without a trailing dot.
    """
    if "\\" in url or any(char.isspace() or ord(char) < 32 for char in url):
        return ""
    try:
        parts = urlsplit(url)
        # An invalid port makes the browser refuse the whole url.
        _ = parts.port
        host = (parts.hostname or "").removesuffix(".").lower()
    except ValueError:
        return ""
    return host if _HOST.match(host) else ""


def service_secret_hosts(toml: str) -> dict[str, str]:
    """List the ``${NAME}`` secrets of ``[services.<name>]``, as the browser's ``serviceSecretHosts`` does.

    Args:
        toml: The ``ascent.toml`` text.

    Returns:
        Each secret name with the one host that gets it. A service with no valid url adds none.
    """
    services: dict[str, dict[str, Any]] = {}
    current: dict[str, Any] | None = None
    own = False
    for line in toml.split("\n"):
        if _trim(line).startswith("#"):
            continue
        header = _TABLE_HEADER.match(line)
        if header:
            parts = [_QUOTED.sub(r"\1", _trim(part)) for part in header.group(1).split(".")]
            current = None
            if parts[0] == "services" and len(parts) > 1 and parts[1]:
                current = services.setdefault(parts[1], {"url": None, "names": []})
                own = len(parts) == 2
            continue
        if current is None:
            continue
        url = _SERVICE_URL.match(line) if own else None
        if url:
            current["url"] = url.group(1)
        current["names"] += _PLACEHOLDER.findall(line)
    hosts: dict[str, str] = {}
    for service in services.values():
        host = _service_host(service["url"]) if service["url"] else ""
        if host:
            hosts.update(dict.fromkeys(service["names"], host))
    return hosts


def _approved_host(host: str, allowed: Sequence[str]) -> str | None:
    """Find the approved entry of a saved secret that covers a host; an exact entry wins.

    Args:
        host: The host that gets the secret.
        allowed: The hosts that the person approved.

    Returns:
        The entry, or ``None``.
    """
    if host in allowed:
        return host
    return next((entry for entry in allowed if secret_host_matches(host, entry)), None)


def _saved_service_secrets(toml: str, saved: Sequence[SavedSecretView]) -> list[dict[str, Any]]:
    """Name by id the saved secrets that the draft's services need, as ``savedServiceSecrets`` does.

    Args:
        toml: The draft's ``ascent.toml`` text.
        saved: The saved secrets that the person chose.

    Returns:
        One request entry for each secret whose approved hosts cover its service.
    """
    by_name = {secret.name: secret for secret in saved}
    entries: list[dict[str, Any]] = []
    for name, host in service_secret_hosts(toml).items():
        secret = by_name.get(name)
        approved = _approved_host(host, secret.allowed_hosts) if secret is not None else None
        if secret is not None and approved is not None:
            entries.append({"name": name, "saved_secret_id": secret.id, "allowed_hosts": [approved]})
    return entries


def _request_model(config: Mapping[str, Any]) -> dict[str, Any]:
    """Reduce a model config to what a submit may carry, as the browser's ``prepareModelConfig`` does.

    Args:
        config: The draft's config with its payment source.

    Returns:
        The config with no credential or endpoint. Economy stays only on a managed model.
    """
    source = config.get("token_source") or TOKEN_SOURCE_MANAGED
    extra = {name: value for name, value in (config.get("extra") or {}).items() if name not in _CREDENTIAL_EXTRAS}
    if config.get("economy_mode") and _trim(config.get("name")) and source == TOKEN_SOURCE_MANAGED:
        extra["economy_mode"] = True
    dropped = {"base_url", "economy_mode", "extra", "token_source", "byok_provider"}
    prepared = {name: value for name, value in config.items() if name not in dropped}
    prepared["token_source"] = source
    if source == TOKEN_SOURCE_BYOK and config.get("byok_provider") is not None:
        prepared["byok_provider"] = config["byok_provider"]
    if extra:
        prepared["extra"] = extra
    return prepared


def _run_token_source(state: Mapping[str, Any]) -> str:
    """Collapse the payment sources of the models as the browser's ``aggregateTokenSource`` does.

    The wizard counts the task model too, which a repository run does not send.
    Each sent model names its own source, and the submit computes this value
    again from those, so it never moves a model from a key to credit.

    Args:
        state: The clean state with its payments and metric.

    Returns:
        ``byok`` when each model uses a key, else ``managed``.
    """
    optimizer, workspace = state["optimizer"], state["workspace"]
    task, reflection = optimizer.get("taskModel"), optimizer["reflectionModel"]
    code = workspace.get("metricCode", "")
    models = [task, reflection]
    scan = _scan(code)
    if scan is None or scan.uses_llm:
        name = declared_metric_model(code, reflection["name"])
        role = next((model for model in (task, reflection) if model and model["name"] == name), None)
        derived = (role or {**reflection, "name": name}) if name else reflection
        models.append(stored_metric_model(workspace.get("metricModel"), code) or derived)
    named = [model for model in models if model and _trim(model["name"])]
    paid_by_key = bool(named) and all(model.get("token_source") == TOKEN_SOURCE_BYOK for model in named)
    return TOKEN_SOURCE_BYOK if paid_by_key else TOKEN_SOURCE_MANAGED


def _normalized_split(split: Mapping[str, Any]) -> dict[str, Any]:
    """Scale a split to the sum 1, as the browser's ``normalizedSplit`` does.

    Args:
        split: The draft's train, val and test shares.

    Returns:
        The scaled split. A split with the sum 1 or 0 stays as it is.
    """
    total = split["train"] + split["val"] + split["test"]
    if total <= 0 or abs(total - 1) < 1e-9:
        return dict(split)
    return {name: split[name] / total for name in ("train", "val", "test")}


def _data_fields(state: Mapping[str, Any]) -> dict[str, Any]:
    """Build the request's dataset fields.

    Args:
        state: The clean state.

    Returns:
        The inline cases, else the staged or the library dataset with its columns, and the split.
    """
    inputs = state["inputs"]
    if not state["task"].get("needsData"):
        return {}
    fields: dict[str, Any] = {}
    columns = {"input_fields": inputs.get("inputFields", []), "expected_field": inputs.get("expectedField")}
    if inputs.get("cases"):
        fields["cases"] = inputs["cases"]
    elif inputs.get("stagedDatasetId"):
        fields |= {"staged_dataset_id": inputs["stagedDatasetId"], **columns}
    elif inputs.get("sourceDatasetId"):
        fields |= {"source_dataset_id": inputs["sourceDatasetId"], **columns}
    if inputs.get("mode") == "pairs" and "split" in inputs:
        fields["split"] = _normalized_split(inputs["split"])
    return fields


def run_request_body(
    state: Mapping[str, Any],
    *,
    username: str,
    max_cost_cents: int,
    saved_secrets: Sequence[SavedSecretView],
    metric_command: Sequence[str] | None,
    sandbox_provider: str | None,
) -> dict[str, Any]:
    """Build the run request of a setup, equal to the browser's ``repoRunRequest``.

    Keep the two in step: ``contracts/run-setup/cases.json`` tests both.

    Args:
        state: A state from :func:`clean_state` with no unsupported part and
            no missing field, with its payments and the repository's metric.
        username: The account that owns the run.
        max_cost_cents: The spending limit that the person chose.
        saved_secrets: The saved secrets that the person chose.
        metric_command: The ``[metric] entry`` command of the contract, or ``None``.
        sandbox_provider: The offered sandbox provider that the run uses.

    Returns:
        The JSON body of ``POST /blackbox/run``.
    """
    task, optimizer, workspace, meta = state["task"], state["optimizer"], state["workspace"], state["meta"]
    repo = task["repo"]
    code = workspace.get("metricCode", "")
    scorer: dict[str, Any] = {"kind": "python"}
    if metric_command:
        scorer["command_metric"] = True
    else:
        scorer["metric_code"] = code
        metric_model = stored_metric_model(workspace.get("metricModel"), code)
        if metric_model is not None and _trim(metric_model["name"]):
            scorer["model"] = _request_model(metric_model)
    if "metricTimeoutSeconds" in workspace:
        scorer["timeout_seconds"] = workspace["metricTimeoutSeconds"]
    files = workspace.get("files", {})
    # An empty ascent.toml would replace the repository's own file, so it is not sent.
    drafts = {path: text for path, text in files.items() if path != CONSTRAINTS_FILE or _trim(text)}
    source: dict[str, Any] = {
        "provider": repo.get("provider", "github"),
        "repository": _trim(repo.get("repository")),
        "branch": _trim(repo.get("branch")) or None,
        "commit": _trim(repo.get("commit")) or None,
        "editable_paths": [path for path in map(_trim, repo.get("editablePaths", [])) if path],
    }
    if repo.get("createdBySkynet"):
        source["created_by_skynet"] = True
    if drafts:
        source["draft_files"] = drafts
    if secrets := _saved_service_secrets(files.get(CONSTRAINTS_FILE, ""), saved_secrets):
        source["secrets"] = secrets
    if drafts and workspace.get("filesBase"):
        source["draft_base"] = workspace["filesBase"]
    choice = optimizer["choice"]
    body: dict[str, Any] = {
        "username": username,
        "objective": _trim(task.get("objective")),
        "background": _trim(task.get("background")) or None,
        "recipe": "repo",
        "scorer": scorer,
        **_data_fields(state),
        "budget": {name: value for name, value in optimizer.get("budget", {}).items() if name != "stop_at_score"},
        "strategy": {"mode": "auto"} if choice == "auto" else {"mode": "single", "engine": choice},
        "proposer": {
            name: value for name, value in optimizer.get("proposer", {}).items() if name not in _REMOVED_PROPOSER_FIELDS
        },
        "target": {"kind": "repo", "repo": source, "setup_command": _trim(repo.get("setupCommand")) or None},
        "task_model_config": None,
        "reflection_model_config": _request_model(optimizer["reflectionModel"]),
        "extra_reflection_model_configs": [],
        "shinka": None,
        "token_source": _run_token_source(state),
        "max_cost_cents": max_cost_cents,
    }
    for name in ("name", "description"):
        if text := _trim(meta.get(name)):
            body[name] = text
    if "isPrivate" in meta:
        body["is_private"] = meta["isPrivate"]
    if sandbox_provider:
        body["sandbox_provider"] = sandbox_provider
    return body


@dataclass
class RunSetup:
    """One draft with the files that the browser reads from the repository beside it."""

    state: dict[str, Any]
    unsupported: list[str]
    missing: list[str] = field(default_factory=list)
    metric_command: list[str] | None = None
    metric_source: Literal["draft", "repository"] | None = None
    repository_error: DomainError | None = None

    @property
    def repository_blocks(self) -> bool:
        """Tell whether the host's error stops the run, as the browser's ``repoCheckRefused`` does.

        An error that is no clear answer stops only a run whose metric it hides.
        The run's own setup check reads the repository again.
        """
        if self.repository_error is None:
            return False
        return _is_refusal(self.repository_error) or "metric_code" in self.missing


def _is_refusal(error: DomainError) -> bool:
    """Tell whether the host says that the repository is missing or that Skynet may not read it.

    Args:
        error: The host's error.

    Returns:
        False for a rate limit, an outage or a problem of the connection.
    """
    # The host's secondary rate limit has the code of a refusal.
    return error.code in ("connectors.not_found", "connectors.rejected") and not isinstance(error, SecondaryLimitError)


def _repository_reader(engine: Engine, username: str, repo: Mapping[str, Any]) -> Callable[[str], str | None]:
    """Check the repository as the browser does, and build a reader of one file at the ref that the run starts from.

    Args:
        engine: The engine that holds the connector vault.
        username: The caller, whose own connection reads the repository.
        repo: The clean repository draft.

    Returns:
        A function that gives a file's text, "" for a missing file and ``None``
        for a file that is not readable text. It raises the host's ``DomainError``.

    Raises:
        DomainError: When the host refuses the repository, or the caller's connection does not work.
    """
    provider = repo.get("provider", "github")
    host, repository = repo_hosts.host(provider), _trim(repo.get("repository"))
    secret = None
    try:
        secret = connector_secret(ConnectorVault(engine), username, provider)
    except DomainError as error:
        # An expired link must ask for a reconnect: an anonymous read would hide a private repository.
        if error.code != "connectors.not_connected":
            raise
    token = secret.access_token if secret is not None else None
    try:
        # The host lists the branches only of a repository that exists and that Skynet can read.
        if provider == "github":
            host.list_branches(token, repository)
        elif secret is not None:
            host.list_branches(secret, repository)
    except DomainError as error:
        if _is_refusal(error):
            raise
    ref = _trim(repo.get("commit")) or _trim(repo.get("branch"))

    def read(path: str) -> str | None:
        """Read one file.

        Args:
            path: The path from the repository root.

        Returns:
            The text, "" or ``None`` as the builder describes.
        """
        found = host.read_repo_file(token, repository, ref, path, GITHUB_FILE_MAX_BYTES)
        return "" if found["missing"] else found["text"]

    return read


def _inputs_missing(state: Mapping[str, Any]) -> list[str]:
    """List what the inputs still lack, by the rules of the browser's ``inputsIssue``.

    Args:
        state: The clean state.

    Returns:
        The field names; empty for a run that needs no data.
    """
    inputs = state["inputs"]
    if "mode" not in inputs:
        return ["data_mode"]
    if not state["task"].get("needsData"):
        return []
    count, columns = _row_count(inputs), inputs.get("inputFields", [])
    missing = []
    if inputs["mode"] == "single":
        if count != 1:
            missing.append("dataset")
        if not columns:
            missing.append("input_fields")
        return missing
    if count < 2:
        missing.append("dataset")
    if not [name for name in columns if name != inputs.get("expectedField")]:
        missing.append("input_fields")
    if "split" not in inputs or math.floor(sum(inputs["split"].values()) * 100 + 0.5) != 100:
        missing.append("split")
    return missing


def _row_count(inputs: Mapping[str, Any]) -> int | float:
    """Count the rows of the inputs, as the browser's ``inputsRowCount`` does.

    Args:
        inputs: The clean inputs.

    Returns:
        The number of cases, or the stored count of a dataset that the draft names by id.
    """
    if inputs.get("cases"):
        return len(inputs["cases"])
    return inputs.get("rowCount", 0) if inputs.get("stagedDatasetId") or inputs.get("sourceDatasetId") else 0


def load_run_setup(
    raw: Mapping[str, Any], read_file: Callable[[Mapping[str, Any]], Callable[[str], str | None]]
) -> RunSetup:
    """Complete a draft as the open wizard does, and list what stops its run.

    The repository's own ``ascent.toml`` counts when the draft has none, and its
    ``metric.py`` fills an empty metric, so the answer is that of the web start slider.

    Args:
        raw: The wizard state as the draft holds it.
        read_file: Builds the file reader of a repository draft.

    Returns:
        The setup. ``repository_error`` holds the host's error when a file could not be read.
    """
    state, unsupported = clean_state(raw)
    setup = RunSetup(state=state, unsupported=unsupported)
    workspace, repo = state["workspace"], state["task"]["repo"]
    contract = workspace.get("files", {}).get(CONSTRAINTS_FILE, "")
    own_contract = bool(_trim(contract))
    has_metric = bool(_trim(workspace.get("metricCode")))
    # ``missing_launch_fields`` trims as Python does; a text that is blank in the browser must be blank there too.
    for owner, name in ((state["task"], "objective"), (repo, "repository"), (workspace, "metricCode")):
        if name in owner and not _trim(owner[name]):
            owner[name] = ""
    setup.metric_source = "draft" if has_metric else None
    invalid = _repository_issues(repo)
    read: Callable[[str], str | None] | None = None
    # An unsupported draft never runs, so it costs no request to the repository host.
    if not unsupported and not invalid:
        try:
            read = read_file(repo)
        except DomainError as error:
            setup.repository_error = error

    def text_of(path: str) -> str:
        """Read one file. An unreadable one counts as empty, as in the browser, and its error is kept."""
        try:
            return (read(path) if read is not None else None) or ""
        except DomainError as error:
            setup.repository_error = error
            return ""

    repo_contract = "" if own_contract else text_of(CONSTRAINTS_FILE)
    command, valid = _metric_command(contract if own_contract else repo_contract)
    if not command and not has_metric:
        workspace["metricCode"] = with_scorer_imports(text_of(_METRIC_FILE))
        setup.metric_source = "repository" if _trim(workspace["metricCode"]) else None
    if command:
        setup.metric_command = command
        setup.metric_source = "draft" if own_contract else "repository"
    setup.missing = missing_launch_fields(state, repo_contract)
    setup.missing += [name for name in invalid if name not in setup.missing]
    if not any(map(_trim, repo.get("editablePaths", []))):
        setup.missing.append("editable_paths")
    setup.missing += [name for name in _inputs_missing(state) if name not in setup.missing]
    if not unsupported and not _engine_available(state["optimizer"]["choice"]):
        setup.missing.append("engine")
    if not valid:
        setup.missing.append("ascent_toml")
    if service_secret_hosts(repo_contract):
        # The browser sends saved secrets only for a contract in the draft, so the setup check refuses this run.
        setup.unsupported.append("repository_secrets")
    return setup


def _repository_issues(repo: Mapping[str, Any]) -> list[str]:
    """List the repository fields that the run request refuses, as the browser's ``repoIssue`` does.

    Args:
        repo: The clean repository draft.

    Returns:
        ``repository`` and ``commit`` when their text is not valid.
    """
    pattern = REPO_PATH_PATTERN if repo.get("provider") == "gitlab" else REPO_NAME_PATTERN
    commit = _trim(repo.get("commit"))
    issues = [] if re.fullmatch(pattern, _trim(repo.get("repository"))) else ["repository"]
    return issues if not commit or re.fullmatch(REPO_COMMIT_PATTERN, commit) else [*issues, "commit"]


def _engine_available(choice: str) -> bool:
    """Tell whether this deployment runs an engine, by the catalog that the web slider reads.

    Args:
        choice: ``auto`` or an engine id.

    Returns:
        True when the engine is available.
    """
    catalog = engine_catalog()
    if choice == "auto":
        return catalog.auto_available
    return any(engine.id == choice and engine.available for engine in catalog.engines)


def _metric_command(contract: str) -> tuple[list[str] | None, bool]:
    """Parse a contract and read its metric command.

    Args:
        contract: The ``ascent.toml`` text, or "" when there is none to read.

    Returns:
        The ``[metric] entry`` command, if any, and False for a text that does not
        parse. An empty text names no command and stops nothing here, as in the browser.
    """
    if not _trim(contract):
        return None, True
    try:
        # A lone surrogate cannot encode as UTF-8; the parser refuses it instead of a 500.
        entry = parse_constraints(contract.encode("utf-8", "surrogatepass")).metric.entry
    except ConstraintsError:
        return None, False
    return (list(entry) or None) if isinstance(entry, tuple) else None, True


def _sandbox_provider(chosen: str | None) -> str | None:
    """Return the provider that the browser's picker shows and its request names.

    Args:
        chosen: The draft's pick.

    Returns:
        The pick while it is offered, else the default, else the first offered provider.
    """
    offered = [entry["id"] for entry in offered_providers(settings)]
    return next((name for name in (chosen, default_provider(settings), *offered) if name in offered), None)


def _paid_models(setup: RunSetup) -> dict[SetupModelRole, dict[str, Any]]:
    """List the models that the request sends, each of which needs a payment choice.

    Args:
        setup: The setup.

    Returns:
        The config of each role, in run order.
    """
    models: dict[SetupModelRole, dict[str, Any]] = {}
    workspace, reflection = setup.state["workspace"], setup.state["optimizer"].get("reflectionModel")
    if reflection and _trim(reflection["name"]):
        models["reflection_model"] = reflection
    if not setup.metric_command:
        metric = stored_metric_model(workspace.get("metricModel"), workspace.get("metricCode", ""))
        if metric and _trim(metric["name"]):
            models["metric_model"] = metric
    return models


# One way to pay for one model.
class SetupPaymentChoice(BaseModel):
    token_source: Literal["managed", "byok"] = Field(description="managed uses Skynet credit; byok uses a saved key.")
    byok_provider: str | None = Field(default=None, description="The provider of the saved key, for byok.")


class SetupReviewModel(BaseModel):
    role: SetupModelRole = Field(description="The model's part in the run; the submit names its payment by this role.")
    name: str
    current: SetupPaymentChoice = Field(description="The payment that the setup holds now.")
    choices: list[SetupPaymentChoice] = Field(description="The payments that work for this model now.")


class SetupReviewMetric(BaseModel):
    kind: Literal["python", "command"] | None = Field(description="Null when the setup has no metric yet.")
    source: Literal["draft", "repository"] | None = Field(description="Where the metric comes from.")
    text: str | None = Field(description="The whole metric.py of a Python metric.")
    command: list[str] | None = Field(description="The [metric] entry command of ascent.toml.")
    model: str | None = Field(
        description=(
            "The model that a Python metric calls, or null. When the models list has no metric_model, this"
            " model uses the payment of the reflection model."
        )
    )


class SetupReviewInputs(BaseModel):
    needed: bool = Field(description="Whether the run uses example data. When false, the run sends none.")
    mode: str | None
    source: Literal["inline", "staged", "library"] | None
    label: str | None
    rows: int
    input_fields: list[str]
    expected_field: str | None


class SetupReviewSecret(BaseModel):
    name: str
    host: str = Field(description="The one host that gets the secret.")
    saved_secret_id: str | None = Field(
        description="The caller's saved secret that may go to this host. Send this id with the submit."
    )
    issue: Literal["not_saved", "host_not_approved"] | None


# What a person checks before a run starts. It holds no secret value and no key.
class SetupReviewResponse(BaseModel):
    conversation_id: str
    revision: int = Field(description="The draft's revision. Send it with the submit.")
    name: str
    goal: str
    background: str
    repository: str
    repo_provider: str
    branch: str = Field(description="Empty for the default branch.")
    commit: str
    editable_paths: list[str]
    changed_files: list[str] = Field(description="The files that the setup writes over the repository for this run.")
    setup_command: str
    metric: SetupReviewMetric
    inputs: SetupReviewInputs
    engine: str
    sandbox_provider: str | None
    models: list[SetupReviewModel]
    secrets: list[SetupReviewSecret]
    is_private: bool
    max_cost_cents: int | None = Field(description="The limit that the setup holds, as a suggestion.")
    missing: list[str] = Field(description="The fields to complete before a submit.")
    unsupported: list[str] = Field(description="The parts that this route cannot submit. The web can submit them.")
    repository_error: str | None = Field(
        description="The host's error for the repository. It stops the run only when ready is false."
    )
    ready: bool = Field(description="True when nothing in the setup stops a submit.")


class SetupModelPayment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: SetupModelRole
    token_source: Literal["managed", "byok"]
    byok_provider: str | None = Field(default=None, min_length=1, max_length=64)

    @model_validator(mode="after")
    def _name_the_key(self) -> SetupModelPayment:
        """Require a provider for a key, and none for credit, so no choice is unclear.

        Returns:
            The payment.

        Raises:
            ValueError: When the source and the provider do not fit.
        """
        if (self.token_source == TOKEN_SOURCE_BYOK) != bool((self.byok_provider or "").strip()):
            raise ValueError("A byok payment needs byok_provider, and a managed payment takes none.")
        return self


# Extra fields are refused, so a client that names a user or a request field learns that it has no effect.
class SetupSubmitRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    conversation_id: str = Field(min_length=1, max_length=36)
    revision: int = Field(ge=1, le=2**63 - 1, description="The revision that the person reviewed.")
    max_cost_cents: int = Field(ge=1, le=MAX_CENTS, description="The spending limit of the run, in cents.")
    payments: list[SetupModelPayment] = Field(
        max_length=2, description="One payment for each entry of the review's models list."
    )
    saved_secret_ids: list[Annotated[str, StringConstraints(min_length=1, max_length=64)]] = Field(
        default_factory=list, max_length=100, description="The ids of the saved secrets that the run may use."
    )
    writer: str | None = Field(
        default=None,
        min_length=1,
        max_length=CLIENT_ID_MAX_LENGTH,
        pattern=CLIENT_ID_PATTERN,
        description="The caller's edit lease id from the lock call, when it holds the lease.",
    )


SubmitKeyHeader = Annotated[
    str,
    Header(
        alias="Idempotency-Key",
        min_length=1,
        max_length=128,
        pattern=r"\S",
        description="A new random key for each reviewed submit. A repeat with the same key and body returns the first run.",
    ),
]


def _payment_choices(
    job_store: Any, username: str, config: Mapping[str, Any], *, funded: bool, http_client: Callable[[], httpx.Client]
) -> list[SetupPaymentChoice]:
    """List the payments that work for a model: credit, and each verified key that serves it.

    Args:
        job_store: The store with the caller's keys.
        username: The caller.
        config: The model config of the draft.
        funded: Whether the account has credit.
        http_client: Makes the client that reads the managed prices.

    Returns:
        The payments that the submit accepts for this model.
    """
    choices: list[SetupPaymentChoice] = []
    if funded:
        with http_client() as client:
            if call_hold_cents(config["name"], TOKEN_SOURCE_MANAGED, client=client) is not None:
                choices.append(SetupPaymentChoice(token_source="managed"))
    for view in ProviderKeyVault(engine=job_store.engine).run_keys(username, verified_only=True):
        paid = {**config, "token_source": TOKEN_SOURCE_BYOK, "byok_provider": view.provider}
        try:
            model = ModelConfig.model_validate(_request_model(paid))
            _enforce_byok_connections(job_store, username, [model])
            if provider_body(model.provider_routing) and not routes_through_openrouter(model):
                continue
        except (DomainError, ValidationError):
            continue
        choices.append(SetupPaymentChoice(token_source="byok", byok_provider=view.provider))
    return choices


def _review_secrets(contract: str, saved: Sequence[SavedSecretView]) -> list[SetupReviewSecret]:
    """List the secrets that the draft's services need, by name.

    Args:
        contract: The draft's ``ascent.toml`` text.
        saved: The caller's saved secrets.

    Returns:
        Each needed secret with the saved one that may go to its host.
    """
    # A network secret never goes to a run, so it counts as not saved.
    by_name = {secret.name: secret for secret in saved if not secret.header}
    needed = []
    for name, host in service_secret_hosts(contract).items():
        secret = by_name.get(name)
        approved = secret is not None and _approved_host(host, secret.allowed_hosts) is not None
        issue: Literal["not_saved", "host_not_approved"] | None = (
            "not_saved" if secret is None else None if approved else "host_not_approved"
        )
        needed.append(
            SetupReviewSecret(
                name=name, host=host, saved_secret_id=secret.id if secret and approved else None, issue=issue
            )
        )
    return needed


def _review_metric(setup: RunSetup) -> SetupReviewMetric:
    """Describe the metric that the run uses.

    Args:
        setup: The setup.

    Returns:
        The command, or the text and the model that it calls.
    """
    if setup.metric_command:
        return SetupReviewMetric(
            kind="command", source=setup.metric_source, text=None, command=setup.metric_command, model=None
        )
    code = setup.state["workspace"].get("metricCode", "")
    if not _trim(code):
        return SetupReviewMetric(kind=None, source=None, text=None, command=None, model=None)
    reflection = (setup.state["optimizer"].get("reflectionModel") or {}).get("name", "")
    scan = _scan(code)
    model = None
    if scan is None or scan.uses_llm:
        model = declared_metric_model(code, reflection) or reflection or None
    return SetupReviewMetric(kind="python", source=setup.metric_source, text=code, command=None, model=model)


def _review_inputs(state: Mapping[str, Any]) -> SetupReviewInputs:
    """Summarize the example data without its rows.

    Args:
        state: The clean state.

    Returns:
        The summary.
    """
    inputs = state["inputs"]
    source: Literal["inline", "staged", "library"] | None = None
    if inputs.get("cases"):
        source = "inline"
    elif inputs.get("stagedDatasetId"):
        source = "staged"
    elif inputs.get("sourceDatasetId"):
        source = "library"
    return SetupReviewInputs(
        needed=bool(state["task"].get("needsData")),
        mode=inputs.get("mode"),
        source=source,
        label=inputs.get("datasetLabel"),
        rows=int(_row_count(inputs)),
        input_fields=inputs.get("inputFields", []),
        expected_field=inputs.get("expectedField"),
    )


def _review(
    job_store: Any,
    username: str,
    conversation_id: str,
    revision: int,
    setup: RunSetup,
    http_client: Callable[[], httpx.Client],
) -> SetupReviewResponse:
    """Render a setup for the person who starts its run.

    Args:
        job_store: The store with the caller's keys, secrets and wallet.
        username: The caller.
        conversation_id: The caller's chat.
        revision: The draft's revision.
        setup: The setup.
        http_client: Makes the client that reads the managed prices.

    Returns:
        The review.
    """
    state = setup.state
    task, optimizer, workspace, meta = state["task"], state["optimizer"], state["workspace"], state["meta"]
    repo = task["repo"]
    funded = StripeBillingService(engine=job_store.engine).spendable_cents(username) > 0
    limit = optimizer.get("maxCostCents")
    return SetupReviewResponse(
        conversation_id=conversation_id,
        revision=revision,
        name=_trim(meta.get("name")),
        goal=_trim(task.get("objective")),
        background=_trim(task.get("background")),
        repository=_trim(repo.get("repository")),
        repo_provider=repo.get("provider", "github"),
        branch=_trim(repo.get("branch")),
        commit=_trim(repo.get("commit")),
        editable_paths=[path for path in map(_trim, repo.get("editablePaths", [])) if path],
        changed_files=sorted(
            path for path, text in workspace.get("files", {}).items() if path != CONSTRAINTS_FILE or _trim(text)
        ),
        setup_command=_trim(repo.get("setupCommand")),
        metric=_review_metric(setup),
        inputs=_review_inputs(state),
        engine=optimizer.get("choice", ""),
        sandbox_provider=_sandbox_provider(optimizer.get("sandboxProvider")),
        models=[
            SetupReviewModel(
                role=role,
                name=config["name"],
                current=SetupPaymentChoice(
                    token_source="byok" if config.get("token_source") == TOKEN_SOURCE_BYOK else "managed",
                    byok_provider=_trim(config.get("byok_provider")) or None
                    if config.get("token_source") == TOKEN_SOURCE_BYOK
                    else None,
                ),
                choices=_payment_choices(job_store, username, config, funded=funded, http_client=http_client),
            )
            for role, config in _paid_models(setup).items()
        ],
        secrets=_review_secrets(
            workspace.get("files", {}).get(CONSTRAINTS_FILE, ""), SavedSecretStore(job_store.engine).list(username)
        ),
        # The request model's default, for a draft that does not say.
        is_private=meta.get("isPrivate", True),
        max_cost_cents=int(limit) if limit is not None and limit >= 1 else None,
        missing=setup.missing,
        unsupported=setup.unsupported,
        repository_error=setup.repository_error.code if setup.repository_error else None,
        ready=not (setup.missing or setup.unsupported or setup.repository_blocks),
    )


def _apply_payments(setup: RunSetup, payments: Sequence[SetupModelPayment]) -> None:
    """Put the person's payment on each model, in place.

    Args:
        setup: The setup.
        payments: The payments of the body.

    Raises:
        DomainError: 422 ``wizard.setup_draft.payments`` unless the body has
            exactly one payment for each model, so no model falls back to credit.
    """
    models = _paid_models(setup)
    if sorted(payment.role for payment in payments) != sorted(models):
        raise DomainError("wizard.setup_draft.payments", status=422, models=", ".join(models))
    for payment in payments:
        config = models[payment.role]
        config["token_source"] = payment.token_source
        config["byok_provider"] = (payment.byok_provider or "").strip() or None


def _chosen_secrets(engine: Engine, username: str, contract: str, ids: Sequence[str]) -> list[SavedSecretView]:
    """Load the caller's chosen secrets and check that they cover the setup.

    Args:
        engine: The engine with the saved secrets.
        username: The caller.
        contract: The draft's ``ascent.toml`` text.
        ids: The ids of the body. One that the setup does not need goes to no run.

    Returns:
        The chosen secrets.

    Raises:
        DomainError: 404 for an id that is not the caller's, 409 for a network
            secret, and 422 ``wizard.setup_draft.secrets`` when a needed secret
            is not chosen or its approved hosts do not cover the service.
    """
    own = {secret.id: secret for secret in SavedSecretStore(engine).list(username)}
    if any(identity not in own for identity in ids):
        raise DomainError("secrets.not_found", status=404)
    chosen = [own[identity] for identity in dict.fromkeys(ids)]
    if any(secret.header for secret in chosen):
        raise DomainError("secrets.network_only", status=409)
    absent = [secret.name for secret in _review_secrets(contract, chosen) if secret.issue]
    if absent:
        raise DomainError("wizard.setup_draft.secrets", status=422, names=", ".join(absent))
    return chosen


def _submit_request(
    job_store: Any, username: str, state: Mapping[str, Any], body: SetupSubmitRequest
) -> BlackboxRunRequest:
    """Turn a reviewed draft and the person's choices into the run request.

    Args:
        job_store: The store with the caller's secrets and connections.
        username: The caller.
        state: The wizard state of the draft.
        body: The submit body.

    Returns:
        The validated request, bound to its setup chat.

    Raises:
        DomainError: 422 when the setup has an unsupported part, a missing
            field or an invalid value, as :func:`_apply_payments` and
            :func:`_chosen_secrets`, and the repository host's own refusal.
    """
    setup = load_run_setup(state, lambda repo: _repository_reader(job_store.engine, username, repo))
    if setup.unsupported:
        raise DomainError("wizard.setup_draft.unsupported", status=422, parts=", ".join(setup.unsupported))
    if setup.repository_error is not None and setup.repository_blocks:
        raise setup.repository_error
    if setup.missing:
        raise DomainError("wizard.setup_draft.incomplete", status=422, fields=", ".join(setup.missing))
    _apply_payments(setup, body.payments)
    contract = setup.state["workspace"].get("files", {}).get(CONSTRAINTS_FILE, "")
    request = run_request_body(
        setup.state,
        username=username,
        max_cost_cents=body.max_cost_cents,
        saved_secrets=_chosen_secrets(job_store.engine, username, contract, body.saved_secret_ids),
        metric_command=setup.metric_command,
        sandbox_provider=_sandbox_provider(setup.state["optimizer"].get("sandboxProvider")),
    )
    try:
        return BlackboxRunRequest.model_validate({**request, "conversation_id": body.conversation_id})
    except ValidationError as error:
        causes = [str(item["msg"]).removeprefix("Value error, ") for item in error.errors()[:5]]
        raise run_refused([failure_reason(cause) for cause in causes], status=422) from error


def _run_keys(body: SetupSubmitRequest, key: str) -> tuple[str, str]:
    """Build the run's dedup key from the chat, the client's key and the person's choices.

    The choices are part of the key because a budget keeps the limit of its
    first attempt: a retry with another limit must not run on the old one.

    Args:
        body: The submit body.
        key: The client's ``Idempotency-Key``.

    Returns:
        The prefix that each use of the client's key shares, and the whole key.
    """
    prefix = "setup-draft:" + json_fingerprint([body.conversation_id, key.strip()])[:48] + ":"
    choices = {
        "revision": body.revision,
        "max_cost_cents": body.max_cost_cents,
        "payments": sorted((pay.role, pay.token_source, (pay.byok_provider or "").strip()) for pay in body.payments),
        "secrets": sorted(set(body.saved_secret_ids)),
    }
    return prefix, prefix + json_fingerprint(choices)[:48]


def _first_run(job_store: Any, username: str, prefix: str, run_key: str) -> OptimizationSubmissionResponse | None:
    """Find the run that the client's key started.

    Args:
        job_store: The store with the runs.
        username: The caller; the lookup reads only the caller's own runs.
        prefix: The part of the key that each use of the client's key shares.
        run_key: The whole key.

    Returns:
        The first run, or ``None``.

    Raises:
        DomainError: 409 ``wizard.setup_draft.key_reused`` when the key started a run with other choices.
    """
    with Session(job_store.engine) as session:
        rows = session.execute(
            select(JobModel.optimization_id, JobModel.idempotency_key).where(
                JobModel.username == username, JobModel.idempotency_key.startswith(prefix, autoescape=True)
            )
        ).all()
    for optimization_id, stored in rows:
        if stored == run_key:
            return _existing_submission_response(job_store, optimization_id)
    if rows:
        raise DomainError("wizard.setup_draft.key_reused", status=409)
    return None


@contextmanager
def _held_lease(engine: Engine, username: str, conversation_id: str, client_id: str) -> Generator[None]:
    """Renew a submit's lease while the setup check runs, which can take minutes.

    Args:
        engine: The engine with the drafts.
        username: The caller.
        conversation_id: The chat.
        client_id: The submit's lease id.

    Yields:
        Control to the submit.
    """
    stop = threading.Event()

    def beat() -> None:
        """Renew until the submit ends; a failed renewal tries again on the next beat."""
        while not stop.wait(SUBMIT_LEASE_SECONDS / 4):
            try:
                renew_setup_submit(engine, username, conversation_id, client_id)
            except Exception:
                logger.exception("Failed to renew the lease of a setup submit")

    thread = threading.Thread(target=beat, name="setup-submit-lease", daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=5)


def _finish(engine: Engine, username: str, body: SetupSubmitRequest, *, client_id: str | None, submitted: bool) -> None:
    """End a submit on its draft. A failure here never hides a run that started.

    Args:
        engine: The engine with the drafts.
        username: The caller.
        body: The submit body.
        client_id: The submit's lease id, or ``None`` for a replay.
        submitted: Whether the run started.
    """
    try:
        finish_setup_submit(
            engine,
            username,
            body.conversation_id,
            revision=body.revision,
            client_id=client_id,
            submitted=submitted,
        )
    except Exception:
        logger.exception("Failed to finish the submit of a setup draft")


def submit_setup(
    job_store: Any, user: AuthenticatedUser, body: SetupSubmitRequest, key: str
) -> OptimizationSubmissionResponse:
    """Start one run from the reviewed revision of a chat's draft, and delete the draft.

    Args:
        job_store: The store with the draft, the runs and the wallet.
        user: The caller, who owns the run.
        body: The reviewed revision and the person's choices.
        key: The client's ``Idempotency-Key``.

    Returns:
        The new run, or the first run for a repeat.

    Raises:
        DomainError: As :func:`_first_run`, ``claim_setup_submit``,
            :func:`_submit_request` and ``submit_repo_payload``.
    """
    engine, username = job_store.engine, user.username
    prefix, run_key = _run_keys(body, key)

    def replay() -> OptimizationSubmissionResponse | None:
        """Return the first run of this key, with its draft deleted.

        Returns:
            The run, or ``None``.
        """
        found = _first_run(job_store, username, prefix, run_key)
        if found is not None:
            _finish(engine, username, body, client_id=None, submitted=True)
        return found

    # Before the draft and the chat, because the first submit deleted the draft.
    if (first := replay()) is not None:
        return first
    client_id = f"{SUBMIT_CLIENT_PREFIX}{uuid4().hex}"
    try:
        draft = claim_setup_submit(
            engine, username, body.conversation_id, revision=body.revision, writer=body.writer, client_id=client_id
        )
    except DomainError:
        # The first submit can finish between the lookup and the claim.
        if (first := replay()) is not None:
            return first
        raise
    submitted = False
    try:
        with _held_lease(engine, username, body.conversation_id, client_id):
            state = read_wizard_state(draft, username)
            if state is None:
                raise DomainError("wizard.setup_draft.not_found", status=404)
            request = _submit_request(job_store, username, state, body)
            result = submit_repo_payload(request, job_store=job_store, current_user=user, idempotency_key=run_key)
        submitted = True
        return result
    finally:
        _finish(engine, username, body, client_id=client_id, submitted=submitted)


def create_setup_draft_submit_router(
    *, job_store: Any, http_client: Callable[[], httpx.Client] | None = None
) -> APIRouter:
    """Build the routes that review a chat's setup and start its run.

    Args:
        job_store: The store with the drafts, the runs and the wallet.
        http_client: Makes the client that reads the managed prices; tests pass their own.

    Returns:
        A router with the review and the submit.
    """
    router = APIRouter()
    make_client = http_client or (lambda: httpx.Client(timeout=10, follow_redirects=False, trust_env=False))

    @router.get(
        "/wizard/setup-draft/review",
        response_model=SetupReviewResponse,
        operation_id="review_setup_draft",
        summary="Show the run that a chat's setup starts",
    )
    def review_setup_draft(user: AuthenticatedUserDep, conversation_id: ConversationQuery) -> SetupReviewResponse:
        """Show the caller's setup with the parts that the web wizard adds at the start of a run.

        Args:
            user: Authenticated caller.
            conversation_id: The caller's chat.

        Returns:
            The review, with what the setup still lacks.

        Raises:
            DomainError: 404 when the caller does not own the chat, or the chat has no setup.
        """
        with Session(job_store.engine) as session:
            _own_chat(session, user.username, conversation_id)
            draft = load_chat_setup_draft(session, user.username, conversation_id)
        state = read_wizard_state(draft, user.username)
        if draft is None or state is None:
            raise DomainError("wizard.setup_draft.not_found", status=404)
        setup = load_run_setup(state, lambda repo: _repository_reader(job_store.engine, user.username, repo))
        return _review(job_store, user.username, conversation_id, draft["revision"], setup, make_client)

    @router.post(
        "/wizard/setup-draft/submit",
        response_model=OptimizationSubmissionResponse,
        status_code=201,
        operation_id="submit_setup_draft",
        summary="Start the run of a reviewed setup",
    )
    def submit_setup_draft(
        body: SetupSubmitRequest, user: AuthenticatedUserDep, idempotency_key: SubmitKeyHeader
    ) -> OptimizationSubmissionResponse:
        """Start the run of the reviewed setup with the caller's limit, payments and saved secrets.

        The run passes the same checks, budget and holds as ``POST /blackbox/run``.
        After success the draft is deleted. A repeat with the same key and
        body returns the first run.

        Args:
            body: The reviewed revision and the person's choices.
            user: Authenticated caller, who owns the run.
            idempotency_key: The client's key for this submit.

        Returns:
            The run.

        Raises:
            DomainError: 409 when the setup changed after the review, another
                client holds it or the key belongs to another submit; 422 when
                the setup cannot run; else as ``POST /blackbox/run``.
        """
        return submit_setup(job_store, user, body, idempotency_key)

    return router
