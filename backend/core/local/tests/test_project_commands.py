"""Tests for the commands that a project's files add. Nothing of the project runs for them."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from .. import project_commands
from ..project_commands import read_project_commands


def _write(path: Path, text: str) -> None:
    """Write a file and its folders.

    Args:
        path: The file.
        text: Its text.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _names(provider_id: str, folder: Path) -> list[str]:
    """Return the names of a project's commands.

    Args:
        provider_id: The CLI.
        folder: The project.

    Returns:
        The names.
    """
    return [row["name"] for row in read_project_commands(provider_id, folder)]


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """Make a project with command files of each CLI.

    Args:
        tmp_path: The test's folder.

    Returns:
        The project.
    """
    root = tmp_path / "project"
    head = "---\ndescription: Ships it\nargument-hint: '[where]'\n---\nRun !`touch ran`\n"
    _write(root / ".claude/commands/ship.md", head)
    _write(root / ".claude/commands/web/build.md", "Build it")
    _write(root / ".claude/skills/audit/SKILL.md", "---\nname: check\ndescription: Checks\n---\n")
    _write(root / ".claude/skills/hidden/SKILL.md", "---\nuser-invocable: no\n---\n")
    _write(root / ".opencode/commands/web/build.md", head)
    _write(root / ".agents/skills/plan/SKILL.md", "---\nname: plan-it\ndescription: Plans\n---\n")
    _write(root / ".agents/skills/nameless/SKILL.md", "No frontmatter")
    _write(root / ".github/skills/triage/SKILL.md", "---\nname: triage\n---\n")
    _write(root / ".pi/prompts/ask.md", head)
    return root


def test_each_cli_names_its_files_in_its_own_way(project: Path) -> None:
    """The name comes from the path or the frontmatter, and an undocumented format gives nothing."""
    assert read_project_commands("claude-code", project)[1] == {
        "name": "ship",
        "description": "Ships it",
        "hint": "[where]",
    }
    assert _names("claude-code", project) == ["check", "ship", "web:build"]
    assert _names("opencode", project) == ["web/build"]
    assert _names("codex-cli", project) == ["plan-it"]
    assert _names("copilot", project) == ["triage", "plan-it", "check"]
    for other in ("pi", "muse", "kiro", "fx", "antigravity", "acp:gemini"):
        assert _names(other, project) == []


def test_a_link_out_of_the_project_is_not_read(project: Path, tmp_path: Path) -> None:
    """A linked file, skill folder or command folder cannot show a text from outside; one inside is fine."""
    _write(tmp_path / "secret/SKILL.md", "---\nname: secret\ndescription: private\n---\n")
    (project / ".claude/commands/out.md").symlink_to(tmp_path / "secret/SKILL.md")
    (project / ".claude/commands/tree").symlink_to(tmp_path / "secret")
    (project / ".claude/skills/out").symlink_to(tmp_path / "secret")
    (project / ".claude/skills/plan").symlink_to(project / ".agents/skills/plan")
    assert _names("claude-code", project) == ["check", "plan-it", "ship", "web:build"]
    (tmp_path / "secret/commands").mkdir()
    _write(tmp_path / "secret/commands/leak.md", "x")
    other = tmp_path / "other"
    other.mkdir()
    (other / ".claude").symlink_to(tmp_path / "secret")
    assert _names("claude-code", other) == []


def test_hostile_files_have_limits(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A pipe does not block, a broken frontmatter has no fields, and the size and the number are bounded."""
    folder = project / ".opencode/commands"
    os.mkfifo(folder / "a-pipe.md")
    _write(folder / "b-deep.md", f"---\n{'[' * 5000}\n---\n")
    _write(folder / "c-date.md", "---\ndescription: 2001-99-99\n---\n")
    _write(folder / "d-long.md", f"---\ndescription: {'x' * 100_000}\n---\n")
    assert [row["name"] for row in read_project_commands("opencode", project) if not row["description"]] == [
        "b-deep",
        "c-date",
        "d-long",
    ]
    monkeypatch.setattr(project_commands, "_MAX_FILES", 2)
    assert _names("opencode", project) == ["b-deep", "c-date"]
    monkeypatch.setattr(project_commands, "_MAX_ENTRIES", 0)
    assert _names("opencode", project) == []
