"""Computers and phones that are paired for phone control, and the relay between them. [INTERNAL]

SKY-1736 stores the devices. SKY-1700 passes their encrypted messages:
:mod:`core.remote_control.relay` does the work.

Three callers, each with its own routes:

* **The computer:** a desktop link with the ``remote`` scope, which only a
  browser approval gives. It proves its key, turns phone control off, adds a
  phone after "Allow" and confirms a removal. Each route after the proof also
  needs the link that proved the key.
* **The phone:** a phone session. It lists the computers, removes one, and ends its own pairing.
  In the relay it reads ``events`` and sends ``commands``. The computer does the reverse.
* **The web:** a browser session. It can only list and remove.

A personal API token opens none of them. The scope is a second barrier only:
the pairing between the two devices is what stops a stolen account. No GET
changes a pairing. The relay routes never repeat a message in an error.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Annotated, Any, Literal, TypeVar

from fastapi import APIRouter, BackgroundTasks, Depends, Header, Request
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy.orm import Session
from starlette.responses import StreamingResponse

from ...config import settings
from ...notifications.catalog import PHONE_PAIRED
from ...notifications.dispatch import notify
from ...notifications.email_render import absolute_url
from ...remote_control import registry
from ...remote_control.pairing import MAX_PHONE_NAME_CHARACTERS, RemoteControlError, read_phone_name
from ...remote_control.relay import MAX_BATCH_MESSAGES, Relay, RelayStore, RelayStream
from ...storage.models import RemotePhoneModel
from .. import phone_auth
from ..auth import AuthenticatedUser, get_authenticated_user
from ..desktop_auth import REMOTE_SCOPE, DesktopPrincipal, as_utc, get_desktop_principal
from ..errors import DomainError
from .desktop_link import _SECURITY_SETTINGS_PATH, LinkNotice, _limit, _notice_html, _send_notice

_CHALLENGES_PER_HOUR = 60
_Batch = TypeVar("_Batch", bound=BaseModel)
# JSON around the messages of a full batch: links, quotes and escapes.
_BATCH_ENVELOPE_BYTES = 64 * 1024


def _contract_phone_name(value: str) -> str:
    """Accept only a phone name that the pairing contract accepts, unchanged.

    Args:
        value: Name from the request.

    Returns:
        The same name.

    Raises:
        ValueError: The contract refuses the name.
    """
    try:
        return read_phone_name(value)
    except RemoteControlError as error:
        raise ValueError("a phone name needs the form of the pairing contract") from error


def _clean_name(value: str) -> str:
    """Strip a computer name and refuse one that is empty or can change the text around it.

    Args:
        value: Name from the request.

    Returns:
        The stripped name.

    Raises:
        ValueError: The name is empty, or has a control, line or direction character.
    """
    name = value.strip()
    # Letters and emoji can need a joiner, which is a format character too.
    text = name.replace("\u200c", "").replace("\u200d", "")
    if not text or any(unicodedata.category(char) in {"Cc", "Cf", "Cs", "Zl", "Zp"} for char in text):
        raise ValueError("a name needs visible characters only")
    return name


ComputerName = Annotated[str, Field(min_length=1, max_length=128), AfterValidator(_clean_name)]
PhoneName = Annotated[
    str, Field(min_length=1, max_length=MAX_PHONE_NAME_CHARACTERS), AfterValidator(_contract_phone_name)
]
PublicKey = Annotated[
    str,
    Field(max_length=128, description="P-256 public key: base64url, no padding, of the 65 byte uncompressed point."),
]

ComputerDep = Annotated[DesktopPrincipal, Depends(get_desktop_principal(REMOTE_SCOPE))]
UserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]
LastEventId = Annotated[
    str | None,
    Header(
        alias="Last-Event-ID",
        description="The last SSE id that the caller got. Without it, a new session starts and nothing waits.",
    ),
]

_MESSAGE_SCHEMA = {
    "type": "string",
    "description": "One message of `contracts/remote-control`, as its JSON text. The server reads only its header.",
}


def _batch_docs(items: dict[str, Any], **limits: int) -> dict[str, Any]:
    """Describe the body of a batch route, which reads its body itself to stop at the size limit.

    Args:
        items: Schema of one message in the batch.
        **limits: More limits of the list.

    Returns:
        The additions to the OpenAPI operation.
    """
    batch = {"type": "array", "items": items, "maxItems": MAX_BATCH_MESSAGES, **limits}
    schema = {"type": "object", "required": ["messages"], "properties": {"messages": batch}}
    return {"requestBody": {"required": True, "content": {"application/json": {"schema": schema}}}}


_COMMAND_DOCS = _batch_docs(_MESSAGE_SCHEMA, minItems=1)
_EVENT_DOCS = _batch_docs(_MESSAGE_SCHEMA)
_EVENT_DOCS["requestBody"]["content"]["application/json"]["schema"]["properties"] |= {
    "phone_id": {"type": "string", "description": "The paired phone, for messages of a session."},
    "phone_link_id": {"type": "string", "description": "The phone of a pairing request, for pairing messages."},
}
_STREAM_DOCS: dict[int | str, dict[str, Any]] = {
    200: {
        "description": (
            "SSE stream. `ready` comes first, then `message` for each message. `closed` gives the code of the end. "
            "A comment comes after 20 seconds with nothing to send. `contracts/remote-control/relay.md` has all events."
        ),
        "content": {"text/event-stream": {"schema": {"type": "string"}}},
    }
}


# The bodies of the two batch routes. These classes are not in the OpenAPI document.
class _CommandBatch(BaseModel):
    messages: list[str] = Field(min_length=1)


class _EventBatch(BaseModel):
    messages: list[str]
    phone_id: str | None = None
    phone_link_id: str | None = None


class BatchSent(BaseModel):
    sent: int = Field(description="Messages that are new. A repeat of an earlier batch adds nothing.")


class PairingOffer(BaseModel):
    offer_id: str = Field(
        pattern=r"^[A-Za-z0-9_-]{1,64}$",
        description="A name of the computer for this offer. It comes back with each request of a phone.",
    )
    offer: str = Field(max_length=8192, description="The `pair.offer` message, as its JSON text.")


# The id characters are the ones that Apple takes in ``apns-collapse-id`` and that the app reads in a path.
class PushSignal(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["needs_you", "answered", "done", "failed"] = Field(
        description="What happened. `answered` shows nothing: it removes the notification of the earlier `needs_you`."
    )
    chat_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$", description="The chat on the computer. It has no title.")
    event_id: str = Field(
        pattern=r"^[A-Za-z0-9_:-]{1,64}$",
        description="One push for each event. For `answered`, the event of the earlier `needs_you`.",
    )
    skip_phone_ids: list[Annotated[str, Field(max_length=200)]] = Field(
        default=[], max_length=20, description="The phones that show the chat now and need no push."
    )
    signature: str = Field(max_length=128, description="Signature of the computer key over the signal, as base64url.")


class ComputerChallenge(BaseModel):
    challenge: str = Field(
        description="32 random bytes to sign, as base64url with no padding. For one use, by this link only."
    )
    expires_in: int = Field(description="Lifetime in seconds.")


class ComputerRegistration(BaseModel):
    challenge: str = Field(max_length=128, description="The open challenge of this link.")
    public_key: PublicKey
    signature: str = Field(
        max_length=256,
        description=(
            "ECDSA P-256 with SHA-256, raw `r` and `s` (64 bytes), as base64url with no padding. It signs the canonical "
            "bytes of contracts/remote-control with the label `skynet-remote/server/register` and the fields "
            "challenge bytes, computer id, link id."
        ),
    )
    name: ComputerName = Field(description="Computer name that the account sees.")
    platform: Literal["mac", "windows"]


class RegisteredComputer(BaseModel):
    id: str = Field(description="Computer id of the pairing contract, made from the public key.")
    name: str
    enabled: bool


class PhoneRegistration(BaseModel):
    phone_link_id: str = Field(max_length=40, description="Link id of the phone session that paired.")
    name: PhoneName = Field(description="Phone name from the pairing.")
    device_public_key: PublicKey
    command_public_key: PublicKey


class ComputerPhone(BaseModel):
    id: str = Field(description="Id of the pairing.")
    phone_id: str = Field(description="Phone id of the pairing contract, made from the two public keys.")
    phone_link_id: str
    name: str
    device_public_key: str
    command_public_key: str
    created_at: datetime
    removed: bool = Field(
        description="True when the computer must delete this phone and confirm it: it was removed, or it signed out."
    )


class PhoneList(BaseModel):
    phone_ids: list[Annotated[str, Field(pattern=r"^[a-z2-7]{32}$")]] = Field(
        max_length=1000, description="Phone id of the pairing contract, for each phone that is paired on the computer."
    )


class PhoneComputer(BaseModel):
    name: str
    removal_id: str = Field(description="Removes the computer. It is random and says nothing about the computer.")
    paired: bool = Field(description="False: the phone is not paired, and each field below is null.")
    id: str | None = None
    pairing_id: str | None = Field(default=None, description="Id of the pairing of this phone.")
    platform: str | None = Field(default=None, description="`mac` or `windows`.")
    enabled: bool | None = Field(
        default=None, description="Whether phone control is on. False for a computer that signed out."
    )
    last_seen_at: datetime | None = None


class PairedPhone(BaseModel):
    id: str = Field(description="Id of the pairing.")
    name: str
    created_at: datetime
    removed: bool = Field(description="True after a removal that the computer did not confirm yet.")
    signed_out: bool = Field(description="True when nobody removed the phone, but its sign-in ended.")


class ComputerWithPhones(BaseModel):
    id: str
    removal_id: str = Field(description="Removes the computer.")
    name: str
    platform: str = Field(description="`mac` or `windows`.")
    enabled: bool = Field(description="Whether phone control is on. False for a computer that signed out.")
    signed_out: bool = Field(description="True when the sign-in of the computer ended.")
    removed: bool = Field(
        description="True when the computer was removed, or has a new key. It comes only with phones whose "
        "removal it did not confirm, for 24 hours at most, and nobody can remove it again."
    )
    last_seen_at: datetime
    phones: list[PairedPhone]


def _paired_notice(to: str, phone: str, computer: str) -> LinkNotice:
    """Build the security email for a new paired phone.

    Args:
        to: Account email.
        phone: Phone name.
        computer: Computer name.

    Returns:
        The ``(to, subject, body, html)`` of the notice.
    """
    subject = "A phone can now control your computer"
    paired = f'The phone "{phone}" is now paired with the computer "{computer}". It can control agents there.'
    action = "If you did not pair this phone, open Settings > Security on the Skynet website and remove it."
    url = absolute_url(_SECURITY_SETTINGS_PATH)
    html_body = _notice_html(subject, f"{paired} {action}", "warn", ("Remove this phone", url))
    return LinkNotice(to, subject, f"{paired}\n\n{action}\n\n{url}", html_body)


def _require_web(request: Request, user: AuthenticatedUser) -> None:
    """Refuse each caller that is not a person in a browser.

    Args:
        request: Incoming request; it says how the caller signed in.
        user: The caller.

    Raises:
        DomainError: 403 ``desktop.session_required`` for an API token and for
            the session token of a chat on a linked computer.
    """
    if user.desktop or getattr(request.state, "auth_channel", None) == "api_token":
        raise DomainError("desktop.session_required", status=403)


def _require_phone(user: AuthenticatedUser) -> str:
    """Refuse each caller that is not a phone.

    Args:
        user: The caller.

    Returns:
        The link of the phone session.

    Raises:
        DomainError: 403 ``auth.phone_session_required``.
    """
    if not user.phone or user.link_id is None:
        raise DomainError("auth.phone_session_required", status=403)
    return user.link_id


async def _read_batch(request: Request, model: type[_Batch], texts: Callable[[_Batch], list[str]]) -> _Batch:
    """Read a batch and stop at the size limit.

    Args:
        request: Incoming request.
        model: The form of the body.
        texts: Gives the messages of a batch.

    Returns:
        The batch.

    Raises:
        DomainError: 413 ``remote.batch_too_large`` with the limit and its
            unit, or 400 ``remote.invalid_message``. Neither repeats a part of
            the body.
    """
    limit = settings.remote_control_max_batch_bytes
    too_large = DomainError("remote.batch_too_large", status=413, limit=limit, unit="bytes")
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > limit + _BATCH_ENVELOPE_BYTES:
            raise too_large
    try:
        batch = model.model_validate_json(bytes(body))
        messages = texts(batch)
        size = sum(len(text.encode()) for text in messages)
    except (ValidationError, ValueError):
        raise DomainError("remote.invalid_message", status=400) from None
    if size > limit:
        raise too_large
    if len(messages) > MAX_BATCH_MESSAGES:
        raise DomainError("remote.batch_too_large", status=413, limit=MAX_BATCH_MESSAGES, unit="messages")
    return batch


def create_remote_control_router(*, job_store, relay_store: RelayStore | None = None) -> APIRouter:
    """Build the router for paired computers and phones.

    Args:
        job_store: Job-store instance whose ORM engine backs the routes.
        relay_store: Where relay messages wait; the settings choose it when not given.

    Returns:
        A FastAPI ``APIRouter`` with the computer, phone and web routes.
    """
    router = APIRouter(prefix="/remote-control")
    relay = Relay(job_store, relay_store)

    @router.post("/challenge", response_model=ComputerChallenge, summary="Get a challenge for the computer key")
    def challenge(computer: ComputerDep) -> ComputerChallenge:
        """Issue the one open challenge of this link.

        Args:
            computer: Desktop principal with the ``remote`` scope.

        Returns:
            The challenge and its lifetime.
        """
        _limit(f"remote-challenge:{computer.link_id}", limit=_CHALLENGES_PER_HOUR, window_seconds=3600)
        with Session(job_store.engine) as session:
            value = registry.create_challenge(session, computer.link_id, datetime.now(UTC))
        return ComputerChallenge(challenge=value, expires_in=int(registry.CHALLENGE_TTL.total_seconds()))

    @router.post(
        "/computers", response_model=RegisteredComputer, summary="Prove the computer key and turn phone control on"
    )
    def register(body: ComputerRegistration, computer: ComputerDep) -> RegisteredComputer:
        """Store this computer. The same key on a new link keeps its phones.

        Args:
            body: The key, its proof and the name.
            computer: Desktop principal with the ``remote`` scope.

        Returns:
            The stored computer.
        """
        with Session(job_store.engine) as session:
            row = registry.register_computer(
                session, computer.username, computer.link_id, now=datetime.now(UTC), **body.model_dump()
            )
            return RegisteredComputer(id=row.id, name=row.name, enabled=row.enabled)

    @router.post("/computers/{computer_id}/off", status_code=204, summary="Turn phone control off")
    def turn_off(computer_id: str, computer: ComputerDep) -> None:
        """Turn phone control off for this computer.

        Args:
            computer_id: The computer.
            computer: Desktop principal with the ``remote`` scope.
        """
        with Session(job_store.engine) as session:
            registry.turn_off(session, computer.username, computer_id, computer.link_id, datetime.now(UTC))

    @router.get(
        "/computers/{computer_id}/phones",
        response_model=list[ComputerPhone],
        summary="List the phones of this computer, with each removal to confirm",
    )
    def list_phones(computer_id: str, computer: ComputerDep) -> list[ComputerPhone]:
        """List the paired phones, and the removed ones that the computer must delete.

        Args:
            computer_id: The computer.
            computer: Desktop principal with the ``remote`` scope.

        Returns:
            The phones, oldest first.
        """
        with Session(job_store.engine) as session:
            rows = registry.computer_phones(
                session, computer.username, computer_id, computer.link_id, datetime.now(UTC)
            )
            return [_computer_phone(phone, removed) for phone, removed in rows]

    @router.post(
        "/computers/{computer_id}/phones",
        response_model=ComputerPhone,
        summary="Add a phone that a person allowed on this computer",
    )
    def add_phone(
        computer_id: str, body: PhoneRegistration, computer: ComputerDep, tasks: BackgroundTasks
    ) -> ComputerPhone:
        """Store a paired phone and tell the person with an email and an inbox notice.

        Args:
            computer_id: The computer.
            body: The phone session, name and public keys.
            computer: Desktop principal with the ``remote`` scope.
            tasks: Response background tasks; the notices go there.

        Returns:
            The paired phone.
        """
        with Session(job_store.engine) as session:
            phone, computer_name, created = registry.add_phone(
                session, computer.username, computer_id, computer.link_id, now=datetime.now(UTC), **body.model_dump()
            )
            answer = _computer_phone(phone, False)
        if created:
            tasks.add_task(_send_notice, *_paired_notice(computer.username, answer.name, computer_name))
            tasks.add_task(
                notify,
                computer.username,
                PHONE_PAIRED,
                facts={"phone": answer.name, "computer": computer_name},
                title=computer_name,
                link=_SECURITY_SETTINGS_PATH,
                dedupe_key=f"{PHONE_PAIRED}:{answer.id}",
            )
        return answer

    @router.put(
        "/computers/{computer_id}/phones",
        status_code=204,
        summary="Say which phones are paired on this computer now",
    )
    def sync_phones(computer_id: str, body: PhoneList, computer: ComputerDep) -> None:
        """Confirm the removal of each phone that is not in the list. It never adds a phone or brings one back.

        Args:
            computer_id: The computer.
            body: All phones that are paired there.
            computer: Desktop principal with the ``remote`` scope.
        """
        with Session(job_store.engine) as session:
            registry.sync_phones(
                session, computer.username, computer_id, computer.link_id, body.phone_ids, datetime.now(UTC)
            )

    @router.post(
        "/computers/{computer_id}/phones/{pairing_id}/removed",
        status_code=204,
        summary="Confirm that this computer deleted a phone",
    )
    def confirm_removal(computer_id: str, pairing_id: str, computer: ComputerDep) -> None:
        """Store the removal as confirmed. A removal can also start here.

        Args:
            computer_id: The computer.
            pairing_id: The ``id`` of the pairing (``rp_...``), not the ``phone_id``.
            computer: Desktop principal with the ``remote`` scope.
        """
        with Session(job_store.engine) as session:
            registry.confirm_removal(
                session, computer.username, computer_id, computer.link_id, pairing_id, datetime.now(UTC)
            )

    @router.get("/computers", response_model=list[PhoneComputer], summary="List the computers that this phone can see")
    def list_computers(user: UserDep) -> list[PhoneComputer]:
        """List the computers of the account for a phone.

        Args:
            user: The caller; must be a phone.

        Returns:
            The full row of a paired computer, and only the name of each other one.

        Raises:
            DomainError: 403 ``auth.phone_session_required`` for each other caller.
        """
        link_id = _require_phone(user)
        now = datetime.now(UTC)
        with Session(job_store.engine) as session:
            signed_out = registry.signed_out_computers(session, user.username, now)
            rows = registry.phone_computers(session, user.username, link_id, now)
            return [
                PhoneComputer(name=row.name, removal_id=row.removal_id, paired=False)
                if pairing is None
                else PhoneComputer(
                    name=row.name,
                    removal_id=row.removal_id,
                    paired=True,
                    id=row.id,
                    pairing_id=pairing,
                    platform=row.platform,
                    enabled=row.enabled and row.id not in signed_out,
                    last_seen_at=as_utc(row.last_seen_at),
                )
                for row, pairing in rows
            ]

    @router.get("/devices", response_model=list[ComputerWithPhones], summary="List the computers and their phones")
    def list_devices(request: Request, user: UserDep) -> list[ComputerWithPhones]:
        """List each known computer with its phones, for the web settings.

        Args:
            request: Incoming request; it says how the caller signed in.
            user: The caller; must be a browser session.

        Returns:
            The computers. A removed phone stays until the computer confirms it.
        """
        _require_web(request, user)
        now = datetime.now(UTC)
        with Session(job_store.engine) as session:
            signed_out = registry.signed_out_computers(session, user.username, now)
            return [
                ComputerWithPhones(
                    id=computer.id,
                    removal_id=computer.removal_id,
                    name=computer.name,
                    platform=computer.platform,
                    enabled=computer.enabled and computer.id not in signed_out,
                    signed_out=computer.id in signed_out and not registry.is_detached(computer),
                    removed=registry.is_detached(computer),
                    last_seen_at=as_utc(computer.last_seen_at),
                    phones=[
                        PairedPhone(
                            id=phone.id,
                            name=phone.name,
                            created_at=as_utc(phone.created_at),
                            removed=phone.removed_at is not None,
                            signed_out=ended and phone.removed_at is None,
                        )
                        for phone, ended in phones
                    ],
                )
                for computer, phones in registry.account_devices(session, user.username, now)
            ]

    @router.delete("/phones/{pairing_id}", status_code=204, summary="Remove a paired phone")
    def remove_phone(pairing_id: str, request: Request, user: UserDep) -> None:
        """End a pairing: each one of the account from the web, only its own from a phone.

        Args:
            pairing_id: The ``id`` of the pairing (``rp_...``), not the ``phone_id``.
            request: Incoming request; it says how the caller signed in.
            user: The caller; a browser session or a phone.
        """
        if not user.phone:
            _require_web(request, user)
        with Session(job_store.engine) as session:
            registry.remove_phone(
                session,
                user.username,
                pairing_id,
                datetime.now(UTC),
                # A phone always has a link; an empty one matches no pairing, so it can never act as the web.
                phone_link_id=(user.link_id or "") if user.phone else None,
            )

    @router.delete("/computers/{removal_id}", status_code=204, summary="Remove a computer from phone control")
    def remove_computer(removal_id: str, request: Request, user: UserDep) -> None:
        """Remove a computer of the account and end all its pairings.

        The computer stays signed in. Phone control works there again only
        after a new approval in the browser.

        Args:
            removal_id: The id from the list of the web or of the phone.
            request: Incoming request; it says how the caller signed in.
            user: The caller; a browser session or a phone.
        """
        if not user.phone:
            _require_web(request, user)
        with Session(job_store.engine) as session:
            registry.remove_computer(
                session,
                user.username,
                removal_id,
                datetime.now(UTC),
                actor=(user.link_id or "phone") if user.phone else registry.ACTOR_WEB,
            )

    @router.get(
        "/computers/{computer_id}/commands",
        response_class=StreamingResponse,
        responses=_STREAM_DOCS,
        summary="Stream the messages of the phones to this computer",
    )
    async def computer_stream(
        computer_id: str, computer: ComputerDep, last_event_id: LastEventId = None
    ) -> RelayStream:
        """Stream each message of a phone to its computer.

        `ready` has the phones that the computer must delete, before the first
        message; `removed_phones` has them again after each change.
        `phone_connected` tells that a phone opened a new stream. The computer
        must send a batch each 15 seconds, also an empty one. It is offline
        after 45 seconds with no batch.

        Args:
            computer_id: The computer.
            computer: Desktop principal with the ``remote`` scope.
            last_event_id: Where to continue.

        Returns:
            The SSE stream.
        """
        return await relay.computer_stream(computer.username, computer.link_id, computer_id, last_event_id)

    @router.post(
        "/computers/{computer_id}/events",
        response_model=BatchSent,
        openapi_extra=_EVENT_DOCS,
        summary="Send messages of this computer to one phone",
    )
    async def send_events(computer_id: str, request: Request, computer: ComputerDep) -> BatchSent:
        """Pass a batch to one phone. It also shows that the computer still runs, so an empty batch is good.

        A batch with messages names its phone: `phone_id` for a session, or
        `phone_link_id` for a pairing. `remote.phone_offline` means that the
        phone is away for more than 10 minutes: end its session.

        Args:
            computer_id: The computer.
            request: Incoming request with the batch.
            computer: Desktop principal with the ``remote`` scope.

        Returns:
            The number of new messages.
        """
        batch = await _read_batch(request, _EventBatch, lambda body: body.messages)
        return BatchSent(
            sent=await relay.send_events(
                computer.username, computer.link_id, computer_id, batch.messages, batch.phone_id, batch.phone_link_id
            )
        )

    @router.post(
        "/computers/{computer_id}/offers", status_code=204, summary="Show the offer of a new pairing code to the phones"
    )
    async def open_offer(computer_id: str, body: PairingOffer, computer: ComputerDep) -> None:
        """Let the phones of the account read an offer for 5 minutes. A new offer ends the one before it.

        Args:
            computer_id: The computer.
            body: The offer and its name.
            computer: Desktop principal with the ``remote`` scope.
        """
        await relay.open_offer(computer.username, computer.link_id, computer_id, body.offer_id, body.offer)

    @router.delete(
        "/computers/{computer_id}/offers/{offer_id}", status_code=204, summary="End the offer of a pairing code"
    )
    async def close_offer(computer_id: str, offer_id: str, computer: ComputerDep) -> None:
        """End an offer. An offer that is not open any more is no error.

        Args:
            computer_id: The computer.
            offer_id: The name of the offer.
            computer: Desktop principal with the ``remote`` scope.
        """
        await relay.close_offer(computer.username, computer.link_id, computer_id, offer_id)

    @router.post(
        "/computers/{computer_id}/signals", status_code=204, summary="Tell the phones that a chat needs the person"
    )
    async def send_signal(computer_id: str, body: PushSignal, computer: ComputerDep) -> None:
        """Send one push with a fixed text for an event of a chat on a computer. A repeat sends nothing.

        Args:
            computer_id: The computer.
            body: The signal and its signature.
            computer: Desktop principal with the ``remote`` scope.
        """
        await relay.send_signal(
            computer.username, computer.link_id, computer_id, body.model_dump(exclude={"signature"}), body.signature
        )

    @router.get(
        "/computers/{computer_id}/events",
        response_class=StreamingResponse,
        responses=_STREAM_DOCS,
        summary="Stream the messages of a computer to this phone",
    )
    async def phone_stream(computer_id: str, user: UserDep, last_event_id: LastEventId = None) -> RelayStream:
        """Stream each message of a computer to a paired phone.

        `ready` tells if the computer is online. `computer_offline` and
        `computer_online` tell each change.

        Args:
            computer_id: The computer.
            user: The caller; must be a phone.
            last_event_id: Where to continue.

        Returns:
            The SSE stream.
        """
        return await relay.phone_stream(user.username, _require_phone(user), computer_id, last_event_id)

    @router.post(
        "/computers/{computer_id}/commands",
        response_model=BatchSent,
        openapi_extra=_COMMAND_DOCS,
        summary="Send messages of this phone to a computer",
    )
    async def send_commands(computer_id: str, request: Request, user: UserDep) -> BatchSent:
        """Pass a batch to a connected computer: all messages, or none.

        `remote.batch_too_large` has `limit` and `unit` (`bytes`, `messages`,
        `commands`, `parts` or `pairing_requests`): split the batch. A 429 has
        `retry_after` in seconds, and then the same batch can pass. For
        `remote.queue_full` it can pass only when the computer reads on.

        Args:
            computer_id: The computer.
            request: Incoming request with the batch.
            user: The caller; must be a phone.

        Returns:
            The number of new messages.
        """
        link_id = _require_phone(user)
        batch = await _read_batch(request, _CommandBatch, lambda body: body.messages)
        return BatchSent(
            sent=await relay.send_commands(
                user.username,
                link_id,
                computer_id,
                batch.messages,
                lambda: phone_auth.require_ai_consent(request, user.username),
            )
        )

    @router.get(
        "/pairing",
        response_class=StreamingResponse,
        responses=_STREAM_DOCS,
        summary="Stream the pairing messages of each computer to this phone",
    )
    async def pairing_stream(user: UserDep, last_event_id: LastEventId = None) -> RelayStream:
        """Stream pairing messages to a phone. A typed code names no computer, so each own computer can offer.

        Args:
            user: The caller; must be a phone.
            last_event_id: Where to continue.

        Returns:
            The SSE stream.
        """
        return await relay.pairing_stream(user.username, _require_phone(user), last_event_id)

    return router


def _computer_phone(phone: RemotePhoneModel, removed: bool) -> ComputerPhone:
    """Convert a pairing to the form that its computer reads.

    Args:
        phone: The stored pairing.
        removed: Whether the pairing ended.

    Returns:
        The API form.
    """
    return ComputerPhone(
        id=phone.id,
        phone_id=phone.phone_id,
        phone_link_id=phone.link_id,
        name=phone.name,
        device_public_key=phone.device_public_key,
        command_public_key=phone.command_public_key,
        created_at=as_utc(phone.created_at),
        removed=removed,
    )
