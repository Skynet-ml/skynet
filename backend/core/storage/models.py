"""SQLAlchemy ORM models for job storage.

Defines the shared database models used by the PostgreSQL storage backend.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any
from uuid import uuid4

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    false,
    text,
    true,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

EMBEDDING_DIM = 512
JSON_STORE = JSON().with_variant(JSONB(), "postgresql")


class Base(DeclarativeBase):
    """SQLAlchemy declarative base for all models."""


class ApiTokenModel(Base):
    """Per-user personal access token (one active token per user).

    Stores only the SHA-256 hash of the issued token; the plaintext is shown
    to the user once at creation and never persisted. ``username`` is the
    primary key, so generating a new token replaces the user's previous one
    (rotation). ``token_hash`` is uniquely indexed for the auth lookup, which
    queries by hash without ever holding the plaintext.
    """

    __tablename__ = "api_tokens"

    username: Mapped[str] = mapped_column(String(255), primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    last4: Mapped[str] = mapped_column(String(4), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class DesktopLinkModel(Base):
    """One Mac app or phone linked to a hosted account (SKY-124).

    A link owns its desktop tokens. ``scopes`` is space-separated, in the
    OAuth ``scope`` form. Removing a link sets ``revoked_at``; it is never
    reactivated, so a re-link always makes a new row.
    """

    __tablename__ = "desktop_links"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    username: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    device_name: Mapped[str] = mapped_column(String(128), nullable=False)
    scopes: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    absolute_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    # Hashed hardware id of the Mac (SKY-1302): a new sign-in from the same Mac
    # revokes the older link. Null for Mac apps that send no hash.
    device_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # ``desktop`` or ``phone`` (SKY-1709). The server sets it one time, from the link code.
    client_kind: Mapped[str] = mapped_column(String(16), nullable=False, default="desktop", server_default="desktop")
    # The one open challenge for the computer key (SKY-1736), stored as its hash. A use clears both.
    remote_challenge_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    remote_challenge_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class DesktopTokenModel(Base):
    """A desktop access or refresh token, stored only as its SHA-256 hash.

    ``parent_hash`` names the refresh token that minted this token, so a
    retried refresh can replace the pair it minted. ``used_at`` marks a
    refresh token as rotated; a later use of it is the theft signal.
    ``superseded_at`` marks a refresh token whose pair a retry replaced; any
    use of it is also the theft signal. On a phone's access token, ``used_at``
    marks the first call, so a refresh retry can tell that the pair was not
    lost. ``refresh_id_hash`` is the hash of the id that a phone sent when it
    rotated this refresh token (SKY-1709).
    """

    __tablename__ = "desktop_tokens"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    link_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    parent_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    superseded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    refresh_id_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)


class DesktopLinkCodeModel(Base):
    """A single-use link code from the hosted consent page, stored as its hash."""

    __tablename__ = "desktop_link_codes"

    code_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    username: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    code_challenge: Mapped[str] = mapped_column(String(64), nullable=False)
    redirect_uri: Mapped[str] = mapped_column(String(255), nullable=False)
    scopes: Mapped[str] = mapped_column(String(255), nullable=False)
    device_name: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    link_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    device_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    client_kind: Mapped[str] = mapped_column(String(16), nullable=False, default="desktop", server_default="desktop")


class RemoteComputerModel(Base):
    """A computer on which a person turned on phone control (SKY-1736).

    ``id`` comes from the public key of the computer, so another key is another
    computer. ``link_id`` is the desktop link that proved the key last.
    """

    __tablename__ = "remote_computers"

    username: Mapped[str] = mapped_column(String(255), primary_key=True)
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    link_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    # Random. It names the computer in a removal, so a phone that is not paired never gets ``id``.
    removal_id: Mapped[str] = mapped_column(String(40), nullable=False, unique=True)
    public_key: Mapped[str] = mapped_column(String(128), nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    platform: Mapped[str] = mapped_column(String(16), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    # The last removal by a person. A link that was approved before it cannot bring the computer back.
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class RemotePhoneModel(Base):
    """One pairing of a phone with a computer (SKY-1736).

    ``link_id`` is the phone link of the session that paired. The pairing ends
    with ``removed_at`` or with that link. The row stays after the end, so a
    removed device key can never pair again.
    """

    __tablename__ = "remote_phones"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    username: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    computer_id: Mapped[str] = mapped_column(String(64), nullable=False)
    # The id that both devices make from the two keys of the phone. ``id`` names the pairing.
    phone_id: Mapped[str] = mapped_column(String(64), nullable=False)
    link_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    device_public_key: Mapped[str] = mapped_column(String(128), nullable=False)
    command_public_key: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Set only when the computer says that it deleted the phone.
    removal_confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class RemoteAuditModel(Base):
    """One phone control action, kept for 90 days (SKY-1736).

    It never holds a text, code, an argument, a chat title or a folder name.
    ``actor`` is ``web``, ``computer``, the id of a :class:`RemotePhoneModel` or the link id of a phone.
    """

    __tablename__ = "remote_audit"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    username: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    actor: Mapped[str] = mapped_column(String(40), nullable=False)
    computer_id: Mapped[str] = mapped_column(String(64), nullable=False)
    command_type: Mapped[str] = mapped_column(String(64), nullable=False)
    result: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)


class McpOAuthClientModel(Base):
    """An OAuth client of the remote MCP server, from dynamic registration (SKY-229).

    ``redirect_uris`` is a JSON list. Clients that use a client ID metadata
    document (CIMD) have no row; their document is fetched on use.
    """

    __tablename__ = "mcp_oauth_clients"

    client_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    client_name: Mapped[str] = mapped_column(String(128), nullable=False)
    redirect_uris: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )


class McpAuthCodeModel(Base):
    """A single-use MCP authorization code, stored as its hash (SKY-229)."""

    __tablename__ = "mcp_auth_codes"

    code_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    username: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    client_id: Mapped[str] = mapped_column(String(512), nullable=False)
    client_name: Mapped[str] = mapped_column(String(128), nullable=False)
    redirect_uri: Mapped[str] = mapped_column(String(512), nullable=False)
    code_challenge: Mapped[str] = mapped_column(String(64), nullable=False)
    scopes: Mapped[str] = mapped_column(String(255), nullable=False)
    resource: Mapped[str] = mapped_column(String(512), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    grant_id: Mapped[str | None] = mapped_column(String(40), nullable=True)


class McpGrantModel(Base):
    """One approval of an MCP client for an account (SKY-229).

    A grant owns its tokens. ``resource`` is the MCP server URL the tokens are
    bound to. Revoking sets ``revoked_at``; a grant is never reactivated.
    """

    __tablename__ = "mcp_grants"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    username: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    client_id: Mapped[str] = mapped_column(String(512), nullable=False)
    client_name: Mapped[str] = mapped_column(String(128), nullable=False)
    scopes: Mapped[str] = mapped_column(String(255), nullable=False)
    resource: Mapped[str] = mapped_column(String(512), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    absolute_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class McpTokenModel(Base):
    """An MCP access or refresh token, stored only as its SHA-256 hash (SKY-229).

    ``used_at`` marks a refresh token as rotated; any later use of it revokes
    the grant.
    """

    __tablename__ = "mcp_tokens"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    grant_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class McpCallApprovalModel(Base):
    """One person's approval of one connector tool call from a chat on the Mac.

    The hosted MCP proxy deletes the row when it accepts the call, so an
    approval works once. ``token_hash`` is the SHA-256 of the secret that the
    Mac sends with the call. ``call_hash`` is one digest of the chat, the
    connection, the tool and the arguments.
    """

    __tablename__ = "mcp_call_approvals"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    username: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    call_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class AgentApprovalModel(Base):
    """Cross-replica handoff for a generalist-agent tool approval decision.

    The SSE stream awaiting an approval and the confirm POST resolving it can
    land on different backend replicas; the in-process future only works when
    they share a process. A confirm that finds no local future writes its
    decision here, and the awaiting replica's poll loop picks it up (and
    deletes the row). Rows are short-lived — consumed within seconds, purged
    opportunistically after the approval timeout.
    """

    __tablename__ = "agent_approvals"

    call_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    approved: Mapped[bool] = mapped_column(Boolean, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )


class AgentSteerTurnModel(Base):
    """The input bound announced by one authenticated steering turn."""

    __tablename__ = "agent_steer_turns"

    owner: Mapped[str] = mapped_column(String(255), primary_key=True)
    steer_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    max_chars: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    __table_args__ = (Index("ix_agent_steer_turns_created_at", "created_at"),)


class AgentSteerMessageModel(Base):
    """A message the user sent into an agent turn that was still running.

    The steer POST and the streaming turn can land on different replicas, so
    the message waits here under the turn's client-chosen ``steer_key``. The
    running loop takes it at its next step; once the turn ends, the client
    withdraws whatever the loop never read. Taking sets ``claimed_at``;
    delivery sets ``taken_at`` at the model boundary.
    """

    __tablename__ = "agent_steer_messages"
    __table_args__ = (
        Index("ix_agent_steer_messages_key", "steer_key", "owner"),
        Index("ix_agent_steer_messages_owner_pending", "owner", "taken_at"),
        Index("ix_agent_steer_messages_created_at", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid4().hex)
    steer_key: Mapped[str] = mapped_column(String(64), nullable=False)
    owner: Mapped[str] = mapped_column(String(255), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    taken_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class UserModel(Base):
    """A Skynet account row, keyed by the cross-app identity.

    Backs the "create an account in Skynet" path, and — since OAuth (Google/
    GitHub) and SSO identities are mirrored here on sign-in — every identity
    that has signed in. The lowercased ``email`` is the primary key because it
    is also the cross-app identity (the ``username`` every other table — jobs,
    datasets, shares — keys ownership on), so an account and the work it owns
    line up on a single value. Only the scrypt ``password_hash`` is persisted;
    the plaintext password is never stored, and a row provisioned for an
    OAuth/SSO identity holds an empty hash that can never verify.
    """

    __tablename__ = "users"

    email: Mapped[str] = mapped_column(String(255), primary_key=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Whether the sign-up email address has been confirmed via an emailed code.
    # Defaults True so rows created before this column existed, and accounts
    # created on a deployment with no SMTP relay, are treated as verified; the
    # register route flips it to False only when it actually sends a code, and
    # login refuses an unverified account while email delivery is configured.
    email_verified: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # Optional profile captured on the rich sign-up form. Nullable because
    # OAuth-provisioned rows and rows created before these columns existed
    # never set them, and ``job_role`` is optional even on the sign-up form.
    use_case: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # One of ``guided`` / ``standard`` / ``expert``: how much of the product
    # surface the UI shows this account. Rows from the original sign-up form
    # stored ``new`` / ``familiar``; the abstraction-level migration remapped them.
    experience_level: Mapped[str | None] = mapped_column(String(16), nullable=True)
    job_role: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # First-login intake: NULL means the account has not finished (or chose to
    # rerun) the onboarding intake, so every pre-existing account sees it once.
    intake_completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    intake_profile: Mapped[dict[str, Any] | None] = mapped_column(JSON_STORE, nullable=True)
    # What the user wants the agent to know in every chat; NULL means nothing.
    agent_instructions: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Two-factor state for password sign-ins. A non-null ``totp_secret`` means
    # TOTP is enabled; ``totp_pending_secret`` holds the secret between setup
    # and the first verified code, so an abandoned setup never locks the
    # account. ``recovery_codes`` is a JSON array of scrypt hashes, each
    # consumed on use.
    totp_secret: Mapped[str | None] = mapped_column(String(64), nullable=True)
    totp_pending_secret: Mapped[str | None] = mapped_column(String(64), nullable=True)
    email_2fa_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    recovery_codes: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Provider profile picture, refreshed on each OAuth sign-in. The Mac app
    # has no provider session, so desktop whoami returns this instead.
    image_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    # Our own and test accounts (synthetic ``.local`` fixtures, configured
    # admins, anything an admin flags) that every product metric excludes.
    # Defaults False so every new sign-up counts as a real user.
    is_internal: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())


class UserIdentityModel(Base):
    """A Google or GitHub account that signs in to one Skynet account.

    Keyed by the provider's stable account id rather than its email, so a
    provider account linked from Settings keeps reaching the same Skynet
    account even when none of its emails match it.
    """

    __tablename__ = "user_identities"

    provider: Mapped[str] = mapped_column(String(32), primary_key=True)
    provider_account_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    username: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    provider_email: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )


class MonthlyActiveUserModel(Base):
    """One identity admitted to use the application during a UTC month."""

    __tablename__ = "monthly_active_users"

    month_start: Mapped[date] = mapped_column(Date, primary_key=True)
    username: Mapped[str] = mapped_column(String(255), primary_key=True)
    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )


class NotificationPreferenceModel(Base):
    """Per-identity routing of run notifications across the delivery channels.

    The row is separate from :class:`UserModel` because OAuth identities own
    jobs and shares without a local password-account row. A missing row, or a
    NULL ``channel_grid``, means the default grid of
    :mod:`core.notifications.events`.
    """

    __tablename__ = "notification_preferences"

    username: Mapped[str] = mapped_column(String(255), primary_key=True)
    # ``{event_type: {channel: bool}}``; cells absent here take the default grid.
    channel_grid: Mapped[dict[str, Any] | None] = mapped_column(JSON_STORE, nullable=True)
    hold_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=10, server_default="10")
    # Channels whose non-urgent sends wait ``hold_minutes``; NULL means email only.
    held_channels: Mapped[list[str] | None] = mapped_column(JSON_STORE, nullable=True)
    stuck_fraction: Mapped[float] = mapped_column(Float, nullable=False, default=0.25, server_default="0.25")
    budget_alert_fraction: Mapped[float] = mapped_column(Float, nullable=False, default=0.8, server_default="0.8")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )


class NotificationModel(Base):
    """One notification event for one identity: an inbox item plus its channel deliveries.

    Rows are kept forever. ``deliveries`` records each routed channel's state
    (``held``, ``sent``, ``failed``, ``dropped`` or ``unavailable``) so a later
    channel can be added without a schema change; ``hold_until`` is set while
    any channel still waits and is what the hold sweeper scans.
    """

    __tablename__ = "notifications"
    __table_args__ = (
        Index("ix_notifications_username_created", "username", "created_at"),
        UniqueConstraint("username", "dedupe_key", name="uq_notifications_username_dedupe"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    username: Mapped[str] = mapped_column(String(255), nullable=False)
    event_type: Mapped[str] = mapped_column(String(32), nullable=False)
    optimization_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    title: Mapped[str] = mapped_column(Text, nullable=False, default="")
    facts: Mapped[dict[str, Any]] = mapped_column(JSON_STORE, nullable=False, default=dict)
    link: Mapped[str | None] = mapped_column(String(512), nullable=True)
    # Makes a repeated emit of the same event (a resumed run, a news file seen
    # twice) a no-op; NULL for events that may legitimately repeat.
    dedupe_key: Mapped[str | None] = mapped_column(String(160), nullable=True)
    in_inbox: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default=true())
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    deliveries: Mapped[dict[str, Any]] = mapped_column(JSON_STORE, nullable=False, default=dict)
    hold_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)


class PushSubscriptionModel(Base):
    """One browser's Web Push subscription for one identity.

    The endpoint is the push service URL the browser handed out; it is unique
    per browser profile, so re-subscribing the same browser (even as another
    identity) moves the row rather than duplicating it.
    """

    __tablename__ = "push_subscriptions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    username: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    endpoint: Mapped[str] = mapped_column(String(1024), nullable=False, unique=True)
    p256dh: Mapped[str] = mapped_column(String(255), nullable=False)
    auth: Mapped[str] = mapped_column(String(255), nullable=False)
    user_agent: Mapped[str | None] = mapped_column(String(512), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class MobileDeviceModel(Base):
    """One iPhone that gets push notifications, owned by one phone link (SKY-1737).

    Each registration makes a new row, so ``created_at`` is the time when the
    phone last registered its token. ``token`` addresses the phone at Apple;
    never log or export it.
    """

    __tablename__ = "mobile_devices"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    username: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    token: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    environment: Mapped[str] = mapped_column(String(16), nullable=False)
    locale: Mapped[str] = mapped_column(String(35), nullable=False)
    app_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    link_id: Mapped[str] = mapped_column(String(40), nullable=False, unique=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ImageBuildModel(Base):
    """One build of a user's box image from a Dockerfile (SKY-737).

    A finished build is reused by the same user's later runs when the input
    hash matches. The row also holds the full build log, which the run record
    names by the row id, so the log stays out of the job result JSON.
    """

    __tablename__ = "image_builds"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    username: Mapped[str] = mapped_column(String(255), nullable=False)
    input_hash: Mapped[str] = mapped_column(String(80), nullable=False)
    builder: Mapped[str] = mapped_column(String(32), nullable=False)
    # Null until the build succeeds: a started, failed or cancelled build keeps only its log.
    image: Mapped[str | None] = mapped_column(String(512), nullable=True)
    size_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    log: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # The CodeBuild build id while the build may still run, so account deletion can stop a build whose
    # worker was hard-killed (SKY-896). Only a built image clears it: a failed wait (a timeout or a lost
    # status read) can end before CodeBuild does.
    codebuild_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )

    __table_args__ = (Index("ix_image_builds_username_input_hash", "username", "input_hash"),)


class SlackConnectionModel(Base):
    """One identity's install of the Skynet Slack app, where its Slack notifications go.

    Keyed by ``username`` like :class:`PushSubscriptionModel`. The bot token is
    Fernet-encrypted under ``BYOK_VAULT_KEY``. A ``broken`` row stays so the
    settings tab can say why Slack stopped; sends skip it until the user
    reconnects or picks a working destination.
    """

    __tablename__ = "slack_connections"

    username: Mapped[str] = mapped_column(String(255), primary_key=True)
    team_id: Mapped[str] = mapped_column(String(32), nullable=False)
    team_name: Mapped[str] = mapped_column(String(255), nullable=False)
    bot_user_id: Mapped[str] = mapped_column(String(32), nullable=False)
    slack_user_id: Mapped[str] = mapped_column(String(32), nullable=False)
    bot_token_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    # NULL sends a direct message to ``slack_user_id``.
    channel_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    channel_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    dm_channel_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="connected", server_default="connected")
    broken_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )


class ModelPrivacyPreferenceModel(Base):
    """Which OpenRouter providers may receive a caller's prompts on platform-paid calls.

    A missing row means ``deny``: only providers that neither train on nor
    store prompts. BYOK calls follow the caller's own OpenRouter account settings.
    """

    __tablename__ = "model_privacy_preferences"

    username: Mapped[str] = mapped_column(String(255), primary_key=True)
    data_policy: Mapped[str] = mapped_column(String(16), nullable=False, default="deny")
    # SKY-960: the retired account BYOK only switch. The app no longer reads or
    # writes it; the column stays so old rows need no migration.
    byok_only: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )


class SetupBillingPreferenceModel(Base):
    """Whether a caller's new runs bill their setup checks to the wallet only.

    A missing row means ``True``: setup stays out of the run's spending limit
    (SKY-925). ``False`` makes new budgets count setup against their limit.
    """

    __tablename__ = "setup_billing_preferences"

    username: Mapped[str] = mapped_column(String(255), primary_key=True)
    from_wallet: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default=true())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )


class AgentEnginePreferenceModel(Base):
    """Which engine runs a caller's agent turns when no model is picked.

    Only local mode stores a row; a hosted caller always runs on OpenRouter.
    A missing row means the first ready subscription CLI.
    """

    __tablename__ = "agent_engine_preferences"

    username: Mapped[str] = mapped_column(String(255), primary_key=True)
    engine: Mapped[str] = mapped_column(String(16), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )


class AppThemePreferenceModel(Base):
    """The custom color theme the assistant set for one identity.

    One row per identity: setting a theme replaces it, and Remove colors
    deletes it. ``theme`` holds the derived CSS variables for each mode.
    ``mod_name`` names the look mod that set the theme, or is null.
    """

    __tablename__ = "app_theme_preferences"

    username: Mapped[str] = mapped_column(String(255), primary_key=True)
    theme: Mapped[dict[str, Any]] = mapped_column(JSON_STORE, nullable=False)
    mod_name: Mapped[str | None] = mapped_column(String(40), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )


class UserModModel(Base):
    """One look mod that the assistant saved for one identity.

    A mod is on when the custom theme row names it in ``mod_name``, so there
    is no on/off column: a new theme or Remove colors turns it off.
    """

    __tablename__ = "user_mods"
    __table_args__ = (UniqueConstraint("username", "name", name="uq_user_mods_username_name"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    username: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(40), nullable=False)
    version: Mapped[str] = mapped_column(String(32), nullable=False)
    description: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    manifest: Mapped[dict[str, Any]] = mapped_column(JSON_STORE, nullable=False)
    derived_look: Mapped[dict[str, Any]] = mapped_column(JSON_STORE, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )


class WebAuthnCredentialModel(Base):
    """A registered passkey (WebAuthn credential) owned by one identity.

    ``user_email`` is a plain indexed column rather than a foreign key to
    ``users``: OAuth identities (Google/GitHub) have no ``users`` row yet can
    still register passkeys, since the email is the cross-provider identity.
    ``credential_id`` and ``public_key`` are stored base64url-encoded exactly
    as the WebAuthn ceremony emits them; ``sign_count`` tracks the
    authenticator's signature counter for clone detection.
    """

    __tablename__ = "webauthn_credentials"

    credential_id: Mapped[str] = mapped_column(String(1024), primary_key=True)
    user_email: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    public_key: Mapped[str] = mapped_column(Text, nullable=False)
    sign_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    transports: Mapped[str | None] = mapped_column(String(255), nullable=True)
    nickname: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class WebAuthnChallengeModel(Base):
    """Single-use server-issued challenge for an in-flight WebAuthn ceremony.

    Stored server-side (not in a cookie) so registration and sign-in stay
    stateless across backend replicas. Keyed by the base64url challenge
    itself — the verify step extracts the challenge echoed in the client's
    ``clientDataJSON``, consumes the row, and rejects anything unknown or past
    ``expires_at``. Expired rows are purged opportunistically on each insert.
    """

    __tablename__ = "webauthn_challenges"

    challenge: Mapped[str] = mapped_column(String(255), primary_key=True)
    purpose: Mapped[str] = mapped_column(String(16), nullable=False)
    user_email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class TwoFactorEmailCodeModel(Base):
    """The active emailed one-time sign-in code for a local account.

    One row per email (re-sending replaces it), holding only the scrypt hash
    of the 6-digit code. ``attempts`` counts failed verifies so a code dies
    after a handful of guesses well before ``expires_at``.
    """

    __tablename__ = "two_factor_email_codes"

    email: Mapped[str] = mapped_column(String(255), primary_key=True)
    code_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class PasswordResetCodeModel(Base):
    """The active password-reset code for a local account.

    One row per email (requesting again replaces it), holding only the scrypt
    hash of the emailed 6-digit code. ``attempts`` counts failed verifies so a
    code dies after a handful of guesses well before ``expires_at``. ``sent_at``
    backs a per-account resend cooldown: the request route is unauthenticated,
    so the cooldown is what keeps it from being a mail-bomb oracle.
    """

    __tablename__ = "password_reset_codes"

    email: Mapped[str] = mapped_column(String(255), primary_key=True)
    code_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    sent_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class EmailVerificationCodeModel(Base):
    """The active emailed sign-in code for an email, new account or not.

    One row per email, holding only the scrypt hash of the emailed 6-digit
    code. A resend replaces the hash and keeps the count while the code lives.
    ``attempts`` counts failed verifies from every client address; at the
    per-email ceiling the code locks until ``expires_at`` (SKY-1195).
    ``sent_at`` backs a per-account resend cooldown, since the resend route is
    unauthenticated and would otherwise be a mail-bomb oracle. Kept separate
    from the two-factor and reset code tables so a pending code never collides
    with either.
    """

    __tablename__ = "email_verification_codes"

    email: Mapped[str] = mapped_column(String(255), primary_key=True)
    code_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    sent_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class EmailVerificationAttemptModel(Base):
    """Failed sign-in code guesses for one email from one client address.

    The per-address count stops one client from locking an email for all
    other clients (SKY-1195). The code row's ``attempts`` stays the per-email
    ceiling. A count ends at ``expires_at``.
    """

    __tablename__ = "email_verification_attempts"

    email: Mapped[str] = mapped_column(String(255), primary_key=True)
    source: Mapped[str] = mapped_column(String(64), primary_key=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class BillingCustomerModel(Base):
    """Per-user billing state synced from Stripe (one row per paying identity).

    Keyed on ``username`` (the lowercased email every other table owns rows by)
    rather than a foreign key to ``users`` so SSO accounts — which never get a
    ``users`` row — are billed too. ``stripe_customer_id`` is the durable link to
    Stripe. ``balance_cents`` is the denormalized spendable purchased balance
    in cents, kept in step with ``wallet_ledger`` on every mutation so a balance
    read is a single fast integer.
    """

    __tablename__ = "billing_customers"
    # The balance is prepaid: a balance below zero would mean the platform lent
    # tokens, so the DB refuses it outright — the clamped debit in
    # ``StripeBillingService.debit_run`` keeps writes inside these bounds.
    __table_args__ = (
        CheckConstraint(
            "balance_cents >= 0",
            name="ck_billing_customers_balance_cents_non_negative",
        ),
        CheckConstraint(
            "grant_remaining IS NULL OR grant_remaining >= 0",
            name="ck_billing_customers_grant_remaining_non_negative",
        ),
        CheckConstraint(
            "debt_cents >= 0",
            name="ck_billing_customers_debt_cents_non_negative",
        ),
    )

    username: Mapped[str] = mapped_column(String(255), primary_key=True)
    stripe_customer_id: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    balance_cents: Mapped[int] = mapped_column(
        BigInteger().with_variant(Integer(), "sqlite"),
        nullable=False,
        default=0,
        server_default="0",
    )
    # ``grant_remaining`` is what is left of the account's one-time
    # grant (seeded once from ``grant_cents()``, never renewed). NULL until the first
    # wallet read or run seeds it; seeding is lazy-evaluated on read, never
    # cron'd.
    grant_remaining: Mapped[int | None] = mapped_column(BigInteger().with_variant(Integer(), "sqlite"), nullable=True)
    # Retain retired subscription history without granting plan entitlements.
    stripe_subscription_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    subscription_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    subscription_current_period_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    subscription_cancel_at_period_end: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    subscription_past_due_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Cents a refund or chargeback reversed after they were already spent.
    # The platform paid for those tokens, so the account owes them back: while
    # this is positive the balance and grant are held at zero (nothing is
    # spendable) and the next top-up repays it before crediting anything.
    debt_cents: Mapped[int] = mapped_column(
        BigInteger().with_variant(Integer(), "sqlite"),
        nullable=False,
        default=0,
        server_default="0",
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )


class WalletLedgerModel(Base):
    """Immutable, append-only record of every balance movement for an account.

    Each row is a signed ``delta_cents`` against ``username``: positive for a
    top-up (pack purchase) or monthly grant, negative for a run charge. The
    running sum is denormalized onto ``billing_customers.balance_cents`` for
    fast gating; this table is the audit trail that explains that balance and
    backs the wallet's usage ledger. ``stripe_event_id`` ties a top-up row to the
    webhook event that created it so a redelivered event can't double-credit.
    """

    __tablename__ = "wallet_ledger"
    # A named unique index, not a column UNIQUE constraint: migration 927cb56e104a
    # created it with CREATE UNIQUE INDEX (renamed with the table), so declaring it
    # the same way keeps autogenerate from proposing a drop-and-recreate.
    __table_args__ = (Index("wallet_ledger_settlement_key_key", "settlement_key", unique=True),)

    id: Mapped[int] = mapped_column(
        BigInteger().with_variant(Integer(), "sqlite"),
        primary_key=True,
        autoincrement=True,
    )
    username: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    delta_cents: Mapped[int] = mapped_column(BigInteger().with_variant(Integer(), "sqlite"), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    description: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    budget_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    settlement_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Measured usage behind a run row's charge; None on top-ups/grants and on
    # rows written before token metering landed.
    input_tokens: Mapped[int | None] = mapped_column(BigInteger().with_variant(Integer(), "sqlite"), nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(BigInteger().with_variant(Integer(), "sqlite"), nullable=True)
    # Cost the account could not cover when the row was written: a run charge
    # clamped to the balance, or a clawback beyond the balance (carried as
    # debt). Kept so revenue lost to the balance floor is queryable instead of
    # only living in a log line. None/0 when the full amount was collected.
    uncollected_cents: Mapped[int | None] = mapped_column(BigInteger().with_variant(Integer(), "sqlite"), nullable=True)
    # SKY-1360: the token types and the cost split behind a run row's charge,
    # for the web Usage tab. Only managed model usage counts. The costs are
    # integer micro-USD of the charged cents, so SQL sums stay exact and a
    # sub-cent part keeps its value. None on rows written before this split.
    cache_read_tokens: Mapped[int | None] = mapped_column(BigInteger().with_variant(Integer(), "sqlite"), nullable=True)
    cache_write_tokens: Mapped[int | None] = mapped_column(
        BigInteger().with_variant(Integer(), "sqlite"), nullable=True
    )
    reasoning_tokens: Mapped[int | None] = mapped_column(BigInteger().with_variant(Integer(), "sqlite"), nullable=True)
    input_cost_micro_usd: Mapped[int | None] = mapped_column(
        BigInteger().with_variant(Integer(), "sqlite"), nullable=True
    )
    cache_read_cost_micro_usd: Mapped[int | None] = mapped_column(
        BigInteger().with_variant(Integer(), "sqlite"), nullable=True
    )
    cache_write_cost_micro_usd: Mapped[int | None] = mapped_column(
        BigInteger().with_variant(Integer(), "sqlite"), nullable=True
    )
    output_cost_micro_usd: Mapped[int | None] = mapped_column(
        BigInteger().with_variant(Integer(), "sqlite"), nullable=True
    )
    cache_savings_micro_usd: Mapped[int | None] = mapped_column(
        BigInteger().with_variant(Integer(), "sqlite"), nullable=True
    )
    stripe_event_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    # The PaymentIntent behind a top-up (``pi_…``), the join key a refund or
    # dispute webhook uses to find the account and the cents to claw back —
    # it is the one id present on the checkout, charge, and dispute objects
    # alike. None on grants/runs/adjustments and on top-ups predating this column.
    stripe_payment_intent_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    # The job a ``run`` row charged, so cost per run is a sum over this table.
    # None on interactive debits (agent chat), non-run rows, and rows
    # written before run attribution landed.
    optimization_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    # Cents of a ``run`` row's charge drawn from the grant; the paid part
    # is ``-delta_cents - from_grant_cents``. On a positive restart-waiver row,
    # the cents returned to the grant. None on non-run and older rows.
    from_grant_cents: Mapped[int | None] = mapped_column(BigInteger().with_variant(Integer(), "sqlite"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC), index=True
    )


class ExecutionBudgetModel(Base):
    """Account-owned spending authority shared by setup and its eventual root job."""

    __tablename__ = "execution_budgets"
    __table_args__ = (
        UniqueConstraint("username", "creation_key", name="uq_execution_budget_creation"),
        CheckConstraint("total_cents > 0", name="ck_execution_budget_total"),
        CheckConstraint(
            "settled_units >= 0 AND wallet_settled_units >= 0 AND reserved_units >= 0 "
            "AND wallet_reserved_units >= 0 AND billed_cents >= 0",
            name="ck_execution_budget_amounts",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    username: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    creation_key: Mapped[str] = mapped_column(String(128), nullable=False)
    creation_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    total_cents: Mapped[int] = mapped_column(BigInteger, nullable=False)
    uncapped: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())
    # A setup_in_total budget (continuous-plan cycles, or accounts that turn off wallet setup
    # billing) keeps the policy from before SKY-925: its total caps and counts setup spend. Every
    # other budget bills setup to the balance.
    setup_in_total: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    generation: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    state: Mapped[str] = mapped_column(String(24), nullable=False, default="open")
    blocked_reason: Mapped[str | None] = mapped_column(String(128), nullable=True)
    job_id: Mapped[str | None] = mapped_column(String(36), nullable=True, unique=True)
    settled_units: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    wallet_settled_units: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    reserved_units: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    wallet_reserved_units: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    billed_cents: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    workspace_id: Mapped[str | None] = mapped_column(String(36), nullable=True)


class ExecutionOperationModel(Base):
    """One bounded physical attempt whose outstanding coverage survives lost responses."""

    __tablename__ = "execution_operations"
    __table_args__ = (
        UniqueConstraint("budget_id", "operation_key", "attempt", name="uq_execution_operation_attempt"),
        CheckConstraint("phase IN ('setup', 'run')", name="ck_execution_operation_phase"),
        CheckConstraint(
            "max_units >= 0 AND max_wallet_units >= 0 AND actual_units >= 0 AND actual_wallet_units >= 0",
            name="ck_execution_operation_amounts",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    budget_id: Mapped[str] = mapped_column(ForeignKey("execution_budgets.id"), nullable=False, index=True)
    operation_key: Mapped[str] = mapped_column(String(128), nullable=False)
    attempt: Mapped[int] = mapped_column(Integer, nullable=False)
    generation: Mapped[int] = mapped_column(Integer, nullable=False)
    phase: Mapped[str] = mapped_column(String(8), nullable=False)
    cost_kind: Mapped[str] = mapped_column(String(32), nullable=False)
    role: Mapped[str | None] = mapped_column(String(64), nullable=True)
    request_fingerprint: Mapped[str] = mapped_column(String(128), nullable=False)
    admission_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    price_snapshot: Mapped[dict[str, Any]] = mapped_column(JSON_STORE, nullable=False)
    state: Mapped[str] = mapped_column(String(24), nullable=False, default="reserved")
    max_units: Mapped[int] = mapped_column(BigInteger, nullable=False)
    max_wallet_units: Mapped[int] = mapped_column(BigInteger, nullable=False)
    actual_units: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    actual_wallet_units: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    provider_request_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    dispatched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ExecutionUsageEvidenceModel(Base):
    """Append-only provider evidence and its once-only incremental wallet settlement."""

    __tablename__ = "execution_usage_evidence"
    __table_args__ = (UniqueConstraint("operation_id", "evidence_key", name="uq_execution_usage_evidence"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    operation_id: Mapped[str] = mapped_column(ForeignKey("execution_operations.id"), nullable=False, index=True)
    evidence_key: Mapped[str] = mapped_column(String(128), nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    actual_units: Mapped[int] = mapped_column(BigInteger, nullable=False)
    actual_wallet_units: Mapped[int] = mapped_column(BigInteger, nullable=False)
    billed_cents: Mapped[int] = mapped_column(BigInteger, nullable=False)
    final: Mapped[bool] = mapped_column(Boolean, nullable=False)
    issue: Mapped[str | None] = mapped_column(String(32), nullable=True)
    evidence: Mapped[dict[str, Any]] = mapped_column(JSON_STORE, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class BillingWebhookEventModel(Base):
    """Idempotency ledger of Stripe webhook events already applied.

    The webhook endpoint records each ``evt_…`` id here inside the same
    transaction that applies the event's effect, and skips any event whose id is
    already present. Stripe guarantees at-least-once delivery, so without this a
    retried ``checkout.session.completed`` would credit the same purchase twice.
    """

    __tablename__ = "billing_webhook_events"

    event_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )


class BillingProviderKeyModel(Base):
    """One stored BYOK provider connection for an account, encrypted at rest.

    Backs BYOK mode: the user's provider key pays model usage while the Skynet balance
    covers sandbox usage, with no BYOK model fee. The secret is never stored
    in plaintext — only ``secret_ciphertext`` (the Fernet-encrypted bytes) is
    persisted, so a database dump never leaks a usable key. ``last4`` is the
    recognizable tail kept for masked display, and ``status`` records whether the
    connection was checked against its provider (``unverified`` / ``verified`` /
    ``invalid``) so the UI can tell a typo'd key from a working one before a job
    ever runs. ``api_base`` and ``params`` carry an optional custom endpoint and
    extra LiteLLM kwargs so a connection can target any OpenAI-compatible host,
    and ``label`` is an optional user-facing name. The surrogate ``id`` is the
    primary key, so an account may hold several connections for one provider
    (e.g. two OpenAI-compatible endpoints); ``(username, provider)`` is indexed
    for the run-path and settings lookups.
    """

    __tablename__ = "billing_provider_keys"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid4().hex)
    username: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    label: Mapped[str | None] = mapped_column(String(120), nullable=True)
    api_base: Mapped[str | None] = mapped_column(String(255), nullable=True)
    params: Mapped[dict[str, Any]] = mapped_column(JSON_STORE, nullable=False, default=dict)
    secret_ciphertext: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    last4: Mapped[str] = mapped_column(String(8), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="unverified", server_default="unverified")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    # SKY-958: a disabled key stays listed but is never used; the run path takes
    # the first enabled key of a provider by ``sort_order``. A deleted key keeps
    # its row (``deleted_at`` set, secret wiped) and is never listed or used.
    disabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # SKY-959 routing modes. With every flag off (prefer), a run tries the
    # provider's keys first and then the managed route. ``is_required``,
    # ``is_byok_only`` and ``is_exclusive`` forbid the managed route. Settings
    # no longer sets ``is_byok_only``; old rows keep it and act as required. A
    # fallback key is tried only after the managed route, so it cannot also
    # be BYOK only or exclusive.
    is_fallback: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())
    is_required: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())
    is_byok_only: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())
    is_exclusive: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())
    # SKY-960: the model ids this key serves. ``None`` means every model; a
    # run never sends a model that is not in the list through this key.
    allowed_models: Mapped[list[str] | None] = mapped_column(JSON_STORE, nullable=True)
    # SKY-1363, Mac app only: the linked hosted key this key mirrors, a
    # digest of the key's synced fields at the last sync, and a tag of the
    # hosted account that holds the pair. A key that changed since then has
    # another digest, so the sync knows which side changed. The tag keeps a
    # pair from one account from reading as a delete on another account.
    hosted_key_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    hosted_sync_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
    hosted_account: Mapped[str | None] = mapped_column(String(64), nullable=True)

    __table_args__ = (
        Index("ix_billing_provider_keys_username_provider", "username", "provider"),
        CheckConstraint(
            "NOT (is_fallback AND (is_byok_only OR is_exclusive))",
            name="ck_billing_provider_keys_fallback_mode",
        ),
    )


class UserConnectorModel(Base):
    """One linked third-party data account (a "connector") for a user.

    Connectors let a user import data from services they already use — today
    Hugging Face datasets — with their own account, so private and gated
    resources resolve with their permissions. Only Fernet ciphertext of the
    access token (and, for OAuth links, the refresh token) is persisted, under
    the same vault key as BYOK provider keys. ``auth_method`` records how the
    link was made (``oauth`` or a pasted ``token``), ``account_label`` is the
    remote account name for display, ``token_expires_at`` drives OAuth refresh,
    and ``status`` flips to ``invalid`` once the remote rejects the credential
    so the UI can prompt a reconnect. One row per ``(username, provider)``.
    """

    __tablename__ = "user_connectors"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid4().hex)
    username: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    auth_method: Mapped[str] = mapped_column(String(16), nullable=False)
    account_label: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # Google echoes every scope the user ever granted the client (include_granted_scopes),
    # so the list grows with each linked Google connector and outruns any fixed width.
    scopes: Mapped[str | None] = mapped_column(Text, nullable=True)
    secret_ciphertext: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    refresh_ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    token_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="connected", server_default="connected")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )

    __table_args__ = (UniqueConstraint("username", "provider", name="uq_user_connectors_username_provider"),)


class UserSecretModel(Base):
    """One named secret a user saved on their account for reuse across runs.

    Repository runs read these as environment variables inside the sandbox
    (build tokens, test credentials). Only Fernet ciphertext under the vault
    key is persisted; ``name`` is the environment variable name and is unique
    per user.
    """

    __tablename__ = "user_secrets"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid4().hex)
    username: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    secret_ciphertext: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    # The hosts the user approved for this secret (SKY-641). A run may send it
    # only to these, so an edited ascent.toml cannot redirect it. Empty
    # (every secret saved before SKY-641) means no host.
    allowed_hosts: Mapped[list[str]] = mapped_column(
        JSON_STORE, nullable=False, default=list, server_default=text("'[]'")
    )
    # Set for a network secret (SKY-1408): the firewall of the chat sandboxes adds the value under this header,
    # and nothing may give the value to a run or a sandbox.
    header: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )

    __table_args__ = (UniqueConstraint("username", "name", name="uq_user_secrets_username_name"),)


class ProtectedCredentialModel(Base):
    """One execution-scoped secret encrypted for use by a trusted parent relay.

    Public submission payloads retain only ``id`` and ``revision``. The raw
    credential is encrypted before job or preflight persistence and decrypted
    only in the API/worker parent immediately before it configures the scoped
    relay. ``audience_hash`` prevents a reference saved for one endpoint from
    being reused against another endpoint, while ``binding_id`` confines it to
    the execution budget that introduced it.
    """

    __tablename__ = "protected_credentials"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid4().hex)
    username: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    binding_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("execution_budgets.id", ondelete="CASCADE"), nullable=False, index=True
    )
    purpose: Mapped[str] = mapped_column(String(32), nullable=False)
    audience_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    secret_ciphertext: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )

    __table_args__ = (UniqueConstraint("username", "binding_id", "purpose", name="uq_protected_credential_binding"),)


class BillingOpenRouterKeyModel(Base):
    """One platform-provisioned OpenRouter runtime key per account.

    Backs provider-side spend capping for managed runs: when
    ``OPENROUTER_PROVISIONING_KEY`` is configured, the worker mints one
    OpenRouter runtime key per account and syncs its spend limit to the
    account's balance before each managed dispatch, so upstream spend is
    capped at OpenRouter itself even if every backend-side gate fails (see
    ``core.billing.openrouter_keys``). Only the Fernet-encrypted secret is
    persisted — the same at-rest contract as the BYOK vault — and ``key_hash``
    addresses the key in OpenRouter's key-management API. Deleting a row forces
    a fresh key to be minted on the account's next managed dispatch.
    """

    __tablename__ = "billing_openrouter_keys"

    username: Mapped[str] = mapped_column(String(255), primary_key=True)
    key_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    secret_ciphertext: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )


class SearchQueryLogModel(Base):
    """Anonymous log of public-corpus search queries, powering trending searches.

    One row is written per public ``POST /dashboard/search`` that carries a
    non-empty query, first page only — later pages are pagination of the same
    search, not new intent. Owner-scoped ("mine") searches are never logged;
    only the cross-user public corpus is. No user identity, IP, session, or
    filter state is stored — just the normalized query text and a timestamp —
    so a top-N trending aggregate can be computed without profiling anyone.
    """

    __tablename__ = "search_query_log"

    # BigInteger on Postgres (BIGSERIAL); INTEGER on SQLite so its rowid
    # autoincrement kicks in for the create_all-based test stores.
    id: Mapped[int] = mapped_column(
        BigInteger().with_variant(Integer(), "sqlite"),
        primary_key=True,
        autoincrement=True,
    )
    query_text: Mapped[str] = mapped_column(String(200), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        index=True,
    )


class TelemetryEventModel(Base):
    """Append-only product-telemetry event — how the app is actually used.

    One row per captured interaction (a page view, a labelled click, a named
    flow event). The browser SDK batches events to ``POST /telemetry/events``
    and they land here, queryable beside the rest of the product data.

    Identity is split deliberately. ``username`` is the *server-trusted* caller
    derived from the request's auth token (never from the request body), so it
    is set only when the batch was sent authenticated; the client can't forge
    another user's identity onto an event. ``anonymous_id`` is an opaque,
    per-browser id the SDK generates (no email, no name), letting pre-login and
    logged-out activity be funnel-counted without profiling a person.
    ``session_id`` scopes a single browsing session. No IP address is stored,
    and ``properties`` is contractually PII-free (the SDK only emits structural
    descriptors), so aggregates can be computed without holding personal data.

    ``occurred_at`` is the client-reported event time (best-effort, clock-skewed);
    ``received_at`` is the authoritative server insert time the read endpoints
    order and bucket on.
    """

    __tablename__ = "telemetry_events"

    # BigInteger on Postgres (BIGSERIAL); INTEGER on SQLite so its rowid
    # autoincrement kicks in for the create_all-based test stores.
    id: Mapped[int] = mapped_column(
        BigInteger().with_variant(Integer(), "sqlite"),
        primary_key=True,
        autoincrement=True,
    )
    event_name: Mapped[str] = mapped_column(String(80), nullable=False)
    occurred_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        index=True,
    )
    username: Mapped[str | None] = mapped_column(String(255), nullable=True)
    anonymous_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    session_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    path: Mapped[str | None] = mapped_column(String(512), nullable=True)
    locale: Mapped[str | None] = mapped_column(String(16), nullable=True)
    app_version: Mapped[str | None] = mapped_column(String(40), nullable=True)
    properties: Mapped[dict[str, Any]] = mapped_column(JSON_STORE, default=dict)
    context: Mapped[dict[str, Any]] = mapped_column(JSON_STORE, default=dict)

    # Top-events-over-time and per-user activity are the two read shapes; each
    # filters on its leading column and orders by recency, so a composite beats
    # two standalone indexes. The bare received_at index above still serves the
    # global time-series (all events, no name/user filter).
    __table_args__ = (
        Index("ix_telemetry_events_name_received", "event_name", "received_at"),
        Index("ix_telemetry_events_user_received", "username", "received_at"),
    )


class OptimizationShareLinkModel(Base):
    """Per-optimization sharing config keyed by a public link token.

    The ``token`` is the unguessable capability identifier embedded in the
    public ``/share/<token>`` URL. It is stored in plaintext because it IS the
    public identifier (like a ChatGPT share id), not a credential hash. The
    active (``revoked_at IS NULL``) row per optimization holds the sharing
    config. ``general_access`` selects the link policy: ``'restricted'`` (owner
    + invited members only) or ``'anyone'`` (anyone holding the link has
    access). ``general_role`` is the tier an ``'anyone'`` link grants a
    *signed-in* visitor — ``'viewer'`` or ``'editor'`` (never ``'owner'``;
    ownership is not transferred by link). An anonymous (logged-out) visitor
    never elevates past the read-only ``view`` tier regardless of
    ``general_role``, so a bare URL can never run inference on the owner's key.
    Revoking sets ``revoked_at`` so the public route returns 404 thereafter.
    Rows are removed when the optimization is deleted.
    """

    __tablename__ = "optimization_share_links"

    token: Mapped[str] = mapped_column(String(48), primary_key=True)
    optimization_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    created_by: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    general_access: Mapped[str] = mapped_column(
        String(16), nullable=False, default="restricted", server_default="restricted"
    )
    general_role: Mapped[str] = mapped_column(String(16), nullable=False, default="viewer", server_default="viewer")


class OptimizationShareGrantModel(Base):
    """A single per-user access grant on a shared optimization.

    Each row invites one ``grantee_username`` to an optimization with a tier
    ``role`` (``'viewer'`` / ``'editor'`` / ``'owner'``). The pair
    ``(optimization_id, grantee_username)`` is the primary key, so re-inviting a
    user replaces their existing grant. ``general_access`` on the link and these
    per-user grants coexist: an anyone-link can be on while named members hold
    higher roles. Rows are removed when the optimization is deleted.
    """

    __tablename__ = "optimization_share_grants"

    optimization_id: Mapped[str] = mapped_column(String(36), primary_key=True, index=True)
    grantee_username: Mapped[str] = mapped_column(String(255), primary_key=True)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    created_by: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )

    # Set when the grantee removes the item from their own "Shared with me"
    # view. Access is unchanged; listings skip the row until it is cleared.
    hidden_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # The composite PK leads with optimization_id, so "list everything shared
    # with this user" (filtering on grantee_username alone) could not use it.
    __table_args__ = (Index("ix_optimization_share_grants_grantee", "grantee_username"),)


class JobModel(Base):
    """SQLAlchemy model for the jobs table.

    The ``claimed_by`` / ``claimed_at`` / ``lease_expires_at`` triplet implements
    a DB-backed work queue safe for multi-pod horizontal scaling: each worker
    atomically claims a row via ``SELECT ... FOR UPDATE SKIP LOCKED`` and
    extends the lease while it holds the job. A pod that crashes leaves an
    expired lease which any other pod is free to re-claim on its next poll.
    """

    __tablename__ = "jobs"

    optimization_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending", index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC), index=True
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    estimated_remaining_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    message: Mapped[str | None] = mapped_column(Text, nullable=True)
    latest_metrics: Mapped[dict[str, Any]] = mapped_column(JSON_STORE, default=dict)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON_STORE, nullable=True)
    payload_overview: Mapped[dict[str, Any]] = mapped_column(JSON_STORE, default=dict)
    payload: Mapped[dict[str, Any] | None] = mapped_column(JSON_STORE, nullable=True)
    username: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    optimization_type: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    # Always "single" since SKY-656 deleted the DSPy workflow runs; orthogonal to
    # optimization_type. Hoisted from the payload overview at submit so a run's
    # shape is a first-class indexed column. NULL on legacy/child rows.
    composition: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    # Only the orphan sweep's requeues count here, so a manual resume does not
    # use up a step log run's MAX_AUTOMATIC_RESUMES (SKY-801).
    automatic_resumes: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    code_version: Mapped[str | None] = mapped_column(String(40), nullable=True, index=True)
    # The image a protected run first executed in. Every later box for the run,
    # a resume after a redeploy included, boots from it so checkpoints stay loadable.
    sandbox_image: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # The user images of the [run] and [metric] boxes, by role, pinned at the
    # first start so a resume boots the same two digests (SKY-737).
    box_images: Mapped[dict[str, Any] | None] = mapped_column(JSON_STORE, nullable=True)
    execution_generation: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    execution_budget_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    execution_budget_generation: Mapped[int | None] = mapped_column(Integer, nullable=True)
    stop_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    result_availability: Mapped[str | None] = mapped_column(String(16), nullable=True)
    terminal_evidence: Mapped[dict[str, Any] | None] = mapped_column(JSON_STORE, nullable=True)
    recovery: Mapped[dict[str, Any] | None] = mapped_column(JSON_STORE, nullable=True)
    claimed_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Set once, by the worker that wins the CAS update inside
    # ``claim_completion_notification`` — guarantees a single Slack/Teams
    # message per job even when orphan recovery re-runs a row.
    notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Kinds of in-run email already sent for this run (``new_best``,
    # ``stage:baseline``, ``digest:<window>`` ...). Kept on the row rather than
    # in worker memory so a resumed or orphan-recovered run never re-sends one,
    # and cleared with ``notified_at`` when the run is restarted from scratch.
    notification_claims: Mapped[list[str] | None] = mapped_column(JSON_STORE, nullable=True)
    # Optional client-supplied dedup key; lookups are scoped per submitter so
    # two users may legitimately reuse the same key without colliding.
    idempotency_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    # Precomputed byte size of this job's JSON columns (payload + result +
    # overview), maintained at write time so the unified per-user storage total
    # is a single indexed SUM rather than a scan that re-serializes every payload.
    stored_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, server_default="0")
    # Running sum of every completed leg's wall-clock duration. ``requeue_for_resume``
    # folds the finished leg in before clearing the timestamps, so elapsed reports net
    # active compute across resumes without ever counting the paused gap between legs.
    accumulated_runtime_seconds: Mapped[float] = mapped_column(Float, nullable=False, default=0.0, server_default="0")
    # The setup chat that created the run. Only the chat's own user reads it
    # unmasked, admins read it masked, and anyone else, also a new owner after
    # a transfer, gets 404. It is set only to a chat the submitter owns.
    # SET NULL keeps a chat delete free of the run.
    conversation_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("agent_conversations.id", ondelete="SET NULL"), nullable=True, index=True
    )
    workspace_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # The step log shard of the run (SKY-731). The shard map or the first step log flush
    # sets it once, and nothing changes it later, so a new shard never moves a run.
    # NULL and ``main`` both mean the main database.
    step_log_shard: Mapped[str | None] = mapped_column(String(64), nullable=True)

    __table_args__ = (
        Index("ix_jobs_status_created_at", "status", "created_at"),
        # "my optimizations, newest first" — the dominant list/sidebar query —
        # becomes a single backward index range scan instead of filter + sort.
        Index("ix_jobs_username_created_at", "username", "created_at"),
        Index("ix_jobs_lease_expires_at", "lease_expires_at"),
        # Lookup index for idempotency dedup; the corresponding PG-only
        # uniqueness guard (partial on idempotency_key IS NOT NULL) lives in
        # the alembic migration so two concurrent submits with the same key
        # cannot both create rows.
        Index("ix_jobs_username_idempotency_key", "username", "idempotency_key"),
        # Each new shard map with no extra shard looks for a job that records a shard other than
        # ``main`` (SKY-731). Almost every run records ``main``, so the index leaves those rows out:
        # it stays empty while no run uses an extra shard, and the lookup does not scan ``jobs``.
        Index(
            "ix_jobs_step_log_shard",
            "step_log_shard",
            postgresql_where=text("step_log_shard IS NOT NULL AND step_log_shard <> 'main'"),
            sqlite_where=text("step_log_shard IS NOT NULL AND step_log_shard <> 'main'"),
        ),
    )


# The ``terminal_evidence`` key of a run that recovery ended: it did no work between its last event and that end.
ENDED_WHILE_INTERRUPTED = "ended_while_interrupted"
# An engine that replays its committed steps on a resume sends their progress
# events again (SKY-808). A unique partial index keeps one row per job and
# string value under this metrics key, so a replayed keyed event adds no row.
PROGRESS_EVENT_KEY = "progress_event_key"
PROGRESS_EVENT_KEY_INDEX = "ux_job_progress_events_event_key"
# A key from a user subprocess is untrusted. Only a string of this length
# counts as a key; a longer one would also bloat the index entry.
MAX_PROGRESS_EVENT_KEY_LENGTH = 200
# Each dialect spells the JSON lookup its own way. The ON CONFLICT target of
# the keyed insert repeats these exact expressions so the database finds the index.
PROGRESS_EVENT_KEY_SQL = {
    "postgresql": (
        f"(metrics ->> '{PROGRESS_EVENT_KEY}')",
        f"jsonb_typeof(metrics -> '{PROGRESS_EVENT_KEY}') = 'string' "
        f"AND length(metrics ->> '{PROGRESS_EVENT_KEY}') BETWEEN 1 AND {MAX_PROGRESS_EVENT_KEY_LENGTH}",
    ),
    "sqlite": (
        f"json_extract(metrics, '$.{PROGRESS_EVENT_KEY}')",
        f"json_type(metrics, '$.{PROGRESS_EVENT_KEY}') = 'text' "
        f"AND length(json_extract(metrics, '$.{PROGRESS_EVENT_KEY}')) BETWEEN 1 AND {MAX_PROGRESS_EVENT_KEY_LENGTH}",
    ),
}


def progress_event_key(metrics: dict[str, Any]) -> str | None:
    """Return the event key that the unique key index covers, or ``None``.

    Args:
        metrics: Metric payload of a progress event.

    Returns:
        The key when it is a string of 1 to ``MAX_PROGRESS_EVENT_KEY_LENGTH``
        characters, else ``None``.
    """
    key = metrics.get(PROGRESS_EVENT_KEY)
    if isinstance(key, str) and 1 <= len(key) <= MAX_PROGRESS_EVENT_KEY_LENGTH:
        return key
    return None


class ProgressEventModel(Base):
    """SQLAlchemy model for the job_progress_events table."""

    __tablename__ = "job_progress_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    optimization_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    timestamp: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    event: Mapped[str | None] = mapped_column(String(255), nullable=True)
    metrics: Mapped[dict[str, Any]] = mapped_column(JSON_STORE, default=dict)

    __table_args__ = (
        Index("ix_job_progress_events_optimization_timestamp", "optimization_id", "timestamp"),
        *(
            Index(
                PROGRESS_EVENT_KEY_INDEX,
                "optimization_id",
                text(key_sql),
                unique=True,
                **{f"{dialect}_where": text(where_sql)},
            ).ddl_if(dialect=dialect)
            for dialect, (key_sql, where_sql) in PROGRESS_EVENT_KEY_SQL.items()
        ),
    )


class LogEntryModel(Base):
    """SQLAlchemy model for the job_logs table."""

    __tablename__ = "job_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    optimization_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    timestamp: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    level: Mapped[str] = mapped_column(String(20), nullable=False)
    logger: Mapped[str] = mapped_column(String(255), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    # Structured run-log fields, see core.run_log. NULL source is a row written
    # before they existed, which was always the host's.
    source: Mapped[str | None] = mapped_column(String(32), nullable=True)
    event: Mapped[str | None] = mapped_column(String(255), nullable=True)
    fields: Mapped[dict[str, Any] | None] = mapped_column(JSON_STORE, nullable=True)
    candidate: Mapped[str | None] = mapped_column(String(64), nullable=True)
    case_id: Mapped[str | None] = mapped_column(String(255), nullable=True)

    # Backs the per-job ordered reads (get_logs), which otherwise scan on the
    # single-column optimization_id index and sort timestamps in memory.
    __table_args__ = (Index("ix_job_logs_optimization_timestamp", "optimization_id", "timestamp"),)


class GepaCheckpointModel(Base):
    """The latest GEPA optimizer state for one in-flight GEPA run.

    Holds the pickled ``gepa_state.bin`` the GEPA engine writes at every
    iteration, so a run that dies mid-optimization (provider timeout, stalled
    worker, pod crash, user cancel) can be resumed from its last completed
    iteration rather than restarting and re-spending the whole budget. Keyed by
    ``(optimization_id, pair_index)``: a run uses the sentinel
    ``pair_index = -1`` (one row). The column stays because it is part of the
    primary key. A row is replaced in place on each iteration and deleted once
    that run succeeds, so its ``stored_bytes`` (the blob length, folded into the owner's
    "optimizations" footprint) only counts while a resumable failure is pending.
    Deleted with its parent job via the cascading foreign key. Postgres stores
    ``data`` as BYTEA; the per-row whole-blob read/write is the only access
    pattern, so it lives apart from the hot ``jobs`` table.
    """

    __tablename__ = "gepa_checkpoints"

    optimization_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("jobs.optimization_id", ondelete="CASCADE"), primary_key=True
    )
    pair_index: Mapped[int] = mapped_column(Integer, primary_key=True, default=-1)
    iteration: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    data: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    manifest: Mapped[dict[str, Any] | None] = mapped_column(JSON_STORE, nullable=True)
    stored_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )


class BlackboxAgentRunModel(Base):
    """One stored agent run of a black-box job: its answer, transcript and outcome.

    Only jobs from the retired agent target have these rows. No worker
    writes new rows (SKY-834). The run view still reads the stored rows, so
    it can show what each version did on each case. ``phase``/``trial``/
    ``example_id`` tie the row to the progress events that name the same
    run. ``stored_bytes`` folds into the owner's "optimizations" footprint;
    rows go with their job via the cascading foreign key.
    """

    __tablename__ = "blackbox_agent_runs"

    optimization_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("jobs.optimization_id", ondelete="CASCADE"), primary_key=True
    )
    run_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    phase: Mapped[str] = mapped_column(String(16), nullable=False)
    trial: Mapped[int | None] = mapped_column(Integer, nullable=True)
    example_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    case_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    label: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    model: Mapped[str | None] = mapped_column(String(255), nullable=True)
    exit_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    timed_out: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    elapsed_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    usage: Mapped[dict[str, Any]] = mapped_column(JSON_STORE, nullable=False, default=dict)
    check_result: Mapped[dict[str, Any] | None] = mapped_column(JSON_STORE, nullable=True)
    output: Mapped[str | None] = mapped_column(Text, nullable=True)
    transcript: Mapped[str] = mapped_column(Text, nullable=False, default="")
    stored_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )


class RunCallModel(Base):
    """One relay call made by a candidate of a run (SKY-364).

    The relay writes one row for each call out of a box: a model call, an MCP
    tool call, an ``openascent.call`` to a stage, an evaluator call or an
    allowed-host request. ``seq`` counts the candidate's calls from 1 and is
    the ``since`` cursor of the live read route. The store assigns it under a
    lock on the candidate row, so a call with a lower ``seq`` always commits
    first and a poll never skips one. ``id`` is only a row key: parallel
    writers can commit ids out of order. Bodies over the store's cap are cut;
    ``request_bytes``/``response_bytes`` keep the full size. Rows go with
    their job via the cascading foreign key.
    """

    __tablename__ = "run_calls"
    __table_args__ = (Index("ux_run_calls_job_candidate_seq", "optimization_id", "candidate_id", "seq", unique=True),)

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True)
    optimization_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("jobs.optimization_id", ondelete="CASCADE"), nullable=False
    )
    candidate_id: Mapped[str] = mapped_column(String(64), nullable=False)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    role: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    target: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    failure_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    cost_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    request: Mapped[str] = mapped_column(Text, nullable=False, default="")
    request_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    request_truncated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    response: Mapped[str] = mapped_column(Text, nullable=False, default="")
    response_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    response_truncated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class RunCandidateModel(Base):
    """The role and lifecycle state of one candidate of a run (SKY-364).

    The relay marks a candidate ``running`` on its first call and the worker
    marks it ``done`` or ``failed`` when it ends. Call count and cost come
    from ``run_calls``. ``last_seq`` is the ``seq`` of the candidate's last
    call; the store locks this row to assign the next one.
    """

    __tablename__ = "run_candidates"

    optimization_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("jobs.optimization_id", ondelete="CASCADE"), primary_key=True
    )
    candidate_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    role: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    last_seq: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )


class WorkspaceModel(Base):
    """A user's agent workspace: its policy, its budget and its storage format (SKY-710).

    ``storage_version`` names the tree and pack format the workspace's data
    uses, so a later format change can tell old data from new.
    """

    __tablename__ = "workspaces"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    username: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    policy: Mapped[dict[str, Any]] = mapped_column(JSON_STORE, nullable=False, default=dict)
    execution_budget_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    storage_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )


class StoragePackModel(Base):
    """One pack object that one step log flush wrote to the object store (SKY-710).

    The row commits in the same transaction as the pack's steps and tree
    objects, so a pack without a row is a flush that crashed after its PUT;
    recovery applies it.

    ``byte_size = -1`` marks a broken pack: the tree compactor found its object
    missing or shorter than its rows (SKY-716). Its rows stay on it, and the
    compactor no longer merges it. ``created_at`` is the write time, and for a
    pack that the compactor merged, the retire time.
    """

    __tablename__ = "storage_packs"
    # The compactor's candidate and retired-pack queries filter on created_at and sort by
    # (created_at, pack_key) with a LIMIT (SKY-802).
    __table_args__ = (Index("ix_storage_packs_created_at_pack_key", "created_at", "pack_key"),)

    pack_key: Mapped[str] = mapped_column(String(512), primary_key=True)
    worker_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    byte_size: Mapped[int] = mapped_column(BigInteger, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    # An entry in this pack has no row (account deletion, stale step, duplicate, gone job); the compactor
    # rewrites the pack without its bytes (SKY-733).
    needs_rewrite: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())


class AgentStepModel(Base):
    """One agent step: a command with its output and new tree, or a model response (SKY-710).

    ``step_id`` is ``<run_id>:<agent_id>:<seq>``, so a retried commit maps to
    the same row. The step body lives in the pack at ``pack_offset``/``pack_length``.
    ``run_id`` is the job id and the shard key. On the main database, rows go
    with their job via the cascading foreign key. Another shard has no
    ``jobs`` table, so a job delete (``purge_run_shards``) and an account
    purge (``purge_user_shards``) in ``tree_purge`` delete its rows (SKY-733).
    """

    __tablename__ = "agent_steps"
    __table_args__ = (
        Index("ux_agent_steps_run_agent_seq", "run_id", "agent_id", "seq", unique=True),
        # The compactor reads the rows of one pack and checks if any row points at a pack (SKY-802).
        Index("ix_agent_steps_pack_key", "pack_key"),
    )

    # run_id 36 + ":" + agent_id 64 + ":" + 10 digits of the largest Integer seq = 112.
    step_id: Mapped[str] = mapped_column(String(112), primary_key=True)
    run_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("jobs.optimization_id", ondelete="CASCADE"), nullable=False
    )
    agent_id: Mapped[str] = mapped_column(String(64), nullable=False)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    execution_generation: Mapped[int] = mapped_column(Integer, nullable=False)
    grant_list_id: Mapped[str] = mapped_column(String(64), nullable=False)
    tree_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    pack_key: Mapped[str] = mapped_column(String(512), nullable=False)
    pack_offset: Mapped[int] = mapped_column(BigInteger, nullable=False)
    pack_length: Mapped[int] = mapped_column(BigInteger, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )


class TreeObjectModel(Base):
    """One content-addressed tree or blob object that an account owns (SKY-710).

    ``object_id`` is the SHA-256 of the stored bytes, so the same content has
    one row for each account. ``byte_size`` counts toward the owner's storage
    footprint. No job foreign key: a tree outlives its run. The account
    deletion purge deletes an account's rows (see
    :mod:`core.storage.tree_purge`).
    """

    __tablename__ = "tree_objects"
    # The compactor reads the rows of one pack and checks if any row points at a pack (SKY-802).
    __table_args__ = (Index("ix_tree_objects_pack_key", "pack_key"),)

    username: Mapped[str] = mapped_column(String(255), primary_key=True)
    object_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    byte_size: Mapped[int] = mapped_column(BigInteger, nullable=False)
    pack_key: Mapped[str] = mapped_column(String(512), nullable=False)
    pack_offset: Mapped[int] = mapped_column(BigInteger, nullable=False)
    pack_length: Mapped[int] = mapped_column(BigInteger, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )


class AgentEffectModel(Base):
    """One outside effect of a run, keyed by its effect key, so a retry does it only once (SKY-710)."""

    __tablename__ = "agent_effects"

    run_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("jobs.optimization_id", ondelete="CASCADE"), primary_key=True
    )
    effect_key: Mapped[str] = mapped_column(String(255), primary_key=True)
    step_id: Mapped[str | None] = mapped_column(String(112), nullable=True)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON_STORE, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )


class SandboxTrialModel(Base):
    """One sandbox trial of a job, stored so a resume never repeats a paid trial (SKY-420).

    ``SandboxPool`` claims a ``pending`` or ``retryable_failed`` row before it
    runs the trial's box and writes ``succeeded``, ``retryable_failed`` or
    ``failed`` when the attempt ends. ``attempt`` is the number of the last
    claimed attempt, the ``N`` of the ``<trial_key>:attempt-N`` operation key.
    ``interrupted`` counts the attempts that a cancel or a crash ended; they do
    not use a retry of the policy. ``fingerprint`` identifies the trial's config: a resume with another
    config for the same key fails. Rows go with their job via the cascading
    foreign key.
    """

    __tablename__ = "sandbox_trials"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'running', 'succeeded', 'retryable_failed', 'failed')",
            name="ck_sandbox_trials_status",
        ),
        Index("ix_sandbox_trials_job_status", "optimization_id", "status"),
    )

    optimization_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("jobs.optimization_id", ondelete="CASCADE"), primary_key=True
    )
    trial_key: Mapped[str] = mapped_column(String(255), primary_key=True)
    fingerprint: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    interrupted: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    result_ref: Mapped[Any | None] = mapped_column(JSON_STORE, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    claimed_by: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )


class UserQuotaOverrideModel(Base):
    """SQLAlchemy model for live per-user quota overrides."""

    __tablename__ = "user_quota_overrides"

    username: Mapped[str] = mapped_column(String(255), primary_key=True)
    quota: Mapped[int | None] = mapped_column(Integer, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    updated_by: Mapped[str | None] = mapped_column(String(255), nullable=True)


class UserQuotaAuditModel(Base):
    """SQLAlchemy model for quota administration audit events."""

    __tablename__ = "user_quota_audit_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    actor: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    target_username: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    old_quota: Mapped[int | None] = mapped_column(Integer, nullable=True)
    new_quota: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )


class UserStorageQuotaOverrideModel(Base):
    """SQLAlchemy model for per-user storage-budget overrides.

    ``quota_bytes`` is a per-user ceiling in bytes that replaces the global
    ``settings.user_storage_quota_bytes`` default for this user. Uses
    ``BigInteger`` because an admin override may grant multi-gigabyte budgets
    that exceed the signed 32-bit range (2_147_483_647).
    """

    __tablename__ = "user_storage_quota_overrides"

    username: Mapped[str] = mapped_column(String(255), primary_key=True)
    quota_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    updated_by: Mapped[str | None] = mapped_column(String(255), nullable=True)


class JobEmbeddingModel(Base):
    """Per-job embedding row backing the recommendation service.

    One row is written after a job finishes successfully. Three named
    aspects are embedded independently so a similarity search can
    weigh them separately (``summary`` = LLM-authored task description,
    ``code`` = signature + metric source, ``schema`` = dataset schema
    digest). All use the configured embedding API model,
    MRL-truncated to ``EMBEDDING_DIM``.

    Metadata (``optimization_type``, ``winning_model``, ``winning_rank``)
    is denormalized from ``jobs`` so the search can filter and rerank
    without an extra join per-candidate. ``updated_at`` advances on every
    refresh so dashboard caches can detect resumed jobs without replacing the
    row.
    """

    __tablename__ = "job_embeddings"

    optimization_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    optimization_type: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    winning_model: Mapped[str | None] = mapped_column(String(255), nullable=True)
    winning_rank: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC), index=True
    )
    embedding_summary: Mapped[Any] = mapped_column(Vector(EMBEDDING_DIM), nullable=True)
    embedding_code: Mapped[Any] = mapped_column(Vector(EMBEDDING_DIM), nullable=True)
    embedding_schema: Mapped[Any] = mapped_column(Vector(EMBEDDING_DIM), nullable=True)
    is_recommendable: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false", index=True
    )
    is_private: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="false", index=True)
    baseline_metric: Mapped[float | None] = mapped_column(Float, nullable=True)
    optimized_metric: Mapped[float | None] = mapped_column(Float, nullable=True)
    summary_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    signature_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    metric_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    optimizer_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    optimizer_kwargs: Mapped[dict[str, Any] | None] = mapped_column(JSON_STORE, nullable=True)
    module_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    task_name: Mapped[str | None] = mapped_column(String(255), nullable=True)


class AgentConversationModel(Base):
    """Persisted generalist-agent conversation header.

    One row per user-owned thread. ``title`` is auto-derived from the first
    user message and may be edited via PATCH. ``pinned`` and ``archived_at``
    are mutually independent — an archived row may still be pinned.
    ``repo_provider`` binds the chat to a repository (``repository``) or,
    when it is ``local``, to a local folder (``repo_path``); ``None`` is an
    unbound chat. The binding only names the source; it gives no file access.
    ``repo_branch`` is the repository's branch; ``None`` is its default branch.
    ``activity`` is what the chat's latest turn does (``working``,
    ``approval`` or ``question``; ``None`` when idle), and ``activity_at`` is
    that turn's last heartbeat, or the time until which the chat counts as
    busy after an overlapped turn ended. ``last_seen_at`` is when the owner
    last read the chat; it is unread when ``updated_at`` is later.
    """

    __tablename__ = "agent_conversations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    username: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    pinned: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="false")
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    repo_provider: Mapped[str | None] = mapped_column(String(16), nullable=True)
    repository: Mapped[str | None] = mapped_column(String(255), nullable=True)
    repo_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    repo_branch: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # The owner's ``chat_environments`` row; NULL, or a row of another user, means the owner's default (SKY-1406).
    environment_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # The repositories that the user added to ``repository``, as [{repository, repo_branch}] (SKY-1409).
    extra_repositories: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON_STORE, nullable=True)
    # Never cleared: a message has no author, so the chat keeps what a former editor or owner wrote (SKY-1409).
    had_other_writers: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="false")
    # Never cleared: a command of the agent can have written a saved variable to a file of the box (SKY-1409).
    had_variables: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="false")
    activity: Mapped[str | None] = mapped_column(String(16), nullable=True)
    activity_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Whether the chat runs in code mode. The first message fixes it, so the tools of a chat never change.
    code_mode: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    # The chat pane's open tabs as {"tabs": [{id, kind, ref, pinned, preview}], "active": id}
    # (SKY-1148). A kind this server does not know stays, so a newer client keeps its tabs.
    pane_tabs: Mapped[dict[str, Any] | None] = mapped_column(JSON_STORE, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )

    __table_args__ = (
        Index("ix_agent_conversations_user_updated", "username", "updated_at"),
        Index("ix_agent_conversations_user_pinned", "username", "pinned"),
    )


class ChatWorkspaceModel(Base):
    """The saved files of one chat's repository copy, so a new sandbox can start with them (SKY-1403).

    One row for each repository and branch that the chat worked on. The files
    are the tree ``tree_id`` over the repository at ``commit``, without the
    paths in ``deleted``; a ``NULL`` tree means that nothing was changed yet.
    The tree objects belong to :func:`chat_owner`, not to the account's name,
    so they go away with the chat. ``left_out`` names the ignored folders that
    were too large to save. ``box_id`` is the sandbox that may save now, so a
    second sandbox of the same chat never overwrites newer files. ``commands``
    lists the commands that started and did not finish. ``snapshot`` names the
    provider's image of the last sandbox that closed, for a fast return; the
    saved tree stays the truth, because an image can expire.
    """

    __tablename__ = "chat_workspaces"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    conversation_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("agent_conversations.id", ondelete="CASCADE"), nullable=False
    )
    repository: Mapped[str] = mapped_column(String(255), nullable=False)
    ref: Mapped[str] = mapped_column(String(255), nullable=False)
    commit: Mapped[str] = mapped_column(String(64), nullable=False)
    tree_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    deleted: Mapped[list[str]] = mapped_column(JSON_STORE, nullable=False, default=list)
    left_out: Mapped[list[str]] = mapped_column(JSON_STORE, nullable=False, default=list)
    box_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    commands: Mapped[list[dict[str, Any]]] = mapped_column(JSON_STORE, nullable=False, default=list)
    snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSON_STORE, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )

    __table_args__ = (UniqueConstraint("conversation_id", "repository", "ref", name="uq_chat_workspaces_source"),)


class ChatForkModel(Base):
    """The source of a chat that is a fork.

    ``source_id`` has no foreign key: the source can be deleted, and the fork
    then still shows ``title``, the source's title at the time of the fork.
    ``user_turns`` counts the user messages that the fork took over.
    """

    __tablename__ = "chat_forks"

    conversation_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("agent_conversations.id", ondelete="CASCADE"), primary_key=True
    )
    source_id: Mapped[str] = mapped_column(String(36), nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    user_turns: Mapped[int] = mapped_column(Integer, nullable=False)


class ChatWorktreeModel(Base):
    """The Git worktree of a local chat, on the user's own computer.

    A chat with no row works in its project folder. ``worktree_path`` is null until
    the first message makes the worktree. ``conversation_id`` has no foreign key: the
    app deletes the worktree after the chat, so the row stays until then.
    ``setup_pending`` is true until the project's setup command ran in the worktree.
    """

    __tablename__ = "chat_worktrees"

    conversation_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    username: Mapped[str] = mapped_column(String(255), nullable=False)
    project_path: Mapped[str] = mapped_column(Text, nullable=False)
    worktree_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    branch: Mapped[str | None] = mapped_column(Text, nullable=True)
    base: Mapped[str | None] = mapped_column(Text, nullable=True)
    from_origin: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    setup_pending: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )


class ChatPullRequestModel(Base):
    """A pull request that a web chat opened, and whether the agent follows it up (SKY-1409).

    ``repository``, ``ref`` and ``commit`` name the chat's repository copy that
    the pull request came from. ``head_sha`` is the last commit that Skynet
    pushed to ``branch``: another one on GitHub means that someone else changed
    the branch. ``follow_up`` is the user's approval for later pushes to that one
    branch. ``stopped`` tells why Skynet turned it off, or, while it is on, which
    events start no turn. ``seen`` lists the checks and comments that Skynet
    already used, so one never starts two turns. ``turns`` counts the turns since
    the user turned it on. ``options`` holds the model, the effort and the
    language of these turns.
    """

    __tablename__ = "chat_pull_requests"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    conversation_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("agent_conversations.id", ondelete="CASCADE"), nullable=False
    )
    repository: Mapped[str] = mapped_column(String(255), nullable=False)
    ref: Mapped[str] = mapped_column(String(255), nullable=False)
    commit: Mapped[str] = mapped_column(String(64), nullable=False)
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    branch: Mapped[str] = mapped_column(String(255), nullable=False)
    base: Mapped[str] = mapped_column(String(255), nullable=False)
    head_sha: Mapped[str] = mapped_column(String(64), nullable=False)
    follow_up: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    stopped: Mapped[str | None] = mapped_column(String(32), nullable=True)
    seen: Mapped[list[str]] = mapped_column(JSON_STORE, nullable=False, default=list)
    turns: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    options: Mapped[dict[str, Any]] = mapped_column(JSON_STORE, nullable=False, default=dict)
    next_check_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )

    __table_args__ = (
        UniqueConstraint("conversation_id", "repository", "number", name="uq_chat_pull_requests_number"),
        Index("ix_chat_pull_requests_due", "follow_up", "next_check_at"),
    )


class ChatEnvironmentModel(Base):
    """What a user's chat sandboxes start with: setup script, variables, hosts and image (SKY-1406).

    Each user has a default environment, whose id comes from the username, so
    two requests cannot create two defaults. ``variables`` is the encrypted
    ``.env`` text. ``saved_copy`` names the provider's image of the file
    system after the setup script ran, with the key of the inputs that made
    it. ``setup`` is the state and the output of the last setup.
    ``repository_config`` says which agent configuration a chat uses from its
    repository; NULL means the defaults.
    """

    __tablename__ = "chat_environments"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    username: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    setup_script: Mapped[str] = mapped_column(Text, nullable=False, default="")
    variables: Mapped[str | None] = mapped_column(Text, nullable=True)
    allowed_hosts: Mapped[list[str]] = mapped_column(JSON_STORE, nullable=False, default=list)
    # ``none``, ``limited`` or ``full``. A row that names no level stays closed (SKY-1408).
    network_level: Mapped[str] = mapped_column(String(16), nullable=False, default="none", server_default="none")
    allow_package_managers: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="false")
    image: Mapped[str | None] = mapped_column(Text, nullable=True)
    dockerfile: Mapped[str | None] = mapped_column(Text, nullable=True)
    saved_copy: Mapped[dict[str, Any] | None] = mapped_column(JSON_STORE, nullable=True)
    setup: Mapped[dict[str, Any] | None] = mapped_column(JSON_STORE, nullable=True)
    repository_config: Mapped[dict[str, Any] | None] = mapped_column(JSON_STORE, nullable=True)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )


class AccountSkillModel(Base):
    """A skill that a user added for the web chat (SKY-1404).

    ``name_key`` is the case-folded name, so two names cannot meet in one
    folder on a Mac. ``storage_key`` names the object that holds a gzip tar,
    which the backend built from the checked files, ``SKILL.md`` included.
    ``archive`` holds the same tar for a skill that is not moved out of the
    database yet, and it wins when both are set (SKY-1756). ``digest`` names
    the paths and the contents of those files. ``listed`` is false for a skill that only the
    user may start. ``written_by`` names who wrote these files: ``web``
    for the web session, the link of a Mac, or ``api_token``. Null is not
    known, and the Mac sync asks its user about such files (SKY-1407).
    """

    __tablename__ = "account_skills"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    username: Mapped[str] = mapped_column(String(255), nullable=False)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    name_key: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    listed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    instructions: Mapped[str] = mapped_column(Text, nullable=False)
    archive: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    storage_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    digest: Mapped[str] = mapped_column(String(64), nullable=False)
    written_by: Mapped[str | None] = mapped_column(String(40), nullable=True)
    byte_size: Mapped[int] = mapped_column(Integer, nullable=False)
    file_count: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )

    __table_args__ = (UniqueConstraint("username", "name_key", name="uq_account_skills_name"),)


class AccountSkillDeletionModel(Base):
    """The time at which a skill left an account, for the sync with the Mac app (SKY-1407).

    A Mac that changed the skill compares the two times, so the later action
    wins. The row holds no name and no text of the skill.
    """

    __tablename__ = "account_skill_deletions"

    skill_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    username: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    deleted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )


class AccountExportModel(Base):
    """The one saved data export of an account, or the build of it (SKY-1756).

    ``id`` names one attempt, so an attempt that lost its row cannot finish
    another one. ``state`` is ``building``, ``ready`` or ``failed``. The build
    renews ``beat_at``; an old beat means that its server stopped.
    ``storage_key`` is set before the object exists, so the orphan sweep never
    takes a file that is still being written. A failed build names no object.
    ``link_hash`` is the SHA-256 hash
    of the token of a local download link. A bucket signs its own links.
    """

    __tablename__ = "account_exports"

    username: Mapped[str] = mapped_column(String(255), primary_key=True)
    id: Mapped[str] = mapped_column(String(36), nullable=False)
    format: Mapped[str] = mapped_column(String(16), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    storage_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    filename: Mapped[str | None] = mapped_column(Text, nullable=True)
    media_type: Mapped[str | None] = mapped_column(Text, nullable=True)
    byte_size: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    beat_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    link_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, unique=True)
    link_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


# The name space of the chat workspaces in ``tree_objects.username``. An account's name is an email address.
CHAT_OWNER_PREFIX = "chat:"


def chat_owner(workspace_id: str) -> str:
    """Return the ``tree_objects`` owner of one chat workspace's files.

    Args:
        workspace_id: The ``chat_workspaces`` id.

    Returns:
        The owner name.
    """
    return CHAT_OWNER_PREFIX + workspace_id


class AgentFeedbackReportModel(Base):
    """One report an agent sent when the user was not satisfied with a tool result (SKY-580).

    The agent writes the report with its ``send_feedback`` tool. The unique
    key on ``(conversation_id, user_message_id)`` keeps it to at most one
    report for each stored user message. A regenerate stores the message again
    with a new id, so it can get one more report. ``user_message_id`` is the stored user message the report
    is about. It has no foreign key on purpose: an edit or a regenerate deletes
    that message, and the report must stay. Postgres takes message ids from a
    sequence and never reuses them, so a later message never meets an old
    report. The row holds only a short quote of the user and the agent's
    summary, never secrets or file contents. Deleting the chat deletes its
    reports.
    """

    __tablename__ = "agent_feedback_reports"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    conversation_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("agent_conversations.id", ondelete="CASCADE"),
        nullable=False,
    )
    user_message_id: Mapped[int] = mapped_column(Integer, nullable=False)
    username: Mapped[str] = mapped_column(String(255), nullable=False)
    agent: Mapped[str] = mapped_column(String(64), nullable=False)
    tool_name: Mapped[str] = mapped_column(String(100), nullable=False)
    user_quote: Mapped[str] = mapped_column(String(300), nullable=False)
    summary: Mapped[str] = mapped_column(String(1000), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC), index=True
    )

    __table_args__ = (UniqueConstraint("conversation_id", "user_message_id", name="uq_agent_feedback_reports_message"),)


class AiConsentModel(Base):
    """The consent of one account to send its content to outside AI providers from a phone (SKY-1740).

    One row for each account: a newer text version replaces it, and an account
    that takes the consent back has no row.
    """

    __tablename__ = "ai_consent"

    username: Mapped[str] = mapped_column(String(255), primary_key=True)
    text_version: Mapped[int] = mapped_column(Integer, nullable=False)
    accepted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ContentReportModel(Base):
    """One report of a person about a bad AI answer in a chat (SKY-1740).

    The unique key keeps it to one report for each person and message.
    ``message_id`` has no foreign key on purpose, as in
    :class:`AgentFeedbackReportModel`: a regenerate deletes the message, and
    the report must stay. Deleting the chat deletes its reports.
    """

    __tablename__ = "content_reports"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    username: Mapped[str] = mapped_column(String(255), nullable=False)
    conversation_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("agent_conversations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    message_id: Mapped[int] = mapped_column(Integer, nullable=False)
    reason: Mapped[str] = mapped_column(String(32), nullable=False)
    note: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )

    __table_args__ = (UniqueConstraint("username", "message_id", name="uq_content_reports_person_message"),)


# A chat with no environment works in its scratch files, as a Claude Code
# session without a folder works in its scratch folder. They live in the
# database, so a web chat keeps them on any server.
class AgentScratchFileModel(Base):
    __tablename__ = "agent_scratch_files"

    conversation_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("agent_conversations.id", ondelete="CASCADE"),
        primary_key=True,
    )
    path: Mapped[str] = mapped_column(String(512), primary_key=True)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )


# What a chat's scripts leave behind in code mode: the memory of their machine
# (the row with an empty name), the full text of results that were cut, and a mark
# (``unsaved``) for each script whose changes are not in that memory and for each cut of the
# chat's history, until the model knows it.
# The machine's ``key`` is null until a first save, and its ``data`` is empty when there are
# no variables, and null when they were lost.
class AgentCodeStateModel(Base):
    __tablename__ = "agent_code_state"

    conversation_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("agent_conversations.id", ondelete="CASCADE"),
        primary_key=True,
    )
    name: Mapped[str] = mapped_column(String(200), primary_key=True)
    key: Mapped[str | None] = mapped_column(String(200), nullable=True)
    data: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    # In the machine's row, the newest turn, the only one that may write it, until it ends. In a mark, its turn,
    # or none when the chat's history was cut.
    turn: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # Whether the row is a mark.
    unsaved: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC), index=True
    )


class AgentCodeCallModel(Base):
    # A call of a script that can change something, from before it runs until its turn is stored.
    __tablename__ = "agent_code_calls"

    conversation_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("agent_conversations.id", ondelete="CASCADE"),
        primary_key=True,
    )
    run_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    tool: Mapped[str] = mapped_column(String(200), nullable=False)
    arguments: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class AgentMessageModel(Base):
    """Single turn inside an :class:`AgentConversationModel`.

    ``tool_calls`` is the rendered ``AgentToolCall[]`` payload exactly as the
    frontend stores it in React state — kept as JSON rather than normalized
    so the renderer needs no migration when tool shapes change.
    """

    __tablename__ = "agent_messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    conversation_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("agent_conversations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False, default="")
    tool_calls: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON_STORE, nullable=True)
    model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    # Five nullable training-metadata columns feed the training-ground harness
    # (training_ground_SPEC.md §4). Old rows predate the migration and stay
    # NULL; the optimize CLI filters them out via WHERE wizard_state_before IS NOT NULL.
    wizard_state_before: Mapped[dict[str, Any] | None] = mapped_column(JSON_STORE, nullable=True)
    wizard_state_after: Mapped[dict[str, Any] | None] = mapped_column(JSON_STORE, nullable=True)
    allowed_tools: Mapped[list[str] | None] = mapped_column(JSON_STORE, nullable=True)
    tool_schema_hashes: Mapped[dict[str, str] | None] = mapped_column(JSON_STORE, nullable=True)
    router_metadata: Mapped[dict[str, Any] | None] = mapped_column(JSON_STORE, nullable=True)
    # On a user row, the id that the client gave the send. The index below makes a repeated send find this row,
    # so it never starts a second turn. A copied row does not keep it.
    client_turn_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC), index=True
    )

    __table_args__ = (
        Index("ix_agent_messages_conv_created", "conversation_id", "created_at"),
        Index(
            "uq_agent_messages_conv_client_turn",
            "conversation_id",
            "client_turn_id",
            unique=True,
            postgresql_where=text("client_turn_id IS NOT NULL"),
            sqlite_where=text("client_turn_id IS NOT NULL"),
        ),
    )


class ConversationEmbeddingModel(Base):
    """Per-conversation embedding row backing the agent-history search.

    Mirrors :class:`JobEmbeddingModel` so the search dispatch and the
    backfill / purge plumbing can be lifted from the optimization corpus
    with a different source table. The ``summary_text`` column holds a
    ``model: <id>`` line, then the exact prose that was embedded with that
    model — concatenated user turns (and a slice of assistant replies)
    capped to a budget — so an embed can tell whether the vector is current.
    """

    __tablename__ = "conversation_embeddings"

    conversation_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("agent_conversations.id", ondelete="CASCADE"),
        primary_key=True,
    )
    username: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    embedding_summary: Mapped[Any] = mapped_column(Vector(EMBEDDING_DIM), nullable=True)
    summary_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Snapshot of ``conversation.updated_at`` at embed time. Used by the
    # backfill sweep to detect stale rows (conversation got new turns after
    # the last embed) without diffing message content.
    embedded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )


# Holds rows the wizard parsed in the browser so the generalist agent can
# submit ``/run`` without re-shipping the dataset through its context. Rows
# live here only between upload and submit; the frontend stages on upload,
# the /run handler dereferences by id, and stale rows are evicted by user/age.
class AgentStagedDatasetModel(Base):
    """Server-side cache of wizard dataset rows for agent-driven submits."""

    __tablename__ = "agent_staged_datasets"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    username: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    dataset_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    rows: Mapped[list[dict[str, Any]]] = mapped_column(JSON_STORE, nullable=False)
    row_count: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC), index=True
    )

    __table_args__ = (Index("ix_agent_staged_datasets_user_created", "username", "created_at"),)


# An image, video or audio file a user attached in an agent chat (SKY-707),
# or the original of an attached PDF, DOCX or XLSX (SKY-735).
# Only ``username`` reads it. ``mime_type`` comes from the file's own bytes,
# not from the upload header. The bytes count in the "agent_chats" storage.
# ``conversation_id`` names the stored chat that sent the file; deleting the
# chat deletes the file. A file no chat sent has none, and a sweep removes it.
class ChatMediaModel(Base):
    __tablename__ = "chat_media"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    username: Mapped[str] = mapped_column(String(255), nullable=False)
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    kind: Mapped[str] = mapped_column(String(8), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(128), nullable=False)
    byte_size: Mapped[int] = mapped_column(BigInteger, nullable=False)
    data: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )

    conversation_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("agent_conversations.id", ondelete="CASCADE"), nullable=True, index=True
    )

    __table_args__ = (Index("ix_chat_media_user_created", "username", "created_at"),)


# One left run-wizard setup per chat (SKY-1148), offered back on any device
# until the user submits or starts new. ``staged_dataset_id`` names the upload
# the setup uses, so the staged-dataset sweep keeps that upload while the
# draft exists. Deleting the chat deletes its draft.
class SetupDraftModel(Base):
    """Server copy of the run-wizard setup an account left."""

    __tablename__ = "setup_drafts"

    username: Mapped[str] = mapped_column(String(255), primary_key=True)
    conversation_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("agent_conversations.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    left_at: Mapped[int] = mapped_column(BigInteger, nullable=False)
    draft_values: Mapped[dict[str, str]] = mapped_column(JSON_STORE, nullable=False)
    chat: Mapped[dict[str, Any] | None] = mapped_column(JSON_STORE, nullable=True)
    staged_dataset_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    # Raised on each save and delete; a call that names an older one changes nothing.
    revision: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, server_default="0")
    # A delete keeps the row with no setup and a new revision, so a save sent
    # before the delete that arrives after it is refused.
    deleted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())
    # The latest save from each recent browser page, as [writer, seq, revision]
    # entries, oldest first. A load drops a browser copy whose save already landed.
    saves: Mapped[list[list[Any]]] = mapped_column(JSON_STORE, nullable=False, default=list, server_default="[]")
    # The highest revision a page that left ``saves`` made; a copy from an
    # unknown page that builds on an older revision may have landed.
    evicted_revision: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, server_default="0")
    # The revision of the last delete. A later save clears ``deleted`` but keeps
    # this, so a copy older than a submit cannot bring the submitted setup back.
    deleted_revision: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, server_default="0")
    # The edit lease: one browser page or the agent's turn edits the setup until
    # ``lock_expires_at``; a save from any other client fails until then.
    lock_client_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    lock_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )


# A repository run an MCP client builds one step at a time (SKY-320). Each
# step tool saves its part of ``spec`` and the submit tool turns the whole
# spec into a repository run request. The rows are agent scratch state, so
# the store caps how many each account keeps and drops old ones.
class McpRunDraftModel(Base):
    """Repository run setup that an MCP client builds step by step."""

    __tablename__ = "mcp_run_drafts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    username: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    spec: Mapped[dict[str, Any]] = mapped_column(JSON_STORE, nullable=False, default=dict)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )


class DatasetModel(Base):
    """One saved dataset in a user's personal library — a single file reference.

    Metadata only: the row bytes live in the one-to-one :class:`DatasetBlobModel`
    so this hot table stays narrow (a JSONB-inlined dataset would TOAST and slow
    every list query). ``byte_size`` is the uncompressed logical size shown to
    the user; ``stored_bytes`` is the compressed size that counts against the
    per-user quota. ``content_hash`` is the SHA-256 of the canonical uncompressed
    bytes — indexed with ``owner_username`` so a re-save of identical bytes can
    dedupe instead of storing a second copy. ``column_schema`` carries the saved
    column roles/kinds/order so picking the dataset in the submit wizard
    pre-fills the column step. ``source`` records the producing surface
    (``'upload'`` / ``'optimization'``); old rows may still hold ``'tagger'``.
    """

    __tablename__ = "datasets"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner_username: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    source: Mapped[str] = mapped_column(String(32), nullable=False, default="upload")
    row_count: Mapped[int] = mapped_column(Integer, nullable=False)
    column_count: Mapped[int] = mapped_column(Integer, nullable=False)
    byte_size: Mapped[int] = mapped_column(BigInteger, nullable=False)
    stored_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    column_schema: Mapped[dict[str, Any]] = mapped_column(JSON_STORE, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )

    __table_args__ = (Index("ix_datasets_owner_content_hash", "owner_username", "content_hash"),)


class DatasetBlobModel(Base):
    """The row bytes for one :class:`DatasetModel`, stored compressed and apart.

    Split from the metadata table so the whole-file read pattern avoids the
    random-access penalty TOAST imposes on a large JSONB column, and so the
    bytes can later move behind an object-store seam without touching the
    metadata schema. ``data`` holds the ``compression``-encoded serialization of
    the rows in ``content_type`` (``'csv'`` / ``'json'``). Deleted with its
    parent dataset via the cascading foreign key.
    """

    __tablename__ = "dataset_blobs"

    dataset_id: Mapped[str] = mapped_column(String(36), ForeignKey("datasets.id", ondelete="CASCADE"), primary_key=True)
    content_type: Mapped[str] = mapped_column(String(16), nullable=False)
    compression: Mapped[str] = mapped_column(String(16), nullable=False)
    data: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )


class DatasetShareLinkModel(Base):
    """Per-dataset sharing config keyed by a public link token.

    Mirrors :class:`OptimizationShareLinkModel` for the dataset library: the
    ``token`` is the unguessable capability embedded in the public
    ``/datasets/share/<token>`` URL, stored in plaintext because it IS the
    public identifier, not a credential hash. The active (``revoked_at IS
    NULL``) row per dataset holds the config. ``general_access`` is
    ``'restricted'`` (owner + invited members only) or ``'anyone'`` (anyone
    holding the link). ``general_role`` is the tier an ``'anyone'`` link grants
    a signed-in visitor — ``'viewer'`` or ``'editor'`` (never ``'owner'``).
    Unlike the optimization variant, the ``dataset_id`` foreign key cascades, so
    deleting a dataset removes its link rows automatically.
    """

    __tablename__ = "dataset_share_links"

    token: Mapped[str] = mapped_column(String(48), primary_key=True)
    dataset_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("datasets.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    created_by: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    general_access: Mapped[str] = mapped_column(
        String(16), nullable=False, default="restricted", server_default="restricted"
    )
    general_role: Mapped[str] = mapped_column(String(16), nullable=False, default="viewer", server_default="viewer")


class DatasetShareGrantModel(Base):
    """A single per-user access grant on a shared library dataset.

    Mirrors :class:`OptimizationShareGrantModel`: each row invites one
    ``grantee_username`` to a dataset with a tier ``role`` (``'viewer'`` /
    ``'editor'`` / ``'owner'``). The pair ``(dataset_id, grantee_username)`` is
    the primary key, so re-inviting a user replaces their grant. The
    ``dataset_id`` foreign key cascades, removing grants when the dataset is
    deleted.
    """

    __tablename__ = "dataset_share_grants"

    dataset_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("datasets.id", ondelete="CASCADE"),
        primary_key=True,
        index=True,
    )
    grantee_username: Mapped[str] = mapped_column(String(255), primary_key=True)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    created_by: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )

    # Set when the grantee removes the item from their own "Shared with me"
    # view. Access is unchanged; listings skip the row until it is cleared.
    hidden_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # The composite PK leads with dataset_id, so "list everything shared with
    # this user" (filtering on grantee_username alone) could not use it.
    __table_args__ = (Index("ix_dataset_share_grants_grantee", "grantee_username"),)


class ChatShareLinkModel(Base):
    """Per-chat sharing config keyed by a public link token.

    The agent-chat twin of :class:`DatasetShareLinkModel`. The active
    (``revoked_at IS NULL``) row per conversation holds the config; the
    ``conversation_id`` foreign key cascades, so deleting a chat removes it.
    """

    __tablename__ = "chat_share_links"

    token: Mapped[str] = mapped_column(String(48), primary_key=True)
    conversation_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("agent_conversations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    created_by: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    general_access: Mapped[str] = mapped_column(
        String(16), nullable=False, default="restricted", server_default="restricted"
    )
    general_role: Mapped[str] = mapped_column(String(16), nullable=False, default="viewer", server_default="viewer")


class ChatShareGrantModel(Base):
    """A single per-user access grant on a shared agent chat.

    The agent-chat twin of :class:`DatasetShareGrantModel`; the pair
    ``(conversation_id, grantee_username)`` is the primary key.
    """

    __tablename__ = "chat_share_grants"

    conversation_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("agent_conversations.id", ondelete="CASCADE"),
        primary_key=True,
        index=True,
    )
    grantee_username: Mapped[str] = mapped_column(String(255), primary_key=True)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    created_by: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )

    __table_args__ = (Index("ix_chat_share_grants_grantee", "grantee_username"),)


class LeaseMixin:
    """The lease of a row that one worker at a time runs (``core.worker.schedule_core``).

    A row with a ``lease_token`` belongs to one worker until ``lease_until``.
    ``started_at`` is set right before the run can cost money: a lease that
    never started is free again, and a started run is never started twice.
    """

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    lease_token: Mapped[str | None] = mapped_column(String(36), nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ContinuousPlanModel(Base):
    """A schedule that keeps one successful run improving with fresh, linked runs.

    ``source_optimization_id`` is the run the plan was enabled from and
    ``incumbent_optimization_id`` the version the customer approved last.
    ``permitted`` names the inputs that may refresh without a setup change, and
    ``baseline_snapshot`` holds the inputs of the last reviewed cycle, so a check
    with no permitted change records a skip instead of a run. ``pause_reason``
    keeps a customer's pause apart from an allowance or funds pause, because a
    monthly reset may lift only the latter. ``schedule_rule`` is the repeat rule
    (``core.worker.continuous_schedule.ScheduleRule``); ``schedule`` keeps its
    frequency name, and plans saved before rules existed have only that.
    """

    __tablename__ = "continuous_plans"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    username: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    source_optimization_id: Mapped[str] = mapped_column(String(36), nullable=False)
    incumbent_optimization_id: Mapped[str] = mapped_column(String(36), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    pause_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    schedule: Mapped[str] = mapped_column(String(16), nullable=False)
    schedule_rule: Mapped[dict[str, Any] | None] = mapped_column(JSON_STORE, nullable=True)
    next_check_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    permitted: Mapped[dict[str, Any]] = mapped_column(JSON_STORE, nullable=False, default=dict)
    source: Mapped[dict[str, Any] | None] = mapped_column(JSON_STORE, nullable=True)
    pending_inputs: Mapped[dict[str, Any]] = mapped_column(JSON_STORE, nullable=False, default=dict)
    baseline_snapshot: Mapped[dict[str, Any]] = mapped_column(JSON_STORE, nullable=False, default=dict)
    monthly_limit_cents: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cycle_budget_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )

    __table_args__ = (UniqueConstraint("source_optimization_id", name="uq_continuous_plans_source_optimization_id"),)


class ContinuousCycleModel(LeaseMixin, Base):
    """One scheduled check of a continuous plan and the fresh run it started, if any.

    ``slot`` is the scheduled time the check claimed. The unique
    ``(plan_id, slot)`` pair is what stops overlapping checks, retries and
    several workers from recording the same check twice. ``month`` is the
    ``YYYY-MM`` allowance the cycle's spend counts against, kept after the
    month rolls over.
    """

    __tablename__ = "continuous_cycles"

    plan_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    slot: Mapped[str] = mapped_column(String(40), nullable=False)
    month: Mapped[str] = mapped_column(String(7), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    changes: Mapped[list[str]] = mapped_column(JSON_STORE, nullable=False, default=list)
    detail_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    detail_params: Mapped[dict[str, Any]] = mapped_column(JSON_STORE, nullable=False, default=dict)
    snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSON_STORE, nullable=True)
    optimization_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    execution_budget_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    incumbent_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    candidate_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    spent_cents: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )

    __table_args__ = (UniqueConstraint("plan_id", "slot", name="uq_continuous_cycles_plan_slot"),)


class ScheduleRunModel(Base):
    """One start of a schedule: what the hourly limits count, and the run history of a chat schedule.

    ``schedule_id`` is a chat schedule or a continuous plan. ``trigger`` is
    ``schedule``, ``loop``, ``manual`` for Run now, or ``rerun`` when the user gave
    a finished single run a new time. ``token`` is the lease of the run, and empty
    while a manual run waits. A plan keeps its results in its own checks, so its
    rows have no ``outcome``. A row outlives its schedule: a new schedule must not
    reset the count.
    """

    __tablename__ = "schedule_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(255), nullable=False)
    schedule_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    trigger: Mapped[str] = mapped_column(String(16), nullable=False)
    token: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    outcome: Mapped[str | None] = mapped_column(String(16), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    conversation_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    cents: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (Index("ix_schedule_runs_username_created_at", "username", "created_at"),)


class McpServerConnectionModel(Base):
    """One user's OAuth sign-in to a remote MCP server, named as a connector.

    ``name`` is the connector name that a run payload lists in ``env_connectors``.
    ``credentials_encrypted`` is a Fernet blob under ``BYOK_VAULT_KEY`` with the
    client registration, the token endpoint and the tokens; the plaintext never
    reaches the database or the box. A ``pending`` row waits for the OAuth
    callback: the database keeps only the sha256 of its single-use ``state``.

    ``status`` is ``pending``, ``connected``, ``needs_auth`` or ``failed``
    (SKY-1231). A disabled connection keeps its status and has ``enabled``
    false. ``tool_approvals`` maps a tool name to ``auto``, ``prompt`` or
    ``approve``; a tool that is not in it is ``prompt``.
    ``client_registration`` is how Skynet got its OAuth client:
    ``preregistered``, ``cimd`` or ``dcr``, or ``none`` for a row with no
    OAuth client: a dataset row, or a server that needs no sign-in (its
    stored access token is empty). A pre-registered client secret
    stays in the settings and is never stored here. ``last_error`` is the
    i18n key of the last failure.

    ``kind`` is ``remote`` for a remote MCP server, or ``dataset`` for a
    dataset connector that Skynet serves as an MCP server in process
    (SKY-1240). A ``dataset`` row has no tokens and an empty ``server_url``;
    its ``preset`` is the connector provider, whose credential stays in
    ``user_connectors``.
    """

    __tablename__ = "mcp_server_connections"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    username: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(40), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False, server_default="")
    preset: Mapped[str | None] = mapped_column(String(40), nullable=True)
    server_url: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False, default="remote", server_default="remote")
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default=true())
    tool_approvals: Mapped[dict[str, str]] = mapped_column(
        JSON_STORE, nullable=False, default=dict, server_default=text("'{}'")
    )
    client_registration: Mapped[str] = mapped_column(String(16), nullable=False, server_default="dcr")
    last_error: Mapped[str | None] = mapped_column(String(80), nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    credentials_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    pending_state_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    pending_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    pending_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )

    __table_args__ = (UniqueConstraint("username", "name", name="uq_mcp_server_connections_owner_name"),)


# An artifact is a page the agent builds (SKY-1046). It is a workspace object
# of its one owner: every chat of the owner can list, open and change it.
# ``conversation_id`` only names the chat that made it; deleting that chat
# sets it to NULL and keeps the artifact. ``latest_version`` is
# the number of its newest row in ``artifact_versions``. ``dataset_id`` is the
# dataset it binds to (SKY-1049), ``budget_id`` its execution budget and
# ``budget_cap_cents`` the cap the user set (SKY-1050, null until set).
# ``first_label_write_at`` is the first label write from the artifact; the
# label-to-run rate reads it (SKY-1051).
class ArtifactModel(Base):
    __tablename__ = "artifacts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    username: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    conversation_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("agent_conversations.id", ondelete="SET NULL"), nullable=True, index=True
    )
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    latest_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    dataset_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    budget_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    budget_cap_cents: Mapped[int | None] = mapped_column(Integer, nullable=True)
    first_label_write_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # The library entry the artifact opened from or saved to (SKY-1057). No
    # foreign key: deleting the entry keeps the artifact.
    library_entry_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # ``pending`` while a shared UI waits for its setup stage, ``confirmed``
    # after it; null for the owner's own artifacts (SKY-1057).
    setup_state: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # The receiver's network choice at the setup stage. Jobs of a set-up
    # artifact run with no network until it is true.
    network_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )


# One full copy of an artifact's content. ``message_id`` names the chat
# message that made it; a later write from the same message replaces the copy,
# so one agent turn makes one version. It has no foreign key on purpose: an edit or a
# regenerate deletes that message, and the version must stay.
class ArtifactVersionModel(Base):
    __tablename__ = "artifact_versions"

    artifact_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("artifacts.id", ondelete="CASCADE"), primary_key=True
    )
    number: Mapped[int] = mapped_column(Integer, primary_key=True)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    message_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )


# The key-value store an artifact page reads and writes (SKY-1049).
class ArtifactStorageModel(Base):
    __tablename__ = "artifact_storage"

    artifact_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("artifacts.id", ondelete="CASCADE"), primary_key=True
    )
    key: Mapped[str] = mapped_column(String(255), primary_key=True)
    value: Mapped[Any] = mapped_column(JSON_STORE, nullable=True)
    byte_size: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )


# A UI in one account's library (SKY-1057). It keeps its own content in
# ``artifact_library_versions``, so it outlives the chat and the artifact it
# came from: ``source_artifact_id`` has no foreign key. ``shared_by`` names the
# owner of an accepted share; such an entry opens with the setup stage.
class ArtifactLibraryEntryModel(Base):
    __tablename__ = "artifact_library_entries"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    username: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    source_artifact_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    shared_by: Mapped[str | None] = mapped_column(String(255), nullable=True)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    latest_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )


# One immutable version of a library entry: the UI code and its manifest
# (the dataset columns the UI expects).
class ArtifactLibraryVersionModel(Base):
    __tablename__ = "artifact_library_versions"

    entry_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("artifact_library_entries.id", ondelete="CASCADE"), primary_key=True
    )
    number: Mapped[int] = mapped_column(Integer, primary_key=True)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    manifest: Mapped[dict[str, Any]] = mapped_column(JSON_STORE, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )


# The sharing config of one library entry, keyed by its public link token. It
# mirrors ``DatasetShareLinkModel``: the active (``revoked_at IS NULL``) row
# holds ``general_access`` (``restricted`` or ``anyone``) and the
# ``general_role`` an ``anyone`` link grants. The entry foreign key cascades.
class ArtifactLibraryShareLinkModel(Base):
    __tablename__ = "artifact_library_share_links"

    token: Mapped[str] = mapped_column(String(48), primary_key=True)
    entry_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("artifact_library_entries.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    created_by: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    general_access: Mapped[str] = mapped_column(
        String(16), nullable=False, default="restricted", server_default="restricted"
    )
    general_role: Mapped[str] = mapped_column(String(16), nullable=False, default="viewer", server_default="viewer")


# One member grant on a library entry. It mirrors ``DatasetShareGrantModel``:
# ``(entry_id, grantee_username)`` is the key, so a new invite replaces the
# grant. ``hidden_at`` is set when the grantee removes the entry from their own
# library; access stays the same.
class ArtifactLibraryShareGrantModel(Base):
    __tablename__ = "artifact_library_share_grants"

    entry_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("artifact_library_entries.id", ondelete="CASCADE"),
        primary_key=True,
    )
    grantee_username: Mapped[str] = mapped_column(String(255), primary_key=True)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    created_by: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    hidden_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # The key leads with entry_id, so the "shared with me" listing needs its own index.
    __table_args__ = (Index("ix_artifact_library_share_grants_grantee", "grantee_username"),)


# A UI one account sends to another Skynet account by email (SKY-1057). It
# copies the code and the manifest at one version, nothing else. A share to
# an unknown email has no ``recipient_username`` and reaches nobody.
# ``status`` is pending, accepted, declined or stopped; ``entry_id`` is the
# receiver's library entry after an accept.
class ArtifactShareModel(Base):
    __tablename__ = "artifact_shares"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    artifact_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("artifacts.id", ondelete="CASCADE"), nullable=False, index=True
    )
    version_number: Mapped[int] = mapped_column(Integer, nullable=False)
    created_by: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    recipient_email: Mapped[str] = mapped_column(String(255), nullable=False)
    recipient_username: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    manifest: Mapped[dict[str, Any]] = mapped_column(JSON_STORE, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending", server_default="pending")
    entry_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    responded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


# A background model call an artifact page started (SKY-1050). The worker
# picks up ``queued`` rows; ``cost_cents`` is the settled charge.
class ArtifactJobModel(Base):
    __tablename__ = "artifact_jobs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    artifact_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("artifacts.id", ondelete="CASCADE"), nullable=False, index=True
    )
    username: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    # The chat that started the job; its notice goes there. NULL for a start from the artifact's frame,
    # or after the chat that started it is deleted.
    conversation_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("agent_conversations.id", ondelete="SET NULL"), nullable=True, index=True
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="queued", server_default="queued")
    request: Mapped[dict[str, Any]] = mapped_column(JSON_STORE, nullable=False, default=dict)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON_STORE, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    cost_cents: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )

    __table_args__ = (Index("ix_artifact_jobs_status_created", "status", "created_at"),)


# The user's answer, given once, that lets an artifact use one of their
# connectors (SKY-1052).
class ArtifactConnectorGrantModel(Base):
    __tablename__ = "artifact_connector_grants"

    artifact_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("artifacts.id", ondelete="CASCADE"), primary_key=True
    )
    connector: Mapped[str] = mapped_column(String(64), primary_key=True)
    username: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    allowed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )


# The tokens that a vendor counted for a request with no user text (SKY-1456).
# ``key`` is a hash of the request, from ``vendor_count_store.count_key``.
class VendorCountModel(Base):
    __tablename__ = "vendor_count_cache"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    vendor: Mapped[str] = mapped_column(String(16), nullable=False)
    model: Mapped[str] = mapped_column(String(128), nullable=False)
    tokens: Mapped[int] = mapped_column(Integer, nullable=False)
    counted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)


# The count requests that all servers together sent to a vendor in the current
# minute (SKY-1456). No request goes out before ``paused_until``.
class VendorCountLimitModel(Base):
    __tablename__ = "vendor_count_limits"

    vendor: Mapped[str] = mapped_column(String(16), primary_key=True)
    window_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used: Mapped[int] = mapped_column(Integer, nullable=False)
    paused_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ChatScheduleModel(LeaseMixin, Base):
    """A prompt that an agent chat runs by itself: a loop, a calendar rule or one later run.

    ``kind`` is ``interval``, ``calendar``, ``self_paced`` or ``once``; ``target``
    is ``chat`` for a run in the home chat, or ``new_chat`` for a new chat for
    each run. A row with a lease belongs to one worker. ``started_at`` is set, and
    ``next_at`` moves, in one write right before the turn starts: a claim that
    never started costs nothing and is free again, and a crash never runs a
    started slot twice. ``reason`` says why the row is paused or ended, or what an active
    row waits for. ``trust_mode`` is the chat's permission mode at creation; a
    later user turn may only narrow it. ``run_now_at`` is set while a run that the
    user started by hand waits for its turn; the schedule's own times stay.
    """

    __tablename__ = "chat_schedules"

    username: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    conversation_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("agent_conversations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    title: Mapped[str] = mapped_column(String(120), nullable=False)
    prompt: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    target: Mapped[str] = mapped_column(String(16), nullable=False, default="chat")
    interval_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    rule: Mapped[dict[str, Any] | None] = mapped_column(JSON_STORE, nullable=True)
    timezone: Mapped[str] = mapped_column(String(64), nullable=False, default="UTC")
    model: Mapped[str | None] = mapped_column(String(255), nullable=True)
    reasoning_effort: Mapped[str | None] = mapped_column(String(16), nullable=True)
    trust_mode: Mapped[str] = mapped_column(String(32), nullable=False)
    locale: Mapped[str | None] = mapped_column(String(16), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    next_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    anchor_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_conversation_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    run_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    run_now_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # When a calendar schedule became a loop; the life of the loop starts then.
    loop_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    total_cents: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    needs_user: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    stop_requested: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )


class StoredTokenizerModel(Base):
    """What the tokenizer job found for one open model that has no packed tokenizer (SKY-1456).

    ``state`` is ``ready``, ``skipped`` or ``failed``, and ``reason`` is a fixed code for the last two.
    The object store holds the file of a ready row under ``tokenizers/<sha256>.json``.
    """

    __tablename__ = "stored_tokenizers"

    model: Mapped[str] = mapped_column(String(255), primary_key=True)
    repo: Mapped[str] = mapped_column(String(255), nullable=False)
    commit: Mapped[str | None] = mapped_column(String(40), nullable=True)
    sha256: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    size_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    license: Mapped[str | None] = mapped_column(String(64), nullable=True)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    reason: Mapped[str | None] = mapped_column(String(64), nullable=True)
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class TokenCountCheckModel(Base):
    """How well one tokenizer counts one public model (SKY-1456). Numbers only: no user, no chat and no text.

    ``checks`` are the turns that compared the count with the provider's own, and ``bad`` those that missed it.
    """

    __tablename__ = "token_count_checks"

    model: Mapped[str] = mapped_column(String(255), primary_key=True)
    method: Mapped[str] = mapped_column(String(16), primary_key=True)
    tokenizer: Mapped[str] = mapped_column(String(80), primary_key=True)
    turns: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    checks: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    bad: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_gap: Mapped[float | None] = mapped_column(Float, nullable=True)
    last_used_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    warned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class RemoteControlLimitsModel(Base):
    """What a paired phone may do on this computer (SKY-1739). No row means that each limit is at its lowest value.

    ``max_mode`` is never ``full_access``: that mode has its own switch. ``all_chats`` is false when
    the person chose single chats. The other switches name command groups.
    """

    __tablename__ = "remote_control_limits"

    username: Mapped[str] = mapped_column(String(255), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    all_chats: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    max_mode: Mapped[str] = mapped_column(String(32), nullable=False, default="supervised")
    full_access: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    terminal: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    files: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    git: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    route: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    session_approval: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class RemoteControlFolderModel(Base):
    """A folder that the person approved for the phone. ``path`` is its real path at that time.

    ``kind`` is ``folder``, or ``clones`` for the folder with the repositories that Skynet clones.
    """

    __tablename__ = "remote_control_folders"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    username: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    path: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False, default="folder")


class RemoteControlGitProgramsModel(Base):
    """The Git hooks and other programs that the person approved for a phone (SKY-1715).

    ``digest`` covers them all. ``place`` is the SHA-256 of ``path``, the top folder of a repository. The programs in
    the settings of the user belong to each repository: there ``path`` is empty and ``place`` is the digest.
    """

    __tablename__ = "remote_control_git_programs"

    username: Mapped[str] = mapped_column(String(255), primary_key=True)
    place: Mapped[str] = mapped_column(String(64), primary_key=True)
    path: Mapped[str] = mapped_column(Text, nullable=False)
    digest: Mapped[str] = mapped_column(String(64), nullable=False)
    approved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class RemoteControlChatModel(Base):
    """The person's choice for one chat: ``allowed`` puts it on the phone, false takes it out."""

    __tablename__ = "remote_control_chats"

    conversation_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("agent_conversations.id", ondelete="CASCADE"), primary_key=True
    )
    username: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    allowed: Mapped[bool] = mapped_column(Boolean, nullable=False)


class RemoteControlQueueModel(Base):
    """The messages of phones that wait for the end of a turn in one chat, in their order (SKY-1706).

    They are here so that a restart of the app loses none. ``held`` means that nothing starts before the person says so.
    """

    __tablename__ = "remote_control_queues"

    conversation_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("agent_conversations.id", ondelete="CASCADE"), primary_key=True
    )
    username: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    held: Mapped[bool] = mapped_column(Boolean, nullable=False)
    messages: Mapped[list[dict[str, Any]]] = mapped_column(JSON_STORE, nullable=False)


class RemoteControlPhoneModel(Base):
    """A paired phone. The keys are public P-256 points in the 65-byte uncompressed form."""

    __tablename__ = "remote_control_phones"

    username: Mapped[str] = mapped_column(String(255), primary_key=True)
    phone_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    device_public_key: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    command_public_key: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    paired_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class RemoteControlCommandModel(Base):
    """The local log of one phone command, which also stops a second run of the same command.

    It never holds the text of a message, an answer or a file. ``content_hash`` tells if a repeat has the same
    content. It is an HMAC, so nobody can guess a short text from it. ``run_id`` names the backend process that
    accepted the command: a row with no ``finished_at`` from another process has an unknown result. There is no
    foreign key, so the log stays when the chat or the phone goes away.
    """

    __tablename__ = "remote_control_commands"

    username: Mapped[str] = mapped_column(String(255), primary_key=True)
    phone_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    command_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    phone_name: Mapped[str] = mapped_column(String(100), nullable=False)
    command: Mapped[str] = mapped_column(String(64), nullable=False)
    # As long as the longest id that the protocol allows, because the phone chooses it.
    conversation_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    run_id: Mapped[str] = mapped_column(String(32), nullable=False)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    result: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reason: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Only a fixed sentence of the app.
    message: Mapped[str | None] = mapped_column(String(300), nullable=True)
    ids: Mapped[dict[str, str]] = mapped_column(JSON_STORE, nullable=False, default=dict)
    detail: Mapped[dict[str, str] | None] = mapped_column(JSON_STORE, nullable=True)
