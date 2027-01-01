"""Report what the single-user Mac app needs on this machine. [INTERNAL]

``GET /local/status``, ``GET /local/skills``, the ``/local/skills/installed`` routes (list, ``GET`` one, one
file, ``POST`` to open one, ``PUT`` the switch, ``DELETE`` one), the ``/local/plugins`` routes (list, logo, ``PUT`` the switch, ``DELETE`` one, the
``directory`` with its logos and ``POST`` to install one, ``POST`` a marketplace), ``GET /local/host-cli/models``,
``GET /local/host-cli/commands``, ``GET /local/host-cli/hooks``, ``GET /local/run-clis``, the
``/local/host-cli/providers`` routes (list, registry search, ``PUT`` and ``DELETE`` one, ``GET`` and ``PUT`` its
settings) and the git-access repository and branch lists exist only in local mode. Hosted
deployments answer 404 and leave them out of the OpenAPI schema, so the public API
contract is the same with or without local mode.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
from collections.abc import AsyncIterator
from functools import partial
from pathlib import Path, PurePath, PurePosixPath
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field

from ...config import settings
from ...connectors.github import REPO_NAME
from ...connectors.github_repo import RepoFetchError
from ...local import (
    cli_settings,
    git_access,
    host_login,
    installed_plugins,
    installed_skills,
    local_mcp,
    login_env,
    plugin_directory,
    plugin_logos,
    run_clis,
    server_icons,
    wsl_engine,
)
from ...local.chat_providers import acp_registry, antigravity_sign_in, kept_clis, registry
from ...local.claude_chrome import extension_installed
from ...local.claude_code import search_path
from ...local.cli_accounts import FIRST, AccountError, engine_folder_env, find, folder_env
from ...local.cli_commands import hook_listing, listing
from ...local.cli_models import clear_model_cache
from ...local.cli_probe import docker_status
from ...local.picked_folders import engine_path
from ...local.t3 import accounts as engine_accounts
from ...local.t3 import cli_lists
from ...local.t3.client import T3EngineError
from ...local.t3.commands import engine_commands, engine_skills
from ...local.t3.engine import get_engine
from ...local.t3.model_lists import engine_lists
from ...local.t3.skill_switch import switched_on
from ...service_gateway.agents.skills import discover_skills
from ...service_gateway.optimization.blackbox.container_sandbox import container_status
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]


# One provider's choice in the Mac app; a blank label means the provider's own name.
class HostCliProviderChoice(BaseModel):
    enabled: bool = True
    label: str | None = None


# The ACP agent that the user runs with their own command. Each argument is one item, and no shell reads them.
class LocalAgentRequest(BaseModel):
    name: str = Field(max_length=160)
    command: str = Field(max_length=4096)
    args: list[Annotated[str, Field(max_length=4096)]] = Field(default_factory=list, max_length=64)


# The settings of one CLI that change; a field that is not sent stays as it is.
class HostCliSettingsChange(BaseModel):
    program: str | None = Field(default=None, max_length=4096)
    # Text, or ``{provider, reference}``. ``save_settings`` checks it: an error of Pydantic would repeat the value.
    env: dict[str, Any] | None = None
    values: dict[str, Any] | None = None


# Keys the sign-in terminal sends, as xterm.js gives them.
class HostLoginInput(BaseModel):
    data: str = Field(max_length=8000)


# The sign-in terminal's size in cells.
class HostLoginSize(BaseModel):
    cols: int = Field(ge=2, le=500)
    rows: int = Field(ge=2, le=300)


# The offers of one plugin in the directory that the user picked.
class PluginInstall(BaseModel):
    offers: list[str] = Field(min_length=1, max_length=20)


# A marketplace to add to one CLI. "codex" and the logo slug "codex-cli" both mean Codex.
class PluginMarketplace(BaseModel):
    source: str = Field(min_length=1, max_length=500)
    slug: Literal["claude-code", "codex", "codex-cli"]


# A change of a model list reads the engine's list first, so a second change must not read it before the first is saved.
_settings_lock = asyncio.Lock()


def require_local_mode() -> None:
    """Hide a local-only route outside local mode.

    Raises:
        DomainError: 404 ``local.not_available`` when local mode is off.
    """
    if not settings.local_mode:
        raise DomainError("local.not_available", status=404)


async def _answer_without_files() -> AsyncIterator[None]:
    """Answer 503 when the files of the CLIs cannot be read, as with an engine in WSL that does not answer.

    The page then says so. It never gets the files of Windows, or an empty list, in the place of the real ones.

    Yields:
        Nothing.

    Raises:
        HTTPException: 503.
    """
    try:
        yield
    except OSError as error:
        raise HTTPException(status_code=503) from error


_CLI_FILES = [Depends(require_local_mode), Depends(_answer_without_files)]


async def _logo_response(plugin_id: str, *, in_directory: bool, dark: bool) -> Response:
    """Build the answer with a plugin's logo. A plugin's image is not trusted, and an SVG can hold a script.

    Args:
        plugin_id: The plugin's id.
        in_directory: The plugin is in the directory.
        dark: Prefer the logo for a dark screen.

    Returns:
        The image, which a browser may only draw.

    Raises:
        HTTPException: 404 when there is no image.
    """
    find = partial(
        plugin_logos.plugin_logo, state_dir=Path(settings.local_state_dir), in_directory=in_directory, dark=dark
    )
    logo = await asyncio.wrap_future(server_icons.start_search(find, plugin_id))
    if logo is None:
        raise HTTPException(status_code=404)
    content, media_type = logo
    return Response(
        content,
        media_type=media_type,
        headers={
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox",
        },
    )


def _found_program(provider_id: str) -> str | None:
    """Return the program that Skynet runs when the user sets none; no process starts.

    Args:
        provider_id: The provider.

    Returns:
        The path, or ``None`` when none is on the search path or installed. Also ``None`` for an engine in WSL,
        whose programs this computer does not see.
    """
    if wsl_engine.is_on():
        return None
    provider = registry.PROVIDERS.get(provider_id)
    if isinstance(provider, acp_registry.RegistryProviderFactory):
        command = provider.installed_command()
        return str(command) if command else None
    binaries = [binary for binary, owner in cli_settings.PROGRAM_IDS.items() if owner == provider_id]
    return shutil.which(binaries[0], path=search_path()) if binaries else None


def _own_folder(provider_id: str) -> str | None:
    """Return the config folder that a CLI uses when the user sets none.

    Args:
        provider_id: ``claude-code`` or ``codex-cli``.

    Returns:
        The path, or ``None`` for an engine in WSL, whose folders this computer does not see.
    """
    if wsl_engine.is_on():
        return None
    folder = installed_plugins.claude_folder if provider_id == "claude-code" else installed_plugins.codex_folder
    # The plain environment: the folder that the user saved in Skynet is not the CLI's own.
    return str(folder(Path.home(), os.environ))


def _settings_refused(error: cli_settings.CliSettingsError) -> HTTPException:
    """Build the answer for a change of a CLI's settings that Skynet refuses.

    Args:
        error: The reason.

    Returns:
        409 when the settings file does not read, else 422, with ``{code, name}``.
    """
    status = 409 if error.code == "file" else 422
    return HTTPException(status_code=status, detail={"code": error.code, "name": error.name})


def _cli_settings_view(provider_id: str) -> dict[str, Any]:
    """Return one CLI's settings for the screen. A secret only tells that it is stored.

    Args:
        provider_id: The provider.

    Returns:
        ``{provider_id, program, found_program, env: [{name, value}], fields: [{key, kind, group, value,
        stored, options, min, max, available, default}]}``. The value of a variable is its text, or
        ``{provider, reference}`` for a place in a password manager, which is no secret.
    """
    saved = cli_settings.settings_for(provider_id)
    fields = []
    for spec in cli_settings.fields_for(provider_id):
        key, secret, chrome = spec["key"], spec["kind"] == "secret", spec["key"] == "chrome"
        default = _own_folder(provider_id) if key == "configFolder" else spec.get("default")
        fields.append(
            {
                "key": key,
                "kind": spec["kind"],
                "group": spec.get("group", "settings"),
                "value": None if secret else saved.values.get(key),
                "stored": cli_settings.has_secret(provider_id, key) if secret else key in saved.values,
                "options": list(spec["options"]) if spec.get("options") else None,
                "min": spec.get("min"),
                "max": spec.get("max"),
                "available": extension_installed() if chrome else True,
                "default": True if chrome else default,
            }
        )
    return {
        "provider_id": provider_id,
        "program": saved.program,
        "found_program": _found_program(provider_id),
        "env": [{"name": name, "value": value} for name, value in {**saved.env, **saved.references}.items()],
        "fields": fields,
    }


async def _shown_cli_settings(provider_id: str) -> dict[str, Any]:
    """Return one CLI's settings, with the model lists that the chat engine keeps.

    Args:
        provider_id: The provider.

    Returns:
        The shape of ``_cli_settings_view``. Its model lists come from the file while the engine cannot give them.
    """
    lists = await engine_lists(provider_id, get_engine().client) or {}
    view = await asyncio.to_thread(_cli_settings_view, provider_id)
    for field in view["fields"]:
        if field["key"] in lists:
            field["value"], field["stored"] = lists[field["key"]] or None, bool(lists[field["key"]])
    return view


def _is_paired(request: Request) -> bool:
    """Tell whether the request comes from a browser that used a pairing link.

    Args:
        request: The request.

    Returns:
        ``False`` for the owner's own window.
    """
    return getattr(request.state, "paired_scopes", None) is not None


def _without_env_values(view: dict[str, Any]) -> dict[str, Any]:
    """Take the values of the variables out of one CLI's settings, for a paired browser.

    T3 keeps back only the variables that the user marks as sensitive (``serverSettings.ts``). Skynet has no such
    mark, so it keeps back each value.

    Args:
        view: The shape of ``_cli_settings_view``.

    Returns:
        The same settings, with ``None`` for each value. A place in a password manager is no secret and stays.
    """
    env = [row if isinstance(row["value"], dict) else {**row, "value": None} for row in view["env"]]
    return {**view, "env": env}


def create_local_runtime_router() -> APIRouter:
    """Build the local-mode status router.

    Returns:
        A FastAPI ``APIRouter`` exposing ``GET /local/status``, ``GET /local/skills``,
        ``GET /local/host-cli/models``, ``GET /local/host-cli/commands``,
        ``GET /local/host-cli/hooks``, the ``/local/host-cli/providers`` routes,
        ``GET /local/git-access/repos`` and
        ``GET /local/git-access/branches``.
    """
    router = APIRouter()

    @router.get("/local/status", include_in_schema=False, dependencies=[Depends(require_local_mode)])
    def local_status(user: AuthenticatedUserDep) -> dict[str, Any]:
        """Report the sandbox runtime and the sandbox image.

        Args:
            user: The signed-in local user.

        Returns:
            ``{local_mode, version, sandbox_provider, docker | container:
            {available, error}, sandbox_image}``.
            The runtime key is ``container`` for the Apple container provider
            and ``docker`` otherwise.
        """
        provider = settings.local_sandbox_provider
        if provider == "apple_container":
            runtime_key, (available, error) = "container", container_status(settings)
        else:
            runtime_key, (available, error) = "docker", docker_status(settings)
        return {
            "local_mode": True,
            "version": settings.code_version,
            "sandbox_provider": provider,
            runtime_key: {"available": available, "error": error},
            "sandbox_image": settings.local_sandbox_image or None,
        }

    async def chat_folder(folder: str | None) -> PurePath | None:
        """Check the folder of a chat for the engine, where the engine runs.

        Args:
            folder: The folder from the page, or ``None``.

        Returns:
            The folder that the engine may open, or ``None`` without one.

        Raises:
            DomainError: 403 ``local.folder_not_picked`` when the user did not pick the folder in the app.
        """
        if not folder:
            return None
        allowed = await asyncio.to_thread(engine_path, folder, settings.local_state_dir)
        if allowed is None:
            raise DomainError("local.folder_not_picked", status=403)
        # Windows would turn a Linux path around.
        return PurePosixPath(allowed) if wsl_engine.is_on() else Path(allowed)

    @router.get("/local/skills", include_in_schema=False, dependencies=[Depends(require_local_mode)])
    async def local_skills(
        user: AuthenticatedUserDep,
        folder: str | None = None,
        claude_account: str = FIRST,
        provider: str | None = None,
        account: str = FIRST,
    ) -> dict[str, Any]:
        """List the installed skills for the composer's @ menu.

        Args:
            user: The signed-in local user.
            folder: The chat's folder, whose project skills join the list.
            claude_account: The Claude Code account whose folders count while the engine cannot tell the skills.
            provider: The CLI of the chat's model. The chat engine tells its skills.
            account: The chat's account of that CLI.

        Returns:
            ``{skills: [{name, description}, ...]}``. While the engine cannot tell them, and for a chat without a
            CLI, they come from the folders that Claude Code reads. Empty when the account cannot be used, as the
            turn then loads none.

        Raises:
            DomainError: 403 ``local.folder_not_picked`` when the user did not pick the folder in the app.
        """
        where = await chat_folder(folder)
        try:
            if claude_account != FIRST:
                # The id comes from the request, so only a listed account becomes a folder.
                await asyncio.to_thread(find, "claude-code", claude_account)
            env = folder_env("claude-code", claude_account)
            if provider and account != FIRST:
                await asyncio.to_thread(find, provider, account)
        except AccountError:
            return {"skills": []}
        if provider and (told := await engine_skills(provider, account, str(where) if where else None)) is not None:
            return {"skills": told}
        if wsl_engine.is_on():
            # The folders of Windows have the skills of other CLIs.
            return {"skills": []}
        skills = await asyncio.to_thread(discover_skills, folder or None, environ={**os.environ, **env})
        shown = await switched_on(skills)
        return {"skills": [{"name": skill.name, "description": skill.description} for skill in shown]}

    async def installed_skill(skill_id: str, *, read_only: bool = False) -> installed_skills.InstalledSkill:
        """Find one installed skill by its id.

        Args:
            skill_id: The id from the list. It never becomes a path.
            read_only: Take the kept entry, which is enough to read its files. A change needs a new look.

        Returns:
            The skill.

        Raises:
            HTTPException: 404 when the skill is gone.
        """
        find = installed_skills.kept_skill if read_only else installed_skills.find_skill
        entry = await asyncio.to_thread(find, skill_id)
        if entry is None:
            raise HTTPException(status_code=404)
        return entry

    @router.get("/local/skills/installed", include_in_schema=False, dependencies=_CLI_FILES)
    async def list_installed_skills(user: AuthenticatedUserDep) -> dict[str, Any]:
        """List the skills of every CLI on this Mac for the settings page.

        Args:
            user: The signed-in local user.

        Returns:
            ``{skills: [{id, name, description, path, sources: [{slug, name}], enabled, editable, deletable}]}``.
        """
        entries = await asyncio.to_thread(installed_skills.installed_skills)
        return {"skills": [installed_skills.summary(entry) for entry in entries]}

    @router.get("/local/skills/installed/{skill_id}", include_in_schema=False, dependencies=_CLI_FILES)
    async def installed_skill_files(user: AuthenticatedUserDep, skill_id: str) -> dict[str, Any]:
        """List the files of one installed skill.

        Args:
            user: The signed-in local user.
            skill_id: The skill's id from the list.

        Returns:
            ``{files}``: paths inside the skill's folder, the skill's own file first.
        """
        entry = await installed_skill(skill_id, read_only=True)
        return {"files": await asyncio.to_thread(installed_skills.skill_files, entry)}

    @router.get("/local/skills/installed/{skill_id}/file", include_in_schema=False, dependencies=_CLI_FILES)
    async def installed_skill_file(
        user: AuthenticatedUserDep, skill_id: str, path: str, raw: bool = False
    ) -> dict[str, Any]:
        """Read one file of an installed skill.

        Args:
            user: The signed-in local user.
            skill_id: The skill's id from the list.
            path: One of the skill's listed files.
            raw: Give the skill's own file with its frontmatter.

        Returns:
            ``{text}``; ``None`` when the file is not text or is too large to show.
        """
        entry = await installed_skill(skill_id, read_only=True)
        return {"text": await asyncio.to_thread(installed_skills.read_skill_file, entry, path, raw=raw)}

    @router.post("/local/skills/installed/{skill_id}/open", include_in_schema=False, dependencies=_CLI_FILES)
    async def open_installed_skill(user: AuthenticatedUserDep, skill_id: str, reveal: bool = False) -> dict[str, bool]:
        """Open an installed skill in the user's editor, or show it in its folder.

        Args:
            user: The signed-in local user.
            skill_id: The skill's id from the list.
            reveal: Show it in its folder instead.

        Returns:
            ``{opened}``.
        """
        return {"opened": await installed_skills.open_skill(await installed_skill(skill_id), reveal=reveal)}

    @router.put(
        "/local/skills/installed/{skill_id}/enabled",
        include_in_schema=False,
        dependencies=_CLI_FILES,
    )
    async def set_installed_skill_enabled(user: AuthenticatedUserDep, skill_id: str, value: bool) -> dict[str, bool]:
        """Turn an installed skill on or off in every CLI that has it.

        Args:
            user: The signed-in local user.
            skill_id: The skill's id from the list.
            value: True to turn it on.

        Returns:
            ``{enabled}``.

        Raises:
            HTTPException: 409 when a file of the skill cannot change.
        """
        entry = await installed_skill(skill_id)
        try:
            await asyncio.to_thread(installed_skills.set_enabled, entry, value)
        except OSError as error:
            raise HTTPException(status_code=409) from error
        return {"enabled": value}

    @router.delete("/local/skills/installed/{skill_id}", include_in_schema=False, dependencies=_CLI_FILES)
    async def delete_installed_skill(user: AuthenticatedUserDep, skill_id: str) -> dict[str, bool]:
        """Move an installed skill to the trash, from every CLI that has it.

        Args:
            user: The signed-in local user.
            skill_id: The skill's id from the list.

        Returns:
            ``{deleted}``.

        Raises:
            HTTPException: 409 when a plugin owns the skill or a file cannot move.
        """
        entry = await installed_skill(skill_id)
        try:
            await asyncio.to_thread(installed_skills.delete_skill, entry)
        except OSError as error:
            raise HTTPException(status_code=409) from error
        return {"deleted": True}

    @router.get("/local/plugins", include_in_schema=False, dependencies=_CLI_FILES)
    async def list_plugins(user: AuthenticatedUserDep) -> dict[str, Any]:
        """List the plugins of every CLI, each with its copies, skills and MCP servers.

        Args:
            user: The signed-in local user.

        Returns:
            ``{plugins}``. No MCP secret is in it.
        """
        plugins = await asyncio.to_thread(installed_plugins.installed_plugins)
        return {"plugins": [installed_plugins.summary(plugin) for plugin in plugins]}

    # The directory's routes come first: a plugin can have the name "directory".
    @router.get("/local/plugins/directory", include_in_schema=False, dependencies=_CLI_FILES)
    async def list_plugin_directory(user: AuthenticatedUserDep) -> dict[str, Any]:
        """List the plugins that the user can install from the marketplaces of the CLIs.

        Args:
            user: The signed-in local user.

        Returns:
            ``{plugins}``.
        """
        return {"plugins": plugin_directory.summaries(await asyncio.to_thread(plugin_directory.directory))}

    @router.get(
        "/local/plugins/directory/{plugin_id}/logo",
        include_in_schema=False,
        dependencies=_CLI_FILES,
    )
    async def plugin_directory_logo(user: AuthenticatedUserDep, plugin_id: str, dark: bool = False) -> Response:
        """Return the logo of a plugin in the directory.

        Args:
            user: The signed-in local user.
            plugin_id: The plugin's id in the directory.
            dark: Prefer the logo for a dark screen.

        Returns:
            The image.
        """
        return await _logo_response(plugin_id, in_directory=True, dark=dark)

    @router.post(
        "/local/plugins/directory/{plugin_id}/install",
        include_in_schema=False,
        dependencies=_CLI_FILES,
    )
    async def install_plugin(user: AuthenticatedUserDep, plugin_id: str, body: PluginInstall) -> dict[str, Any]:
        """Install a plugin of the directory with the CLI's own command.

        Args:
            user: The signed-in local user.
            plugin_id: The plugin's id in the directory.
            body: The offers to install.

        Returns:
            The installed plugin.

        Raises:
            HTTPException: 404 when the directory does not have it, 409 when an offer did not install.
        """
        try:
            plugin = await asyncio.to_thread(plugin_directory.install, plugin_id, body.offers)
        except LookupError as error:
            raise HTTPException(status_code=404) from error
        except OSError as error:
            raise HTTPException(status_code=409) from error
        return installed_plugins.summary(plugin)

    @router.post("/local/plugins/marketplaces", include_in_schema=False, dependencies=_CLI_FILES)
    async def add_plugin_marketplace(user: AuthenticatedUserDep, body: PluginMarketplace) -> dict[str, Any]:
        """Add a marketplace to Claude Code or Codex.

        Args:
            user: The signed-in local user.
            body: The marketplace's address and the CLI.

        Returns:
            ``{plugins}``: the new directory.

        Raises:
            HTTPException: 409 when Skynet refuses the address or the CLI did not add it.
        """
        try:
            await asyncio.to_thread(plugin_directory.add_marketplace, body.source, body.slug)
        except OSError as error:
            raise HTTPException(status_code=409) from error
        return {"plugins": plugin_directory.summaries(await asyncio.to_thread(plugin_directory.directory))}

    @router.get("/local/plugins/{plugin_id}/logo", include_in_schema=False, dependencies=_CLI_FILES)
    async def plugin_logo(user: AuthenticatedUserDep, plugin_id: str, dark: bool = False) -> Response:
        """Return the logo of an installed plugin.

        Args:
            user: The signed-in local user.
            plugin_id: The plugin's id from the list.
            dark: Prefer the logo for a dark screen.

        Returns:
            The image.
        """
        return await _logo_response(plugin_id, in_directory=False, dark=dark)

    @router.put("/local/plugins/{plugin_id}/enabled", include_in_schema=False, dependencies=_CLI_FILES)
    async def set_plugin_enabled(
        user: AuthenticatedUserDep, plugin_id: str, value: bool, copy: str | None = None
    ) -> dict[str, Any]:
        """Turn a plugin on or off, in one CLI or in every CLI that has it.

        Args:
            user: The signed-in local user.
            plugin_id: The plugin's id from the list.
            value: True to turn it on.
            copy: The id of the one copy to change.

        Returns:
            The plugin after the change.

        Raises:
            HTTPException: 404 when there is no such plugin or copy, 409 when a copy did not change.
        """
        try:
            plugin = await asyncio.to_thread(installed_plugins.set_enabled, plugin_id, value, copy_id=copy)
        except LookupError as error:
            raise HTTPException(status_code=404) from error
        except OSError as error:
            raise HTTPException(status_code=409) from error
        if plugin is None:
            raise HTTPException(status_code=404)
        return installed_plugins.summary(plugin)

    @router.delete("/local/plugins/{plugin_id}", include_in_schema=False, dependencies=_CLI_FILES)
    async def uninstall_plugin(user: AuthenticatedUserDep, plugin_id: str, copy: str | None = None) -> dict[str, Any]:
        """Uninstall a plugin from one CLI or from every CLI that has it.

        Args:
            user: The signed-in local user.
            plugin_id: The plugin's id from the list.
            copy: The id of the one copy to remove.

        Returns:
            ``{plugin}``: the plugin with the copies that are left, or ``None``.

        Raises:
            HTTPException: 404 when there is no such plugin or copy, 409 when a copy is still there.
        """
        try:
            plugin = await asyncio.to_thread(installed_plugins.uninstall, plugin_id, copy_id=copy)
            if plugin is None:
                await asyncio.to_thread(local_mcp.get_manager().forget_plugin, plugin_id)
        except LookupError as error:
            raise HTTPException(status_code=404) from error
        except OSError as error:
            raise HTTPException(status_code=409) from error
        return {"plugin": installed_plugins.summary(plugin) if plugin else None}

    @router.get("/local/host-cli/models", include_in_schema=False, dependencies=[Depends(require_local_mode)])
    async def host_cli_models(
        user: AuthenticatedUserDep,
        codex_account: str | None = None,
        claude_account: str | None = None,
        provider: str | None = None,
        pi_account: str | None = None,
        opencode_account: str | None = None,
        fx_account: str | None = None,
        antigravity_account: str | None = None,
        droid_account: str | None = None,
        folder: str | None = None,
    ) -> dict[str, Any]:
        """List the models of every host CLI chat provider installed on this computer.

        Args:
            user: The signed-in local user.
            codex_account: The Codex account of the open chat, or ``None`` for the default.
            claude_account: The Claude Code account of the open chat, or ``None`` for the default.
            provider: The one provider that a user action needs, or ``None`` to list all. Only
                ``antigravity`` here starts that CLI; the list of all has what it answered last.
            pi_account: The Pi account of the open chat, or ``None`` for the default.
            opencode_account: The OpenCode account of the open chat, or ``None`` for the default.
            fx_account: The fx account of the open chat, or ``None`` for the default.
            antigravity_account: The Antigravity account of the open chat, or ``None`` for the default.
            droid_account: The Droid account of the open chat, or ``None`` for the default.
            folder: The open chat's folder, whose own OpenCode config can add models.

        Returns:
            ``{models: [{value, label, provider, provider_label, reasoning_efforts, capabilities, modes}, ...]}``,
            grouped by provider; a CLI that is not installed or fails adds no rows. ``capabilities``
            is the sorted list of the provider's optional features (``steer``, ``user_input`` and so on).
            ``modes`` is the list of chat modes that the model takes.
            ``signed_out`` is ``[{provider, provider_label}, ...]``, the CLIs that nobody is signed in to.
            ``failed`` says that Antigravity, when asked for, did not list its models; the rows are then
            what it answered before. It also says that the engine in WSL, which lists the CLIs there, did not answer.

        Raises:
            DomainError: 403 ``local.folder_not_picked`` when the user did not pick the folder in the app.
        """
        # The config of a folder can name code that the CLI runs.
        where = await chat_folder(folder)
        if wsl_engine.is_on():
            try:
                models, signed_out = await cli_lists.wsl_models(provider)
            except T3EngineError:
                return {"models": [], "signed_out": [], "failed": True}
            return {"models": models, "signed_out": signed_out, "failed": False}
        models, signed_out = await registry.host_cli_listing(
            codex_account,
            claude_account,
            provider,
            user_asked=provider is not None,
            accounts={
                "pi": pi_account,
                "opencode": opencode_account,
                "fx": fx_account,
                "antigravity": antigravity_account,
                "acp:factory-droid": droid_account,
            },
            project=Path(where) if where else None,
        )
        failed = provider == "antigravity" and await registry.antigravity_failed(antigravity_account)
        return {"models": models, "signed_out": signed_out, "failed": failed}

    @router.get("/local/host-cli/commands", include_in_schema=False, dependencies=[Depends(require_local_mode)])
    async def host_cli_commands(
        user: AuthenticatedUserDep, provider: str, folder: str | None = None, account: str = FIRST
    ) -> dict[str, Any]:
        """List the ``/`` commands of the chat's CLI for the composer's menu.

        Args:
            user: The signed-in local user.
            provider: The provider of the chat's model.
            folder: The chat's folder, whose project commands join the list.
            account: The chat's account of that CLI.

        Returns:
            ``{label, commands: [{name, description, hint, aliases}, ...], more}``, where ``label`` is the CLI's
            name. ``more`` says that the CLI still loads some of its commands, so the client asks again soon.
            No commands for an unknown provider, for an account that cannot be used, and while nothing is known. The
            texts come from the CLI and from files of the folder, so a client shows them as text only. No CLI starts
            in the folder for this list.

        Raises:
            DomainError: 403 ``local.folder_not_picked`` when the user did not pick the folder in the app.
        """
        where = await chat_folder(folder)
        factory = registry.PROVIDERS.get(provider)
        if factory is None:
            return {"label": provider, "commands": [], "more": False}
        # A list must not start a CLI that the user turned off.
        if not await asyncio.to_thread(registry.turned_on, factory):
            return {"label": factory.label, "commands": [], "more": False}
        try:
            if account != FIRST:
                # The id comes from the request, so only a listed account becomes a folder.
                await asyncio.to_thread(find, provider, account)
            env = folder_env(provider, account)
        except AccountError:
            return {"label": factory.label, "commands": [], "more": False}
        # The engine runs the chat, so its list counts. Without the engine the CLI gives the list.
        told = await engine_commands(provider, account, where)
        if told is None:
            # The CLI of Windows is not the one of the chat.
            told = ([], False) if wsl_engine.is_on() else await listing(factory, Path(where) if where else None, env)
        commands, more = told
        return {"label": factory.label, "commands": commands, "more": more}

    @router.get("/local/host-cli/hooks", include_in_schema=False, dependencies=[Depends(require_local_mode)])
    async def host_cli_hooks(
        user: AuthenticatedUserDep, provider: str, folder: str, account: str = FIRST
    ) -> dict[str, Any]:
        """List the hooks of the chat's CLI for its folder, and start none of them.

        Args:
            user: The signed-in local user.
            provider: The provider of the chat's model.
            folder: The chat's folder.
            account: The chat's account of that CLI.

        Returns:
            ``{hooks: [{event, matcher, runs, source, enabled}, ...], failed}``. ``failed`` says that the CLI
            did not list its hooks. The texts come from files of the folder, so a client shows them as text only.

        Raises:
            DomainError: 403 ``local.folder_not_picked`` when the user did not pick the folder in the app.
        """
        where = await chat_folder(folder)
        if where is None:
            raise DomainError("local.folder_not_picked", status=403)
        factory = registry.PROVIDERS.get(provider)
        hooks = None
        # A list must not start a CLI that the user turned off.
        if factory is not None and await asyncio.to_thread(registry.turned_on, factory):
            # An account that cannot be used has no list.
            with contextlib.suppress(AccountError):
                if account != FIRST:
                    await asyncio.to_thread(find, provider, account)
                env = await asyncio.to_thread(engine_folder_env, provider, account)
                hooks = await hook_listing(factory, where, env)
        return {"hooks": hooks or [], "failed": hooks is None}

    @router.get("/local/run-clis", include_in_schema=False, dependencies=[Depends(require_local_mode)])
    async def run_clis_list(user: AuthenticatedUserDep, provider: str | None = None) -> dict[str, Any]:
        """List the CLIs that an optimization run can use on this computer.

        Args:
            user: The signed-in local user.
            provider: The one CLI that a user action needs, or ``None`` to list all.

        Returns:
            ``{clis: [{id, label, available, signed_in, models: [{id, label}], efforts, setup}, ...]}``.
            ``setup`` says which parts of the user's own setup one run can turn off in the CLI.
        """
        return {"clis": await run_clis.run_cli_list(provider)}

    @router.delete(
        "/local/host-cli/antigravity/listing",
        status_code=204,
        include_in_schema=False,
        dependencies=[Depends(require_local_mode)],
    )
    async def cancel_antigravity_listing(user: AuthenticatedUserDep) -> None:
        """Stop the sign-in that the user's pick of Antigravity started, with its CLI.

        Args:
            user: The signed-in local user.
        """
        await antigravity_sign_in.cancel_all()

    @router.get("/local/host-cli/providers", include_in_schema=False, dependencies=[Depends(require_local_mode)])
    async def host_cli_providers(user: AuthenticatedUserDep) -> dict[str, Any]:
        """List the providers for Add provider and the setup tour, with install status only.

        Args:
            user: The signed-in local user.

        Returns:
            ``{providers: [{id, name, label, kind, binary, installed, enabled, added, login_command,
            install_url, description}, ...]}``.

        Raises:
            HTTPException: 503 while the engine in WSL cannot tell which CLIs are there.
        """
        # The user can have installed a CLI, in a new folder on PATH, since the app started.
        await asyncio.to_thread(login_env.refresh)
        try:
            return {"providers": await cli_lists.provider_list()}
        except T3EngineError as error:
            raise HTTPException(status_code=503) from error

    @router.get(
        "/local/host-cli/providers/registry", include_in_schema=False, dependencies=[Depends(require_local_mode)]
    )
    async def host_cli_registry(user: AuthenticatedUserDep, query: str = Query("", max_length=200)) -> dict[str, Any]:
        """Search the ACP registry agents that run on this computer; nothing is installed.

        Args:
            user: The signed-in local user.
            query: The search text.

        Returns:
            ``{agents: [{id, name, description, install_url, installed, added}, ...]}``.
        """
        return {"agents": await registry.registry_agents(query)}

    @router.post(
        "/local/host-cli/providers/local-agents", include_in_schema=False, dependencies=[Depends(require_local_mode)]
    )
    async def add_host_cli_local_agent(agent: LocalAgentRequest, user: AuthenticatedUserDep) -> dict[str, Any]:
        """Add an ACP agent that the user runs with their own command. Nothing starts here.

        Args:
            agent: Its name, its program and the program's arguments.
            user: The signed-in local user.

        Returns:
            ``{id, providers: [...]}``, the new provider and the list after the change.

        Raises:
            HTTPException: 404 when the desktop app gave no state folder; 422 with ``{code}``, which is
                ``local_command`` when the program cannot run and ``local_agent`` for another bad value.
        """
        try:
            provider_id = await registry.add_local_agent(agent.name, agent.command, agent.args)
        except KeyError as error:
            raise HTTPException(status_code=404, detail="Unknown provider.") from error
        except acp_registry.RegistryError as error:
            raise HTTPException(status_code=422, detail={"code": error.reason}) from error
        return {"id": provider_id, "providers": await cli_lists.provider_list(after_change=True)}

    @router.put(
        "/local/host-cli/providers/{provider_id}", include_in_schema=False, dependencies=[Depends(require_local_mode)]
    )
    async def save_host_cli_provider(
        provider_id: str, choice: HostCliProviderChoice, user: AuthenticatedUserDep
    ) -> dict[str, Any]:
        """Add a provider, or change whether the composer shows it and its label.

        Args:
            provider_id: The provider, such as ``codex-cli`` or ``acp:goose``.
            choice: Whether it shows, and the user's name for it.
            user: The signed-in local user.

        Returns:
            ``{providers: [...]}``, the list after the change.

        Raises:
            HTTPException: 404 for an unknown provider, or when the desktop app gave no state folder;
                422 for a label that is too long.
        """
        try:
            await registry.save_provider(provider_id, enabled=choice.enabled, label=choice.label)
        except KeyError as error:
            raise HTTPException(status_code=404, detail="Unknown provider.") from error
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        return {"providers": await cli_lists.provider_list(after_change=True)}

    @router.delete(
        "/local/host-cli/providers/{provider_id}", include_in_schema=False, dependencies=[Depends(require_local_mode)]
    )
    async def remove_host_cli_provider(provider_id: str, user: AuthenticatedUserDep) -> dict[str, Any]:
        """Remove an added provider, or put a built-in CLI back to its default.

        Args:
            provider_id: The provider.
            user: The signed-in local user.

        Returns:
            ``{providers: [...], files_left}``, the list after the change, and whether files of the
            agent's program stayed on the disk.

        Raises:
            HTTPException: 404 for an unknown provider, or when the desktop app gave no state folder;
                409 with ``{code, name}`` when the settings file does not read.
        """
        try:
            # First, because it can refuse, and then the provider must stay.
            await asyncio.to_thread(cli_settings.forget, provider_id)
            await registry.remove_provider(provider_id)
        except KeyError as error:
            raise HTTPException(status_code=404, detail="Unknown provider.") from error
        except cli_settings.CliSettingsError as error:
            raise _settings_refused(error) from error
        await kept_clis.retire_provider(provider_id)
        files_left = not await registry.uninstall_program(provider_id)
        clear_model_cache()
        return {"providers": await cli_lists.provider_list(after_change=True), "files_left": files_left}

    @router.get(
        "/local/host-cli/providers/{provider_id}/settings",
        include_in_schema=False,
        dependencies=[Depends(require_local_mode)],
    )
    async def host_cli_settings(provider_id: str, request: Request, user: AuthenticatedUserDep) -> dict[str, Any]:
        """Return one CLI's program, environment variables and vendor fields.

        Args:
            provider_id: The provider, such as ``codex-cli`` or ``acp:goose``.
            request: The request. A paired browser gets no value of a variable.
            user: The signed-in local user.

        Returns:
            The settings, in the shape of ``_cli_settings_view``.

        Raises:
            HTTPException: 404 for an unknown provider, or when the desktop app gave no state folder.
        """
        try:
            await registry.check_provider(provider_id)
        except KeyError as error:
            raise HTTPException(status_code=404, detail="Unknown provider.") from error
        view = await _shown_cli_settings(provider_id)
        return _without_env_values(view) if _is_paired(request) else view

    @router.put(
        "/local/host-cli/providers/{provider_id}/settings",
        include_in_schema=False,
        dependencies=[Depends(require_local_mode)],
    )
    async def save_host_cli_settings(
        provider_id: str, change: HostCliSettingsChange, request: Request, user: AuthenticatedUserDep
    ) -> dict[str, Any]:
        """Save the settings that changed; the CLI's next message uses them.

        Args:
            provider_id: The provider, such as ``codex-cli`` or ``acp:goose``.
            change: The program, the changed variables, or the changed fields, as ``save_settings`` takes them.
            request: The request. A paired browser gets no value of a variable.
            user: The signed-in local user.

        Returns:
            The settings after the change, in the shape of ``_cli_settings_view``.

        Raises:
            HTTPException: 404 for an unknown provider, or when the desktop app gave no state folder;
                422 with ``{code, name}`` for a setting that Skynet refuses, and 409 with it when
                the settings file does not read.
        """
        saved = change.model_dump(exclude_unset=True)
        try:
            await registry.check_provider(provider_id)
            async with _settings_lock:
                # The engine can have rows that the file does not have, and a change of one row keeps them.
                changed = cli_settings.MODEL_LISTS & (saved.get("values") or {}).keys()
                lists = await engine_lists(provider_id, get_engine().client) if changed else None
                await asyncio.to_thread(cli_settings.save_settings, provider_id, saved, lists)
        except KeyError as error:
            raise HTTPException(status_code=404, detail="Unknown provider.") from error
        except cli_settings.CliSettingsError as error:
            raise _settings_refused(error) from error
        # The picker alone reads these fields, so a favorite must not end the CLI of an open chat.
        if set(saved) != {"values"} or not set(saved["values"] or {}) <= cli_settings.MODEL_LISTS:
            await kept_clis.retire_provider(provider_id)
            clear_model_cache()
        view = await _shown_cli_settings(provider_id)
        if not _is_paired(request):
            return view
        # The owner's window gives the change to the engine with a call that a paired browser may not make. The
        # settings are saved here, so an engine that does not answer gets them with its next sync.
        with contextlib.suppress(AccountError, T3EngineError):
            await engine_accounts.sync(get_engine().client())
        return _without_env_values(view)

    @router.post(
        "/local/host-cli/providers/{provider_id}/login",
        include_in_schema=False,
        dependencies=[Depends(require_local_mode)],
    )
    async def start_host_login(provider_id: str, user: AuthenticatedUserDep) -> dict[str, Any]:
        """Start the provider's own sign-in command in a terminal on this computer.

        Args:
            provider_id: The provider, such as ``opencode`` or ``acp:kimi-code``, or ``<provider id>@<account id>``.
            user: The signed-in local user.

        Returns:
            The sign-in state: ``{provider, status, method, url, user_code, opens_page, exit_code, error}``.

        Raises:
            HTTPException: 404 for a provider with no sign-in here.
        """
        try:
            return await host_login.start(provider_id)
        except host_login.LoginError as error:
            raise HTTPException(status_code=404, detail=error.reason) from error

    @router.get(
        "/local/host-cli/providers/{provider_id}/login/status",
        include_in_schema=False,
        dependencies=[Depends(require_local_mode)],
    )
    async def read_host_login_status(provider_id: str, user: AuthenticatedUserDep) -> dict[str, Any]:
        """Tell whether the provider is signed in on this computer; nothing signs in.

        Args:
            provider_id: The provider.
            user: The signed-in local user.

        Returns:
            ``{signed_in, ready, sign_out}``. ``signed_in`` is ``None`` when Skynet cannot tell; ``ready`` then says
            whether the CLI has models.
        """
        try:
            return await run_clis.sign_in_state(provider_id)
        except (AccountError, T3EngineError):
            return {"signed_in": None, "ready": False, "sign_out": False}

    @router.post(
        "/local/host-cli/providers/{provider_id}/install",
        include_in_schema=False,
        dependencies=[Depends(require_local_mode)],
    )
    async def start_host_install(provider_id: str, user: AuthenticatedUserDep) -> dict[str, Any]:
        """Start the provider's install in the sign-in terminal on this computer.

        The install shares the sign-in's terminal, so the ``login`` state, input, output and
        cancel routes serve it too.

        Args:
            provider_id: The provider, such as ``opencode`` or ``acp:kimi-code``.
            user: The signed-in local user.

        Returns:
            The install state, with ``kind`` ``install``.

        Raises:
            HTTPException: 404 for a provider with no install here.
        """
        try:
            return await host_login.start(provider_id, "install")
        except host_login.LoginError as error:
            raise HTTPException(status_code=404, detail=error.reason) from error

    @router.get(
        "/local/host-cli/providers/{provider_id}/login",
        include_in_schema=False,
        dependencies=[Depends(require_local_mode)],
    )
    async def host_login_state(provider_id: str, user: AuthenticatedUserDep) -> dict[str, Any]:
        """Return the provider's sign-in terminal.

        Args:
            provider_id: The provider.
            user: The signed-in local user.

        Returns:
            The sign-in state.

        Raises:
            HTTPException: 404 when no sign-in started.
        """
        found = host_login.state(provider_id)
        if found is None:
            raise HTTPException(status_code=404, detail="No sign-in.")
        return found

    @router.post(
        "/local/host-cli/providers/{provider_id}/login/input",
        include_in_schema=False,
        dependencies=[Depends(require_local_mode)],
    )
    async def host_login_input(provider_id: str, body: HostLoginInput, user: AuthenticatedUserDep) -> dict[str, Any]:
        """Send keys to the provider's sign-in terminal.

        Args:
            provider_id: The provider.
            body: The keys.
            user: The signed-in local user.

        Returns:
            The sign-in state.

        Raises:
            HTTPException: 404 when no sign-in started.
        """
        found = host_login.write(provider_id, body.data)
        if found is None:
            raise HTTPException(status_code=404, detail="No sign-in.")
        return found

    @router.post(
        "/local/host-cli/providers/{provider_id}/login/resize",
        include_in_schema=False,
        dependencies=[Depends(require_local_mode)],
    )
    async def host_login_resize(provider_id: str, body: HostLoginSize, user: AuthenticatedUserDep) -> dict[str, Any]:
        """Give the provider's sign-in shell the terminal's new size.

        Args:
            provider_id: The provider.
            body: The width and height in cells.
            user: The signed-in local user.

        Returns:
            The sign-in state.

        Raises:
            HTTPException: 404 when no sign-in started.
        """
        found = host_login.resize(provider_id, body.cols, body.rows)
        if found is None:
            raise HTTPException(status_code=404, detail="No sign-in.")
        return found

    @router.get(
        "/local/host-cli/providers/{provider_id}/login/output",
        include_in_schema=False,
        dependencies=[Depends(require_local_mode)],
    )
    async def host_login_output(
        provider_id: str,
        user: AuthenticatedUserDep,
        since: Annotated[int, Query(ge=0)] = 0,
    ) -> dict[str, Any]:
        """Return the sign-in terminal's output after an offset; waits up to 10 s for new output.

        Args:
            provider_id: The provider.
            user: The signed-in local user.
            since: The offset the terminal has.

        Returns:
            The sign-in state with ``data`` and the next ``offset``.

        Raises:
            HTTPException: 404 when no sign-in started.
        """
        found = await host_login.output(provider_id, since, 10.0)
        if found is None:
            raise HTTPException(status_code=404, detail="No sign-in.")
        return found

    @router.delete(
        "/local/host-cli/providers/{provider_id}/login",
        include_in_schema=False,
        dependencies=[Depends(require_local_mode)],
    )
    async def cancel_host_login(provider_id: str, user: AuthenticatedUserDep) -> dict[str, bool]:
        """Stop the provider's sign-in.

        Args:
            provider_id: The provider.
            user: The signed-in local user.

        Returns:
            ``{cancelled: true}``.
        """
        # ``cancel`` waits for the shell to stop, so it runs off the event loop.
        await asyncio.to_thread(host_login.cancel, provider_id)
        return {"cancelled": True}

    @router.get("/local/git-access/repos", include_in_schema=False, dependencies=[Depends(require_local_mode)])
    async def local_git_repositories(
        user: AuthenticatedUserDep, search: Annotated[str, Query(max_length=200)] = ""
    ) -> dict[str, Any]:
        """List the repositories the picker offers, with the computer's own git (SKY-1249).

        Args:
            user: The signed-in local user.
            search: Search words, or ``owner/name``.

        Returns:
            ``{repositories: [...]}`` in the shape of ``GET /connectors/github/repos``.

        Raises:
            HTTPException: 502 when the computer's git or ``gh`` fails.
        """
        method = await asyncio.to_thread(git_access.detected_method)
        try:
            repositories = await asyncio.to_thread(git_access.list_repositories, method, search)
        except RepoFetchError as error:
            raise HTTPException(status_code=502, detail=str(error)) from error
        return {"repositories": repositories}

    @router.get("/local/git-access/branches", include_in_schema=False, dependencies=[Depends(require_local_mode)])
    async def local_git_branches(
        user: AuthenticatedUserDep, repo: Annotated[str, Query(pattern=REPO_NAME.pattern)]
    ) -> dict[str, Any]:
        """List a repository's branches with the computer's own git (SKY-1249).

        Args:
            user: The signed-in local user.
            repo: The repository as ``owner/name``.

        Returns:
            ``{default_branch, branches}`` in the shape of ``GET /connectors/github/branches``.

        Raises:
            HTTPException: 502 when the computer's git cannot read the repository.
        """
        method = await asyncio.to_thread(git_access.detected_method)
        try:
            return await asyncio.to_thread(git_access.list_branches, method, repo)
        except RepoFetchError as error:
            raise HTTPException(status_code=502, detail=str(error)) from error

    return router
