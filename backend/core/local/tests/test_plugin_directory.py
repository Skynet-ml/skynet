"""Tests for the directory of the plugins that the CLIs' marketplaces offer."""

from __future__ import annotations

from pathlib import Path

import pytest

from .. import installed_plugins, plugin_directory
from .plugin_home import PluginHome, make_plugin_home, write


@pytest.fixture
def fake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> PluginHome:
    """Give a fake home folder with no plugins.

    Args:
        tmp_path: Temp folder.
        monkeypatch: Pytest fixture.

    Returns:
        The fake home.
    """
    return make_plugin_home(tmp_path / "home", monkeypatch)


def test_one_name_in_two_clis_is_one_row(fake: PluginHome) -> None:
    """The row joins the offers; an installed offer is not in it."""
    fake.add_marketplace([{"name": "Acme", "description": "For acme.", "homepage": "https://acme.com"}, {"name": "b"}])
    fake.add_codex_marketplace([{"name": "acme", "category": "Work"}])

    rows = plugin_directory.summaries(plugin_directory.directory())
    assert [(row["id"], [offer["cli"] for offer in row["offers"]]) for row in rows] == [
        ("acme", ["Claude Code", "Codex"]),
        ("b", ["Claude Code"]),
    ]
    assert (rows[0]["description"], rows[0]["category"], rows[0]["homepage"]) == (
        "For acme.",
        "Work",
        "https://acme.com",
    )

    fake.add_claude("Acme")
    assert [offer.cli for offer in plugin_directory.directory()["acme"]] == ["Codex"]


def test_a_missing_cli_has_no_offers(fake: PluginHome, monkeypatch: pytest.MonkeyPatch) -> None:
    """An install needs the CLI, so its marketplaces are not in the directory."""
    fake.add_marketplace([{"name": "a"}])
    fake.add_codex_marketplace([{"name": "b"}])
    monkeypatch.setattr(installed_plugins, "find_program", lambda binary: "/fake/codex" if binary == "codex" else None)

    assert list(plugin_directory.directory()) == ["b"]


def test_codex_rules_and_bad_names_leave_an_entry_out(fake: PluginHome) -> None:
    """A plugin that Codex may not install, or whose name is an option or a path, is not offered."""
    entries = [
        {"name": "hidden", "policy": {"installation": "NOT_AVAILABLE"}},
        {"name": "other", "policy": {"products": ["CHATGPT"]}},
        {"name": "fine", "policy": {"products": ["CODEX"]}},
        {"name": "--all"},
        {"name": "../up"},
        {"name": 3},
        "text",
    ]
    fake.add_codex_marketplace(entries)
    fake.add_marketplace([entry for entry in entries[3:6] if isinstance(entry, dict)])

    assert list(plugin_directory.directory()) == ["fine"]


@pytest.mark.parametrize(
    "homepage", ["javascript:alert(1)", "http://acme.com", "https://acme.com@evil.test", "https://[bad", 3]
)
def test_only_a_plain_https_page_goes_to_the_screen(fake: PluginHome, homepage: object) -> None:
    """The screen makes a link of the page, so another address is dropped."""
    fake.add_marketplace([{"name": "a", "homepage": homepage}])

    assert plugin_directory.summaries(plugin_directory.directory())[0]["homepage"] is None


def test_an_entry_cannot_name_a_folder_outside_its_marketplace(fake: PluginHome, tmp_path: Path) -> None:
    """The manifest of another folder is not read."""
    write(tmp_path / "out" / ".claude-plugin" / "plugin.json", {"description": "private"})
    folder = fake.add_marketplace([{"name": "a", "source": "../../../../../out"}, {"name": "b", "source": "./link"}])
    (folder / "link").symlink_to(tmp_path / "out")

    assert [row["description"] for row in plugin_directory.summaries(plugin_directory.directory())] == ["", ""]


def test_an_install_runs_one_command_for_each_offer(fake: PluginHome) -> None:
    """The id comes from the marketplace, and the arguments are a list."""
    fake.add_marketplace([{"name": "acme"}])
    fake.add_codex_marketplace([{"name": "acme"}])
    ids = [offer.id for offer in plugin_directory.directory()["acme"]]

    plugin = plugin_directory.install("acme", ids)

    assert [copy.cli for copy in plugin.copies] == ["Claude Code", "Codex"]
    assert fake.commands == [
        ["claude", "plugin", "install", "acme@tools", "--scope", "user"],
        ["codex", "plugin", "add", "acme@openai"],
    ]


@pytest.mark.parametrize("extra", [["gone"], ["--help"]])
def test_an_unknown_offer_installs_nothing(fake: PluginHome, extra: list[str]) -> None:
    """One bad offer id stops the whole install before a command runs."""
    fake.add_marketplace([{"name": "acme"}])
    ids = [offer.id for offer in plugin_directory.directory()["acme"]]

    for entry_id, offer_ids in (("acme", [*ids, *extra]), ("other", ids), ("acme", [])):
        with pytest.raises(LookupError):
            plugin_directory.install(entry_id, offer_ids)
    assert fake.commands == []


def test_an_install_that_changes_nothing_is_a_failure(fake: PluginHome) -> None:
    """The files decide, not the command."""
    fake.add_marketplace([{"name": "acme"}])
    fake.broken = True

    with pytest.raises(OSError):
        plugin_directory.install("acme", [plugin_directory.directory()["acme"][0].id])


@pytest.mark.parametrize("source", ["acme/tools", "https://git.acme.com/team/tools.git", " acme/tools.x "])
@pytest.mark.parametrize("slug", ["claude-code", "codex-cli"])
def test_a_marketplace_is_added(fake: PluginHome, source: str, slug: str) -> None:
    """The CLI gets the address as one argument."""
    plugin_directory.add_marketplace(source, slug)

    binary = "claude" if slug == "claude-code" else "codex"
    assert fake.commands == [[binary, "plugin", "marketplace", "add", source.strip()]]


@pytest.mark.parametrize(
    "source",
    [
        "",
        "--help",
        "-x/y",
        "acme/--x --y",
        "../secret",
        "./tools",
        "/etc/passwd",
        "~/tools",
        "file:///etc",
        "http://acme.com/tools",
        "git@github.com:acme/tools",
        "ssh://git@acme.com/tools",
        "ext::sh -c id",
        "https://user:pass@acme.com/tools",
        "https://acme.com/tools?token=1",
        "https://acme.com/tools#x",
        "https://acme.com/tools\n--x",
        "acme/tools;id",
    ],
)
def test_another_source_never_reaches_a_cli(fake: PluginHome, source: str) -> None:
    """A path, an ssh address, a sign-in or an option is refused before a command runs."""
    with pytest.raises(PermissionError):
        plugin_directory.add_marketplace(source, "claude-code")
    assert fake.commands == []


def test_a_marketplace_that_a_cli_refuses_is_a_failure(fake: PluginHome) -> None:
    """The same list with a failed command is no success; the same list with a good one is."""
    fake.add_marketplace([], "added")
    plugin_directory.add_marketplace("acme/tools", "claude-code")

    fake.broken = True
    with pytest.raises(OSError):
        plugin_directory.add_marketplace("acme/tools", "claude-code")
