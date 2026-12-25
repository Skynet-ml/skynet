"""The environments of the web chat: what a user's sandboxes start with (SKY-1406).

An environment holds a setup script, environment variables, the hosts that a
sandbox may reach, and an optional image. A chat names one environment of its
owner. Every read filters on the owner, so a chat that changes owner, or a
wrong id, gives the new owner's default and never another user's environment.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
from dataclasses import dataclass, field, fields
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid5

from sqlalchemy import Engine, select, update
from sqlalchemy.orm import Session

from ...connectors.env_file import parse_env
from ...connectors.vault import vault_cipher
from ...sandbox.environment import NetworkPolicy
from ...storage.models import AgentConversationModel, ChatEnvironmentModel
from .chat_network import DEFAULT_NETWORK_LEVEL, NETWORK_LEVELS, NetworkLevel, NetworkSecret, network_policy

SETUP_SCRIPT_MAX_BYTES = 64 * 1024
VARIABLES_MAX_BYTES = 32 * 1024
ALLOWED_HOSTS_MAX = 200
DOCKERFILE_MAX_BYTES = 64 * 1024
DEFAULT_NAME = "Default"
_DEFAULTS = UUID("6c0c5bd2-5b0c-4a52-9c9b-0a8f5a0f1d6e")
# The agent's own marks in a command, for example the id that a file save looks for.
_RESERVED_NAME = re.compile(r"^SKYNET_", re.IGNORECASE)


class VariablesError(ValueError):
    """A line of the ``.env`` text that cannot be used. It never carries a value."""

    def __init__(self, line: int, name: str | None = None) -> None:
        """Keep the place of the bad line.

        Args:
            line: The line number, from 1.
            name: The variable's name, when it is safe to show.
        """
        super().__init__(f"Line {line} of the environment variables cannot be read.")
        self.line = line
        self.name = name


def read_variables(text: str) -> dict[str, str]:
    """Read ``.env`` text, and refuse it when a line cannot be used.

    Args:
        text: One ``NAME=value`` for each line; a quoted value can run over more lines.

    Returns:
        The names and values, in order.

    Raises:
        VariablesError: At the first bad line, or for a name that Skynet uses itself.
    """
    parsed = parse_env(text, keep_empty=True)
    if parsed.skipped:
        raise VariablesError(parsed.skipped[0].line, parsed.skipped[0].name)
    values = parsed.values
    for name in values:
        if _RESERVED_NAME.match(name):
            line = next(
                number
                for number, text_line in enumerate(text.splitlines(), 1)
                if re.match(rf"\s*(export\s+)?{re.escape(name)}\s*=", text_line)
            )
            raise VariablesError(line, name)
    return values


@dataclass(frozen=True)
class RepositoryConfig:
    """Which agent configuration a web chat uses from its repository.

    Hooks and MCP servers are programs of the repository, so they start off.
    Only the owner's settings request changes a value.
    """

    instructions: bool = True
    skills: bool = True
    hooks: bool = False
    mcp_servers: bool = False


def stored_config(value: Any) -> RepositoryConfig:
    """Read the switches of an environment.

    Args:
        value: The stored value; ``None`` in an environment that never got one.

    Returns:
        The switches, with the default for each one that is not stored.
    """
    given = value if isinstance(value, dict) else {}
    names = [item.name for item in fields(RepositoryConfig)]
    return RepositoryConfig(**{name: given[name] for name in names if isinstance(given.get(name), bool)})


@dataclass(frozen=True)
class ChatEnvironment:
    """One environment as a sandbox uses it."""

    id: str
    username: str
    name: str
    setup_script: str = ""
    variables: dict[str, str] = field(default_factory=dict, repr=False)
    allowed_hosts: tuple[str, ...] = ()
    network_level: NetworkLevel = "none"
    allow_package_managers: bool = False
    image: str | None = None
    dockerfile: str | None = None
    saved_copy: dict[str, Any] | None = None

    def copy_key(self, base: str) -> str:
        """Name the inputs of a saved copy, so a change to one of them makes a new copy.

        Args:
            base: The image that the sandbox starts from.

        Returns:
            A hash of the script, the allowed hosts and the image.
        """
        inputs = json.dumps([self.setup_script, *setup_network(self), base])
        return hashlib.sha256(inputs.encode()).hexdigest()

    def network(self, secrets: tuple[NetworkSecret, ...] = ()) -> NetworkPolicy:
        """Make the firewall rules of a sandbox with this environment.

        Args:
            secrets: The owner's network secrets; none for a setup, whose disk other chats start from.

        Returns:
            The rules.
        """
        return network_policy(self.network_level, self.allowed_hosts, self.allow_package_managers, secrets)

    def export_variables(self, command: str) -> str:
        """Give the environment variables to one agent command.

        They are in the command's text and not in the sandbox call's
        environment, because a sandbox that got values there keeps no image.

        Args:
            command: The agent's shell command.

        Returns:
            The command, after the text that sets the variables.
        """
        if not self.variables:
            return command
        # The provider quotes the command twice in one argument, and Linux limits an argument to 128 KB.
        # A quoted value can grow five times there. Base64 has no sign that a quote makes longer.
        values = "".join(f"{name}={value}\0" for name, value in self.variables.items())
        packed = base64.b64encode(values.encode()).decode("ascii")
        return (
            'while IFS= read -r -d "" SKYNET_VARIABLE; do export "$SKYNET_VARIABLE"; done '
            f"< <(printf %s {packed} | base64 -d)\nunset SKYNET_VARIABLE\n{command}"
        )


def setup_network(environment: ChatEnvironment | ChatEnvironmentModel) -> tuple[Any, ...]:
    """List the network settings that decide what a setup script could download.

    Args:
        environment: A stored or a loaded environment.

    Returns:
        The hosts in one order, and more for a level that a list of hosts does not describe. A copy from
        before the levels keeps its key.
    """
    if environment.network_level == "full":
        return [], "full"
    if environment.network_level == "none":
        return ([],)
    hosts = sorted(environment.allowed_hosts or [])
    return (hosts, "packages") if environment.allow_package_managers else (hosts,)


def default_environment_id(username: str) -> str:
    """Return the id of a user's default environment.

    Args:
        username: The user.

    Returns:
        The same id each time, so two requests cannot create two defaults.
    """
    return str(uuid5(_DEFAULTS, username))


def seal_variables(text: str) -> str | None:
    """Encrypt the ``.env`` text for storage.

    Args:
        text: The text as the user wrote it.

    Returns:
        The encrypted text, or ``None`` for no text.
    """
    return vault_cipher().encrypt(text.encode()).decode("ascii") if text.strip() else None


def open_variables(stored: str | None) -> str:
    """Decrypt the ``.env`` text.

    Args:
        stored: What :func:`seal_variables` returned.

    Returns:
        The text as the user wrote it.
    """
    return vault_cipher().decrypt(stored.encode("ascii")).decode() if stored else ""


def owned_environment(session: Session, username: str, environment_id: str | None) -> ChatEnvironmentModel | None:
    """Find a user's environment.

    Args:
        session: An open session.
        username: The user who must own the row.
        environment_id: The id, or ``None`` for the default.

    Returns:
        The row, or ``None`` when the user has no such environment.
    """
    return session.scalars(
        select(ChatEnvironmentModel).where(
            ChatEnvironmentModel.id == (environment_id or default_environment_id(username)),
            ChatEnvironmentModel.username == username,
        )
    ).one_or_none()


def new_default(username: str) -> ChatEnvironmentModel:
    """Make the row of a user's default environment: no script, no variables, the default network level.

    Args:
        username: The user.

    Returns:
        A row that is not in the database yet.
    """
    now = datetime.now(UTC)
    return ChatEnvironmentModel(
        id=default_environment_id(username),
        username=username,
        name=DEFAULT_NAME,
        setup_script="",
        allowed_hosts=[],
        network_level=DEFAULT_NETWORK_LEVEL,
        allow_package_managers=True,
        created_at=now,
        updated_at=now,
    )


def _row_of_chat(session: Session, username: str, conversation_id: str) -> ChatEnvironmentModel:
    """Find the environment that a chat uses.

    Args:
        session: An open session.
        username: The chat's owner.
        conversation_id: The chat.

    Returns:
        The chat's environment, or the owner's default when the chat names
        none or one of another user.
    """
    environment_id = session.scalar(
        select(AgentConversationModel.environment_id).where(
            AgentConversationModel.id == conversation_id, AgentConversationModel.username == username
        )
    )
    return (
        owned_environment(session, username, environment_id)
        or owned_environment(session, username, None)
        or new_default(username)
    )


def repository_config_of_chat(engine: Engine, username: str, conversation_id: str) -> RepositoryConfig:
    """Read the switches of a chat as they are now, also for a sandbox that is already open.

    Args:
        engine: The engine that holds the chat.
        username: The chat's owner.
        conversation_id: The chat.

    Returns:
        The switches of the chat's environment.
    """
    with Session(engine) as session:
        return stored_config(_row_of_chat(session, username, conversation_id).repository_config)


def environment_of_chat(engine: Engine, username: str, conversation_id: str) -> ChatEnvironment:
    """Load the environment that a chat's next sandbox starts with.

    An archived environment still serves the chats that use it. A chat whose
    sandbox can get variables is marked for good before it gets them.

    Args:
        engine: The engine that holds the chat.
        username: The chat's owner, who pays for the sandbox.
        conversation_id: The chat.

    Returns:
        The chat's environment, or the owner's default when the chat names
        none or one of another user.
    """
    with Session(engine) as session:
        environment = loaded_environment(_row_of_chat(session, username, conversation_id))
        if environment.variables:
            session.execute(
                update(AgentConversationModel)
                .where(AgentConversationModel.id == conversation_id, AgentConversationModel.had_variables.is_(False))
                .values(had_variables=True)
            )
            session.commit()
        return environment


def had_variables(engine: Any, username: str, conversation_id: str) -> bool:
    """Tell whether a file of the chat's sandbox can hold a saved variable of its owner.

    Args:
        engine: The engine that holds the chat.
        username: The chat's owner.
        conversation_id: The chat.

    Returns:
        True when the chat has variables now, or had them at any time before.
    """
    if environment_of_chat(engine, username, conversation_id).variables:
        return True
    with Session(engine) as session:
        return bool(
            session.scalar(
                select(AgentConversationModel.had_variables).where(AgentConversationModel.id == conversation_id)
            )
        )


def loaded_environment(row: ChatEnvironmentModel) -> ChatEnvironment:
    """Read a stored environment.

    Args:
        row: The stored row.

    Returns:
        The environment with its variables decrypted.
    """
    return ChatEnvironment(
        id=row.id,
        username=row.username,
        name=row.name,
        setup_script=row.setup_script,
        variables=read_variables(open_variables(row.variables)),
        allowed_hosts=tuple(row.allowed_hosts),
        # A level that this version does not know gives no network.
        network_level=next((level for level in NETWORK_LEVELS if level == row.network_level), "none"),
        allow_package_managers=row.allow_package_managers,
        image=row.image,
        dockerfile=row.dockerfile,
        saved_copy=row.saved_copy,
    )
