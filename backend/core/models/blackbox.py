"""Request/response models for black-box text optimization jobs.

A black-box job optimizes any text artifact (a prompt, a policy, a config
file, a piece of code) against a user-supplied scorer, with no DSPy program
in the loop. The contract mirrors GEPA's ``optimize_anything`` surface —
starting point, cases, scorer, budget — plus execution location and model
routing for the pinned upstream engines and compositions.

Pydantic class docstrings are part of the OpenAPI contract — see AGENTS.md
"Pydantic class docstrings" — so per-model annotations live in comments
above each class, not in class bodies.
"""

from __future__ import annotations

import functools
import math
import os
import re
from collections.abc import Iterable
from pathlib import Path, PureWindowsPath
from typing import Annotated, Any, Literal

from pydantic import (
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    ModelWrapValidatorHandler,
    PrivateAttr,
    SerializerFunctionWrapHandler,
    StringConstraints,
    ValidationInfo,
    field_validator,
    model_serializer,
    model_validator,
)

from ..config import settings
from ..local import wsl_engine
from .common import STORED_PAYLOAD_KEY, CliModelId, ModelConfig, RunCli, SplitFractions, run_cli_id
from .results import LMActivity, ModelTokenUsage
from .scorer_dependencies import ScorerDependencyLock

BLACKBOX_ENGINE_GEPA = "gepa"
BLACKBOX_ENGINE_BEST_OF_N = "best_of_n"
BLACKBOX_ENGINE_AUTORESEARCH = "autoresearch"
BLACKBOX_ENGINE_SHINKA_EVOLVE = "shinka_evolve"
BLACKBOX_STRATEGY_AUTO = "auto"
BLACKBOX_TARGET_TEXT = "text"
BLACKBOX_TARGET_AGENT = "agent"
BLACKBOX_TARGET_REPO = "repo"
BLACKBOX_HARNESS_PI = "pi"
BLACKBOX_HARNESS_CODEX = "codex"
# Claude Code is closed source, so Skynet does not ship it. Only the Mac app
# runs it, with the user's own Claude sign-in from the login folder (SKY-1218).
# It stays out of ``BLACKBOX_HARNESSES``: the web wizard does not offer it.
BLACKBOX_HARNESS_CLAUDE_CODE = "claude_code"
# Runs the user's own CLI on the user's Mac, through its chat provider, instead of a harness in a box. The
# proposer's ``subscription_cli`` names the CLI.
BLACKBOX_HARNESS_LOCAL_CLI = "local_cli"
# Registered harnesses that run only in the Mac app, with the user's own CLI
# sign-in. They are not in ``BLACKBOX_HARNESSES``, and the cloud refuses them.
BLACKBOX_LOCAL_HARNESSES = (BLACKBOX_HARNESS_CLAUDE_CODE, BLACKBOX_HARNESS_LOCAL_CLI)
BLACKBOX_HARNESS_OPENCODE = "opencode"
BLACKBOX_HARNESS_OPENCODE_V2 = "opencode_v2"
BLACKBOX_HARNESS_PRIME = "prime"
BLACKBOX_HARNESS_AIDER = "aider"
BLACKBOX_HARNESS_MINI_SWE_AGENT = "mini_swe_agent"
BLACKBOX_HARNESS_SWE_AGENT = "swe_agent"
BLACKBOX_HARNESS_OPENHANDS = "openhands"
BLACKBOX_HARNESS_OPENHANDS_SDK = "openhands_sdk"
BLACKBOX_HARNESS_ANTIGRAVITY_SDK = "antigravity_sdk"
# Runs the agy CLI of the user's own Antigravity subscription in a Mac app box, with no gateway key (SKY-1217).
BLACKBOX_HARNESS_ANTIGRAVITY_CLI = "antigravity_cli"
BLACKBOX_HARNESS_GROK_BUILD = "grok_build"
BLACKBOX_HARNESS_DEERFLOW = "deerflow"
BLACKBOX_HARNESS_CLINE = "cline"
BLACKBOX_HARNESS_FABRIC = "fabric"
BLACKBOX_HARNESS_GOOSE = "goose"
BLACKBOX_HARNESS_TERMINUS = "terminus"
BLACKBOX_HARNESS_KIMI_CODE = "kimi_code"
BLACKBOX_HARNESS_QWEN_CODE = "qwen_code"
BLACKBOX_HARNESS_HERMES = "hermes"
BLACKBOX_HARNESS_EVE = "eve"
BLACKBOX_HARNESS_CODE_PUPPY = "code_puppy"
BLACKBOX_HARNESS_CUSTOM = "custom"
BLACKBOX_HARNESSES = (
    BLACKBOX_HARNESS_PI,
    BLACKBOX_HARNESS_CODEX,
    BLACKBOX_HARNESS_OPENCODE,
    BLACKBOX_HARNESS_OPENCODE_V2,
    BLACKBOX_HARNESS_PRIME,
    BLACKBOX_HARNESS_AIDER,
    BLACKBOX_HARNESS_MINI_SWE_AGENT,
    BLACKBOX_HARNESS_SWE_AGENT,
    BLACKBOX_HARNESS_OPENHANDS,
    BLACKBOX_HARNESS_OPENHANDS_SDK,
    BLACKBOX_HARNESS_QWEN_CODE,
    BLACKBOX_HARNESS_ANTIGRAVITY_CLI,
    BLACKBOX_HARNESS_ANTIGRAVITY_SDK,
    BLACKBOX_HARNESS_FABRIC,
    BLACKBOX_HARNESS_TERMINUS,
    BLACKBOX_HARNESS_GOOSE,
    BLACKBOX_HARNESS_HERMES,
    BLACKBOX_HARNESS_EVE,
    BLACKBOX_HARNESS_GROK_BUILD,
    BLACKBOX_HARNESS_DEERFLOW,
    BLACKBOX_HARNESS_CLINE,
    BLACKBOX_HARNESS_KIMI_CODE,
    BLACKBOX_HARNESS_CODE_PUPPY,
    BLACKBOX_HARNESS_CUSTOM,
)
# Engines that can optimize a repository: each writes versions against a real
# checkout (a coding agent's edits, or ShinkaEvolve's per-file bundles) and the
# parent scores the resulting patch.
BLACKBOX_REPO_ENGINES = frozenset(
    {
        BLACKBOX_ENGINE_AUTORESEARCH,
        BLACKBOX_ENGINE_GEPA,
        BLACKBOX_ENGINE_BEST_OF_N,
        BLACKBOX_ENGINE_SHINKA_EVOLVE,
    }
)
# Single-mode engines that honor an explicit iteration cap.
BLACKBOX_ITERATION_LIMIT_ENGINES = frozenset({BLACKBOX_ENGINE_SHINKA_EVOLVE})
# Skynet keeps only general optimizers (SKY-1105). A request that names one of
# these removed engines gets this error, not the generic unknown-engine one.
RETIRED_ENGINES = frozenset({"meta_harness", "autosaddler"})
ENGINE_RETIRED = (
    "The Meta-Harness and AutoSaddler engines are removed. Choose GEPA, Best-of-N, AutoResearch, ShinkaEvolve or Auto."
)
CLAUDE_CODE_LOCAL_ONLY = (
    "Claude Code is no longer available as a cloud agent harness. It runs only in the desktop app, with your Claude "
    "subscription. Choose another harness, such as codex."
)
SHINKA_NEEDS_API_MODEL = (
    "ShinkaEvolve needs an optimization model from an API: it uses several models and embeddings. Pick one, or "
    "choose another engine for your own CLI."
)
REFLECTION_MODEL_REQUIRED = "reflection_model_config is required, unless your own CLI runs the proposer."
LOCAL_CLI_LOCAL_ONLY = (
    "Your own CLI runs only in the desktop app, with your own sign-in. Choose another harness, such as codex."
)
# A stored run of the time when a box mounted a copy of the CLI's login keeps its box harness, so its history stays
# true. Nothing can start or resume it.
BOX_LOGIN_RETIRED = (
    "This run used your CLI sign-in inside a box. Skynet removed that. "
    "Start a new run: it uses your CLI on this computer."
)
# The harnesses that older clients pair with a ``subscription_cli``. A new request with one of them runs the CLI on
# the Mac.
_PAIRED_HARNESSES = frozenset(
    {
        BLACKBOX_HARNESS_ANTIGRAVITY_CLI,
        BLACKBOX_HARNESS_CLAUDE_CODE,
        BLACKBOX_HARNESS_CODEX,
        BLACKBOX_HARNESS_OPENCODE,
        BLACKBOX_HARNESS_OPENCODE_V2,
        BLACKBOX_HARNESS_PI,
    }
)
# The harnesses that never had a model route, with the CLI that each one means.
_CLI_ONLY_HARNESSES = {
    BLACKBOX_HARNESS_ANTIGRAVITY_CLI: "antigravity",
    BLACKBOX_HARNESS_CLAUDE_CODE: "claude-code",
}
# The most agent steps that run at the same time on one CLI, also the default (SKY-1248). OpenAI's guidance is one
# auth.json per serialized stream, so Codex runs one; the plans assume ordinary, individual use, so Claude and
# Antigravity run two. The vendors of the other CLIs state nothing, so a CLI that is not here runs one.
SUBSCRIPTION_MAX_PARALLEL_SESSIONS: dict[str, int] = {"antigravity": 2, "claude-code": 2}
# Every run optimizes a repository (SKY-834). A stored text or agent run still
# loads for its history, but nothing starts or resumes it.
TARGET_RETIRED = (
    "Every run optimizes a repository. Text and agent targets are no longer accepted; set target.kind to repo."
)
# The setup check's evaluation scope skips this model, so it reuses the text.
ONE_DATASET = "Send one dataset: cases, staged_dataset_id or source_dataset_id."
# Extra optimization models a single run may add beyond the reflection model.
BLACKBOX_MAX_EXTRA_REFLECTION_MODELS = 4
# Stands in for ``module_name`` in the job overview and notifications.
BLACKBOX_MODULE_NAME = "blackbox"

# A text artifact under optimization. ``dict`` form names several parts that
# are optimized together (the pinned GEPA engine only).
BlackboxCandidate = str | dict[str, str]


# How a version is scored. ``python`` runs ``metric_code`` inside the managed
# sandbox; ``remote`` POSTs the version and case to ``url`` through the trusted
# parent relay with the
# shared ``secret`` as a bearer token (TODO-1: allow-list + SSRF guard).
# ``model`` is the model a python scorer may call through the injected
# ``llm(prompt, input=None)`` helper (e.g. to run the prompt under
# optimization on a case); its usage is billed with the run.
# ``install_command`` runs inside the offline managed sandbox. It may use
# dependencies already in the immutable image or deployment-owned package
# artifacts; it cannot reach a public package registry at run time.
# ``command_metric`` says the repository's ``ascent.toml`` names a command
# ``[metric] entry``: the metric box runs that command, so the request needs no
# ``metric_code``, and the run fails at staging if the entry is Python (SKY-738).
class BlackboxScorer(BaseModel):
    kind: Literal["python", "remote"] = "python"
    metric_code: str | None = None
    command_metric: bool = False
    url: str | None = None
    secret: str | None = None
    timeout_seconds: float = Field(default=60.0, gt=0, le=600)
    install_command: str | None = None
    dependency_lock: ScorerDependencyLock | None = None
    model: ModelConfig | None = None

    @model_validator(mode="after")
    def _ensure_kind_fields(self) -> BlackboxScorer:
        """Require the field the chosen scorer kind reads from.

        Returns:
            The validated scorer instance.

        Raises:
            ValueError: When a python scorer has no code and no command
                metric, or a remote scorer has no URL.
        """
        if self.kind == "python" and not self.command_metric and not (self.metric_code or "").strip():
            raise ValueError("A python scorer needs metric_code.")
        if self.kind == "remote" and not (self.url or "").strip():
            raise ValueError("A remote scorer needs a url.")
        return self


STOP_AT_SCORE_RETIRED = (
    "budget.stop_at_score is no longer accepted. Set the stop score as [outcome] target in ascent.toml."
)
# A stored run's payload passes this context to ``model_validate``: it may
# still hold the retired ``budget.stop_at_score``. The value leaves the public
# model and stays private, so an older run keeps its stop score when its
# snapshot has no ``[outcome] target`` (SKY-691).
STORED_PAYLOAD_CONTEXT = {STORED_PAYLOAD_KEY: True}


# The scorer server counts a run with no scorer-run cap against this number,
# because the engines need a finite one.
MAX_SCORER_RUNS = 100_000
# With no scorer-run cap, a phase that needs a finite share of scorer runs
# (the Auto exploration lanes, the Best-of-N samples before validation) plans
# with this many, so the spending budget does not end the run before the next
# phase starts (SKY-1032).
UNCAPPED_PLAN_RUNS = 200


# Hard stops for a run. ``max_scorer_runs`` caps optimizer-driven scorer
# calls (the final run that re-scores the starting point and the winner is
# outside the cap). An omitted value still defaults to 200. ``None`` sets no
# scorer-run cap, so the run's total spending budget is its stop; the wizard
# sends an explicit ``None`` for a new run (SKY-1032).
# ``max_iterations`` caps proposer rounds for the engines that iterate
# (ShinkaEvolve generations). The stop score is
# ``[outcome] target`` in the repository's ascent.toml (SKY-691).
class BlackboxBudget(BaseModel):
    max_scorer_runs: int | None = Field(default=200, ge=1, le=MAX_SCORER_RUNS)
    max_iterations: int | None = Field(default=None, ge=1, le=1_000)

    # A private attribute is not a field: it stays out of ``model_dump()``,
    # the JSON schema and ``openapi.json``.
    _legacy_stop_at_score: float | None = PrivateAttr(default=None)

    @model_validator(mode="wrap")
    @classmethod
    def _refuse_stop_at_score(
        cls, data: Any, handler: ModelWrapValidatorHandler[BlackboxBudget], info: ValidationInfo
    ) -> BlackboxBudget:
        """Refuse the retired stop score in a new request, and keep it privately for a stored run.

        The model ignores unknown keys, so without this check a client that
        still sends the key would lose its stop score with no error. A stored
        run keeps a finite number as ``_legacy_stop_at_score``; a null or a
        value of another type gives ``None``.

        Args:
            data: The raw budget before field validation.
            handler: The standard validation of the budget fields.
            info: Validation info; its context marks a stored run's payload.

        Returns:
            The validated budget.

        Raises:
            ValueError: When a new request holds ``stop_at_score``.
        """
        stored = bool((info.context or {}).get(STORED_PAYLOAD_KEY))
        legacy = data.get("stop_at_score") if isinstance(data, dict) else None
        if isinstance(data, dict) and "stop_at_score" in data and not stored:
            raise ValueError(STOP_AT_SCORE_RETIRED)
        model = handler(data)
        if stored and isinstance(legacy, int | float) and not isinstance(legacy, bool) and math.isfinite(legacy):
            model._legacy_stop_at_score = float(legacy)
        return model


REPO_SECRET_NAME_PATTERN = r"^[A-Za-z_][A-Za-z0-9_]{0,127}$"
REPO_NAME_PATTERN = r"^[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}$"
# GitLab nests projects in subgroups (``group/sub/project``); GitHub uses two parts.
REPO_PATH_PATTERN = r"^[A-Za-z0-9_.-]{1,255}(/[A-Za-z0-9_.-]{1,255}){1,20}$"
REPO_COMMIT_PATTERN = r"^[0-9a-f]{40}$"
# A folder on this computer, for the desktop local stack only (SKY-990).
LOCAL_REPO_PROVIDER = "local"
LOCAL_FOLDER_ONLY_HERE = "A local folder runs only on this computer."
# An exact host, or ``*.`` and a suffix of two or more labels: ``*.com``
# would let a secret go to any host of a top-level domain.
REPO_SECRET_HOST_PATTERN = re.compile(r"^(\*\.)?[a-z0-9-]{1,63}(\.[a-z0-9-]{1,63})+$")
# An allowed host that starts with this marker is a regex; the marker keeps a
# plain host, whose dots are literal, from ever being read as a pattern.
SECRET_HOST_REGEX_PREFIX = "re:"
SECRET_HOST_REGEX_MAX_CHARS = 200
SECRET_HOST_REGEX_MAX_REPEATS = 3
_REGEX_DOMAIN = re.compile(r"(?:\\\.[a-z0-9-]{1,63}){2,}$")
_REGEX_ESCAPE = re.compile(r"\\.")
_REGEX_CLASS = re.compile(r"\[[^\]]*\]")
_REGEX_GROUP_REPEAT = re.compile(r"\)[*+?{]")
_REGEX_REPEAT = re.compile(r"[*+?{]")
# Caps on the setup draft's files that a repository run writes over its checkout.
DRAFT_FILES_MAX = 100
DRAFT_FILE_BYTES = 200_000
DRAFT_FILES_TOTAL_BYTES = 2_000_000
DRAFT_PATH_MAX_CHARS = 512
DRAFT_PATH_MAX_PARTS = 16


def clean_draft_path(raw: str) -> str:
    """Normalize one draft file path and refuse any path that could leave the repository.

    The setup agent and the run request share this rule. It strips the
    surrounding space and slashes and keeps ``/`` as the only separator.

    Args:
        raw: The path the agent or the request names.

    Returns:
        The clean relative path.

    Raises:
        ValueError: When the path is empty, absolute, has a backslash or a
            control character, has an empty, ``.`` or ``..`` part, names the
            ``.git`` folder, or is too long or too deep.
    """
    path = raw.strip()
    if path.startswith("/"):
        raise ValueError(f"The file path {raw[:100]!r} must be relative to the repository root.")
    path = path.strip("/")
    if not path:
        raise ValueError("The file path is empty.")
    if "\\" in path or any(ord(char) < 32 or ord(char) == 127 for char in path):
        raise ValueError(f"The file path {raw[:100]!r} has a character that is not allowed.")
    if len(path) > DRAFT_PATH_MAX_CHARS:
        raise ValueError(f"The file path is longer than {DRAFT_PATH_MAX_CHARS} characters.")
    parts = path.split("/")
    if len(parts) > DRAFT_PATH_MAX_PARTS:
        raise ValueError(f"The file path {raw[:100]!r} is more than {DRAFT_PATH_MAX_PARTS} folders deep.")
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError(f"The file path {raw[:100]!r} must stay inside the repository.")
    # A case-insensitive file system treats ``.GIT`` as ``.git``.
    if any(part.lower() == ".git" for part in parts):
        raise ValueError("Files in the .git folder cannot be written.")
    return path


def path_inside(path: str, folders: Iterable[str]) -> bool:
    """Say whether a path is one of the folders or lies inside one.

    Args:
        path: A clean repository path.
        folders: Repository paths, such as other draft files or the read-only submodules.

    Returns:
        ``True`` when ``path`` equals or lies under one of ``folders``.
    """
    for folder in folders:
        clean = folder.strip("/")
        if clean and (path == clean or path.startswith(f"{clean}/")):
            return True
    return False


@functools.lru_cache(maxsize=1024)
def secret_host_regex(entry: str) -> tuple[re.Pattern[str], str]:
    r"""Compile a ``re:`` allowed host, and refuse a pattern that is too wide or too slow.

    The relay matches the pattern against hosts that untrusted code picks, so
    the rules keep it narrow and cheap, and simple to check:

    - It ends with a literal domain of two or more labels, each after an
      escaped dot, such as ``\.example\.com``. A host must also end with
      that domain, so ``.*``, ``.+`` or a top-level ``|`` cannot reach
      another domain.
    - No quantifier on a group, and at most
      ``SECRET_HOST_REGEX_MAX_REPEATS`` quantifiers in all, so a match
      cannot backtrack for long. No lookaround or other ``(?`` group.

    Args:
        entry: The allowed host, ``re:`` and a pattern, already stripped.

    Returns:
        The compiled pattern, and the literal domain it ends with.

    Raises:
        ValueError: When the pattern breaks one of the rules or does not compile.
    """
    pattern = entry.removeprefix(SECRET_HOST_REGEX_PREFIX)
    if len(pattern) > SECRET_HOST_REGEX_MAX_CHARS:
        raise ValueError(
            f"Allowed host '{entry[:40]}...' needs a regex of at most {SECRET_HOST_REGEX_MAX_CHARS} characters."
        )
    domain = _REGEX_DOMAIN.search(pattern) if pattern.isascii() else None
    if domain is None:
        raise ValueError(
            f"Allowed host '{entry}' must end with a literal domain of two or more labels,"
            r" with escaped dots, such as re:(eu|us)-api\.example\.com."
        )
    try:
        compiled = re.compile(pattern, re.ASCII)
    except re.error as exc:
        raise ValueError(f"Allowed host '{entry}' is not a valid regex: {exc}.") from exc
    # Escapes and character classes cannot repeat a group, so the shape checks skip them.
    shape = _REGEX_CLASS.sub("x", _REGEX_ESCAPE.sub("x", pattern)).replace("(?:", "(")
    if "(?" in shape:
        raise ValueError(f"Allowed host '{entry}' may not use a lookaround or another '(?' group.")
    if _REGEX_GROUP_REPEAT.search(shape):
        raise ValueError(f"Allowed host '{entry}' may not repeat a group; put the quantifier inside it.")
    if len(_REGEX_REPEAT.findall(shape)) > SECRET_HOST_REGEX_MAX_REPEATS:
        raise ValueError(
            f"Allowed host '{entry}' may use at most {SECRET_HOST_REGEX_MAX_REPEATS} quantifiers (*, +, ? or {{}})."
        )
    return compiled, domain.group().replace("\\.", ".")[1:]


def clean_secret_host(entry: str) -> str:
    r"""Normalize one allowed host of a secret, and refuse a bad one.

    Args:
        entry: An exact host, ``*.`` and a suffix of two or more labels, or
            ``re:`` and a regex (see :func:`secret_host_regex`).

    Returns:
        A host or ``*.suffix`` in lower case without a trailing dot, or the
        ``re:`` entry as written without surrounding space: lower case
        would change ``\D`` to ``\d``.

    Raises:
        ValueError: When the entry is none of the three forms.
    """
    entry = entry.strip()
    if entry.startswith(SECRET_HOST_REGEX_PREFIX):
        secret_host_regex(entry)
        return entry
    host = entry.rstrip(".").lower()
    if len(host) > 253 or not REPO_SECRET_HOST_PATTERN.fullmatch(host):
        raise ValueError(
            f"Allowed host '{host}' must be a host such as api.example.com, *.example.com,"
            r" or a regex such as re:(eu|us)-api\.example\.com."
        )
    return host


def secret_host_matches(host: str, entry: str) -> bool:
    """Tell whether one allowed-host entry covers a host.

    Args:
        host: A lower-case host without a trailing dot.
        entry: An entry that :func:`clean_secret_host` accepted.

    Returns:
        For an exact host, equality. For ``*.suffix``, a host below the
        suffix but not the suffix itself. For ``re:``, a full match of the
        whole host that also ends with the pattern's literal domain.
    """
    if entry.startswith(SECRET_HOST_REGEX_PREFIX):
        try:
            compiled, domain = secret_host_regex(entry)
        except ValueError:
            return False
        return host.endswith(f".{domain}") and compiled.fullmatch(host) is not None
    return host == entry or (entry.startswith("*.") and host.endswith(entry[1:]))


def secret_host_domain(entry: str) -> str:
    """Return the DNS domain that bounds every host an allowed-host entry covers.

    Args:
        entry: An entry that :func:`clean_secret_host` accepted.

    Returns:
        The host itself, the suffix of ``*.suffix``, or the literal domain a
        ``re:`` pattern ends with.
    """
    if entry.startswith(SECRET_HOST_REGEX_PREFIX):
        return secret_host_regex(entry)[1]
    return entry.removeprefix("*.")


# One environment variable a repository needs to build or score. ``value`` is
# entered for this run only; ``saved_secret_id`` points at a secret saved on
# the account. Exactly one is set. Values never reach the job payload: the
# trusted parent vaults them at submission, leaving the opaque
# ``credential_ref``/``credential_revision`` pair in their place, and injects
# them only into the scorer's sandbox, never into an agent's prompt or logs.
class BlackboxRepoSecret(BaseModel):
    name: str = Field(pattern=REPO_SECRET_NAME_PATTERN)
    value: str | None = Field(default=None, max_length=16_384)
    saved_secret_id: str | None = Field(default=None, min_length=1, max_length=64)
    credential_ref: str | None = Field(default=None, min_length=1, max_length=64)
    credential_revision: int | None = Field(default=None, ge=1)
    # The hosts this secret may go to (SKY-381 E52): an exact host,
    # ``*.suffix`` or ``re:`` and a regex. The run, not the repository, sets them, so a shared file
    # cannot send the secret to another host. Empty means no host, and the
    # setup check fails for a user-bound secret that a url uses.
    allowed_hosts: list[str] = Field(default_factory=list, max_length=20)

    @field_validator("allowed_hosts")
    @classmethod
    def _clean_allowed_hosts(cls, hosts: list[str]) -> list[str]:
        """Normalize each allowed host and refuse a bad one, as :func:`clean_secret_host` does.

        Args:
            hosts: The hosts as given.

        Returns:
            The cleaned entries, in order, without repeats.
        """
        return list(dict.fromkeys(clean_secret_host(host) for host in hosts))

    @model_validator(mode="after")
    def _ensure_one_source(self) -> BlackboxRepoSecret:
        """Require exactly one of an inline value or a saved secret.

        Returns:
            The validated secret instance.

        Raises:
            ValueError: When both or neither source is given.
        """
        sources = [self.value is not None, self.saved_secret_id is not None, self.credential_ref is not None]
        if sum(sources) != 1:
            raise ValueError(f"Secret '{self.name}' needs either a value or a saved secret, not both.")
        return self


# The repository a ``repo`` target optimizes. ``commit`` pins the starting
# point; the server resolves it from ``branch`` when omitted, so every version
# is a patch against one fixed tree. ``editable_paths`` are the files and
# folders (relative, ``/``-separated) an agent may change; the rest of the
# repository is read-only context; ``.`` makes the whole repository editable.
# Submodules and Git LFS files are fetched
# read-only. ``created_by_skynet`` marks a repository Skynet created for the
# run: its finished run pushes every version to its own branch and moves
# ``skynet/best`` to the winner, instead of opening a pull request.
class BlackboxRepoSource(BaseModel):
    provider: Literal["github", "gitlab", "local"] = "github"
    repository: str = Field(pattern=REPO_PATH_PATTERN, max_length=1024)
    # The absolute folder of a ``local`` source. The server fills
    # ``repository`` from the folder's name, and the commit is a content hash of
    # the folder's kept files (SKY-990).
    path: str | None = Field(default=None, min_length=1, max_length=4096)
    branch: str | None = Field(default=None, min_length=1, max_length=255)
    commit: str | None = Field(default=None, pattern=REPO_COMMIT_PATTERN)
    editable_paths: list[str] = Field(min_length=1, max_length=200)
    secrets: list[BlackboxRepoSecret] = Field(default_factory=list, max_length=100)
    # How each ``${NAME}`` in ascent.toml and the role MCP files is filled
    # (SKY-381 E50): ``user`` from the run's secrets (BYOK, no Skynet fee), or
    # ``managed`` with Skynet's key for a catalog host, metered per call. A
    # name this map does not hold binds to ``user``.
    secret_bindings: dict[str, Literal["user", "managed"]] = Field(default_factory=dict, max_length=100)
    created_by_skynet: bool = False
    # The setup draft's files (``ascent.toml`` and any file the setup agent
    # wrote or edited), keyed by repository path. The trusted parent writes
    # them over the fetched checkout before the run starts; the user's
    # repository stays unchanged. ``metric.py`` travels as the scorer instead.
    draft_files: dict[str, str] = Field(default_factory=dict, max_length=DRAFT_FILES_MAX)
    # The commit the setup agent read when it wrote the first draft file. The
    # drafts are whole-file copies of that tree, so a run that would start from
    # another commit is refused. ``None`` (older drafts) skips the check.
    draft_base: str | None = Field(default=None, pattern=REPO_COMMIT_PATTERN)
    # The folder files the Mac setup agent's shell deleted (SKY-997). Only a
    # local source takes them; the trusted parent removes them from the tree
    # with the draft files, and a missing file is no error.
    draft_deleted: list[str] = Field(default_factory=list, max_length=DRAFT_FILES_MAX)
    # Where the run's ascent.toml comes from (SKY-693): the setup screen's
    # draft, the MCP contract step's draft, or the repository. The server
    # decides: the validator reads it from the drafts, and keeps ``mcp`` only
    # with a draft. ``/blackbox/run`` turns a client's ``mcp`` into
    # ``setup_screen``, so only the MCP draft flow stores ``mcp``.
    contract_source: Literal["setup_screen", "mcp", "repository"] | None = None

    @model_validator(mode="before")
    @classmethod
    def _name_local_folder(cls, data: Any) -> Any:
        """Fill a local source's ``repository`` from its folder's name.

        Args:
            data: Raw source data before field validation.

        Returns:
            A copied mapping with ``repository`` set to ``local/<folder name>``
            for a local source, otherwise the input unchanged.
        """
        if not isinstance(data, dict) or data.get("provider") != LOCAL_REPO_PROVIDER:
            return data
        raw = data.get("path")
        if isinstance(raw, str) and wsl_engine.is_windows_name(raw):
            name = PureWindowsPath(raw).name
        else:
            name = Path(os.path.normpath(raw)).name if isinstance(raw, str) and raw.strip() else ""
        name = re.sub(r"[^A-Za-z0-9_.-]", "-", name)[:100].strip(".") or "folder"
        return {**data, "repository": f"local/{name}"}

    @model_validator(mode="after")
    def _ensure_local_folder(self, info: ValidationInfo) -> BlackboxRepoSource:
        """Check a local source's folder, and that only a local source names one.

        A stored run skips the checks that read this computer, so its history
        still loads after the folder moved or on another deployment.

        Args:
            info: Validation info; its context marks a stored run's payload.

        Returns:
            The source, with a normalized folder path.

        Raises:
            ValueError: When a hosted source names a path, or a local source has
                no absolute path, names a branch, runs outside local mode, or
                its path is not an existing folder or is a link.
        """
        if self.provider != LOCAL_REPO_PROVIDER:
            if self.path is not None:
                raise ValueError("Only a local source takes a path.")
            return self
        stored = bool((info.context or {}).get(STORED_PAYLOAD_KEY))
        linux = wsl_engine.linux_path(self.path or "")
        in_wsl = linux is not None or wsl_engine.is_windows_name(self.path or "")
        if self.path is None or not (in_wsl or Path(self.path).is_absolute()):
            raise ValueError("A local source needs the folder's absolute path.")
        if self.branch is not None:
            raise ValueError("A local folder has no branch.")
        if not in_wsl:
            self.path = os.path.normpath(self.path)
        if stored:
            return self
        if not settings.local_mode:
            raise ValueError(LOCAL_FOLDER_ONLY_HERE)
        if in_wsl:
            # Windows follows the links there in another way, so only the Linux system looks at the folder, later.
            if linux is None:
                raise ValueError("The folder is not in the Linux system that runs the chats.")
            self.path = wsl_engine.windows_name(linux)
            return self
        # Staging never follows a linked root, so a link is refused here too.
        if Path(self.path).is_symlink() or not Path(self.path).is_dir():
            raise ValueError(f"The folder {self.path} does not exist or is not a folder.")
        return self

    @model_validator(mode="after")
    def _ensure_clean_paths(self) -> BlackboxRepoSource:
        """Normalize editable paths and reject ones that escape the repository.

        Returns:
            The validated source with ``/``-joined, slash-trimmed paths.

        Raises:
            ValueError: When a path is absolute, empty, or walks out with ``..``,
                when two secrets share a name, when a binding name is invalid,
                when the repository path does not fit its host, or when a draft
                file path fails :func:`clean_draft_path` or the drafts are too large,
                or a deleted draft path is on a hosted source, is ``ascent.toml``,
                or meets a draft file.
        """
        if self.provider != "gitlab" and not re.fullmatch(REPO_NAME_PATTERN, self.repository):
            raise ValueError("The repository must be written as 'owner/name'.")
        if self.created_by_skynet and self.provider != "github":
            raise ValueError("Skynet creates new repositories only on GitHub.")
        cleaned: list[str] = []
        for raw in self.editable_paths:
            path = raw.strip().replace("\\", "/")
            if path in (".", "./"):
                cleaned.append(".")
                continue
            if path.startswith("/") or not path.strip("/"):
                raise ValueError(f"Editable path '{raw}' must be relative and stay inside the repository.")
            path = path.strip("/")
            if any(part in ("", ".", "..") for part in path.split("/")):
                raise ValueError(f"Editable path '{raw}' must be relative and stay inside the repository.")
            if path == ".git" or path.startswith(".git/"):
                raise ValueError("The .git folder cannot be editable.")
            cleaned.append(path)
        self.editable_paths = list(dict.fromkeys(cleaned))
        names = [secret.name for secret in self.secrets]
        if len(names) != len(set(names)):
            raise ValueError("Each secret name can only be used once.")
        for name in self.secret_bindings:
            if not re.fullmatch(REPO_SECRET_NAME_PATTERN, name):
                raise ValueError(f"The secret binding name '{name[:100]}' must use only letters, digits and '_'.")
        drafts: dict[str, str] = {}
        total = 0
        for raw, text in self.draft_files.items():
            path = clean_draft_path(raw)
            if path in drafts:
                raise ValueError(f"The draft file {path!r} is named twice.")
            try:
                size = len(text.encode("utf-8"))
            except UnicodeEncodeError as exc:
                raise ValueError(f"The draft file {path!r} is not valid text.") from exc
            if size > DRAFT_FILE_BYTES:
                raise ValueError(f"The draft file {path!r} is larger than {DRAFT_FILE_BYTES} bytes.")
            total += size
            drafts[path] = text
        if total > DRAFT_FILES_TOTAL_BYTES:
            raise ValueError(f"The draft files are larger than {DRAFT_FILES_TOTAL_BYTES} bytes together.")
        for path in drafts:
            # A file cannot also be a folder of another draft; the trusted parent would fail to write both.
            if path_inside(path, [other for other in drafts if other != path]):
                raise ValueError(f"The draft file {path!r} lies under another draft file.")
        deleted: list[str] = []
        for raw in self.draft_deleted:
            path = clean_draft_path(raw)
            if self.provider != LOCAL_REPO_PROVIDER:
                raise ValueError("Only a local source takes deleted draft files.")
            if path == "ascent.toml":
                raise ValueError("The draft cannot delete ascent.toml.")
            # One path is either written or deleted. A nested pair swaps a file and a folder; the deletes go first.
            if path in drafts:
                raise ValueError(f"The draft file {path!r} is both written and deleted.")
            if path not in deleted:
                deleted.append(path)
        self.draft_deleted = deleted
        # An empty ascent.toml would replace the repository's file with one that names no run entry.
        if not drafts.get("ascent.toml", "x").strip():
            raise ValueError("The draft ascent.toml is empty. Remove it or write its settings.")
        self.draft_files = drafts
        if "ascent.toml" not in drafts:
            self.contract_source = "repository"
        elif self.contract_source != "mcp":
            self.contract_source = "setup_screen"
        return self


def local_only_text(harness: str) -> str:
    """Return why the cloud refuses a proposer that needs the user's Mac.

    Args:
        harness: The proposer's harness.

    Returns:
        The message for the user.
    """
    return CLAUDE_CODE_LOCAL_ONLY if harness == BLACKBOX_HARNESS_CLAUDE_CODE else LOCAL_CLI_LOCAL_ONLY


def _ensure_local(info: ValidationInfo, harness: str) -> None:
    """Refuse the user's own CLI outside the Mac app, the only place that has it.

    Args:
        info: Validation context of the calling validator.
        harness: The harness that needs the Mac app.

    Raises:
        ValueError: When the server does not run in local mode.
    """
    # The guest's preflight and stored history load outside local mode; the parent checked the mode first.
    if not (info.context or {}).get(STORED_PAYLOAD_KEY) and not settings.local_mode:
        raise ValueError(local_only_text(harness))


# What the versions under optimization drive. A run request takes only
# ``repo`` (SKY-834). ``text`` and ``agent`` stay in the type so stored runs
# still load for their history; an ``agent`` target is also how a proposer
# names the harness and model it launches.
# ``repo``: every version is a patch against ``repo.commit``. The scorer runs
# on a checkout with the patch applied, after ``setup_command``; the coding
# agent that writes versions is the request's ``proposer``. The wizard never
# sends a ``setup_command`` for a repository: the parent infers one from the
# fetched tree while staging it and stores it back on the run.
class BlackboxTarget(BaseModel):
    kind: Literal["text", "agent", "repo"] = BLACKBOX_TARGET_TEXT
    harness: str = BLACKBOX_HARNESS_PI
    model: str | None = None
    timeout_seconds: float = Field(default=600.0, gt=0, le=2_700)
    concurrency: int = Field(default=2, ge=1, le=8)
    setup_command: str | None = None
    install_command: str | None = None
    run_command: str | None = None
    repo: BlackboxRepoSource | None = None

    @model_validator(mode="after")
    def _ensure_agent_fields(self, info: ValidationInfo) -> BlackboxTarget:
        """Require what an agent or repository target needs to launch.

        Args:
            info: Validation context; a stored payload skips the Mac app check.

        Returns:
            The validated target instance.

        Raises:
            ValueError: When an agent target names no model or an unknown
                harness, names Claude Code outside the Mac app, a custom
                harness has no run command, or the repository and target
                kind disagree.
        """
        if (self.kind == BLACKBOX_TARGET_REPO) != (self.repo is not None):
            raise ValueError("A repository target needs a repo, and only a repository target takes one.")
        if self.kind != BLACKBOX_TARGET_AGENT:
            return self
        if not (self.model or "").strip():
            raise ValueError("An agent target needs a model.")
        if self.harness in BLACKBOX_LOCAL_HARNESSES:
            _ensure_local(info, self.harness)
        elif self.harness not in BLACKBOX_HARNESSES:
            raise ValueError(f"Unknown harness '{self.harness}'. Known harnesses: {', '.join(BLACKBOX_HARNESSES)}.")
        if self.harness == BLACKBOX_HARNESS_CUSTOM and not (self.run_command or "").strip():
            raise ValueError("A custom harness needs a run_command.")
        return self


# The parts of the user's own CLI setup that a local run uses. All are on by default. A CLI cannot turn off each
# part: ``core.local.run_clis`` holds what each CLI can, and submit refuses the rest.
class CliSetup(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # The user's global instructions and memory files.
    instructions: bool = True
    # Skills, commands, plugins and subagents.
    skills: bool = True
    hooks: bool = True
    mcp_servers: bool = True
    # The MCP servers to leave out while ``mcp_servers`` is on, by name.
    mcp_servers_off: list[Annotated[str, StringConstraints(min_length=1, max_length=128)]] = Field(
        default_factory=list, max_length=200
    )


# The model that answers the metric and the code under test in a local run. Unset, with a ``subscription_cli``, means
# the proposer's own CLI on its default model.
class BlackboxMetricModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: Literal["cli"] = "cli"
    cli: RunCli
    # ``None`` runs the CLI's default model.
    model: CliModelId | None = None


# The coding agent that drives a harness-based engine (AutoResearch and the
# Auto lanes built from it). Any harness
# Skynet offers for agent targets can be the proposer; the engine knobs mirror
# the upstream engine configs and are ignored by engines that lack them.
# A new request may name only these fields (SKY-1219): the removed Mac host-CLI
# settings get a 422, and a stored run that still holds them loads without them.
class BlackboxProposer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Pi is the default coding agent of the harness step (SKY-1090).
    harness: str = BLACKBOX_HARNESS_PI
    install_command: str | None = None
    run_command: str | None = None
    max_candidates_per_iter: int | None = Field(default=None, ge=1, le=8)
    ralph: bool = True
    # The user's own CLI that runs the agent step on the user's Mac: a chat provider id, or ``acp:<agent id>``. It
    # always goes with the ``local_cli`` harness, except in a stored run of the retired box login.
    subscription_cli: RunCli | None = None
    # The CLI's own model id, as its chat list names it (SKY-1190); ``None`` runs the CLI's default model.
    subscription_model: CliModelId | None = None
    # The CLI's own effort level; ``None`` runs the CLI's default level.
    subscription_effort: str | None = Field(default=None, max_length=32, pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
    cli_setup: CliSetup | None = None

    @model_validator(mode="before")
    @classmethod
    def _drop_removed_stored_fields(cls, data: Any, info: ValidationInfo) -> Any:
        """Drop the fields that a stored run holds but this model no longer has.

        Args:
            data: The raw proposer before field validation.
            info: Validation info; its context marks a stored run's payload.

        Returns:
            For a stored payload, a copy with only the known fields; else the input unchanged.
        """
        if not isinstance(data, dict) or not (info.context or {}).get(STORED_PAYLOAD_KEY):
            return data
        return {key: value for key, value in data.items() if key in cls.model_fields}

    @model_validator(mode="before")
    @classmethod
    def _run_cli_on_the_mac(cls, data: Any, info: ValidationInfo) -> Any:
        """Give a new request that names a CLI the ``local_cli`` harness.

        Clients leave the harness out, and older ones send the box harness that
        ran the CLI before. The filled-in harness counts as the client's
        choice, so a stored request keeps it. A stored run keeps its old
        harness: :attr:`uses_box_login` tells it apart by that.

        Args:
            data: The raw proposer before field validation.
            info: Validation info; its context marks a stored run's payload.

        Returns:
            A copy with the harness and the CLI filled in, or the input unchanged.
        """
        if not isinstance(data, dict) or (info.context or {}).get(STORED_PAYLOAD_KEY):
            return data
        cli, harness = data.get("subscription_cli"), data.get("harness")
        if cli is None and isinstance(harness, str):
            cli = _CLI_ONLY_HARNESSES.get(harness)
        if cli is None or not (harness is None or harness in _PAIRED_HARNESSES):
            return data
        return {**data, "subscription_cli": run_cli_id(cli), "harness": BLACKBOX_HARNESS_LOCAL_CLI}

    @property
    def uses_box_login(self) -> bool:
        """Tell whether this is a stored run that needs the removed CLI login of a box.

        Returns:
            True when the run names a CLI but not the harness that runs it on the Mac.
        """
        return self.subscription_cli is not None and self.harness != BLACKBOX_HARNESS_LOCAL_CLI

    @model_validator(mode="after")
    def _ensure_launchable(self, info: ValidationInfo) -> BlackboxProposer:
        """Require a known harness and a run command for a custom one.

        Args:
            info: Validation context; a stored payload skips the Mac app check.

        Returns:
            The validated proposer instance.

        Raises:
            ValueError: When the harness is unknown or retired, a CLI of the
                Mac runs outside the Mac app, a custom harness has no run command,
                the ``local_cli`` harness and the CLI do not come together, or a
                CLI setting has no CLI.
        """
        if self.harness in BLACKBOX_LOCAL_HARNESSES:
            _ensure_local(info, self.harness)
        elif self.harness not in BLACKBOX_HARNESSES:
            raise ValueError(
                f"Unknown proposer harness '{self.harness}'. Known harnesses: {', '.join(BLACKBOX_HARNESSES)}."
            )
        if self.harness == BLACKBOX_HARNESS_CUSTOM and not (self.run_command or "").strip():
            raise ValueError("A custom proposer harness needs a run_command.")
        if self.harness == BLACKBOX_HARNESS_LOCAL_CLI and self.subscription_cli is None:
            raise ValueError("The local_cli harness needs a subscription_cli.")
        if self.uses_box_login and not (info.context or {}).get(STORED_PAYLOAD_KEY):
            raise ValueError(f"A subscription_cli does not run with the {self.harness} harness. Leave the harness out.")
        if self.subscription_cli is None and (
            self.subscription_model is not None or self.subscription_effort is not None or self.cli_setup is not None
        ):
            raise ValueError("subscription_model, subscription_effort and cli_setup need a subscription_cli.")
        return self

    # No return annotation: with one, openapi.json would lose the model's own schema.
    @model_serializer(mode="wrap")
    def _keep_harness_choice(self, handler: SerializerFunctionWrapHandler):
        """Leave ``harness`` out of the dump when the client did not send it.

        A repository run then uses the ``[proposer] entry`` of its contract
        file, and the stored request still tells that apart from a chosen
        harness, also a chosen Pi, the default (SKY-753). Validating the dump
        gives the same default again.

        Args:
            handler: Pydantic's default serializer.

        Returns:
            The serialized proposer.
        """
        data = handler(self)
        if "harness" not in self.model_fields_set and isinstance(data, dict):
            data.pop("harness", None)
        return data


# ShinkaEvolve's evolution knobs (island model, parent selection, archive and
# inspirations, meta notes, parallelism). Every field defaults to the upstream
# Sakana default, except ``use_text_feedback`` which is on so scorer feedback
# reaches the mutation prompts. Every new version is a harness step that writes
# whole files, so the settings carry no patch-type mix and no patch attempt
# count (SKY-1113). Stored runs that still carry them load, because Pydantic
# ignores unknown keys. ``novelty`` turns on duplicate rejection: proposals too
# close (by embedding) to an existing version are judged by the first
# optimization model and resampled when they add nothing new. Stored runs that
# still carry the removed ``editor`` setting load too (SKY-1121).
class BlackboxShinkaSettings(BaseModel):
    num_islands: int = Field(default=2, ge=1, le=8)
    migration_interval: int = Field(default=10, ge=1, le=100)
    migration_rate: float = Field(default=0.0, ge=0, le=1)
    parent_selection: Literal["weighted", "power_law", "beam_search"] = "weighted"
    parent_selection_lambda: float = Field(default=10.0, ge=0.1, le=100)
    exploitation_alpha: float = Field(default=1.0, ge=0, le=10)
    exploitation_ratio: float = Field(default=0.2, ge=0, le=1)
    num_beams: int = Field(default=5, ge=1, le=20)
    max_patch_resamples: int = Field(default=3, ge=1, le=10)
    archive_size: int = Field(default=40, ge=1, le=500)
    num_archive_inspirations: int = Field(default=1, ge=0, le=10)
    num_top_k_inspirations: int = Field(default=1, ge=0, le=10)
    elite_selection_ratio: float = Field(default=0.3, ge=0, le=1)
    use_text_feedback: bool = True
    novelty: bool = False
    code_embed_sim_threshold: float = Field(default=0.99, ge=0.5, le=1)
    max_novelty_attempts: int = Field(default=3, ge=1, le=10)
    meta_notes: bool = True
    meta_rec_interval: int = Field(default=10, ge=1, le=100)
    meta_max_recommendations: int = Field(default=5, ge=1, le=20)
    max_parallel_evaluations: int = Field(default=2, ge=1, le=8)
    max_parallel_proposals: int = Field(default=2, ge=1, le=8)


# ``auto`` explores every available engine on a budget slice, then continues
# from the best version with GEPA; ``single`` runs one named engine.
class BlackboxStrategy(BaseModel):
    mode: Literal["auto", "single"] = "auto"
    engine: str | None = None

    @model_validator(mode="after")
    def _ensure_engine_for_single(self) -> BlackboxStrategy:
        """Require an engine id when a single engine is requested.

        Returns:
            The validated strategy instance.

        Raises:
            ValueError: When ``mode`` is ``single`` and no engine is named, or
                the engine is a removed one.
        """
        if self.mode == "single" and not (self.engine or "").strip():
            raise ValueError("strategy.engine is required when mode is 'single'.")
        if self.engine in RETIRED_ENGINES:
            raise ValueError(ENGINE_RETIRED)
        return self


# Submission payload for ``POST /blackbox/run``.
class BlackboxRunRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    name: str | None = None
    description: str | None = Field(default=None, max_length=280)
    username: str | None = None
    objective: str | None = None
    background: str | None = None
    # Marks a repository run. Engines ignore it; cloning reads it back.
    recipe: Literal["repo"] | None = None
    seed_candidate: BlackboxCandidate | None = None
    scorer: BlackboxScorer
    cases: list[dict[str, Any]] | None = Field(default=None, max_length=200_000)
    # By-reference twin of ``cases`` for agent callers: a dataset already staged
    # server-side, so the rows never travel through the model's tool arguments.
    staged_dataset_id: str | None = Field(default=None, min_length=1, max_length=64)
    # A dataset from the user's library, picked by reference (SKY-1060). Submit
    # checks read access, loads its rows on the server and records the id in
    # the run's overview, so runs-by-dataset finds the run.
    source_dataset_id: str | None = Field(default=None, min_length=1, max_length=64)
    # How staged or library rows map to cases, as in the unified run's data block.
    input_fields: list[str] = Field(default_factory=list)
    expected_field: str | None = None
    seed: int | None = None
    # The train/validation/test fractions for ``cases`` (SKY-1196). Unset keeps
    # 70/15/15. Any split that sums to 1.0 is valid, also train only.
    split: SplitFractions | None = None
    budget: BlackboxBudget = Field(default_factory=BlackboxBudget)
    strategy: BlackboxStrategy = Field(default_factory=BlackboxStrategy)
    target: BlackboxTarget = Field(default_factory=BlackboxTarget)
    proposer_runtime: Literal["vercel", "docker"] = "vercel"
    sandbox_provider: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        description=(
            "The sandbox provider this run uses, one id from GET /sandbox-providers. "
            "Unset uses the deployment default. A provider this deployment does not offer is refused before any paid work."
        ),
    )
    proposer: BlackboxProposer = Field(default_factory=BlackboxProposer)
    metric_model: BlackboxMetricModel | None = None
    task_model_settings: ModelConfig | None = Field(default=None, alias="task_model_config")
    # Only a run on the user's own CLI can leave it out: that CLI answers the optimizer's model calls.
    reflection_model_settings: ModelConfig | None = Field(default=None, alias="reflection_model_config")
    # More optimization models for ShinkaEvolve (alone or as an Auto lane),
    # which picks between all of them, the reflection model first, with a
    # bandit. Other engines ignore them.
    extra_reflection_model_settings: list[ModelConfig] = Field(
        default_factory=list,
        alias="extra_reflection_model_configs",
        max_length=BLACKBOX_MAX_EXTRA_REFLECTION_MODELS,
    )
    shinka: BlackboxShinkaSettings | None = None
    token_source: Literal["managed", "byok"] = "managed"
    is_private: bool = True
    economy_mode: bool = Field(
        default=False,
        description=(
            "Send the run's managed chat model calls through OpenRouter's Batch API at half the "
            "token price. Each round of calls waits for its batch, typically minutes and at most a "
            "day, so the run finishes much later. Coding-agent proposer calls and calls on the "
            "user's own OpenRouter key run normally."
        ),
    )
    conversation_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=36,
        description=(
            "The setup chat that created this run. The run keeps it only when the submitter owns "
            "the chat; any other id is ignored. Only the chat's own user reads it unmasked, admins "
            "read it masked, and anyone else, also a new owner after a transfer, gets 404."
        ),
    )
    # The setup's metric-hardening job (SKY-356). A finished job of the same
    # owner ships its exploit suite and counts in the repository run's PR.
    hardening_job_id: str | None = Field(default=None, min_length=1, max_length=36)
    preflight_id: str | None = Field(default=None, min_length=1, max_length=64)
    preflight_fingerprint: str | None = Field(default=None, min_length=1, max_length=128)
    execution_budget_id: str | None = Field(default=None, min_length=1, max_length=64)
    execution_budget_revision: int | None = Field(default=None, ge=1)
    execution_budget_generation: int | None = Field(default=None, ge=0)
    max_cost_cents: int | None = Field(
        validation_alias=AliasChoices("max_cost_cents", "max_cost_credits"), default=None, ge=1
    )
    estimated_cents_low: int | None = Field(
        validation_alias=AliasChoices("estimated_cents_low", "estimated_credits_low"), default=None, ge=0
    )
    estimated_cents_high: int | None = Field(
        validation_alias=AliasChoices("estimated_cents_high", "estimated_credits_high"), default=None, ge=0
    )

    @model_validator(mode="before")
    @classmethod
    def _normalize_proposer_runtime(cls, data: Any) -> Any:
        """Map the retired worker selection onto the managed sandbox.

        Args:
            data: Raw request data before field validation.

        Returns:
            A copied mapping with the canonical Vercel runtime when the
            retired worker value was supplied, otherwise the input unchanged.
        """
        if isinstance(data, dict) and data.get("proposer_runtime") == "worker":
            return {**data, "proposer_runtime": "vercel"}
        return data

    @model_validator(mode="before")
    @classmethod
    def _refuse_retired_target(cls, data: Any, info: ValidationInfo) -> Any:
        """Refuse a new text or agent target before the target's own checks run.

        The target's agent checks would otherwise answer first with a harness or
        model error that hides the real reason (SKY-834).

        Args:
            data: Raw request data before field validation.
            info: Validation info; its context marks a stored run's payload.

        Returns:
            The input unchanged.

        Raises:
            ValueError: When a new request names a target other than a repository.
        """
        if not isinstance(data, dict) or (info.context or {}).get(STORED_PAYLOAD_KEY):
            return data
        target = data.get("target")
        # A request with no target is a text run, because the target kind defaults to text.
        kind = target.get("kind") if isinstance(target, dict) else getattr(target, "kind", BLACKBOX_TARGET_TEXT)
        if kind != BLACKBOX_TARGET_REPO:
            raise ValueError(TARGET_RETIRED)
        return data

    @model_validator(mode="after")
    def _ensure_starting_point(self, info: ValidationInfo) -> BlackboxRunRequest:
        """Reject starting points and limits the selected engine cannot honor.

        Args:
            info: Validation info; its context marks a stored run's payload.

        Returns:
            The validated request instance.

        Raises:
            ValueError: When a repository run sends a task model, or a local
                folder names a provider other than the local box provider
                (``settings.local_sandbox_provider``); or when an iteration cap is
                supplied outside a single ShinkaEvolve run; or when extra optimization models are sent
                to a single run of another engine; or when a library dataset
                comes with inline cases or a staged dataset; or when a
                subscription proposer asks for more parallel proposals than
                ``SUBSCRIPTION_MAX_PARALLEL_SESSIONS`` allows; or when a
                CLI is the metric's model outside the Mac app; or when the
                reflection model is missing and no CLI can stand in for it.
        """
        if self.source_dataset_id and (self.cases or self.staged_dataset_id):
            raise ValueError(ONE_DATASET)
        if self.target.kind == BLACKBOX_TARGET_REPO:
            self._ensure_repo_run()
            local = self.target.repo is not None and self.target.repo.provider == LOCAL_REPO_PROVIDER
            if local and self.sandbox_provider not in (None, settings.local_sandbox_provider):
                raise ValueError(LOCAL_FOLDER_ONLY_HERE)
            if self.task_model_settings is not None:
                raise ValueError("task_model_config does not apply to a repository run.")
        if self.budget.max_iterations is not None and (
            self.strategy.mode != "single" or self.strategy.engine not in BLACKBOX_ITERATION_LIMIT_ENGINES
        ):
            raise ValueError("An iteration limit is only supported by single ShinkaEvolve runs.")
        if (
            self.extra_reflection_model_settings
            and self.strategy.mode == "single"
            and self.strategy.engine != BLACKBOX_ENGINE_SHINKA_EVOLVE
        ):
            raise ValueError("Extra optimization models are only used by ShinkaEvolve and Auto runs.")
        if self.reflection_model_settings is None:
            if not self.proposer.subscription_cli or self.extra_reflection_model_settings:
                raise ValueError(REFLECTION_MODEL_REQUIRED)
            if self.strategy.mode == "single" and self.strategy.engine == BLACKBOX_ENGINE_SHINKA_EVOLVE:
                raise ValueError(SHINKA_NEEDS_API_MODEL)
        self._cap_subscription_proposals(stored=bool((info.context or {}).get(STORED_PAYLOAD_KEY)))
        if self.metric_model is not None:
            _ensure_local(info, BLACKBOX_HARNESS_LOCAL_CLI)
        return self

    def _cap_subscription_proposals(self, *, stored: bool) -> None:
        """Hold a subscription proposer to its CLI's parallel session cap (SKY-1248).

        A new request that sets ``max_parallel_proposals`` above the cap is refused.
        The default value, and a stored run's value, drop to the cap, so those runs
        still start or resume.

        Args:
            stored: Whether the request is a stored run's payload.

        Raises:
            ValueError: When the request sets more parallel proposals than the CLI allows.
        """
        # Staging can later replace the subscription proposer with the repository's ``[proposer]`` command, so this
        # can refuse a value for a run that uses no CLI. The request cannot see the repository file, and the user can
        # lower the value, so the cap accepts that edge case.
        cli = self.proposer.subscription_cli
        if cli is None or self.shinka is None:
            return
        cap = SUBSCRIPTION_MAX_PARALLEL_SESSIONS.get(cli, 1)
        if self.shinka.max_parallel_proposals <= cap:
            return
        if not stored and "max_parallel_proposals" in self.shinka.model_fields_set:
            raise ValueError(f"A {cli} subscription runs at most {cap} parallel proposals. Set {cap} or fewer.")
        self.shinka.max_parallel_proposals = cap

    def _ensure_repo_run(self) -> None:
        """Check the rules a repository target adds to a run.

        The starting point of a repository run is the pinned commit itself,
        so the seed is the empty patch; a supplied seed must be a patch.

        Raises:
            ValueError: When the seed is multi-part, the scorer is not Python
                code, or a single-engine run names an engine that does not
                optimize a repository.
        """
        multi_part = isinstance(self.seed_candidate, dict)
        if multi_part:
            raise ValueError("A repository run starts from its commit; a multi-part starting point does not apply.")
        if self.scorer.kind != "python":
            raise ValueError("A repository run is scored by Python code that receives the checkout's path.")
        self.seed_candidate = self.seed_candidate or ""
        if self.strategy.mode == "single" and self.strategy.engine not in BLACKBOX_REPO_ENGINES:
            raise ValueError("A repository target runs Auto or one repository engine.")


# One engine lane of a run. ``explore`` lanes share the budget; the
# ``continue`` lane resumes from the best explore result.
class BlackboxLaneResult(BaseModel):
    engine: str
    phase: Literal["explore", "continue", "single"]
    status: Literal["completed", "failed", "unavailable", "budget_exhausted", "stopped"]
    best_score: float | None = None
    scorer_runs: int = 0
    error: str | None = None


# One distinct version the run scored, in the order versions first appeared.
# ``score`` is the number the run ranked it by: the engine's validation-set
# aggregate when it recorded one (the figure the candidate tree shows), else
# the running mean over its ``evals`` scorer calls, which ``mean_score``
# always carries (``None`` on runs recorded before it existed). ``side_info``
# is what the scorer returned for it last (images as data URLs).
class BlackboxVersion(BaseModel):
    candidate: BlackboxCandidate
    score: float | None = None
    mean_score: float | None = None
    evals: int = 0
    first_run: int = 0
    side_info: dict[str, Any] = Field(default_factory=dict)


# One candidate in the engine's lineage: ``parents`` are indices into the
# same list (``None`` marks the seed), ``val_score`` is the mean validation
# score and ``discovery_evals`` the metric-call count when it appeared.
# Only the GEPA engine records lineage today.
class BlackboxCandidateNode(BaseModel):
    candidate: BlackboxCandidate
    parents: list[int | None] = Field(default_factory=list)
    val_score: float | None = None
    discovery_evals: int = 0


# One named score a scorer returned, with the feedback that explains it.
class BlackboxNamedScore(BaseModel):
    score: float
    feedback: str = ""


# The final run's fresh scores of the starting point and the winner on one case.
# ``*_observation`` is the trusted measurement of that version's run on the
# case (time in ms, each model attempt, metered service cost). ``None`` where
# nothing measured it.
class BlackboxCaseResult(BaseModel):
    index: int
    baseline_score: float | None = None
    best_score: float | None = None
    baseline_feedback: str | None = None
    best_feedback: str | None = None
    baseline_observation: dict[str, Any] | None = None
    best_observation: dict[str, Any] | None = None


# How a unified run's cases were split. Selection (the winner and the
# regression guard) used ``selection_split``; the reported scores were measured
# on ``report_split``. ``held_out`` is true only when the report used test
# cases no optimizer saw.
class UnifiedSplitCounts(BaseModel):
    train: int
    val: int
    test: int
    held_out: bool
    selection_split: Literal["val", "train", "all"]
    report_split: Literal["test", "val", "all"]


# Result persisted for a finished black-box job. The winner is chosen from the
# optimization run's scores; ``baseline_score`` / ``best_score`` come from a
# separate final run that scores the starting point and the winner afresh (on
# every case, or once each without cases). Named scores are means over cases.
class BlackboxRunResponse(BaseModel):
    optimizer_name: str
    strategy_mode: Literal["auto", "single"]
    engine_used: str
    baseline_score: float | None = None
    best_score: float | None = None
    # Positive when the run got better, in the direction below (SKY-750).
    metric_improvement: float | None = None
    # ``[metric] direction``: every score in this result is the metric's own
    # score, and for ``minimize`` a lower score is better.
    direction: Literal["maximize", "minimize"] = "maximize"
    baseline_feedback: str | None = None
    best_feedback: str | None = None
    baseline_named_scores: dict[str, BlackboxNamedScore] = Field(default_factory=dict)
    best_named_scores: dict[str, BlackboxNamedScore] = Field(default_factory=dict)
    case_results: list[BlackboxCaseResult] = Field(default_factory=list)
    case_count: int = 0
    final_scorer_runs: int = 0
    seed_candidate: BlackboxCandidate | None = None
    best_candidate: BlackboxCandidate
    regression_guard_applied: bool = False
    lanes: list[BlackboxLaneResult] = Field(default_factory=list)
    versions: list[BlackboxVersion] = Field(default_factory=list)
    # GEPA's evolutionary lineage; empty for engines that record none.
    candidate_tree: list[BlackboxCandidateNode] = Field(default_factory=list)
    total_scorer_runs: int = 0
    runtime_seconds: float
    total_tokens: int | None = None
    usage_by_model: list[ModelTokenUsage] = Field(default_factory=list)
    # Reflection-LM timing on the shared LMActivity shape. Only
    # ``reflection`` is populated — black-box engines drive no generation LM.
    lm_activity: LMActivity | None = None
    optimization_metadata: dict[str, Any] = Field(default_factory=dict)
    details: dict[str, Any] = Field(default_factory=dict)
    # How cases were split, and the selection scores measured on
    # ``split_counts.selection_split`` (``baseline_score``/``best_score``
    # stay the reported scores, on ``split_counts.report_split``).
    split_counts: UnifiedSplitCounts | None = None
    baseline_val_score: float | None = None
    best_val_score: float | None = None

    # Results stored before the final run existed carry the DSPy names for
    # their held-out scores; read them as the baseline and best scores.
    @model_validator(mode="before")
    @classmethod
    def _fold_held_out_scores(cls, data: Any) -> Any:
        """Map a stored result's held-out test metrics onto the final-run scores.

        Args:
            data: The raw result mapping.

        Returns:
            The mapping with ``baseline_score`` / ``best_score`` filled from the
            legacy fields when only those exist.
        """
        if not isinstance(data, dict):
            return data
        legacy = {"baseline_test_metric", "optimized_test_metric", "split_counts"}
        # A unified run's split_counts is the current field, not the legacy
        # DSPy SplitCounts; keep it.
        split = data.get("split_counts")
        if isinstance(split, UnifiedSplitCounts) or (isinstance(split, dict) and "selection_split" in split):
            legacy.discard("split_counts")
        if not legacy & data.keys():
            return data
        folded = {key: value for key, value in data.items() if key not in legacy}
        folded.setdefault("baseline_score", data.get("baseline_test_metric"))
        folded.setdefault("best_score", data.get("optimized_test_metric"))
        return folded

    # Results stored by the retired plateau relay strategy stay readable:
    # they open as Auto runs whose hand-off lanes ended by completing.
    @model_validator(mode="before")
    @classmethod
    def _fold_retired_relay(cls, data: Any) -> Any:
        """Map a stored relay result onto the current strategy values.

        Args:
            data: The raw result mapping.

        Returns:
            The mapping with the relay read as Auto and its lanes as explore lanes.
        """
        if not isinstance(data, dict) or data.get("strategy_mode") != "plateau":
            return data
        lanes = [
            {
                **lane,
                "phase": "explore" if lane.get("phase") == "relay" else lane.get("phase"),
                "status": "completed" if lane.get("status") == "plateaued" else lane.get("status"),
            }
            if isinstance(lane, dict)
            else lane
            for lane in data.get("lanes") or []
        ]
        return {**data, "strategy_mode": "auto", "lanes": lanes}


# One sandboxed agent run of a black-box job, as ``GET
# /optimizations/{id}/agent-runs/{run_id}`` serves it. ``transcript`` starts
# at ``transcript_offset`` so a live viewer fetches only what it lacks.
class BlackboxAgentRunResponse(BaseModel):
    run_id: int
    phase: str
    trial: int | None = None
    example_id: str | None = None
    case_id: str | None = None
    label: str = ""
    status: str
    started_at: str | None = None
    finished_at: str | None = None
    model: str | None = None
    exit_code: int | None = None
    timed_out: bool = False
    elapsed_seconds: float | None = None
    error: str | None = None
    usage: dict[str, Any] = Field(default_factory=dict)
    check: dict[str, Any] | None = None
    output: str | None = None
    transcript: str = ""
    transcript_offset: int = 0
    transcript_length: int = 0


# One file or folder of a repository run's tree at its pinned commit;
# ``size`` is a file's byte count when GitHub reports it.
class BlackboxRepoTreeEntry(BaseModel):
    path: str
    type: Literal["file", "dir"]
    size: int | None = None


# ``GET /optimizations/{id}/repository/tree``: every file and folder of a
# repository run at its pinned commit, sorted by path. ``truncated`` is
# GitHub's flag for a tree too large to list whole.
class BlackboxRepoTreeResponse(BaseModel):
    repository: str
    commit: str
    entries: list[BlackboxRepoTreeEntry]
    truncated: bool = False


# ``GET /optimizations/{id}/repository/file``: one file at a repository run's
# pinned commit. ``content`` is set only for a UTF-8 text file within the size
# cap; ``missing`` marks a path the commit lacks, which a version may add.
class BlackboxRepoFileResponse(BaseModel):
    path: str
    content: str | None = None
    binary: bool = False
    too_large: bool = False
    missing: bool = False
    size: int | None = None


# ``POST /optimizations/{id}/repository/archive``: the version to zip, sent as
# its patch text so the request names it exactly as the run recorded it.
class BlackboxRepoArchiveRequest(BaseModel):
    patch: str = Field(max_length=10 * 1024 * 1024)


# One entry of ``GET /blackbox/engines``: the catalog the wizard renders,
# with availability resolved for a repository run.
class BlackboxEngineInfo(BaseModel):
    id: str
    label: str
    description: str
    available: bool
    unavailable_reason: str | None = None
    checkpoint_recovery_supported: bool = False
    checkpoint_recovery_reason: str | None = None


class SandboxRuntimeCost(BaseModel):
    billing_basis: Literal["at_cost", "included_in_model_markup"]
    minimum_session_cents: str | None = None
    maximum_session_cents: str | None = None
    maximum_lifetime_seconds: float | None = None
    vcpus: int | None = None


class BlackboxProposerRuntimeInfo(BaseModel):
    id: Literal["vercel", "docker"]
    available: bool
    unavailable_reason: str | None = None
    cost: SandboxRuntimeCost
    checkpoint_restore_supported: bool = False
    checkpoint_restore_reason: str | None = None


class BlackboxEngineCatalogResponse(BaseModel):
    target_kind: Literal["repo"]
    sandbox_available: bool
    sandbox_reason: str | None = None
    engines: list[BlackboxEngineInfo] = Field(default_factory=list)
    # The engines Auto's execution recipe can actually invoke here: a visible
    # catalog entry is not the same as one Auto may run.
    auto_engines: list[str] = Field(default_factory=list)
    auto_available: bool = False
    auto_unavailable_reason: str | None = None
    auto_checkpoint_recovery_supported: bool = False
    auto_checkpoint_recovery_reason: str | None = None
    proposer_runtimes: list[BlackboxProposerRuntimeInfo] = Field(default_factory=list)
    upstream_revision: str | None = None
    run_recovery_eligibility: str = "Requires a supported engine, a compatible saved checkpoint, and funded headroom."
