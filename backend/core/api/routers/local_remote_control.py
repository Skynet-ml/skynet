"""Read and change the limits of phone control (SKY-1739). [INTERNAL]

Every ``/local/remote-control*`` route exists only in local mode. Hosted deployments answer 404 and leave them
out of the OpenAPI schema.

Each program on the computer can call these routes. So a route turns a limit off, but it never turns one on:
it answers with a ``change`` that waits. The desktop main process reads that change with its id, shows it in
a native dialog, and sends the proof of the person's answer to ``/confirm``. No route asks for a new phone:
only the pairing code in the backend does.
"""

from __future__ import annotations

import base64
from collections.abc import Generator
from contextlib import contextmanager
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field, StrictBool

from ...config import settings
from ...local.chat_providers.base import ChatMode
from ...local.remote import command_log, dialog_proof, policy
from ...local.remote.dialog_proof import WaitingChange
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from .local_runtime import require_local_mode

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]
_LOCAL_ONLY = [Depends(require_local_mode)]


# Request body of PUT /local/remote-control/switches/{name} and /chats/{conversation_id}.
class RemoteSwitchUpdate(BaseModel):
    on: StrictBool


# Request body of PUT /local/remote-control/max-mode. The mode full_access has its own switch.
class RemoteModeUpdate(BaseModel):
    mode: Literal["supervised", "auto_accept_edits", "auto"]


# Request body of POST /local/remote-control/folders. No path means the repositories that Skynet clones.
class RemoteFolderRequest(BaseModel):
    path: str | None = Field(default=None, min_length=1, max_length=4096)


# Request body of POST /local/remote-control/changes/{change_id}/confirm.
class RemoteChangeProof(BaseModel):
    proof: str = Field(max_length=128)


def _change_view(waiting: WaitingChange) -> dict[str, Any]:
    """Build the answer that the desktop main process shows and proves.

    Args:
        waiting: The change.

    Returns:
        Its id, action, ordered fields, challenge (base64) and expiry (Unix seconds).
    """
    return {
        "id": waiting.id,
        "action": waiting.change.action,
        "fields": [{"name": name, "value": value} for name, value in waiting.change.fields],
        "challenge": base64.b64encode(waiting.challenge).decode(),
        "expires_at": waiting.expires_at,
    }


@contextmanager
def _domain_errors() -> Generator[None]:
    """Turn the errors of the policy into API errors.

    Yields:
        Nothing.

    Raises:
        DomainError: The change is refused.
    """
    try:
        yield
    except dialog_proof.NoDialogError as exc:
        raise DomainError("local.remote.no_dialog", status=503) from exc
    except dialog_proof.ChangeEndedError as exc:
        raise DomainError("local.remote.change_ended", status=410) from exc
    except dialog_proof.WrongProofError as exc:
        raise DomainError("local.remote.not_confirmed", status=403) from exc
    except policy.FolderRefusedError as exc:
        raise DomainError("local.remote.folder_refused", status=422) from exc
    except policy.ChatMissingError as exc:
        raise DomainError("agent.conversation.not_found", status=404) from exc
    except policy.PairingEndedError as exc:
        raise DomainError("local.remote.pairing_ended", status=409) from exc
    except policy.PhoneKnownError as exc:
        raise DomainError("local.remote.phone_known", status=409) from exc


def create_local_remote_control_router(*, job_store: Any) -> APIRouter:
    """Build the router for the limits of phone control.

    Args:
        job_store: Storage backend whose ``engine`` holds the limits.

    Returns:
        A FastAPI ``APIRouter`` with the limits, the changes that wait and the command log.
    """
    router = APIRouter()
    engine = job_store.engine
    if settings.local_mode:
        # At each start, so old rows also go away when nobody uses phone control any more.
        command_log.clean_up(engine)

    def state(username: str) -> dict[str, Any]:
        """Read the limits as JSON.

        Args:
            username: The local user.

        Returns:
            Each limit, the folders, the chosen chats and the phones without their keys.
        """
        limits = policy.read_limits(engine, username)
        return {
            "enabled": limits.enabled,
            "all_chats": limits.all_chats,
            "max_mode": limits.max_mode.value,
            "full_access": limits.full_access,
            **{group: group in limits.groups for group in policy.SWITCHED_GROUPS},
            "session_approval": limits.session_approval,
            "folders": [{"id": folder.id, "path": folder.path, "kind": folder.kind} for folder in limits.folders],
            "chats": dict(limits.chats),
            "phones": [
                {"phone_id": phone.phone_id, "name": phone.name, "paired_at": phone.paired_at.isoformat()}
                for phone in limits.phones
            ],
        }

    def answer(username: str, waiting: WaitingChange | None) -> dict[str, Any]:
        """Build the answer of each route that changes something.

        Args:
            username: The local user.
            waiting: The change that waits for the person, or ``None``.

        Returns:
            ``change`` (null when nothing waits) and the ``limits`` as they are now.
        """
        return {"change": _change_view(waiting) if waiting else None, "limits": state(username)}

    @router.get("/local/remote-control", include_in_schema=False, dependencies=_LOCAL_ONLY)
    def read(user: AuthenticatedUserDep) -> dict[str, Any]:
        """Return the limits.

        Args:
            user: The signed-in local user.

        Returns:
            The limits now.
        """
        return state(user.username)

    @router.put("/local/remote-control/switches/{name}", include_in_schema=False, dependencies=_LOCAL_ONLY)
    def set_switch(name: policy.Switch, body: RemoteSwitchUpdate, user: AuthenticatedUserDep) -> dict[str, Any]:
        """Turn a switch off, or ask the person to turn it on.

        Args:
            name: The switch.
            body: The new value.
            user: The signed-in local user.

        Returns:
            The change that waits, if any, and the limits.
        """
        with _domain_errors():
            return answer(user.username, policy.set_switch(engine, user.username, name, body.on))

    @router.put("/local/remote-control/max-mode", include_in_schema=False, dependencies=_LOCAL_ONLY)
    def set_max_mode(body: RemoteModeUpdate, user: AuthenticatedUserDep) -> dict[str, Any]:
        """Lower the highest permission mode, or ask the person to raise it.

        Args:
            body: The new mode.
            user: The signed-in local user.

        Returns:
            The change that waits, if any, and the limits.
        """
        with _domain_errors():
            return answer(user.username, policy.set_max_mode(engine, user.username, ChatMode(body.mode)))

    @router.put("/local/remote-control/chats/{conversation_id}", include_in_schema=False, dependencies=_LOCAL_ONLY)
    def set_chat(conversation_id: str, body: RemoteSwitchUpdate, user: AuthenticatedUserDep) -> dict[str, Any]:
        """Take a chat out, or ask the person to put it on the phone.

        Args:
            conversation_id: The chat.
            body: Whether a phone may use the chat.
            user: The signed-in local user.

        Returns:
            The change that waits, if any, and the limits.
        """
        with _domain_errors():
            return answer(user.username, policy.set_chat(engine, user.username, conversation_id, body.on))

    @router.post("/local/remote-control/folders", include_in_schema=False, dependencies=_LOCAL_ONLY)
    def add_folder(body: RemoteFolderRequest, user: AuthenticatedUserDep) -> dict[str, Any]:
        """Ask the person to approve a folder.

        Args:
            body: The folder.
            user: The signed-in local user.

        Returns:
            The change that waits, and the limits.
        """
        with _domain_errors():
            return answer(user.username, policy.ask_folder(user.username, body.path))

    @router.delete("/local/remote-control/folders/{folder_id}", include_in_schema=False, dependencies=_LOCAL_ONLY)
    def remove_folder(folder_id: str, user: AuthenticatedUserDep) -> dict[str, Any]:
        """Take a folder away from the phone.

        Args:
            folder_id: The id of the folder.
            user: The signed-in local user.

        Returns:
            The limits.
        """
        policy.remove_folder(engine, user.username, folder_id)
        return answer(user.username, None)

    @router.delete("/local/remote-control/phones/{phone_id}", include_in_schema=False, dependencies=_LOCAL_ONLY)
    def remove_phone(phone_id: str, user: AuthenticatedUserDep) -> dict[str, Any]:
        """Remove a paired phone.

        Args:
            phone_id: The phone.
            user: The signed-in local user.

        Returns:
            The limits.
        """
        policy.remove_phone(engine, user.username, phone_id)
        return answer(user.username, None)

    @router.get("/local/remote-control/changes/{change_id}", include_in_schema=False, dependencies=_LOCAL_ONLY)
    def read_change(change_id: str, user: AuthenticatedUserDep) -> dict[str, Any]:
        """Return a change that waits, for the native dialog.

        Args:
            change_id: The id of the change.
            user: The signed-in local user.

        Returns:
            The exact values that the proof covers.
        """
        with _domain_errors():
            return _change_view(dialog_proof.read(user.username, change_id))

    @router.post("/local/remote-control/changes/{change_id}/confirm", include_in_schema=False, dependencies=_LOCAL_ONLY)
    def confirm(change_id: str, body: RemoteChangeProof, user: AuthenticatedUserDep) -> dict[str, Any]:
        """Store a change that the person allowed in the native dialog.

        Args:
            change_id: The id of the change.
            body: The proof of the desktop main process.
            user: The signed-in local user.

        Returns:
            The limits with the change.
        """
        with _domain_errors():
            policy.confirm(engine, user.username, change_id, body.proof)
        return answer(user.username, None)

    @router.delete(
        "/local/remote-control/changes/{change_id}",
        include_in_schema=False,
        dependencies=_LOCAL_ONLY,
        status_code=204,
    )
    def refuse(change_id: str, user: AuthenticatedUserDep) -> None:
        """Forget a change that the person refused.

        Args:
            change_id: The id of the change.
            user: The signed-in local user.
        """
        dialog_proof.drop(user.username, change_id)

    @router.get("/local/remote-control/log", include_in_schema=False, dependencies=_LOCAL_ONLY)
    def read_log(
        user: AuthenticatedUserDep, limit: Annotated[int, Query(ge=1, le=1000)] = 200
    ) -> dict[str, list[dict[str, Any]]]:
        """List the newest commands of the phones.

        Args:
            user: The signed-in local user.
            limit: The highest count.

        Returns:
            ``{"commands": [...]}``, newest first.
        """
        return {"commands": command_log.entries(engine, user.username, limit)}

    return router
