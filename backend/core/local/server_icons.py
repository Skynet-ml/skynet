"""Find the logo of an MCP server for the Mac app's server list.

No logo is hard-coded. The sources, in order: the icons that the server names
in its MCP ``serverInfo``, the icon of the Mac app that ships the command, the
icon of the server's own site, and the site or GitHub owner that the package
of the command names. This Mac reads each icon itself, so no icon service
learns which servers the user has. A request carries only a public host or a
public package name: never the server's path, query, headers or token. Nothing
here starts a server.
"""

from __future__ import annotations

import base64
import binascii
import concurrent.futures
import contextlib
import hashlib
import json
import os
import plistlib
import re
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx

from ..billing.mcp_broker import _pinned_address, _PinnedTransport

ICON_FOLDER = "mcp_icons"
# A small pool of its own: slow sites must not hold the threads that serve the API.
POOL = concurrent.futures.ThreadPoolExecutor(4, thread_name_prefix="mcp-icon")

_FOUND_SECONDS = 30 * 86_400
_MISSING_SECONDS = 86_400
_MAX_BYTES = 512 * 1024
_MAX_REDIRECTS = 4
_SEARCH_SECONDS = 15.0
_TIMEOUT = httpx.Timeout(5.0)
# Some sites refuse a client that does not name itself as a browser.
_HEADERS = {"User-Agent": "Mozilla/5.0", "Accept": "text/html,image/*,application/json;q=0.9,*/*;q=0.5"}
_NPM_RUNNERS = frozenset({"npx", "bunx", "pnpx"})
_PYPI_RUNNERS = frozenset({"uvx", "pipx"})
_INTERPRETER = re.compile(r"^(node|bun|deno|python[\d.]*)$")
_NPM_NAME = re.compile(r"^(@[a-z0-9][\w.-]*/)?[a-z0-9][\w.-]*$", re.IGNORECASE)
_PYPI_NAME = re.compile(r"^[a-z0-9][\w.-]*$", re.IGNORECASE)
_GITHUB_OWNER = re.compile(r"github(?:\.com[/:]|:)([A-Za-z0-9-]+)/")
_SHORT_REPOSITORY = re.compile(r"^([A-Za-z0-9-]+)/[\w.-]+$")
# "co.uk" and the like are registries, not a site of the server's owner.
_REGISTRY_LABELS = frozenset({"ac", "co", "com", "edu", "gov", "net", "org"})
# A subdomain of these belongs to a customer, so the host's own logo would be wrong.
_SHARED_HOSTS = frozenset(
    {
        "amazonaws.com",
        "azurewebsites.net",
        "fly.dev",
        "github.io",
        "herokuapp.com",
        "netlify.app",
        "ngrok.app",
        "ngrok.io",
        "onrender.com",
        "pages.dev",
        "railway.app",
        "run.app",
        "vercel.app",
        "workers.dev",
    }
)


@dataclass(frozen=True)
class IconSubject:
    """What is known about one server."""

    declared: tuple[str, ...] = ()
    website: str | None = None
    url: str | None = None
    command: str | None = None
    args: tuple[str, ...] = ()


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
    if head.startswith((b"<svg", b"<?xml", b"<!--", b"<!doctype svg")) and b"<svg" in head:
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


def _fetch(url: str, deadline: float) -> tuple[str, bytes] | None:
    """Read one public HTTPS file, and check each redirect as a new address.

    Args:
        url: The address.
        deadline: The ``time.monotonic`` moment when the search ends.

    Returns:
        The final address and at most ``_MAX_BYTES`` of the body, or ``None``.
    """
    for _ in range(_MAX_REDIRECTS + 1):
        if not url.startswith("https://") or time.monotonic() > deadline:
            return None
        try:
            address = _pinned_address(url, allow_private=False, label="icon address")
            with (
                httpx.Client(transport=_PinnedTransport(url, address), timeout=_TIMEOUT, trust_env=False) as client,
                client.stream("GET", url, headers=_HEADERS) as response,
            ):
                if response.is_redirect:
                    url = urljoin(url, response.headers.get("location", "")).split("#")[0]
                    continue
                if response.status_code != 200:
                    return None
                body = bytearray()
                for chunk in response.iter_bytes():
                    body.extend(chunk)
                    if len(body) >= _MAX_BYTES or time.monotonic() > deadline:
                        break
                return url, bytes(body[:_MAX_BYTES])
        except (httpx.HTTPError, httpx.InvalidURL, ValueError, OSError):
            return None
    return None


def _image(url: str, deadline: float) -> str | None:
    """Read one icon.

    Args:
        url: An ``https:`` or ``data:`` address.
        deadline: The moment when the search ends.

    Returns:
        The data URL, or ``None``.
    """
    if url.startswith("data:"):
        head, _, payload = url.partition(",")
        if not head.endswith(";base64") or len(payload) > _MAX_BYTES * 2:
            return None
        try:
            return _data_url(base64.b64decode(payload, validate=True))
        except binascii.Error:
            return None
    answer = _fetch(url, deadline)
    # A file that fills the cap is cut, so it would not show.
    return _data_url(answer[1]) if answer and len(answer[1]) < _MAX_BYTES else None


def _sites(host: str) -> Iterator[str]:
    """Name the hosts that can hold a server's logo: its own host, then the parent sites.

    Args:
        host: The server's host.

    Yields:
        The hosts, most specific first.
    """
    labels = host.lower().rstrip(".").split(".")
    while len(labels) >= 2:
        site = ".".join(labels)
        registry = len(labels) == 2 and len(labels[1]) == 2 and labels[0] in _REGISTRY_LABELS
        if registry or site in _SHARED_HOSTS:
            return
        yield site
        labels = labels[1:]


def _site_icon(host: str, deadline: float) -> str | None:
    """Find the icon of a host's site.

    Args:
        host: The host.
        deadline: The moment when the search ends.

    Returns:
        The data URL, or ``None``.
    """
    for site in _sites(host):
        page = _fetch(f"https://{site}/", deadline)
        links: list[tuple[int, str]] = []
        base = f"https://{site}/"
        if page:
            base = page[0]
            parser = _IconLinks()
            parser.feed(page[1].decode("utf-8", "replace"))
            links = sorted(parser.links)
        for address in [*(href for _, href in links[:3]), "/favicon.ico"]:
            with contextlib.suppress(ValueError):
                icon = _image(urljoin(base, address), deadline)
                if icon:
                    return icon
    return None


def _link_icon(link: str, deadline: float) -> str | None:
    """Find the icon behind a project link: a GitHub owner's picture, or the site's icon.

    Args:
        link: A homepage or repository link.
        deadline: The moment when the search ends.

    Returns:
        The data URL, or ``None``.
    """
    owner = _GITHUB_OWNER.search(link) or _SHORT_REPOSITORY.match(link)
    if owner:
        return _image(f"https://github.com/{owner.group(1)}.png?size=64", deadline)
    with contextlib.suppress(ValueError):
        parts = urlsplit(link)
        if parts.scheme in {"http", "https"} and parts.hostname:
            return _site_icon(parts.hostname, deadline)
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


def _package(args: Sequence[str]) -> str | None:
    """Find the package in a runner's arguments.

    Args:
        args: The arguments of ``npx``, ``uvx`` or the like.

    Returns:
        The package with its version, or ``None``.
    """
    for index, arg in enumerate(args):
        if arg in {"-p", "--package", "--from"}:
            return args[index + 1] if index + 1 < len(args) else None
        for option in ("--package=", "--from="):
            if arg.startswith(option):
                return arg.removeprefix(option)
    return next((arg for arg in args if not arg.startswith("-") and arg != "run"), None)


def _registry_links(runner: str, args: Sequence[str], deadline: float) -> list[str]:
    """Ask the public registry which project a package belongs to.

    Args:
        runner: The runner's name.
        args: Its arguments.
        deadline: The moment when the search ends.

    Returns:
        The project's links.
    """
    package = _package(args) or ""
    if runner in _NPM_RUNNERS:
        name = package[0:1] + package[1:].split("@")[0]
        address = f"https://registry.npmjs.org/{name.replace('/', '%2F')}/latest"
        valid, read = _NPM_NAME.match(name), _npm_links
    else:
        name = re.split(r"[@=<>~!\[ ]", package)[0]
        address = f"https://pypi.org/pypi/{name}/json"
        valid, read = _PYPI_NAME.match(name), _pypi_links
    answer = _fetch(address, deadline) if valid else None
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
        name = str(info.get("CFBundleIconFile") or "")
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
    except (OSError, ValueError, plistlib.InvalidFileException, subprocess.SubprocessError):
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


def _command_icon(subject: IconSubject, path: str | None, deadline: float) -> str | None:
    """Find the logo of a command server, without a start of the command.

    Args:
        subject: The server.
        path: The ``PATH`` to search.
        deadline: The moment when the search ends.

    Returns:
        The data URL, or ``None``.
    """
    # A bridge such as mcp-remote gets the real server's address as an argument.
    for arg in subject.args:
        with contextlib.suppress(ValueError):
            parts = urlsplit(arg)
            icon = _site_icon(parts.hostname, deadline) if parts.scheme == "https" and parts.hostname else None
            if icon:
                return icon
    runner = Path(subject.command or "").name
    links: list[str] = []
    if runner in _NPM_RUNNERS | _PYPI_RUNNERS:
        links = _registry_links(runner, subject.args, deadline)
    else:
        program = _program(subject, path)
        for folder in program.parents if program else ():
            if folder.suffix == ".app":
                icon = _app_icon(folder)
                if icon:
                    return icon
            manifest = folder / "package.json"
            if not links and manifest.is_file():
                with contextlib.suppress(OSError, ValueError):
                    links = _npm_links(json.loads(manifest.read_text(encoding="utf-8")))
    return next(filter(None, (_link_icon(link, deadline) for link in links[:3])), None)


def _search(subject: IconSubject, path: str | None) -> str | None:
    """Try each source in order.

    Args:
        subject: The server.
        path: The ``PATH`` to search for a command.

    Returns:
        The data URL, or ``None``.
    """
    deadline = time.monotonic() + _SEARCH_SECONDS

    def site(url: str | None) -> str | None:
        """Find the site icon of an address; a bad address has none.

        Args:
            url: The address.

        Returns:
            The data URL, or ``None``.
        """
        with contextlib.suppress(ValueError):
            host = urlsplit(url or "").hostname
            return _site_icon(host, deadline) if host else None
        return None

    sources: list[Callable[[], str | None]] = [
        *(lambda address=address: _image(address, deadline) for address in subject.declared[:3]),
        lambda: site(subject.url),
        lambda: _command_icon(subject, path, deadline) if subject.command else None,
        lambda: site(subject.website),
    ]
    return next(filter(None, (source() for source in sources)), None)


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
    with contextlib.suppress(OSError):
        age = time.time() - cached.stat().st_mtime
        icon = cached.read_text(encoding="ascii")
        if age < (_FOUND_SECONDS if icon else _MISSING_SECONDS):
            return icon or None
    icon = _search(subject, (environ or os.environ).get("PATH"))
    with contextlib.suppress(OSError):
        cached.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        partial = cached.with_name(f"{key}.{os.getpid()}.{time.monotonic_ns()}")
        partial.write_text(icon or "", encoding="ascii")
        partial.replace(cached)
    return icon
