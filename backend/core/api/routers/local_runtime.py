"""Report what the single-user Mac app needs on this machine. [INTERNAL]

``GET /local/status``, ``GET /local/skills``, ``GET /local/host-cli/models``,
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
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from ...config import settings
from ...connectors.github import REPO_NAME
from ...connectors.github_repo import RepoFetchError
from ...local import cli_settings, git_access, host_login, run_clis
from ...local.chat_providers import acp_registry, antigravity_sign_in, kept_clis, registry
from ...local.claude_chrome import extension_installed
from ...local.claude_code import search_path
from ...local.cli_accounts import FIRST, AccountError, find, folder_env
from ...local.cli_commands import hook_listing, listing
from ...local.cli_models import clear_model_cache
from ...local.cli_probe import docker_status
from ...local.picked_folders import is_picked
from ...service_gateway.agents.skills import discover_skills
from ...service_gateway.optimization.blackbox.container_sandbox import container_status
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]


# One provider's choice in the Mac app; a blank label means the provider's own name.
class HostCliProviderChoice(BaseModel):
    enabled: bool = True
    label: str | None = None


# The settings of one CLI that change; a field that is not sent stays as it is.
class HostCliSettingsChange(BaseModel):
    program: str | None = Field(default=None, max_length=4096)
    env: dict[str, str] | None = None
    values: dict[str, Any] | None = None


# How the user signs in: an id from the provider's sign-in methods; no id means the provider's default.
class HostLoginStart(BaseModel):
    method: str | None = Field(default=None, max_length=128)


# Keys the sign-in terminal sends, as xterm.js gives them.
class HostLoginInput(BaseModel):
    data: str = Field(max_length=8000)


# The sign-in terminal's size in cells.
class HostLoginSize(BaseModel):
    cols: int = Field(ge=2, le=500)
    rows: int = Field(ge=2, le=300)


def require_local_mode() -> None:
    """Hide a local-only route outside local mode.

    Raises:
        DomainError: 404 ``local.not_available`` when local mode is off.
    """
    if not settings.local_mode:
        raise DomainError("local.not_available", status=404)


def _found_program(provider_id: str) -> str | None:
    """Return the program that Skynet runs when the user sets none; no process starts.

    Args:
        provider_id: The provider.

    Returns:
        The path, or ``None`` when none is on the search path or installed.
    """
    provider = registry.PROVIDERS.get(provider_id)
    if isinstance(provider, acp_registry.RegistryProviderFactory):
        command = provider.installed_command()
        return str(command) if command else None
    binaries = [binary for binary, owner in cli_settings.PROGRAM_IDS.items() if owner == provider_id]
    return shutil.which(binaries[0], path=search_path()) if binaries else None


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
        stored, options, min, max, available, default}]}``.
    """
    saved = cli_settings.settings_for(provider_id)
    fields = []
    for spec in cli_settings.fields_for(provider_id):
        key, secret, chrome = spec["key"], spec["kind"] == "secret", spec["key"] == "chrome"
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
                "default": True if chrome else spec.get("default"),
            }
        )
    return {
        "provider_id": provider_id,
        "program": saved.program,
        "found_program": _found_program(provider_id),
        "env": [{"name": name, "value": value} for name, value in saved.env.items()],
        "fields": fields,
    }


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

    @router.get("/local/skills", include_in_schema=False, dependencies=[Depends(require_local_mode)])
    async def local_skills(
        user: AuthenticatedUserDep, folder: str | None = None, claude_account: str = FIRST
    ) -> dict[str, Any]:
        """List the installed skills for the composer's @ menu.

        Args:
            user: The signed-in local user.
            folder: The chat's folder, whose project skills join the list.
            claude_account: The Claude Code account whose skills the next message loads. Only a message on
                Claude Code can load the skills of an added account.

        Returns:
            ``{skills: [{name, description}, ...]}`` in Claude Code's order; empty when the account cannot be
            used, as the turn then loads none.

        Raises:
            DomainError: 403 ``local.folder_not_picked`` when the user did not pick the folder in the app.
        """
        if folder and not await asyncio.to_thread(is_picked, folder, settings.local_state_dir):
            raise DomainError("local.folder_not_picked", status=403)
        try:
            if claude_account != FIRST:
                # The id comes from the request, so only a listed account becomes a folder.
                await asyncio.to_thread(find, "claude-code", claude_account)
            env = folder_env("claude-code", claude_account)
        except AccountError:
            return {"skills": []}
        skills = await asyncio.to_thread(discover_skills, folder or None, environ={**os.environ, **env})
        return {"skills": [{"name": skill.name, "description": skill.description} for skill in skills]}

    @router.get("/local/host-cli/models", include_in_schema=False, dependencies=[Depends(require_local_mode)])
    async def host_cli_models(
        user: AuthenticatedUserDep,
        codex_account: str | None = None,
        claude_account: str | None = None,
        provider: str | None = None,
    ) -> dict[str, Any]:
        """List the models of every host CLI chat provider installed on this computer.

        Args:
            user: The signed-in local user.
            codex_account: The Codex account of the open chat, or ``None`` for the default.
            claude_account: The Claude Code account of the open chat, or ``None`` for the default.
            provider: The one provider that a user action needs, or ``None`` to list all. Only
                ``antigravity`` here starts that CLI; the list of all has what it answered last.

        Returns:
            ``{models: [{value, label, provider, provider_label, reasoning_efforts, capabilities, modes}, ...]}``,
            grouped by provider; a CLI that is not installed or fails adds no rows. ``capabilities``
            is the sorted list of the provider's optional features (``steer``, ``user_input`` and so on).
            ``modes`` is the list of chat modes that the model takes.
            ``signed_out`` is ``[{provider, provider_label}, ...]``, the CLIs that nobody is signed in to.
            ``failed`` says that Antigravity, when asked for, did not list its models; the rows are then
            what it answered before.
        """
        models, signed_out = await registry.host_cli_listing(
            codex_account, claude_account, provider, user_asked=provider is not None
        )
        failed = provider == "antigravity" and antigravity_sign_in.SIGN_IN.failed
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
        if folder and not await asyncio.to_thread(is_picked, folder, settings.local_state_dir):
            raise DomainError("local.folder_not_picked", status=403)
        factory = registry.PROVIDERS.get(provider)
        if factory is None:
            return {"label": provider, "commands": [], "more": False}
        try:
            if account != FIRST:
                # The id comes from the request, so only a listed account becomes a folder.
                await asyncio.to_thread(find, provider, account)
            env = folder_env(provider, account)
        except AccountError:
            return {"label": factory.label, "commands": [], "more": False}
        commands, more = await listing(factory, Path(folder) if folder else None, env)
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
        if not await asyncio.to_thread(is_picked, folder, settings.local_state_dir):
            raise DomainError("local.folder_not_picked", status=403)
        factory = registry.PROVIDERS.get(provider)
        hooks = None
        if factory is not None:
            # An account that cannot be used has no list.
            with contextlib.suppress(AccountError):
                if account != FIRST:
                    await asyncio.to_thread(find, provider, account)
                hooks = await hook_listing(factory, Path(folder), folder_env(provider, account))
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
        await antigravity_sign_in.SIGN_IN.cancel()

    @router.get("/local/host-cli/providers", include_in_schema=False, dependencies=[Depends(require_local_mode)])
    async def host_cli_providers(user: AuthenticatedUserDep) -> dict[str, Any]:
        """List the providers for Add provider and the setup tour, with install status only.

        Args:
            user: The signed-in local user.

        Returns:
            ``{providers: [{id, name, label, kind, binary, installed, enabled, added, login_command,
            install_url, description}, ...]}``.
        """
        return {"providers": await registry.provider_list()}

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
        return {"providers": await registry.provider_list()}

    @router.delete(
        "/local/host-cli/providers/{provider_id}", include_in_schema=False, dependencies=[Depends(require_local_mode)]
    )
    async def remove_host_cli_provider(provider_id: str, user: AuthenticatedUserDep) -> dict[str, Any]:
        """Remove an added provider, or put a built-in CLI back to its default.

        Args:
            provider_id: The provider.
            user: The signed-in local user.

        Returns:
            ``{providers: [...]}``, the list after the change.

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
        clear_model_cache()
        return {"providers": await registry.provider_list()}

    @router.get(
        "/local/host-cli/providers/{provider_id}/settings",
        include_in_schema=False,
        dependencies=[Depends(require_local_mode)],
    )
    async def host_cli_settings(provider_id: str, user: AuthenticatedUserDep) -> dict[str, Any]:
        """Return one CLI's program, environment variables and vendor fields.

        Args:
            provider_id: The provider, such as ``codex-cli`` or ``acp:goose``.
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
        return await asyncio.to_thread(_cli_settings_view, provider_id)

    @router.put(
        "/local/host-cli/providers/{provider_id}/settings",
        include_in_schema=False,
        dependencies=[Depends(require_local_mode)],
    )
    async def save_host_cli_settings(
        provider_id: str, change: HostCliSettingsChange, user: AuthenticatedUserDep
    ) -> dict[str, Any]:
        """Save the settings that changed; the CLI's next message uses them.

        Args:
            provider_id: The provider, such as ``codex-cli`` or ``acp:goose``.
            change: The program, the whole new set of variables, or the changed fields.
            user: The signed-in local user.

        Returns:
            The settings after the change, in the shape of ``_cli_settings_view``.

        Raises:
            HTTPException: 404 for an unknown provider, or when the desktop app gave no state folder;
                422 with ``{code, name}`` for a setting that Skynet refuses, and 409 with it when
                the settings file does not read.
        """
        try:
            await registry.check_provider(provider_id)
            await asyncio.to_thread(cli_settings.save_settings, provider_id, change.model_dump(exclude_unset=True))
        except KeyError as error:
            raise HTTPException(status_code=404, detail="Unknown provider.") from error
        except cli_settings.CliSettingsError as error:
            raise _settings_refused(error) from error
        await kept_clis.retire_provider(provider_id)
        clear_model_cache()
        return await asyncio.to_thread(_cli_settings_view, provider_id)

    @router.post(
        "/local/host-cli/providers/{provider_id}/login",
        include_in_schema=False,
        dependencies=[Depends(require_local_mode)],
    )
    async def start_host_login(
        provider_id: str, user: AuthenticatedUserDep, body: HostLoginStart | None = None
    ) -> dict[str, Any]:
        """Start the provider's own sign-in command in a terminal on this computer.

        Args:
            provider_id: The provider, such as ``opencode`` or ``acp:gemini``, or ``<provider id>@<account id>``.
            user: The signed-in local user.
            body: The sign-in method; without one the provider's default runs.

        Returns:
            The sign-in state: ``{provider, mode, status, method, url, user_code, exit_code, error}``.

        Raises:
            HTTPException: 404 for a provider with no sign-in here; 422 for a method it does not offer.
        """
        method = body.method if body else None
        try:
            return await host_login.start(provider_id, method=method or None)
        except host_login.LoginError as error:
            if error.reason == "unknown_method":
                raise HTTPException(status_code=422, detail={"code": error.reason, "name": method}) from error
            raise HTTPException(status_code=404, detail=error.reason) from error

    @router.get(
        "/local/host-cli/providers/{provider_id}/login/methods",
        include_in_schema=False,
        dependencies=[Depends(require_local_mode)],
    )
    async def list_host_login_methods(provider_id: str, user: AuthenticatedUserDep) -> dict[str, Any]:
        """List the ways to sign in to the provider; nothing signs in.

        Args:
            provider_id: The provider, or ``<provider id>@<account id>`` for one of its accounts.
            user: The signed-in local user.

        Returns:
            ``{methods: [{id, name, description, terminal}], default}``. ``terminal`` is ``vm`` for the Usage
            tab's terminal, or ``host`` for this one.

        Raises:
            HTTPException: 404 for an unknown provider.
        """
        try:
            return await host_login.login_methods(provider_id)
        except host_login.LoginError as error:
            raise HTTPException(status_code=404, detail=error.reason) from error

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
            provider_id: The provider, such as ``opencode`` or ``acp:gemini``.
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
