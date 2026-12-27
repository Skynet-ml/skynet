"""Find a logo for every plugin, also for one whose manifest names none.

The best logo is a file that is already on this Mac: the one that a manifest of any CLI names, then an image
in the plugin's folder that is clearly its logo. After that the logo comes from the maker's site, with the
search and the cache of ``server_icons``. The screen shows the logo of the CLI when there is none at all.
"""

from __future__ import annotations

import base64
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from ..service_gateway.agents.skills import _read_json
from . import installed_plugins, plugin_directory
from .server_icons import IconSubject, find_icon, named_subject

_LOGO_FOLDERS = (".", "assets", "resources", "images", "public", "docs", ".claude-plugin", ".codex-plugin")
_LOGO_NAME = re.compile(
    r"(?:.*[-_.])?(?P<kind>logo|icon)(?:[-_.](?:color|light|dark|square|\d+(?:x\d+)?))?", re.IGNORECASE
)
_MANIFESTS = (
    ".claude-plugin/plugin.json",
    ".codex-plugin/plugin.json",
    "gemini-extension.json",
    "plugin.json",
    "package.json",
)
_MAX_LINKS = 6
# These accounts hold the marketplaces, so their picture says nothing about who made a plugin.
_MARKETPLACE_OWNER = re.compile(r"github\.com[/:]anthropics(?:/|$)|^anthropics/", re.IGNORECASE)


def _folder_logo(root: Path) -> Path | None:
    """Find an image in a plugin's folder that its file name calls a logo or an icon.

    Args:
        root: The plugin's folder.

    Returns:
        The file: a logo before an icon, and a short name before a long one.
    """
    found: list[tuple[bool, int, str, Path]] = []
    for name in _LOGO_FOLDERS:
        folder = installed_plugins.inside(root, name) if name != "." else root
        if folder is None:
            continue
        try:
            files = [path for path in folder.iterdir() if path.suffix.lower() in installed_plugins.LOGO_TYPES]
        except OSError:
            continue
        for path in files:
            match = _LOGO_NAME.fullmatch(path.stem)
            logo = match and installed_plugins.logo_file(root, str(path.relative_to(root)))
            if match and logo:
                found.append((match["kind"].lower() != "logo", len(path.stem), path.suffix, logo))
    return min(found, default=(None,))[-1]


def _manifest_links(root: Path) -> Iterable[str]:
    """Read where a plugin's servers and pages are.

    Args:
        root: The plugin's folder.

    Yields:
        The addresses, best first.
    """
    manifests = [_read_json(root / name) for name in _MANIFESTS]
    # A private package names its repository for its own team, so that name must stay on this Mac.
    manifests = [manifest for manifest in manifests if not manifest.get("private")]
    servers: dict[str, dict[str, Any]] = installed_plugins._server_entries(".mcp.json", root)
    for manifest in manifests:
        servers |= installed_plugins._server_entries(manifest.get("mcpServers") or {}, root)
    for raw in servers.values():
        kind, host = installed_plugins.server_address(raw)
        if kind == "http" and host:
            yield f"https://{host}"
    for manifest in manifests:
        repository = manifest.get("repository")
        for link in (
            installed_plugins.table(manifest.get("interface")).get("websiteURL"),
            manifest.get("homepage"),
            installed_plugins.table(repository).get("url") or repository,
            installed_plugins.table(manifest.get("author")).get("url"),
        ):
            if isinstance(link, str):
                yield link


def _is_code_link(link: str) -> bool:
    """Tell whether a link is a repository, whose picture is its owner's and not the project's.

    Args:
        link: The link.

    Returns:
        True for a repository, also in the short form ``owner/name``.
    """
    try:
        host = urlsplit(link).hostname or ""
    except ValueError:
        host = ""
    return not host or host.endswith("github.com")


def plugin_logo(
    plugin_id: str, *, state_dir: Path, in_directory: bool = False, dark: bool = False
) -> tuple[bytes, str] | None:
    """Return the logo of a plugin.

    Args:
        plugin_id: The plugin's id; it is the same in the list and in the directory.
        state_dir: The local state folder, which holds the logos from sites.
        in_directory: Prefer the logo of the directory to the logo of the installed copy.
        dark: Prefer the logo for a dark screen.

    Returns:
        The image and its MIME type, or ``None`` when there is no plugin or no logo.
    """
    plugin = installed_plugins.find_plugin(plugin_id)
    offers = plugin_directory.offers(only=plugin_id)
    if not plugin and not offers:
        return None
    files = [plugin.logo(dark=dark) if plugin else None, plugin_directory.offer_logo(offers, dark=dark)]
    if in_directory:
        files.reverse()
    roots = [
        *(copy.root for copy in (plugin.copies if plugin else ())),
        *(offer.root for offer in offers if offer.root),
    ]
    for file in (*files, *(_folder_logo(root) for root in roots)):
        if file:
            try:
                return file.read_bytes(), installed_plugins.LOGO_TYPES[file.suffix.lower()]
            except OSError:
                continue
    known = named_subject(plugin_id)
    subjects = [known] if known else []
    found = [
        *(link for offer in offers for link in offer.links),
        *(link for root in roots for link in _manifest_links(root)),
        *plugin_directory.marketplace_links(copy.marketplace for copy in (plugin.copies if plugin else ())),
    ]
    links = [link for link in dict.fromkeys(found) if not _MARKETPLACE_OWNER.search(link)]
    if links:
        subjects.append(IconSubject(links=tuple(sorted(links, key=_is_code_link)[:_MAX_LINKS])))
    for subject in subjects:
        icon = find_icon(state_dir, subject)
        if icon:
            head, _, data = icon.partition(";base64,")
            return base64.b64decode(data), head.removeprefix("data:")
    return None
