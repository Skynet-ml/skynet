"""Find the logo of an MCP server for the Mac app's server list.

No logo is hard-coded. The sources, in order: the icons that the server names
in its MCP ``serverInfo``, the icon of the Mac app that ships the command, the
icon of the server's own site, and the site or GitHub owner that the package
of the command names. This Mac reads each icon itself, so no icon service
learns which servers the user has. A request carries only a public host or a
public package name: never the server's path, query, headers or token. Nothing
here starts a server. A package of an own registry is never named to the public one.
"""

from __future__ import annotations

import asyncio
import base64
import concurrent.futures
import contextlib
import hashlib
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
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit
from xml.parsers.expat import ExpatError

import httpx

from ..billing.mcp_broker import EndpointResolutionError, _pinned_address, _PinnedTransport

logger = logging.getLogger(__name__)

ICON_FOLDER = "mcp_icons"
# A small pool of its own: slow sites must not hold the threads that serve the API.
POOL = concurrent.futures.ThreadPoolExecutor(4, thread_name_prefix="mcp-icon")

_FOUND_SECONDS = 30 * 86_400
_MISSING_SECONDS = 86_400
# A search that the network or the time limit cut short says nothing about the logo.
_FAILED_SECONDS = 300
_FAILED = "failed"
_MAX_BYTES = 512 * 1024
_MAX_REDIRECTS = 4
_SEARCH_SECONDS = 15.0
_TIMEOUT = httpx.Timeout(5.0)
# Some sites refuse a client that does not name itself as a browser.
_HEADERS = {
    "User-Agent": "Mozilla/5.0",
    "Accept": "text/html,image/*,application/json;q=0.9,*/*;q=0.5",
    # A small compressed answer can grow to gigabytes before a limit sees it.
    "Accept-Encoding": "identity",
}
_NPM_RUNNERS = frozenset({"npx", "bunx", "pnpx"})
_PYPI_RUNNERS = frozenset({"uvx", "pipx"})
# A package manager runs a script of the user's folder, so its own package is not the server.
_INTERPRETER = re.compile(r"^(node|bun|deno|python[\d.]*|npm|pnpm|yarn)$")
# Commands that forward to the remote server that their first argument names.
_BRIDGES = frozenset({"mcp-proxy", "mcp-remote"})
# The options that can stand before the package. --prefix, --project and the like
# are not here, because their folder can name an own registry.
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
_NPM_VALUES = frozenset({"--cache", "--loglevel"})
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
_PYPI_VALUES = frozenset({"-p", "--cache-dir", "--python", "--with", "--with-editable", "--with-requirements"})
_PYPI_PACKAGE = frozenset({"--from", "--spec"})
_NPM_REGISTRY_NAME = re.compile(r"^(npm_config_(.*:)?|bun_config_)registry$", re.IGNORECASE)
_PYPI_REGISTRY_NAME = re.compile(r"^(uv|pip)_.*(index|find_links|config_file)", re.IGNORECASE)
_NPM_REGISTRY_LINE = re.compile(r"^\s*(?:(@[\w.-]+):)?registry\s*=(.*)$", re.MULTILINE)
_PYPI_REGISTRY_LINE = re.compile(r"^\s*\[*(extra-|default-)?(index|find-links)", re.MULTILINE)
_NPM_NAME = re.compile(r"^(@[a-z0-9][\w.-]*/)?[a-z0-9][\w.-]*$", re.IGNORECASE)
_PYPI_NAME = re.compile(r"^[a-z0-9][\w.-]*$", re.IGNORECASE)
_GITHUB_OWNER = re.compile(
    r"^(?:(?:[a-z+]+://)?(?:[^@/\s]+@)?(?:www\.)?github\.com[/:]|github:)(?!(?:apps|orgs|sponsors)/)"
    r"([A-Za-z0-9-]+)(?:[/#?]|$)"
)
_SHORT_REPOSITORY = re.compile(r"^([A-Za-z0-9-]+)/[\w.-]+$")
# A project's page here shows the logo of the code host, not of the project.
_CODE_HOSTS = frozenset({"bitbucket.org", "github.com", "gitlab.com", "npmjs.com", "pypi.org"})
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
    # The names of the server's own variables, never their values.
    env: tuple[str, ...] = ()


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
    answer: concurrent.futures.Future[str] = concurrent.futures.Future()

    def look_up() -> None:
        """Give the answer or its error to the waiting thread."""
        try:
            answer.set_result(_pinned_address(url, allow_private=False, label="icon address"))
        except Exception as error:
            answer.set_exception(error)

    # A daemon thread: a lookup that hangs must hold neither the search nor the app's exit.
    threading.Thread(target=look_up, name="mcp-icon-dns", daemon=True).start()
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
        if parts.scheme in {"http", "https"} and host.removeprefix("www.") not in _CODE_HOSTS:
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


def _pypi_links(answer: Any) -> list[str]:
    """Read the project links of a PyPI answer.

    Args:
        answer: The parsed answer.

    Returns:
        The links, homepage first.
    """
    info = answer.get("info") if isinstance(answer, dict) else None
    if not isinstance(info, dict):
        return []
    named = info.get("project_urls") or {}
    ordered = sorted(named.items(), key=lambda item: "home" not in item[0].lower()) if isinstance(named, dict) else []
    links = [info.get("home_page"), *(link for _, link in ordered)]
    return [link for link in links if isinstance(link, str) and link]


def _package(runner: str, args: Sequence[str]) -> tuple[str, list[str]]:
    """Find the package in a runner's arguments.

    An option that is not known can take a private value or name an own
    registry, so it ends the search: no later word is taken as a package.

    Args:
        runner: The runner's name.
        args: Its arguments.

    Returns:
        The package with its version, or an empty text, and the arguments of the server itself.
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
        if not arg.startswith("-"):
            return package or arg, rest
        if arg in flags or arg == "--":
            continue
        option, equals, value = arg.partition("=")
        if option not in names | values:
            return "", []
        if not equals:
            value = rest.pop(0) if rest else ""
        if option in names:
            package = package or value
    return package, []


def _package_name(runner: str, package: str) -> str:
    """Drop the version of a package.

    Args:
        runner: The runner's name.
        package: The package with its version.

    Returns:
        The name, not checked.
    """
    if runner in _NPM_RUNNERS:
        return package[0:1] + package[1:].split("@")[0]
    return re.split(r"[@=<>~!\[ ]", package)[0]


def _has_own_registry(runner: str, package: str, env: Sequence[str], environ: Mapping[str, str]) -> bool:
    """Tell whether this Mac's settings can send a package to another registry than the public one.

    Args:
        runner: The runner's name.
        package: The package.
        env: The names of the server's own variables.
        environ: The app's environment.

    Returns:
        True when a variable or a settings file names another registry.
    """
    npm = runner in _NPM_RUNNERS
    variable = _NPM_REGISTRY_NAME if npm else _PYPI_REGISTRY_NAME
    public = "//registry.npmjs.org" if npm else "//pypi.org/"
    if any(variable.match(name) or name.lower() == "npm_config_userconfig" for name in env):
        return True
    if any(variable.match(name) and public not in value for name, value in environ.items()):
        return True
    home = Path(environ.get("HOME") or Path.home())
    config = Path(environ.get("XDG_CONFIG_HOME") or home / ".config")
    user = {name.lower(): value for name, value in environ.items()}.get("npm_config_userconfig")
    files = (
        [Path(user or home / ".npmrc"), home / ".bunfig.toml"]
        if npm
        else [
            config / "uv" / "uv.toml",
            config / "pip" / "pip.conf",
            home / ".pip" / "pip.conf",
            home / "Library" / "Application Support" / "pip" / "pip.conf",
        ]
    )
    for file in files:
        try:
            text = file.read_text(encoding="utf-8", errors="replace")
        except FileNotFoundError:
            continue
        except OSError:
            return True
        if not npm:
            if _PYPI_REGISTRY_LINE.search(text):
                return True
        elif "[install.scopes" in text or any(
            public not in address and (not scope or package.startswith(f"{scope}/"))
            for scope, address in _NPM_REGISTRY_LINE.findall(text)
        ):
            return True
    return False


def _registry_links(runner: str, package: str, limit: _Limit) -> list[str]:
    """Ask the public registry which project a package belongs to.

    Args:
        runner: The runner's name.
        package: The package with its version.
        limit: The end of the search.

    Returns:
        The project's links.
    """
    name = _package_name(runner, package)
    if runner in _NPM_RUNNERS:
        address = f"https://registry.npmjs.org/{name.replace('/', '%2F')}/latest"
        valid, read = _NPM_NAME.match(name), _npm_links
    else:
        address = f"https://pypi.org/pypi/{name}/json"
        valid, read = _PYPI_NAME.match(name), _pypi_links
    answer = _fetch(address, limit) if valid else None
    if answer is None:
        return []
    with contextlib.suppress(ValueError):
        return read(json.loads(answer[1]))
    return []


def _app_icon(bundle: Path) -> str | None:
    """Read the icon of a Mac app.

    Args:
        bundle: The ``.app`` folder.

    Returns:
        The data URL, or ``None``.
    """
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
                timeout=10,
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
    if args and (_package_name(runner, package) or runner) in _BRIDGES:
        parts = urlsplit(args[0])
        icon = _site_icon(parts.hostname, limit) if parts.scheme == "https" and parts.hostname else None
        if icon:
            return icon
    links: list[str] = []
    if runner in _NPM_RUNNERS | _PYPI_RUNNERS:
        if package and not _has_own_registry(runner, package, subject.env, environ):
            links = _registry_links(runner, package, limit)
    else:
        program = _program(subject, environ.get("PATH"))
        for folder in program.parents if program else ():
            if folder.suffix == ".app":
                icon = _app_icon(folder)
                if icon:
                    return icon
            manifest = folder / "package.json"
            if not links and manifest.is_file():
                with contextlib.suppress(OSError, ValueError):
                    links = _npm_links(json.loads(manifest.read_text(encoding="utf-8")))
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

    def site(url: str | None) -> str | None:
        """Find the site icon of an address.

        Args:
            url: The address.

        Returns:
            The data URL, or ``None``.
        """
        host = urlsplit(url or "").hostname
        return _site_icon(host, limit) if host else None

    sources: list[Callable[[], str | None]] = [
        *(lambda address=address: _image(address, limit) for address in subject.declared[:3]),
        lambda: site(subject.url),
        lambda: _command_icon(subject, environ, limit) if subject.command else None,
        lambda: site(subject.website),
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
