"""Foundational Pydantic models used across every domain.

Split out of the old ``backend/core/models.py`` per AGENTS.md. Contains
the primitive building blocks (mappings, model configs, split specs,
status enum) that every other model file depends on. Cross-file string
constants live in :mod:`core.models.constants`.
"""

from __future__ import annotations

import math
from enum import StrEnum
from typing import Annotated, Any, Literal, get_args

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationInfo,
    field_validator,
    model_validator,
)

OptimizationType = Literal["blackbox"]
Composition = Literal["single"]
ProviderSort = Literal["price", "throughput", "latency"]
# The chat providers whose CLI can run a local optimization run's agent step on the user's Mac. An agent that the
# user added from the ACP registry is ``acp:<agent id>``.
RUN_CLI_PROVIDERS = ("claude-code", "codex-cli", "antigravity", "copilot", "opencode", "kiro", "pi", "muse", "fx")
RUN_CLI_PATTERN = rf"^(?:{'|'.join(RUN_CLI_PROVIDERS)}|acp:[a-z0-9][a-z0-9._-]*)$"
# The names that older drafts, stored runs and clients use for the same CLIs. OpenCode v1 and v2 are one provider.
_RUN_CLI_ALIASES = {"claude": "claude-code", "codex": "codex-cli", "opencode_v2": "opencode"}
# A model id goes to the CLI as one argument, so it may not start like a flag or hold a control character. The
# rest is open, because each CLI names its models its own way.
CLI_MODEL_PATTERN = r"^[^\-\s\x00-\x1f\x7f][^\x00-\x1f\x7f]*$"


def run_cli_id(value: Any) -> Any:
    """Return the chat provider id of a CLI name, also of an older name for it.

    Args:
        value: The raw CLI name.

    Returns:
        The provider id for an older name; any other value unchanged.
    """
    return _RUN_CLI_ALIASES.get(value, value) if isinstance(value, str) else value


RunCli = Annotated[str, BeforeValidator(run_cli_id), StringConstraints(max_length=128, pattern=RUN_CLI_PATTERN)]
CliModelId = Annotated[str, StringConstraints(min_length=1, max_length=256, pattern=CLI_MODEL_PATTERN)]
# A stored run's payload passes this key in its validation context; :mod:`core.models.blackbox` explains why.
STORED_PAYLOAD_KEY = "stored_payload"
# A CLI login stays out of every box that runs the user's code or a metric (SKY-1247), and Antigravity's terms
# forbid its harness as a model backend for another program (SKY-1246). So only the proposer takes a subscription.
SUBSCRIPTION_PROPOSER_ONLY = "A CLI subscription runs only the proposer. Pick a managed or BYOK model here."
PROVIDER_SORTS: tuple[str, ...] = get_args(ProviderSort)


def cli_model_name(cli: str, model: str | None) -> str:
    """Return the name under which a run reports a model of the user's own CLI.

    Args:
        cli: The CLI's chat provider id.
        model: The CLI's model id, or ``None`` for its default model.

    Returns:
        A name that is never empty.
    """
    return model or f"{cli}/default"


def is_subscription_model_id(name: str) -> bool:
    """Tell whether ``name`` is a removed ``subscription/<cli>/<model>`` id (SKY-1208).

    Slashes are stripped the way :meth:`ModelConfig.normalized_identifier` strips
    them, so ``/subscription/...`` counts too.

    Args:
        name: The model name.

    Returns:
        True when the name starts with ``subscription/`` in any case.
    """
    return name.strip().strip("/").lower().startswith("subscription/")


class ColumnMapping(BaseModel):
    """Describe how dataframe columns map onto DSPy signature fields.

    ``inputs`` / ``outputs`` are plural mappings — ``{signature_field: column_name}``
    — because a single signature can have multiple input or output fields.
    """

    inputs: dict[str, str] = Field(default_factory=dict)
    outputs: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _ensure_non_empty(self) -> ColumnMapping:
        """Reject empty inputs, shared signature fields, or shared dataset columns.

        Returns:
            The validated mapping instance.

        Raises:
            ValueError: When ``inputs`` is empty, when a signature field name
                appears in both ``inputs`` and ``outputs``, or when ``inputs``
                and ``outputs`` reuse the same dataset column.
        """
        if not self.inputs:
            raise ValueError("At least one input column must be specified.")
        shared_fields = self.inputs.keys() & self.outputs.keys()
        if shared_fields:
            raise ValueError(f"Signature fields cannot be both input and output: {sorted(shared_fields)}")
        shared_columns = set(self.inputs.values()) & set(self.outputs.values())
        if shared_columns:
            raise ValueError(
                f"Input and output column mappings must not reuse the same columns: {sorted(shared_columns)}"
            )
        return self


# OpenRouter's per-request provider routing for one model (SKY-961). No class
# docstring: it would become this schema's OpenAPI description.
class ProviderRouting(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order: list[str] = Field(default_factory=list)
    only: list[str] = Field(default_factory=list)
    ignore: list[str] = Field(default_factory=list)
    allow_fallbacks: bool = True
    sort: ProviderSort | None = None


class ModelConfig(BaseModel):
    """Configuration block for language-model/backbone selection."""

    name: str
    token_source: Literal["managed", "byok"] | None = None
    byok_provider: str | None = None
    base_url: str | None = None
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    max_tokens: int | None = Field(default=None, ge=1)
    extra: dict[str, Any] = Field(default_factory=dict)
    provider_routing: ProviderRouting | None = None

    @model_validator(mode="before")
    @classmethod
    def _refuse_subscription_cli(cls, data: Any, info: ValidationInfo) -> Any:
        """Refuse a model on a CLI subscription; a stored run's payload loses the field instead.

        Args:
            data: The raw model config before field validation.
            info: Validation info; its context marks a stored run's payload.

        Returns:
            The input, without ``subscription_cli`` for a stored payload.

        Raises:
            ValueError: When a new request names a ``subscription_cli``.
        """
        if not isinstance(data, dict) or data.get("subscription_cli") is None:
            return data
        if (info.context or {}).get(STORED_PAYLOAD_KEY):
            return {key: value for key, value in data.items() if key != "subscription_cli"}
        raise ValueError(SUBSCRIPTION_PROPOSER_ONLY)

    @field_validator("name")
    @classmethod
    def _refuse_subscription_id(cls, value: str) -> str:
        """Refuse a ``subscription/<cli>/<model>`` id, whose CLI relay is removed (SKY-1208).

        Args:
            value: The model name.

        Returns:
            ``value`` unchanged.

        Raises:
            ValueError: When ``value`` starts with ``subscription/``, also after a leading ``/``.
        """
        if is_subscription_model_id(value):
            raise ValueError("CLI subscription models are no longer supported. Pick a managed or BYOK model.")
        return value

    def normalized_identifier(self) -> str:
        """Return the LiteLLM identifier with any leading or trailing slashes stripped.

        Returns:
            ``name`` with any leading or trailing ``/`` characters stripped.
        """
        return self.name.strip("/")


class SplitFractions(BaseModel):
    """Train/val/test fraction spec."""

    train: float = 0.7
    val: float = 0.15
    test: float = 0.15

    @model_validator(mode="after")
    def _validate(self) -> SplitFractions:
        """Reject negative or non-finite fractions, or fractions that do not sum to 1.0.

        Returns:
            The validated fractions instance.

        Raises:
            ValueError: When any fraction is negative, NaN or infinite, or
                when ``train``, ``val`` and ``test`` do not sum to 1.0.
        """
        parts = [self.train, self.val, self.test]
        # NaN fails every comparison, so the sum check alone would let it through (SKY-1196).
        if any(not math.isfinite(part) for part in parts):
            raise ValueError("Split fractions must be finite numbers.")
        if any(part < 0 for part in parts):
            raise ValueError("Split fractions must be non-negative.")
        total = sum(parts)
        if abs(total - 1.0) > 1e-6:
            raise ValueError("Split fractions must sum to 1.0.")
        return self


class SplitCounts(BaseModel):
    """Container for the number of examples in each dataset split."""

    train: int
    val: int
    test: int


class OptimizationStatus(StrEnum):
    """Enumerate background job states."""

    pending = "pending"
    validating = "validating"
    running = "running"
    success = "success"
    failed = "failed"
    cancelled = "cancelled"
    paused = "paused"
    stopped = "stopped"


class BulkDeleteByIdsRequest(BaseModel):
    """Request body for the id-keyed bulk-delete endpoints (datasets, staged uploads, chats)."""

    ids: list[str] = Field(default_factory=list)


class BulkDeleteByIdsSkipped(BaseModel):
    """One entry in the ``skipped`` list of an id-keyed bulk-delete response."""

    id: str
    reason: str


class BulkDeleteByIdsResponse(BaseModel):
    """Response payload for the id-keyed bulk-delete endpoints."""

    deleted: list[str] = Field(default_factory=list)
    skipped: list[BulkDeleteByIdsSkipped] = Field(default_factory=list)
