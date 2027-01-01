"""A stand-in for ``wsl.exe``: it runs the commands on this computer, as if this were the Linux system."""

from __future__ import annotations

import os
import shlex
import sys
from pathlib import Path

import pytest

from ...config import settings
from .. import wsl_engine

DISTRO = "Ubuntu"
# It knows one Linux system. It notes its arguments, and a file named ``broken`` makes it fail.
_WSL = """#!/bin/sh
here=$(dirname "$0")
printf '%s\\n' "$*" >> "$here/calls"
[ -e "$here/broken" ] && exit 1
[ "$1 $2" = "-d {distro}" ] || exit 1
while [ "$1" != --exec ]; do shift; done
shift
exec "$@"
"""
# It shows the file with the name of the key, as ``Policies``, and fails without that file.
_REGISTRY = r"""#!/bin/sh
exec cat "$(dirname "$0")/registry/${2##*\\}"
"""


def turn_on(monkeypatch: pytest.MonkeyPatch, folder: Path) -> Path:
    """Put the engine in the stand-in Linux system.

    Args:
        monkeypatch: Pytest's patcher.
        folder: An existing folder for the stand-in and for the home folder.

    Returns:
        The home folder. The stand-in and its ``calls`` are beside it.
    """
    home, root = folder / "home", folder / "runtime"
    (home / ".skynet" / "engine").mkdir(parents=True)
    root.mkdir()
    wsl = folder / "wsl.exe"
    wsl.write_text(_WSL.format(distro=DISTRO))
    wsl.chmod(0o755)
    node = root / "node"
    node.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n')
    node.chmod(0o755)
    fake = Path(__file__).parents[1] / "t3" / "tests" / "fake_engine.py"
    (root / "engine.mjs").write_text(fake.read_text())
    registry = folder / "reg.exe"
    registry.write_text(_REGISTRY)
    registry.chmod(0o755)
    (folder / "registry").mkdir()
    (folder / "registry" / "Policies").touch()
    monkeypatch.setattr(wsl_engine, "_REGISTRY", str(registry))
    monkeypatch.setattr(wsl_engine, "_POLICY_FILE", str(folder / "policy.json"))
    for name, value in {
        "exe": str(wsl),
        "distro": DISTRO,
        "root": str(root),
        "home": str(home),
        "data": str(home / ".skynet" / "engine"),
        "path": os.environ["PATH"],
    }.items():
        monkeypatch.setattr(settings, f"engine_wsl_{name}", value)
    return home
