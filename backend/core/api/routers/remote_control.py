"""Computers and phones that are paired for phone control (SKY-1736). [INTERNAL]

Three callers, each with its own routes:

* **The computer:** a desktop link with the ``remote`` scope, which only a
  browser approval gives. It proves its key, turns phone control off, adds a
  phone after "Allow" and confirms a removal. Each route after the proof also
  needs the link that proved the key.
* **The phone:** a phone session. It lists the computers, removes one, and ends its own pairing.
* **The web:** a browser session. It can only list and remove.

A personal API token opens none of them. The scope is a second barrier only:
the pairing between the two devices is what stops a stolen account. No route
passes a message, and no GET changes a pairing.
"""

from __future__ import annotations

import unicodedata
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, Request
from pydantic import AfterValidator, BaseModel, Field
from sqlalchemy.orm import Session

from ...notifications.catalog import PHONE_PAIRED
from ...notifications.dispatch import notify
from ...notifications.email_render import absolute_url
from ...remote_control import registry
from ...remote_control.pairing import MAX_PHONE_NAME_CHARACTERS, RemoteControlError, read_phone_name
from ...storage.models import RemotePhoneModel
from ..auth import AuthenticatedUser, get_authenticated_user
from ..desktop_auth import REMOTE_SCOPE, DesktopPrincipal, as_utc, get_desktop_principal
from ..errors import DomainError
from .desktop_link import _SECURITY_SETTINGS_PATH, LinkNotice, _limit, _notice_html, _send_notice

_CHALLENGES_PER_HOUR = 60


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


def create_remote_control_router(*, job_store) -> APIRouter:
    """Build the router for paired computers and phones.

    Args:
        job_store: Job-store instance whose ORM engine backs the routes.

    Returns:
        A FastAPI ``APIRouter`` with the computer, phone and web routes.
    """
    router = APIRouter(prefix="/remote-control")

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
        if not user.phone or user.link_id is None:
            raise DomainError("auth.phone_session_required", status=403)
        now = datetime.now(UTC)
        with Session(job_store.engine) as session:
            signed_out = registry.signed_out_computers(session, user.username, now)
            rows = registry.phone_computers(session, user.username, user.link_id, now)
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
