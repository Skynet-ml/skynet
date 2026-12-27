"""The caller's environments for the sandboxes of the web chat. [INTERNAL]"""

from __future__ import annotations

import contextlib
import logging
import threading
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Annotated, Any
from uuid import uuid4

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, StrictBool
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ...service_gateway.agents.attachment_sandbox import environment_setup
from ...service_gateway.agents.chat_environment import (
    ALLOWED_HOSTS_MAX,
    DOCKERFILE_MAX_BYTES,
    SETUP_SCRIPT_MAX_BYTES,
    VARIABLES_MAX_BYTES,
    ChatEnvironment,
    VariablesError,
    default_environment_id,
    loaded_environment,
    new_default,
    open_variables,
    owned_environment,
    read_variables,
    seal_variables,
    setup_network,
    stored_config,
)
from ...service_gateway.agents.chat_environment_setup import ended_copy, setup_is_running
from ...service_gateway.agents.chat_network import DEFAULT_NETWORK_LEVEL, NetworkLevel, clean_network_host
from ...service_gateway.agents.chat_workspace import WorkspaceError
from ...storage.models import AgentConversationModel, ChatEnvironmentModel
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError

logger = logging.getLogger(__name__)

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]

ENVIRONMENTS_MAX = 50
NAME_MAX_CHARS = 100
IMAGE_MAX_CHARS = 512
# An error repeats at most this much of a host that is not valid.
_HOST_SHOWN_CHARS = 100
# How long the request waits until the new setup is visible in the list.
_CLAIM_WAIT_SECONDS = 15.0


# Which agent configuration of the repository a web chat uses. Hooks and MCP servers are
# programs of the repository, and they run in the chat's sandbox.
class ChatRepositoryConfig(BaseModel):
    instructions: StrictBool = Field(default=True, description="AGENTS.md, CLAUDE.md and .claude/rules.")
    skills: StrictBool = Field(default=True, description="The skills, commands and agents of the repository.")
    hooks: StrictBool = Field(default=False, description="Run the hooks of .claude/settings.json in the sandbox.")
    mcp_servers: StrictBool = Field(default=False, description="Run the servers of .mcp.json in the sandbox.")


# What the user writes. The setup script does not get the variables, and the agent can read them.
# ``_checked`` holds the limits: a Pydantic error has no code, so the form could not translate it.
class ChatEnvironmentBody(BaseModel):
    name: str
    setup_script: str = Field(default="", description="Bash that runs as root before the agent starts.")
    variables: str = Field(default="", description="Environment variables in .env format. The agent can read them.")
    allowed_hosts: list[str] = Field(
        default_factory=list,
        description="Hosts that the sandbox may reach at the limited level: exact names or *.suffix.",
    )
    network_level: NetworkLevel | None = Field(
        default=None,
        description="none: no network. limited: allowed_hosts and the package hosts. full: all public hosts. "
        "Without a value, a new environment gets the default level and an old one keeps its level.",
    )
    allow_package_managers: bool | None = Field(
        default=None,
        description="Whether the limited level also allows package and container registries, GitHub and cloud SDK "
        "hosts. Without a value, a new environment allows them and an old one keeps its setting.",
    )
    image: str | None = Field(default=None, description="An image that replaces the default machine.")
    dockerfile: str | None = Field(default=None, description="Dockerfile text, built in place of an image.")
    repository_config: ChatRepositoryConfig | None = Field(
        default=None,
        description="What a chat uses from its repository. Null keeps the stored values, or the defaults.",
    )


# The last setup: running, done, failed (the script's fault) or stopped (any other cause).
class ChatEnvironmentSetup(BaseModel):
    state: str
    reason: str | None = None
    output: str = ""
    at: datetime


class ChatEnvironmentView(ChatEnvironmentBody):
    id: str
    is_default: bool
    # When the saved file system after the setup was made; null when there is none.
    saved_at: datetime | None = None
    setup: ChatEnvironmentSetup | None = None


class ChatEnvironmentList(BaseModel):
    environments: list[ChatEnvironmentView]


def _view(row: ChatEnvironmentModel) -> ChatEnvironmentView:
    """Project a stored environment for its owner.

    Args:
        row: The stored row.

    Returns:
        The response, with the variables as the user wrote them.
    """
    setup = ChatEnvironmentSetup.model_validate(row.setup) if row.setup else None
    if setup is not None and setup.state == "running" and not setup_is_running(row.setup, datetime.now(UTC)):
        # Its backend is gone, so nothing will ever end it.
        setup.state = "stopped"
    copy = row.saved_copy or {}
    saved_at = copy.get("created_at") if "ended" not in copy else None
    # ``model_construct`` keeps a stored value that a later, stricter rule would refuse.
    return ChatEnvironmentView.model_construct(
        id=row.id,
        is_default=row.id == default_environment_id(row.username),
        name=row.name,
        setup_script=row.setup_script,
        variables=open_variables(row.variables),
        allowed_hosts=list(row.allowed_hosts),
        network_level=row.network_level,
        allow_package_managers=row.allow_package_managers,
        image=row.image,
        dockerfile=row.dockerfile,
        repository_config=ChatRepositoryConfig(**asdict(stored_config(row.repository_config))),
        saved_at=datetime.fromisoformat(saved_at) if saved_at else None,
        setup=setup,
    )


def _phone_view(row: ChatEnvironmentModel) -> ChatEnvironmentView:
    """Project a stored environment for a phone, without the fields that can hold a secret (SKY-1704).

    Names each field it keeps, so a new field stays out until someone adds it here.

    Args:
        row: The stored row.

    Returns:
        The response, with every other field at its empty default.
    """
    view = _view(row)
    return ChatEnvironmentView.model_construct(
        id=view.id,
        is_default=view.is_default,
        name=view.name,
        network_level=view.network_level,
        saved_at=view.saved_at,
        setup=ChatEnvironmentSetup(state=view.setup.state, at=view.setup.at) if view.setup else None,
    )


def _invalid(code: str, **params: Any) -> DomainError:
    """Build the refusal of a value that the form shows in the user's language.

    Args:
        code: The end of the message code.
        **params: The values in the message.

    Returns:
        The error.
    """
    return DomainError(f"agent.environment.{code}", status=422, **params)


def _can_be_stored(text: str) -> bool:
    """Tell whether PostgreSQL can store a text.

    Args:
        text: The text.

    Returns:
        False for a NUL, and for half of a surrogate pair, which JSON can carry and UTF-8 cannot.
    """
    try:
        return b"\0" not in text.encode()
    except UnicodeEncodeError:
        return False


def _clean_host(host: str) -> str:
    """Normalize one allowed host. The sandbox firewall takes no regular expression.

    Args:
        host: The host as given.

    Returns:
        The exact name or ``*.suffix``.

    Raises:
        DomainError: 422 for any other text.
    """
    try:
        return clean_network_host(host)
    except ValueError:
        raise _invalid("host_invalid", host=host[:_HOST_SHOWN_CHARS]) from None


def _checked(body: ChatEnvironmentBody) -> ChatEnvironmentBody:
    """Check the user's values, and take a blank image or Dockerfile as none.

    Args:
        body: The values as given.

    Returns:
        The cleaned values.

    Raises:
        DomainError: 422 for a value that a sandbox or the database cannot use.
    """
    name, image, dockerfile = body.name.strip(), (body.image or "").strip(), body.dockerfile or ""
    if not all(map(_can_be_stored, (name, body.setup_script, body.variables, image, dockerfile, *body.allowed_hosts))):
        raise _invalid("character_invalid")
    if not 1 <= len(name) <= NAME_MAX_CHARS:
        raise _invalid("name_invalid", limit=NAME_MAX_CHARS)
    for field, text, limit in (
        ("script", body.setup_script, SETUP_SCRIPT_MAX_BYTES),
        ("variables", body.variables, VARIABLES_MAX_BYTES),
        ("dockerfile", dockerfile, DOCKERFILE_MAX_BYTES),
    ):
        if len(text.encode()) > limit:
            raise _invalid(f"{field}_too_long", limit=limit // 1024)
    if len(body.allowed_hosts) > ALLOWED_HOSTS_MAX:
        raise _invalid("hosts_limit", limit=ALLOWED_HOSTS_MAX)
    hosts = list(dict.fromkeys(_clean_host(host) for host in body.allowed_hosts))
    if len(image) > IMAGE_MAX_CHARS:
        raise _invalid("image_too_long", limit=IMAGE_MAX_CHARS)
    if image and dockerfile.strip():
        raise _invalid("image_or_dockerfile")
    try:
        read_variables(body.variables)
    except VariablesError as exc:
        raise _invalid("variables_invalid", line=exc.line) from exc
    return ChatEnvironmentBody(
        name=name,
        setup_script=body.setup_script,
        variables=body.variables,
        allowed_hosts=hosts,
        network_level=body.network_level,
        allow_package_managers=body.allow_package_managers,
        image=image or None,
        dockerfile=dockerfile if dockerfile.strip() else None,
        repository_config=body.repository_config,
    )


def _write(row: ChatEnvironmentModel, given: ChatEnvironmentBody) -> None:
    """Put the user's values on a row.

    Args:
        row: The row; the caller commits it.
        given: The values as the user wrote them.

    Raises:
        DomainError: 422 when a value cannot be used.
    """
    body = _checked(given)
    before = _setup_inputs(row)
    row.name = body.name
    row.setup_script = body.setup_script
    row.variables = seal_variables(body.variables)
    row.allowed_hosts = body.allowed_hosts
    # A client from before the levels sends neither value, and must not change what the user chose. The columns of a
    # new row are still None here.
    row.network_level = body.network_level or row.network_level or DEFAULT_NETWORK_LEVEL
    if body.allow_package_managers is not None:
        row.allow_package_managers = body.allow_package_managers
    elif row.allow_package_managers is None:
        row.allow_package_managers = True
    row.image = body.image
    row.dockerfile = body.dockerfile
    # A client that does not know the switches sends none, and must not reset them.
    if body.repository_config is not None:
        row.repository_config = body.repository_config.model_dump()
    row.updated_at = datetime.now(UTC)
    # No chat can start from the copy of the old inputs, so its owner stops paying now. The sweep deletes it.
    if row.saved_copy and _setup_inputs(row) != before:
        row.saved_copy = ended_copy(row.saved_copy, row.updated_at)


def _setup_inputs(row: ChatEnvironmentModel) -> tuple[Any, ...]:
    """List the values that decide what a setup leaves in the saved copy.

    Args:
        row: The environment.

    Returns:
        The script, the network settings, and the machine image.
    """
    return row.setup_script, *setup_network(row), row.image, row.dockerfile


def usable_environment(session: Session, username: str, environment_id: str) -> ChatEnvironmentModel:
    """Find an active environment of the caller, and create the row of the default one.

    Args:
        session: An open session; the caller commits it.
        username: The caller.
        environment_id: The id.

    Returns:
        The row.

    Raises:
        DomainError: 404 when the caller has no such environment.
    """
    row = owned_environment(session, username, environment_id)
    if row is None and environment_id == default_environment_id(username):
        # The caller's transaction goes on when another request of the same user made the row first.
        with contextlib.suppress(IntegrityError), session.begin_nested():
            session.add(new_default(username))
        row = owned_environment(session, username, environment_id)
    if row is None or row.archived_at is not None:
        raise DomainError("agent.environment.not_found", status=404)
    return row


def _delete_unused_archived(session: Session, username: str) -> None:
    """Delete the archived environments that no chat can use, so a user's rows have a limit.

    Args:
        session: An open session; the caller commits it.
        username: The user.
    """
    used = select(AgentConversationModel.id).where(AgentConversationModel.environment_id == ChatEnvironmentModel.id)
    archived = session.scalars(
        select(ChatEnvironmentModel)
        .where(
            ChatEnvironmentModel.username == username,
            ChatEnvironmentModel.archived_at.is_not(None),
            ~used.exists(),
        )
        .with_for_update()
    )
    now = datetime.now(UTC)
    for row in archived:
        # The sweep finds a stored copy by its row, and a running setup still has to store its result.
        if not row.saved_copy and not setup_is_running(row.setup, now):
            session.delete(row)


def create_chat_environments_router(*, job_store: Any) -> APIRouter:
    """Build the caller-scoped router of the chat environments.

    Args:
        job_store: Job-store instance whose engine holds the environments.

    Returns:
        A router with list, create, replace, archive and setup routes.
    """
    router = APIRouter()

    @router.get(
        "/agent/environments",
        response_model=ChatEnvironmentList,
        summary="List the caller's chat environments",
    )
    def list_environments(user: AuthenticatedUserDep) -> ChatEnvironmentList:
        """Return the caller's active environments, the default one first.

        Args:
            user: Authenticated caller.

        Returns:
            The environments. The default one is in the list also before its first save.
            A phone gets a short view of each.
        """
        default_id = default_environment_id(user.username)
        with Session(job_store.engine) as session:
            rows = list(
                session.scalars(
                    select(ChatEnvironmentModel)
                    .where(ChatEnvironmentModel.username == user.username, ChatEnvironmentModel.archived_at.is_(None))
                    .order_by(ChatEnvironmentModel.created_at, ChatEnvironmentModel.id)
                )
            )
            default = next((row for row in rows if row.id == default_id), None) or new_default(user.username)
            others = [row for row in rows if row.id != default_id]
            project = _phone_view if user.phone else _view
            return ChatEnvironmentList(environments=[project(row) for row in (default, *others)])

    @router.post(
        "/agent/environments",
        response_model=ChatEnvironmentView,
        status_code=201,
        summary="Create a chat environment",
    )
    def create_environment(body: ChatEnvironmentBody, user: AuthenticatedUserDep) -> ChatEnvironmentView:
        """Store a new environment.

        Args:
            body: Its values.
            user: Authenticated caller, who owns it.

        Returns:
            The stored environment.

        Raises:
            DomainError: 409 at the most environments of one user, 422 for a value that cannot be used.
        """
        default_id = default_environment_id(user.username)
        with Session(job_store.engine) as session:
            # The default row always exists after this, and its lock lets one request of the user count at a time.
            usable_environment(session, user.username, default_id)
            session.get_one(ChatEnvironmentModel, default_id, with_for_update=True)
            _delete_unused_archived(session, user.username)
            count = session.scalar(
                select(func.count())
                .select_from(ChatEnvironmentModel)
                .where(
                    ChatEnvironmentModel.username == user.username,
                    ChatEnvironmentModel.id != default_id,
                    ChatEnvironmentModel.archived_at.is_(None),
                )
            )
            if (count or 0) >= ENVIRONMENTS_MAX:
                raise DomainError("agent.environment.limit", status=409, limit=ENVIRONMENTS_MAX)
            row = ChatEnvironmentModel(id=str(uuid4()), username=user.username, created_at=datetime.now(UTC))
            _write(row, body)
            session.add(row)
            session.commit()
            return _view(row)

    @router.put(
        "/agent/environments/{environment_id}",
        response_model=ChatEnvironmentView,
        summary="Replace the values of a chat environment",
    )
    def put_environment(
        environment_id: str, body: ChatEnvironmentBody, user: AuthenticatedUserDep
    ) -> ChatEnvironmentView:
        """Replace an environment's values. The next sandbox of its chats uses them.

        Args:
            environment_id: The environment.
            body: The new values.
            user: Authenticated caller; must own it.

        Returns:
            The stored environment.

        Raises:
            DomainError: 404 when the caller has no such environment, 422 for a value that cannot be used.
        """
        with Session(job_store.engine) as session:
            row = usable_environment(session, user.username, environment_id)
            _write(row, body)
            session.commit()
            return _view(row)

    @router.post(
        "/agent/environments/{environment_id}/archive",
        status_code=204,
        summary="Archive a chat environment",
    )
    def archive_environment(environment_id: str, user: AuthenticatedUserDep) -> None:
        """Hide an environment from new chats. The chats that use it keep it.

        Args:
            environment_id: The environment.
            user: Authenticated caller; must own it.

        Raises:
            DomainError: 404 when the caller has no such environment, 409 for the default one.
        """
        if environment_id == default_environment_id(user.username):
            raise DomainError("agent.environment.default_stays", status=409)
        with Session(job_store.engine) as session:
            usable_environment(session, user.username, environment_id).archived_at = datetime.now(UTC)
            session.commit()

    @router.post(
        "/agent/environments/{environment_id}/setup",
        response_model=ChatEnvironmentView,
        status_code=202,
        summary="Run the setup script of a chat environment",
    )
    def run_environment_setup(environment_id: str, user: AuthenticatedUserDep) -> ChatEnvironmentView:
        """Run only the setup, so the user can test it. The caller's wallet pays, and the list shows the result.

        Args:
            environment_id: The environment.
            user: Authenticated caller; must own it.

        Returns:
            The environment with its running setup.

        Raises:
            DomainError: 404 when the caller has no such environment, 409 for an empty script or a running setup.
        """
        engine = job_store.engine
        with Session(engine) as session:
            row = usable_environment(session, user.username, environment_id)
            session.commit()
            if not row.setup_script.strip():
                raise DomainError("agent.environment.setup_empty", status=409)
            if setup_is_running(row.setup, datetime.now(UTC)):
                raise DomainError("agent.environment.setup_running", status=409)

        def load() -> ChatEnvironment:
            """Read the environment again, because the user can edit it while the script runs.

            Returns:
                The environment.

            Raises:
                WorkspaceError: When it is gone.
            """
            with Session(engine) as session:
                row = owned_environment(session, user.username, environment_id)
                if row is None:
                    raise WorkspaceError("The environment was deleted.")
                return loaded_environment(row)

        visible = threading.Event()

        def run() -> None:
            """Run the script. The row keeps each result, so a failure needs no answer here."""
            try:
                environment_setup(engine, user.username, load).prepare(again=True, on_run=visible.set)
            except WorkspaceError:
                logger.info("A test of a chat environment's setup did not succeed")
            except Exception as error:
                logger.warning("A test of a chat environment's setup broke: %s", type(error).__name__)
            finally:
                visible.set()

        # Its own thread: a setup can take half an hour, and the request threads serve everyone.
        threading.Thread(target=run, name="chat-environment-setup", daemon=True).start()
        visible.wait(_CLAIM_WAIT_SECONDS)
        with Session(engine) as session:
            return _view(usable_environment(session, user.username, environment_id))

    return router
