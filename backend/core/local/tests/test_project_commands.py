"""Tests for the commands that a project's files add. Nothing of the project runs for them."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from ...tests.windows_paths import make_junction, make_server_link, on_windows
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
    for other in ("pi", "muse", "kiro", "fx", "antigravity", "acp:kimi-code"):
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
    # Outside files that lead back into the project still give no name.
    (tmp_path / "secret/back.md").symlink_to(project / ".claude/commands/ship.md")
    (tmp_path / "secret/commands/back.md").symlink_to(project / ".claude/commands/ship.md")
    assert "tree:back" not in _names("claude-code", project)
    (project / ".opencode/command").symlink_to(tmp_path / "secret/commands")
    assert _names("opencode", project) == ["web/build"]
    other = tmp_path / "other"
    other.mkdir()
    (other / ".claude").symlink_to(tmp_path / "secret")
    assert _names("claude-code", other) == []
    _write(other / "docs/SKILL.md", "---\nname: docs\n---\n")
    (tmp_path / "secret/skills").mkdir()
    (tmp_path / "secret/skills/back").symlink_to(other / "docs")
    (other / ".agents").mkdir()
    (other / ".agents/skills").symlink_to(tmp_path / "secret/skills")
    assert _names("codex-cli", other) == []


def test_hostile_files_have_limits(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A pipe does not block, a broken frontmatter has no fields, and the size and the number are bounded."""
    folder = project / ".opencode/commands"
    os.mkfifo(folder / "a-pipe.md")
    _write(folder / "b-deep.md", f"---\ndescription: x\na: {'[' * 5000}\n---\n")
    _write(folder / "c-date.md", "---\ndescription: 2001-99-99\n---\n")
    _write(folder / "d-long.md", f"---\ndescription: {'x' * 100_000}\n---\n")
    assert [row["name"] for row in read_project_commands("opencode", project) if not row["description"]] == [
        "b-deep",
        "c-date",
        "d-long",
    ]
    monkeypatch.setattr(project_commands, "_MAX_FILES", 3)
    assert _names("opencode", project) == ["b-deep", "c-date"]
    monkeypatch.setattr(project_commands, "_MAX_ENTRIES", 0)
    assert _names("opencode", project) == []


def test_a_small_file_cannot_grow(project: Path) -> None:
    """An alias or a merge key is never expanded; the file loses its own texts, and the others keep theirs."""
    folder = project / ".opencode/commands"
    lists = "\n".join(f"a{n}: &a{n} [{', '.join([f'*a{n - 1}'] * 9)}]" for n in range(1, 40))
    merges = "\n".join(f"m{n}: &m{n} {{<<: [{', '.join([f'*m{n - 1}'] * 9)}]}}" for n in range(1, 40))
    _write(folder / "a-lists.md", f"---\na0: &a0 [x]\n{lists}\ndescription: x\n---\n")
    _write(folder / "b-merges.md", f"---\nm0: &m0 {{k: v}}\n{merges}\ndescription: x\n---\n")
    _write(folder / "c-merge.md", "---\nbase: &b {description: x}\n<<: *b\n---\n")
    _write(folder / "c-nested.md", f"---\ndescription: x\na: {'[' * 3000}{']' * 3000}\n---\n")
    _write(folder / "d-inline.md", "---\n<<: {description: hidden}\nargument-hint: [a, b]\n---\n")
    assert [(row["name"], row["description"], row["hint"]) for row in read_project_commands("opencode", project)] == [
        ("a-lists", None, None),
        ("b-merges", None, None),
        ("c-merge", None, None),
        ("c-nested", None, None),
        ("d-inline", None, "[a, b]"),
        ("web/build", "Ships it", "[where]"),
    ]


@pytest.mark.parametrize("value", ["12", "null", "2001-99-99", "{a: b}", "\n  - a", "\n  a: b"])
def test_a_value_that_is_no_text_is_left_out(project: Path, value: str) -> None:
    """A name or description of another kind counts as absent, so the folder names the skill."""
    _write(project / ".claude/skills/audit/SKILL.md", f"---\nname: {value}\ndescription: {value}\n---\n")
    assert read_project_commands("claude-code", project)[0] == {"name": "audit", "description": None, "hint": None}
    assert _names("claude-code", project) == ["audit", "ship", "web:build"]
    assert _names("copilot", project) == ["triage", "plan-it"]


@on_windows
def test_windows_reads_no_command_through_a_junction(tmp_path: Path) -> None:
    """Show no text from outside the project.

    Args:
        tmp_path: The scratch folder.
    """
    project = tmp_path / "app"
    for folder in (project / ".claude/commands", project / ".claude/skills", tmp_path / "secret"):
        folder.mkdir(parents=True)
    _write(project / ".claude/commands/ship.md", "x")
    _write(tmp_path / "secret/SKILL.md", "---\nname: secret\ndescription: private\n---\n")
    make_junction(project / ".claude/commands/tree", tmp_path / "secret")
    make_junction(project / ".claude/skills/out", tmp_path / "secret")
    assert _names("claude-code", project) == ["ship"]


@pytest.mark.windows
@pytest.mark.parametrize("link", [".claude", ".claude/commands", ".claude/commands/a.md", ".claude/skills"])
def test_a_link_to_a_server_is_not_followed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, link: str) -> None:
    """Show no command from a server, and do not look there.

    Args:
        tmp_path: The scratch folder.
        monkeypatch: Pytest's patcher.
        link: The path of the link in the project.
    """
    (tmp_path / link).parent.mkdir(parents=True, exist_ok=True)
    make_server_link(monkeypatch, tmp_path / link, project_commands)
    assert _names("claude-code", tmp_path) == []
