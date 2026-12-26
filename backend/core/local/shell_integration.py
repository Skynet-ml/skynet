"""Prompt marks for the Mac app's Terminal tab, so Skynet knows when the shell waits and runs.

zsh and bash load the user's own startup files, then add two hooks. One prints a mark when
the prompt shows (with the last exit code). The other prints a mark when a command starts.
Each mark carries a random nonce that only the shell knows (the variable is not exported),
so a program's output cannot fake one. Other shells run with no hooks; the caller then
asks ``ps`` whether a command holds the terminal.

On Windows, PowerShell gets the same two marks: one from a wrapper around the user's ``prompt``,
and one from a wrapper around the function that reads a line (the method of VS Code). ``cmd.exe``
has no hooks.

The hooks also make the environment name (``(base)``) and the folder in the user's own prompt
bold. The prompt goes back to the user's text while a command runs, because ``conda activate``
and Python virtual environments read and change it.
"""

from __future__ import annotations

import functools
import ntpath
import os
import re
import secrets
import shutil
import tempfile
from pathlib import Path

from core.platform_compat import IS_WINDOWS

# ``ESC ] 6973 ; <nonce> ; P ; <exit code> BEL`` at a prompt, ``... ; C BEL`` at a command start.
_MARK = re.compile(r"\x1b\]6973;([0-9a-f]{32});(P;(-?\d+)|C)\x07")
_MARK_START = "\x1b]6973;"
_NONCE_ENV = "SKYNET_TERM_NONCE"
_USER_ZDOTDIR_ENV = "SKYNET_USER_ZDOTDIR"

_PROMPT = r"""printf '\033]6973;%s;P;%s\007' "$__sk_nonce" "$1" """
_START = r"""printf '\033]6973;%s;C\007' "$__sk_nonce" """

# Each zsh file loads the user's file of the same name from the user's ZDOTDIR, then points
# ZDOTDIR back here, so zsh reads our next file. ``.zlogin`` comes last and restores it.
# ``/etc/zshrc`` runs while ZDOTDIR points here and can set HISTFILE from it; point the
# history back at the user's folder, so the tab keeps the user's history.
_ZSH_LOAD = """\
ZDOTDIR=${{{env}:-$HOME}}
[[ $HISTFILE == {here}/* ]] && HISTFILE=$ZDOTDIR/.zsh_history
[[ -f "$ZDOTDIR/{name}" ]] && builtin source "$ZDOTDIR/{name}"
{env}=$ZDOTDIR
ZDOTDIR={here}
"""
# ``22`` ends only bold, so the prompt's colors stay. A prompt with code (``${``) or a date in it
# can use ``%d`` or ``%c`` for something else, so its folder stays as it is. A prompt that sets the
# window title (``ESC ]``) stays as it is, because bold marks inside the title would end it early.
_ZSH_BOLD = r"""__sk_bold() {
  emulate -L zsh; setopt extendedglob
  [[ -n $__sk_bolded && $PROMPT == "$__sk_bolded" ]] && return
  [[ $PROMPT == *('\e]'|'\033]'|$'\e]')* ]] && return
  __sk_plain=$PROMPT
  local on=$'%{\e[1m%}' off=$'%{\e[22m%}' p=$PROMPT
  local -a match mbegin mend
  [[ $p == *('%D{'|'$(date'|'${')* ]] || p=${p/(#b)(%(-|)[0-9]#[cC.~\/d])/$on$match[1]$off}
  [[ $p == (#b)((\([^\(\)]##\) ##)##)(*) ]] && p=$on$match[1]$off$match[3]
  __sk_bolded=$p
  PROMPT=$p
}
__sk_unbold() {
  [[ -n $__sk_bolded && $PROMPT == "$__sk_bolded" ]] && PROMPT=$__sk_plain
  __sk_bolded=
}
"""
_BASH_BOLD = r"""__sk_bold() {
  [ -n "$__sk_bolded" ] && [ "$PS1" = "$__sk_bolded" ] && return
  case "$PS1" in *'\e]'* | *'\033]'* | *$'\e]'*) return ;; esac
  __sk_plain=$PS1
  local on='\[\e[1m\]' off='\[\e[22m\]' p=$PS1 re='^((\([^()]*\) +)+)(.*)$'
  case "$p" in
    *'\w'*) p="${p%%'\w'*}$on\\w$off${p#*'\w'}" ;;
    *'\W'*) p="${p%%'\W'*}$on\\W$off${p#*'\W'}" ;;
  esac
  [[ $p =~ $re ]] && p="$on${BASH_REMATCH[1]}$off${BASH_REMATCH[3]}"
  __sk_bolded=$p
  PS1=$p
}
__sk_unbold() {
  if [ -n "$__sk_bolded" ] && [ "$PS1" = "$__sk_bolded" ]; then PS1=$__sk_plain; fi
  __sk_bolded=
}
"""

_ZSH_HOOKS = f"""\
__sk_nonce=${_NONCE_ENV}
unset {_NONCE_ENV}
__sk_precmd() {{ {_PROMPT.replace('"$1"', '"$?"')}; }}
__sk_preexec() {{ {_START}; __sk_unbold; }}
{_ZSH_BOLD}
precmd_functions=(__sk_precmd $precmd_functions __sk_bold)
preexec_functions+=(__sk_preexec)
"""
_ZSH_LOGIN = f"""\
ZDOTDIR=${{{_USER_ZDOTDIR_ENV}:-$HOME}}
unset {_USER_ZDOTDIR_ENV}
[[ -f "$ZDOTDIR/.zlogin" ]] && builtin source "$ZDOTDIR/.zlogin"
"""

# bash reads no login files with ``--rcfile``, so the rc file loads them as a login shell would.
# The DEBUG trap marks the first command after the prompt; the prompt hook runs first (so it
# sees the command's exit code) and the arm runs last. A DEBUG trap from the user's files
# (bash-preexec, starship, atuin) still runs first, with ``$_`` as it was.
_BASH_RC = f"""\
[ -r /etc/profile ] && . /etc/profile
for __sk_f in ~/.bash_profile ~/.bash_login ~/.profile; do
  if [ -r "$__sk_f" ]; then . "$__sk_f"; break; fi
done
unset __sk_f
__sk_nonce=${_NONCE_ENV}
unset {_NONCE_ENV}
__sk_armed=
__sk_prompt() {{ local s=$?; __sk_armed=; {_PROMPT.replace('"$1"', '"$s"')}; }}
__sk_arm() {{ __sk_armed=1; }}
{_BASH_BOLD}
__sk_prev_trap() {{ __sk_prev=${{3-}}; }}
eval "__sk_prev_trap $(trap -p DEBUG)"
unset -f __sk_prev_trap
__sk_debug() {{
  if [ -n "$__sk_prev" ]; then : "$1"; eval "$__sk_prev"; fi
  [ -n "$__sk_armed" ] || return 0
  case "$BASH_COMMAND" in __sk_prompt*|__sk_arm*) return 0 ;; esac
  __sk_armed=
  {_START}
  __sk_unbold
}}
trap '__sk_debug "$_"' DEBUG
PROMPT_COMMAND="__sk_prompt${{PROMPT_COMMAND:+; $PROMPT_COMMAND}}; __sk_bold; __sk_arm"
"""

# The setup runs after the user's profile, as one ``-Command`` argument: no double quotes and no newlines.
# Windows PowerShell 5.1 must run it too. Without PSReadLine there is no function to wrap; then no mark
# shows, and the agent does not type into a shell that it cannot follow.
# The ``Write-Error`` gives the user's prompt the ``$?`` of the last command again.
_POWERSHELL_UTF8 = (
    "[Console]::InputEncoding=[Console]::OutputEncoding=$OutputEncoding=New-Object System.Text.UTF8Encoding $false"
)
_POWERSHELL_SETUP = (
    f"{_POWERSHELL_UTF8}; "
    f"$global:__sk_nonce=$env:{_NONCE_ENV}; Remove-Item Env:{_NONCE_ENV}; "
    "if(Test-Path Function:PSConsoleHostReadLine){ "
    "$global:__sk_prompt=$function:prompt; $global:__sk_read=$function:PSConsoleHostReadLine; "
    "function global:prompt{ $ok=$global:?; $code=$global:LASTEXITCODE; "
    "if($ok){$code=0}elseif(-not $code){$code=1}; "
    "[Console]::Write(('{0}]6973;{1};P;{2}{3}' -f [char]27,$global:__sk_nonce,$code,[char]7)); "
    "if(-not $ok){Write-Error 'failed' -ErrorAction Ignore}; & $global:__sk_prompt }; "
    "function global:PSConsoleHostReadLine{ $line=& $global:__sk_read; "
    "if(([string]$line).Trim()){[Console]::Write(('{0}]6973;{1};C{2}' -f [char]27,$global:__sk_nonce,[char]7))}; "
    "$line } }"
)


@functools.cache
def _folder() -> Path:
    """Write the hook files once for this process, in a new private temp folder.

    Returns:
        The folder, with ``zsh/`` (ZDOTDIR files) and ``bash/rc``.
    """
    root = Path(tempfile.mkdtemp(prefix="skynet-shell-"))
    zsh = root / "zsh"
    zsh.mkdir()
    for name in (".zshenv", ".zprofile", ".zshrc"):
        text = _ZSH_LOAD.format(env=_USER_ZDOTDIR_ENV, name=name, here=_quote(str(zsh)))
        (zsh / name).write_text(text + (_ZSH_HOOKS if name == ".zshrc" else ""))
    (zsh / ".zlogin").write_text(_ZSH_LOGIN)
    (root / "bash").mkdir()
    (root / "bash" / "rc").write_text(_BASH_RC)
    return root


def remove_folder() -> None:
    """Delete the hook files after the last shell stopped; the next shell writes new ones."""
    if _folder.cache_info().currsize:
        shutil.rmtree(_folder(), ignore_errors=True)
        _folder.cache_clear()


def _quote(text: str) -> str:
    """Quote a path for a shell script.

    Args:
        text: The path.

    Returns:
        The path in single quotes.
    """
    return "'" + text.replace("'", "'\\''") + "'"


def launch(shell: str, env: dict[str, str]) -> tuple[list[str], dict[str, str], str | None]:
    """Build the shell's command line and environment with the prompt hooks.

    Args:
        shell: The shell's path.
        env: The environment to start from.

    Returns:
        The argv, the environment and the nonce; the nonce is ``None`` for a shell with no hooks.
    """
    if IS_WINDOWS:
        if ntpath.basename(shell).lower() == "cmd.exe":
            return [shell, "/k", "chcp 65001 >nul"], env, None
        nonce = secrets.token_hex(16)
        return [shell, "-NoLogo", "-NoExit", "-Command", _POWERSHELL_SETUP], {**env, _NONCE_ENV: nonce}, nonce
    name = Path(shell).name
    if name not in {"zsh", "bash"}:
        return [shell, "-l"], env, None
    nonce = secrets.token_hex(16)
    env = {**env, _NONCE_ENV: nonce}
    if name == "bash":
        return [shell, "--rcfile", str(_folder() / "bash" / "rc"), "-i"], env, nonce
    user_zdotdir = env.get("ZDOTDIR") or os.environ.get("ZDOTDIR") or env.get("HOME") or str(Path.home())
    env = {**env, "ZDOTDIR": str(_folder() / "zsh"), _USER_ZDOTDIR_ENV: user_zdotdir}
    return [shell, "-l"], env, nonce


class MarkReader:
    """Find the prompt marks in a shell's output, also when a read splits a mark."""

    def __init__(self, nonce: str) -> None:
        """Set up a reader for one shell.

        Args:
            nonce: The shell's nonce; marks with another nonce are ignored.
        """
        self.nonce = nonce
        self.rest = ""

    def scan(self, text: str) -> list[tuple[str, int | None]]:
        """Return the marks in new output.

        Args:
            text: The new output.

        Returns:
            ``("P", exit code)`` for a prompt and ``("C", None)`` for a command start, in order.
        """
        buffer = self.rest + text
        found: list[tuple[str, int | None]] = []
        end = 0
        for match in _MARK.finditer(buffer):
            end = match.end()
            if match.group(1) != self.nonce:
                continue
            found.append(("P", int(match.group(3))) if match.group(3) is not None else ("C", None))
        tail = buffer[end:]
        start = tail.rfind(_MARK_START[:2])
        # Keep only a mark that may still be arriving.
        self.rest = tail[start:] if start != -1 and len(tail) - start < 64 else ""
        return found
