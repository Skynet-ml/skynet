"""The machine image of a web chat names every tool, and only a set image replaces the default machine (SKY-1406)."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

from core.config import settings
from core.service_gateway.agents import attachment_sandbox

_FOLDER = Path(__file__).resolve().parents[3] / "chat-sandbox"
_CHECK = _FOLDER / "check-tools"
# The table in the issue: what each chat has without an install.
_TOOLS = [
    "python",
    "pip",
    "poetry",
    "uv",
    "black",
    "mypy",
    "pytest",
    "ruff",
    "node 22",
    "node 24",
    "npm",
    "yarn",
    "pnpm",
    "bun",
    "eslint",
    "prettier",
    "chrome",
    "chromedriver",
    "ruby",
    "php",
    "java 21",
    "maven",
    "gradle",
    "go",
    "rust",
    "gcc",
    "clang",
    "cmake",
    "ninja",
    "conan",
    "postgresql 16",
    "redis 7",
    "docker",
    "docker compose",
    "git",
    "gh",
    "jq",
    "yq",
    "ripgrep",
    "tmux",
    "vim",
    "nano",
]
# These two have a fixed path, which no folder of fakes can stand in for.
_FIXED_PATH = {"node 24", "postgresql 16"}


def _commands() -> dict[str, str]:
    """Read the tools of the check.

    Returns:
        The version command of each tool.
    """
    table = _CHECK.read_text().split("<<'TOOLS'\n")[1].split("\nTOOLS\n")[0]
    return dict(line.split("|", 1) for line in table.splitlines())


def _run(fakes: Path) -> tuple[int, set[str]]:
    """Run the check against fake programs only.

    Args:
        fakes: The folder of the programs.

    Returns:
        The exit code and the tools that failed.
    """
    done = subprocess.run(
        ["/bin/bash", str(_CHECK)], env={"PATH": str(fakes)}, capture_output=True, text=True, timeout=60, check=False
    )
    return done.returncode, set(re.findall(r"^FAILED ([^:]+):", done.stdout, re.MULTILINE))


@pytest.fixture
def fakes(tmp_path: Path) -> Path:
    """Make a fake of each program that the check runs.

    Args:
        tmp_path: The folder of the fakes.

    Returns:
        The folder.
    """
    for command in _commands().values():
        program = tmp_path / command.split()[0].rsplit("/", 1)[-1]
        program.write_text("#!/bin/sh\necho 'Python 3.12 \"21.0 v=7.0'\n")
    (tmp_path / "node").write_text("#!/bin/sh\necho v22.1.0\n")
    (tmp_path / "timeout").write_text('#!/bin/sh\nshift\nexec "$@"\n')
    for real in ("/bin/bash", "/usr/bin/grep"):
        (tmp_path / Path(real).name).symlink_to(real)
    for program in tmp_path.iterdir():
        if not program.is_symlink():
            program.chmod(0o755)
    return tmp_path


def test_the_check_names_every_tool_of_the_issue() -> None:
    """The image build fails without one of these tools, because it runs this check."""
    assert set(_TOOLS) - set(_commands()) == set()
    assert (_FOLDER / "Dockerfile").read_text().rstrip().endswith("RUN check-tools")


def test_apt_uses_https_in_the_image() -> None:
    """Limited blocks plain HTTP, so the image's own package list must not use it (SKY-1408)."""
    text = (_FOLDER / "Dockerfile").read_text()
    rewrite = text.index("sed -i 's|http://|https://|' /etc/apt/sources.list.d/ubuntu.sources")
    assert text.index("ca-certificates") < rewrite < text.index("COPY --chmod=0755 check-tools")


def test_the_check_fails_for_each_missing_tool(fakes: Path) -> None:
    """One missing or wrong program is enough to refuse the image."""
    assert _run(fakes) == (1, _FIXED_PATH)

    (fakes / "poetry").unlink()
    (fakes / "node").write_text("#!/bin/sh\necho v20.0.0\n")

    assert _run(fakes) == (1, _FIXED_PATH | {"poetry", "node 22"})


def test_the_image_takes_only_pinned_downloads() -> None:
    """A changed download breaks the build instead of reaching a user's machine."""
    text = (_FOLDER / "Dockerfile").read_text()

    assert re.findall(r"^FROM .*$", text, re.MULTILINE) == re.findall(
        r"^FROM .*@sha256:[0-9a-f]{64}$", text, re.MULTILINE
    )
    downloads = re.findall(r"https://\S+(?:\.zip|\.gz|\.xz|amd64)\b", text)
    assert len(downloads) == 8
    assert len(re.findall(r"\b[0-9a-f]{64}\b", text)) == len(downloads) + 1


@pytest.mark.parametrize("image", [None, "registry.example/chat@sha256:" + "a" * 64])
def test_a_chat_uses_its_own_machine_only_when_the_server_has_one(
    monkeypatch: pytest.MonkeyPatch, image: str | None
) -> None:
    """Without the setting, a chat keeps the machine that it had before."""
    monkeypatch.setattr(settings, "chat_sandbox_image", image)

    env = attachment_sandbox._vercel_environment("chat")

    assert env.spec.image == image
    assert attachment_sandbox.chat_machine_image() == (image or settings.vercel_sandbox_image)
