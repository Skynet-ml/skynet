"""Test the variables that a CLI gets from the user's login shell. Every shell and ``launchctl`` here is a fake."""

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from core.local import cli_probe, cli_settings, login_env
from core.local.chat_providers import acp_registry
from core.local.claude_code import claude_env, search_path
from core.local.cli_update import _child_env
from core.local.codex_cli import codex_env
from core.local.terminal import shell_env
from core.platform_compat import IS_WINDOWS

pytestmark = pytest.mark.skipif(IS_WINDOWS, reason="Windows has no login shell")

_FAKE = "fixture-not-a-key"
_KEYS = ("ANTHROPIC_API_KEY", "AWS_PROFILE", "CLAUDE_CODE_OAUTH_TOKEN", "FACTORY_API_KEY", "OPENAI_API_KEY")

Shell = Callable[..., Path]


@pytest.fixture
def shell(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Shell:
    """Return a function that makes the user's login shell a script with this profile.

    Args:
        tmp_path: The folder of the scripts, and the home folder.
        monkeypatch: Pytest fixture that sets the environment.

    Returns:
        The function; it takes the profile and the shell's name, and returns a file with one line for each start.
    """
    monkeypatch.setattr(login_env, "_state", None)
    monkeypatch.setattr(login_env, "_RETRIES", 0)
    monkeypatch.setattr(login_env, "_ZSH", str(tmp_path / "zsh"))
    monkeypatch.setattr(login_env, "_LAUNCHCTL", str(tmp_path / "launchctl"))
    monkeypatch.setattr(login_env, "_CLI_FOLDERS", (str(tmp_path / "brew"),))
    monkeypatch.setattr(login_env.pwd, "getpwuid", lambda _uid: type("Account", (), {"pw_shell": ""}))
    monkeypatch.setattr(cli_settings, "user_env", lambda _provider: {})
    monkeypatch.setattr(cli_settings, "folder_for", lambda _name: None)
    for name in [*os.environ]:
        if name in login_env._NAMES or name.startswith(("LC_", "XDG_")) or name in _KEYS:
            monkeypatch.delenv(name)
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("SHELL", str(tmp_path / "sh"))

    def write(profile: str, name: str = "sh") -> Path:
        """Write the script.

        Args:
            profile: What runs before the command.
            name: The script's name.

        Returns:
            The file that lists the starts.
        """
        script, starts = tmp_path / name, tmp_path / "starts"
        script.write_text(f'#!/bin/sh\necho "{name} $1" >> "{starts}"\n{profile}\neval "$2"\n')
        script.chmod(0o755)
        return starts

    return write


def _read() -> dict[str, str]:
    """Start the read as the Mac app does, and wait for its end.

    Returns:
        The environment of a CLI.
    """
    login_env.start(cli_probe.probe_env())
    assert login_env._state is not None
    assert login_env._state.done.wait(10)
    return cli_probe.cli_env()


def test_only_the_fixed_names_reach_a_cli(shell: Shell, monkeypatch: pytest.MonkeyPatch) -> None:
    """Pass T3's names, and no key of the shell, text of the profile or secret of the backend.

    Args:
        shell: Makes the fake shell.
        monkeypatch: Pytest fixture that sets the backend's variables.
    """
    for name in ("SKYNET_FAKE_SECRET", "__MISE_DIFF", "ANTHROPIC_API_KEY"):
        monkeypatch.setenv(name, "backend-secret")
    exports = " ".join(f"{name}={_FAKE}" for name in (*_KEYS, "T3CODE_FEATURE_FLAGS", "MINE"))
    # The profile sees every variable of the shell; one that held a secret of the backend would come back as PATH.
    starts = shell(
        f"echo PATH=/banner\nexport {exports}\n"
        'env | grep -q backend-secret && PATH="/leak:$PATH"\nexport PATH="/shell:$PATH" GH_CONFIG_DIR="/a b"'
    )
    env = _read()
    assert (env["PATH"], env["GH_CONFIG_DIR"]) == ("/shell:/usr/bin:/bin", "/a b")
    assert set(env) <= login_env._NAMES | set(cli_probe.probe_env())
    assert not {_FAKE, "backend-secret"} & set(env.values())
    assert starts.read_text() == "sh -ilc\n"


def test_every_caller_gets_the_same_variables(shell: Shell, monkeypatch: pytest.MonkeyPatch) -> None:
    """Give a turn, an ACP agent, an update and the terminal the same PATH and values, below the CLI's settings.

    Args:
        shell: Makes the fake shell.
        monkeypatch: Pytest fixture that sets the backend's and the user's variables.
    """
    monkeypatch.setenv("SKYNET_FAKE_SECRET", _FAKE)
    shell(f"export PATH=/shell:$PATH JAVA_HOME=/shell/java DISABLE_AUTOUPDATER=0 OPENAI_API_KEY={_FAKE}")
    _read()
    agent = object.__new__(acp_registry.RegistryChatProvider)
    agent.provider_id = "acp:goose"
    agent._launch = ([], {}, None)
    agent._added_account = False
    callers = (claude_env, codex_env, agent.launch_env, shell_env, lambda: _child_env("codex-cli", "/shell/codex", {}))
    for caller in callers:
        env = caller()
        assert env["JAVA_HOME"] == "/shell/java"
        assert "/shell" in env["PATH"].split(":")
        assert _FAKE not in env.values()
    assert claude_env()["DISABLE_AUTOUPDATER"] == "1"
    monkeypatch.setattr(cli_settings, "user_env", lambda _provider: {"JAVA_HOME": "/mine", "OPENAI_API_KEY": "mine"})
    assert (codex_env()["JAVA_HOME"], codex_env()["OPENAI_API_KEY"]) == ("/mine", "mine")


def test_each_name_has_its_own_rule() -> None:
    """Merge the shell's values as T3 does: some win, some only fill a gap, and two groups go together."""
    inherited = {"PATH": "/a:/b", "SSH_AUTH_SOCK": "/launchd", "JAVA_HOME": "", "XDG_SESSION_TYPE": "old"}
    found = {
        "PATH": "/s:/b::/s",
        "SSH_AUTH_SOCK": "/shell",
        "JAVA_HOME": "/java",
        "XDG_SESSION_TYPE": "new",
        "__MISE_DIFF": "diff",
        "ANDROID_HOME": " /sdk ",
        "LANG": "he_IL.UTF-8",
    }
    assert login_env._merge(inherited, found, None) == {
        "PATH": "/s:/b:/a",
        "SSH_AUTH_SOCK": "/launchd",
        "JAVA_HOME": "/java",
        "XDG_SESSION_TYPE": "new",
        "__MISE_DIFF": "diff",
        "ANDROID_HOME": "/sdk",
        "LANG": "he_IL.UTF-8",
    }
    kept = login_env._merge({"ANDROID_SDK_ROOT": "/mine", "LC_ALL": "C"}, found, None)
    assert "ANDROID_HOME" not in kept
    assert "LANG" not in kept


@pytest.mark.parametrize("found", [{}, {"LANG": "averylonglanguage_US.UTF-8"}])
def test_without_a_usable_locale_the_text_type_is_utf8(found: dict[str, str]) -> None:
    """Set only ``LC_CTYPE`` when no locale is usable.

    Args:
        found: The shell's variables.
    """
    env = login_env._merge({}, found, "/x")
    assert {name: env.get(name) for name in login_env._LOCALE} == {
        "LANG": None,
        "LC_ALL": None,
        "LC_CTYPE": "en_US.UTF-8",
    }


def test_the_next_shell_answers_for_one_that_fails(shell: Shell) -> None:
    """Ask the user's shell, then zsh. A result of a failed shell does not count.

    Args:
        shell: Makes the fake shells.
    """
    shell("export JAVA_HOME=/bad\nexit 3")
    starts = shell("export PATH=/zsh:$PATH", "zsh")
    env = _read()
    assert (env["PATH"], "JAVA_HOME" in env) == ("/zsh:/usr/bin:/bin", False)
    assert starts.read_text() == "sh -ilc\nzsh -ilc\n"


@pytest.mark.parametrize("launchctl", [True, False])
def test_without_a_shell_the_path_has_a_fallback(shell: Shell, tmp_path: Path, launchctl: bool) -> None:
    """Use launchd's PATH, or else add the usual folders that exist.

    Args:
        shell: Makes the fake shells.
        tmp_path: The home folder.
        launchctl: Whether launchd has a PATH.
    """
    shell("exit 3")
    (tmp_path / "brew").mkdir()
    if launchctl:
        program = tmp_path / "launchctl"
        program.write_text('#!/bin/sh\n[ "$*" = "getenv PATH" ] && echo /launchd:/bin\n')
        program.chmod(0o755)
    expected = "/launchd:/bin:/usr/bin" if launchctl else f"/usr/bin:/bin:{tmp_path}/brew"
    assert _read()["PATH"] == expected


def test_only_the_first_slow_shell_gets_the_long_timeout(shell: Shell, monkeypatch: pytest.MonkeyPatch) -> None:
    """Use the short timeout after one shell reached the long one, and end a hanging shell.

    Args:
        shell: Makes the fake shells.
        monkeypatch: Pytest fixture that shortens the timeouts.
    """
    monkeypatch.setattr(login_env, "_SLOW_SHELL_SECONDS", 1.0)
    monkeypatch.setattr(login_env, "_SHELL_SECONDS", 0.3)
    monkeypatch.setattr(login_env, "_GRACE_SECONDS", 0.2)
    shell("trap '' TERM\nsleep 30")
    shell("exec sleep 30", "zsh")
    began = time.monotonic()
    assert _read()["PATH"] == "/usr/bin:/bin"
    assert 1.3 <= time.monotonic() - began < 6


def test_a_later_try_gets_the_users_own_shell(shell: Shell, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Use a fallback shell's answer until the user's own shell answers, then stop.

    Args:
        shell: Makes the fake shells.
        monkeypatch: Pytest fixture that shortens the delay.
        tmp_path: The home folder.
    """
    monkeypatch.setattr(login_env, "_RETRIES", 5)
    monkeypatch.setattr(login_env, "_RETRY_DELAY_SECONDS", 0.5)
    shell('[ -f "$HOME/ready" ] || exit 3\nexport PATH=/own:$PATH')
    starts = shell("export PATH=/zsh:$PATH", "zsh")
    assert _read()["PATH"] == "/zsh:/usr/bin:/bin"
    (tmp_path / "ready").touch()
    until = time.monotonic() + 8
    while cli_probe.cli_env()["PATH"] != "/own:/usr/bin:/bin" and time.monotonic() < until:
        time.sleep(0.05)
    assert cli_probe.cli_env()["PATH"] == "/own:/usr/bin:/bin"
    count = len(starts.read_text().splitlines())
    time.sleep(1.2)
    assert len(starts.read_text().splitlines()) == count


def test_a_refresh_finds_a_new_folder(shell: Shell, monkeypatch: pytest.MonkeyPatch) -> None:
    """Put the new PATH first without fnm's old folder, share one read, and change nothing after a failure.

    Args:
        shell: Makes the fake shell.
        monkeypatch: Pytest fixture that removes the time between two reads.
    """
    starts = shell("export PATH=/one:$PATH JAVA_HOME=/java")
    _read()
    shell("export FNM_MULTISHELL_PATH=/fnm/1 PATH=/fnm/1/bin:$PATH GH_CONFIG_DIR=/late JAVA_HOME=/other")
    login_env.refresh()
    login_env.refresh()
    env = cli_probe.cli_env()
    assert (env["PATH"], env["JAVA_HOME"]) == ("/fnm/1/bin:/one:/usr/bin:/bin", "/java")
    assert "GH_CONFIG_DIR" not in env
    assert starts.read_text() == "sh -ilc\n" * 2
    monkeypatch.setattr(login_env, "_REFRESH_TTL_SECONDS", 0.0)
    shell("export FNM_MULTISHELL_PATH=/fnm/2 PATH=/fnm/2/bin:/new:$PATH")
    login_env.refresh()
    assert cli_probe.cli_env()["PATH"] == "/fnm/2/bin:/new:/one:/usr/bin:/bin"
    assert search_path().startswith("/fnm/2/bin:/new:/one:")
    shell("exit 3")
    login_env.refresh()
    assert cli_probe.cli_env()["PATH"] == "/fnm/2/bin:/new:/one:/usr/bin:/bin"


def test_a_slow_profile_does_not_hold_a_turn(shell: Shell, monkeypatch: pytest.MonkeyPatch) -> None:
    """Stop the wait at its limit, never wait on the event loop, and use the variables when they come.

    Args:
        shell: Makes the fake shell.
        monkeypatch: Pytest fixture that shortens the wait.
    """
    monkeypatch.setattr(login_env, "_WAIT_SECONDS", 0.2)
    shell("sleep 1\nexport JAVA_HOME=/java")

    async def on_the_loop() -> float:
        """Read the variables on an event loop.

        Returns:
            The seconds that it took.
        """
        began = time.monotonic()
        assert "JAVA_HOME" not in cli_probe.cli_env()
        return time.monotonic() - began

    login_env.start(cli_probe.probe_env())
    assert asyncio.run(on_the_loop()) < 0.15
    assert "JAVA_HOME" not in cli_probe.cli_env()
    assert _read()["JAVA_HOME"] == "/java"


def test_calls_at_the_same_time_share_one_read(shell: Shell) -> None:
    """Start one shell for several callers.

    Args:
        shell: Makes the fake shell.
    """
    starts = shell("sleep 0.3\nexport JAVA_HOME=/java")

    async def callers() -> list[dict[str, str]]:
        """Start the read and ask for the variables from several threads.

        Returns:
            What each caller got.
        """
        return await asyncio.gather(*(asyncio.to_thread(_read) for _ in range(5)))

    assert [env["JAVA_HOME"] for env in asyncio.run(callers())] == ["/java"] * 5
    assert starts.read_text() == "sh -ilc\n"


def test_no_shell_runs_before_the_mac_app_starts_the_read(shell: Shell) -> None:
    """Keep the allow-list for a backend that never starts the read, such as the hosted one.

    Args:
        shell: Makes the fake shell.
    """
    starts = shell("export JAVA_HOME=/java")
    login_env.refresh()
    assert cli_probe.cli_env() == cli_probe.probe_env()
    assert not starts.exists()
