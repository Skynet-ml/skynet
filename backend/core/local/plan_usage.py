"""Plan usage of the CLIs that report it themselves, so Skynet reads no credential.

:data:`READERS` maps a provider id to its reader. Each reader asks the program that the provider would
run, with that provider's environment: a command (Amp, Kilo, DimCode), an ACP extension method (Kiro,
GLM, Mistral Vibe) or the CLI's own session file (Junie). No read installs a CLI or starts a model turn.
"""

from __future__ import annotations

import contextlib
import functools
import json
import logging
import os
import re
import subprocess
import tempfile
import threading
from collections.abc import Callable, Generator, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import IO, Any, cast

from core.local import cli_quota, cli_settings
from core.local.chat_providers import acp_registry
from core.local.claude_code import cli_argv, find_cli, search_path
from core.local.cli_probe import cli_env
from core.platform_compat import kill_tree, new_group_kwargs

logger = logging.getLogger(__name__)

_COMMAND_TIMEOUT_SECONDS = 15.0
_ACP_TIMEOUT_SECONDS = 25.0
_ACP_AUTH_REQUIRED = -32000
_ACP_METHOD_NOT_FOUND = -32601
# Junie's index lists every session; an old one says nothing about today's balance.
_JUNIE_SESSIONS = 20
_JUNIE_SNAPSHOT = "TaskQuotaSnapshot.JetBrains"
_JUNIE_UNITS_PER_CREDIT = 100_000
_WINDOW_HOURS = {5: "5h", 168: "7d"}
_GLM_WINDOWS = {"weekly": "7d", "monthly": "month"}
_GLM_SIGNED_OUT = frozenset({"missingCredentials", "authenticationFailed"})
_SIGNED_OUT_TEXT = re.compile(
    r"not (?:authenticated|logged in|signed in)|(?:please|must|need to) (?:log|sign) ?in|unauthorized|login required",
    re.IGNORECASE,
)
_AMOUNT = r"([0-9][0-9,]*(?:\.[0-9]+)?)"
_AMP_TIER = re.compile(
    rf"^\s*Amp (.+?) Tier:\s*agent usage \${_AMOUNT} of \${_AMOUNT} remaining\b(.*)$", re.IGNORECASE | re.MULTILINE
)
_AMP_ORB = re.compile(rf"\borb usage {_AMOUNT}h of {_AMOUNT}h\b", re.IGNORECASE)
_AMP_PERIOD = re.compile(r"\bperiod (\d{4}-\d{2}-\d{2}) to (\d{4}-\d{2}-\d{2})\b", re.IGNORECASE)
_AMP_SUBSCRIPTION = re.compile(
    rf"^\s*(?:Subscription (.+?)|Amp (.+?) Subscription):\s*{_AMOUNT}\s*% other usage and {_AMOUNT}\s*% orb usage remaining",
    re.IGNORECASE | re.MULTILINE,
)
_AMP_FREE_PERCENT = re.compile(rf"^\s*Amp Free:\s*{_AMOUNT}\s*% remaining", re.IGNORECASE | re.MULTILINE)
_AMP_FREE_AMOUNT = re.compile(
    rf"^\s*Amp Free:\s*\$?{_AMOUNT}\s*/\s*\$?{_AMOUNT} remaining", re.IGNORECASE | re.MULTILINE
)
_AMP_CREDITS = re.compile(rf"^\s*Individual credits:\s*\$?{_AMOUNT} remaining", re.IGNORECASE | re.MULTILINE)
_AMP_SIGNED_IN = re.compile(r"^\s*Signed in as\b", re.IGNORECASE | re.MULTILINE)
_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


class NotInstalledError(Exception):
    """The provider has no installed program to ask."""


class SignedOutError(Exception):
    """The CLI has no valid sign-in."""


class _CallError(Exception):
    """An ACP request that the agent answered with an error."""


@dataclass(frozen=True)
class _Launch:
    """How to start one provider's program: the program, the arguments that start its ACP server, and the environment."""

    argv: list[str]
    acp_args: list[str]
    env: dict[str, str]


def _quota(
    windows: list[dict[str, Any] | None] | None = None,
    models: list[dict[str, Any] | None] | None = None,
    balance: dict[str, Any] | None = None,
    status: str = "ok",
) -> dict[str, Any]:
    """Build a quota in the shape of :func:`core.local.cli_quota._quota`, plus a balance.

    Args:
        windows: The plan windows; ``None`` entries are dropped.
        models: The limits with a name of their own; ``None`` entries are dropped.
        balance: See :func:`_balance`.
        status: The status.

    Returns:
        The quota; ``balance`` is there only when the CLI reports one.
    """
    quota = cli_quota._quota(status, [w for w in windows or [] if w], models=[m for m in models or [] if m])
    return {**quota, "balance": balance} if balance else quota


def _balance(amount: Any, unit: str, as_of: str | None = None) -> dict[str, Any] | None:
    """Build a balance with no known limit.

    Args:
        amount: What is left.
        unit: ``usd`` or ``credits``.
        as_of: The ISO time the CLI learned it, when that is not now.

    Returns:
        ``{amount, unit, as_of}``, or ``None`` when the amount is not a number.
    """
    if isinstance(amount, bool) or not isinstance(amount, int | float):
        return None
    return {"amount": float(amount), "unit": unit, "as_of": as_of}


def _limit(name: str, used: Any, resets_at: str | None) -> dict[str, Any] | None:
    """Build one named limit.

    Args:
        name: Its name; the interface translates the ending ``weekly``, ``monthly`` or ``session``.
        used: The used percent.
        resets_at: The ISO reset time.

    Returns:
        ``{name, used_percent, resets_at}``, or ``None`` when the percent is not a number.
    """
    window = cli_quota._window("month", used, resets_at)
    return window and {"name": name, "used_percent": window["used_percent"], "resets_at": resets_at}


def _share(used: Any, total: Any) -> float | None:
    """Return the used percent of a total.

    Args:
        used: The used amount.
        total: The limit.

    Returns:
        The percent, or ``None`` when an amount is missing or the limit is not above zero.
    """
    used, total = cli_quota._number(used), cli_quota._number(total)
    return used / total * 100 if used is not None and total is not None and total > 0 else None


def _amount(text: str) -> float:
    """Read an amount with thousands separators.

    Args:
        text: For example ``1,234.50``.

    Returns:
        The number.
    """
    return float(text.replace(",", ""))


def _time(text: Any) -> datetime | None:
    """Read an ISO time; a time with no zone is UTC.

    Args:
        text: The time.

    Returns:
        The time, or ``None`` when it has another format.
    """
    try:
        parsed = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _iso(text: Any) -> str | None:
    """Turn an ISO time into the UTC form that the interface reads.

    Args:
        text: The time.

    Returns:
        The ISO UTC time, or ``None`` when it has another format.
    """
    parsed = _time(text)
    return parsed.astimezone(UTC).isoformat() if parsed else None


def _dict(value: Any) -> dict[str, Any]:
    """Return a JSON object, or an empty one for any other value.

    Args:
        value: The JSON value.

    Returns:
        The object.
    """
    return value if isinstance(value, dict) else {}


def _registry_launch(provider_id: str) -> _Launch:
    """Find the installed program of a registry agent, as its provider starts it.

    Args:
        provider_id: The provider id, ``acp:<id>``.

    Returns:
        The launch.

    Raises:
        NotInstalledError: The agent is not installed; it would only run after a download.
    """
    catalog = acp_registry.default_catalog()
    agent = catalog.agent(provider_id.removeprefix("acp:")) if catalog else None
    distribution = acp_registry.resolve_distribution(agent, catalog.target) if catalog and agent else None
    if catalog is None or agent is None or distribution is None:
        raise NotInstalledError
    path = search_path()
    program = cli_settings.own_program(provider_id)
    if program is None:
        command = catalog.installed_command(agent)
        if command is None:
            raise NotInstalledError
        program = str(command)
        if distribution["kind"] != "binary":
            # A package's command can need the runtime that is installed beside it.
            path = os.pathsep.join([str(command.parent), path])
    env = {**_provider_env(provider_id), "PATH": path, **distribution["env"]}
    return _Launch(cli_argv(program), list(distribution["args"]), env)


def _provider_env(provider_id: str) -> dict[str, str]:
    """Return the environment that the provider gives its CLI.

    Args:
        provider_id: The provider id.

    Returns:
        The allow-listed environment plus the user's own values for this CLI.
    """
    return {
        **cli_env(),
        **cli_settings.user_env(provider_id),
        **cli_settings.keys_env(provider_id),
        "PATH": search_path(),
    }


def _run(argv: list[str], env: dict[str, str]) -> tuple[int, str, str]:
    """Run one command of a CLI to its end, with no input.

    Args:
        argv: The command.
        env: Its environment.

    Returns:
        The exit code, the output and the error output.

    Raises:
        OSError: The command did not start.
        subprocess.TimeoutExpired: It took too long; its process group is stopped.
    """
    with subprocess.Popen(
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env={**env, "NO_COLOR": "1"},
        cwd=Path.home(),
        **new_group_kwargs(),
    ) as process:
        try:
            out, err = cast("tuple[bytes, bytes]", process.communicate(timeout=_COMMAND_TIMEOUT_SECONDS))
        finally:
            # A collected process can give its id to another program.
            if process.returncode is None:
                kill_tree(process)
    return process.returncode, out.decode(errors="replace"), err.decode(errors="replace")


def _run_json(argv: list[str], env: dict[str, str]) -> dict[str, Any]:
    """Run a command that prints one JSON object.

    Args:
        argv: The command.
        env: Its environment.

    Returns:
        The object.

    Raises:
        SignedOutError: The command says that there is no sign-in.
        TypeError: The answer is not an object.
        ValueError: The command failed, or printed no JSON.
    """
    code, out, err = _run(argv, env)
    if code != 0:
        if _SIGNED_OUT_TEXT.search(f"{out}\n{err}"):
            raise SignedOutError
        raise ValueError("The command failed")
    answer = json.loads(out)
    if not isinstance(answer, dict):
        raise TypeError("The answer is not an object")
    return answer


class _Acp:
    """One short ACP connection to an agent, over newline-delimited JSON-RPC."""

    def __init__(self, stdin: IO[bytes], stdout: IO[bytes], folder: str) -> None:
        """Store the pipes.

        Args:
            stdin: The agent's input.
            stdout: The agent's output.
            folder: The empty folder that a session works in.
        """
        self._stdin = stdin
        self._stdout = stdout
        self._folder = folder
        self._last_id = 0
        self.capabilities: dict[str, Any] = {}

    def _send(self, message: dict[str, Any]) -> None:
        """Write one message.

        Args:
            message: The message, without the protocol version.
        """
        self._stdin.write(json.dumps({"jsonrpc": "2.0", **message}).encode() + b"\n")
        self._stdin.flush()

    def call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """Send one request and wait for its answer.

        Args:
            method: The method.
            params: Its parameters.

        Returns:
            The result.

        Raises:
            EOFError: The agent ended, or the time limit stopped it.
            SignedOutError: The agent asks for a sign-in.
            _CallError: The agent answered with an error.
        """
        self._last_id += 1
        self._send({"id": self._last_id, "method": method, "params": params})
        for line in self._stdout:
            try:
                message = _dict(json.loads(line))
            except ValueError:
                # Some agents print a notice before the protocol starts.
                continue
            if "method" in message:
                # The agent can wait for the answer to its own request before it answers ours.
                if "id" in message:
                    error = {"code": _ACP_METHOD_NOT_FOUND, "message": "Method not found"}
                    self._send({"id": message["id"], "error": error})
                continue
            if message.get("id") != self._last_id:
                continue
            if "error" in message:
                if _dict(message["error"]).get("code") == _ACP_AUTH_REQUIRED:
                    raise SignedOutError
                raise _CallError
            return _dict(message.get("result"))
        raise EOFError

    def initialize(self) -> None:
        """Open the connection with no client capability, and keep the agent's capabilities."""
        params = {
            "protocolVersion": 2,
            "clientCapabilities": {"fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False},
            "clientInfo": {"name": "skynet", "title": "Skynet", "version": "1"},
        }
        self.capabilities = _dict(self.call("initialize", params).get("agentCapabilities"))

    @contextlib.contextmanager
    def session(self) -> Generator[str]:
        """Open a session with no turn, and delete it after use when the agent can.

        Yields:
            The session id.

        Raises:
            TypeError: The agent gave no session id.
        """
        session_id = self.call("session/new", {"cwd": self._folder, "mcpServers": []}).get("sessionId")
        if not isinstance(session_id, str):
            raise TypeError("The agent gave no session")
        try:
            yield session_id
        finally:
            if _dict(self.capabilities.get("sessionCapabilities")).get("delete") is not None:
                # The usage is already read; a session that stays is empty.
                with contextlib.suppress(OSError, EOFError, ValueError, SignedOutError, _CallError):
                    self.call("session/delete", {"sessionId": session_id})


@contextlib.contextmanager
def _acp(launch: _Launch) -> Generator[_Acp]:
    """Start an agent's ACP server in an empty folder, and stop its process group after use.

    Args:
        launch: How to start it.

    Yields:
        The open connection.

    Raises:
        OSError: The agent did not start.
    """
    with tempfile.TemporaryDirectory(prefix="skynet-usage-", ignore_cleanup_errors=True) as folder:
        process = subprocess.Popen(
            [*launch.argv, *launch.acp_args],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=launch.env,
            cwd=folder,
            **new_group_kwargs(),
        )
        stdin, stdout = cast("IO[bytes]", process.stdin), cast("IO[bytes]", process.stdout)
        timer = threading.Timer(_ACP_TIMEOUT_SECONDS, kill_tree, (process,))
        timer.daemon = True
        timer.start()
        try:
            connection = _Acp(stdin, stdout, folder)
            connection.initialize()
            yield connection
        finally:
            timer.cancel()
            # A collected process can give its id to another program.
            if process.returncode is None:
                kill_tree(process)
                process.wait()
            for pipe in (stdin, stdout):
                with contextlib.suppress(OSError):
                    pipe.close()


def _kiro(provider_id: str) -> dict[str, Any]:
    """Read Kiro's monthly credits over ACP.

    Args:
        provider_id: ``kiro``, or the hidden registry id ``acp:kiro``.

    Returns:
        The quota.

    Raises:
        NotInstalledError: There is no Kiro CLI.
        SignedOutError: Kiro's CLI has no sign-in.
        ValueError: The sign-in check failed, or Kiro reported no usage.
    """
    if provider_id == "kiro":
        program = cli_settings.own_program(provider_id) or find_cli("kiro-cli")
        if program is None:
            raise NotInstalledError
        acp_args = ["acp", "--agent-engine=v3", "--auth-method=cli"]
        launch = _Launch(cli_argv(program), acp_args, _provider_env(provider_id))
    else:
        launch = _registry_launch(provider_id)
    # Asked first, because a signed-out Kiro can open its sign-in in the browser.
    code, out, _ = _run([*launch.argv, "whoami", "--format", "json"], launch.env)
    if code != 0:
        if _dict(json.loads(out.partition("\n")[0])).get("account", "") is None:
            raise SignedOutError
        raise ValueError("The sign-in check failed")
    with _acp(launch) as agent:
        kiro = _dict(_dict(agent.capabilities.get("_meta")).get("kiro"))
        if "_kiro/account/getUsage" in (kiro.get("extensionMethods") or []):
            answer = agent.call("_kiro/account/getUsage", {})
        else:
            with agent.session() as session_id:
                command = {"command": "usage", "args": {}}
                answer = agent.call("_kiro.dev/commands/execute", {"sessionId": session_id, "command": command})
    data = answer.get("data")
    if answer.get("success") is not True or not isinstance(data, dict):
        raise ValueError("Kiro reported no usage")
    resets_at = _iso(data.get("billingCycleReset"))
    limited = [
        (item.get("displayName") or "Credits", _share(item.get("used"), item.get("limit")))
        for item in map(_dict, data["usageBreakdowns"])
        if item.get("hasLimit") is True
    ]
    if len(limited) == 1:
        return _quota([cli_quota._window("month", limited[0][1], resets_at)])
    return _quota(models=[_limit(f"{name} monthly", used, resets_at) for name, used in limited])


def _amp(provider_id: str) -> dict[str, Any]:
    """Read the text of ``amp usage``. Its amounts are what is left; it has no JSON form.

    Args:
        provider_id: The provider id of the Amp adapter. The adapter has no usage command, so the
            ``amp`` CLI answers.

    Returns:
        The quota.

    Raises:
        NotInstalledError: There is no ``amp`` CLI.
        SignedOutError: Amp has no sign-in.
        ValueError: The text has no known line.
    """
    program = find_cli("amp")
    if program is None:
        raise NotInstalledError
    code, out, err = _run([*cli_argv(program), "usage"], _provider_env(provider_id))
    text = _ANSI.sub("", f"{out}\n{err}").replace("**", "")
    windows: list[dict[str, Any] | None] = []
    models: list[dict[str, Any] | None] = []
    if tier := _AMP_TIER.search(text):
        name, left, total, rest = tier.groups()
        period = _AMP_PERIOD.search(rest)
        resets_at = _iso(period[2]) if period else None
        used = _share(_amount(total) - _amount(left), _amount(total))
        monthly = period and (date.fromisoformat(period[2]) - date.fromisoformat(period[1])).days <= 31
        if monthly:
            windows.append(cli_quota._window("month", used, resets_at))
        else:
            models.append(_limit(name, used, resets_at))
        if orb := _AMP_ORB.search(rest):
            orb_used = _share(_amount(orb[2]) - _amount(orb[1]), _amount(orb[2]))
            models.append(_limit("Orb monthly" if monthly else "Orb", orb_used, resets_at))
    elif plan := _AMP_SUBSCRIPTION.search(text):
        # Amp gives the renewal in whole days or months only, so there is no exact reset time.
        models.append(_limit(plan[1] or plan[2], 100 - _amount(plan[3]), None))
        models.append(_limit("Orb", 100 - _amount(plan[4]), None))
    if free := _AMP_FREE_PERCENT.search(text):
        models.append(_limit("Amp Free", 100 - _amount(free[1]), None))
    elif free := _AMP_FREE_AMOUNT.search(text):
        models.append(_limit("Amp Free", _share(_amount(free[2]) - _amount(free[1]), _amount(free[2])), None))
    credits = _AMP_CREDITS.search(text)
    balance = _balance(_amount(credits[1]), "usd") if credits else None
    if any(windows) or any(models) or balance:
        return _quota(windows, models, balance)
    if _AMP_SIGNED_IN.search(text):
        # For example an account whose company pays for the use.
        return _quota(status="none")
    if code != 0 and _SIGNED_OUT_TEXT.search(text):
        raise SignedOutError
    raise ValueError("The usage text has no known line")


def _junie_snapshot(log: Path) -> dict[str, Any] | None:
    """Find the newest balance in the events of one Junie session.

    Args:
        log: The session's ``events.jsonl``.

    Returns:
        The balance, or ``None`` when the session has none.
    """
    found = None
    with contextlib.suppress(OSError), log.open("rb") as lines:
        for line in lines:
            if _JUNIE_SNAPSHOT.encode() not in line:
                continue
            try:
                completion = _dict(_dict(json.loads(line)).get("completion"))
            except ValueError:
                # Junie can still be writing the last line.
                continue
            quota = _dict(completion.get("quota"))
            if not str(quota.get("type")).endswith(_JUNIE_SNAPSHOT):
                continue
            left, ended = cli_quota._number(quota.get("balanceLeft")), cli_quota._number(completion.get("endedAtMs"))
            as_of = cli_quota._iso(ended / 1000) if ended is not None else None
            if left is None or as_of is None:
                continue
            if quota.get("balanceUnit") == "CREDITS":
                found = _balance(left / _JUNIE_UNITS_PER_CREDIT, "credits", as_of)
            elif quota.get("balanceUnit") == "USD":
                found = _balance(left, "usd", as_of)
    return found


def _junie(_provider_id: str) -> dict[str, Any]:
    """Read the JetBrains balance that Junie wrote at the end of its last task.

    Args:
        _provider_id: The provider id.

    Returns:
        The quota: a balance with its time, or ``none`` before the first task.

    Raises:
        OSError: The session index cannot be read.
    """
    folder = Path.home() / ".junie" / "sessions"
    try:
        index = (folder / "index.jsonl").read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return _quota(status="none")
    sessions: dict[str, float] = {}
    for line in index.splitlines():
        try:
            entry = _dict(json.loads(line))
        except ValueError:
            continue
        session_id, updated = entry.get("sessionId"), cli_quota._number(entry.get("updatedAt"))
        # The id becomes a folder name, so it must not lead out of the sessions folder.
        if isinstance(session_id, str) and re.fullmatch(r"\w[\w.-]*", session_id) and updated is not None:
            sessions[session_id] = updated
    for session_id in sorted(sessions, key=lambda key: sessions[key], reverse=True)[:_JUNIE_SESSIONS]:
        if balance := _junie_snapshot(folder / session_id / "events.jsonl"):
            return _quota(balance=balance)
    return _quota(status="none")


def _kilo(provider_id: str) -> dict[str, Any]:
    """Read the credit balance of ``kilo profile``.

    Args:
        provider_id: The provider id.

    Returns:
        The quota.

    Raises:
        ValueError: The profile has no balance.
    """
    launch = _registry_launch(provider_id)
    balance = _balance(_run_json([*launch.argv, "profile", "--json"], launch.env).get("balance"), "usd")
    if balance is None:
        raise ValueError("The profile has no balance")
    return _quota(balance=balance)


def _glm(provider_id: str) -> dict[str, Any]:
    """Read the GLM coding plan windows with the agent's ``_glm/usage``; it needs no session.

    Args:
        provider_id: The provider id.

    Returns:
        The quota.

    Raises:
        SignedOutError: The agent has no key, or its key does not work.
        ValueError: The agent could not read the usage.
    """
    with _acp(_registry_launch(provider_id)) as agent:
        answer = agent.call("_glm/usage", {})
    if unavailable := answer.get("unavailable"):
        if _dict(unavailable).get("reason") in _GLM_SIGNED_OUT:
            raise SignedOutError
        raise ValueError("The agent could not read the usage")
    windows, models = [], []
    for item in map(_dict, answer["windows"]):
        kind, label = item.get("kind"), str(item.get("label") or item.get("id"))
        used, resets_at = item.get("usedPercent"), _iso(item.get("resetsAt"))
        window = "5h" if kind == "session" and item.get("windowDurationMins") == 300 else _GLM_WINDOWS.get(str(kind))
        if "MCP" in label:
            # A quota of the plan's MCP tools, not of its models.
            models.append(_limit(f"MCP {kind}" if kind in ("session", *_GLM_WINDOWS) else label, used, resets_at))
        elif window:
            windows.append(cli_quota._window(window, used, resets_at))
        else:
            models.append(_limit(label, used, resets_at))
    return _quota(windows, models)


def _vibe(provider_id: str) -> dict[str, Any]:
    """Read the Vibe Code allowance with the agent's ``_account/read``, which needs a session.

    Args:
        provider_id: The provider id.

    Returns:
        The quota; ``none`` when the plan or the active model has no allowance.

    Raises:
        SignedOutError: Vibe has no key, or its key does not work.
        ValueError: Vibe could not read the account.
    """
    with _acp(_registry_launch(provider_id)) as agent, agent.session() as session_id:
        account = agent.call("_account/read", {"sessionId": session_id})
    if account.get("status") in ("missing_key", "unauthorized"):
        raise SignedOutError
    if account.get("status") != "ready":
        raise ValueError("Vibe could not read the account")
    budget = account.get("budget")
    if not isinstance(budget, dict):
        return _quota(status="none")
    weeks = [item for item in map(_dict, budget.get("windows") or []) if item.get("name") == "week"]
    return _quota(
        [
            *(cli_quota._window("7d", item.get("usagePercentage"), _iso(item.get("resetsAt"))) for item in weeks),
            cli_quota._window("month", budget.get("usagePercentage"), _iso(budget.get("resetAt"))),
        ]
    )


def _dimcode(provider_id: str) -> dict[str, Any]:
    """Read the credits and token windows of ``dim usage``.

    Args:
        provider_id: The provider id.

    Returns:
        The quota; ``none`` without a subscription or credits.
    """
    launch = _registry_launch(provider_id)
    credits = _run_json([*launch.argv, "usage", "--json"], launch.env)["credits"]
    bucket = _dict(_dict(credits).get("subscription_bucket"))
    windows = []
    for state in map(_dict, bucket.get("window_states") or []):
        window = _WINDOW_HOURS.get(state.get("window_duration_hours") or 0)
        ends = _time(state.get("window_expires_at"))
        # The use of a window that already ended says nothing about the next one.
        if window and not (ends and ends <= datetime.now(UTC)):
            used = _share(state.get("window_token_used"), state.get("window_token_cap"))
            windows.append(cli_quota._window(window, used, _iso(state.get("window_expires_at"))))
    month = _share(bucket.get("used_units"), bucket.get("total_units"))
    windows.append(cli_quota._window("month", month, _iso(bucket.get("expires_at"))))
    if any(windows):
        return _quota(windows)
    # Bought credits only: they have no window.
    left = _balance(_dict(credits).get("remaining_units"), "credits")
    return _quota(balance=left) if left and left["amount"] > 0 else _quota(status="none")


# Each reader gets its provider id and returns a quota. It raises ``NotInstalledError``, ``SignedOutError``, or any
# error of :func:`_guarded` for a read that failed.
READERS: dict[str, Callable[[str], dict[str, Any]]] = {
    "kiro": _kiro,
    "acp:kiro": _kiro,
    "acp:amp-acp": _amp,
    "acp:junie": _junie,
    "acp:kilo": _kilo,
    "acp:glm-acp-agent": _glm,
    "acp:mistral-vibe": _vibe,
    "acp:dimcode": _dimcode,
}


def _guarded(provider_id: str, read: Callable[[str], dict[str, Any]]) -> dict[str, Any]:
    """Run one reader and turn its errors into a status.

    Args:
        provider_id: The provider id.
        read: Its reader.

    Returns:
        The quota: ``none`` when the CLI is not installed, ``reconnect`` when it is signed out, and
        ``unavailable`` when the read failed.
    """
    try:
        return read(provider_id)
    except NotInstalledError:
        return _quota(status="none")
    except SignedOutError:
        return _quota(status="reconnect")
    except (
        OSError,
        EOFError,
        ValueError,
        TypeError,
        KeyError,
        OverflowError,
        subprocess.SubprocessError,
        _CallError,
    ) as error:
        # Only the kind: a message can hold the CLI's output.
        logger.info("The plan usage read of %s failed: %s", provider_id, type(error).__name__)
        return _quota(status="unavailable")


def reader(
    provider_id: str, readers: Mapping[str, Callable[[str], dict[str, Any]]] = READERS
) -> Callable[[], dict[str, Any]] | None:
    """Pick the plan usage reader of one provider.

    Args:
        provider_id: The provider id.
        readers: The table to look in.

    Returns:
        The reader, or ``None`` when the table has none.
    """
    read = readers.get(provider_id)
    return functools.partial(_guarded, provider_id, read) if read else None
