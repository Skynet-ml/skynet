"""Authenticated model data-privacy preference endpoints. [INTERNAL]"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy.orm import Session

from ...billing.byok_vault import (
    MAX_ALLOWED_MODELS,
    MAX_MODEL_ID_LENGTH,
    ProviderKeyVault,
    ProviderKeyView,
    clean_allowed_models,
)
from ...billing.data_policy import DATA_POLICIES, DEFAULT_DATA_POLICY, DataPolicy
from ...storage.models import ModelPrivacyPreferenceModel
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]


class ModelPrivacyPreference(BaseModel):
    data_policy: DataPolicy = Field(
        description=(
            "Which providers may receive prompts on platform-paid model calls: 'allow' (any provider), "
            "'deny' (only providers that neither train on nor retain prompts), or 'zdr' "
            "(zero-data-retention endpoints only). BYOK calls follow your own OpenRouter account settings."
        )
    )


KeyMode = Literal["prefer", "required", "byok_only", "exclusive"]
ModelId = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_MODEL_ID_LENGTH)]


# SKY-960: one key's routing as the BYOK routing settings show it.
class ByokKeyRouting(BaseModel):
    id: str
    mode: KeyMode = Field(description="prefer, required, byok_only or exclusive (SKY-959).")
    is_fallback: bool = Field(description="Try the key after Skynet's managed route.")
    allowed_models: list[str] | None = Field(description="The model ids the key serves; null means every model.")


# SKY-960: the account's BYOK only switch and the routing of each key.
class ByokRouting(BaseModel):
    byok_only: bool = Field(description="No model call of the account uses Skynet's managed route.")
    keys: list[ByokKeyRouting]


# SKY-960: the new state of the account's BYOK only switch.
class ByokOnlyUpdate(BaseModel):
    byok_only: bool


# SKY-960: a change to one key's routing; a field that is not sent stays as it is.
class ByokKeyRoutingUpdate(BaseModel):
    mode: KeyMode | None = None
    is_fallback: bool | None = None
    allowed_models: list[ModelId] | None = Field(
        default=None,
        min_length=1,
        max_length=MAX_ALLOWED_MODELS,
        description="The model ids the key serves. Send null to let the key serve every model.",
    )


def _key_routing(view: ProviderKeyView) -> ByokKeyRouting:
    """Return one key's routing in the settings shape.

    Args:
        view: The masked key.

    Returns:
        The key's mode, fallback flag and allowed models.
    """
    mode: KeyMode = "prefer"
    if view.is_exclusive:
        mode = "exclusive"
    elif view.is_byok_only:
        mode = "byok_only"
    elif view.is_required:
        mode = "required"
    return ByokKeyRouting(id=view.id, mode=mode, is_fallback=view.is_fallback, allowed_models=view.allowed_models)


def create_model_privacy_router(*, job_store) -> APIRouter:
    """Build the caller-scoped model privacy preference router.

    Args:
        job_store: Job-store instance whose ORM engine persists preferences.

    Returns:
        A router exposing get and put operations for the authenticated caller.
    """
    router = APIRouter()

    @router.get(
        "/account/model-privacy",
        response_model=ModelPrivacyPreference,
        summary="Read which model providers may receive the caller's prompts",
    )
    def get_model_privacy(user: AuthenticatedUserDep) -> ModelPrivacyPreference:
        """Return the caller's effective setting, ``deny`` when never set.

        Args:
            user: Authenticated caller whose setting is requested.

        Returns:
            The effective model data policy.
        """
        with Session(job_store.engine) as session:
            row = session.get(ModelPrivacyPreferenceModel, user.username)
        stored = row.data_policy if row is not None else DEFAULT_DATA_POLICY
        return ModelPrivacyPreference(data_policy=stored if stored in DATA_POLICIES else DEFAULT_DATA_POLICY)

    @router.put(
        "/account/model-privacy",
        response_model=ModelPrivacyPreference,
        summary="Set which model providers may receive the caller's prompts",
    )
    def put_model_privacy(body: ModelPrivacyPreference, user: AuthenticatedUserDep) -> ModelPrivacyPreference:
        """Persist the caller's setting; it applies to model calls started afterwards.

        Args:
            body: The new data policy.
            user: Authenticated caller whose setting is updated.

        Returns:
            The stored data policy.
        """
        with Session(job_store.engine) as session:
            row = session.get(ModelPrivacyPreferenceModel, user.username)
            if row is None:
                row = ModelPrivacyPreferenceModel(username=user.username)
                session.add(row)
            row.data_policy = body.data_policy
            row.updated_at = datetime.now(UTC)
            session.commit()
        return ModelPrivacyPreference(data_policy=body.data_policy)

    def routing(username: str) -> ByokRouting:
        """Return the account's BYOK routing.

        Args:
            username: The account.

        Returns:
            The BYOK only switch and the routing of each key, in key order.
        """
        vault = ProviderKeyVault(engine=job_store.engine)
        keys = [_key_routing(view) for view in vault.list_keys(username).keys]
        return ByokRouting(byok_only=vault.account_byok_only(username), keys=keys)

    @router.get("/account/byok-routing", response_model=ByokRouting, summary="Read the caller's BYOK routing")
    def get_byok_routing(user: AuthenticatedUserDep) -> ByokRouting:
        """Return the caller's BYOK only switch and the routing of each key.

        Args:
            user: Authenticated caller.

        Returns:
            The caller's BYOK routing.
        """
        return routing(user.username)

    @router.put(
        "/account/byok-routing", response_model=ByokRouting, summary="Turn the caller's BYOK only switch on or off"
    )
    def put_byok_routing(body: ByokOnlyUpdate, user: AuthenticatedUserDep) -> ByokRouting:
        """Store the caller's BYOK only switch; it also stops queued managed runs at their next start.

        Args:
            body: The new switch state.
            user: Authenticated caller.

        Returns:
            The caller's BYOK routing.
        """
        ProviderKeyVault(engine=job_store.engine).set_account_byok_only(user.username, body.byok_only)
        return routing(user.username)

    # Under /billing/byok/keys, so a desktop sync token cannot reroute a key's spend.
    @router.patch(
        "/billing/byok/keys/{key_id}/routing",
        response_model=ByokKeyRouting,
        summary="Change one key's mode, fallback flag or allowed models",
    )
    def patch_byok_key_routing(key_id: str, body: ByokKeyRoutingUpdate, user: AuthenticatedUserDep) -> ByokKeyRouting:
        """Change one of the caller's keys' routing.

        Args:
            key_id: Id of the key.
            body: The fields to change.
            user: Authenticated caller.

        Returns:
            The key's routing after the change.

        Raises:
            DomainError: 404 when the caller has no such key; 422 when the
                models list is invalid, or a fallback key would be BYOK only
                or exclusive.
        """
        try:
            models = clean_allowed_models(body.allowed_models)
        except ValueError as error:
            raise DomainError("billing.byok_allowed_models_invalid", status=422) from error
        flags = {}
        if body.mode is not None:
            flags = {f"is_{mode}": body.mode == mode for mode in ("required", "byok_only", "exclusive")}
        try:
            view = ProviderKeyVault(engine=job_store.engine).update_key(
                user.username,
                key_id,
                is_fallback=body.is_fallback,
                allowed_models=models,
                clear_allowed_models="allowed_models" in body.model_fields_set and models is None,
                **flags,
            )
        except ValueError as error:
            raise DomainError("billing.byok_fallback_mode_conflict", status=422) from error
        return _key_routing(view)

    return router
