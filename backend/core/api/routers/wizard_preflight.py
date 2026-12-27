"""Validate wizard inputs before sharing the same paid setup path as API submissions."""

from __future__ import annotations

import copy
import json
import logging
import re
from collections.abc import Iterator
from queue import Empty, Queue
from threading import Thread
from types import SimpleNamespace
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import StreamingResponse
from pydantic import TypeAdapter, ValidationError

from ...billing import StripeBillingService
from ...billing.budget_amounts import CENT_SCALE
from ...billing.budgets import BudgetError, BudgetService
from ...billing.byok_bridge import _model_config_dicts
from ...billing.byok_vault import safe_connection_params
from ...config import settings
from ...i18n import request_locale, t_locale
from ...models import BlackboxRunRequest, BlackboxScorer
from ...models.blackbox import (
    BLACKBOX_TARGET_REPO,
    ONE_DATASET,
    TARGET_RETIRED,
    BlackboxMetricModel,
    BlackboxProposer,
)
from ...models.common import ModelConfig
from ...service_gateway.optimization.blackbox.preflight import SCORER_NOT_CHECKED
from ...storage.preflights import setup_seed
from ..agent_engine import check_subscription_clis
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from ..model_billing import enforce_local_mode_sources, enforce_raw_local_mode_sources, normalize_model_token_sources
from ..preflight_execution import (
    SETUP_NOT_CHECKED,
    WizardPreflightCheck,
    WizardPreflightRequest,
    WizardPreflightResponse,
    run_preflight,
)
from ..preflight_progress import progress_observer
from ..rate_limit import enforce_submission_rate
from ..run_refusal import failure_reason
from .execution_budgets import budget_http_error, require_funded_lease, require_one_lease
from .submissions import (
    _admit_byok_models,
    _materialize_repo_cases,
    library_repo_cases,
    staged_repo_cases,
)

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]
AcceptLanguageDep = Annotated[str | None, Header(include_in_schema=False)]
logger = logging.getLogger(__name__)
# The evaluation check skips the full run request, so its dataset fields take
# the request's own field rules here and the two checks refuse the same values.
DATASET_FIELDS = {
    name: TypeAdapter(Annotated[field.annotation, field])
    for name, field in BlackboxRunRequest.model_fields.items()
    if name in ("staged_dataset_id", "source_dataset_id", "input_fields", "expected_field")
}
# Fixed English texts that setup checks, sandbox images and budget errors emit
# without a catalog code. Stored evidence keeps them as written, so they are
# coded and worded here, at response time, for every caller's locale.
FIXED_MESSAGE_CODES = {
    "Set the model with llm(model=...) in the metric code.": "submit.preflight.scorer_model",
    "Evaluator loads; scoring waits for the first generated candidate.": "submit.preflight.scorer_ready",
    "Endpoint validated; its response will be checked with the first generated candidate.": (
        "submit.preflight.endpoint_ready"
    ),
    "Harness readiness verified; candidate execution waits for the first generated candidate.": (
        "submit.preflight.target_ready"
    ),
    "Sandbox usage is awaiting confirmation.": "submit.preflight.sandbox_usage_pending",
    "Provider or sandbox usage is awaiting final confirmation.": "submit.preflight.usage_pending",
    "Provider or sandbox usage is still awaiting final confirmation.": "submit.preflight.usage_still_pending",
    "Previous provider or sandbox usage is awaiting final confirmation.": "submit.preflight.previous_usage_pending",
    # New checks no longer emit this text: setup bills the balance (SKY-925).
    # The entry stays so stored older results still localize.
    "The spending limit cannot cover setup.": "submit.preflight.budget_setup",
    "The total budget has no remaining allowance.": "submit.preflight.budget_exhausted",
    "The account has no available funds.": "submit.preflight.no_funds",
    "The account has no available funds for additional work.": "submit.preflight.no_funds_more",
    "The account has no funded wallet.": "submit.preflight.no_wallet",
    "The account cannot fund the next operation.": "submit.preflight.cannot_fund",
    "The account has no available funds for a preview.": "submit.preflight.no_funds_preview",
    "Setup checks are incomplete.": "submit.preflight.incomplete",
    "Setup execution failed.": "submit.preflight.execution_failed",
    "The runtime did not return setup evidence.": "submit.preflight.no_evidence",
    "Setup did not return a complete set of readiness checks.": "submit.preflight.incomplete_checks",
    SETUP_NOT_CHECKED["run"]: "submit.preflight.run_setup_not_checked",
    SETUP_NOT_CHECKED["metric"]: "submit.preflight.metric_setup_not_checked",
    SCORER_NOT_CHECKED: "submit.preflight.scorer_not_checked",
}
# The budget texts with amounts in them; their groups become the catalog
# message's params. New setup checks no longer produce these texts (SKY-925).
# The patterns stay to localize stored results from earlier checks.
BUDGET_LIMIT_MESSAGE = re.compile(
    r"The next operation needs up to (?P<needed>\$[\d,]+\.\d{2}), but only "
    r"(?P<remaining>\$[\d,]+\.\d{2}) of the (?P<limit>\$[\d,]+\.\d{2}) limit remain\."
)
BUDGET_LIMIT_CODE = "submit.preflight.budget_limit"
BUDGET_SANDBOXES_MESSAGE = re.compile(
    r"The next operation needs up to (?P<needed>\$[\d,]+\.\d{2}), but this check's sandboxes hold "
    r"(?P<held>\$[\d,]+\.\d{2}) of the (?P<remaining>\$[\d,]+\.\d{2}) that remain\."
)
BUDGET_SANDBOXES_CODE = "submit.preflight.budget_sandboxes"


def _message_code(message: str | None) -> tuple[str, dict[str, str]] | None:
    """Find the catalog code and params behind a known English setup-check text.

    Args:
        message: A setup-check message as stored.

    Returns:
        The code and its params, or None when the text is not a known one.
    """
    code = FIXED_MESSAGE_CODES.get(message or "")
    if code is not None:
        return code, {}
    for pattern, pattern_code in (
        (BUDGET_LIMIT_MESSAGE, BUDGET_LIMIT_CODE),
        (BUDGET_SANDBOXES_MESSAGE, BUDGET_SANDBOXES_CODE),
    ):
        match = pattern.fullmatch(message or "")
        if match:
            return pattern_code, match.groupdict()
    return None


def _coded_check(check: WizardPreflightCheck, locale: str) -> WizardPreflightCheck:
    """Word a check whose message is a known fixed English text in ``locale``.

    Args:
        check: One setup check as stored.
        locale: The caller's locale tag.

    Returns:
        The localized check, or the unchanged check when its text is not known
        or its existing code belongs to a non-setup check.
    """
    coded = _message_code(check.message)
    if check.message_code is not None:
        if check.key == "setup":
            return check.model_copy(
                update={"message": t_locale(locale, check.message_code, **(check.message_params or {}))}
            )
        return check
    if coded is None:
        # A failure without a known text can quote any program, so it shows only the safe part (SKY-1442).
        if check.status == "failed" and check.message:
            return check.model_copy(update={"message": failure_reason(check.message)["params"]["error"]})
        return check
    code, params = coded
    return check.model_copy(
        update={"message": t_locale(locale, code, **params), "message_code": code, "message_params": params}
    )


def localize_preflight(response: WizardPreflightResponse, locale: str) -> WizardPreflightResponse:
    """Render a setup check's catalog messages in the caller's locale.

    Checks store fixed English texts, and the stored evidence is replayed to
    later callers in any language, so the wording happens here at response
    time. The stored evidence itself is not changed.

    Args:
        response: The setup check result.
        locale: The caller's locale tag.

    Returns:
        The result with its known messages worded in ``locale``.
    """
    update: dict[str, Any] = {"checks": [_coded_check(check, locale) for check in response.checks]}
    reason = response.pending_reason
    coded_reason = _message_code(reason.message) if reason is not None else None
    if reason is not None and coded_reason is not None:
        update["pending_reason"] = reason.model_copy(
            update={"message": t_locale(locale, coded_reason[0], **coded_reason[1])}
        )
    return response.model_copy(update=update)


def _require_budget_lease(request: WizardPreflightRequest, user: AuthenticatedUser, job_store: Any) -> None:
    """Refuse a budget that cannot buy the run's first lease, as submit would.

    An uncapped budget has no limit floor, but its first lease still draws on the balance.

    Args:
        request: The check request, with its budget.
        user: Budget owner.
        job_store: Store whose engine holds the budget and the wallet.

    Raises:
        DomainError: The budget's lookup error, or the refusal of
            :func:`require_funded_lease`.
    """
    try:
        budget = BudgetService(engine=job_store.engine).get(request.execution_budget_id, user.username)
    except BudgetError as error:
        raise budget_http_error(error) from error
    # As at submit, local mode has no balance gate.
    spendable = (
        None if settings.local_mode else StripeBillingService(engine=job_store.engine).spendable_cents(user.username)
    )
    if not budget.uncapped:
        # Count the spend against the limit as submit does, so that a
        # setup_in_total budget gets the same answer here and at submit.
        require_funded_lease(budget.total_cents, spendable, spent_units=int(budget.limit_spent_cents * CENT_SCALE))
    elif spendable is not None:
        require_one_lease(spendable, from_balance=True)


def checked_preflight(
    request: WizardPreflightRequest, user: AuthenticatedUser, job_store: Any
) -> WizardPreflightResponse:
    """Run one setup check, with its messages still in the Hebrew base.

    Args:
        request: Current authored inputs and the user's shared budget revision.
        user: Authenticated owner used for data, credentials, and spending.
        job_store: Store that holds staged data, connectors, the budget and the evidence.

    Returns:
        The check result.
    """
    target = request.payload.get("target")
    # The evaluation check skips the run request model, so it refuses a retired target here (SKY-834).
    # The refusal comes before the rate limit, so a refused request uses no slot.
    if not isinstance(target, dict) or target.get("kind") != BLACKBOX_TARGET_REPO:
        raise RequestValidationError(
            [{"type": "value_error", "loc": ("body", "payload", "target"), "msg": TARGET_RETIRED, "input": target}]
        )
    enforce_submission_rate(user.username)
    payload = copy.deepcopy(request.payload)
    payload["username"] = user.username
    payload["execution_budget_id"] = request.execution_budget_id
    payload["execution_budget_revision"] = request.execution_budget_revision
    if payload.get("seed") is None:
        payload["seed"] = setup_seed(request.execution_budget_id)
    if request.scope == "execution":
        try:
            typed = BlackboxRunRequest.model_validate(payload)
        except ValidationError as error:
            raise RequestValidationError(error.errors()) from error
        check_subscription_clis(typed)
        requested_source = typed.token_source
        configs, _ = normalize_model_token_sources(typed)
        enforce_local_mode_sources(typed, requested_source, configs)
        _materialize_repo_cases(typed, job_store=job_store, user=user)
        reflection = typed.reflection_model_settings
        novelty = bool(typed.shinka and typed.shinka.novelty)
        _admit_byok_models(job_store, user.username, configs, reflection, novelty)
        payload = typed.model_dump(mode="json", by_alias=True)
    else:
        # The evaluation check skips the full run request, but the sandbox
        # still reads every scorer field, so it gets the run's defaults and limits.
        try:
            scorer = BlackboxScorer.model_validate(payload.get("scorer") or {})
        except ValidationError as error:
            raise RequestValidationError(
                [{**detail, "loc": ("scorer", *detail["loc"])} for detail in error.errors()]
            ) from error
        enforce_raw_local_mode_sources(payload)
        payload["scorer"] = scorer.model_dump(mode="json", by_alias=True)
        if settings.local_mode:
            # The run request names the harness and the CLI's current id itself, so this scope does the same.
            clis: dict[str, BlackboxProposer | BlackboxMetricModel] = {}
            try:
                proposer = payload.get("proposer")
                if isinstance(proposer, dict) and proposer.get("subscription_cli"):
                    clis["proposer"] = BlackboxProposer.model_validate(proposer)
                if payload.get("metric_model"):
                    clis["metric_model"] = BlackboxMetricModel.model_validate(payload["metric_model"])
            except ValidationError as error:
                raise RequestValidationError(error.errors()) from error
            check_subscription_clis(SimpleNamespace(**clis))
            payload.update({name: model.model_dump(mode="json") for name, model in clis.items()})
        # The scorer dry run reads the first case, so a staged or library
        # dataset is inlined here exactly as the execution check inlines it.
        fields = {}
        for name, adapter in DATASET_FIELDS.items():
            if name not in payload:
                continue
            try:
                fields[name] = adapter.validate_python(payload[name])
            except ValidationError as error:
                raise RequestValidationError(
                    [{**detail, "loc": ("body", "payload", name, *detail["loc"])} for detail in error.errors()]
                ) from error
        staged_id, source_id = fields.get("staged_dataset_id"), fields.get("source_dataset_id")
        payload.pop("staged_dataset_id", None)
        payload.pop("source_dataset_id", None)
        if source_id and (staged_id or payload.get("cases")):
            raise RequestValidationError(
                [{"type": "value_error", "loc": ("body", "payload"), "msg": ONE_DATASET, "input": source_id}]
            )
        if staged_id and not payload.get("cases"):
            payload["cases"] = staged_repo_cases(
                staged_id,
                input_fields=fields.get("input_fields") or [],
                expected_field=fields.get("expected_field"),
                job_store=job_store,
                username=user.username,
            )
        elif source_id:
            payload["cases"] = library_repo_cases(
                source_id,
                input_fields=fields.get("input_fields") or [],
                expected_field=fields.get("expected_field"),
                job_store=job_store,
                user=user,
            )
        configs = []
        reflection = None
        for raw in _model_config_dicts(payload):
            try:
                config = ModelConfig.model_validate(raw)
            except ValidationError as error:
                raise RequestValidationError(error.errors()) from error
            config.token_source = config.token_source or payload.get("token_source", "managed")
            config.base_url = None
            config.extra = safe_connection_params(config.extra)
            configs.append(config)
            if raw is payload.get("reflection_model_config"):
                reflection = config
        shinka = payload.get("shinka")
        novelty = bool(shinka.get("novelty")) if isinstance(shinka, dict) else False
        _admit_byok_models(job_store, user.username, configs, reflection, novelty)
    # Submit refuses this run, so it must not pay for a setup check first (SKY-923). Like submit, the
    # check comes after the rate limit and the request checks, so both routes give the same refusal.
    _require_budget_lease(request, user, job_store)
    return run_preflight(request.model_copy(update={"payload": payload}), user, job_store)


def create_wizard_preflight_router(*, job_store: Any) -> APIRouter:
    """Build paid Continue validation using the same ledger as the eventual run."""
    router = APIRouter()

    @router.post("/wizard/preflight", response_model=WizardPreflightResponse, response_model_exclude_none=True)
    def preflight(
        request: WizardPreflightRequest, user: AuthenticatedUserDep, accept_language: AcceptLanguageDep = None
    ) -> WizardPreflightResponse:
        """Validate the current wizard stage once and return durable budget-aware evidence.

        Args:
            request: Current authored inputs and the user's shared budget revision.
            user: Authenticated owner used for data, credentials, and spending.
            accept_language: The browser's languages, used when the body names no locale.

        Returns:
            Scoped checks, reusable evidence identity, and authoritative setup spend,
            worded in the caller's locale.
        """
        target = request.payload.get("target")
        repo = target.get("repo") if isinstance(target, dict) else None
        # Same rule as ``/blackbox/run`` (SKY-693): only the MCP draft flow builds
        # an ``mcp`` contract, and that flow calls ``checked_preflight`` directly.
        if isinstance(repo, dict) and repo.get("contract_source") == "mcp":
            repo["contract_source"] = "setup_screen"
        try:
            response = checked_preflight(request, user, job_store)
        except DomainError as error:
            if error.code.startswith(("submission.byok_", "billing.byok_")):
                error.detail = t_locale(request_locale(request.locale, accept_language), error.code, **error.params)
            raise
        return localize_preflight(response, request_locale(request.locale, accept_language))

    @router.post("/wizard/preflight/stream", include_in_schema=False)
    def stream_preflight(
        request: WizardPreflightRequest, user: AuthenticatedUserDep, accept_language: AcceptLanguageDep = None
    ) -> StreamingResponse:
        """Stream actual setup phases followed by the existing authoritative result.

        Args:
            request: Current wizard inputs and budget revision.
            user: Authenticated owner of the setup request.
            accept_language: The browser's languages, used when the body names no locale.

        Returns:
            An event stream that never dispatches a second validation attempt.
        """
        events: Queue[dict[str, Any] | None] = Queue()
        locale = request_locale(request.locale, accept_language)

        def phase(value: str) -> None:
            """Queue a public execution phase for this request."""
            events.put({"event": "phase", "data": {"phase": value}})

        def execute() -> None:
            """Finish admitted work even if the viewer disconnects, preserving its billing evidence."""
            token = progress_observer.set(phase)
            try:
                result = preflight(request, user, accept_language)
                events.put({"event": "result", "data": result.model_dump(mode="json", exclude_none=True)})
            except DomainError as error:
                events.put(
                    {
                        "event": "error",
                        "data": {
                            "detail": error.detail,
                            "code": error.code,
                            "params": error.params,
                            "status": error.status_code,
                        },
                    }
                )
            except HTTPException as error:
                events.put({"event": "error", "data": {"detail": error.detail}})
            except RequestValidationError:
                events.put({"event": "error", "data": {"detail": t_locale(locale, "submit.preflight.invalid_config")}})
            except Exception:
                # The viewer sees only a generic line, so the cause must reach the log.
                logger.exception("wizard setup check stream failed")
                events.put(
                    {"event": "error", "data": {"detail": t_locale(locale, "submit.preflight.could_not_finish")}}
                )
            finally:
                progress_observer.reset(token)
                events.put(None)

        def stream() -> Iterator[str]:
            """Yield phase events and keep the connection alive during long provider calls."""
            Thread(target=execute, daemon=True, name="wizard-preflight").start()
            while True:
                try:
                    event = events.get(timeout=10)
                except Empty:
                    yield ": waiting\n\n"
                    continue
                if event is None:
                    break
                yield f"event: {event['event']}\ndata: {json.dumps(event['data'])}\n\n"

        return StreamingResponse(
            stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
        )

    return router
