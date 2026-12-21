"""Authenticated model data-privacy preference endpoints. [INTERNAL]"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ...billing.byok_vault import ProviderKeyVault, ProviderKeyView
from ...billing.data_policy import DATA_POLICIES, DEFAULT_DATA_POLICY, DataPolicy
from ...storage.models import ModelPrivacyPreferenceModel
from ..auth import AuthenticatedUser, get_authenticated_user

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]


class ModelPrivacyPreference(BaseModel):
    data_policy: DataPolicy = Field(
        description=(
            "Which providers may receive prompts on platform-paid model calls: 'allow' (any provider), "
            "'deny' (only providers that neither train on nor retain prompts), or 'zdr' "
            "(zero-data-retention endpoints only). BYOK calls follow your own OpenRouter account settings."
        )
    )


KeyMode = Literal["prefer", "required", "exclusive"]


# SKY-960: one key's routing as the BYOK routing settings show it.
class ByokKeyRouting(BaseModel):
    id: str
    mode: KeyMode = Field(description="prefer, required or exclusive (SKY-959).")
    is_fallback: bool = Field(description="Always false: Skynet no longer tries a key after its managed route.")
    allowed_models: list[str] | None = Field(description="Always null: every key serves every model.")


# SKY-960: the routing of each key.
class ByokRouting(BaseModel):
    keys: list[ByokKeyRouting]


# SKY-960: a change to one key's routing; a field that is not sent stays as it is.
class ByokKeyRoutingUpdate(BaseModel):
    mode: KeyMode | None = None


def _key_routing(view: ProviderKeyView) -> ByokKeyRouting:
    """Return one key's routing in the settings shape.

    Args:
        view: The masked key.

    Returns:
        The key's mode. The fallback flag is always false and the allowed
        models always null, because the app ignores the stored values.
    """
    mode: KeyMode = "prefer"
    if view.is_exclusive:
        mode = "exclusive"
    elif view.is_required or view.is_byok_only:
        # A stored BYOK only flag acts like required, so Settings shows it so.
        mode = "required"
    return ByokKeyRouting(id=view.id, mode=mode, is_fallback=False, allowed_models=None)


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
            The routing of each key, in key order.
        """
        vault = ProviderKeyVault(engine=job_store.engine)
        keys = [_key_routing(view) for view in vault.list_keys(username).keys]
        return ByokRouting(keys=keys)

    @router.get("/account/byok-routing", response_model=ByokRouting, summary="Read the caller's BYOK routing")
    def get_byok_routing(user: AuthenticatedUserDep) -> ByokRouting:
        """Return the routing of each of the caller's keys.

        Args:
            user: Authenticated caller.

        Returns:
            The caller's BYOK routing.
        """
        return routing(user.username)

    # Excluded by name in desktop_auth, so a desktop sync token cannot reroute a key's spend.
    @router.patch(
        "/billing/byok/keys/{key_id}/routing",
        response_model=ByokKeyRouting,
        summary="Change one key's mode",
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
            DomainError: 404 when the caller has no such key.
        """
        mode = body.mode
        view = ProviderKeyVault(engine=job_store.engine).update_key(
            user.username,
            key_id,
            is_required=None if mode is None else mode == "required",
            is_exclusive=None if mode is None else mode == "exclusive",
        )
        return _key_routing(view)

    return router
