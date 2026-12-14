"""Tests for the local-mode settings and their hosted-safety check."""

# mypy: disable-error-code="call-arg"

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from core.config import Settings, local_bind_host
from core.models.blackbox import BlackboxProposer
from core.models.common import ModelConfig

_ENV_VARS = (
    "APP_LOCAL_MODE",
    "SKYNET_LOCAL_MODE",
    "APP_ENVIRONMENT",
    "API_HOST",
    "APP_LOCAL_SANDBOX_IMAGE",
    "APP_LOCAL_SANDBOX_PROVIDER",
    "APP_CONTAINER_BIN",
    "APP_CLI_MAX_CONCURRENCY",
    "PORT",
    "API_PORT",
)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Remove ambient values that would change what ``Settings()`` reads.

    Args:
        monkeypatch: Pytest fixture that restores the environment afterwards.
    """
    for var in _ENV_VARS:
        monkeypatch.delenv(var, raising=False)


def test_local_mode_is_off_by_default() -> None:
    """Without the flag the settings keep hosted behavior."""
    settings = Settings(_env_file=None)

    assert settings.local_mode is False


def test_local_mode_starts_on_loopback(monkeypatch: pytest.MonkeyPatch) -> None:
    """Local mode loads when the API binds a loopback host off any deployment.

    Args:
        monkeypatch: Pytest fixture used to set the environment.
    """
    monkeypatch.setenv("APP_LOCAL_MODE", "1")
    monkeypatch.setenv("API_HOST", "127.0.0.1")

    assert Settings(_env_file=None).local_mode is True


@pytest.mark.parametrize("environment", ["staging", "production", "skynet-pr-766"])
def test_local_mode_refuses_a_deployed_environment(monkeypatch: pytest.MonkeyPatch, environment: str) -> None:
    """A deployment environment name makes local mode fail at startup.

    Every deployed service sets ``APP_ENVIRONMENT``, so this keeps local mode
    off staging, production and PR previews.

    Args:
        monkeypatch: Pytest fixture used to set the environment.
        environment: The ``APP_ENVIRONMENT`` value a deployment sets.
    """
    monkeypatch.setenv("APP_LOCAL_MODE", "1")
    monkeypatch.setenv("API_HOST", "127.0.0.1")
    monkeypatch.setenv("APP_ENVIRONMENT", environment)

    with pytest.raises(ValidationError, match="deployed environment"):
        Settings(_env_file=None)


@pytest.mark.parametrize("host", ["0.0.0.0", "192.168.1.10", "::1"])
def test_local_mode_refuses_a_network_host(monkeypatch: pytest.MonkeyPatch, host: str) -> None:
    """A non-loopback API_HOST makes local mode fail at startup.

    ``::1`` is refused too: the API's Host check cannot match a bracketed
    IPv6 Host header, so every request to that bind would fail.

    Args:
        monkeypatch: Pytest fixture used to set the environment.
        host: The bind address under test.
    """
    monkeypatch.setenv("APP_LOCAL_MODE", "1")
    monkeypatch.setenv("API_HOST", host)

    with pytest.raises(ValidationError, match="loopback"):
        Settings(_env_file=None)


def test_local_mode_refuses_an_unset_api_host(monkeypatch: pytest.MonkeyPatch) -> None:
    """The server's default bind address is 0.0.0.0, so an unset host is refused.

    Args:
        monkeypatch: Pytest fixture used to set the environment.
    """
    monkeypatch.setenv("APP_LOCAL_MODE", "1")

    with pytest.raises(ValidationError, match="loopback"):
        Settings(_env_file=None)


def test_sandbox_image_must_be_a_digest(monkeypatch: pytest.MonkeyPatch) -> None:
    """The sandbox image setting refuses a name that is not a local image reference.

    Args:
        monkeypatch: Pytest fixture used to set the environment.
    """
    monkeypatch.setenv("APP_LOCAL_SANDBOX_IMAGE", "skynet-sandbox:latest")

    with pytest.raises(ValidationError):
        Settings(_env_file=None)

    monkeypatch.setenv("APP_LOCAL_SANDBOX_IMAGE", "sha256:" + "a" * 64)
    assert Settings(_env_file=None).local_sandbox_image == "sha256:" + "a" * 64


DOCKER_ID = "sha256:" + "a" * 64
CONTAINER_NAMES = ("skynet-local-sandbox:0.4.2", "skynet-local-sandbox@sha256:" + "b" * 64)


@pytest.mark.parametrize(
    ("provider", "image"),
    [("docker", DOCKER_ID), *[("apple_container", name) for name in CONTAINER_NAMES]],
)
def test_sandbox_image_takes_the_form_of_its_provider(
    monkeypatch: pytest.MonkeyPatch, provider: str, image: str
) -> None:
    """Docker takes its image id, and Apple container takes both names that the Mac app loads (SKY-877).

    Args:
        monkeypatch: Pytest fixture used to set the environment.
        provider: The local sandbox provider.
        image: A local image reference of that provider.
    """
    monkeypatch.setenv("APP_LOCAL_SANDBOX_PROVIDER", provider)
    monkeypatch.setenv("APP_LOCAL_SANDBOX_IMAGE", image)

    assert Settings(_env_file=None).local_sandbox_image == image


@pytest.mark.parametrize(
    ("provider", "image"),
    [("apple_container", DOCKER_ID), *[("docker", name) for name in CONTAINER_NAMES]],
)
def test_sandbox_image_refuses_the_form_of_the_other_provider(
    monkeypatch: pytest.MonkeyPatch, provider: str, image: str
) -> None:
    """Refuse a bare id for Apple container, which would try to pull it, and a container name for Docker.

    Args:
        monkeypatch: Pytest fixture used to set the environment.
        provider: The local sandbox provider.
        image: A local image reference of the other provider.
    """
    monkeypatch.setenv("APP_LOCAL_SANDBOX_PROVIDER", provider)
    monkeypatch.setenv("APP_LOCAL_SANDBOX_IMAGE", image)

    with pytest.raises(ValidationError, match=f"not an image form of the {provider} provider"):
        Settings(_env_file=None)


@pytest.mark.parametrize(
    "image",
    [
        "skynet-local-sandbox",
        "skynet-local-sandbox:",
        "skynet-local-sandbox:-x",
        "skynet-local-sandbox@sha256:abc",
        "other:1",
        "docker.io/library/skynet-local-sandbox:1",
        "skynet-local-sandbox:1 --rm",
    ],
)
def test_sandbox_image_refuses_other_names(monkeypatch: pytest.MonkeyPatch, image: str) -> None:
    """The image setting refuses a name that the Mac app does not load.

    Args:
        monkeypatch: Pytest fixture used to set the environment.
        image: A reference that is not a local image.
    """
    monkeypatch.setenv("APP_LOCAL_SANDBOX_IMAGE", image)

    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_local_sandbox_provider_defaults_to_docker(monkeypatch: pytest.MonkeyPatch) -> None:
    """The provider is Docker by default and reads the Apple container provider and CLI from the env (SKY-877).

    Args:
        monkeypatch: Pytest fixture used to set the environment.
    """
    settings = Settings(_env_file=None)
    assert (settings.local_sandbox_provider, settings.container_bin) == ("docker", "container")

    monkeypatch.setenv("APP_LOCAL_SANDBOX_PROVIDER", "apple_container")
    monkeypatch.setenv("APP_CONTAINER_BIN", "/Applications/Skynet.app/Contents/Resources/bin/container")
    settings = Settings(_env_file=None)
    assert settings.local_sandbox_provider == "apple_container"
    assert settings.container_bin == "/Applications/Skynet.app/Contents/Resources/bin/container"

    monkeypatch.setenv("APP_LOCAL_SANDBOX_PROVIDER", "vercel")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_old_cli_relay_env_var_is_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    """A machine that still sets a CLI relay variable starts, and the setting is gone (SKY-1208).

    Args:
        monkeypatch: Pytest fixture used to set the environment.
    """
    monkeypatch.setenv("APP_CLI_MAX_CONCURRENCY", "0")

    loaded = Settings(_env_file=None)

    assert not hasattr(loaded, "cli_max_concurrency")


def test_subscription_model_configs_are_refused() -> None:
    """A CLI subscription source or model id fails validation (SKY-1208)."""
    with pytest.raises(ValidationError, match="token_source"):
        ModelConfig(name="anthropic/claude-sonnet-4.6", token_source="subscription")  # ty: ignore[invalid-argument-type]
    with pytest.raises(ValidationError, match="no longer supported"):
        ModelConfig(name="subscription/claude/anthropic/claude-sonnet-4.6")


@pytest.mark.parametrize(
    "name",
    ["/subscription/claude/anthropic/claude-sonnet-4.6", " //Subscription/codex/openai/gpt-5.6-sol/ "],
)
def test_subscription_model_id_with_leading_slashes_is_refused(name: str) -> None:
    """A subscription id is refused also after leading slashes, which normalized_identifier strips.

    Args:
        name: The model name.
    """
    with pytest.raises(ValidationError, match="no longer supported"):
        ModelConfig(name=name, token_source="byok", byok_provider="openrouter")


def test_proposer_naming_droid_is_refused_with_a_clear_error() -> None:
    """A saved proposer that names Droid as its host CLI fails with the same message."""
    with pytest.raises(ValidationError, match="Droid is no longer supported"):
        BlackboxProposer(host_cli="droid")

    assert BlackboxProposer(host_cli="claude").host_cli == "claude"


def test_old_droid_bin_env_var_is_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    """A machine that still sets ``APP_DROID_BIN`` starts, and the setting is gone.

    Args:
        monkeypatch: Pytest fixture used to set the environment.
    """
    monkeypatch.setenv("APP_DROID_BIN", "/usr/local/bin/droid")

    loaded = Settings(_env_file=None)

    assert not hasattr(loaded, "droid_bin")


# The image trusts forwarded headers only from FORWARDED_ALLOW_IPS; unset keeps
# uvicorn's own default.
_PROXY_FLAGS = " --proxy-headers --forwarded-allow-ips 127.0.0.1"


def _dockerfile_bind(env: dict[str, str]) -> str:
    """Run the image's start command with ``exec`` replaced by ``echo``.

    Args:
        env: Environment the container would start with, without ``PATH``.

    Returns:
        The command line the container would run.
    """
    return _run_dockerfile_cmd(env, ("exec ", "echo "))


def _dockerfile_env(env: dict[str, str], name: str) -> str:
    """Run the image's start command and read one variable the server would inherit.

    Args:
        env: Environment the container would start with, without ``PATH``.
        name: Variable to read at the point where uvicorn would start.

    Returns:
        The variable's value, or an empty string when it is unset.
    """
    return _run_dockerfile_cmd(env, ("exec uvicorn", f"printenv {name}; : uvicorn"))


def _run_dockerfile_cmd(env: dict[str, str], swap: tuple[str, str]) -> str:
    """Run the image's API start command with one text swap.

    The command still runs the real Python bind helper from this backend.

    Args:
        env: Environment the container would start with, without ``PATH``.
        swap: Text to replace in the command and its replacement.

    Returns:
        The command's standard output, stripped.
    """
    backend = Path(__file__).resolve().parents[2]
    cmd = next(line for line in (backend / "Dockerfile").read_text().splitlines() if line.startswith("CMD "))
    script = json.loads(cmd.removeprefix("CMD "))[2].replace(*swap)
    path = f"{Path(sys.executable).parent}:/usr/bin:/bin"
    result = subprocess.run(
        ["sh", "-c", script], env={"PATH": path, **env}, cwd=backend, capture_output=True, text=True, check=False
    )
    return result.stdout.strip()


def test_dockerfile_keeps_the_hosted_bind() -> None:
    """Without local mode the image binds every interface, as before."""
    assert _dockerfile_bind({"API_HOST": "127.0.0.1"}) == "uvicorn main:app --host 0.0.0.0 --port 8000" + _PROXY_FLAGS


@pytest.mark.parametrize("flag", ["APP_LOCAL_MODE", "SKYNET_LOCAL_MODE", "app_local_mode", "Skynet_Local_Mode"])
def test_dockerfile_binds_the_checked_host_in_local_mode(flag: str) -> None:
    """In local mode the image binds API_HOST, read in any case as Settings reads it.

    Args:
        flag: Local-mode variable name the container sets.
    """
    env = {flag: "1", "api_host": "127.0.0.1", "PORT": "9000"}

    assert _dockerfile_bind(env) == "uvicorn main:app --host 127.0.0.1 --port 9000" + _PROXY_FLAGS


def test_local_bind_host_reads_the_env_file(tmp_path: Path) -> None:
    """Local mode and API_HOST set only in backend/.env still give the loopback bind.

    Args:
        tmp_path: Pytest directory that holds the ``.env`` file.
    """
    env_file = tmp_path / ".env"
    env_file.write_text("APP_LOCAL_MODE=1\nAPI_HOST=127.0.0.1\n")

    assert local_bind_host(Settings(_env_file=env_file)) == "127.0.0.1"
    assert local_bind_host(Settings(_env_file=None)) == ""


def test_env_file_local_mode_without_a_host_is_refused(tmp_path: Path) -> None:
    """Local mode from backend/.env with no loopback API_HOST still fails at startup.

    Args:
        tmp_path: Pytest directory that holds the ``.env`` file.
    """
    env_file = tmp_path / ".env"
    env_file.write_text("APP_LOCAL_MODE=1\n")

    with pytest.raises(ValidationError, match="loopback"):
        Settings(_env_file=env_file)


def test_api_port_sets_the_mcp_url(monkeypatch: pytest.MonkeyPatch) -> None:
    """The agent's MCP URL uses the API_PORT that main.run_server binds.

    Args:
        monkeypatch: Pytest fixture used to set the environment.
    """
    monkeypatch.setenv("APP_LOCAL_MODE", "1")
    monkeypatch.setenv("API_HOST", "127.0.0.1")
    monkeypatch.setenv("API_PORT", "48100")

    settings = Settings(_env_file=None)

    assert settings.port == 48100
    assert settings.generalist_agent_mcp_url == "http://127.0.0.1:48100/mcp/"


def test_api_port_wins_over_a_stray_port(monkeypatch: pytest.MonkeyPatch) -> None:
    """main.py binds API_PORT, so a PORT left in the shell does not take over.

    Args:
        monkeypatch: Pytest fixture used to set the environment.
    """
    monkeypatch.setenv("PORT", "3000")
    monkeypatch.setenv("API_PORT", "48100")

    settings = Settings(_env_file=None)

    assert settings.port == 48100
    assert settings.generalist_agent_mcp_url == "http://127.0.0.1:48100/mcp/"


@pytest.mark.parametrize(
    ("env", "port"),
    [
        ({"API_PORT": "9000"}, "8000"),
        ({"PORT": "8080", "API_PORT": "9000"}, "8080"),
        ({"PORT": "8080"}, "8080"),
    ],
)
def test_dockerfile_binds_the_settings_port(env: dict[str, str], port: str) -> None:
    """The image binds the platform PORT and hands the same port to Settings.

    docker compose passes backend/.env (with API_PORT) into the container, and
    a PaaS runtime may set PORT. The image keeps its old bind in both cases and exports
    it as API_PORT, so Settings and the MCP URL see the port uvicorn binds.

    Args:
        env: Environment the container starts with.
        port: Port the image must bind and export.
    """
    assert _dockerfile_bind(env) == f"uvicorn main:app --host 0.0.0.0 --port {port}" + _PROXY_FLAGS
    assert _dockerfile_env(env, "API_PORT") == port


def test_process_api_port_wins_over_the_env_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The port the image exports wins over an API_PORT in backend/.env.

    Args:
        monkeypatch: Pytest fixture used to set the environment.
        tmp_path: Pytest directory that holds the ``.env`` file.
    """
    env_file = tmp_path / ".env"
    env_file.write_text("API_PORT=9000\n")
    monkeypatch.setenv("API_PORT", "8000")

    assert Settings(_env_file=env_file).port == 8000
