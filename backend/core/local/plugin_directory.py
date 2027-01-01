"""List the plugins that the user can install, and install them.

The list comes from the marketplaces that Claude Code and Codex already know: both keep a copy of each
marketplace on this Mac, so a read needs no network. An install and a new marketplace go through the
CLI's own command, with the runner and the lock of ``installed_plugins``.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from ..service_gateway.agents.skills import _read_json
from . import wsl_home
from .installed_plugins import (
    CHANGE,
    CLAUDE,
    CODEX,
    PLUGIN_ID_RE,
    InstalledPlugin,
    author_name,
    claude_folder,
    claude_marketplaces,
    codex_folder,
    codex_manifest,
    inside,
    installed_plugins,
    logo_file,
    one_line,
    places,
    program_in,
    read_toml,
    run_cli,
    short_id,
    slug_id,
    table,
)

# A command can clone a whole repository.
INSTALL_TIMEOUT_SECONDS = 180.0
_REPO_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_][A-Za-z0-9_.-]*")
_URL_RE = re.compile(r"https://[A-Za-z0-9.:-]+/[A-Za-z0-9._~/+-]+")


@dataclass(frozen=True)
class Offer:
    """One marketplace that has a plugin for one CLI.

    Attributes:
        id: A stable id for the routes.
        slug: The CLI's logo slug.
        cli: The CLI's name.
        marketplace: The marketplace's name.
        plugin_id: The plugin as ``name@marketplace``.
        name: The plugin's name, which joins the offers.
        title: The name to show, or an empty string.
        description: One line, or an empty string.
        author: Who made it.
        category: The marketplace's group for it.
        homepage: Its https page.
        logo: Its logo file.
        logo_dark: Its logo file for a dark screen.
        root: Its folder, when it is on this Mac before the install.
        links: Its site and its repository.
    """

    id: str
    slug: str
    cli: str
    marketplace: str
    plugin_id: str
    name: str
    title: str = ""
    description: str = ""
    author: str | None = None
    category: str | None = None
    homepage: str | None = None
    logo: Path | None = None
    logo_dark: Path | None = None
    root: Path | None = None
    links: tuple[str, ...] = ()


def _links(homepage: str | None, source: object) -> tuple[str, ...]:
    """Name the pages of a plugin that is not on this Mac.

    Args:
        homepage: Its https page.
        source: Where its marketplace takes it from.

    Returns:
        The page and the repository.
    """
    values = (homepage, table(source).get("url"), table(source).get("repo"))
    return tuple(value for value in values if isinstance(value, str) and value)


def _https(*values: object) -> str | None:
    """Return the first value that is a plain https address.

    Args:
        values: The addresses from a manifest, best first.

    Returns:
        The address, or ``None``.
    """
    for value in values:
        if isinstance(value, str) and value.startswith("https://"):
            try:
                parts = urlsplit(value)
            except ValueError:
                continue
            if parts.hostname and "@" not in parts.netloc:
                return value
    return None


def _claude_offers(home: Path, environ: Mapping[str, str], only: str | None) -> Iterable[Offer]:
    """Read the plugins in the marketplaces of Claude Code.

    Args:
        home: The user's home folder.
        environ: The environment, which can move Claude Code's folder.
        only: Read just the plugin with this id.

    Yields:
        The offers.
    """
    for marketplace, (folder, entries) in claude_marketplaces(claude_folder(home, environ)).items():
        for entry in entries:
            name = one_line(entry.get("name"))
            plugin_id = f"{name}@{marketplace}"
            if not PLUGIN_ID_RE.fullmatch(plugin_id) or only not in (None, slug_id(name)):
                continue
            # Only a plugin that is a folder of the marketplace itself is on this Mac before the install.
            root = inside(folder, entry.get("source"))
            about = {**(_read_json(root / ".claude-plugin" / "plugin.json") if root else {}), **entry}
            yield Offer(
                id=short_id(CLAUDE[0], plugin_id),
                slug=CLAUDE[0],
                cli=CLAUDE[1],
                marketplace=marketplace,
                plugin_id=plugin_id,
                name=name,
                title=one_line(about.get("displayName")),
                description=one_line(about.get("description")),
                author=author_name(about.get("author")),
                category=one_line(about.get("category")) or None,
                homepage=_https(about.get("homepage")),
                logo=logo_file(root, about.get("icon"), about.get("logo")) if root else None,
                root=root,
                links=_links(_https(about.get("homepage")), entry.get("source")),
            )


def _codex_marketplaces(codex: Path) -> Iterable[tuple[Path, dict[str, Any]]]:
    """Find the marketplaces that Codex knows.

    Args:
        codex: The Codex folder.

    Yields:
        Each marketplace's folder and its file. OpenAI's own one is not in the settings.
    """
    folders = [codex / ".tmp" / "plugins"]
    for name, value in table(read_toml(codex / "config.toml").get("marketplaces")).items():
        source = table(value).get("source")
        if table(value).get("source_type") == "local" and isinstance(source, str):
            folders.append(wsl_home.local(source) if wsl_home.holds(codex) else Path(source))
        elif PLUGIN_ID_RE.fullmatch(f"plugin@{name}"):
            folders.append(codex / ".tmp" / "marketplaces" / name)
    for folder in folders:
        file = _read_json(folder / ".agents" / "plugins" / "marketplace.json") or _read_json(
            folder / ".claude-plugin" / "marketplace.json"
        )
        if file:
            yield folder, file


def _can_install(entry: Mapping[str, Any]) -> bool:
    """Obey a Codex marketplace's rule about who gets a plugin.

    Args:
        entry: The plugin's entry.

    Returns:
        False for a plugin that the marketplace only shows, or that is for another OpenAI product.
    """
    policy = table(entry.get("policy"))
    products = policy.get("products")
    return policy.get("installation") != "NOT_AVAILABLE" and (not isinstance(products, list) or "CODEX" in products)


def _codex_offers(home: Path, environ: Mapping[str, str], only: str | None) -> Iterable[Offer]:
    """Read the plugins in the marketplaces of Codex.

    Args:
        home: The user's home folder.
        environ: The environment, which can move the Codex folder.
        only: Read just the plugin with this id.

    Yields:
        The offers.
    """
    for folder, file in _codex_marketplaces(codex_folder(home, environ)):
        marketplace = one_line(file.get("name"))
        entries = file.get("plugins")
        for entry in entries if isinstance(entries, list) else []:
            name = one_line(table(entry).get("name"))
            plugin_id = f"{name}@{marketplace}"
            if not PLUGIN_ID_RE.fullmatch(plugin_id) or only not in (None, slug_id(name)) or not _can_install(entry):
                continue
            place = source = entry.get("source")
            if isinstance(source, dict):
                source = source.get("path") if source.get("source") == "local" else None
            root = inside(folder, source)
            manifest = codex_manifest(root) if root else {}
            about = {**manifest, **entry}
            interface = table(manifest.get("interface"))
            yield Offer(
                id=short_id(CODEX[0], plugin_id),
                slug=CODEX[0],
                cli=CODEX[1],
                marketplace=marketplace,
                plugin_id=plugin_id,
                name=name,
                title=one_line(interface.get("displayName")) or one_line(about.get("displayName")),
                description=one_line(interface.get("shortDescription")) or one_line(about.get("description")),
                author=one_line(interface.get("developerName")) or author_name(about.get("author")),
                category=one_line(entry.get("category")) or one_line(interface.get("category")) or None,
                homepage=_https(about.get("homepage"), interface.get("websiteURL")),
                logo=logo_file(root, interface.get("logo"), interface.get("composerIcon")) if root else None,
                logo_dark=logo_file(root, interface.get("logoDark")) if root else None,
                root=root,
                links=_links(_https(about.get("homepage"), interface.get("websiteURL")), place),
            )


def offers(
    *, home: Path | None = None, environ: Mapping[str, str] | None = None, only: str | None = None
) -> list[Offer]:
    """Read every offer of the marketplaces, also of a plugin that is installed.

    Args:
        home: The user's home folder; the process home by default.
        environ: The environment, which can move the Claude Code and Codex folders.
        only: Read just the plugin with this id.

    Returns:
        The offers. A CLI that is not on this Mac has none.
    """
    home, environ = places(home, environ)
    return [
        *(_claude_offers(home, environ, only) if program_in("claude", home) else []),
        *(_codex_offers(home, environ, only) if program_in("codex", home) else []),
    ]


def directory(
    *, home: Path | None = None, environ: Mapping[str, str] | None = None, only: str | None = None
) -> dict[str, list[Offer]]:
    """List the plugins that the user can install, each name one time.

    Args:
        home: The user's home folder; the process home by default.
        environ: The environment, which can move the Claude Code and Codex folders.
        only: Read just the plugin with this id.

    Returns:
        The offers by plugin id. An offer that is installed, or whose CLI is not on this Mac, is not there.
    """
    home, environ = places(home, environ)
    have = {
        (copy.slug, copy.plugin_id)
        for plugin in installed_plugins(home=home, environ=environ, only=only)
        for copy in plugin.copies
    }
    found: dict[str, list[Offer]] = {}
    for offer in offers(home=home, environ=environ, only=only):
        if (offer.slug, offer.plugin_id) not in have:
            have.add((offer.slug, offer.plugin_id))
            found.setdefault(slug_id(offer.name), []).append(offer)
    return found


def offer_logo(offers: Iterable[Offer], *, dark: bool = False) -> Path | None:
    """Return the logo file that the offers of one plugin name.

    Args:
        offers: The offers.
        dark: Prefer the logo for a dark screen.

    Returns:
        The file, or ``None`` when no offer has one.
    """
    offers = list(offers)
    light = next((offer.logo for offer in offers if offer.logo), None)
    on_dark = next((offer.logo_dark for offer in offers if offer.logo_dark), None)
    return (on_dark or light) if dark else (light or on_dark)


def marketplace_links(names: Iterable[str | None]) -> list[str]:
    """Name the repositories of marketplaces; a small marketplace belongs to the maker of its plugins.

    Args:
        names: The marketplaces' names.

    Returns:
        The repositories that Claude Code or Codex took them from.
    """
    home, environ = places(None, None)
    known = [_known_marketplaces(slug, home, environ) for slug in (CLAUDE[0], CODEX[0])]
    links: list[str] = []
    for name in names:
        for entry in (table(marketplaces.get(name)) for marketplaces in known):
            source = entry.get("source")
            links += _links(source if isinstance(source, str) else None, source)
    return links


def summaries(found: Mapping[str, list[Offer]]) -> list[dict[str, Any]]:
    """Describe the directory for the screen.

    Args:
        found: What ``directory`` returns.

    Returns:
        ``{id, name, description, author, category, homepage, has_logo, offers}`` rows, sorted by name. Each
        field comes from the first offer that has it.
    """

    def first(offers: list[Offer], field: str) -> Any:
        """Return a field of the first offer that has it.

        Args:
            offers: The offers of one plugin.
            field: The field.

        Returns:
            The value, or ``None``.
        """
        return next((getattr(offer, field) for offer in offers if getattr(offer, field)), None)

    rows = [
        {
            "id": entry_id,
            "name": first(offers, "title") or offers[0].name,
            "description": first(offers, "description") or "",
            "author": first(offers, "author"),
            "category": first(offers, "category"),
            "homepage": first(offers, "homepage"),
            "has_logo": bool(first(offers, "logo") or first(offers, "logo_dark")),
            "offers": [
                {"id": offer.id, "slug": offer.slug, "cli": offer.cli, "marketplace": offer.marketplace}
                for offer in offers
            ],
        }
        for entry_id, offers in found.items()
    ]
    return sorted(rows, key=lambda row: row["name"].casefold())


def install(
    entry_id: str,
    offer_ids: list[str],
    *,
    home: Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> InstalledPlugin:
    """Install a plugin of the directory for the user.

    Args:
        entry_id: The plugin's id in the directory.
        offer_ids: The offers to install.
        home: The user's home folder; the process home by default.
        environ: The environment, which can move the Claude Code and Codex folders.

    Returns:
        The installed plugin.

    Raises:
        LookupError: The directory does not have the plugin or an offer.
        OSError: An offer is not installed. The others stay installed.
    """
    home, environ = places(home, environ)
    with CHANGE:
        offers = [
            offer
            for offer in directory(home=home, environ=environ, only=entry_id).get(entry_id, [])
            if offer.id in offer_ids
        ]
        if not offers or len(offers) != len(set(offer_ids)):
            raise LookupError(entry_id)
        failure: OSError | None = None
        for offer in offers:
            # The id comes from the marketplace file and has the form of ``PLUGIN_ID_RE``.
            if offer.slug == CLAUDE[0]:
                command = ("claude", "plugin", "install", offer.plugin_id, "--scope", "user")
            else:
                command = ("codex", "plugin", "add", offer.plugin_id)
            try:
                run_cli(*command, home=home, environ=environ, timeout=INSTALL_TIMEOUT_SECONDS)
            except OSError as error:
                failure = error
        plugin = next(iter(installed_plugins(home=home, environ=environ, only=entry_id)), None)
        have = {(copy.slug, copy.plugin_id) for copy in plugin.copies} if plugin else set()
        if plugin is None or any((offer.slug, offer.plugin_id) not in have for offer in offers):
            raise OSError(entry_id) from failure
        return plugin


def is_marketplace_source(source: str) -> bool:
    """Tell whether Skynet passes a marketplace's address to a CLI.

    Args:
        source: What the user typed.

    Returns:
        True for ``owner/repo`` and for an https address without a sign-in, a query or a fragment. A CLI also
        takes local paths and ssh addresses, but this route must not reach those.
    """
    if _REPO_RE.fullmatch(source):
        return True
    return bool(_URL_RE.fullmatch(source)) and _https(source) is not None


def _known_marketplaces(slug: str, home: Path, environ: Mapping[str, str]) -> dict[str, Any]:
    """Read which marketplaces a CLI has in its settings.

    Args:
        slug: The CLI's logo slug.
        home: The user's home folder.
        environ: The environment, which can move the CLI's folder.

    Returns:
        The marketplaces by name.
    """
    if slug == CLAUDE[0]:
        return _read_json(claude_folder(home, environ) / "plugins" / "known_marketplaces.json")
    return table(read_toml(codex_folder(home, environ) / "config.toml").get("marketplaces"))


def add_marketplace(
    source: str, slug: str, *, home: Path | None = None, environ: Mapping[str, str] | None = None
) -> None:
    """Add a marketplace to a CLI.

    Args:
        source: ``owner/repo`` or an https git address.
        slug: The CLI's logo slug.
        home: The user's home folder; the process home by default.
        environ: The environment, which can move the Claude Code and Codex folders.

    Raises:
        OSError: The source has another form, or the CLI did not add it.
    """
    source = source.strip()
    if not is_marketplace_source(source):
        raise PermissionError("source")
    home, environ = places(home, environ)
    binary = "claude" if slug == CLAUDE[0] else "codex"
    with CHANGE:
        before = _known_marketplaces(slug, home, environ)
        code = run_cli(
            binary,
            "plugin",
            "marketplace",
            "add",
            source,
            home=home,
            environ=environ,
            timeout=INSTALL_TIMEOUT_SECONDS,
        )
        now = _known_marketplaces(slug, home, environ)
        # A marketplace that the CLI already has changes nothing, and that is no failure.
        if not now or (code and now == before):
            raise OSError("marketplace")
