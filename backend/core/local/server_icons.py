"""Find the logo of an MCP server for the Mac app's server list.

No logo is hard-coded. The sources, in order: the icons that the server names
in its MCP ``serverInfo``, the icon of the Mac app that ships the command, the
icon of the server's own site, and the site or GitHub owner that the package
of the command names. This Mac reads each icon itself, so no icon service
learns which servers the user has. A request carries only a public host: never
the server's path, query, headers or token. Nothing here starts a server.

No registry is asked about a package. Its links come from the runner's own
cache, and only when the cache proves that the package came from the public
registry. ``npx`` and ``uvx`` keep that proof; the other runners do not. npm's
registry also holds private packages, and their names have a scope. So an npm
package with a scope must also say that it is public (``publishConfig.access``).
The ``package.json`` beside an installed program has no such proof. So its links
count only when the package says that it is public on npm's own registry.
"""

from __future__ import annotations

import asyncio
import base64
import concurrent.futures
import contextlib
import hashlib
import itertools
import json
import logging
import os
import plistlib
import re
import shutil
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from email.parser import BytesHeaderParser
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, TypeVar
from urllib.parse import urljoin, urlsplit
from xml.parsers.expat import ExpatError

import httpx

from ..billing.mcp_broker import EndpointResolutionError, _pinned_address, _PinnedTransport
from ..platform_compat import IS_WINDOWS

logger = logging.getLogger(__name__)
_T = TypeVar("_T")

ICON_FOLDER = "mcp_icons"
# The searches that can run at the same time.
_SEARCHES = threading.BoundedSemaphore(4)

_FOUND_SECONDS = 30 * 86_400
_MISSING_SECONDS = 86_400
# A search that the network or the time limit cut short says nothing about the logo.
_FAILED_SECONDS = 300
_FAILED = "failed"
_MAX_BYTES = 512 * 1024
_MAX_REDIRECTS = 4
# The most names that one folder of a runner's cache can hold.
_MAX_ENTRIES = 5000
_SEARCH_SECONDS = 15.0
_TIMEOUT = httpx.Timeout(5.0)
# Some sites refuse a client that does not name itself as a browser.
_HEADERS = {
    "User-Agent": "Mozilla/5.0",
    "Accept": "text/html,image/*,*/*;q=0.5",
    # A small compressed answer can grow to gigabytes before a limit sees it.
    "Accept-Encoding": "identity",
}
_NPM_RUNNERS = frozenset({"npx", "bunx", "pnpx"})
_PYPI_RUNNERS = frozenset({"uvx", "pipx"})
# These run a script, an image or a command that the user names, so the app that ships
# them is not the server. The other tools of such an app, like docker-mcp, are its own.
_INTERPRETER = re.compile(
    r"^(node|bun|deno|java|python[\d.]*|uv|npm|pnpm|yarn"
    r"|docker(-compose(-v1)?)?|podman(-compose|-remote)?|nerdctl|kubectl(\.docker)?|orb(ctl)?|rdctl)$"
)
# Commands that forward to the remote server that their first argument names.
_BRIDGES = frozenset({"mcp-proxy", "mcp-remote"})
# The options that can stand before the package. An option for another registry,
# project or cache is not here: the default cache proves nothing for it.
_NPM_FLAGS = frozenset(
    [
        "-q",
        "-y",
        "--bun",
        "--no",
        "--no-install",
        "--offline",
        "--prefer-offline",
        "--prefer-online",
        "--quiet",
        "--silent",
        "--verbose",
        "--yes",
    ]
)
_NPM_VALUES = frozenset({"--loglevel"})
_NPM_PACKAGE = frozenset({"-p", "--package"})
_PYPI_FLAGS = frozenset(
    [
        "-q",
        "-U",
        "-v",
        "--isolated",
        "--managed-python",
        "--native-tls",
        "--no-cache",
        "--no-config",
        "--no-progress",
        "--offline",
        "--quiet",
        "--refresh",
        "--upgrade",
        "--verbose",
    ]
)
_PYPI_VALUES = frozenset({"-p", "--python", "--with", "--with-editable", "--with-requirements"})
_PYPI_PACKAGE = frozenset({"--from", "--spec"})
# A name with an optional version. A git, URL or path reference has a ":" or a "/" after the name.
_PACKAGE = re.compile(
    r"(?!.*\.(?:tar|tar\.gz|tgz|whl|zip)$)((?:@[\w.-]+/)?[a-z0-9][\w.-]*)(?:[\[@<>=!~ ][\w.\[\]^~<>=!*+|, -]*)?",
    re.IGNORECASE | re.ASCII,
)
_GITHUB_OWNER = re.compile(
    r"^(?:(?:[a-z+]+://)?(?:[^@/\s]+@)?(?:www\.)?github\.com[/:]|github:)(?!(?:apps|orgs|sponsors)/)"
    r"([A-Za-z0-9-]+)(?:[/#?]|$)"
)
_SHORT_REPOSITORY = re.compile(r"^([A-Za-z0-9-]+)/[\w.-]+$")
_NPM_REGISTRY = "https://registry.npmjs.org"
# A project's page here shows the logo of the code host, not of the project.
_CODE_HOSTS = (".bitbucket.org", ".github.com", ".gitlab.com", ".npmjs.com", ".pypi.org")
# A name on the public internet: an address has a number as its last label.
_PUBLIC_NAME = re.compile(r"^([a-z0-9_-]+\.)+[a-z][a-z0-9-]*$")
_PRIVATE_NAME = re.compile(r"\.(corp|home|home\.arpa|internal|intranet|lan|local|localdomain|localhost|private|test)$")
# "co.uk" and the like are registries, not a site of the server's owner.
_REGISTRY_LABELS = frozenset({"ac", "co", "com", "edu", "go", "gov", "ne", "net", "or", "org"})
# A subdomain of these belongs to a customer, so the host's own logo would be wrong.
_SHARED_HOSTS = (
    ".amazonaws.com",
    ".appspot.com",
    ".azure-api.net",
    ".azurecontainerapps.io",
    ".azurestaticapps.net",
    ".azurewebsites.net",
    ".cloudapp.net",
    ".cloudflareaccess.com",
    ".cloudfront.net",
    ".cloudfunctions.net",
    ".convex.site",
    ".deno.dev",
    ".devtunnels.ms",
    ".fastmcp.app",
    ".firebaseapp.com",
    ".fly.dev",
    ".gitbook.io",
    ".github.io",
    ".gitlab.io",
    ".glitch.me",
    ".herokuapp.com",
    ".hf.space",
    ".koyeb.app",
    ".loca.lt",
    ".lovable.app",
    ".modal.run",
    ".myshopify.com",
    ".netlify.app",
    ".ngrok-free.app",
    ".ngrok-free.dev",
    ".ngrok.app",
    ".ngrok.dev",
    ".ngrok.io",
    ".now.sh",
    ".on.aws",
    ".ondigitalocean.app",
    ".onrender.com",
    ".pages.dev",
    ".railway.app",
    ".readthedocs.io",
    ".repl.co",
    ".replit.app",
    ".replit.dev",
    ".run.app",
    ".supabase.co",
    ".surge.sh",
    ".trycloudflare.com",
    ".ts.net",
    ".val.run",
    ".vercel.app",
    ".web.app",
    ".workers.dev",
)


@dataclass(frozen=True)
class IconSubject:
    """What is known about one server."""

    declared: tuple[str, ...] = ()
    website: str | None = None
    url: str | None = None
    command: str | None = None
    args: tuple[str, ...] = ()
    links: tuple[str, ...] = ()
    app: str | None = None


# The makers of tools whose own files and marketplaces name no site.
KNOWN_MAKERS = {
    "asana": IconSubject(links=("https://asana.com",)),
    "clangd-lsp": IconSubject(links=("https://clangd.llvm.org",)),
    "codex": IconSubject(links=("https://github.com/openai",)),
    "context7": IconSubject(links=("https://context7.com",)),
    "csharp-lsp": IconSubject(links=("https://dotnet.microsoft.com",)),
    "discord": IconSubject(links=("https://discord.com",)),
    "firebase": IconSubject(links=("https://firebase.google.com",)),
    "gdocs": IconSubject(declared=("https://ssl.gstatic.com/docs/documents/images/kix-favicon7.ico",)),
    "gdrive": IconSubject(declared=("https://ssl.gstatic.com/docs/doclist/images/drive_2022q3_32dp.png",)),
    "gitlab": IconSubject(declared=("https://about.gitlab.com/images/ico/favicon-192x192.png",)),
    "gopls-lsp": IconSubject(links=("https://go.dev",)),
    "imessage": IconSubject(app="/System/Applications/Messages.app"),
    "jdtls-lsp": IconSubject(links=("https://www.java.com",)),
    "kotlin-lsp": IconSubject(links=("https://kotlinlang.org",)),
    "laravel-boost": IconSubject(links=("https://laravel.com",)),
    "lua-lsp": IconSubject(links=("https://www.lua.org",)),
    "pencil": IconSubject(links=("https://www.pencil.dev",)),
    "php-lsp": IconSubject(links=("https://www.php.net",)),
    "playwright": IconSubject(links=("https://playwright.dev",)),
    "pyright-lsp": IconSubject(links=("https://github.com/microsoft/pyright",)),
    "ruby-lsp": IconSubject(links=("https://www.ruby-lang.org",)),
    "rust-analyzer-lsp": IconSubject(links=("https://rust-analyzer.github.io",)),
    "serena": IconSubject(links=("https://github.com/oraios/serena",)),
    "starship-theme": IconSubject(links=("https://starship.rs",)),
    "swift-lsp": IconSubject(links=("https://www.swift.org",)),
    "telegram": IconSubject(links=("https://telegram.org",)),
    "terraform": IconSubject(links=("https://developer.hashicorp.com", "https://github.com/hashicorp")),
    "ty-lsp": IconSubject(links=("https://docs.astral.sh",)),
    "typescript-lsp": IconSubject(links=("https://www.typescriptlang.org",)),
    "vibe-prospecting": IconSubject(links=("https://www.explorium.ai",)),
    "xcode": IconSubject(app="/Applications/Xcode.app", links=("https://developer.apple.com",)),
}
# These hosts and their parent sites show no logo, or the logo of the company in place of the product's.
_HOST_LOGOS = {
    "api.githubcopilot.com": "https://github.com/github.png?size=64",
    "calendarmcp.googleapis.com": "https://ssl.gstatic.com/calendar/images/dynamiclogo_2020q4/calendar_31_2x.png",
    "drivemcp.googleapis.com": "https://ssl.gstatic.com/docs/doclist/images/drive_2022q3_32dp.png",
    "gmailmcp.googleapis.com": "https://ssl.gstatic.com/ui/v1/icons/mail/rfr/gmail.ico",
    "mcp.posthog.com": "https://github.com/PostHog.png?size=64",
}


def named_subject(name: str) -> IconSubject | None:
    """Return where a tool's logo is when only its name tells who made it.

    Args:
        name: The name of a plugin or a server.

    Returns:
        A maker that this app knows, or the Mac app with the same name; ``None`` for any other name.
    """
    known = KNOWN_MAKERS.get(name.casefold())
    if known or not re.fullmatch(r"[\w -]+", name):
        return known
    app = Path("/Applications") / f"{name}.app"
    return IconSubject(app=str(app)) if app.is_dir() else None


@dataclass
class _Limit:
    """The end of one search, and whether a read failed before the site could answer."""

    end: float
    failed: bool = False

    def left(self) -> float:
        """Return the time that is left.

        Returns:
            The seconds, never below zero.
        """
        return max(0.0, self.end - time.monotonic())


class _IconLinks(HTMLParser):
    """Collect the icon links of a page."""

    def __init__(self) -> None:
        """Start with no links."""
        super().__init__()
        self.links: list[tuple[int, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Keep one ``<link rel="icon">`` with its rank; the lowest rank is the best.

        Args:
            tag: The tag name.
            attrs: The tag's attributes.
        """
        values = {name: value or "" for name, value in attrs}
        rel = values.get("rel", "").lower().split()
        href = values.get("href", "")
        if tag != "link" or not href or not {"icon", "apple-touch-icon"} & set(rel):
            return
        size = re.match(r"\d+", values.get("sizes", ""))
        pixels = int(size.group()) if size else 0
        if "svg" in values.get("type", "") or urlsplit(href).path.endswith(".svg"):
            rank = 0
        elif pixels >= 32:
            rank = pixels
        else:
            rank = 5000 if "apple-touch-icon" in rel else 10_000 - pixels
        # A page can name one icon for each theme; the list shows logos on a light tile.
        self.links.append((rank + (20_000 if "dark" in values.get("media", "") else 0), href))


def _image_type(data: bytes) -> str | None:
    """Tell an image's type from its bytes; a site's header can be wrong.

    Args:
        data: The file.

    Returns:
        The MIME type, or ``None`` when the file is not an image that the app shows.
    """
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith(b"\x00\x00\x01\x00"):
        return "image/x-icon"
    head = data[:2048].lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    page = b"<html" in head or b"<!doctype html" in head
    if head.startswith((b"<svg", b"<?xml", b"<!--", b"<!doctype svg")) and b"<svg" in head and not page:
        return "image/svg+xml"
    return None


def _data_url(data: bytes) -> str | None:
    """Return an image as a data URL.

    Args:
        data: The file.

    Returns:
        The data URL, or ``None`` when the file is not an image.
    """
    kind = _image_type(data)
    return f"data:{kind};base64,{base64.b64encode(data).decode()}" if kind else None


def _is_public_name(host: str) -> bool:
    """Tell whether a host can be a public site, before any lookup of it.

    Args:
        host: The host.

    Returns:
        False for an address, a bare name and a name of a private network.
    """
    name = host.lower().rstrip(".")
    return bool(_PUBLIC_NAME.match(name)) and not _PRIVATE_NAME.search(name)


def _start(
    work: Callable[[], _T], name: str, place: contextlib.AbstractContextManager[Any]
) -> concurrent.futures.Future[_T]:
    """Run some work in a daemon thread: work that hangs must not hold the app's exit.

    Args:
        work: The work.
        name: The name of the thread.
        place: What the thread holds while it works.

    Returns:
        The answer to come. A cancel before the work starts skips the work.
    """
    answer: concurrent.futures.Future[_T] = concurrent.futures.Future()

    def run() -> None:
        """Give the answer or its error to the waiting thread."""
        with place:
            if not answer.set_running_or_notify_cancel():
                return
            try:
                answer.set_result(work())
            except Exception as error:
                answer.set_exception(error)

    threading.Thread(target=run, name=name, daemon=True).start()
    return answer


def start_search(find: Callable[[str], _T], subject: str) -> concurrent.futures.Future[_T]:
    """Start a logo search outside the threads that serve the API; slow sites must not hold those.

    Args:
        find: The search.
        subject: What it searches for.

    Returns:
        The answer to come.
    """
    return _start(lambda: find(subject), "mcp-icon", _SEARCHES)


def _resolve(url: str, limit: _Limit) -> str:
    """Check an address and pin its public IP, with a limit that the system's lookup does not have.

    Args:
        url: The address.
        limit: The end of the search.

    Returns:
        The IP.

    Raises:
        TimeoutError: The lookup did not end in time.
        ValueError: The address is not public.
    """
    answer = _start(
        lambda: _pinned_address(url, allow_private=False, label="icon address"),
        "mcp-icon-dns",
        contextlib.nullcontext(),
    )
    return answer.result(timeout=limit.left())


async def _read(url: str, address: str) -> tuple[str, bytes] | None:
    """Read one file from its pinned IP, without following a redirect.

    Args:
        url: The address.
        address: The pinned IP.

    Returns:
        The redirect's target with no body, or the address with at most ``_MAX_BYTES``; ``None`` for an error answer.

    Raises:
        httpx.HTTPStatusError: The site is busy or broken for now.
    """
    async with (
        httpx.AsyncClient(transport=_PinnedTransport(url, address), timeout=_TIMEOUT, trust_env=False) as client,
        client.stream("GET", url, headers=_HEADERS) as response,
    ):
        if response.is_redirect:
            return urljoin(url, response.headers.get("location", "")).split("#")[0], b""
        if response.status_code == 429 or response.status_code >= 500:
            response.raise_for_status()
        if response.status_code != 200 or response.headers.get("content-encoding", "identity") != "identity":
            return None
        body = bytearray()
        async for chunk in response.aiter_raw():
            body.extend(chunk)
            if len(body) >= _MAX_BYTES:
                break
        return url, bytes(body[:_MAX_BYTES])


def _fetch(url: str, limit: _Limit) -> tuple[str, bytes] | None:
    """Read one public HTTPS file, and check each redirect as a new address.

    Args:
        url: The address.
        limit: The end of the search.

    Returns:
        The final address and at most ``_MAX_BYTES`` of the body, or ``None``.
    """
    for _ in range(_MAX_REDIRECTS + 1):
        if not limit.left():
            limit.failed = True
            return None
        try:
            if not url.startswith("https://") or not _is_public_name(urlsplit(url).hostname or ""):
                return None
            address = _resolve(url, limit)
            # The read timeout restarts at each byte, so the whole read gets the search's own limit.
            answer = asyncio.run(asyncio.wait_for(_read(url, address), limit.left()))
        except (EndpointResolutionError, httpx.HTTPError, OSError):
            limit.failed = True
            return None
        except (httpx.InvalidURL, ValueError):
            return None
        if answer is None or answer[0] == url:
            return answer
        url = answer[0]
    return None


def _image(url: str, limit: _Limit) -> str | None:
    """Read one icon.

    Args:
        url: An ``https:`` or ``data:`` address.
        limit: The end of the search.

    Returns:
        The data URL, or ``None``.
    """
    if url.startswith("data:"):
        head, _, payload = url.partition(",")
        if not head.endswith(";base64") or len(payload) > _MAX_BYTES * 2:
            return None
        try:
            return _data_url(base64.b64decode(payload, validate=True))
        except ValueError:
            return None
    answer = _fetch(url, limit)
    # A file that fills the cap is cut, so it would not show.
    return _data_url(answer[1]) if answer and len(answer[1]) < _MAX_BYTES else None


def _sites(host: str) -> Iterator[str]:
    """Name the hosts that can hold a server's logo: its own host, then the parent sites.

    Args:
        host: The server's host.

    Yields:
        The hosts, most specific first.
    """
    name = host.lower().rstrip(".")
    if not _is_public_name(name) or f".{name}" in _SHARED_HOSTS:
        return
    if name.endswith(_SHARED_HOSTS):
        yield name
        return
    labels = name.split(".")
    while len(labels) >= 2:
        if len(labels) == 2 and len(labels[1]) == 2 and labels[0] in _REGISTRY_LABELS:
            return
        yield ".".join(labels)
        labels = labels[1:]


def _site_icon(host: str, limit: _Limit) -> str | None:
    """Find the icon of a host's site.

    Args:
        host: The host.
        limit: The end of the search.

    Returns:
        The data URL, or ``None``.
    """
    if host in _HOST_LOGOS:
        return _image(_HOST_LOGOS[host], limit)
    for site in _sites(host):
        page = _fetch(f"https://{site}/", limit)
        links: list[tuple[int, str]] = []
        base = f"https://{site}/"
        if page:
            base = page[0]
            parser = _IconLinks()
            # The parser raises an AssertionError for some malformed declarations.
            with contextlib.suppress(AssertionError):
                parser.feed(page[1].decode("utf-8", "replace"))
            links = sorted(parser.links)
        for address in [*(href for _, href in links[:3]), "/favicon.ico"]:
            with contextlib.suppress(ValueError):
                icon = _image(urljoin(base, address), limit)
                if icon:
                    return icon
    return None


def _is_code_host(host: str) -> bool:
    """Tell whether a host shows the logo of a code host in place of the project's.

    Args:
        host: The host.

    Returns:
        True for a code host and each host under it.
    """
    return f".{host.rstrip('.')}".endswith(_CODE_HOSTS)


def _link_icon(link: str, limit: _Limit) -> str | None:
    """Find the icon behind a project link: a GitHub owner's picture, or the site's icon.

    Args:
        link: A homepage or repository link.
        limit: The end of the search.

    Returns:
        The data URL, or ``None``.
    """
    owner = _GITHUB_OWNER.search(link) or _SHORT_REPOSITORY.match(link)
    if owner:
        return _image(f"https://github.com/{owner.group(1)}.png?size=64", limit)
    with contextlib.suppress(ValueError):
        parts = urlsplit(link)
        host = parts.hostname or ""
        if parts.scheme in {"http", "https"} and not _is_code_host(host):
            return _site_icon(host, limit)
    return None


def _npm_links(manifest: Any) -> list[str]:
    """Read the project links of a ``package.json``.

    Args:
        manifest: The parsed file.

    Returns:
        The homepage and the repository, when it names them.
    """
    if not isinstance(manifest, dict):
        return []
    repository = manifest.get("repository")
    links = [manifest.get("homepage"), repository.get("url") if isinstance(repository, dict) else repository]
    return [link for link in links if isinstance(link, str) and link]


def _pypi_links(metadata: bytes) -> list[str]:
    """Read the project links of a wheel's ``METADATA``.

    Args:
        metadata: The file.

    Returns:
        The links, homepage first.
    """
    headers = BytesHeaderParser().parsebytes(metadata)
    named = [str(line).partition(",") for line in headers.get_all("Project-URL", [])]
    named.sort(key=lambda item: "home" not in item[0].lower())
    return [link for link in [str(headers.get("Home-page", "")), *(link.strip() for _, _, link in named)] if link]


def _children(folder: Path, limit: _Limit) -> list[Path]:
    """List one folder of a runner's cache.

    Args:
        folder: The folder.
        limit: The end of the search.

    Returns:
        Its entries; none when it is a file or does not exist.

    Raises:
        OSError: The folder is a link, is closed or is too large, or no time is left.
    """
    if folder.is_symlink() or not limit.left():
        raise OSError("not a folder of the cache that can be read")
    try:
        with os.scandir(folder) as entries:
            names = [entry.name for entry in itertools.islice(entries, _MAX_ENTRIES + 1)]
    except (FileNotFoundError, NotADirectoryError):
        return []
    if len(names) > _MAX_ENTRIES:
        raise OSError("too many entries")
    return [folder / name for name in names]


def _inside(root: Path, path: Path) -> Path:
    """Resolve the links of a path in a runner's cache.

    Args:
        root: The cache folder.
        path: The path.

    Returns:
        The real path.

    Raises:
        OSError: The path does not exist or leaves the cache folder.
    """
    real = path.resolve(strict=True)
    if not real.is_relative_to(root.resolve()):
        raise OSError("a link out of the cache")
    return real


def _cache_file(root: Path, path: Path, limit: _Limit) -> bytes:
    """Read one file of a runner's cache.

    Args:
        root: The cache folder.
        path: The file.
        limit: The end of the search.

    Returns:
        The content.

    Raises:
        OSError: The file is not a regular file of the cache, is over ``_MAX_BYTES``, or no time is left.
    """
    if not limit.left():
        raise OSError("no time is left")
    real = _inside(root, path)
    if not real.is_file() or real.stat().st_size > _MAX_BYTES:
        raise OSError("not a small file")
    return real.read_bytes()


def _npx_links(home: Path, name: str, limit: _Limit) -> list[str] | None:
    """Read the links of a package that ``npx`` got from the public registry.

    Args:
        home: The user's home folder.
        name: The package.
        limit: The end of the search.

    Returns:
        The links, or ``None`` with no proof that each cached copy is the public package.
    """
    root = home / ".npm" / "_npx"
    locks: list[Path] = []
    for folder in _children(root, limit):
        try:
            (folder / "node_modules" / name).lstat()
        except (FileNotFoundError, NotADirectoryError):
            continue
        lock = folder / "package-lock.json"
        source = json.loads(_cache_file(root, lock, limit))["packages"][f"node_modules/{name}"]["resolved"]
        if not source.startswith(f"https://registry.npmjs.org/{name}/-/"):
            return None
        locks.append(lock)
    if not locks:
        return None
    newest = max(locks, key=lambda lock: lock.stat().st_mtime)
    manifest = json.loads(_cache_file(root, newest.parent / "node_modules" / name / "package.json", limit))
    # The address of a private package of npmjs.org is the same. Only a name with a scope can be private there.
    if name.startswith("@") and manifest["publishConfig"]["access"] != "public":
        return None
    return _npm_links(manifest)


def _uvx_links(home: Path, name: str, limit: _Limit) -> list[str] | None:
    """Read the links of a package that ``uvx`` got from the public registry.

    uv keeps the wheels of PyPI in ``pypi/<name>``. The packages of each other
    source are in ``<source>/<hash>``: by name, or as a built wheel one or two levels
    deeper. uv adds the second level for a build with its own settings.

    Args:
        home: The user's home folder.
        name: The package.
        limit: The end of the search.

    Returns:
        The links, or ``None`` with no proof that each cached copy is the public package.
    """

    def plain(text: str) -> str:
        """Return the one spelling of a package name.

        Args:
            text: The name.

        Returns:
            The name as uv writes it.
        """
        return re.sub(r"[-_.]+", "-", text).lower()

    root = home / ".cache" / "uv"
    own = plain(name)
    wheels: list[Path] = []
    for bucket in _children(root, limit):
        if not re.fullmatch(r"(sdists|wheels)-v\d+", bucket.name):
            continue
        for source in _children(bucket, limit):
            if source.name == "pypi":
                wheels += [entry for entry in _children(source / own, limit) if entry.is_symlink()]
                continue
            for entry in (entry for folder in _children(source, limit) for entry in _children(folder, limit)):
                inner = _children(entry, limit)
                # The other links lead to unpacked wheels, which hold no name of a copy.
                inner += [file for sub in inner if not sub.is_symlink() for file in _children(sub, limit)]
                if own in {plain(entry.name), *(plain(file.name.split("-")[0]) for file in inner)}:
                    return None
    if not wheels:
        return None
    wheel = _inside(root, max(wheels, key=lambda entry: entry.lstat().st_mtime))
    info = next(entry for entry in _children(wheel, limit) if entry.name.endswith(".dist-info"))
    return _pypi_links(_cache_file(root, info / "METADATA", limit))


def _package(runner: str, args: Sequence[str]) -> tuple[str, list[str]]:
    """Find the package in a runner's arguments.

    An option that is not known can take a private value or name an own
    registry, so it ends the search: no later word is taken as a package.

    Args:
        runner: The runner's name.
        args: Its arguments.

    Returns:
        The name of the package, or an empty text, and the arguments of the server itself.
    """
    rest = list(args)
    if runner == "pipx" and (not rest or rest.pop(0) != "run"):
        return "", []
    npm = runner in _NPM_RUNNERS
    names = _NPM_PACKAGE if npm else _PYPI_PACKAGE
    flags, values = (_NPM_FLAGS, _NPM_VALUES) if npm else (_PYPI_FLAGS, _PYPI_VALUES)
    package = ""
    while rest:
        arg = rest.pop(0)
        if arg == "--" and rest:
            arg = rest.pop(0)
        elif arg in flags:
            continue
        elif arg.startswith("-"):
            option, equals, value = arg.partition("=")
            if option not in names | values:
                return "", []
            if not equals:
                value = rest.pop(0) if rest else ""
            if option in names:
                package = package or value
            continue
        named = _PACKAGE.fullmatch(package or arg)
        return (named.group(1) if named else ""), rest
    return "", []


def _app_icon(bundle: Path, limit: _Limit) -> str | None:
    """Read the icon of a Mac app.

    Args:
        bundle: The ``.app`` folder.
        limit: The end of the search.

    Returns:
        The data URL, or ``None``.
    """
    # Windows has no ``sips`` to convert the icon.
    if IS_WINDOWS:
        return None
    try:
        info = plistlib.loads((bundle / "Contents" / "Info.plist").read_bytes())
        name = str(info.get("CFBundleIconFile") or "") if isinstance(info, dict) else ""
        source = bundle / "Contents" / "Resources" / (name if name.endswith(".icns") else f"{name}.icns")
        if not name or not source.is_file():
            return None
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "icon.png"
            subprocess.run(
                ["/usr/bin/sips", "-s", "format", "png", "-Z", "64", str(source), "--out", str(target)],
                check=True,
                capture_output=True,
                timeout=min(10.0, limit.left()),
            )
            return _data_url(target.read_bytes())
    except (OSError, ValueError, ExpatError, plistlib.InvalidFileException, subprocess.SubprocessError):
        return None


def _program(subject: IconSubject, path: str | None) -> Path | None:
    """Find the file that a command runs: the script of an interpreter, else the command.

    Args:
        subject: The server.
        path: The ``PATH`` to search.

    Returns:
        The file with its links resolved, or ``None``.
    """
    command = subject.command or ""
    if _INTERPRETER.match(Path(command).name):
        script = next((arg for arg in subject.args if arg.startswith("/")), None)
        return Path(script).resolve() if script else None
    found = shutil.which(command, path=path)
    return Path(found).resolve() if found else None


def _installed_links(program: Path, limit: _Limit) -> list[str]:
    """Read the links of the npm package that a program is in.

    Args:
        program: The program's file.
        limit: The end of the search.

    Returns:
        The links; none for a package that can be private, whose links must stay on this Mac.
    """
    for folder in program.parents:
        scope = folder.parent.name if folder.parent.name.startswith("@") else ""
        if (folder.parent.parent if scope else folder.parent).name == "node_modules" and folder.name[0] != "@":
            manifest = json.loads(_cache_file(folder, folder / "package.json", limit))
            publish = manifest.get("publishConfig")
            if manifest.get("private") or not isinstance(publish, dict) or publish.get("access") != "public":
                return []
            registry = str(publish.get("registry", _NPM_REGISTRY)).rstrip("/")
            return _npm_links(manifest) if registry == _NPM_REGISTRY else []
    return []


def _command_icon(subject: IconSubject, environ: Mapping[str, str], limit: _Limit) -> str | None:
    """Find the logo of a command server, without a start of the command.

    Args:
        subject: The server.
        environ: The app's environment.
        limit: The end of the search.

    Returns:
        The data URL, or ``None``.
    """
    runner = Path(subject.command or "").name
    package, args = _package(runner, subject.args) if runner in _NPM_RUNNERS | _PYPI_RUNNERS else ("", subject.args)
    if (package or runner) in _BRIDGES:
        # The maker of the bridge is not the maker of the server.
        parts = urlsplit(args[0] if args else "")
        return _site_icon(parts.hostname, limit) if parts.scheme == "https" and parts.hostname else None
    links: list[str] = []
    if runner in _NPM_RUNNERS | _PYPI_RUNNERS:
        read = {"npx": _npx_links, "uvx": _uvx_links}.get(runner)
        if package and read:
            home = Path(environ.get("HOME") or Path.home())
            proven = read(home, package, limit)
            # The proof comes with the first start of the server, so ask again soon.
            limit.failed = limit.failed or proven is None
            links = proven or []
    else:
        program = _program(subject, environ.get("PATH"))
        for folder in program.parents if program else ():
            if folder.suffix == ".app":
                icon = _app_icon(folder, limit)
                if icon:
                    return icon
        links = _installed_links(program, limit) if program else []
    return next(filter(None, (_link_icon(link, limit) for link in links[:3])), None)


def _search(subject: IconSubject, environ: Mapping[str, str], limit: _Limit) -> str | None:
    """Try each source in order.

    Args:
        subject: The server.
        environ: The app's environment.
        limit: The end of the search.

    Returns:
        The data URL, or ``None``.
    """

    def site(url: str | None, about_project: bool = False) -> str | None:
        """Find the site icon of an address.

        Args:
            url: The address.
            about_project: The address is a page about the server, not the server itself.

        Returns:
            The data URL, or ``None``.
        """
        host = urlsplit(url or "").hostname
        return _site_icon(host, limit) if host and not (about_project and _is_code_host(host)) else None

    sources: list[Callable[[], str | None]] = [
        *(lambda address=address: _image(address, limit) for address in subject.declared[:3]),
        lambda: _app_icon(Path(subject.app), limit) if subject.app else None,
        lambda: site(subject.url),
        lambda: _command_icon(subject, environ, limit) if subject.command else None,
        lambda: site(subject.website, about_project=True),
        *(lambda link=link: _link_icon(link, limit) for link in subject.links),
    ]
    for source in sources:
        try:
            icon = source()
        except Exception as error:
            # The input comes from servers, sites and packages. The text of the error can hold a private value.
            logger.info("A source of an MCP server's logo failed: %s", type(error).__name__)
            limit.failed = True
            continue
        if icon:
            return icon
    return None


def find_icon(state_dir: Path, subject: IconSubject, environ: Mapping[str, str] | None = None) -> str | None:
    """Return a server's logo from the cache, or search for it.

    Args:
        state_dir: The local state folder.
        subject: The server.
        environ: The app's environment.

    Returns:
        The logo as a data URL, or ``None``.
    """
    # Only a hash of the server goes to disk; its arguments can hold a private value.
    key = hashlib.sha256(repr(subject).encode()).hexdigest()
    cached = state_dir / ICON_FOLDER / key
    with contextlib.suppress(OSError, ValueError):
        age = time.time() - cached.stat().st_mtime
        text = cached.read_text(encoding="ascii")
        found = text.startswith("data:image/")
        if age < (_FOUND_SECONDS if found else {"": _MISSING_SECONDS, _FAILED: _FAILED_SECONDS}.get(text, 0)):
            return text if found else None
    limit = _Limit(time.monotonic() + _SEARCH_SECONDS)
    icon = _search(subject, os.environ if environ is None else environ, limit)
    with contextlib.suppress(OSError):
        cached.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        partial = cached.with_name(f"{key}.{os.getpid()}.{time.monotonic_ns()}")
        partial.write_text(icon or (_FAILED if limit.failed else ""), encoding="ascii")
        partial.replace(cached)
    return icon
