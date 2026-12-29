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
from ...local import hosted_link
from ...local.chat_providers.base import ChatMode
from ...local.remote import command_log, dialog_proof, policy
from ...local.remote.bridge import Bridge
from ...local.remote.dialog_proof import WaitingChange
from ...local.remote.turns import live_turns
from ...service_gateway.agents.chat_stop import turn_runs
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
    except policy.LimitError as exc:
        # Only a pairing raises it here: phone control is off.
        raise DomainError("local.remote.pairing_ended", status=409) from exc
    except policy.PhoneKnownError as exc:
        raise DomainError("local.remote.phone_known", status=409) from exc


def create_local_remote_control_router(*, job_store: Any, bridge: Bridge | None = None) -> APIRouter:
    """Build the router for the limits of phone control.

    Args:
        job_store: Storage backend whose ``engine`` holds the limits.
        bridge: The connection to the phones, which applies each change at once. ``None`` outside local mode.

    Returns:
        A FastAPI ``APIRouter`` with the limits, the changes that wait and the command log.
    """
    router = APIRouter()
    engine = job_store.engine
    if settings.local_mode:
        # At each start, so old rows also go away when nobody uses phone control any more.
        command_log.clean_up(engine)

    def connection(username: str, is_on: bool) -> str:
        """Return the state of the connection to the phones.

        Args:
            username: The local user.
            is_on: Whether phone control is on.

        Returns:
            A ``RelayState``. A sign-in without the scope of phone control is ``unapproved`` before the server says so.
        """
        now = bridge.connection if bridge else "off"
        link = hosted_link.link_status(engine, username) if is_on and now != "online" else None
        if link is not None and hosted_link.REMOTE_SCOPE not in (link.scopes or "").split():
            return "unapproved"
        return now

    def state(username: str) -> dict[str, Any]:
        """Read the limits as JSON.

        Args:
            username: The local user.

        Returns:
            Each limit, the folders, the chosen chats and the phones without their keys. Then the state of the
            connection, ``chat_settings`` with what the window shows in the chats that a phone changed, and
            ``turn_running``, which the desktop app reads for its awake lock. A turn that waits for
            the person does not count.
        """
        limits = policy.read_limits(engine, username)
        # Such a turn can wait for days, and the computer must not stay awake for it.
        waiting = [turn.end for turn in live_turns.all_running() if turn.waits()]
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
            "supported_groups": bridge.supported_groups if bridge else [],
            "connection": connection(username, limits.enabled),
            "other_account": hosted_link.was_other_account(username),
            "connected": bridge.connected() if bridge else [],
            "chat_settings": bridge.phone_settings() if bridge else {},
            # The CLI of a stopped turn can still work after the stream of the turn ended.
            "turn_running": turn_runs(but_not=waiting) or any(turn.is_stopping() for turn in live_turns.all_running()),
        }

    def apply() -> None:
        """Let the open sessions follow a change that is stored now."""
        if bridge is not None:
            bridge.limits_changed()

    def the_bridge() -> Bridge:
        """Return the connection to the phones.

        Returns:
            The bridge.

        Raises:
            LimitError: The app has none.
        """
        if bridge is None:
            raise policy.LimitError("off")
        return bridge

    def answer(username: str, waiting: WaitingChange | None) -> dict[str, Any]:
        """Build the answer of each route that changes something.

        Args:
            username: The local user.
            waiting: The change that waits for the person, or ``None``.

        Returns:
            ``change`` (null when nothing waits) and the ``limits`` as they are now.
        """
        if waiting is None:
            apply()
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
            change = policy.confirm(engine, user.username, change_id, body.proof)
        if bridge is not None:
            bridge.change_confirmed(change)
        return {"change": None, "limits": state(user.username)}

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

    @router.post("/local/remote-control/pairing", include_in_schema=False, dependencies=_LOCAL_ONLY)
    def start_pairing(_user: AuthenticatedUserDep) -> dict[str, Any]:
        """Make a code for a new phone. It ends the code before it.

        Args:
            _user: The signed-in local user.

        Returns:
            ``id``, ``qr_text``, ``typing_code`` and ``expires_at`` in Unix seconds.

        Raises:
            DomainError: 409 when phone control is off or the computer is not signed in.
        """
        with _domain_errors():
            pairing = the_bridge().start_pairing()
        if pairing is None:
            raise DomainError("hosted_link.not_linked", status=409)
        return pairing

    @router.get("/local/remote-control/pairing/{pairing_id}", include_in_schema=False, dependencies=_LOCAL_ONLY)
    def read_pairing(pairing_id: str, _user: AuthenticatedUserDep) -> dict[str, Any]:
        """Return the state of a pairing.

        Args:
            pairing_id: The id of the pairing.
            _user: The signed-in local user.

        Returns:
            ``state``, and the change that waits for the dialog with the name and the digits of the phone.
        """
        with _domain_errors():
            now = the_bridge()
            return now.on_loop(now.pairings.view, pairing_id)

    @router.delete(
        "/local/remote-control/pairing/{pairing_id}",
        include_in_schema=False,
        dependencies=_LOCAL_ONLY,
        status_code=204,
    )
    def end_pairing(pairing_id: str, _user: AuthenticatedUserDep) -> None:
        """End a pairing.

        Args:
            pairing_id: The id of the pairing.
            _user: The signed-in local user.
        """
        with _domain_errors():
            now = the_bridge()
            now.on_loop(now.pairings.end, "refused", pairing_id)

    @router.post(
        "/local/remote-control/phones/{phone_id}/disconnect",
        include_in_schema=False,
        dependencies=_LOCAL_ONLY,
        status_code=204,
    )
    def disconnect(phone_id: str, _user: AuthenticatedUserDep) -> None:
        """Close the live session of a phone now. It stays paired.

        Args:
            phone_id: The phone.
            _user: The signed-in local user.
        """
        if bridge is not None:
            bridge.disconnect(phone_id)

    @router.get("/local/remote-control/terminals", include_in_schema=False, dependencies=_LOCAL_ONLY)
    def list_terminals(_user: AuthenticatedUserDep) -> list[dict[str, str]]:
        """List the open terminals of the phones.

        Args:
            _user: The signed-in local user.

        Returns:
            ``id``, ``phone_id``, ``phone_name``, ``folder_name`` and ``opened_at`` of each one.
        """
        return bridge.handlers["terminal"].terminals() if bridge is not None else []

    @router.delete(
        "/local/remote-control/terminals/{terminal_id}",
        include_in_schema=False,
        dependencies=_LOCAL_ONLY,
        status_code=204,
    )
    def end_terminal(terminal_id: str, _user: AuthenticatedUserDep) -> None:
        """End a terminal of a phone.

        Args:
            terminal_id: The terminal.
            _user: The signed-in local user.
        """
        if bridge is not None:
            bridge.handlers["terminal"].end_terminal(terminal_id)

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
