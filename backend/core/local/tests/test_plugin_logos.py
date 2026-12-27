"""Tests for the logo of a plugin: files on this computer first, then the maker's site."""

from __future__ import annotations

import base64
from pathlib import Path

import pytest

from .. import plugin_logos
from ..server_icons import IconSubject
from .plugin_home import PluginHome, make_plugin_home, write

SITE = b"site"


class Sites:
    """The icon search, which records what it would send to the network.

    Attributes:
        links: The links of each search.
        found: True when the search finds an icon.
    """

    def __init__(self) -> None:
        """Start with no search."""
        self.links: list[str] = []
        self.found = True

    def __call__(self, state_dir: Path, subject: IconSubject) -> str | None:
        """Stand in for ``find_icon``.

        Args:
            state_dir: Not used.
            subject: What to search.

        Returns:
            A data URL, or ``None``.
        """
        self.links += subject.links
        return f"data:image/png;base64,{base64.b64encode(SITE).decode()}" if self.found else None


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


@pytest.fixture
def sites(monkeypatch: pytest.MonkeyPatch) -> Sites:
    """Replace the search on the network.

    Args:
        monkeypatch: Pytest fixture.

    Returns:
        The fake search.
    """
    sites = Sites()
    monkeypatch.setattr(plugin_logos, "find_icon", sites)
    monkeypatch.setattr(plugin_logos, "named_subject", lambda name: None)
    return sites


def _logo(plugin_id: str = "acme", *, in_directory: bool = False, dark: bool = False) -> tuple[bytes, str] | None:
    """Ask for a logo.

    Args:
        plugin_id: The plugin.
        in_directory: Ask for the directory's logo.
        dark: Ask for the dark logo.

    Returns:
        The image and its type.
    """
    return plugin_logos.plugin_logo(plugin_id, state_dir=Path("unused"), in_directory=in_directory, dark=dark)


def test_the_manifest_wins_and_nothing_is_sent(fake: PluginHome, sites: Sites) -> None:
    """A file on this computer needs no search; a dark screen gets the dark file."""
    root = fake.add_codex(interface={"logo": "./a.png", "logoDark": "./b.svg", "websiteURL": "https://acme.com"})
    (root / "a.png").write_bytes(b"light")
    (root / "b.svg").write_bytes(b"dark")

    assert _logo() == (b"light", "image/png")
    assert _logo(dark=True) == (b"dark", "image/svg+xml")
    assert sites.links == []


def test_an_image_that_is_clearly_the_logo_is_next(fake: PluginHome, sites: Sites, tmp_path: Path) -> None:
    """A logo wins over an icon; another image and a link out of the folder do not count."""
    root = fake.add_claude()
    (tmp_path / "private.png").write_bytes(b"private")
    (root / "logo.png").symlink_to(tmp_path / "private.png")
    (root / "assets").mkdir()
    for name in ("screenshot.png", "catalogo.png", "icon.png", "acme-logo-dark.png"):
        (root / "assets" / name).write_bytes(name.encode())

    assert _logo() == (b"acme-logo-dark.png", "image/png")
    assert sites.links == []


def test_the_site_of_the_maker_is_last(fake: PluginHome, sites: Sites) -> None:
    """The search gets the hosts of the servers and the pages, with repositories at the end."""
    fake.add_claude(
        servers={"s": {"url": "https://mcp.acme.com/secret-path?key=1"}, "local": {"command": "x"}},
        homepage="https://acme.com",
        repository={"url": "https://github.com/acme/tools"},
        author={"url": "https://github.com/anthropics"},
    )

    assert _logo() == (SITE, "image/png")
    assert sites.links == ["https://mcp.acme.com", "https://acme.com", "https://github.com/acme/tools"]
    sites.found = False
    assert _logo() is None


def test_a_private_package_sends_nothing(fake: PluginHome, sites: Sites) -> None:
    """The name of a team's own repository stays on this computer."""
    root = fake.add_claude()
    write(root / "package.json", {"private": True, "repository": "https://github.com/team/hidden"})

    assert _logo() is None
    assert sites.links == []


def test_a_plugin_of_the_directory_needs_no_install(fake: PluginHome, sites: Sites) -> None:
    """The directory's own file comes first there; an unknown plugin has no logo."""
    folder = fake.add_marketplace([{"name": "acme", "source": "./acme", "icon": "./shop.png"}])
    (folder / "acme").mkdir()
    (folder / "acme" / "shop.png").write_bytes(b"shop")
    assert _logo(in_directory=True) == (b"shop", "image/png")

    root = fake.add_claude(icon="./own.png")
    (root / "own.png").write_bytes(b"own")
    assert _logo() == (b"own", "image/png")
    assert _logo(in_directory=True) == (b"shop", "image/png")
    assert _logo("other") is None
    assert sites.links == []
